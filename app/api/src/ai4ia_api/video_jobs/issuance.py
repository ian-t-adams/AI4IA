"""Gateway-issued apps-lane video grants and gateway-supplied price data.

Two separately packaged files:

* ``data/apps_video_models.json`` is the grant: ``{"schemaVersion": 1,
  "models": [{"id": <profile id>}, ...]}``. It is empty, so no profile is
  issued and nothing can be submitted.
* ``data/apps_video_prices.json`` is SHA-256-pinned display data only. Version 2
  binds per-second rates by resolution or generated audio. Version 1 quotes
  only the original fixed option, never a variation on it.

An estimate exists only inside its window (start inclusive, end exclusive).
Unknown and automatic durations never imply zero cost or actual charges.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping

from .profiles import VideoDuration, VideoProfile, profile

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
PACKAGED_PATH = DATA_DIR / "apps_video_models.json"
PRICES_PATH = DATA_DIR / "apps_video_prices.json"
# Pin of the reviewed price package bytes; updated only with those bytes.
PRICES_SHA256 = "de63606f7805fb09dbf13038164cd49b682e7293f2cb72ce0ba9a71ac3db10f7"

_PRICE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_MAX_TIMESTAMP = 40


@dataclass(frozen=True, slots=True)
class PriceBinding:
    usd: float
    valid_from: datetime
    valid_until: datetime
    price_id: str
    per_second: bool = False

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


def requested_estimate(rate: Estimate, seconds: VideoDuration) -> Estimate:
    if rate.usd is None or seconds == "auto":
        return UNKNOWN_ESTIMATE
    return replace(rate, usd=float(Decimal(str(rate.usd)) * Decimal(str(seconds))))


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


def _usd(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= 100 or not math.isfinite(value):
        raise ValueError("price usd must be a positive bounded number")
    return float(value)


def _price(raw: Any) -> PriceBinding | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) != {"usd", "validFrom", "validUntil", "priceId"}:
        raise ValueError("price must be null or exactly usd, validFrom, validUntil and priceId")
    usd = _usd(raw["usd"])
    start = _timestamp(raw["validFrom"], "validFrom")
    end = _timestamp(raw["validUntil"], "validUntil")
    if not start < end:
        raise ValueError("a price window must end after it starts")
    price_id = raw["priceId"]
    if not isinstance(price_id, str) or not _PRICE_ID_RE.fullmatch(price_id):
        raise ValueError("priceId is malformed")
    return PriceBinding(usd, start, end, price_id)


def _document(data: bytes, label: str, *, prices: bool = False) -> dict[str, Any]:
    try:
        raw = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f"{label} is not valid JSON") from exc
    if (not isinstance(raw, dict) or type(raw.get("schemaVersion")) is not int
            or not isinstance(raw.get("models"), list)):
        raise ValueError(f"{label} needs a schema version and a models array")
    if raw["schemaVersion"] == 1 and set(raw) == {"schemaVersion", "models"}:
        return raw
    if prices and raw["schemaVersion"] == 2 and set(raw) == {
        "schemaVersion", "models", "priceId", "validFrom", "validUntil",
    }:
        return raw
    raise ValueError(f"{label} has an unsupported schema")


def _known(entry: dict[str, Any], label: str) -> VideoProfile:
    known = profile(entry["id"]) if isinstance(entry["id"], str) else None
    if known is None:
        raise ValueError(f"{label} id is not a confirmed profile")
    return known


def parse_issued_profiles(data: bytes) -> tuple[VideoProfile, ...]:
    """The grant: exactly ``{"id"}`` per issued profile, unique."""
    issued: list[VideoProfile] = []
    for entry in _document(data, "issued video-profile list")["models"]:
        if not isinstance(entry, dict) or set(entry) != {"id"}:
            raise ValueError("each issued profile is exactly id")
        issued.append(_known(entry, "issued profile"))
    if len({item.id for item in issued}) != len(issued):
        raise ValueError("issued profile ids must be unique")
    return tuple(issued)


def _second_rates(document: dict[str, Any]) -> Mapping[str, PriceBinding]:
    price_id = document["priceId"]
    if not isinstance(price_id, str) or not re.fullmatch("[0-9a-f]{64}", price_id):
        raise ValueError("The retail response digest is malformed")
    start = _timestamp(document["validFrom"], "validFrom")
    end = _timestamp(document["validUntil"], "validUntil")
    if not (document["validFrom"].endswith("Z") and document["validUntil"].endswith("Z") and start < end):
        raise ValueError("Expected a positive UTC price window")
    prices: dict[str, PriceBinding] = {}
    previous = ""
    for entry in document["models"]:
        if not isinstance(entry, dict) or set(entry) != {"id", "rateBy", "usdPerSecond"}:
            raise ValueError("Expected id, rateBy and usdPerSecond")
        model = _known(entry, "video rate")
        rates = entry["usdPerSecond"]
        if model.id <= previous or entry["rateBy"] != model.rate_by or not isinstance(rates, dict):
            raise ValueError("Expected unique ordered models with matching rate selectors")
        previous = model.id
        selectors = set()
        for option in model.options:
            value = option.fields[model.rate_by]
            selector = json.dumps(value) if isinstance(value, bool) else value
            selectors.add(selector)
            if selector in rates:
                prices[option.price_key(model.id)] = PriceBinding(
                    _usd(rates[selector]), start, end, price_id, per_second=True,
                )
        if not rates.keys() <= selectors:
            raise ValueError("Unknown rate selector")
    return prices


def parse_video_prices(data: bytes) -> Mapping[str, PriceBinding]:
    """Only the default option uses the historical model-only price key."""
    document = _document(data, "video price list", prices=True)
    if document["schemaVersion"] == 2:
        return _second_rates(document)
    prices: dict[str, PriceBinding] = {}
    seen: set[str] = set()
    for entry in document["models"]:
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
