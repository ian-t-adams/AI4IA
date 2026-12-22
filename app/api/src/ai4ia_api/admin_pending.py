"""Admin-only admission for gateway choices still pending live proof.

A gateway-issued model or Claude placement marked ``admin-pending`` in the
packaged apps contract is never qualified by source alone. Each request starts
unadmitted; authentication admits it only for a verified app admin, using the
same check the admin API applies. Unattended scopes are never admitted.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

ADMIN_PENDING = "admin-pending"

_admitted: ContextVar[bool] = ContextVar("admin_pending_admitted", default=False)


def admin_pending_admitted() -> bool:
    return _admitted.get()


def set_admin_pending_admission(admitted: bool) -> None:
    _admitted.set(admitted is True)


@contextmanager
def admin_pending_scope(admitted: bool) -> Iterator[None]:
    token = _admitted.set(admitted is True)
    try:
        yield
    finally:
        _admitted.reset(token)
