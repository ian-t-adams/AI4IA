"""Authenticated owner propagation and the common pre-egress admission seam."""
from __future__ import annotations

from ..gateway_tracing import record_decision

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, TYPE_CHECKING

import httpx

from ..catalog import ModelCatalog
from ..entitlements.service import EntitlementService
from ..usage.pricing import PricingBook
from .coverage import AttemptEnvelope, actual_amounts, reservation_bounds
from .models import (
    MAX_ADMISSION_EVIDENCE, AdmissionEvidence, Outcome, QuotaError, Reservation, Surface, operation_id,
)
from .service import RequestCountScope, ReservationService
from .store import ReservationStore

if TYPE_CHECKING:
    from ..policy.service import PolicyService

@dataclass
class AdmissionContext:
    controller: AdmissionController
    owner: str
    root: str = field(default_factory=lambda: uuid.uuid4().hex)
    issued_at: int | None = None
    sequence: int = 0
    evidence: list[AdmissionEvidence] = field(default_factory=list)
    evidence_count: int = 0


_current: ContextVar[AdmissionContext | None] = ContextVar("hard_quota_owner", default=None)


def clear_admission_owner() -> None:
    _current.set(None)


def current_dispatch_owner() -> str | None:
    context = _current.get()
    return context.owner if context is not None else None


def current_dispatch_catalog() -> ModelCatalog | None:
    context = _current.get()
    return context.controller.catalog if context is not None else None


def set_admission_owner(controller: AdmissionController, owner: str) -> None:
    """Only authentication boundaries or a validated durable owner may call."""
    _current.set(AdmissionContext(controller, owner))


@contextmanager
def admission_scope(
    controller: AdmissionController, owner: str, *, root: str | None = None,
    issued_at: int | None = None,
) -> Iterator[AdmissionContext]:
    context = AdmissionContext(controller, owner, root or uuid.uuid4().hex, issued_at)
    token = _current.set(context)
    try:
        yield context
    finally:
        _current.reset(token)


def current_admission_evidence(owner: str) -> tuple[tuple[AdmissionEvidence, ...], int | None]:
    context = _current.get()
    if context is None or context.owner != owner or not context.controller.enabled:
        return (), None
    return tuple(context.evidence), context.evidence_count


@dataclass
class DispatchLease:
    reservation: Reservation | None = None
    outcome: Outcome = "error"
    usage: dict[str, Any] | None = None
    completed: bool = False
    payload: dict[str, Any] = field(default_factory=dict)
    workflow_observed: bool = False

    def report(self, usage: dict[str, Any] | None = None, *, complete: bool = True) -> None:
        if usage is not None:
            self.usage = usage
        self.completed = self.completed or complete
        if complete:
            self.outcome = "complete"


class AdmissionController:
    def __init__(
        self, *, entitlements: EntitlementService, catalog: ModelCatalog,
        pricing: PricingBook, store: ReservationStore | None = None, enabled: bool = False,
        attempts: AttemptEnvelope | None = None,
        policy: PolicyService | None = None,
        scope: RequestCountScope | None = None,
    ) -> None:
        self.enabled = enabled
        self.entitlements = entitlements
        self.catalog = catalog
        self.pricing = pricing
        self.attempts = attempts
        self.policy = policy
        self.reservations = (
            ReservationService(store, scope=scope) if store is not None else None
        )

    async def claim(
        self, context: AdmissionContext, surface: Surface, payload: dict[str, Any],
        deployment: str | None, target: str | None,
    ) -> Reservation | None:
        policy = (
            await self.entitlements.get_for_admission(context.owner)
            if self.enabled else await self.entitlements.get_effective(context.owner)
        )
        if policy.disabled:
            raise QuotaError("This account is disabled.", code=403)
        if not self.enabled:
            return None
        if self.reservations is None:
            raise QuotaError("Hard quota coordination is unavailable.")
        snapshot = await self.reservations.store.read(context.owner)
        issued = context.issued_at
        if issued is None:
            issued = snapshot.now
            if self.reservations.scope is None:
                # Historical per-context identity time under the 30-day horizon.
                context.issued_at = issued
            # The request-count scope issues every operation at its own claim,
            # so a long-lived context never outlives the short replay horizon.
        # Increment before the next await: sibling tasks never share an identity.
        context.sequence += 1
        key = operation_id(snapshot.state.epoch, issued, f"{context.root}:{context.sequence}")
        bounds = reservation_bounds(
            surface, payload, deployment=deployment, catalog=self.catalog, pricing=self.pricing,
            attempts=self._attempts(context.owner, surface, payload, deployment, target),
        )
        reservation = await self.reservations.reserve(
            context.owner, key=key,
            payload={"deployment": deployment, "target": target, "body": payload},
            surface=surface, bounds=bounds, limits=policy,
        )
        # Re-read policy after coordination and immediately before claiming egress.
        # A newly disabled owner may never use a reservation as an authorization.
        latest = await self.entitlements.get_for_admission(context.owner)
        if latest.disabled:
            await self.reservations.release(context.owner, reservation)
            raise QuotaError("This account is disabled.", code=403)
        if latest.model_dump() != policy.model_dump():
            await self.reservations.release(context.owner, reservation)
            raise QuotaError("Hard quota policy changed before dispatch.", code=409)
        return await self.reservations.dispatch(context.owner, reservation)

    def _attempts(
        self, owner: str, surface: Surface, payload: dict[str, Any],
        deployment: str | None, target: str | None,
    ) -> AttemptEnvelope | None:
        from ..gateway.attempts import current_attempt_envelope

        bound = current_attempt_envelope(
            surface, payload, deployment=deployment, target=target, owner=owner,
        )
        return bound if bound is not None else self.attempts


@asynccontextmanager
async def _quota_dispatch(
    surface: Surface, payload: dict[str, Any], *, deployment: str | None = None,
    target: str | None = None,
    required: bool = False, observe: Callable[[AdmissionEvidence], None] | None = None,
    policy_required: bool = False,
) -> AsyncIterator[DispatchLease]:
    from ..policy.dispatch import authorize_dispatch
    from ..policy.context import current_binding

    context = _current.get()
    binding = current_binding()
    must_freeze = (
        policy_required or (context is not None and context.controller.enabled)
        or (binding is not None and binding.service.enabled)
    )
    frozen = (
        json.loads(json.dumps(payload, ensure_ascii=True, allow_nan=False))
        if must_freeze else payload
    )
    await authorize_dispatch(
        surface, deployment=deployment, required=policy_required,
        expected_owner=context.owner if context is not None else None,
        service=context.controller.policy if context is not None else None,
        payload=frozen,
    )
    if context is None:
        if required:
            record_decision("quota", "denied")
            raise QuotaError("Hard quota dispatch has no authenticated owner.")
        await authorize_dispatch(
            surface, deployment=deployment, required=policy_required, payload=frozen, final=True,
        )
        yield DispatchLease(payload=frozen)
        return
    if required and not context.controller.enabled:
        record_decision("quota", "denied")
        raise QuotaError("Hard quota dispatch has incompatible coordination.")
    # Snapshot before the first policy/store await. The transport sends this
    # exact snapshot, so concurrent caller mutations cannot change an admitted
    # tool argument or model request behind its immutable digest/bound.
    try:
        record = await context.controller.claim(context, surface, frozen, deployment, target)
    except QuotaError:
        record_decision("quota", "denied")
        raise
    lease = DispatchLease(reservation=record, payload=frozen)
    evidence_index = None
    if record is not None:
        context.evidence_count += 1
        pending = AdmissionEvidence.from_record(record)
        if len(context.evidence) < MAX_ADMISSION_EVIDENCE:
            evidence_index = len(context.evidence)
            context.evidence.append(pending)
        if observe is not None:
            observe(pending)
    try:
        await authorize_dispatch(
            surface, deployment=deployment, required=policy_required,
            expected_owner=context.owner, service=context.controller.policy,
            payload=lease.payload, final=True,
        )
        if record is not None:
            record_decision("quota", "admitted")
        yield lease
    except asyncio.CancelledError:
        lease.outcome = "cancelled"
        lease.completed = False
        raise
    except (TimeoutError, httpx.TimeoutException):
        lease.outcome = "timeout"
        lease.completed = False
        raise
    finally:
        service = context.controller.reservations
        if record is not None and service is not None:
            actual = actual_amounts(record.bounds, lease.usage) if lease.completed else None
            settled = await service.settle(
                context.owner, record, outcome=lease.outcome, actual=actual,
            )
            evidence = AdmissionEvidence.from_record(settled)
            if evidence_index is not None:
                context.evidence[evidence_index] = evidence
            if observe is not None:
                observe(evidence)


@asynccontextmanager
async def admitted_dispatch(
    surface: Surface, payload: dict[str, Any], *, deployment: str | None = None,
    target: str | None = None, required: bool = False,
    observe: Callable[[AdmissionEvidence], None] | None = None,
    policy_required: bool = False,
) -> AsyncIterator[DispatchLease]:
    from ..workflows.dispatch_scope import current_workflow_scope
    from ..gateway.attempts import current_attempt_envelope, no_replay_selected

    if no_replay_selected():
        owner = current_dispatch_owner()
        if owner is None or current_attempt_envelope(
            surface, payload, deployment=deployment, target=target, owner=owner,
        ) is None:
            record_decision("quota", "denied")
            raise QuotaError("This dispatch has no verified gateway attempt binding.")

    workflow = current_workflow_scope()
    if workflow is None:
        async with _quota_dispatch(
            surface, payload, deployment=deployment, target=target, required=required, observe=observe,
            policy_required=policy_required,
        ) as lease:
            yield lease
        return
    context = _current.get()
    if context is not None and context.owner != workflow.owner_id:
        raise QuotaError("Workflow dispatch owner does not match admission.")
    frozen = json.loads(json.dumps(payload, ensure_ascii=True, allow_nan=False))
    ticket = await workflow.before_dispatch(surface, frozen, deployment=deployment, target=target)
    lease = None
    outcome = "error"
    try:
        async with _quota_dispatch(
            surface, frozen, deployment=deployment, target=target, required=required, observe=observe,
            policy_required=policy_required,
        ) as active:
            lease = active
            active.workflow_observed = True
            await workflow.authorize_dispatch(ticket)
            yield active
            outcome = active.outcome
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    except (TimeoutError, httpx.TimeoutException):
        outcome = "timeout"
        raise
    finally:
        await workflow.after_dispatch(
            ticket, usage=lease.usage if lease else None,
            completed=lease.completed if lease else False, outcome=outcome,
        )
