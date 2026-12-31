"""Domain models for sessions and messages.

``userId`` is denormalized onto every message (in addition to the messages
container PK ``/sessionId``) so the repository can assert ownership on every
read/write — Cosmos cannot route a messages query by user when the partition
key is the session.
"""
from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SerializerFunctionWrapHandler, ValidationError, field_validator, model_serializer

from ..agents.approvals import PendingToolApproval
from ..agents.consent import ToolConsentState, ToolConsentSummary
from ..citations import MessageCitation, RetrievedSource
from ..receipts import ExecutionReceipt
from ..safety import MessageSafety
from ..publishing.refs import AssetVersionRef, publication_handle
from ..video_jobs.profiles import VideoSettings
from .chat_continuation import ChatContinuation


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _new_id() -> str:
    return uuid.uuid4().hex


class MessageRole(str, Enum):
    system = "system"
    user = "user"
    assistant = "assistant"


class MessageStatus(str, Enum):
    complete = "complete"
    streaming = "streaming"
    cancelled = "cancelled"
    error = "error"


class MessageSource(str, Enum):
    """How a message entered the conversation.

    ``chat`` is the default (typed text turns + their replies). ``voice`` marks a
    turn captured from a Voice Live (real-time speech) exchange and persisted back
    into the SAME session, so text and voice share one continuous transcript and
    context. Voice turns are ordinary user/assistant messages for every other
    purpose (they DO feed model context on subsequent turns); ``source`` is only
    provenance so the UI can mark them and future logic can tell them apart.
    """

    chat = "chat"
    voice = "voice"


class VideoDraft(BaseModel):
    """Private review data only, never a job, authorization or submission."""

    model_config = ConfigDict(extra="forbid")
    model: str
    fullName: str
    prompt: str
    optionId: str
    settings: VideoSettings
    negativePrompt: str | None = None
    estimatedUsd: float | None
    validFrom: str | None
    validUntil: str | None


class MessageAttachment(BaseModel):
    """A non-text artifact produced during a turn and rendered alongside the
    message text.

    ``kind="image"`` is a generated image persisted by the ``generate_image``
    tool; ``kind="video"`` is a retired generated MP4 kept only as stored
    history (no serve endpoint; the web shows it as unavailable);
    ``kind="document"`` is an over-cap ``process_document`` result persisted
    as markdown. The bytes are NOT inlined — ``id`` references a durable,
    user-scoped blob fetched through the matching authenticated serve endpoint
    (``GET /api/images/artifacts/{id}`` or
    ``GET /api/documents/artifacts/{id}``), so a message stays small and the 8 KB
    tool-result cap is never an issue.
    """

    id: str
    kind: str = "image"
    mimeType: str = "image/png"
    videoDraft: VideoDraft | None = Field(default=None, exclude_if=lambda value: value is None)
    prompt: str | None = None
    model: str | None = None
    provider: str | None = None
    deployment: str | None = None
    region: str | None = None
    dataZone: str | None = None
    residency: str | None = None
    size: str | None = None
    # Image-only: the rendering quality the image was generated at.
    quality: str | None = None
    costKnown: bool | None = None
    estimatedCostUsd: float | None = None
    pricingBasis: str | None = None
    priceVersion: str | None = None
    status: str | None = None
    error: str | None = None
    # Retired video-only history: the requested clip length in seconds. Kept so
    # stored records round-trip unchanged; nothing serves or generates clips.
    durationSeconds: int | None = None
    # Document-only: the source library document's display name. An edited image
    # from a library source also records that document's display name here.
    filename: str | None = None
    # Edited-image provenance: where the source came from (``generated`` or
    # ``library``), its artifact/document id, and whether a region mask limited
    # the edit. Additive and optional, so existing rows are unchanged.
    sourceKind: str | None = None
    sourceId: str | None = None
    masked: bool | None = None


class ActivityStep(BaseModel):
    """A redacted, user-facing entry in an assistant turn's activity trace.

    Derived from the agent runtime's ``AgentStep`` for display only: a coarse
    ``kind``, an optional tool name, a human ``label`` (e.g. "Searched the web"),
    and a short redacted ``detail`` (e.g. the query) — never raw tool results or
    full arguments. Persisted on the assistant message so the trace survives a
    reload, and also streamed live during the turn.
    """

    kind: str
    label: str
    tool: str | None = None
    detail: str | None = None
    operationId: str | None = Field(default=None, max_length=30)


class Comparison(BaseModel):
    id: str
    candidate: Literal["A", "B"] | None
    selected: bool | None = Field(strict=True)


class Message(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    @field_validator("chatContinuation", mode="before")
    @classmethod
    def complete_private_continuation(cls, value):
        if value is None or isinstance(value, ChatContinuation):
            return value
        return ChatContinuation.from_persisted(value)

    id: str = Field(default_factory=_new_id)
    sessionId: str
    userId: str
    role: MessageRole
    comparison: Comparison | None = Field(default=None, exclude_if=lambda value: value is None)
    intentId: str | None = Field(default=None, exclude_if=lambda value: value is None)
    content: str = ""
    status: MessageStatus = MessageStatus.complete
    model: str | None = None
    # Name of the agent this turn was routed to via an ``@mention`` (set on both
    # the routed user message and the assistant reply). ``None`` for plain turns.
    agent: str | None = None
    # Durable workflow scheduling metadata. Additive/optional so existing Cosmos
    # rows remain valid. The run id binds the deterministic user/pending-assistant
    # pair used to make scheduling retries idempotent. The expiring lease lets
    # one retry recover a claim whose original process died before scheduling.
    workflowRunId: str | None = None
    workflowRunStatus: str | None = None
    workflowRunFingerprint: str | None = None
    workflowToolConsent: ToolConsentSummary | None = None
    workflowToolConsentState: ToolConsentState | None = Field(default=None, exclude=True)
    workflowConsentRevoked: bool = False
    workflowStepReceipts: list[ExecutionReceipt] | None = Field(default=None, max_length=6)
    workflowScheduleLeaseToken: str | None = None
    workflowScheduleLeaseExpiresAt: datetime | None = None
    # Legacy replay exclusion for slash commands and unselected comparisons.
    # Older API revisions understand this bit but not comparison metadata.
    fromCommand: bool = False
    # How this turn entered the conversation: ``chat`` (typed) or ``voice`` (a
    # Voice Live exchange persisted back into the same session). Voice turns still
    # feed model context like any other; this is provenance only.
    source: MessageSource = MessageSource.chat
    # Non-text artifacts produced during the turn (e.g. generated images). Empty
    # for ordinary text replies; each entry references a durable blob served
    # through an authenticated endpoint.
    attachments: list[MessageAttachment] = Field(default_factory=list)
    # Redacted activity trace for an agentic/tool turn: the tools the model called
    # and their outcome, rendered as an expandable panel under the answer. None for
    # plain (no-tool) turns. Display-only, derived from the runtime's step trace.
    steps: list[ActivityStep] | None = None
    # Present only on the assistant reply produced by /summarize. Repositories
    # use it to fence and purge replies superseded by clear/newer summaries.
    summaryVersion: int | None = None
    # Annotate-only content-safety verdicts Foundry reported for this turn.
    # Every model runs under a non-blocking RAI policy, so these are the ONLY
    # visible output of the safety system: nothing is refused, so nothing is
    # apparent unless it is shown. ``None`` means the provider reported no
    # annotations (older rows, non-Azure surfaces, or tool-only turns) and is
    # deliberately distinct from an empty list, which would mean "the filters
    # ran and found nothing".
    #
    # Additive and optional, exactly like ``steps``/``summaryVersion``: existing
    # Cosmos documents lack the field and deserialize to None, so no migration.
    safety: MessageSafety | None = None
    # Tool calls this turn refused to execute because they need a fresh, per-call
    # human approval bound to their exact arguments (see agents/approvals.py).
    # Server-minted and server-held: the browser renders the card from here and
    # redeems it by presenting the matching one-time grant, which is deliberately
    # NOT stored (only its SHA-256 is), so reading a conversation never confers
    # the ability to approve its outbound calls.
    #
    # Additive and optional exactly like ``steps``/``safety``: existing Cosmos
    # documents lack the field and deserialize to None, so no migration.
    pendingApprovals: list[PendingToolApproval] | None = None
    chatContinuation: ChatContinuation | None = Field(default=None, exclude=True, repr=False)
    continuationStatus: str | None = None
    # Span-level citation provenance for this turn (audit P1-14). ``sources`` is
    # the server-minted registry of retrieval spans that were injected — what the
    # answer *could* have cited — and ``citations`` records what it actually did
    # cite, each marked verified or not against that registry. Written together,
    # immediately before the row is persisted; see :mod:`ai4ia_api.citations`.
    #
    # ``None`` on both is a meaningful third state, not an empty one: this turn
    # was never attested (library retrieval was off, contributed nothing, or the
    # row predates the feature), so its citations are rendered exactly as before
    # rather than being marked suspect on the strength of missing evidence.
    #
    # Additive and optional exactly like ``steps``/``safety``/``pendingApprovals``:
    # existing Cosmos documents lack both fields and deserialize to None, so no
    # migration. The excerpt and hash each source carries are deliberate
    # immutable copies — chunks and search indexes are rebuildable derived state,
    # so a receipt that merely pointed at them would stop meaning anything the
    # first time a document was re-chunked or deleted.
    sources: list[RetrievedSource] | None = None
    citations: list[MessageCitation] | None = None
    # The turn's execution receipt: what was supplied to the model, which tools
    # were offered, which it actually called, and with what. See
    # :mod:`ai4ia_api.receipts`.
    #
    # Additive and optional exactly like ``steps``/``safety``/``sources``:
    # existing Cosmos documents lack the field and deserialize to None, so no
    # migration and no reinterpretation of an older row. ``None`` means "this
    # turn was never receipted" (it predates the feature or was produced by a
    # path that does not build one), which is deliberately distinct from a
    # receipt whose lists happen to be empty -- that one asserts that nothing
    # was offered and nothing ran.
    #
    # Like ``sources``, the prompt/context snapshot it carries is an immutable
    # copy taken at send time. Deleting the memory or document a turn quoted
    # does NOT rewrite that turn's receipt, for the same reason it does not
    # rewrite the earlier messages that already quoted it: the receipt records
    # what was supplied then, and rewriting history to match current state would
    # destroy the only evidence of what the model was actually given.
    executionReceipt: ExecutionReceipt | None = None
    createdAt: datetime = Field(default_factory=_now)


def comparison_context(messages: list[Message]) -> list[Message]:
    """Only an explicit, completed choice admits its prompt and one answer."""
    choices: dict[str, list[str]] = {}
    for message in messages:
        group = message.comparison
        if (
            group and group.candidate and group.selected is True
            and message.role is MessageRole.assistant and message.status is MessageStatus.complete
            and message.content.strip()
        ):
            choices.setdefault(group.id, []).append(message.id)
    return [
        message for message in messages
        if (group := message.comparison) is None
        or (
            len(choices.get(group.id, [])) == 1
            and (
                (message.role is MessageRole.user and group.candidate is None)
                or message.id == choices[group.id][0]
            )
        )
    ]


class ToolOverrides(BaseModel):
    """Chat-level tool changes relative to the selected agent/default baseline."""

    added: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)


class ImageGenerationPreferences(BaseModel):
    """Server-validated image defaults owned by one conversation.

    Every field is optional so existing sessions and an explicit "Automatic"
    selection remain inert. Once ``model`` is set, the chat image capability uses
    these values ahead of model-authored tool arguments.
    """

    models: list[str] = Field(default_factory=list, max_length=3)
    size: str | None = None
    quality: str | None = None


MAX_LIBRARY_DOCUMENTS_PER_SESSION = 20
MAX_SESSION_TITLE_CHARS = 120


def normalize_tool_overrides(
    value: ToolOverrides | Mapping[str, object],
) -> ToolOverrides:
    """Return one canonical override shape at HTTP and repository boundaries."""
    try:
        overrides = (
            value
            if isinstance(value, ToolOverrides)
            else ToolOverrides.model_validate(value)
        )
    except ValidationError as exc:
        raise ValueError(
            "toolOverrides must contain string lists named added and removed."
        ) from exc

    def clean(values: list[str]) -> list[str]:
        return list(
            dict.fromkeys(
                normalized
                for item in values
                if (normalized := item.strip())
            )
        )

    added = clean(overrides.added)
    removed = clean(overrides.removed)
    overlap = set(added) & set(removed)
    if overlap:
        raise ValueError(
            "Tools cannot be both added and removed: "
            + ", ".join(sorted(overlap))
        )
    if len(added) > 8 or len(removed) > 16:
        raise ValueError("Too many conversation tool overrides.")
    return ToolOverrides(added=added, removed=removed)


def normalize_session_title(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Conversation title must be text.")
    title = value.strip()
    if not title:
        raise ValueError("Conversation title cannot be empty.")
    if len(title) > MAX_SESSION_TITLE_CHARS:
        raise ValueError(
            f"Conversation title must be {MAX_SESSION_TITLE_CHARS} characters or fewer."
        )
    return title


def normalize_session_patch_changes(
    changes: Mapping[str, object],
) -> dict[str, object]:
    if "freshTurnClaimed" in changes:
        raise ValueError("A fresh-turn claim is server-owned and cannot be reset.")
    if {"toolConsent", "toolConsentState", "toolConsentVersion"} & changes.keys():
        raise ValueError("Tool consent must be changed through the consent endpoint.")
    if "toolsRevision" in changes:
        raise ValueError("The tools revision is server-owned.")
    normalized = dict(changes)
    if "toolsEnabled" in normalized:
        if type(normalized["toolsEnabled"]) is not bool:
            raise ValueError("toolsEnabled must be a Boolean.")
        # Even an off/on cycle must not resurrect a held operation.
        normalized["toolsRevision"] = _new_id()
    if "agentVersion" in normalized:
        raw = normalized["agentVersion"]
        reference = AssetVersionRef.model_validate(raw) if raw is not None else None
        if "agentName" not in normalized or (
            reference is not None and (
                reference.kind != "agent"
                or normalized["agentName"] != publication_handle(reference.assetId)
            )
        ):
            raise ValueError("Published source must accompany its exact agent selection.")
        normalized["agentVersion"] = reference
    if "toolOverrides" in normalized:
        value = normalized["toolOverrides"]
        if not isinstance(value, (ToolOverrides, Mapping)):
            raise ValueError(
                "toolOverrides must contain string lists named added and removed."
            )
        normalized["toolOverrides"] = normalize_tool_overrides(value)
    if "imagePreferences" in normalized:
        value = normalized["imagePreferences"]
        if not isinstance(value, (ImageGenerationPreferences, Mapping)):
            raise ValueError("imagePreferences must be an object.")
        try:
            normalized["imagePreferences"] = (
                value
                if isinstance(value, ImageGenerationPreferences)
                else ImageGenerationPreferences.model_validate(value)
            )
        except ValidationError as exc:
            raise ValueError("imagePreferences is invalid.") from exc
    if "title" in normalized:
        normalized["title"] = normalize_session_title(normalized["title"])
        normalized.setdefault("titleSource", "manual")
    return normalized


class Session(BaseModel):
    id: str = Field(default_factory=_new_id)
    userId: str
    freshTurnClaimed: bool = Field(default=False, exclude=True, strict=True)
    deletionProtocol: Literal[1] | None = Field(default=None, exclude=True)
    deletionEpoch: str | None = Field(default=None, exclude=True)
    attachmentStorageRequired: bool = Field(default=False, exclude=True)
    attachmentStorageId: str | None = Field(default=None, exclude=True)
    title: str = "New chat"
    titleSource: Literal["auto", "manual"] = "auto"
    model: str | None = None
    systemPrompt: str | None = None
    # Standing conversation policy. All fields are additive so existing Cosmos
    # records remain valid without a migration.
    agentName: str | None = None
    agentVersion: AssetVersionRef | None = None
    toolsEnabled: bool = Field(default=True, strict=True)
    toolsRevision: str | None = Field(default=None, exclude=True)
    toolOverrides: ToolOverrides = Field(default_factory=ToolOverrides)
    toolConsent: ToolConsentSummary | None = None
    toolConsentState: ToolConsentState | None = Field(default=None, exclude=True)
    toolConsentVersion: int = Field(default=0, exclude=True)
    imagePreferences: ImageGenerationPreferences = Field(
        default_factory=ImageGenerationPreferences
    )
    # None preserves the legacy behavior: all accessible ready library documents
    # may contribute. An explicit [] opts the conversation out of library context.
    # A non-empty list is the exact selected-document allowlist.
    libraryDocumentIds: list[str] | None = None
    # When rolling summarization has
    # folded older turns, ``summary`` holds the compact running digest of every
    # turn UP TO AND INCLUDING ``summarizedThroughMessageId``; turns after that
    # id are still sent verbatim. Both default to ``None`` (no summary yet) and a
    # session that has never been summarized round-trips byte-for-byte. The full
    # transcript is ALWAYS retained in the messages container and the UI — these
    # only change what is sent to the model as context, never what is stored.
    summary: str | None = None
    summarizedThroughMessageId: str | None = None
    # Monotonic generation for summary source state. Clear/reset and successful
    # summary commits both advance it so stale in-flight summarizers fail closed.
    summaryVersion: int = 0
    createdAt: datetime = Field(default_factory=_now)
    updatedAt: datetime = Field(default_factory=_now)

    @model_serializer(mode="wrap")
    def compatible_source(self, handler: SerializerFunctionWrapHandler):
        value = handler(self)
        if self.agentVersion is None:
            value.pop("agentVersion", None)
        return value

    @field_validator("toolOverrides", mode="before")
    @classmethod
    def _tolerate_malformed_tool_overrides(cls, value: object) -> object:
        """Treat a persisted document's unreadable ``toolOverrides`` as "no
        overrides" instead of failing the whole session read.

        Every HTTP/write path (``normalize_tool_overrides`` and
        ``normalize_session_patch_changes``) already rejects a malformed shape
        up front, so this should never see anything but a well-formed value —
        but a record written before this field existed, edited by hand, or
        corrupted in some other way must not turn every future read/patch of
        that one session into a permanent 500.
        """
        if isinstance(value, ToolOverrides):
            return value
        try:
            ToolOverrides.model_validate(value)
        except ValidationError:
            return {}
        return value

    @field_validator("imagePreferences", mode="before")
    @classmethod
    def _tolerate_malformed_image_preferences(cls, value: object) -> object:
        if isinstance(value, ImageGenerationPreferences):
            return value
        try:
            ImageGenerationPreferences.model_validate(value)
        except ValidationError:
            return {}
        return value


class Document(BaseModel):
    """A user-uploaded reference file whose extracted plain text is injected
    (capped) into chat turns as untrusted context.

    Stored in its own Cosmos container (PK ``/sessionId``) rather than embedded
    on the session so large text never bloats the session list. ``userId`` is
    denormalized + ownership-checked on every access, mirroring ``Message``.
    """

    id: str = Field(default_factory=_new_id)
    sessionId: str
    userId: str
    filename: str
    contentType: str = ""
    # Size of the original uploaded bytes (not the extracted text).
    size: int = 0
    # Length of the stored (post-cap) extracted text.
    charCount: int = 0
    # True when the original text exceeded the per-document storage cap.
    truncated: bool = False
    text: str = ""
    # Blob path of the EPHEMERAL retained original bytes, set only when the inline
    # code-interpreter feature is on AND this upload was a CI-supported, within-cap
    # file (see routers/documents.py). ``None`` (the default) means no bytes were
    # retained — today's text-only behavior — so this also gates whether the
    # ``analyze_attachment`` tool is offered for the document. The bytes are
    # session-scoped and ownership-checked. Conversation removal and verifiable
    # original-byte cleanup are distinct in the opt-in deletion protocol; the
    # actual fetch path is recomposed from the authenticated identity, never from
    # this stored value.
    rawRef: str | None = None
    createdAt: datetime = Field(default_factory=_now)
