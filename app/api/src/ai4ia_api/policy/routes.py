"""Explicit operation inventory; route identity never comes from client fields."""
from __future__ import annotations

from fastapi import HTTPException, Request
from pydantic import TypeAdapter, ValidationError

from .context import current_binding, require_policy
from .models import PolicyDecision, PolicyError, PolicyOperation, PolicyRequest

_BOOLEAN = TypeAdapter(bool)


def _query_boolean(request: Request, name: str) -> bool:
    value = request.query_params.get(name)
    if value is None:
        return False
    try:
        return _BOOLEAN.validate_python(value)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=f"Invalid Boolean parameter: {name}.") from exc

LIBRARY_OPERATIONS: dict[str, tuple[PolicyOperation, ...]] = {
    "library_summary": ("document.read",),
    "list_documents": ("document.read",),
    "upload_document": ("document.upload",),
    "get_document_analysis": ("document.read",),
    "get_document": ("document.read",),
    "list_document_versions": ("document.read",),
    "download_document_version": ("document.export",),
    "get_media_timeline": ("document.read",),
    "stream_document_media": ("document.read",),
    "get_document_index": ("document.index",),
    "reindex_document": ("document.index", "document.process"),
    "reindex_all_documents": ("document.index", "document.process"),
    "save_document_to_memory": ("document.memory",),
    "list_shared_with_me": ("document.read",),
    "get_document_shares": ("document.share",),
    "set_document_shares": ("document.share",),
    "list_annotations": ("document.annotate",),
    "create_annotation": ("document.annotate",),
    "update_annotation": ("document.annotate",),
    "list_analyzers": ("document.analyzers",),
    "get_analyzer": ("document.analyzers",),
    "create_analyzer": ("document.analyzers",),
}
LIBRARY_CLEANUP = frozenset({
    "purge_document_chunks", "delete_document", "forget_document_from_memory",
    "revoke_document_share", "delete_annotation", "delete_analyzer",
})
# Photo avatar routes (routers/photo_avatars.py). Creation spends and viewing a
# preview is use; owner reads, status reconciliation, deletion and reports
# never need a grant, so a user outside the pilot can still see and clean up
# records they own. Any other route in the module is refused.
PHOTO_AVATAR_OPERATIONS: dict[str, tuple[PolicyOperation, ...]] = {
    "create_photo_avatar": ("avatar.create",),
    "get_photo_avatar_preview": ("avatar.use",),
}
PHOTO_AVATAR_UNGRANTED = frozenset({
    "get_photo_avatar_config", "list_photo_avatars", "get_photo_avatar",
    "delete_photo_avatar", "report_photo_avatar",
})
ADMIN_ROUTE_OPERATIONS: dict[str, tuple[PolicyOperation, ...]] = {
    "usage_summary": ("admin.usage.read",),
    "usage_by_model": ("admin.usage.read",),
    "usage_by_day": ("admin.usage.read",),
    "usage_agents": ("admin.usage.read",),
    "usage_user_agents": ("admin.usage.read",),
    "usage_distributions": ("admin.usage.read",),
    "usage_overview": ("admin.usage.read", "admin.entitlements.read"),
    "usage_by_user": ("admin.usage.read", "admin.entitlements.read"),
    "metrics_resources": ("admin.metrics.resources.read",),
    "metrics_operations": ("admin.metrics.operations.read",),
    "metrics_security": ("admin.metrics.security.read",),
    "metrics_web_search": ("admin.metrics.websearch.read",),
    "metrics_official_mcp": ("admin.mcp.inspect",),
    "list_overrides": ("admin.entitlements.read",),
    "get_user_entitlement": ("admin.entitlements.read",),
    "set_user_entitlement": ("admin.entitlements.write",),
    "clear_user_entitlement": ("admin.entitlements.write",),
    "ocr_parity_receipt": ("admin.ocr_parity.run",),
}


def route_identity(request: Request) -> tuple[str, str]:
    endpoint = getattr(request.scope.get("route"), "endpoint", None)
    return (
        getattr(endpoint, "__module__", "").rsplit(".", 1)[-1],
        getattr(endpoint, "__name__", ""),
    )


def admin_operations(request: Request) -> tuple[PolicyOperation, ...]:
    module, name = route_identity(request)
    if module not in {"admin_usage", "entitlements", "ocr_parity"} or name not in ADMIN_ROUTE_OPERATIONS:
        raise PolicyError(PolicyDecision("deny", "policy_surface_unsupported"))
    operations = list(ADMIN_ROUTE_OPERATIONS[name])
    if _query_boolean(request, "identify"):
        operations.append("admin.directory.read")
    if name == "metrics_official_mcp" and _query_boolean(request, "refresh"):
        operations.append("admin.mcp.refresh")
    return tuple(operations)


async def authorize_http_operation(request: Request) -> None:
    binding = current_binding()
    if binding is None:
        return
    profile = binding.restricted_profile or binding.service.restricted_profile(binding.owner_id, cached=True)
    if not binding.service.enabled and profile is None and binding.configuration_error is None:
        return
    module, name = route_identity(request)
    operations: tuple[PolicyOperation, ...] = ()
    if module == "library":
        if name in LIBRARY_CLEANUP:
            return
        if name not in LIBRARY_OPERATIONS:
            raise PolicyError(PolicyDecision("deny", "policy_surface_unsupported"))
        operations = LIBRARY_OPERATIONS[name]
    elif module == "documents":
        if name == "upload_document":
            operations = ("document.upload",)
        elif name == "list_documents":
            operations = ("document.read",)
        elif name != "delete_document":
            raise PolicyError(PolicyDecision("deny", "policy_surface_unsupported"))
    elif module == "docprocessing":
        operations = ("document.export",)
    elif module == "photo_avatars":
        if name in PHOTO_AVATAR_UNGRANTED:
            return
        if name not in PHOTO_AVATAR_OPERATIONS:
            raise PolicyError(PolicyDecision("deny", "policy_surface_unsupported"))
        operations = PHOTO_AVATAR_OPERATIONS[name]
    for operation in operations:
        await require_policy(PolicyRequest(operation), owner_id=binding.owner_id)
