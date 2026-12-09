"""Owner-only admission for revision-specific and label ingress hosts.

Azure Container Apps gives every active revision a ``<app>--<suffix>.<domain>``
host and every traffic label a ``<app>---<label>.<domain>`` host. Both bypass
the traffic weights, so a staged 0% proof revision is reachable through them.
Requests on such a host may only use anonymous health probes and the two
owner-authenticated proof routes; ``get_current_user`` then admits only
``AI4IA_PROOF_OWNER_OID``. The app's main FQDN and custom domains are unchanged.
"""
from __future__ import annotations

from uuid import UUID

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

SCOPE_KEY = "ai4ia.proof_host"
_HEALTH = frozenset({"/health/live", "/health/ready"})
_PROOF_ROUTES = frozenset({("POST", "/api/sessions"), ("POST", "/api/chat")})


def is_revision_host(host: str | None) -> bool:
    """True for ACA revision (``--``) and label (``---``) hosts."""
    if not host:
        return False
    name = host.split(":", 1)[0].strip().lower()
    if name.endswith("."):
        name = name[:-1]
    first = name.split(".", 1)[0]
    return "--" in first


def _host(scope: Scope) -> str | None:
    for key, value in scope.get("headers") or ():
        if key == b"host":
            return value.decode("latin-1")
    return None


def owner_admitted(configured: str | None, oid: str | None) -> bool:
    try:
        return configured is not None and oid is not None and UUID(configured) == UUID(oid)
    except ValueError:
        return False


class RevisionHostGuard:
    """Limit revision/label hosts to health probes and owner proof routes."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket") or not is_revision_host(_host(scope)):
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        method, path = scope["method"], scope["path"]
        if method == "GET" and path in _HEALTH:
            await self.app(scope, receive, send)
            return
        if (method, path) not in _PROOF_ROUTES:
            await JSONResponse(
                {"detail": "This route is unavailable on a revision host.",
                 "code": "revision_host_route_disabled"},
                status_code=404,
                headers={"Cache-Control": "no-store"},
            )(scope, receive, send)
            return
        scope[SCOPE_KEY] = True
        await self.app(scope, receive, send)


def is_proof_request(scope: Scope) -> bool:
    return scope.get(SCOPE_KEY) is True or is_revision_host(_host(scope))
