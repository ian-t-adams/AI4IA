"""Who counts as an admin, decided in one place.

Deliberately a *leaf* module: it imports only ``config`` and ``base``, never
``dependencies``. Two callers need this predicate and they sit on opposite sides
of an import cycle —

* ``auth.admin`` gates the entitlement API, and imports ``auth.dependencies`` for
  ``get_current_user``.
* ``gateway.priority`` maps a principal to a proxy priority band, and is imported
  *by* ``auth.dependencies``.

Putting the predicate in ``auth.admin`` would make that a cycle; copying it into
``gateway.priority`` would let the two definitions of "admin" drift apart, so
adding an admin could silently grant the entitlement API but not the priority
band (or worse, the reverse). Neither is acceptable for an authorization rule, so
it lives here and both import it.

Membership is *identity* only. Callers that also require a second factor (the
entitlement API requires ``X-Admin-Secret`` under spoofable dev auth) layer that
on top; see ``auth.admin.evaluate_admin``.

:func:`admin_is_unrestricted` is the one rule for exempting an admin's own usage
from per-user application caps. Every exemption site calls it rather than
re-deriving it.
"""
from __future__ import annotations

from ..config import AuthProviderKind, Settings
from .base import AuthenticatedUser
from .userid import internal_user_id


def verified_entra_identity(user: AuthenticatedUser, settings: Settings) -> bool:
    """True when ``user`` is exactly the identity the Entra provider validated.

    Uses the canonical tenant and subject the provider derived after checking
    signature, issuer and tenant, and the internal user ID derived from them.
    Raw token ``oid``/``sub``/``tid`` claims are not consulted, and spoofable
    dev identities never qualify.
    """
    tenant = user.tenant_id or ""
    return (
        not settings.auth_provider_is_spoofable
        and settings.auth_provider == AuthProviderKind.entra
        and user.provider == "entra"
        and tenant in settings.allowed_tenants
        and user.issuer == f"https://login.microsoftonline.com/{tenant}/v2.0"
        and bool(user.subject)
        and user.internal_user_id == internal_user_id(
            provider="entra", issuer=user.issuer, subject=user.subject, tenant_id=tenant,
        )
    )


def has_admin_role(user: AuthenticatedUser) -> bool:
    """True when the token itself carries an ``admin`` app role."""
    roles = user.claims.get("roles")
    return isinstance(roles, list) and "admin" in roles


def is_admin_subject(user: AuthenticatedUser, settings: Settings) -> bool:
    """True when the subject is listed in ``AI4IA_ADMIN_SUBJECTS`` (exact match)."""
    return user.subject in settings.admin_subject_set


def identity_is_admin(user: AuthenticatedUser, settings: Settings) -> bool:
    """True when the principal is an admin by subject, email, or app role.

    This says nothing about whether the *identity* can be trusted — under
    spoofable auth it cannot. Check ``settings.auth_provider_is_spoofable``
    before acting on the result.
    """
    if is_admin_subject(user, settings):
        return True
    if user.email and user.email.lower() in settings.admin_email_set:
        return True
    return has_admin_role(user)


def admin_is_unrestricted(user: AuthenticatedUser, settings: Settings) -> bool:
    """True when ``user``'s own usage is exempt from per-user application caps.

    Requires a trustworthy identity: under spoofable auth anyone can name an
    allowlisted subject, so nobody is exempt there. Everyone made an admin, by
    ``AI4IA_ADMIN_SUBJECTS``, ``AI4IA_ADMIN_EMAILS`` or the ``admin`` app role,
    becomes unrestricted, so grant admin sparingly.

    The exemption covers per-user soft entitlements, the per-user photo avatar,
    live avatar minute and document caps, and the per-user counts of saved
    agents, workflows and MCP servers. It grants no admin API access
    (``auth.admin.require_admin`` still decides that, including its optional
    secret second factor) and waives no security control, provider or legal
    obligation, global feature prerequisite, technical bound, group-policy
    restriction or hard quota.
    """
    return not settings.auth_provider_is_spoofable and identity_is_admin(user, settings)


def designated_admin_subject(user: AuthenticatedUser, settings: Settings) -> bool:
    """True for an existing verified admin designated by ``AI4IA_ADMIN_SUBJECTS``.

    The existing admin rule, narrowed to the subject list only (admin emails
    and the ``admin`` app role do not qualify) for the canonical Entra identity
    in the configured home tenant. It creates no grant by itself: a policy
    mapping must still select it, and record ownership is checked separately.
    """
    return (
        admin_is_unrestricted(user, settings)
        and verified_entra_identity(user, settings)
        and bool(settings.entra_tenant_id) and user.tenant_id == settings.entra_tenant_id
        and is_admin_subject(user, settings)
    )
