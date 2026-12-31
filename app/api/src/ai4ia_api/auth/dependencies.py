"""FastAPI dependency that resolves the current user via the wired provider."""
from __future__ import annotations

import logging

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from ..logging_setup import emit_security_block
from ..gateway.priority import resolve_priority, set_request_priority
from ..hard_quota.dispatch import clear_admission_owner, set_admission_owner
from ..admin_pending import set_admin_pending_admission
from ..policy.context import bind_authenticated, clear_policy_context
from ..policy.routes import authorize_http_operation
from ..proof_host import is_proof_request, owner_admitted
from .base import AuthCredentials, AuthError, AuthenticatedUser

# auto_error=False so dev auth (header-based) works without an Authorization header.
_bearer = HTTPBearer(auto_error=False)
logger = logging.getLogger(__name__)


async def _admin_pending_admitted(request: Request, user: AuthenticatedUser) -> bool:
    """Whether this request may see and call admin-pending gateway choices.

    Exactly the admin API's decision: ``evaluate_admin`` (trustworthy identity
    plus any configured second factor) and, under group policy, at least one
    authorized admin operation. Any failure leaves the request unadmitted.
    """
    from .admin import authorized_admin_operations, evaluate_admin

    try:
        settings = getattr(request.app.state, "settings", None)
        if settings is None or not evaluate_admin(
            user, settings, request.headers.get("X-Admin-Secret"),
        ):
            return False
        policy = getattr(request.app.state, "policy", None)
        if policy is None or not policy.enabled:
            return True
        return bool(await authorized_admin_operations(request, user))
    except Exception as exc:  # noqa: BLE001 - an undecidable admin check never admits
        # Class name only: never the message, identity, headers or settings.
        logger.warning("admin-pending admission check failed (%s)", type(exc).__name__)
        return False


async def get_current_user(
    request: Request,
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> AuthenticatedUser:
    clear_admission_owner()
    clear_policy_context()
    provider = request.app.state.auth_provider
    credentials = AuthCredentials(
        token=creds.credentials if creds else None,
        headers=dict(request.headers),
    )
    try:
        user = await provider.authenticate(credentials)
    except AuthError as exc:
        emit_security_block("http_auth", "authentication_failed", "auth_dependency")
        if exc.public_detail is not None:
            # The validator's reason stays in the server log; never the token.
            logger.info(
                "bearer token rejected (%s): %s",
                type(exc.__cause__ or exc).__name__,
                exc,
            )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=exc.public_detail or str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    if is_proof_request(request.scope):
        settings = getattr(request.app.state, "settings", None)
        if not owner_admitted(getattr(settings, "proof_owner_oid", None), user.oid):
            emit_security_block("http_auth", "proof_host_not_owner", "auth_dependency")
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Revision hosts admit only the configured proof owner.",
            )
    admission = getattr(request.app.state, "hard_quota", None)
    if admission is not None:
        set_admission_owner(admission, user.internal_user_id)
    policy = getattr(request.app.state, "policy", None)
    if policy is not None:
        bind_authenticated(policy, user)
        await authorize_http_operation(request)
    set_admin_pending_admission(await _admin_pending_admitted(request, user))
    # Best-effort: capture the token's display name/email into the admin-only
    # user directory so the hashed userId can be resolved to a name later. Guarded
    # (the service may be absent in tests), deduped + non-blocking inside capture(),
    # and must NEVER raise into the request path.
    directory = getattr(request.app.state, "user_directory", None)
    if directory is not None:
        try:
            directory.capture(user)
        except Exception:  # noqa: BLE001 - capture is strictly best-effort
            pass
    # Resolve the SimpleL7Proxy priority band here, at the one point where a
    # request's principal is known to be authentic, and stash it for the gateway
    # client. Doing it anywhere downstream would risk deriving it from something
    # the caller controls. See ai4ia_api.gateway.priority.
    settings = getattr(request.app.state, "settings", None)
    if settings is not None and settings.proxy_priorities_enabled:
        set_request_priority(resolve_priority(user, settings))
    else:
        set_request_priority(None)
    return user
