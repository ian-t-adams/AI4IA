"""Streaming lifecycle and terminal persistence for the chat route."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import aclosing
from typing import Any

from ..agents.activity import persisted_run_trace, persisted_trace, serialize_step
from ..agents.approvals import (
    ApprovalDraft,
    PendingToolApproval,
    mint_pending_approval,
)
from ..agents.receipt import ReceiptDraft
from ..agents.runtime import AgentRunCancelled, AgentRunFailed, AgentRunPaused, AgentRunResult, AgentStep
from ..agents.chat_continuation import ChatContinuationController
from ..sessions.chat_continuation import ChatContinuationError
from ..auth.base import AuthenticatedUser
from ..catalog import DeploymentOption
from ..chat_timing import current_chat_timing
from ..citations import RetrievedSource, attest_message
from ..gateway.client import ClaudeMessagesError, ModelGatewayClient, ModelGatewayError
from ..memory.service import MemoryServiceProtocol
from ..receipts import ExecutionReceipt
from ..safety import (
    MessageSafety,
    attributed_safety,
    merge_safety,
)
from ..sessions.models import (
    ActivityStep,
    Message,
    MessageAttachment,
    MessageRole,
    MessageStatus,
)
from ..sessions.repository import SessionRepository
from ..usage.models import TokenUsage
from ..usage.service import UsageService

logger = logging.getLogger(__name__)

CHAT_COMPLETION_FAILED = "Chat completion failed."
INCOMPLETE_RESPONSE_FALLBACK = (
    "The model response ended before it produced a complete answer."
)
AGENT_EVENT_QUEUE_MAXSIZE = 32


def _stream_metadata(
    user_message_id: str | None,
    assistant_message_id: str,
    sources: list[RetrievedSource] | None = None,
    continuation_content: str | None = None,
) -> str:
    metadata: dict[str, object] = {
        "userMessageId": user_message_id,
        "assistantMessageId": assistant_message_id,
    }
    if continuation_content is not None:
        metadata["content"] = continuation_content
    # The span registry is minted before the model runs, so it can ride the very
    # first frame: the browser can then mark citations as they stream in rather
    # than showing raw tokens until the durable row is refetched. Omitted
    # entirely on an unattested turn, which keeps the base frame byte-identical
    # to what it has always been.
    if sources is not None:
        metadata["sources"] = [s.model_dump(mode="json") for s in sources]
    return f"data: {json.dumps({'metadata': metadata})}\n\n"


def _has_gateway_stream_error(raw: str) -> bool:
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return False
    return isinstance(payload, dict) and bool(payload.get("error"))


def _mint_approval_events(
    assistant: Message, drafts: Sequence[ApprovalDraft]
) -> list[dict[str, object]]:
    """Attach durable pending-approval records to ``assistant`` and return the
    client payloads (record + its one-time grant).

    Splitting mint from persist is the point: the record that lands in Cosmos
    carries only ``grantHash``, while the grant itself exists solely in the
    payload returned to the caller, once. Nothing else can reconstruct it.
    """
    if not drafts:
        return []
    records: list[PendingToolApproval] = []
    events: list[dict[str, object]] = []
    for draft in drafts:
        record, grant = mint_pending_approval(draft)
        records.append(record)
        events.append({**record.model_dump(mode="json"), "grant": grant})
    assistant.pendingApprovals = records
    return events


async def _persist_terminal_assistant(
    repo: SessionRepository,
    user_id: str,
    assistant: Message,
    continuation: ChatContinuationController | None = None,
) -> bool:
    # Single choke point for every streaming terminal write, which is why the
    # citation attestation happens here: the answer's text is final, and both the
    # agentic and plain streaming generators funnel through this one call rather
    # than each remembering to attest. Idempotent and a no-op on an unattested
    # turn (see ai4ia_api.citations).
    attest_message(assistant)
    timing = current_chat_timing()
    operation = (
        continuation.persist_result() if continuation is not None
        else repo.upsert_message(user_id, assistant)
    )
    if timing is not None:
        operation = timing.measure_persistence(operation)
    write = asyncio.create_task(operation)
    try:
        await asyncio.shield(write)
        return True
    except asyncio.CancelledError:
        try:
            await write
        except Exception:  # noqa: BLE001 - cancellation path retries terminal state
            logger.exception("Failed to persist assistant message %s", assistant.id)
        raise
    except Exception:  # noqa: BLE001 - converted to an explicit stream failure
        logger.exception("Failed to persist assistant message %s", assistant.id)
        return False


async def _persist_nonstream_failure(
    *,
    repo: SessionRepository,
    metering: UsageService,
    user: AuthenticatedUser,
    session_id: str,
    model_id: str,
    deployment: DeploymentOption,
    agent_name: str | None,
    correlation_id: str,
    usage: TokenUsage,
    content: str = "",
    steps: list[ActivityStep] | None = None,
    sources: list[RetrievedSource] | None = None,
    attachments: list[MessageAttachment] | None = None,
    receipt: ExecutionReceipt | None = None,
    safety_provider: str | None = None,
    safety: MessageSafety | None = None,
    cancelled: bool = False,
    continuation: ChatContinuationController | None = None,
) -> Message:
    """Persist and meter a terminal error/cancellation for an accepted non-streaming turn."""
    assistant = Message(
        sessionId=session_id,
        userId=user.internal_user_id,
        role=MessageRole.assistant,
        content=content,
        status=MessageStatus.cancelled if cancelled else MessageStatus.error,
        model=deployment.deploymentName,
        agent=agent_name,
        attachments=attachments or [],
        steps=steps,
        sources=sources,
        executionReceipt=receipt,
        # A failed turn never got annotations back, and silently omitting the
        # panel would read as "nothing was flagged". Say so explicitly instead.
        safety=attributed_safety(safety, safety_provider),
    )
    attest_message(assistant)
    if continuation is not None:
        assistant.id = continuation.assistant.id
        assistant.chatContinuation = continuation.state
        assistant.pendingApprovals = continuation.assistant.pendingApprovals
        continuation.assistant = assistant
    timing = current_chat_timing()
    operation = (
        continuation.persist_result() if continuation is not None
        else repo.add_message(user.internal_user_id, assistant)
    )
    await (timing.measure_persistence(operation) if timing is not None else operation)
    await metering.record_completion(
        user_id=user.internal_user_id,
        session_id=session_id,
        model_id=model_id,
        deployment=deployment,
        usage=usage,
        status="cancelled" if cancelled else "error",
        agent=agent_name,
        correlation_id=correlation_id,
        timing=timing,
    )
    return assistant


async def _stream_with_placeholder(
    *,
    repo: SessionRepository,
    user_id: str,
    assistant: Message,
    events: AsyncGenerator[str, None],
    continuation: ChatContinuationController | None = None,
) -> AsyncGenerator[str, None]:
    """Own placeholder persistence within the response iterator lifecycle."""
    placeholder_persisted = False
    try:
        timing = current_chat_timing()
        operation = (
            continuation.initialize() if continuation is not None
            else repo.add_message(user_id, assistant)
        )
        if timing is not None:
            operation = timing.measure_persistence(operation)
        write = asyncio.create_task(operation)
        try:
            await asyncio.shield(write)
            placeholder_persisted = True
        except asyncio.CancelledError:
            try:
                await write
                placeholder_persisted = True
            except Exception:  # noqa: BLE001 - no row exists to finalize
                logger.exception(
                    "Failed to persist assistant placeholder %s", assistant.id
                )
            raise
        except Exception:  # noqa: BLE001 - headers are already committed
            logger.exception("Failed to persist assistant placeholder %s", assistant.id)
            payload = {
                "error": "The reply could not be initialized.",
                "persistenceFailed": True,
            }
            yield f"data: {json.dumps(payload)}\n\n"
            return
        async for event in events:
            yield event
    finally:
        await events.aclose()
        if placeholder_persisted and assistant.status is MessageStatus.streaming:
            assistant.status = MessageStatus.cancelled
            await _persist_terminal_assistant(repo, user_id, assistant, continuation)


# Live activity + final answer for an agentic (tool-using) turn. Runs the turn as
# a shielded task and forwards its step trace live as ``{"step": {...}}`` SSE
# events (older clients that only read ``choices[0].delta.content`` ignore them).
#
# With ``stream_tokens`` the turn's assistant text is forwarded the same way, as
# ordinary content deltas, interleaved with those step events — so a tool-using
# turn shows text and "running X" while it works instead of going silent for a
# whole model round trip (audit finding P1-16). What was streamed is then exactly
# what is persisted, so a reloaded conversation matches what the user watched
# arrive; a partially-streamed turn that is cancelled or fails keeps its partial
# text on the row, the way the plain (non-tool) streaming path already does.
#
# Without ``stream_tokens`` the generator behaves as before: nothing but steps
# until the run finishes, then a single content delta. That is the kill switch's
# job — one flag, one branch, and the pre-change bytes on the wire.
#
# Either way the terminal row is durably persisted BEFORE ``[DONE]``, and any
# approval prompts ride out after that write and before ``[DONE]``.
async def _agentic_stream(
    *,
    assistant: Message,
    run: Callable[..., Awaitable[AgentRunResult]],
    repo: SessionRepository,
    memory: MemoryServiceProtocol,
    metering: UsageService,
    user: AuthenticatedUser,
    session_id: str,
    model_id: str,
    deployment: DeploymentOption,
    agent_name: str | None,
    correlation_id: str,
    content_for_model: str,
    user_message_id: str,
    extra_usage: list[TokenUsage] | None = None,
    fallback: Callable[
        [], Awaitable[tuple[str, TokenUsage, MessageSafety | None, bool]]
    ]
    | None = None,
    get_attachments: Callable[[], list[MessageAttachment]] | None = None,
    get_approval_drafts: Callable[[], list[ApprovalDraft]] | None = None,
    stream_tokens: bool = False,
    receipt_draft: ReceiptDraft | None = None,
    safety_provider: str | None = None,
    continuation: ChatContinuationController | None = None,
) -> AsyncGenerator[str, None]:
    """Stream an agent run and own its terminal persistence lifecycle."""
    queue: asyncio.Queue[object] = asyncio.Queue(maxsize=AGENT_EVENT_QUEUE_MAXSIZE)
    sentinel = object()
    backpressure_logged = False
    observed_steps: list[AgentStep] = []
    sent_media: set[str] = set()
    runner_result: AgentRunResult | None = None
    runner_cancelled = False

    async def enqueue(item: object) -> None:
        nonlocal backpressure_logged
        if queue.full() and not backpressure_logged:
            backpressure_logged = True
            logger.info(
                "chat.agent_stream_backpressure",
                extra={
                    "session_id": session_id,
                    "correlation_id": correlation_id,
                    "queue_maxsize": AGENT_EVENT_QUEUE_MAXSIZE,
                },
            )
        await queue.put(item)

    async def on_step(step: AgentStep) -> None:
        if step.kind not in {"tool_start", "final"}:
            observed_steps.append(step)
        view = serialize_step(step)
        if view is not None:
            await enqueue(("step", view))
        # Only the owner-bound sink can supply artifacts, never model prose or step previews.
        if step.kind in {"delegate", "tool_result"} and get_attachments is not None:
            for attachment in get_attachments():
                if attachment.kind in {"image", "video_draft"} and attachment.id not in sent_media:
                    await enqueue(("mediaAttachment", attachment))
                    sent_media.add(attachment.id)

    async def on_delta(text: str) -> None:
        if text:
            await enqueue(("delta", text))

    async def runner() -> tuple[AgentRunResult | None, Exception | None]:
        nonlocal runner_result, runner_cancelled
        try:
            completed = await (
                run(on_step, on_delta) if stream_tokens else run(on_step)
            )
            runner_result = completed
            await enqueue(("result", completed))
            return completed, None
        except AgentRunCancelled as exc:
            runner_result = exc.partial
            runner_cancelled = True
            raise
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - surfaced below; never crashes the response
            await enqueue(("error", exc))
            return None, exc
        finally:
            current = asyncio.current_task()
            if current is None or current.cancelling() == 0:
                await enqueue(sentinel)

    task = asyncio.create_task(runner())
    final = MessageStatus.complete
    total_usage = TokenUsage.empty()
    content = ""
    streamed_text = continuation.previous_content if continuation is not None else ""
    persisted: list[ActivityStep] | None = None
    remembered = False
    terminal_persisted = False
    response_incomplete = False
    # Hoisted above the try so every terminal path — including a cancellation
    # that lands on the very first yield — can build a receipt from whatever the
    # run had produced. A receipt that only existed on the happy path would be
    # missing from precisely the turns most worth reviewing.
    result: AgentRunResult | None = None
    run_error: Exception | None = None
    attempted_iterations = 0
    fallback_usage = TokenUsage.empty()

    def finalize_provenance(status: str, *, partial: bool) -> None:
        """Attach the turn's receipt and safety-coverage record before persisting.

        Total over whatever this generator holds: a run that failed contributes
        its ``AgentRunFailed.partial``, a run that never reported contributes
        nothing but the draft's own prompt/context/runtime facts. Called
        immediately before each terminal write so every streaming outcome —
        complete, error, cancelled, fallback — persists the same shape.
        """
        source: AgentRunResult | None = (
            run_error.partial if isinstance(run_error, AgentRunFailed) else result
        )
        # Preserve every annotation the model iterations returned; if none came
        # back, record that coverage gap explicitly. Re-attribute a fallback
        # assessment too so streamed and non-streamed provider labels match.
        assistant.safety = attributed_safety(
            assistant.safety
            or (source.safety if source is not None else None),
            safety_provider,
        )
        if receipt_draft is None:
            return
        if source is not None and source.model_evidence is not None:
            receipt_draft.model_evidence = source.model_evidence
        request_history = (
            list(source.model_requests)
            if source is not None
            else [receipt_draft.prompt_messages]
        )
        if attempted_iterations > len(request_history):
            request_history.append(receipt_draft.prompt_messages)
        assistant.executionReceipt = receipt_draft.build(
            steps=source.steps if source is not None else observed_steps,
            iterations=max(
                attempted_iterations,
                source.iterations if source is not None else 0,
            ),
            status=status,  # pyright: ignore[reportArgumentType]
            partial=partial,
            approvals_requested=len(assistant.pendingApprovals or []),
            dropped_history_messages=(
                source.dropped_context_messages if source is not None else 0
            ),
            offered=source.offered_tools if source is not None else None,
            prompt_messages=source.effective_prompt if source is not None else None,
            model_requests=request_history,
            usage=total_usage,
            safety=assistant.safety,
            delegations=source.delegations if source is not None else None,
        )

    try:
        yield _stream_metadata(
            user_message_id, assistant.id, assistant.sources,
            continuation.previous_content if continuation is not None and continuation.restored is not None else None,
        )
        while True:
            item = await queue.get()
            if item is sentinel:
                break
            assert isinstance(item, tuple)
            kind, payload = item
            if kind == "step":
                yield f"data: {json.dumps({'step': payload.model_dump(exclude_none=True)})}\n\n"
            elif kind == "mediaAttachment":
                yield f"data: {json.dumps({'mediaAttachment': payload.model_dump(mode='json')})}\n\n"
            elif kind == "delta":
                # Track what was actually put on the wire, not what the runtime
                # says it produced: on a disconnect mid-turn this is the only
                # honest answer to "what did the user receive?", and it is what
                # the finally block persists.
                streamed_text += payload
                content = streamed_text
                timing = current_chat_timing()
                if timing is not None:
                    timing.mark_first_content()
                yield f"data: {json.dumps({'choices': [{'delta': {'content': payload}}]})}\n\n"
            elif kind == "result":
                assert isinstance(payload, AgentRunResult)
                result = payload
                attempted_iterations = max(attempted_iterations, result.iterations)
            elif kind == "error":
                run_error = payload
                if isinstance(run_error, AgentRunFailed):
                    attempted_iterations = max(
                        attempted_iterations,
                        run_error.partial.iterations,
                    )
                elif isinstance(run_error, ModelGatewayError):
                    attempted_iterations = max(attempted_iterations, 1)

        if runner_cancelled:
            final = MessageStatus.cancelled
            result = runner_result
            return

        if isinstance(run_error, ModelGatewayError):
            total_usage = total_usage.add(TokenUsage.parse(None))

        if isinstance(run_error, AgentRunFailed):
            partial = run_error.partial
            total_usage = partial.usage
            for extra in extra_usage or []:
                total_usage = total_usage.add(extra)
            persisted = persisted_run_trace(partial) or None
            content = streamed_text if streamed_text else partial.text
            raise run_error.cause
        if isinstance(run_error, ClaudeMessagesError):
            raise run_error

        paused = isinstance(run_error, AgentRunPaused)
        if paused:
            result = run_error.partial
            run_error = None
        if run_error is not None and continuation is not None and continuation.restored is not None:
            raise run_error

        # ``pending_delta`` is the text still owed to the client. Under streaming
        # that is normally nothing (it already went out increment by increment);
        # without streaming it is the whole answer, exactly as before.
        pending_delta = ""
        if paused and result is not None:
            content = streamed_text or result.text
            if not content.strip():
                content = "Review the pending tool call to continue."
                pending_delta = content
            total_usage = result.usage
            for extra in extra_usage or []:
                total_usage = total_usage.add(extra)
            persisted = persisted_run_trace(result) or None
        elif result is not None and ((result.text or "").strip() or result.incomplete):
            response_incomplete = result.incomplete
            if result.incomplete and not (result.text or "").strip():
                pending_delta = (
                    f"\n\n{INCOMPLETE_RESPONSE_FALLBACK}"
                    if streamed_text.strip()
                    else INCOMPLETE_RESPONSE_FALLBACK
                )
                content = f"{streamed_text}{pending_delta}"
            else:
                if continuation is not None and not result.streamed_text:
                    pending_delta = ("\n\n" if streamed_text.strip() else "") + result.text
                    content = streamed_text + pending_delta
                else:
                    content = streamed_text if streamed_text.strip() else result.text
                    pending_delta = "" if streamed_text.strip() else content
            total_usage = result.usage
            for extra in extra_usage or []:
                total_usage = total_usage.add(extra)
            persisted = persisted_run_trace(result) or None
        elif fallback is not None:
            # Empty (or failed) tool turn: complete the answer with a plain call so
            # the turn never dead-ends. The steps that did run are still shown, and
            # anything already streamed is kept rather than retracted — the user
            # cannot un-see it.
            if isinstance(run_error, ModelGatewayError):
                logger.warning(
                    "agentic stream gateway run failed; using fallback",
                    extra={
                        "ai4ia_gateway_status": run_error.status_code,
                        "ai4ia_correlation_id": correlation_id,
                    },
                )
            elif run_error is not None:
                logger.warning(
                    "agentic stream run failed; using fallback",
                    extra={"ai4ia_correlation_id": correlation_id},
                )
            if result is not None:
                total_usage = total_usage.add(result.usage)
                for extra in extra_usage or []:
                    total_usage = total_usage.add(extra)
                persisted = persisted_run_trace(result) or None
            try:
                fallback_call_index = attempted_iterations + 1
                if receipt_draft is not None and result is not None and result.model_evidence is not None:
                    receipt_draft.model_evidence = result.model_evidence
                fb_text, fb_usage, fb_safety, fb_incomplete = await fallback()
                fallback_usage = fb_usage
            except ModelGatewayError:
                fallback_usage = TokenUsage.parse(None)
                total_usage = total_usage.add(TokenUsage.parse(None))
                raise
            response_incomplete = fb_incomplete
            if fb_incomplete and not fb_text.strip():
                fb_text = INCOMPLETE_RESPONSE_FALLBACK
            pending_delta = f"\n\n{fb_text}" if streamed_text.strip() else fb_text
            content = f"{streamed_text}{pending_delta}" if streamed_text.strip() else fb_text
            total_usage = total_usage.add(fb_usage)
            attempted_iterations = fallback_call_index
            if fb_safety is not None:
                tagged_fallback = fb_safety.model_copy(deep=True)
                for signal in tagged_fallback.signals:
                    signal.modelCall = fallback_call_index
                assistant.safety = merge_safety(
                    result.safety if result is not None else None,
                    tagged_fallback,
                )
        elif streamed_text.strip():
            # Streamed text but no reported final answer and no fallback: keep what
            # the user saw rather than persisting an empty row over it.
            content = streamed_text
            if result is not None:
                total_usage = result.usage
                for extra in extra_usage or []:
                    total_usage = total_usage.add(extra)
                persisted = persisted_run_trace(result) or None
        elif run_error is not None:
            raise run_error

        assistant.content = content
        assistant.status = final
        assistant.steps = persisted
        if get_attachments is not None:
            assistant.attachments = get_attachments()
        # Mint BEFORE the terminal write so the durable record and the message it
        # belongs to land in one upsert, but hand the grants to the client only
        # AFTER that write succeeds — a grant whose record was never saved would
        # be unredeemable, and worse, would look approvable to the user.
        approval_events = (
            continuation.approval_events if continuation is not None else
            _mint_approval_events(assistant, get_approval_drafts())
            if get_approval_drafts is not None
            else []
        )
        if pending_delta:
            timing = current_chat_timing()
            if timing is not None:
                timing.mark_first_content()
            yield f"data: {json.dumps({'choices': [{'delta': {'content': pending_delta}}]})}\n\n"
        finalize_provenance(
            "incomplete" if response_incomplete else "complete",
            partial=response_incomplete or paused,
        )
        terminal_persisted = await _persist_terminal_assistant(
            repo, user.internal_user_id, assistant, continuation
        )
        if not terminal_persisted:
            yield f"data: {json.dumps({'error': 'The reply could not be saved.', 'persistenceFailed': True})}\n\n"
        else:
            if approval_events:
                yield f"data: {json.dumps({'approvals': approval_events})}\n\n"
            yield "data: [DONE]\n\n"
    except ModelGatewayError as exc:
        final = MessageStatus.error
        assistant.content = content
        assistant.status = final
        assistant.steps = persisted
        if get_attachments is not None:
            assistant.attachments = get_attachments()
        finalize_provenance("error", partial=True)
        terminal_persisted = await _persist_terminal_assistant(
            repo, user.internal_user_id, assistant, continuation
        )
        detail = (
            CHAT_COMPLETION_FAILED
            if terminal_persisted
            else "The failed reply could not be saved."
        )
        error_payload: dict[str, object] = {"error": detail}
        if isinstance(exc, ClaudeMessagesError):
            error_payload.update(_gateway_stream_error(exc, detail, terminal_persisted))
        if not terminal_persisted:
            error_payload["persistenceFailed"] = True
        yield f"data: {json.dumps(error_payload)}\n\n"
    except Exception as exc:
        final = MessageStatus.error
        assistant.content = content
        assistant.status = final
        assistant.steps = persisted
        if get_attachments is not None:
            assistant.attachments = get_attachments()
        finalize_provenance("error", partial=True)
        terminal_persisted = await _persist_terminal_assistant(
            repo, user.internal_user_id, assistant, continuation
        )
        error_payload = {
            "error": exc.detail if isinstance(exc, ChatContinuationError) else CHAT_COMPLETION_FAILED
        }
        if not terminal_persisted:
            error_payload = {
                "error": "The failed reply could not be saved.",
                "persistenceFailed": True,
            }
        yield f"data: {json.dumps(error_payload)}\n\n"
    except (asyncio.CancelledError, GeneratorExit):
        if not terminal_persisted:
            final = MessageStatus.cancelled
        raise
    finally:
        if not task.done():
            task.cancel()
        recovered_result: AgentRunResult | None = None
        recovered_error: Exception | None = None
        try:
            recovered_result, recovered_error = await task
        except asyncio.CancelledError:
            pass
        if result is None and (recovered_result is not None or runner_result is not None):
            result = recovered_result or runner_result
        if run_error is None and recovered_error is not None:
            run_error = recovered_error
        recovered_source = (
            run_error.partial
            if isinstance(run_error, AgentRunFailed)
            else result
        )
        if total_usage.calls == 0 and recovered_source is not None:
            total_usage = recovered_source.usage
            for extra in extra_usage or []:
                total_usage = total_usage.add(extra)
        if persisted is None and recovered_source is not None:
            persisted = persisted_run_trace(recovered_source) or None
        if not terminal_persisted:
            assistant.content = content
            assistant.status = final
            assistant.steps = persisted or persisted_trace(observed_steps) or None
            if get_attachments is not None:
                assistant.attachments = get_attachments()
            finalize_provenance(
                "cancelled" if final is MessageStatus.cancelled else "error",
                partial=final is not MessageStatus.complete,
            )
            await _persist_terminal_assistant(repo, user.internal_user_id, assistant, continuation)
        _status_map = {
            MessageStatus.complete: "complete",
            MessageStatus.cancelled: "cancelled",
            MessageStatus.error: "error",
        }
        try:
            metered_usage = total_usage
            if continuation is not None and recovered_source is not None:
                metered_usage = recovered_source.segment_usage
                for trace in recovered_source.delegations:
                    if not trace.metered_separately:
                        metered_usage = metered_usage.add(trace.segment_usage)
                metered_usage = metered_usage.add(fallback_usage)
            if continuation is None or metered_usage.calls:
                await asyncio.shield(
                    metering.record_completion(
                        user_id=user.internal_user_id,
                        session_id=session_id,
                        model_id=model_id,
                        deployment=deployment,
                        usage=metered_usage,
                        status=_status_map.get(
                            final if terminal_persisted else MessageStatus.error,
                            "error",
                        ),  # pyright: ignore[reportArgumentType]
                        agent=agent_name,
                        correlation_id=correlation_id,
                        timing=current_chat_timing(),
                    )
                )
        except Exception:  # noqa: BLE001 - metering must never break a turn
            logger.warning("usage metering failed for %s", assistant.id, exc_info=True)
        if (
            final == MessageStatus.complete
            and terminal_persisted
            and content.strip()
            and not response_incomplete
            and not remembered
            and (continuation is None or continuation.state.status == "complete")
        ):
            remembered = True
            await asyncio.shield(
                memory.remember(user.internal_user_id, session_id, content_for_model)
            )


def _shared_gateway_call_options(
    deployment: DeploymentOption, *, eligible: bool, consumer_mode: str,
) -> dict[str, Any]:
    options: dict[str, Any] = {"shared_gateway_eligible": eligible}
    if consumer_mode != "thin":
        options["shared_gateway_sku"] = deployment.sku
    return options


def _gateway_stream_error(
    exc: ModelGatewayError, detail: str, persisted: bool,
) -> dict[str, object]:
    throttled = exc.shared_throttling_message
    if throttled is None:
        return {"error": exc.detail if persisted and isinstance(exc, ClaudeMessagesError) else detail}
    payload: dict[str, object] = {
        "error": throttled if persisted else f"{throttled} {detail}",
        "status": 429,
    }
    if exc.retry_after_seconds is not None:
        payload["retryAfterSeconds"] = exc.retry_after_seconds
    return payload


async def _plain_gateway_stream(
    *,
    assistant: Message,
    user_message_id: str,
    gateway: ModelGatewayClient,
    deployment: DeploymentOption,
    messages: list[dict],
    params: dict,
    correlation_id: str,
    api: str,
    repo: SessionRepository,
    memory: MemoryServiceProtocol,
    metering: UsageService,
    user: AuthenticatedUser,
    session_id: str,
    model_id: str,
    agent_name: str | None,
    content_for_model: str,
    receipt_draft: ReceiptDraft | None = None,
    safety_provider: str | None = None,
    prepare_model_context: Callable[[list[dict]], Awaitable[None]] | None = None,
    shared_gateway_enabled: bool = False,
    shared_gateway_consumer_mode: str = "legacy",
) -> AsyncGenerator[str, None]:
    """Stream a plain gateway call and own its terminal lifecycle."""
    parts: list[str] = []
    final = MessageStatus.complete
    saw_done = False
    stream_usage: dict | None = None
    stream_safety: MessageSafety | None = None
    stream_incomplete = False
    terminal_persisted = False

    def finalize_provenance(status: str, *, partial: bool) -> None:
        """Attach the turn's receipt and safety-coverage record.

        A plain turn offers no tools and makes exactly one model call, so its
        receipt is the prompt/context snapshot plus the runtime — which is
        precisely the evidence that was previously unavailable for the most
        common kind of turn in the app.
        """
        assistant.safety = attributed_safety(
            assistant.safety,
            safety_provider,
        )
        if receipt_draft is not None:
            assistant.executionReceipt = receipt_draft.build(
                iterations=1,
                status=status,  # pyright: ignore[reportArgumentType]
                partial=partial,
                usage=TokenUsage.parse(stream_usage),
                safety=assistant.safety,
            )

    try:
        yield _stream_metadata(user_message_id, assistant.id, assistant.sources)
        if prepare_model_context is not None:
            await prepare_model_context(messages)
        shared_gateway_options: dict[str, Any] = {}
        if shared_gateway_enabled:
            shared_gateway_options = _shared_gateway_call_options(
                deployment, eligible=api in {"chat", "responses"},
                consumer_mode=shared_gateway_consumer_mode,
            )
        stream = gateway.stream(
            deployment=deployment.deploymentName,
            messages=messages,
            params=params,
            correlation_id=correlation_id,
            api=api,
            **shared_gateway_options,
        )
        if receipt_draft is not None and receipt_draft.model_evidence is not None:
            stream = receipt_draft.model_evidence.observe_stream(stream)
        async with aclosing(stream) as chunks:
            async for chunk in chunks:
                if chunk.usage is not None:
                    stream_usage = chunk.usage
                if chunk.safety is not None:
                    # Prompt verdicts arrive on an early chunk and completion
                    # verdicts on a later one, so the full picture only exists
                    # after merging across the stream.
                    stream_safety = merge_safety(stream_safety, chunk.safety)
                    assistant.safety = stream_safety
                if chunk.raw and _has_gateway_stream_error(chunk.raw):
                    final = MessageStatus.error
                    assistant.content = "".join(parts)
                    assistant.status = final
                    finalize_provenance("error", partial=True)
                    terminal_persisted = await _persist_terminal_assistant(
                        repo, user.internal_user_id, assistant
                    )
                    error_payload: dict[str, object] = {"error": "Model stream failed."}
                    if not terminal_persisted:
                        error_payload = {
                            "error": "The failed reply could not be saved.",
                            "persistenceFailed": True,
                        }
                    yield f"data: {json.dumps(error_payload)}\n\n"
                    return
                if chunk.delta:
                    parts.append(chunk.delta)
                    timing = current_chat_timing()
                    if timing is not None:
                        timing.mark_first_content()
                if chunk.done:
                    stream_incomplete = chunk.incomplete
                    saw_done = True
                    break
                if chunk.raw:
                    yield f"data: {chunk.raw}\n\n"
        if not saw_done:
            final = MessageStatus.error
        if stream_incomplete and not "".join(parts).strip():
            parts.append(INCOMPLETE_RESPONSE_FALLBACK)
            yield f"data: {json.dumps({'choices': [{'delta': {'content': INCOMPLETE_RESPONSE_FALLBACK}}]})}\n\n"
        assistant.content = "".join(parts)
        assistant.status = final
        finalize_provenance(
            (
                "incomplete"
                if stream_incomplete
                else "complete"
                if saw_done
                else "error"
            ),
            partial=stream_incomplete or not saw_done,
        )
        terminal_persisted = await _persist_terminal_assistant(
            repo, user.internal_user_id, assistant
        )
        if not terminal_persisted:
            yield f"data: {json.dumps({'error': 'The reply could not be saved.', 'persistenceFailed': True})}\n\n"
        elif saw_done:
            yield "data: [DONE]\n\n"
        else:
            yield f"data: {json.dumps({'error': 'Stream ended unexpectedly.'})}\n\n"
    except ModelGatewayError as exc:
        final = MessageStatus.error
        assistant.content = "".join(parts)
        assistant.status = final
        finalize_provenance("error", partial=True)
        terminal_persisted = await _persist_terminal_assistant(
            repo, user.internal_user_id, assistant
        )
        detail = (
            CHAT_COMPLETION_FAILED
            if terminal_persisted
            else "The failed reply could not be saved."
        )
        error_payload = _gateway_stream_error(exc, detail, terminal_persisted)
        if not terminal_persisted:
            error_payload["persistenceFailed"] = True
        yield f"data: {json.dumps(error_payload)}\n\n"
    except Exception:
        final = MessageStatus.error
        assistant.content = "".join(parts)
        assistant.status = final
        finalize_provenance("error", partial=True)
        terminal_persisted = await _persist_terminal_assistant(
            repo, user.internal_user_id, assistant
        )
        error_payload = {"error": CHAT_COMPLETION_FAILED}
        if not terminal_persisted:
            error_payload = {
                "error": "The failed reply could not be saved.",
                "persistenceFailed": True,
            }
        yield f"data: {json.dumps(error_payload)}\n\n"
    except (asyncio.CancelledError, GeneratorExit):
        if not terminal_persisted:
            final = MessageStatus.cancelled
        raise
    finally:
        assistant.content = "".join(parts)
        assistant.status = final
        if not terminal_persisted:
            finalize_provenance(
                "cancelled" if final is MessageStatus.cancelled else "error",
                partial=final is not MessageStatus.complete,
            )
            await _persist_terminal_assistant(repo, user.internal_user_id, assistant)
        # Meter the turn (best-effort, shielded so a client disconnect still
        # records it). Non-complete turns are recorded as non-billable status
        # rows; record_completion gates billability on status == "complete".
        _status_map = {
            MessageStatus.complete: "complete",
            MessageStatus.cancelled: "cancelled",
            MessageStatus.error: "error",
        }
        try:
            await asyncio.shield(
                metering.record_completion(
                    user_id=user.internal_user_id,
                    session_id=session_id,
                    model_id=model_id,
                    deployment=deployment,
                    usage=TokenUsage.parse(stream_usage),
                    status=_status_map.get(
                        final if terminal_persisted else MessageStatus.error,
                        "error",
                    ),  # pyright: ignore[reportArgumentType]
                    agent=agent_name,
                    correlation_id=correlation_id,
                    timing=current_chat_timing(),
                )
            )
        except Exception:  # noqa: BLE001 - metering must never break a turn
            logger.warning("usage metering failed for %s", assistant.id, exc_info=True)
        if (
            final == MessageStatus.complete
            and saw_done
            and not stream_incomplete
            and terminal_persisted
        ):
            # Remember the user's turn only when the model stream completed
            # cleanly (a clean end-of-stream marker), so a truncated or errored
            # turn doesn't seed memory. Best-effort: remember() swallows its own
            # failures. (A durable store will move this off the response path.)
            await asyncio.shield(
                memory.remember(user.internal_user_id, session_id, content_for_model)
            )
