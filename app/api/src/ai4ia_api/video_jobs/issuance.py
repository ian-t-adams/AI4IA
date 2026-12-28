"""Gateway-issued apps-lane video grants and gateway-supplied price data.

Two separately packaged files:

* ``data/apps_video_models.json`` is the grant: ``{"schemaVersion": 1,
  "models": [{"id": <profile id>}, ...]}``. It is empty, so no profile is
  issued and nothing can be submitted.
* ``data/apps_video_prices.json`` is price data only, in the same envelope with
  entries ``{"id": <profile id>, "price": null | {"usd", "validFrom",
  "validUntil", "priceId"}}``. Its exact bytes are pinned by SHA-256; any other
  bytes give no estimates. Prices never grant anything.

Prices are never computed or kept in source. An estimate exists only while
price data is inside its window (start inclusive, end exclusive); otherwise it
is unknown, never zero. ``usd`` is a requested-job estimate, not an actual charge.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from .profiles import VideoProfile, profile

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
PACKAGED_PATH = DATA_DIR / "apps_video_models.json"
PRICES_PATH = DATA_DIR / "apps_video_prices.json"
# Pin of the reviewed price package bytes; updated only with those bytes.
PRICES_SHA256 = "9f099d686e857c635e0563a520e153e68eb2cef8e10269a3ce2ea005a31b6721"

_PRICE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_MAX_TIMESTAMP = 40


@dataclass(frozen=True, slots=True)
class PriceBinding:
    usd: float
    valid_from: datetime
    valid_until: datetime
    price_id: str

    def current(self, now: datetime) -> bool:
        return self.valid_from <= now < self.valid_until


@dataclass(frozen=True, slots=True)
class Estimate:
    usd: float | None
    valid_from: datetime | None
    valid_until: datetime | None
    price_id: str | None

    @property
    def known(self) -> bool:
        return self.usd is not None

    def public(self) -> dict[str, Any]:
        return {
            "usd": self.usd,
            "known": self.known,
            "validFrom": self.valid_from.isoformat() if self.valid_from else None,
            "validUntil": self.valid_until.isoformat() if self.valid_until else None,
        }


UNKNOWN_ESTIMATE = Estimate(None, None, None, None)


def estimate(price: PriceBinding | None, now: datetime) -> Estimate:
    if price is None or not price.current(now):
        return UNKNOWN_ESTIMATE
    return Estimate(price.usd, price.valid_from, price.valid_until, price.price_id)


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if len({key for key, _ in pairs}) != len(pairs):
        raise ValueError("duplicate member")
    return dict(pairs)


def _timestamp(value: Any, label: str) -> datetime:
    if not isinstance(value, str) or not value or len(value) > _MAX_TIMESTAMP:
        raise ValueError(f"{label} must be an ISO 8601 timestamp")
    try:
        when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{label} must be an ISO 8601 timestamp") from exc
    if when.tzinfo is None:
        raise ValueError(f"{label} needs a time zone")
    return when


def _price(raw: Any) -> PriceBinding | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) != {"usd", "validFrom", "validUntil", "priceId"}:
        raise ValueError("price must be null or exactly usd, validFrom, validUntil and priceId")
    usd = raw["usd"]
    if isinstance(usd, bool) or not isinstance(usd, (int, float)) or not math.isfinite(usd) or not 0 < usd <= 100:
        raise ValueError("price usd must be a positive bounded number")
    start = _timestamp(raw["validFrom"], "validFrom")
    end = _timestamp(raw["validUntil"], "validUntil")
    if not start < end:
        raise ValueError("a price window must end after it starts")
    price_id = raw["priceId"]
    if not isinstance(price_id, str) or not _PRICE_ID_RE.fullmatch(price_id):
        raise ValueError("priceId is malformed")
    return PriceBinding(float(usd), start, end, price_id)


def _entries(data: bytes, label: str) -> list[Any]:
    try:
        raw = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f"{label} is not valid JSON") from exc
    if (
        not isinstance(raw, dict) or set(raw) != {"schemaVersion", "models"}
        or type(raw["schemaVersion"]) is not int or raw["schemaVersion"] != 1
        or not isinstance(raw["models"], list)
    ):
        raise ValueError(f"{label} must be schemaVersion 1 with a models array")
    return raw["models"]


def _known(entry: dict[str, Any], label: str) -> VideoProfile:
    known = profile(entry["id"]) if isinstance(entry["id"], str) else None
    if known is None:
        raise ValueError(f"{label} id is not a confirmed profile")
    return known


def parse_issued_profiles(data: bytes) -> tuple[VideoProfile, ...]:
    """The grant: exactly ``{"id"}`` per issued profile, unique."""
    issued: list[VideoProfile] = []
    for entry in _entries(data, "issued video-profile list"):
        if not isinstance(entry, dict) or set(entry) != {"id"}:
            raise ValueError("each issued profile is exactly id")
        issued.append(_known(entry, "issued profile"))
    if len({item.id for item in issued}) != len(issued):
        raise ValueError("issued profile ids must be unique")
    return tuple(issued)


def parse_video_prices(data: bytes) -> Mapping[str, PriceBinding]:
    """Only the default option uses the historical model-only price key."""
    prices: dict[str, PriceBinding] = {}
    seen: set[str] = set()
    for entry in _entries(data, "video price list"):
        if not isinstance(entry, dict) or set(entry) not in ({"id", "price"}, {"id", "optionId", "price"}):
            raise ValueError("each video price requires id, price and optionally optionId")
        item = _known(entry, "video price")
        key = item.option(entry.get("optionId", "default")).price_key(item.id)
        if key in seen:
            raise ValueError("video prices must be unique per model and option")
        seen.add(key)
        price = _price(entry["price"])
        if price is not None:
            prices[key] = price
    return prices


def load_issued_profiles(path: Path | None = None) -> tuple[VideoProfile, ...]:
    return parse_issued_profiles((path or PACKAGED_PATH).read_bytes())


def load_video_prices(path: Path | None = None, *, pin: str | None = None) -> Mapping[str, PriceBinding]:
    """The pinned price package; refuses any bytes other than the reviewed ones."""
    data = (path or PRICES_PATH).read_bytes()
    if hashlib.sha256(data).hexdigest() != (PRICES_SHA256 if pin is None else pin):
        raise ValueError("video price package does not match its pin")
    return parse_video_prices(data)
