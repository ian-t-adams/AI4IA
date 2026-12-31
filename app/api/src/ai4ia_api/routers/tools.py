"""Display-safe, caller-aware tool governance catalog."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel

from ..agents.tool_exec import INTERACTIVE_MEDIA_TOOLS, SELECTABLE_SYNTHETIC_TOOL_NAMES
from ..agents.consent_service import tool_auto_approve_available
from ..agents.synthetic_governance import synthetic_spec
from ..agents.approvals import ApprovalPolicy, requires_invocation_approval
from ..agents.mcp_servers import namespaced_tool_name
from ..agents.tools import ToolRisk
from ..auth.base import AuthenticatedUser
from ..auth.dependencies import get_current_user
from ..conversations.policy import default_conversation_tools, resolve_conversation_policy
from ..images.availability import NO_IMAGE_EDIT_MODEL_DETAIL, image_generation_available, state_image_edit_availability
from ..video_jobs.capability import DRAFT_VIDEO_TOOL_NAME, UNAVAILABLE, draft_profiles
from ..memory.context import MemoryContextGuard
from ..websearch.client import CredentialStatus
from ..websearch.contracts import MAX_CONTENT_CHARS, MAX_RESULTS, WEBIQ_TOOL_NAMES, tool_schema
from ..policy.context import current_binding, tool_allowed

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/tools", tags=["tools"])

_SYNTHETIC_DESCRIPTIONS = {
    DRAFT_VIDEO_TOOL_NAME: "Prepare an editable draft. Only you can consent and generate in Video.",
    "generate_image": "Generate an image and attach the authenticated artifact to the chat.",
    "edit_image": "Edit an image already in this conversation and attach the new artifact to the chat.",
    "process_document": "Process a ready library document with governed document tools.",
    "recall_memory": "Recall relevant memories owned by the current user.",
    "remember_memory": "Save a short, durable fact to the current user's own memory.",
    "run_workflow": "Run one of the current user's saved safe workflows.",
}


class ToolCatalogItem(BaseModel):
    name: str
    label: str
    description: str
    source: str
    risk: ToolRisk | None = None
    requiresApproval: bool | None = None
    scopes: list[str] | None = None
    available: bool = True
    selectable: bool = False
    detail: str | None = None
    ownership: str = "application"
    typed: bool | None = None
    voice: bool | None = None


class ToolCatalogResponse(BaseModel):
    tools: list[ToolCatalogItem]
    inheritedTools: list[str] = []
    readOnlyTools: list[str] = []
    requiresTools: bool = False
    toolAutoApproveAvailable: bool = False


@router.get("", response_model=ToolCatalogResponse)
async def list_tools(
    request: Request,
    session_id: str | None = Query(default=None, alias="sessionId"),
    agent_name: str | None = Query(default=None, alias="agentName"),
    user: AuthenticatedUser = Depends(get_current_user),
) -> ToolCatalogResponse:
    binding = current_binding()
    if binding is not None:
        binding.require_configuration()
    if session_id and agent_name:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Choose either a session or an agent preview, not both.",
        )
    registry = request.app.state.tool_registry
    settings = request.app.state.settings
    approval_policy = getattr(settings, "tool_approval_mode", ApprovalPolicy.always)
    selectable = request.app.state.agent_service.attachable_tools
    items = [
        ToolCatalogItem(
            name=spec.name,
            label=spec.name.replace("_", " ").title(),
            description=spec.description,
            source="built-in",
            risk=spec.risk,
            requiresApproval=spec.needs_approval,
            scopes=sorted(spec.scopes),
            available=spec.enabled and registry.is_allowlisted(spec.name),
            selectable=spec.name in selectable,
            typed=True,
            voice=request.app.state.tool_executor.get(spec.name) is not None,
        )
        for spec in registry.list()
    ]
    automatic_memory = await MemoryContextGuard(
        getattr(request.app.state, "memory", None), user.internal_user_id
    ).allowed()
    for name in sorted(SELECTABLE_SYNTHETIC_TOOL_NAMES):
        spec = synthetic_spec(name)
        available = True
        detail = None
        if name in {"recall_memory", "remember_memory"}:
            available = automatic_memory
            if not available:
                detail = "Automatic memory is off or its preference is unavailable."
        elif name == "process_document":
            available = getattr(request.app.state, "document_retrieval", None) is not None
        elif name == "generate_image":
            available = (
                image_generation_available(
                    settings, getattr(request.app.state, "image_artifacts", None), request.app.state.catalog,
                )
                and (await request.app.state.entitlements.check(user.internal_user_id)).allowed
            )
        elif name == DRAFT_VIDEO_TOOL_NAME:
            available = bool(await draft_profiles(request.app.state, user))
            if not available:
                detail = UNAVAILABLE
        elif name == "edit_image":
            editing = state_image_edit_availability(request.app.state)
            available = editing == "available"
            if editing == "no_model":
                detail = NO_IMAGE_EDIT_MODEL_DETAIL
        elif name == "run_workflow":
            available = getattr(request.app.state, "workflow_service", None) is not None
        if not available and detail is None:
            detail = "The required server feature is not enabled."
        items.append(
            ToolCatalogItem(
                name=name,
                label={"generate_image": "Image generation", DRAFT_VIDEO_TOOL_NAME: "Video generation"}.get(
                    name, name.replace("_", " ").title(),
                ),
                description=_SYNTHETIC_DESCRIPTIONS[name],
                source="capability",
                risk=spec.risk if spec is not None else None,
                requiresApproval=(
                    requires_invocation_approval(
                        spec, policy=approval_policy,
                        untrusted_context=True,
                    )
                    if spec is not None else None
                ),
                available=available,
                selectable=name in selectable and (available or name not in INTERACTIVE_MEDIA_TOOLS),
                detail=detail,
                typed=True,
                voice=False,
            )
        )
    default_tools = default_conversation_tools(request.app.state)
    web_available = bool(default_tools)
    web_service = getattr(request.app.state, "web_search", None)
    read_status = getattr(web_service, "credential_status", None)
    web_status = read_status() if callable(read_status) else None
    # Availability stays a configuration fact: this replica's rejection must not
    # flip another replica's conversation tool choices. The detail is honest.
    web_detail = (
        "Web IQ rejected this server's credential. Searches return an error until "
        "an administrator fixes it."
        if isinstance(web_status, CredentialStatus) and web_status.rejected
        else "On by default in chat. You can turn it off for this conversation."
    )
    for name in sorted(WEBIQ_TOOL_NAMES):
        spec = synthetic_spec(name)
        schema = tool_schema(
            name,
            results_cap=max(1, min(settings.web_search_max_results, MAX_RESULTS)),
            content_cap=max(1, min(settings.web_search_max_content_chars, MAX_CONTENT_CHARS)),
        )
        available = web_available and spec is not None and spec.enabled
        items.append(ToolCatalogItem(
            name=name, label=name.replace("_", " ").title(),
            description=schema["function"]["description"], source="WebIQ",
            risk=spec.risk if spec is not None else None,
            requiresApproval=(
                requires_invocation_approval(
                    spec, policy=approval_policy, untrusted_context=True,
                ) if spec is not None else None
            ),
            scopes=sorted(spec.scopes) if spec is not None else None,
            available=available, selectable=available, typed=True, voice=False,
            detail=(
                web_detail if available else "WebIQ is disabled or unavailable on this server."
            ),
        ))
    mcp_service = getattr(request.app.state, "mcp_service", None)
    if mcp_service is not None:
        try:
            for server in await mcp_service.list_for(user.internal_user_id):
                specs = {spec.name: spec for spec in server.tool_specs()}
                for tool in server.discoveredTools:
                    name = namespaced_tool_name(server.name, tool.name)
                    spec = specs[name]
                    items.append(
                        ToolCatalogItem(
                            name=name,
                            label=tool.name.replace("_", " ").title(),
                            description=tool.description or "User MCP tool",
                            source=f"MCP: {server.name}",
                            risk=spec.risk,
                            requiresApproval=spec.needs_approval,
                            scopes=sorted(spec.scopes),
                            available=spec.enabled and not bool(server.lastError),
                            selectable=True,
                            detail=server.lastError,
                            ownership="user",
                            typed=True,
                            voice=False,
                        )
                    )
        except Exception:
            # Never let one broken catalog blank the whole tool list — but do not
            # drop it silently either. A bare ``pass`` here made a user's MCP tools
            # vanish from the UI with no trace, so the user concluded they had never
            # been configured. Log for the operator AND surface an unavailable row,
            # mirroring the "governance metadata is unavailable" rows below.
            logger.warning("user MCP tool catalog listing failed", exc_info=True)
            items.append(
                ToolCatalogItem(
                    name="mcp:user:unavailable",
                    label="Your MCP tools",
                    description="Your MCP servers could not be listed just now.",
                    source="MCP",
                    available=False,
                    selectable=False,
                    detail="The server could not read your MCP servers. Existing tools are unaffected; retry shortly.",
                    ownership="user",
                )
            )
    official = getattr(request.app.state, "official_mcp_service", None)
    if official is not None:
        try:
            for server in await official.list_all():
                specs = {spec.name: spec for spec in server.tool_specs()}
                for tool in server.discoveredTools:
                    name = namespaced_tool_name(server.name, tool.name)
                    spec = specs[name]
                    items.append(
                        ToolCatalogItem(
                            name=name,
                            label=tool.name.replace("_", " ").title(),
                            description=tool.description or "Official MCP tool",
                            source=f"Official MCP: {server.name}",
                            risk=spec.risk,
                            requiresApproval=spec.needs_approval,
                            scopes=sorted(spec.scopes),
                            available=spec.enabled and not bool(server.lastError),
                            selectable=True,
                            detail=server.lastError,
                            ownership="application",
                            typed=True,
                            voice=False,
                        )
                    )
        except Exception:
            # Same reasoning as the user-MCP catalog above: log for the operator and
            # show the degradation instead of silently returning a short list.
            logger.warning("official MCP tool catalog listing failed", exc_info=True)
            items.append(
                ToolCatalogItem(
                    name="mcp:official:unavailable",
                    label="Official MCP tools",
                    description="The official MCP catalog could not be listed just now.",
                    source="Official MCP",
                    available=False,
                    selectable=False,
                    detail="The server could not read the official MCP catalog. Retry shortly.",
                    ownership="application",
                )
            )
    inherited_tools: tuple[str, ...] = default_tools
    selected_agent = None
    if session_id:
        session = await request.app.state.session_repo.get_session(
            user.internal_user_id, session_id
        )
        policy = await resolve_conversation_policy(
            request.app.state, user.internal_user_id, session
        )
        selected_agent = policy.agent
        inherited_tools = tuple(dict.fromkeys((*policy.inherited_tools, *default_tools)))
        known = {item.name for item in items}
        for name in sorted(set(policy.effective_tools) - known):
            items.append(
                ToolCatalogItem(
                    name=name,
                    label=name,
                    description="Governance metadata is unavailable for this effective tool.",
                    source="unknown",
                    available=False,
                    selectable=False,
                    detail="The server could not resolve authoritative tool metadata.",
                    ownership="unknown",
                )
            )
    elif agent_name:
        catalog = await request.app.state.agent_service.catalog_for(
            user.internal_user_id, request.app.state.agents
        )
        agent = catalog.get(agent_name)
        if agent is None or not agent.enabled:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="The selected agent is unavailable.",
            )
        selected_agent = agent
        inherited_tools = tuple(dict.fromkeys((*agent.tools, *default_tools)))
        known = {item.name for item in items}
        for name in sorted(set(inherited_tools) - known):
            items.append(
                ToolCatalogItem(
                    name=name,
                    label=name,
                    description="Governance metadata is unavailable for this inherited tool.",
                    source="unknown",
                    available=False,
                    selectable=False,
                    detail="The server could not resolve authoritative tool metadata.",
                    ownership="unknown",
                )
            )
    if binding is not None:
        for item in items:
            if not tool_allowed(item.name):
                item.available = False
                item.selectable = False
                item.detail = UNAVAILABLE if item.name == DRAFT_VIDEO_TOOL_NAME else (
                    "This tool is not permitted by the current application policy."
                )
    return ToolCatalogResponse(
        tools=sorted(items, key=lambda item: (item.source, item.label)),
        inheritedTools=list(inherited_tools),
        # Reviewed published selections are edited at their source, not by bulk
        # conversation overrides. Execution still checks the reviewed subset.
        readOnlyTools=selected_agent.tools if selected_agent and selected_agent.sourceVersion else [],
        requiresTools=bool(selected_agent and (selected_agent.tools or selected_agent.links)),
        toolAutoApproveAvailable=tool_auto_approve_available(request.app.state),
    )
