"""Two independent, text-only answers to the same reviewed conversation snapshot."""
from __future__ import annotations

import asyncio
import copy
import logging
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..agents.prompt_budget import message_budget_bytes
from ..agents.receipt import ReceiptDraft
from ..auth.base import AuthenticatedUser
from ..auth.dependencies import get_current_user
from ..catalog import DeploymentOption, ModelCatalog, ModelEntry
from ..chat_timing import ChatTiming
from ..gateway.client import RESPONSES_MIN_OUTPUT_TOKENS, ModelGatewayClient, ModelGatewayError
from ..gateway_tracing import request_trace
from ..hard_quota.dispatch import admission_scope
from ..hard_quota.models import QuotaError
from ..logging_setup import new_correlation_id, set_correlation_id
from ..model_evidence import PARAMETER_NAMES, ModelCallRecorder, ParameterName, observed_token_usage
from ..policy.models import PolicyError
from ..receipts import ReceiptRuntime, text_payload
from ..request_constraints import constrain_request
from ..safety import provider_for_api, safety_assessment
from ..sessions.composer import Candidate, ComposerConflict, ComposerIntent
from ..sessions.models import (
    Comparison, Message, MessageRole, MessageStatus, Session, comparison_context,
)
from ..sessions.repository import SessionRepository
from ..usage.models import TokenUsage, UsageTarget
from ..usage.pricing import PricingBook
from ..usage.service import UsageService
from ._chat_streaming import _shared_gateway_call_options
from ._composer import ComposerRequest, check_entitlement, composer_allowed, previous, submit_once
from .chat import (
    MAX_CHAT_CONTENT_CHARS, ChatParams, _effective_params, _extract_text, _history,
    _prompt_byte_budget, _replayable,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/chat/compare", tags=["chat"])


class Prices(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    priceVersion: str | None
    priceInputPer1M: float | None
    priceOutputPer1M: float | None


class CompareModel(Prices):
    id: str
    displayName: str
    minOutputTokens: int


class CompareOptions(BaseModel):
    enabled: bool
    maxCandidates: Literal[2] = 2
    models: list[CompareModel]


class ReviewedCandidate(Prices):
    deploymentName: str
    modelVersion: str | None
    residency: str


class CompareParams(ChatParams):
    @field_validator("max_tokens", mode="before")
    @classmethod
    def reviewed_limit(cls, value: object) -> int:
        if type(value) is not int:
            raise ValueError("Set an integer output limit or omit it.")
        return value


class CandidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(min_length=1, max_length=128)
    region: str | None = Field(default=None, min_length=1, max_length=64)
    dataZone: str | None = Field(default=None, min_length=1, max_length=64)
    params: CompareParams = Field(default_factory=CompareParams)
    reviewed: ReviewedCandidate


class CompareRequest(ComposerRequest):
    content: str = Field(min_length=1, max_length=MAX_CHAT_CONTENT_CHARS)
    checkpointMessageId: str | None = Field(min_length=1, max_length=128)
    reviewedSystemPrompt: str | None
    candidates: tuple[CandidateRequest, CandidateRequest]


class SelectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sessionId: str = Field(min_length=1, max_length=128)
    candidate: Candidate


class Exchange(BaseModel):
    messages: list[Message]


class CompareResponse(Exchange):
    comparisonId: str


def _models(request: Request) -> dict[str, ModelEntry]:
    state = request.app.state
    if state.settings.chat_pilot_isolation_enabled or not composer_allowed():
        return {}
    catalog: ModelCatalog = state.catalog
    return {
        entry.id: entry for entry in catalog.conversational_models()
        if entry.category != "router" and entry.routing is None
        and "text" in entry.inputModalities and entry.api in {"chat", "responses", "anthropic"}
        and entry.supports_realtime_protocol(state.settings.realtime_protocol)
    }


def _prices(entry: ModelEntry, catalog: ModelCatalog, book: PricingBook) -> Prices:
    # A single model-level quote cannot stand in for multiple tariffs or an unknown tier.
    rates = {book.rate(entry.id, deployment=o.deploymentName) for o in catalog.eligible_options(entry)}
    rate = rates.pop() if len(rates) == 1 and book.currency == "USD" else None
    return Prices(
        priceVersion=book.version if rate else None,
        priceInputPer1M=rate.input_per_1m if rate else None,
        priceOutputPer1M=rate.output_per_1m if rate else None,
    )


def _min_output_tokens(entry: ModelEntry) -> int:
    return RESPONSES_MIN_OUTPUT_TOKENS if entry.api == "responses" else 1


@router.get("/options")
async def compare_options(
    request: Request, _user: AuthenticatedUser = Depends(get_current_user),
) -> CompareOptions:
    state = request.app.state
    models = [
        CompareModel(
            id=entry.id, displayName=entry.displayName, minOutputTokens=_min_output_tokens(entry),
            **_prices(entry, state.catalog, state.usage.pricing).model_dump(),
        )
        for entry in _models(request).values()
    ]
    return CompareOptions(enabled=len(models) >= 2, models=models)


@dataclass(frozen=True)
class Plan:
    entry: ModelEntry
    deployment: DeploymentOption
    params: dict[str, Any]
    prices: Prices


def _plan(request: Request, candidate: CandidateRequest, prompt_bytes: int) -> Plan:
    state = request.app.state
    entry = _models(request).get(candidate.model)
    catalog: ModelCatalog = state.catalog
    deployment = catalog.resolve_deployment(
        candidate.model, region=candidate.region, data_zone=candidate.dataZone,
        option_filter=lambda option: option.deploymentName == candidate.reviewed.deploymentName,
    )
    if entry is None or (deployment is None and catalog.resolve_deployment(
        candidate.model, region=candidate.region, data_zone=candidate.dataZone,
    ) is None):
        raise HTTPException(422, "Unknown or unavailable comparison model or placement.")
    if deployment is None:
        # The location is still eligible, but not the exact placement reviewed.
        raise ComposerConflict()
    prices = _prices(entry, catalog, state.usage.pricing)
    if candidate.reviewed != ReviewedCandidate(
        deploymentName=deployment.deploymentName, modelVersion=deployment.modelVersion,
        residency=deployment.residency,
        **prices.model_dump(),
    ):
        raise ComposerConflict()
    supplied = candidate.params.model_dump(exclude_none=True)
    limit = candidate.params.max_tokens
    if limit is not None and (
        limit < _min_output_tokens(entry)
        or (entry.maxOutputTokens is not None and limit > entry.maxOutputTokens)
    ):
        raise HTTPException(422, "The comparison output limit is outside the model's supported range.")
    if (
        ("reasoning_effort" in supplied and supplied["reasoning_effort"] not in entry.reasoningEffortOptions)
        or ({"temperature", "top_p"} & supplied.keys() and not entry.allows_sampling(supplied))
    ):
        raise HTTPException(422, "Unsupported comparison model settings.")
    params = _effective_params(supplied, entry)
    if limit is not None:
        # Chat's legacy default sentinel must not silently expand a reviewed limit.
        params["max_tokens"] = limit
    if prompt_bytes > _prompt_byte_budget(entry, params):
        raise HTTPException(422, "The full comparison would exceed a model's context window.")
    return Plan(entry.model_copy(deep=True), deployment.model_copy(deep=True), params, prices)


async def _candidate(
    request: Request, session: Session, label: Candidate, candidate: CandidateRequest,
    plan: Plan, messages: list[dict[str, Any]], comparison_id: str, token_prices: PricingBook,
) -> Message:
    state = request.app.state
    uid = session.userId
    correlation = new_correlation_id()
    set_correlation_id(correlation)
    timing = ChatTiming(stream=False)
    usage_service: UsageService = state.usage
    gateway: ModelGatewayClient = state.gateway
    entry, target = plan.entry, plan.deployment
    overrides: tuple[ParameterName, ...] = tuple(
        k for k in PARAMETER_NAMES if getattr(candidate.params, k) is not None
    )
    evidence = ModelCallRecorder(
        model_id=entry.id, deployment=target.deploymentName, pricing=token_prices,
        model_source="request", overrides=overrides,
        parameter_source="request" if overrides else "application_default",
    )
    with (
        admission_scope(state.hard_quota, uid),
        request_trace("chat.compare.candidate", surface="chat"),
        constrain_request(tools=False, automatic_memory=False),
    ):
        draft = ReceiptDraft(
            correlation_id=correlation, timing=timing, model_evidence=evidence,
            runtime=ReceiptRuntime(
                modelId=entry.id, api=entry.api, deployment=target.deploymentName,
                requestedModelVersion=target.modelVersion,
                region=target.region, sku=target.sku, residency=target.residency, dataZone=target.dataZone,
                instructionSource="session" if session.systemPrompt else "default",
                instructionSha256=text_payload(session.systemPrompt).sha256,
            ),
            prompt_messages=messages,
            dropped_context_blocks=["tools", "memory", "documents", "library", "summary", "attachments"],
            notes=["comparison_text_only"],
        )
        options = {}
        if state.settings.shared_gateway_enabled:
            options = _shared_gateway_call_options(
                target, eligible=entry.api in {"chat", "responses"},
                consumer_mode=state.settings.shared_gateway_consumer_mode,
            )
        if entry.api == "responses" and candidate.params.max_tokens is not None:
            options["preserve_output_limit"] = True
        completed = False
        usage = TokenUsage.parse(None)
        safety = None
        failure = None
        text = ""
        try:
            await check_entitlement(state.entitlements, uid)
            result = await timing.measure_gateway(evidence.observe(gateway.complete(
                deployment=target.deploymentName, messages=copy.deepcopy(messages),
                params=dict(plan.params), correlation_id=correlation, api=entry.api, **options,
            )))
            completed = True
            usage = observed_token_usage(result.get("usage"))
            safety = safety_assessment(result, provider=provider_for_api(entry.api))
            text = _extract_text(result)
            choices = result.get("choices") or []
            if result.get("_responses_status") == "incomplete" or (
                choices and choices[0].get("finish_reason") in {"length", "content_filter"}
            ):
                failure = "incomplete_response"
            elif not isinstance(text, str) or not text.strip():
                failure = "empty_response"
            else:
                timing.mark_first_content()
        except (HTTPException, PolicyError, QuotaError):
            failure = "candidate_denied"
        except ModelGatewayError as exc:
            completed = exc.provider_responded
            failure = "gateway_throttled" if exc.status_code == 429 else "gateway_error"
        except asyncio.CancelledError:
            failure = "outcome_unknown"
        except Exception as exc:
            # Isolate the other result, and never surface transport or provider payloads.
            logger.warning("Comparison candidate failed (%s)", type(exc).__name__)
            failure = "outcome_unknown"
        if failure:
            draft.notes.append(failure)
        try:
            recorded = await usage_service.record_operation_once(
                record_id=f"compare-{session.id}-{comparison_id}-{label}",
                user_id=uid, session_id=session.id, model_id=entry.id,
                target=UsageTarget.from_deployment(target),
                correlation_id=correlation, usage=usage, status="error" if failure else "complete",
                provider_completed=completed, token_prices=token_prices,
            )
        except asyncio.CancelledError:
            # The ledger write is shielded; never retry an uncertain acknowledgement.
            recorded = False
        if not recorded:
            logger.warning("Comparison accounting unavailable (candidate=%s)", label)
            draft.partial = True
            draft.notes.append("usage_recording_unknown")
        return Message(
            sessionId=session.id, userId=uid, role=MessageRole.assistant,
            comparison=Comparison(id=comparison_id, candidate=label, selected=False),
            fromCommand=True,
            status=MessageStatus.error if failure else MessageStatus.complete,
            content=failure or text, model=target.deploymentName, safety=safety,
            executionReceipt=draft.build(
                usage=usage, iterations=evidence.count, safety=safety,
                status="error" if failure else "complete", partial=bool(failure),
            ),
        )


@router.post("")
async def compare(
    body: CompareRequest, request: Request, user: AuthenticatedUser = Depends(get_current_user),
) -> CompareResponse:
    state = request.app.state
    repo: SessionRepository = state.session_repo
    uid = user.internal_user_id
    session = await repo.get_session(uid, body.sessionId)
    if state.settings.chat_pilot_isolation_enabled or not composer_allowed():
        raise HTTPException(503, "Comparison is unavailable.")
    comparison_id = str(body.intentId)
    prompt = Message(
        sessionId=session.id, userId=uid, role=MessageRole.user, content=body.content,
        comparison=Comparison(id=comparison_id, candidate=None, selected=None),
        fromCommand=True,
    )
    intent = ComposerIntent.create(body.intentId, prompt, body)
    if saved := await previous(repo, intent):
        return CompareResponse(comparisonId=comparison_id, messages=saved)
    first, second = body.candidates
    if not body.content.strip() or first.model == second.model:
        raise HTTPException(422, "Comparison requires text and two distinct models.")
    if session.agentName or session.agentVersion:
        raise HTTPException(422, "Comparison requires a conversation without a standing agent.")
    if body.reviewedSystemPrompt != session.systemPrompt:
        raise ComposerConflict()
    prior = await repo.list_messages(uid, session.id)
    history = [m for m in comparison_context(prior) if _replayable(m)]
    if body.checkpointMessageId != (history[-1].id if history else None):
        raise ComposerConflict()
    messages = _history(history, session.systemPrompt) + [{"role": "user", "content": body.content}]
    size = sum(message_budget_bytes(item) for item in messages)
    plans = [_plan(request, candidate, size) for candidate in body.candidates]
    await check_entitlement(state.entitlements, uid)

    async def dispatch() -> list[Message]:
        current = await repo.get_session(uid, session.id)
        if (
            current.systemPrompt != session.systemPrompt or current.agentName or current.agentVersion
            or [m for m in comparison_context(await repo.list_messages(uid, session.id)) if _replayable(m)] != history
            or [_plan(request, candidate, size) for candidate in body.candidates] != plans
        ):
            raise ComposerConflict()
        # Freeze both schedules together before either candidate can yield or spend.
        prices = [
            state.usage.pricing.snapshot_token_prices(p.entry.id, deployment=p.deployment.deploymentName)
            for p in plans
        ]
        a, b = await asyncio.gather(
            _candidate(request, session, "A", first, plans[0], messages, comparison_id, prices[0]),
            _candidate(request, session, "B", second, plans[1], messages, comparison_id, prices[1]),
        )
        return [a, b]

    rows = await submit_once(repo, session, intent, prompt, prior, dispatch)
    return CompareResponse(comparisonId=comparison_id, messages=rows)


@router.post("/{comparisonId}/select")
async def select_comparison(
    comparisonId: UUID, body: SelectRequest, request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
) -> Exchange:
    if request.app.state.settings.chat_pilot_isolation_enabled or not composer_allowed():
        raise HTTPException(503, "Comparison is unavailable.")
    repo: SessionRepository = request.app.state.session_repo
    return Exchange(messages=await repo.select_comparison(
        user.internal_user_id, body.sessionId, str(comparisonId), body.candidate,
    ))
