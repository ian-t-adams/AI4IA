"""Server-minted RFC 9562 UUIDv7 Idempotency-Key for one video submission.

Never derived from user, browser or session identifiers and never accepted from
a client. A key is validated immediately before the single POST; a stale or
future-skewed key is refused locally and never replaced by a new key.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import uuid6

from .contract import IDEMPOTENCY_MAX_AGE_SECONDS, IDEMPOTENCY_MAX_FUTURE_SKEW_SECONDS

# Canonical lowercase, version nibble 7, RFC variant (bits 10 -> 8, 9, a or b).
_UUID7_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


class StaleIdempotencyKey(ValueError):
    pass


def mint_idempotency_key() -> str:
    return str(uuid6.uuid7()).lower()


def is_canonical_uuid7(value: str) -> bool:
    return isinstance(value, str) and bool(_UUID7_RE.fullmatch(value))


def key_timestamp(value: str) -> datetime:
    if not is_canonical_uuid7(value):
        raise StaleIdempotencyKey("not a canonical UUIDv7")
    millis = int(value[:8] + value[9:13], 16)
    return datetime.fromtimestamp(millis / 1000, tz=timezone.utc)


def require_fresh(value: str, now: datetime) -> None:
    age = now - key_timestamp(value)
    if age > timedelta(seconds=IDEMPOTENCY_MAX_AGE_SECONDS):
        raise StaleIdempotencyKey("key is too old")
    if age < -timedelta(seconds=IDEMPOTENCY_MAX_FUTURE_SKEW_SECONDS):
        raise StaleIdempotencyKey("key is in the future")
