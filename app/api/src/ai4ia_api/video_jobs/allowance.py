"""Durable paid allowance for the apps video pilot.

Default zero: with no operator allowance every paid submission is refused. The
operator may name profile ids. Each named id may be claimed once across all
identities, at most three times in total even if all five are named. Gated
qualification permits up to one claim per model (five). The store binds the
signed browser pilot to its explicit authorization instead of the ordinary
ledger; rebuilding or redeploying never renews either limit. Claims are durable,
create-only and taken before egress, so an unknown
outcome still consumes them, and a claimed id is no longer offered. This counts
submissions only; it holds no money.
"""
from __future__ import annotations

from datetime import datetime

from .contract import PAID_MAX_TOTAL
from .profiles import PROFILES, profile
from .qualification import MAX_ATTEMPTS
from .store import VideoJobStore


def parse_paid_models(value: str | None) -> frozenset[str]:
    if value is None or not value.strip():
        return frozenset()
    models = [item.strip() for item in value.split(",")]
    if any(profile(item) is None for item in models):
        raise ValueError("paid models must be confirmed video profile ids")
    if len(set(models)) != len(models):
        raise ValueError("a paid model may be listed only once")
    return frozenset(models)


class PaidAllowanceExhausted(Exception):
    pass


def _model_slot(model_id: str) -> str:
    # One ledger slot per model id encodes PAID_MAX_PER_MODEL == 1.
    return f"model-{model_id}"


class PaidAllowance:
    def __init__(self, models: frozenset[str], store: VideoJobStore) -> None:
        self._models = models
        self._store = store

    def configured(self, model_id: str) -> bool:
        return model_id in self._models

    async def available(self, model_id: str, *, total: int = PAID_MAX_TOTAL) -> bool:
        if not self.configured(model_id) or await self._store.paid_slot_claimed(_model_slot(model_id)):
            return False
        for slot in range(1, _total(total) + 1):
            if not await self._store.paid_slot_claimed(f"total-{slot}"):
                return True
        return False

    async def claim(self, model_id: str, when: datetime, *, total: int = PAID_MAX_TOTAL) -> None:
        if model_id not in self._models:
            raise PaidAllowanceExhausted
        if not await self._store.claim_paid_slot(_model_slot(model_id), when):
            raise PaidAllowanceExhausted
        for slot in range(1, _total(total) + 1):
            if await self._store.claim_paid_slot(f"total-{slot}", when):
                return
        raise PaidAllowanceExhausted

    async def claimed_models(self) -> frozenset[str]:
        """Per-model claims in this store's scope, for exact qualification history checks."""
        return frozenset([item.id for item in PROFILES if await self._store.paid_slot_claimed(_model_slot(item.id))])

    async def claimed_total(self) -> int:
        return sum([await self._store.paid_slot_claimed(f"total-{slot}") for slot in range(1, MAX_ATTEMPTS + 1)])


def _total(total: int) -> int:
    # Ordinary pilot: three. Only the gated qualification scope may reach one per model.
    if total not in {PAID_MAX_TOTAL, MAX_ATTEMPTS}:
        raise ValueError("unsupported video allowance total")
    return total
