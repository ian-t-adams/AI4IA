"""User-defined workflow management + execution endpoints.

CRUD (``/api/workflows``) manages the caller's saved workflows; typed service
errors map to HTTP codes (422 validation / 409 conflict / 404 missing). The run
endpoint (``POST /api/workflows/{name}/run``) executes a workflow against a chat
session and persists the result like a normal assistant turn.

The run path mirrors the chat endpoint's hard invariants, in order:

1. Resolve the session (404) and the workflow (404 / 400 disabled).
2. Validate the run input: non-empty and bounded (422) so the pipeline prompt
   can't be unbounded.
3. Resolve the model — request override, else the session's standing model — and
   its single deployment (400 if none/unavailable). All steps share this one
   deployment so the whole run meters to a single model.
4. Enforce entitlements BEFORE persisting anything (429 + Retry-After / 403), so a
   refused run leaves no dangling user message.
5. Persist the user message (attributed ``workflow:<name>``), run the pipeline
   (total — never raises), persist the assistant result, and meter the
   accumulated usage as ``status="complete"`` so consumed tokens always count
   against quota even when a late step failed.
"""
from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from math import ceil

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..auth.base import AuthenticatedUser
from ..auth.dependencies import get_current_user
from ..auth.identity import admin_is_unrestricted
from ..agents.agent_catalog import AgentCatalog
from ..agents.approvals import ApprovalPolicy
from ..agents.consent import ToolConsentState, ToolConsentSummary, mint_consent
from ..agents.consent_service import (
    execution_tools_for_state, run_consent_checker, tool_auto_approve_available,
    workflow_snapshot,
)
from ..agents.capabilities import capability_builder_for_state
from ..catalog import ModelCatalog
from ..entitlements.service import EntitlementService
from ..gateway.client import ModelGatewayClient
from ..logging_setup import get_correlation_id
from ..receipts import ExecutionReceipt, ReceiptRuntime, json_payload
from ..sessions.models import Message, MessageRole, MessageStatus
from ..sessions.repository import SessionRepository
from ..usage.service import UsageService
from ..workflows.durable import (
    DurableScheduleAcceptanceUnknownError,
    DurableScheduleRejectedError,
    DurableWorkflowsUnavailableError,
    WorkflowPayloadTooLargeError,
    build_orchestration_payload,
    durable_message_ids,
    durable_run_fingerprint,
    durable_run_id,
)
from ..workflows.models import (
    MAX_RUN_INPUT_LEN,
    Workflow,
    WorkflowConflictError,
    WorkflowCreate,
    WorkflowNotFoundError,
    WorkflowUpdate,
    WorkflowValidationError,
)
from ..workflows.service import validate_workflow_execution_tools
from ..workflows.runner import run_workflow
from ..workflows.persistence import persist_run_message
from ..workflows.receipts import workflow_activity, workflow_receipt, workflow_safety
from ..workflows.service import WorkflowService
from ..publishing.execution import bind_execution, prepare_execution, workflow_publication_builder
from ..publishing.models import PublicationError
from ..publishing.refs import AssetVersionRef

router = APIRouter(prefix="/api", tags=["workflows"])
_DURABLE_SCHEDULING_LEASE_SECONDS = 30
# Keyed by app.state.durable_workflows_unavailable_reason (set in main.lifespan).
# Only the "disabled" case may advise turning the flag on; the others already have
# it on (start_failed) or cannot honour it in this mode (isolated).
_DURABLE_UNAVAILABLE_DETAIL = {
    "disabled": (
        "Durable workflow execution is not enabled on this deployment. "
        "Retry without 'durable', or ask an operator to set "
        "AI4IA_DURABLE_WORKFLOWS_ENABLED=true."
    ),
    "start_failed": (
        "Durable workflow execution is enabled, but its worker failed to start, so "
        "durable runs are refused until the API restarts. Retry without 'durable', or "
        "ask an operator to check the durable task scheduler and restart the API."
    ),
    "isolated": (
        "Durable workflow execution is not available while this instance runs in an "
        "isolated mode. Retry without 'durable'."
    ),
}
_DURABLE_UNAVAILABLE_FALLBACK = (
    "Durable workflow execution is not available on this deployment. Retry without 'durable'."
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _new_lease_token() -> str:
    return uuid.uuid4().hex


def _direct_run_id(user_id: str, session_id: str, name: str, key: str | None) -> str:
    return durable_run_id(
        user_id, key, scope=f"direct\0{session_id}\0{name.strip().lower()}",
    )


def _build_run_payload(*args, **kwargs) -> dict:
    try:
        return build_orchestration_payload(*args, **kwargs)
    except WorkflowPayloadTooLargeError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="The frozen workflow input is too large; reduce agent prompts or run input.",
        ) from exc


def _scheduling_retry(
    assistant: Message,
) -> tuple[int | None, datetime | None]:
    if assistant.workflowRunStatus == "acceptance_unknown":
        return 1, assistant.workflowScheduleLeaseExpiresAt
    if assistant.workflowRunStatus != "pending":
        return None, None
    expires_at = assistant.workflowScheduleLeaseExpiresAt
    if expires_at is None:
        return 1, None
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    remaining = ceil((expires_at - _utc_now()).total_seconds())
    return (
        max(1, min(remaining, _DURABLE_SCHEDULING_LEASE_SECONDS + 1)),
        expires_at,
    )


class WorkflowListResponse(BaseModel):
    workflows: list[Workflow]
    # Whether THIS deployment can honour `durable: true` on a run. Derived from the
    # same app.state.durable_workflows the run endpoint checks, so the advertisement
    # cannot disagree with what the request will actually do -- a separately-plumbed
    # web-side flag could, and would leave the runner offering an option that 422s.
    durableAvailable: bool = False
    toolAutoApproveAvailable: bool = False


class WorkflowRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sessionId: str
    input: str
    model: str | None = None
    region: str | None = None
    dataZone: str | None = None
    # Per-REQUEST opt-in to durable execution, not a behaviour switch on the
    # operator flag: flipping a flag must never change the response shape an
    # existing client already depends on. Ignored-with-a-422 rather than
    # silently downgraded when the feature is off, so a caller that needs
    # durability is never told "done" by a run that cannot survive a restart.
    durable: bool = False
    # Also required for direct auto-approved runs: the caller retains this
    # handle for cancellation before the synchronous response reveals runId.
    idempotencyKey: str | None = Field(default=None, min_length=8, max_length=128)
    autoApproveTools: bool = Field(default=False, strict=True)
    sourceVersion: AssetVersionRef | None = None

    @model_validator(mode="after")
    def require_run_idempotency_key(self) -> WorkflowRunRequest:
        if self.durable and self.idempotencyKey is None:
            raise ValueError("idempotencyKey is required when durable is true")
        if self.autoApproveTools and self.idempotencyKey is None:
            raise ValueError("idempotencyKey is required for revocable run-scoped tool approval")
        return self


class WorkflowRunAcceptedResponse(BaseModel):
    """202 body for accepted or recoverably pending durable scheduling."""

    sessionId: str
    runId: str
    status: str = "accepted"
    idempotencyKey: str
    retryAfterSeconds: int | None = None
    leaseExpiresAt: datetime | None = None
    autoApproveTools: bool = False
    toolConsent: ToolConsentSummary | None = None


class WorkflowRunStatusResponse(BaseModel):
    runId: str
    status: str
    ok: bool | None = None
    text: str | None = None
    error: str | None = None


class WorkflowRunResponse(BaseModel):
    sessionId: str
    ok: bool
    message: Message
    autoApproveTools: bool = False


async def _claim_durable_run(
    repo: SessionRepository,
    *,
    user_id: str,
    user_message: Message,
    pending_assistant: Message,
    now: Callable[[], datetime] | None = None,
    lease_token_factory: Callable[[], str] = _new_lease_token,
) -> tuple[bool, Message]:
    """Atomically claim scheduling ownership for one deterministic run id."""

    def conflict() -> HTTPException:
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Idempotency key was already used for a different workflow run.",
        )

    def records(messages: list[Message]) -> tuple[Message | None, Message | None]:
        return (
            next((message for message in messages if message.id == user_message.id), None),
            next(
                (message for message in messages if message.id == pending_assistant.id),
                None,
            ),
        )

    def validate(
        existing_user: Message | None, existing_assistant: Message | None
    ) -> None:
        if (existing_user is None) != (existing_assistant is None):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Durable workflow claim is incomplete.",
            )
        if existing_user is not None and (
            existing_user.role is not MessageRole.user
            or existing_user.workflowRunId != user_message.workflowRunId
            or existing_user.workflowRunFingerprint
            != user_message.workflowRunFingerprint
            or existing_user.content != user_message.content
        ):
            raise conflict()
        if existing_assistant is not None and (
            existing_assistant.role is not MessageRole.assistant
            or existing_assistant.workflowRunId != pending_assistant.workflowRunId
            or existing_assistant.workflowRunFingerprint
            != pending_assistant.workflowRunFingerprint
        ):
            raise conflict()

    claim_time = (now or _utc_now)()
    if claim_time.tzinfo is None:
        claim_time = claim_time.replace(tzinfo=timezone.utc)

    def with_fresh_lease(message: Message) -> Message:
        return message.model_copy(
            update={
                "workflowScheduleLeaseToken": lease_token_factory(),
                "workflowScheduleLeaseExpiresAt": claim_time
                + timedelta(seconds=_DURABLE_SCHEDULING_LEASE_SECONDS),
            }
        )

    prior_user, prior_assistant = records(
        await repo.list_messages(user_id, pending_assistant.sessionId)
    )
    validate(prior_user, prior_assistant)
    if prior_assistant is not None:
        expected_status = prior_assistant.workflowRunStatus
        if expected_status == "pending":
            lease_expires = prior_assistant.workflowScheduleLeaseExpiresAt
            if lease_expires is not None:
                if lease_expires.tzinfo is None:
                    lease_expires = lease_expires.replace(tzinfo=timezone.utc)
                if lease_expires > claim_time:
                    return False, prior_assistant
        elif expected_status != "acceptance_unknown":
            return False, prior_assistant
        retry = with_fresh_lease(
            prior_assistant.model_copy(
                update={
                    "content": "",
                    "status": MessageStatus.streaming,
                    "workflowRunStatus": "pending",
                }
            )
        )
        if await repo.replace_message_if_workflow_status(
            user_id,
            retry,
            expected_status=expected_status or "",
            expected_lease_token=prior_assistant.workflowScheduleLeaseToken,
        ):
            return True, retry

    else:
        pending_assistant = with_fresh_lease(pending_assistant)
        if await repo.claim_workflow_run_if_absent(
            user_id, user_message, pending_assistant
        ):
            return True, pending_assistant
        # Both concurrent first requests may have read absence. Only the create
        # winner may schedule; this loser must reconcile but never turn a quickly
        # published acceptance_unknown state into a second scheduler call.
        for _attempt in range(3):
            messages = await repo.list_messages(user_id, pending_assistant.sessionId)
            existing_user, existing_assistant = records(messages)
            validate(existing_user, existing_assistant)
            if existing_assistant is None:
                continue
            return False, existing_assistant

    for _attempt in range(3):
        messages = await repo.list_messages(user_id, pending_assistant.sessionId)
        existing_user, existing_assistant = records(messages)
        validate(existing_user, existing_assistant)
        if existing_assistant is None:
            continue
        return False, existing_assistant

    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Durable workflow state is temporarily unavailable.",
    )


def _service(request: Request) -> WorkflowService:
    return request.app.state.workflow_service


@router.get("/workflows", response_model=WorkflowListResponse)
async def list_workflows(
    request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
) -> WorkflowListResponse:
    workflows = await _service(request).list_for(user.internal_user_id)
    return WorkflowListResponse(
        workflows=workflows,
        durableAvailable=getattr(request.app.state, "durable_workflows", None)
        is not None,
        toolAutoApproveAvailable=tool_auto_approve_available(request.app.state),
    )


@router.post(
    "/workflows", response_model=Workflow, status_code=status.HTTP_201_CREATED
)
async def create_workflow(
    request: Request,
    payload: WorkflowCreate,
    user: AuthenticatedUser = Depends(get_current_user),
) -> Workflow:
    try:
        return await _service(request).create(
            user.internal_user_id, payload,
            # An unrestricted admin's own workflows skip the per-user cap.
            unrestricted=admin_is_unrestricted(user, request.app.state.settings),
        )
    except WorkflowValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except WorkflowConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.put("/workflows/{name}", response_model=Workflow)
async def update_workflow(
    request: Request,
    name: str,
    payload: WorkflowUpdate,
    user: AuthenticatedUser = Depends(get_current_user),
) -> Workflow:
    try:
        return await _service(request).update(user.internal_user_id, name, payload)
    except WorkflowValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except WorkflowNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except WorkflowConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.delete("/workflows/{name}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_workflow(
    request: Request,
    name: str,
    user: AuthenticatedUser = Depends(get_current_user),
) -> Response:
    try:
        await _service(request).delete(user.internal_user_id, name)
    except WorkflowConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/workflows/{name}/run",
    response_model=None,
    responses={
        200: {"model": WorkflowRunResponse},
        202: {"model": WorkflowRunAcceptedResponse},
    },
)
async def run_workflow_endpoint(
    request: Request,
    name: str,
    body: WorkflowRunRequest,
    user: AuthenticatedUser = Depends(get_current_user),
) -> WorkflowRunResponse | JSONResponse:
    repo: SessionRepository = request.app.state.session_repo
    catalog: ModelCatalog = request.app.state.catalog
    gateway: ModelGatewayClient = request.app.state.gateway
    registry = request.app.state.tool_registry
    executor = request.app.state.tool_executor
    metering: UsageService = request.app.state.usage
    entitlements: EntitlementService = request.app.state.entitlements
    uid = user.internal_user_id

    session = await repo.get_session(uid, body.sessionId)

    workflow = await _service(request).resolve_for(uid, name)
    if workflow is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown workflow: {name}",
        )
    if not workflow.enabled:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Workflow '{workflow.name}' is disabled.",
        )
    if body.sourceVersion is not None and body.sourceVersion != workflow.sourceVersion:
        raise PublicationError("publication_version_changed")
    if body.autoApproveTools and not tool_auto_approve_available(request.app.state):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Tool auto-approval is disabled by the operator.",
        )

    run_input = (body.input or "").strip()
    if not run_input:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Input is required.",
        )
    if len(run_input) > MAX_RUN_INPUT_LEN:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Input must be at most {MAX_RUN_INPUT_LEN} characters.",
        )

    # Model precedence: explicit request override, else the session's standing
    # model. (There is no implicit catalog default — a session always carries a
    # model once it has chatted; an untouched session must be told which model to
    # run on.) All steps execute on this single deployment so the run meters to
    # one model.
    model_id = body.model or session.model
    if not model_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No model selected. Pass 'model' or set a model on the session first.",
        )
    deployment = catalog.resolve_deployment(
        model_id, region=body.region, data_zone=body.dataZone
    )
    if deployment is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown or unavailable model: {model_id}",
        )
    entry = catalog.get(model_id)
    publication = None
    if workflow.sourceVersion is not None:
        if body.durable:
            raise PublicationError("publication_requires_interactive_authorization", 409)
        publication = await prepare_execution(
            request.app.state, workflow.sourceVersion, mode="workflow",
            model_id=model_id, deployment=deployment, session=session,
        )
        bind_execution(publication)
    if entry is not None and not entry.supportsTools:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"Model '{model_id}' does not support tool calling, which workflow "
                "steps require. Choose a tool-capable model."
            ),
        )

    # Entitlements gate BEFORE any persistence/model consumption, so a refused run
    # leaves no dangling user message. Ships unlimited unless an admin set a limit.
    decision = await entitlements.check(uid)
    if not decision.allowed:
        headers = (
            {"Retry-After": str(decision.retry_after_seconds)}
            if decision.retry_after_seconds is not None
            else None
        )
        raise HTTPException(decision.code, decision.reason, headers=headers)

    agent_attr = f"workflow:{workflow.name}"
    correlation_id = get_correlation_id()
    approval_policy = getattr(
        request.app.state.settings, "tool_approval_mode", ApprovalPolicy.always
    )
    composed: AgentCatalog = (
        await request.app.state.publications.dependency_catalog(publication.actor, publication.resolved.version)
        if publication is not None else
        await request.app.state.agent_service.catalog_for(uid, request.app.state.agents)
    )
    snapshot_agents = AgentCatalog(agents=[
        agent for agent_name in dict.fromkeys(step.agent for step in workflow.steps)
        if (agent := composed.get(agent_name)) is not None
    ])
    try:
        validate_workflow_execution_tools(workflow, snapshot_agents)
    except WorkflowValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    async def consent_for(
        run_id: str, existing: Message | None = None,
    ) -> ToolConsentState | None:
        if existing is not None:
            if body.autoApproveTools != (existing.workflowToolConsentState is not None):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="An idempotent retry cannot change the run's tool approval.",
                )
            return existing.workflowToolConsentState
        if not body.autoApproveTools:
            return None
        try:
            snapshot = await workflow_snapshot(
                request.app.state, user_id=uid, session=session,
                workflow=workflow, composed=composed, email=user.email,
            )
            return mint_consent(
                snapshot, user_id=uid, session_id=session.id, run_id=run_id,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="The run has too many or oversized tool contracts for auto-approval.",
            ) from exc

    # Bind the service only on the durable path so the branch below tests exactly
    # one fact. Testing `body.durable` in one place and `durable is not None` in
    # another leaves a silent-fallthrough shape: a mismatch would run the workflow
    # synchronously and return 200, answering a different question than was asked.
    durable_service = None
    if body.durable:
        durable_service = getattr(request.app.state, "durable_workflows", None)
        if durable_service is None:
            # Refuse rather than quietly running it synchronously. A caller asking
            # for durability is telling us the run must survive a restart.
            reason = getattr(request.app.state, "durable_workflows_unavailable_reason", None) or ""
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=_DURABLE_UNAVAILABLE_DETAIL.get(reason, _DURABLE_UNAVAILABLE_FALLBACK),
            )

    if durable_service is not None:
        # The model validator guarantees this before any persistence. A server-
        # generated key cannot protect a request whose response was lost because
        # the caller never learned it to reuse on retry.
        idempotency_key = body.idempotencyKey
        if idempotency_key is None:  # defensive; rejected by the model validator
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="idempotencyKey is required when durable is true",
            )
        run_id = durable_run_id(
            uid,
            idempotency_key,
            scope=f"{body.sessionId}\0{workflow.name}",
        )
        user_message_id, assistant_message_id = durable_message_ids(run_id)
        existing_messages = await repo.list_messages(uid, body.sessionId)
        existing_assistant = next(
            (item for item in existing_messages if item.id == assistant_message_id), None
        )
        consent = await consent_for(run_id, existing_assistant)
        payload = _build_run_payload(
            workflow,
            user_id=uid,
            session_id=body.sessionId,
            run_input=run_input,
            model_id=model_id,
            deployment=deployment,
            correlation_id=correlation_id,
            email=user.email,
            library_document_ids=(
                list(session.libraryDocumentIds)
                if session.libraryDocumentIds is not None
                else None
            ),
            run_id=run_id,
            assistant_message_id=assistant_message_id,
            api=entry.api if entry is not None else "chat",
            tool_consent=consent,
            approval_policy=approval_policy,
            agent_snapshot=snapshot_agents,
        )
        run_fingerprint = durable_run_fingerprint(payload)
        payload["context"]["runFingerprint"] = run_fingerprint
        user_message = Message(
            id=user_message_id,
            sessionId=body.sessionId,
            userId=uid,
            role=MessageRole.user,
            content=run_input,
            status=MessageStatus.complete,
            agent=agent_attr,
            workflowRunId=run_id,
            workflowRunStatus="accepted",
            workflowRunFingerprint=run_fingerprint,
            workflowToolConsent=consent.grant if consent else None,
        )
        pending_assistant = Message(
            id=assistant_message_id,
            sessionId=body.sessionId,
            userId=uid,
            role=MessageRole.assistant,
            content="",
            status=MessageStatus.streaming,
            model=deployment.deploymentName,
            agent=agent_attr,
            workflowRunId=run_id,
            workflowRunStatus="pending",
            workflowRunFingerprint=run_fingerprint,
            workflowToolConsent=consent.grant if consent else None,
            workflowToolConsentState=consent,
        )
        owns_schedule, pending_assistant = await _claim_durable_run(
            repo,
            user_id=uid,
            user_message=user_message,
            pending_assistant=pending_assistant,
        )
        consent = pending_assistant.workflowToolConsentState
        if not owns_schedule:
            if pending_assistant.workflowRunStatus == "schedule_failed":
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Durable workflow scheduling previously failed.",
                )
            replay_status = (
                "cancelled" if pending_assistant.workflowConsentRevoked else
                "accepted"
                if pending_assistant.workflowRunStatus
                in {"accepted", "completed", "run_failed"}
                else (
                    "acceptance_unknown"
                    if pending_assistant.workflowRunStatus == "acceptance_unknown"
                    else "pending"
                )
            )
            retry_after, lease_expires_at = _scheduling_retry(pending_assistant)
            return JSONResponse(
                status_code=status.HTTP_202_ACCEPTED,
                content=WorkflowRunAcceptedResponse(
                    sessionId=body.sessionId,
                    runId=run_id,
                    idempotencyKey=idempotency_key,
                    status=replay_status,
                    retryAfterSeconds=retry_after,
                    leaseExpiresAt=lease_expires_at,
                    autoApproveTools=consent is not None,
                    toolConsent=consent.grant if consent else None,
                ).model_dump(mode="json"),
                headers=(
                    {"Retry-After": str(retry_after)}
                    if retry_after is not None
                    else None
                ),
            )

        try:
            await durable_service.schedule(payload, user_id=uid, run_id=run_id)
        except (DurableScheduleRejectedError, DurableWorkflowsUnavailableError) as exc:
            failed = pending_assistant.model_copy(
                update={
                    "status": MessageStatus.error,
                    "content": (
                        "The durable workflow could not be scheduled. Retry with a "
                        "new idempotency key after the service recovers."
                    ),
                    "workflowRunStatus": "schedule_failed",
                    "workflowScheduleLeaseToken": None,
                    "workflowScheduleLeaseExpiresAt": None,
                }
            )
            await repo.replace_message_if_workflow_status(
                uid,
                failed,
                expected_status="pending",
                expected_lease_token=pending_assistant.workflowScheduleLeaseToken,
            )
            await repo.touch_session(uid, session.id)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Durable workflow execution is temporarily unavailable.",
            ) from exc
        except DurableScheduleAcceptanceUnknownError:
            unknown = pending_assistant.model_copy(
                update={"workflowRunStatus": "acceptance_unknown"}
            )
            await repo.replace_message_if_workflow_status(
                uid,
                unknown,
                expected_status="pending",
                expected_lease_token=pending_assistant.workflowScheduleLeaseToken,
            )
            await repo.touch_session(uid, session.id)
            return JSONResponse(
                status_code=status.HTTP_202_ACCEPTED,
                content=WorkflowRunAcceptedResponse(
                    sessionId=body.sessionId,
                    runId=run_id,
                    idempotencyKey=idempotency_key,
                    status="acceptance_unknown",
                    retryAfterSeconds=1,
                    leaseExpiresAt=unknown.workflowScheduleLeaseExpiresAt,
                    autoApproveTools=consent is not None,
                    toolConsent=consent.grant if consent else None,
                ).model_dump(mode="json"),
                headers={"Retry-After": "1"},
            )
        accepted = pending_assistant.model_copy(
            update={
                "workflowRunStatus": "accepted",
                "workflowScheduleLeaseToken": None,
                "workflowScheduleLeaseExpiresAt": None,
            }
        )
        await repo.replace_message_if_workflow_status(
            uid,
            accepted,
            expected_status="pending",
            expected_lease_token=pending_assistant.workflowScheduleLeaseToken,
        )
        await repo.touch_session(uid, session.id)
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content=WorkflowRunAcceptedResponse(
                sessionId=body.sessionId,
                runId=run_id,
                idempotencyKey=idempotency_key,
                autoApproveTools=consent is not None,
                toolConsent=consent.grant if consent else None,
            ).model_dump(mode="json"),
        )

    run_id = _direct_run_id(uid, body.sessionId, workflow.name, body.idempotencyKey)
    user_message_id, assistant_message_id = durable_message_ids(run_id)
    consent = await consent_for(run_id)
    run_fingerprint = durable_run_fingerprint(_build_run_payload(
        workflow, user_id=uid, session_id=body.sessionId, run_input=run_input,
        model_id=model_id, deployment=deployment, correlation_id=correlation_id,
        tool_consent=consent, approval_policy=approval_policy,
        agent_snapshot=snapshot_agents,
    ))
    pending_assistant = Message(
        id=assistant_message_id, sessionId=body.sessionId, userId=uid,
        role=MessageRole.assistant, status=MessageStatus.streaming,
        model=deployment.deploymentName, agent=agent_attr,
        workflowRunId=run_id, workflowRunStatus="running",
        workflowRunFingerprint=run_fingerprint,
        workflowToolConsent=consent.grant if consent else None,
        workflowToolConsentState=consent,
    )
    claimed = await repo.claim_workflow_run_if_absent(
        uid,
        Message(
            id=user_message_id,
            createdAt=pending_assistant.createdAt - timedelta(microseconds=1),
            sessionId=body.sessionId,
            userId=uid,
            role=MessageRole.user,
            content=run_input,
            status=MessageStatus.complete,
            agent=agent_attr,
            workflowRunId=run_id, workflowRunStatus="accepted",
            workflowRunFingerprint=run_fingerprint,
            workflowToolConsent=consent.grant if consent else None,
        ),
        pending_assistant,
    )
    if not claimed:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Workflow run already exists.",
        )

    # Compose the caller's user agents over the curated catalog so a step can
    # reference either. The runner is total: it never raises, returning ok=False
    # with the failure text and the usage consumed so far.
    result = await run_workflow(
        workflow,
        run_input=run_input,
        composed=composed,
        deployment=deployment.deploymentName,
        gateway=gateway,
        registry=registry,
        executor=executor,
        capabilities=capability_builder_for_state(
            request.app.state,
            user_id=uid,
            session_id=body.sessionId,
            email=user.email,
            allowed_document_ids=(
                set(session.libraryDocumentIds)
                if session.libraryDocumentIds is not None
                else None
            ),
        ),
        correlation_id=correlation_id,
        approval_policy=approval_policy,
        tool_consent=consent.grant if consent else None,
        consent_checker=run_consent_checker(
            request.app.state, consent=consent, workflow=workflow, user_id=uid,
            run_id=run_id, session=session, assistant_message_id=assistant_message_id,
            email=user.email,
        ),
        tool_builder=lambda names, ctx: execution_tools_for_state(
            request.app.state, user_id=uid, tool_names=names, ctx=ctx,
        ),
        api=entry.api if entry is not None else "chat",
        model_id=model_id, pricing=metering.pricing,
        publication_builder=workflow_publication_builder(
            request.app.state, model_id=model_id, deployment=deployment, session=session,
        ),
    )

    assistant = Message(
        id=assistant_message_id,
        sessionId=body.sessionId,
        userId=uid,
        role=MessageRole.assistant,
        content=result.text,
        status=(
            MessageStatus.cancelled if result.cancelled else
            (MessageStatus.complete if result.ok else MessageStatus.error)
        ),
        model=deployment.deploymentName,
        agent=agent_attr,
        workflowRunId=run_id,
        workflowRunStatus=(
            "cancelled" if result.cancelled else ("completed" if result.ok else "run_failed")
        ),
        workflowConsentRevoked=result.cancelled,
        workflowRunFingerprint=run_fingerprint,
        workflowToolConsent=consent.grant if consent else None,
        workflowToolConsentState=consent,
        workflowStepReceipts=[step.receipt for step in result.steps if step.receipt is not None],
        steps=workflow_activity(result.steps),
        safety=workflow_safety(result.steps),
        executionReceipt=workflow_receipt(
            result, runtime=ReceiptRuntime(
                modelId=model_id, deployment=deployment.deploymentName,
                region=deployment.region, dataZone=deployment.dataZone,
                api=entry.api if entry is not None else "chat", agent=agent_attr,
                workflowConfigSha256=json_payload(workflow.model_dump(mode="json")).sha256,
            ),
            correlation_id=correlation_id, consent=consent.grant if consent else None, run_id=run_id,
        ),
    )
    assistant = await persist_run_message(repo, uid, assistant)

    # Meter accumulated usage as complete so consumed tokens count against quota
    # even when a late step failed (no fail-late-to-dodge-billing hole). Skip
    # entirely when the run failed before any model call (e.g. step 1's agent was
    # unknown/disabled/an orchestrator) — a zero-work failure must not consume a
    # request slot or pollute the usage ledger.
    if result.usage.calls > 0:
        await metering.record_completion(
            user_id=uid,
            session_id=body.sessionId,
            model_id=model_id,
            deployment=deployment,
            usage=result.usage,
            status="complete",
            agent=agent_attr,
            correlation_id=correlation_id,
        )

    await repo.touch_session(uid, session.id)
    return WorkflowRunResponse(
        sessionId=body.sessionId, ok=result.ok and not assistant.workflowConsentRevoked,
        message=assistant, autoApproveTools=consent is not None,
    )


class CancelWorkflowRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sessionId: str


class CancelWorkflowByKeyRequest(CancelWorkflowRunRequest):
    idempotencyKey: str = Field(min_length=8, max_length=128)


@router.post("/workflows/runs/{run_id}/cancel", response_model=WorkflowRunStatusResponse)
async def cancel_workflow_run(
    run_id: str,
    body: CancelWorkflowRunRequest,
    request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
) -> WorkflowRunStatusResponse:
    repo: SessionRepository = request.app.state.session_repo
    uid = user.internal_user_id
    await repo.get_session(uid, body.sessionId)
    if run_id.partition(":")[0] != uid:
        raise HTTPException(status_code=404, detail="Unknown run.")
    _, assistant_id = durable_message_ids(run_id)
    for _attempt in range(3):
        messages = await repo.list_messages(uid, body.sessionId)
        current = next(
            (item for item in messages if item.id == assistant_id and item.workflowRunId == run_id),
            None,
        )
        if current is None:
            raise HTTPException(status_code=404, detail="Unknown run.")
        current = current.model_copy(deep=True)
        if current.workflowConsentRevoked:
            return WorkflowRunStatusResponse(runId=run_id, status="TERMINATED", ok=False)
        if current.status is not MessageStatus.streaming:
            return WorkflowRunStatusResponse(
                runId=run_id,
                status="COMPLETED" if current.status is MessageStatus.complete else "FAILED",
                ok=current.status is MessageStatus.complete, text=current.content,
            )
        cancelled = current.model_copy(deep=True)
        cancelled.workflowConsentRevoked = True
        cancelled.workflowRunStatus = "cancelled"
        cancelled.status = MessageStatus.cancelled
        cancelled.workflowScheduleLeaseToken = None
        cancelled.workflowScheduleLeaseExpiresAt = None
        if not cancelled.content:
            cancelled.content = "Workflow cancelled. Already in-flight work may complete."
        if cancelled.executionReceipt is None:
            cancelled.executionReceipt = ExecutionReceipt(
                runtime=ReceiptRuntime(agent=cancelled.agent, deployment=cancelled.model),
                toolConsent=cancelled.workflowToolConsent,
            )
        cancelled.executionReceipt.status = "cancelled"
        cancelled.executionReceipt.partial = True
        if await repo.replace_message_if_workflow_status(
            uid, cancelled, expected_status=current.workflowRunStatus or "pending",
            expected_lease_token=current.workflowScheduleLeaseToken,
            expected_message=current,
        ):
            await repo.touch_session(uid, body.sessionId)
            return WorkflowRunStatusResponse(
                runId=run_id, status="TERMINATED", ok=False,
                text=cancelled.content,
            )
    raise HTTPException(
        status_code=409, detail="Run changed concurrently; reload and retry cancellation.",
    )


@router.post("/workflows/{name}/cancel", response_model=WorkflowRunStatusResponse)
async def cancel_direct_workflow_by_key(
    name: str,
    body: CancelWorkflowByKeyRequest,
    request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
) -> WorkflowRunStatusResponse:
    """Address an active direct run before its synchronous response is available.

    The key must be supplied on the original run request. A 404 before the run
    has persisted its pending row is not a cancellation acknowledgement.
    """
    return await cancel_workflow_run(
        run_id=_direct_run_id(user.internal_user_id, body.sessionId, name, body.idempotencyKey),
        body=CancelWorkflowRunRequest(sessionId=body.sessionId),
        request=request, user=user,
    )


@router.get("/workflows/runs/{run_id}", response_model=WorkflowRunStatusResponse)
async def get_workflow_run(
    request: Request,
    run_id: str,
    session_id: str | None = Query(default=None, alias="sessionId"),
    user: AuthenticatedUser = Depends(get_current_user),
) -> WorkflowRunStatusResponse:
    """Poll a durable run started with ``durable: true``.

    The run's assistant message lands in the session like any other turn when it
    completes; this endpoint exists so a caller can tell "still running" apart
    from "finished and failed" without diffing the transcript.
    """
    if session_id is not None:
        messages = await request.app.state.session_repo.list_messages(
            user.internal_user_id, session_id,
        )
        _, assistant_id = durable_message_ids(run_id)
        message = next(
            (item for item in messages if item.id == assistant_id and item.workflowRunId == run_id),
            None,
        )
        if message is None:
            raise HTTPException(status_code=404, detail="Unknown run.")
        if message.workflowConsentRevoked:
            return WorkflowRunStatusResponse(
                runId=run_id, status="TERMINATED", ok=False, text=message.content,
            )
    durable = getattr(request.app.state, "durable_workflows", None)
    if durable is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Durable workflow execution is not enabled on this deployment.",
        )
    try:
        state = await durable.get_status(run_id, user_id=user.internal_user_id)
    except DurableWorkflowsUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Durable workflow execution is temporarily unavailable.",
        ) from exc
    if state is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Unknown run."
        )
    return WorkflowRunStatusResponse(
        runId=state.runId,
        status=state.status,
        ok=state.ok,
        text=state.text,
        error=state.error,
    )
