"""Per-user session + message CRUD. Every operation is ownership-scoped."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from collections.abc import Mapping
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..auth.base import AuthenticatedUser
from ..auth.dependencies import get_current_user
from ..agents.mcp_servers import namespaced_tool_name
from ..agents.consent import mint_consent
from ..agents.consent_service import session_snapshot, tool_auto_approve_available
from ..library.access import get_accessible_document, list_accessible_documents
from ..library.repository import DocumentNotFoundError
from ..images.service import (
    ALLOWED_QUALITIES,
    ALLOWED_SIZES,
    DEFAULT_QUALITY,
    DEFAULT_SIZE,
)
from ..sessions.models import (
    comparison_context,
    ImageGenerationPreferences,
    MAX_LIBRARY_DOCUMENTS_PER_SESSION,
    Message,
    MessageRole,
    MessageSource,
    Session,
    ToolOverrides,
    normalize_session_title,
    normalize_tool_overrides,
)
from ..sessions.repository import (
    SessionConflictError,
    SessionLibraryDocumentLimitError,
    SessionRepository,
)
from ..sessions.deletion_models import (
    DeletionDisabledError,
    DeletionMigrationRequiredError,
    DeletionPage,
    DeletionStatus,
    InitializationPage,
)
from ..sessions.deletion_service import ConversationDeletionService
from ..publishing.refs import AssetVersionRef
from ..conversations.policy import default_conversation_tools

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/sessions", tags=["sessions"])

# Caps for persisting a Voice Live exchange back into a session. A single live
# conversation is bounded by the relay's max-session clamp, so these only guard
# against an abusive/garbage client payload, not normal use.
MAX_VOICE_TURNS = 200
MAX_VOICE_TURN_CHARS = 8000
MAX_SESSION_SYSTEM_PROMPT_CHARS = 8000


class CreateSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = None
    model: str | None = None
    systemPrompt: str | None = Field(
        default=None, max_length=MAX_SESSION_SYSTEM_PROMPT_CHARS
    )
    agentName: str | None = None
    toolsEnabled: bool = Field(default=True, strict=True)
    toolOverrides: ToolOverrides = Field(default_factory=ToolOverrides)
    imagePreferences: ImageGenerationPreferences = Field(
        default_factory=ImageGenerationPreferences
    )
    libraryDocumentIds: list[str] | None = Field(
        default=None, max_length=MAX_LIBRARY_DOCUMENTS_PER_SESSION
    )

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str | None) -> str | None:
        return None if value is None else normalize_session_title(value)


class UpdateSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = None
    model: str | None = None
    systemPrompt: str | None = Field(
        default=None, max_length=MAX_SESSION_SYSTEM_PROMPT_CHARS
    )
    agentName: str | None = None
    toolsEnabled: bool = Field(default=True, strict=True)
    toolOverrides: ToolOverrides | None = None
    imagePreferences: ImageGenerationPreferences | None = None
    libraryDocumentIds: list[str] | None = Field(
        default=None, max_length=MAX_LIBRARY_DOCUMENTS_PER_SESSION
    )

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("Conversation title cannot be empty.")
        return normalize_session_title(value)


def _repo(request: Request) -> SessionRepository:
    return request.app.state.session_repo


class SessionToolConsentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(strict=True)


@router.post("/{session_id}/tool-consent", response_model=Session)
async def set_session_tool_consent(
    session_id: str,
    body: SessionToolConsentRequest,
    request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
) -> Session:
    repo = _repo(request)
    session = await repo.get_session(user.internal_user_id, session_id)
    if body.enabled and not tool_auto_approve_available(request.app.state):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Tool auto-approval is disabled by the operator.",
        )
    consent = None
    if body.enabled:
        try:
            snapshot = await session_snapshot(
                request.app.state, user_id=user.internal_user_id,
                session=session, email=user.email,
            )
            consent = mint_consent(
                snapshot, user_id=user.internal_user_id, session_id=session_id,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="The enabled tool contracts cannot be consented to; reduce the selected tools.",
            ) from exc
    try:
        return await repo.set_tool_consent(
            user.internal_user_id, session_id, consent,
            expected_version=session.toolConsentVersion if body.enabled else None,
        )
    except SessionConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Tool consent changed concurrently; reload and try again.",
        ) from exc


def _validate_image_preferences(
    request: Request, value: ImageGenerationPreferences | Mapping[str, object]
) -> ImageGenerationPreferences:
    preferences = (
        value
        if isinstance(value, ImageGenerationPreferences)
        else ImageGenerationPreferences.model_validate(value)
    )
    model_ids = list(
        dict.fromkeys(model.strip() for model in preferences.models if model.strip())
    )
    if not model_ids:
        if preferences.size is not None or preferences.quality is not None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Choose an image model before setting image size or quality.",
            )
        return ImageGenerationPreferences()
    if len(model_ids) > 3:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Choose at most 3 image models for one generation.",
        )

    catalog = request.app.state.catalog
    entries = []
    for model_id in model_ids:
        entry = catalog.get(model_id)
        if entry is None or entry.category != "image" or not catalog.available(entry):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Unknown or unavailable image model: {model_id}",
            )
        entries.append(entry)

    size = (preferences.size or DEFAULT_SIZE).strip()
    quality = (preferences.quality or DEFAULT_QUALITY).strip()
    supported_sizes = [
        set(entry.imageSizes or ALLOWED_SIZES) for entry in entries
    ]
    supported_qualities = [
        set(entry.imageQualities or ALLOWED_QUALITIES) for entry in entries
    ]
    if not all(size in choices for choices in supported_sizes):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Image size is not shared by every selected model: {size}",
        )
    if not all(quality in choices for choices in supported_qualities):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Image quality is not shared by every selected model: {quality}",
        )
    return ImageGenerationPreferences(models=model_ids, size=size, quality=quality)


async def _conversation_addable_tools(request: Request, user_id: str) -> set[str]:
    """Tool names (``mcp:<server>/<tool>`` included) the caller may add as an
    override, unioning static app tools with the caller's BYO and official MCP
    tools. Each MCP source fails closed independently (its error contributes
    an empty set, logged) so a store/discovery blip can only narrow what a
    user may add, never widen it; the caller surfaces a 422 on rejection."""
    allowed = set(request.app.state.agent_service.attachable_tools)
    allowed.update(default_conversation_tools(request.app.state))
    service = getattr(request.app.state, "mcp_service", None)
    if service is not None:
        try:
            allowed.update(
                namespaced_tool_name(server.name, tool.name)
                for server in await service.list_for(user_id)
                for tool in server.discoveredTools
            )
        except Exception:  # noqa: BLE001 - validation must not 500 on a store blip
            logger.warning("mcp tool-name resolution failed", exc_info=True)
    official = getattr(request.app.state, "official_mcp_service", None)
    if official is not None:
        try:
            allowed.update(
                namespaced_tool_name(server.name, tool.name)
                for server in await official.list_all()
                for tool in server.discoveredTools
            )
        except Exception:  # noqa: BLE001 - validation must not 500 on a discovery blip
            logger.warning("official mcp tool-name resolution failed", exc_info=True)
    return allowed


async def _validate_policy_fields(
    request: Request,
    user: AuthenticatedUser,
    *,
    agent_name: str | None,
    overrides: ToolOverrides | Mapping[str, object],
    library_document_ids: list[str] | None,
    validate_agent: bool = True,
    validate_tools: bool = True,
    validate_documents: bool = True,
) -> tuple[str | None, ToolOverrides, list[str] | None, AssetVersionRef | None]:
    selected = (agent_name or "").strip() or None
    source_version = None
    if selected and validate_agent:
        agent = await request.app.state.agent_service.resolve_for(
            user.internal_user_id, selected, request.app.state.agents, mode=None,
        )
        if agent is None or not agent.enabled:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Unknown or disabled agent: {selected}",
            )
        selected = agent.name
        if agent.sourceVersion is not None:
            source_version = agent.sourceVersion

    try:
        normalized_overrides = normalize_tool_overrides(overrides)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    added = normalized_overrides.added
    removed = normalized_overrides.removed
    # An empty addition set needs no tool discovery.
    unavailable = (
        set(added)
        - await _conversation_addable_tools(request, user.internal_user_id)
        if validate_tools and added
        else set()
    )
    if unavailable:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Tools are not available for conversation overrides: {', '.join(sorted(unavailable))}",
        )

    document_ids = (
        None
        if library_document_ids is None
        else list(
            dict.fromkeys(
                (value or "").strip()
                for value in library_document_ids
                if value.strip()
            )
        )
    )
    if document_ids and validate_documents:
        library = getattr(request.app.state, "document_library", None)
        if library is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="The document library is not enabled.",
            )
        for document_id in document_ids:
            try:
                await get_accessible_document(
                    library,
                    user.internal_user_id,
                    document_id,
                    email=user.email,
                )
            except DocumentNotFoundError as exc:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=f"Library document is unavailable: {document_id}",
                ) from exc
    return selected, ToolOverrides(added=added, removed=removed), document_ids, source_version


@router.post("", response_model=Session, status_code=status.HTTP_201_CREATED)
async def create_session(
    body: CreateSessionRequest,
    request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
) -> Session:
    if request.app.state.settings.chat_pilot_isolation_enabled and (
        body.toolsEnabled
        or body.agentName is not None
        or body.toolOverrides.added
        or body.toolOverrides.removed
        or body.libraryDocumentIds
        or body.imagePreferences != ImageGenerationPreferences()
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Isolated chat-pilot sessions cannot enable tools, agents, documents, or image generation.",
        )
    agent_name, overrides, document_ids, agent_version = await _validate_policy_fields(
        request,
        user,
        agent_name=body.agentName,
        overrides=body.toolOverrides,
        library_document_ids=body.libraryDocumentIds,
    )
    session = Session(
        userId=user.internal_user_id,
        title=body.title or "New chat",
        titleSource="manual" if body.title is not None else "auto",
        model=body.model,
        systemPrompt=body.systemPrompt,
        agentName=agent_name,
        agentVersion=agent_version,
        toolsEnabled=body.toolsEnabled,
        toolOverrides=overrides,
        imagePreferences=_validate_image_preferences(request, body.imagePreferences),
        libraryDocumentIds=document_ids,
    )
    return await _repo(request).create_session(session)


@router.get("", response_model=list[Session])
async def list_sessions(
    request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
) -> list[Session]:
    return await _repo(request).list_sessions(user.internal_user_id)


@router.get("/initializations", response_model=InitializationPage)
async def list_initializations(
    request: Request,
    response: Response,
    cursor: str = Query(default="", max_length=172),
    user: AuthenticatedUser = Depends(get_current_user),
) -> InitializationPage:
    response.headers["Cache-Control"] = "no-store"
    return await _repo(request).list_initializations(user.internal_user_id, cursor)


@router.get("/deletions", response_model=DeletionPage)
async def list_deletions(
    request: Request,
    response: Response,
    cursor: str = Query(default="", max_length=128),
    user: AuthenticatedUser = Depends(get_current_user),
) -> DeletionPage:
    response.headers["Cache-Control"] = "no-store"
    return await _repo(request).list_deletions(user.internal_user_id, cursor)


@router.get("/{session_id}/deletion", response_model=DeletionStatus)
async def deletion_status(
    session_id: str,
    request: Request,
    response: Response,
    user: AuthenticatedUser = Depends(get_current_user),
) -> DeletionStatus:
    response.headers["Cache-Control"] = "no-store"
    return await _repo(request).get_deletion_status(user.internal_user_id, session_id)


@router.post(
    "/{session_id}/deletion/reconcile", response_model=DeletionStatus,
    status_code=status.HTTP_202_ACCEPTED,
)
async def reconcile_deletion(
    session_id: str,
    request: Request,
    response: Response,
    user: AuthenticatedUser = Depends(get_current_user),
) -> DeletionStatus:
    if not request.app.state.settings.session_deletion_enabled:
        raise DeletionDisabledError()
    service = ConversationDeletionService(
        _repo(request), getattr(request.app.state, "inline_attachment_store", None)
    )
    result = await service.reconcile(user.internal_user_id, session_id)
    response.headers["Cache-Control"] = "no-store"
    if result.state == "cleanup_verified":
        response.status_code = status.HTTP_200_OK
    return result


@router.get("/{session_id}", response_model=Session)
async def get_session(
    session_id: str,
    request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
) -> Session:
    return await _repo(request).get_session(user.internal_user_id, session_id)


@router.patch("/{session_id}", response_model=Session)
async def update_session(
    session_id: str,
    body: UpdateSessionRequest,
    request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
) -> Session:
    repo = _repo(request)
    session = await repo.get_session(user.internal_user_id, session_id)
    data = body.model_dump(exclude_unset=True)
    next_agent = data.get("agentName", session.agentName)
    next_overrides = data.get("toolOverrides", session.toolOverrides)
    next_document_ids = data.get("libraryDocumentIds", session.libraryDocumentIds)
    next_image_preferences = data.get(
        "imagePreferences", session.imagePreferences
    )
    next_agent, next_overrides, next_document_ids, next_version = await _validate_policy_fields(
        request,
        user,
        agent_name=next_agent,
        overrides=next_overrides,
        library_document_ids=next_document_ids,
        validate_agent="agentName" in data,
        validate_tools="toolOverrides" in data,
        validate_documents="libraryDocumentIds" in data,
    )
    changes = dict(data)
    if "agentName" in data:
        changes["agentName"] = next_agent
        changes["agentVersion"] = next_version
    if "toolOverrides" in data:
        changes["toolOverrides"] = next_overrides
    if "libraryDocumentIds" in data:
        changes["libraryDocumentIds"] = next_document_ids
    if "imagePreferences" in data:
        changes["imagePreferences"] = _validate_image_preferences(
            request, next_image_preferences
        )
    if "title" in data:
        changes["titleSource"] = "manual"
    try:
        return await repo.patch_session(user.internal_user_id, session_id, changes)
    except SessionConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Conversation changed concurrently; reload and try again.",
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc


@router.post("/{session_id}/library-documents/{document_id}", response_model=Session)
async def associate_library_document(
    session_id: str,
    document_id: str,
    request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
) -> Session:
    repo = _repo(request)
    await repo.get_session(user.internal_user_id, session_id)
    library = getattr(request.app.state, "document_library", None)
    if library is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="The document library is not enabled.",
        )
    try:
        await get_accessible_document(
            library,
            user.internal_user_id,
            document_id,
            email=user.email,
        )
    except DocumentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Document not found"
        ) from exc
    try:
        return await repo.mutate_library_document_ids(
            user.internal_user_id, session_id, document_id, add=True
        )
    except SessionLibraryDocumentLimitError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"A conversation can use at most {MAX_LIBRARY_DOCUMENTS_PER_SESSION} "
                "library documents; remove one before adding another."
            ),
        ) from exc
    except SessionConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Conversation changed concurrently; retry the document selection.",
        ) from exc


@router.delete("/{session_id}/library-documents/{document_id}", response_model=Session)
async def disassociate_library_document(
    session_id: str,
    document_id: str,
    request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
) -> Session:
    repo = _repo(request)
    session = await repo.get_session(user.internal_user_id, session_id)
    legacy_ids = None
    if session.libraryDocumentIds is None:
        library = getattr(request.app.state, "document_library", None)
        docs = (
            await list_accessible_documents(
                library, user.internal_user_id, email=user.email
            )
            if library is not None
            else []
        )
        legacy_ids = [document.id for document in docs]
    try:
        return await repo.mutate_library_document_ids(
            user.internal_user_id,
            session_id,
            document_id,
            add=False,
            legacy_ids=legacy_ids,
        )
    except SessionConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Conversation changed concurrently; retry the document selection.",
        ) from exc


@router.delete(
    "/{session_id}", response_model=DeletionStatus,
    status_code=status.HTTP_202_ACCEPTED,
    responses={204: {"description": "Legacy best-effort deletion"}},
)
async def delete_session(
    session_id: str,
    request: Request,
    response: Response,
    user: AuthenticatedUser = Depends(get_current_user),
) -> DeletionStatus | Response:
    repo = _repo(request)
    if request.app.state.settings.session_deletion_enabled:
        try:
            result = await repo.begin_deletion(user.internal_user_id, session_id)
        except DeletionMigrationRequiredError:
            # Created before resumable deletion was enabled, so it carries no
            # protocol marker. At the owner's request (2026-10-02), its owner can
            # still delete it with the best-effort cascade every conversation had
            # before the rollout. It is never enrolled, keeps no status record,
            # and is not verified against a concurrent late writer.
            pass
        else:
            response.headers["Cache-Control"] = "no-store"
            if result.state == "cleanup_verified":
                response.status_code = status.HTTP_200_OK
            return result
    await repo.delete_session(user.internal_user_id, session_id)
    # Best-effort purge of any inline-attachment original bytes retained for this
    # session (inline code-interpreter feature). The store no-ops when nothing was
    # retained and never raises, so it can't break the delete.
    store = getattr(request.app.state, "inline_attachment_store", None)
    if store is not None:
        await store.delete_session(user.internal_user_id, session_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{session_id}/messages", response_model=list[Message])
async def list_messages(
    session_id: str,
    request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
    includeComparisons: bool = False,
) -> list[Message]:
    rows = await _repo(request).list_messages(user.internal_user_id, session_id)
    # Legacy clients seed voice from every transcript row, ignoring replay flags.
    return rows if includeComparisons else comparison_context(rows)


class VoiceTurnInput(BaseModel):
    """A single finalized Voice Live turn the browser is persisting back."""

    role: Literal["user", "assistant"]
    text: str = Field(min_length=1)
    createdAt: datetime | None = None


class AppendVoiceTurnsRequest(BaseModel):
    conversationId: str | None = Field(
        default=None,
        min_length=1,
        max_length=80,
        pattern=r"^[A-Za-z0-9_-]+$",
    )
    turns: list[VoiceTurnInput] = Field(default_factory=list)


def _clean_turn_text(text: str) -> str:
    """Strip control characters (keep newline/tab), trim, and cap length.

    Voice transcripts are model/ASR output relayed verbatim through the browser,
    so they are sanitized the same way typed content is before persisting.
    """
    cleaned = "".join(ch for ch in text if ch in ("\n", "\t") or ord(ch) >= 32)
    return cleaned.strip()[:MAX_VOICE_TURN_CHARS]


@router.post(
    "/{session_id}/voice-turns",
    response_model=list[Message],
    status_code=status.HTTP_201_CREATED,
)
async def append_voice_turns(
    session_id: str,
    body: AppendVoiceTurnsRequest,
    request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
) -> list[Message]:
    """Persist a finalized Voice Live exchange into a session's transcript.

    Lets text chat and Voice Live share ONE conversation: the live turns land as
    ordinary user/assistant messages (tagged ``source=voice``) so they appear in
    the transcript and feed model context when the user resumes typing. Ownership
    is enforced (404 for a session the caller does not own); empty/whitespace
    turns are dropped; ``createdAt`` is monotonically offset to preserve order.
    New clients provide ``conversationId`` so retries deterministically upsert the
    same message ids instead of duplicating an exchange after a lost response.
    """
    repo = _repo(request)
    await repo.get_session(user.internal_user_id, session_id)

    if len(body.turns) > MAX_VOICE_TURNS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"too many turns (max {MAX_VOICE_TURNS})",
        )

    existing_by_id: dict[str, Message] = {}
    if body.conversationId:
        existing_by_id = {
            message.id: message
            for message in await repo.list_messages(user.internal_user_id, session_id)
        }

    base = datetime.now(timezone.utc)
    created: list[Message] = []
    for index, turn in enumerate(body.turns):
        text = _clean_turn_text(turn.text)
        if not text:
            continue
        message_id: str | None = None
        if body.conversationId:
            fingerprint = "\0".join(
                (
                    user.internal_user_id,
                    session_id,
                    body.conversationId,
                    str(index),
                    turn.role,
                    text,
                )
            )
            message_id = f"voice-{sha256(fingerprint.encode('utf-8')).hexdigest()}"
            if existing := existing_by_id.get(message_id):
                created.append(existing)
                continue
        created_at = turn.createdAt or base + timedelta(milliseconds=index)
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        else:
            created_at = created_at.astimezone(timezone.utc)
        message = Message(
            sessionId=session_id,
            userId=user.internal_user_id,
            role=MessageRole(turn.role),
            content=text,
            source=MessageSource.voice,
            createdAt=created_at,
        )
        if message_id:
            message.id = message_id
        if message_id:
            created.append(await repo.upsert_message(user.internal_user_id, message))
        else:
            created.append(await repo.add_message(user.internal_user_id, message))

    if created:
        await repo.touch_session(user.internal_user_id, session_id)

    return created
