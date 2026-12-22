"""Task-local actor binding; status/cleanup/accounting never require a new grant."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..auth.base import AuthenticatedUser
from ..auth.identity import admin_is_unrestricted
from ..catalog import DeploymentOption
from ..admin_pending import admin_pending_scope, set_admin_pending_admission
from .models import (
    EffectivePolicy, PolicyDecision, PolicyError, PolicyRequest, RestrictedProfile, policy_digest,
)

if TYPE_CHECKING:
    from .service import PolicyService


@dataclass(frozen=True)
class PolicyBinding:
    service: PolicyService
    owner_id: str
    user: AuthenticatedUser | None = None
    canary_required: bool = False
    restricted_profile: RestrictedProfile | None = None
    actor_policy_digest: str | None = None
    configuration_error: PolicyDecision | None = None

    def require_configuration(self) -> None:
        if self.configuration_error is not None:
            raise PolicyError(self.configuration_error)

    def actor_policy_current(self) -> bool:
        if self.restricted_profile is None:
            return True
        if not self.service.enabled or self.service.profile_owner(self.restricted_profile) != self.owner_id:
            return False
        return self.actor_policy_digest is None or self.actor_policy_digest == policy_digest(
            self.service._configuration(),
        )

    async def resolve(self) -> EffectivePolicy:
        self.require_configuration()
        if not self.actor_policy_current():
            raise PolicyError(PolicyDecision("unavailable", "canary_policy_unconfigured"))
        if self.user is not None:
            return await self.service.resolve(self.user, expected_owner=self.owner_id)
        return await self.service.resolve_unattended(self.owner_id)


_current: ContextVar[PolicyBinding | None] = ContextVar("application_policy_actor", default=None)
_source_check: ContextVar[Callable[[], Awaitable[None]] | None] = ContextVar(
    "publication_execution_check", default=None,
)
_tool: ContextVar[str | None] = ContextVar("policy_tool", default=None)


def clear_policy_context() -> None:
    _current.set(None)
    _source_check.set(None)
    _tool.set(None)
    set_admin_pending_admission(False)
    from ..publishing.execution import clear_publication_execution

    clear_publication_execution()


def bind_authenticated(service: PolicyService, user: AuthenticatedUser) -> None:
    error = None
    try:
        digest = service.actor_restriction_digest(user)
    except PolicyError as exc:
        if exc.decision != PolicyDecision("unavailable", "policy_unavailable"):
            raise
        # Owner reads/cleanup need identity, not a new execution grant. Retain
        # both the failure and known restrictions for every protected consumer.
        error = exc.decision
        digest = service.actor_restriction_digest(user, cached=True)
    _current.set(PolicyBinding(
        service, user.internal_user_id, user.model_copy(deep=True),
        canary_required=user.internal_user_id == service.canary_owner(cached=True),
        restricted_profile=service.restricted_profile(user.internal_user_id, cached=True),
        actor_policy_digest=digest,
        configuration_error=error,
    ))


def bind_publication_check(check: Callable[[], Awaitable[None]]) -> None:
    _source_check.set(check)


@contextmanager
def unattended_policy_scope(service: PolicyService, owner_id: str) -> Iterator[None]:
    token = _current.set(PolicyBinding(
        service, owner_id, canary_required=owner_id == service.canary_owner(),
        restricted_profile=service.restricted_profile(owner_id),
    ))
    source = _source_check.set(None)
    try:
        # Unattended work never inherits an admin's admin-pending admission.
        with admin_pending_scope(False):
            yield
    finally:
        _source_check.reset(source)
        _current.reset(token)


@contextmanager
def publication_scope(check: Callable[[], Awaitable[None]]) -> Iterator[None]:
    previous = _source_check.get()

    async def combined() -> None:
        if previous is not None:
            await previous()
        await check()

    token = _source_check.set(combined)
    try:
        yield
    finally:
        _source_check.reset(token)


def current_binding() -> PolicyBinding | None:
    return _current.get()


def bound_unrestricted_admin(owner_id: str) -> bool:
    """Whether this task's authenticated principal is an unrestricted admin who owns ``owner_id``.

    Only an authenticated binding carries a principal: unattended scopes never
    qualify, and a binding for a different owner says nothing about ``owner_id``.
    """
    binding = _current.get()
    user = binding.user if binding is not None else None
    return (
        binding is not None and user is not None
        and binding.owner_id == owner_id and user.internal_user_id == owner_id
        and admin_is_unrestricted(user, binding.service.settings)
    )


@contextmanager
def tool_policy_scope(name: str) -> Iterator[None]:
    token = _tool.set(name)
    try:
        yield
    finally:
        _tool.reset(token)


def current_tool() -> str | None:
    return _tool.get()


def model_allowed(category: str, deployment: DeploymentOption) -> bool:
    binding = _current.get()
    if binding is not None:
        binding.require_configuration()
    if binding is not None and binding.actor_policy_digest is not None and not binding.actor_policy_current():
        return False
    return binding is None or binding.service.allows_model_snapshot(
        binding.user, category, deployment,
    )


def tool_allowed(name: str) -> bool:
    binding = _current.get()
    if binding is not None:
        binding.require_configuration()
    if binding is not None and binding.actor_policy_digest is not None and not binding.actor_policy_current():
        return False
    return binding is None or binding.service.allows_tool_snapshot(binding.user, name)


async def require_policy(request: PolicyRequest, *, owner_id: str | None = None) -> None:
    binding = _current.get()
    if binding is None:
        return
    if owner_id is not None and binding.owner_id != owner_id:
        raise PolicyError(PolicyDecision("deny", "owner_mismatch"))
    binding.require_configuration()
    profile = binding.restricted_profile or binding.service.restricted_profile(binding.owner_id, cached=True)
    if profile is not None and not binding.service.enabled:
        raise PolicyError(PolicyDecision("unavailable", "canary_policy_unconfigured"))
    effective = None
    if binding.service.enabled:
        effective = await binding.resolve()
        await binding.service.require(effective, request)
    await _finish_policy_check(binding, effective, (request,))


async def require_policies(
    requests: Sequence[PolicyRequest],
    *,
    service: PolicyService | None = None,
    validate: Callable[[EffectivePolicy], None] | None = None,
) -> None:
    """Check one dispatch's scopes against one fresh owner read, never a cached grant."""
    binding = _current.get()
    if service is not None and service.enabled and (
        binding is None or binding.service is not service
    ):
        raise PolicyError(PolicyDecision("unavailable", "reauthentication_required"))
    if binding is None:
        return
    binding.require_configuration()
    profile = binding.restricted_profile or binding.service.restricted_profile(
        binding.owner_id, cached=True,
    )
    if profile is not None and not binding.service.enabled:
        raise PolicyError(PolicyDecision("unavailable", "canary_policy_unconfigured"))
    effective = None
    if binding.service.enabled:
        effective = await binding.resolve()
        if validate is not None:
            validate(effective)
        for request in requests:
            decision = await binding.service._authorize_current(effective, request)
            if not decision.allowed:
                raise PolicyError(decision)
    await _finish_policy_check(binding, effective, requests)


async def _finish_policy_check(
    binding: PolicyBinding,
    effective: EffectivePolicy | None,
    requests: Sequence[PolicyRequest],
) -> None:
    check = _source_check.get()
    if check is not None:
        await check()
    if effective is not None:
        if not binding.service.enabled or effective.digest != policy_digest(binding.service._configuration()):
            raise PolicyError(PolicyDecision("unavailable", "policy_unavailable"))
        identity = binding.service.identity_decision(effective)
        if identity is not None:
            raise PolicyError(identity)
    from ..publishing.execution import check_publication_request

    for request in requests:
        check_publication_request(request)


async def require_bound_policy(service: PolicyService, request: PolicyRequest) -> None:
    binding = _current.get()
    if service.enabled and (binding is None or binding.service is not service):
        raise PolicyError(PolicyDecision("unavailable", "reauthentication_required"))
    await require_policy(request)


def canonical_tool_name(name: str, aliases: Mapping[str, str]) -> str:
    return next((durable for durable, alias in aliases.items() if alias == name), name)
