"""Best-effort token, image, document, and avatar cost estimation.

Estimates are directional telemetry, never billing. Unsupported models or
option combinations remain explicitly cost-unknown rather than appearing free.
"""
from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_HALF_UP
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

_PACKAGED = Path(__file__).resolve().parents[1] / "data" / "pricing.json"
CostUnknownReason = Literal["usage_totals_mismatch"]


@dataclass(frozen=True)
class PriceRate:
    input_per_1m: float
    output_per_1m: float
    cache_read_per_1m: float | None = None


@dataclass(frozen=True)
class ContextPriceRate:
    above_input_tokens: int
    short: PriceRate
    long: PriceRate


@dataclass(frozen=True)
class CostEstimate:
    """A price-backed estimate only when the supplied usage can be priced."""

    micro_usd: int | None
    known: bool
    input_per_1m: float | None
    output_per_1m: float | None
    currency: str
    version: str | None
    reason: CostUnknownReason | None = None


@dataclass(frozen=True)
class OperationCostEstimate:
    """A non-token estimate with its billing basis preserved."""

    micro_usd: int | None
    known: bool
    pricing_basis: str | None
    billable_units: float | None
    billing_unit: str | None
    currency: str
    version: str | None


class PricingBook:
    def __init__(
        self,
        rates: dict[str, PriceRate | ContextPriceRate],
        *,
        currency: str,
        version: str | None,
        image_rates: dict[str, dict[str, Any]] | None = None,
        document_rates: dict[str, dict[str, Any]] | None = None,
        scoped_rates: dict[str, dict[str, PriceRate | ContextPriceRate]] | None = None,
        avatar_rates: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self._rates = rates
        self._image_rates = image_rates or {}
        self._document_rates = document_rates or {}
        self._avatar_rates = avatar_rates or {}
        self._currency = currency
        self._version = version
        self._scoped_rates = scoped_rates or {}

    @property
    def currency(self) -> str:
        return self._currency

    def without_models(self, models: set[str]) -> PricingBook:
        """Transitional local pricing must not infer gateway tariffs from provider rates."""
        if not models:
            return self
        return PricingBook(
            {key: value for key, value in self._rates.items() if key not in models},
            currency=self.currency, version=self.version,
            scoped_rates={key: value for key, value in self._scoped_rates.items() if key not in models},
            image_rates=self._image_rates, document_rates=self._document_rates,
            avatar_rates=self._avatar_rates,
        )

    @property
    def version(self) -> str | None:
        return self._version

    def _schedule(
        self, model_id: str, deployment: str | None,
    ) -> PriceRate | ContextPriceRate | None:
        if model_id in self._scoped_rates:
            return self._scoped_rates[model_id].get(deployment or "")
        return self._rates.get(model_id)

    def rate(
        self, model_id: str, *, deployment: str | None = None,
        prompt_tokens: int | None = None,
    ) -> PriceRate | None:
        schedule = self._schedule(model_id, deployment)
        if isinstance(schedule, ContextPriceRate):
            if type(prompt_tokens) is not int or prompt_tokens < 0:
                return None
            return schedule.long if prompt_tokens > schedule.above_input_tokens else schedule.short
        return schedule

    def snapshot_token_prices(
        self, model_id: str | None, *, deployment: str | None = None,
    ) -> PricingBook:
        """Freeze one call's token rates/version without a second cost calculator."""
        rate = self._schedule(model_id, deployment) if model_id is not None else None
        return PricingBook(
            {model_id: rate} if model_id is not None and rate is not None else {},
            currency=self._currency, version=self._version,
        )

    def estimate_token_bound(
        self, model_id: str, *, prompt_tokens: int, completion_tokens: int,
    ) -> CostEstimate:
        """Ceiling of a caller-proven token envelope under this exact price version.

        This does not establish a provider-attempt or billing bound. Admission
        must prove those separately; the shipping gateway cannot do so yet.
        """
        rate = self.rate(model_id, prompt_tokens=prompt_tokens)
        micro = None
        if rate is not None and self.currency == "USD" and self.version:
            micro = conservative_token_cost(
                prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
                input_rate=str(rate.input_per_1m), output_rate=str(rate.output_per_1m),
            )
        return CostEstimate(
            micro_usd=micro, known=micro is not None,
            input_per_1m=rate.input_per_1m if rate else None,
            output_per_1m=rate.output_per_1m if rate else None,
            currency=self.currency, version=self.version,
        )

    def estimate(
        self, model_id: str, *, prompt_tokens: int | None, completion_tokens: int | None,
        deployment: str | None = None, cache_read_tokens: int | None = None,
        cache_write_tokens: int | None = None,
        total_tokens: int | None = None, totals_mismatch: bool = False,
        calls: int = 1,
    ) -> CostEstimate:
        # A summed prompt cannot identify each call's tier. Per-call receipts
        # retain exact prices; an aggregate without that evidence stays unknown.
        rate = self.rate(
            model_id, deployment=deployment,
            prompt_tokens=prompt_tokens if calls == 1 else None,
        )
        totals_mismatch = totals_mismatch or (
            total_tokens is not None and prompt_tokens is not None and completion_tokens is not None
            and total_tokens != prompt_tokens + completion_tokens
        )
        cache_unknown = rate is not None and rate.cache_read_per_1m is not None and (
            cache_read_tokens is None or cache_write_tokens != 0
            or prompt_tokens is None or not 0 <= cache_read_tokens <= prompt_tokens
        )
        if (
            rate is None or prompt_tokens is None or completion_tokens is None
            or cache_unknown or totals_mismatch
        ):
            return CostEstimate(
                micro_usd=None,
                known=False,
                input_per_1m=rate.input_per_1m if rate else None,
                output_per_1m=rate.output_per_1m if rate else None,
                currency=self._currency,
                version=self._version,
                reason="usage_totals_mismatch" if totals_mismatch else None,
            )
        cached = cache_read_tokens if rate.cache_read_per_1m is not None else 0
        micro = round(
            (prompt_tokens - (cached or 0)) * rate.input_per_1m
            + (cached or 0) * (rate.cache_read_per_1m or 0)
            + completion_tokens * rate.output_per_1m
        )
        return CostEstimate(
            micro_usd=int(micro),
            known=True,
            input_per_1m=rate.input_per_1m,
            output_per_1m=rate.output_per_1m,
            currency=self._currency,
            version=self._version,
        )

    def estimate_image(
        self,
        model_id: str,
        *,
        size: str | None,
        quality: str | None,
        count: int = 1,
    ) -> OperationCostEstimate:
        rate = self._image_rates.get(model_id)
        if rate is None or count <= 0:
            return self._unknown_operation()

        basis = str(rate.get("basis") or "")
        per_image_cost: Decimal | None = None
        billable_units = Decimal(count)
        billing_unit = "image"
        try:
            if basis == "image":
                per_image_cost = _decimal(rate["perImageUsd"])
            elif basis in {"megapixel", "megapixel_tiered"}:
                megapixels = _megapixels(size)
                if megapixels is None:
                    return self._unknown_operation()
                billable_units = megapixels * Decimal(count)
                billing_unit = "megapixel"
                if basis == "megapixel":
                    per_image_cost = megapixels * _decimal(rate["perMegapixelUsd"])
                else:
                    initial = _decimal(rate["initialMegapixelUsd"])
                    additional = _decimal(rate["additionalMegapixelUsd"])
                    per_image_cost = initial + max(Decimal(0), megapixels - Decimal(1)) * additional
            elif basis == "quality_size":
                if not size or not quality:
                    return self._unknown_operation()
                prices = rate.get("pricesUsd")
                if not isinstance(prices, dict):
                    return self._unknown_operation()
                raw_price = prices.get(f"{quality}:{size}")
                if raw_price is None:
                    return self._unknown_operation()
                per_image_cost = _decimal(raw_price)
            else:
                return self._unknown_operation()
        except (InvalidOperation, KeyError, TypeError, ValueError):
            return self._unknown_operation()

        return OperationCostEstimate(
            micro_usd=_to_micro_usd(per_image_cost * Decimal(count)),
            known=True,
            pricing_basis=basis,
            billable_units=float(billable_units),
            billing_unit=billing_unit,
            currency=self._currency,
            version=self._version,
        )

    def estimate_pages(self, model_id: str, *, pages: int) -> OperationCostEstimate:
        rate = self._document_rates.get(model_id)
        if rate is None or pages <= 0 or rate.get("basis") != "page":
            return self._unknown_operation()
        try:
            per_page = _decimal(rate["perPageUsd"])
        except (InvalidOperation, KeyError, TypeError, ValueError):
            return self._unknown_operation()
        return OperationCostEstimate(
            micro_usd=_to_micro_usd(per_page * Decimal(pages)),
            known=True,
            pricing_basis="page",
            billable_units=float(pages),
            billing_unit="page",
            currency=self._currency,
            version=self._version,
        )

    def estimate_avatar(self, model_id: str, *, count: int = 1) -> OperationCostEstimate:
        """Per-avatar creation estimate; an absent or malformed rate is unknown, never free."""
        rate = self._avatar_rates.get(model_id)
        if rate is None or count <= 0 or rate.get("basis") != "avatar":
            return self._unknown_operation()
        try:
            per_avatar = _decimal(rate["perAvatarUsd"])
        except (InvalidOperation, KeyError, TypeError, ValueError):
            return self._unknown_operation()
        if not per_avatar.is_finite() or per_avatar <= 0:
            return self._unknown_operation()
        return OperationCostEstimate(
            micro_usd=_to_micro_usd(per_avatar * Decimal(count)),
            known=True,
            pricing_basis="avatar",
            billable_units=float(count),
            billing_unit="avatar",
            currency=self._currency,
            version=self._version,
        )

    def estimate_avatar_seconds(self, model_id: str, *, seconds: int) -> OperationCostEstimate:
        """Live avatar time billed per second from a per-minute list price.

        An absent or malformed rate, or a non-positive whole-second count, is
        unknown, never free.
        """
        rate = self._avatar_rates.get(model_id)
        if (
            rate is None or type(seconds) is not int or seconds <= 0
            or rate.get("basis") != "second"
        ):
            return self._unknown_operation()
        try:
            per_minute = _decimal(rate["perMinuteUsd"])
        except (InvalidOperation, KeyError, TypeError, ValueError):
            return self._unknown_operation()
        if not per_minute.is_finite() or per_minute <= 0:
            return self._unknown_operation()
        return OperationCostEstimate(
            micro_usd=_to_micro_usd(per_minute * Decimal(seconds) / Decimal(60)),
            known=True,
            pricing_basis="second",
            billable_units=float(seconds),
            billing_unit="second",
            currency=self._currency,
            version=self._version,
        )

    def _unknown_operation(self) -> OperationCostEstimate:
        return OperationCostEstimate(
            micro_usd=None,
            known=False,
            pricing_basis=None,
            billable_units=None,
            billing_unit=None,
            currency=self._currency,
            version=self._version,
        )


def _catalog_sku_deployments(model_id: str) -> list[tuple[str, str]]:
    """(SKU, deployment name) pairs for one catalog model; the API-only dependency."""
    from ..catalog import load_catalog

    model = load_catalog().get(model_id)
    return [(option.sku, option.deploymentName) for option in model.options] if model is not None else []


def _no_deployments(_model_id: str) -> tuple[tuple[str, str], ...]:
    return ()


def _parse(
    raw: dict[str, Any], sku_deployments: Callable[[str], Iterable[tuple[str, str]]],
) -> PricingBook:
    currency = raw.get("currency", "USD")
    version = raw.get("version")
    rates: dict[str, PriceRate | ContextPriceRate] = {}
    for model_id, entry in (raw.get("models") or {}).items():
        if not isinstance(entry, dict):
            continue
        in_rate = entry.get("inputPer1M")
        out_rate = entry.get("outputPer1M")
        if in_rate is None and out_rate is None:
            continue
        rates[model_id] = PriceRate(
            input_per_1m=float(in_rate or 0.0),
            output_per_1m=float(out_rate or 0.0),
        )
    scoped_rates: dict[str, dict[str, PriceRate | ContextPriceRate]] = {}
    for model_id, sku_rates in (raw.get("tokenRatesBySku") or {}).items():
        # A scoped row stays scoped even with no resolvable deployment, so its
        # deployment-free lookup is unknown rather than a base-table price.
        scoped_rates[model_id] = {}
        for sku, deployment in sku_deployments(model_id):
            entry = sku_rates.get(sku)
            if isinstance(entry, dict):
                rate = _token_rate(entry)
                long = entry.get("longContext")
                if long is not None:
                    threshold = long["aboveInputTokens"]
                    if type(threshold) is not int or threshold <= 0:
                        raise ValueError("longContext requires a positive integer input threshold")
                    scoped_rates[model_id][deployment] = ContextPriceRate(
                        threshold, rate, _token_rate(long),
                    )
                else:
                    scoped_rates[model_id][deployment] = rate
    return PricingBook(
        rates,
        currency=currency,
        version=version,
        image_rates=_operation_rates(raw.get("imageModels")),
        document_rates=_operation_rates(raw.get("documentModels")),
        scoped_rates=scoped_rates,
        avatar_rates=_operation_rates(raw.get("avatarModels")),
    )


def _token_rate(entry: dict[str, Any]) -> PriceRate:
    values = [float(entry[key]) for key in ("inputPer1M", "outputPer1M", "cacheReadPer1M")]
    if any(not _decimal(value).is_finite() or value < 0 for value in values):
        raise ValueError("token rates must be finite and nonnegative")
    return PriceRate(*values)


def _operation_rates(raw: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, dict):
        return {}
    return {str(model_id): entry for model_id, entry in raw.items() if isinstance(entry, dict)}


def _decimal(value: Any) -> Decimal:
    return Decimal(str(value))


def conservative_token_cost(
    *, prompt_tokens: int, completion_tokens: int, input_rate: str, output_rate: str,
) -> int | None:
    """One ceiling calculator for reservation and settlement of frozen rates."""
    if any(type(value) is not int or value < 0 for value in (prompt_tokens, completion_tokens)):
        return None
    try:
        rates = (_decimal(input_rate), _decimal(output_rate))
        if any(not rate.is_finite() or rate < 0 for rate in rates):
            return None
        cost = (prompt_tokens * rates[0] + completion_tokens * rates[1]).to_integral_value(
            rounding=ROUND_CEILING,
        )
        return int(cost) if 0 <= cost <= 2**53 - 1 else None
    except (InvalidOperation, ValueError, OverflowError):
        return None


def _megapixels(size: str | None) -> Decimal | None:
    if not size:
        return None
    dimensions = size.lower().split("x", maxsplit=1)
    if len(dimensions) != 2:
        return None
    try:
        width = Decimal(dimensions[0])
        height = Decimal(dimensions[1])
    except InvalidOperation:
        return None
    if width <= 0 or height <= 0:
        return None
    return width * height / Decimal(1_000_000)


def _to_micro_usd(cost_usd: Decimal) -> int:
    return int((cost_usd * Decimal(1_000_000)).to_integral_value(rounding=ROUND_HALF_UP))


def _load(
    explicit_path: str | None, sku_deployments: Callable[[str], Iterable[tuple[str, str]]],
) -> PricingBook:
    path = Path(explicit_path) if explicit_path else _PACKAGED
    if not path.exists():
        # Missing price book is non-fatal: everything is recorded as cost-unknown.
        return PricingBook({}, currency="USD", version=None)
    return _parse(json.loads(path.read_text(encoding="utf-8")), sku_deployments)


@lru_cache
def load_pricing(explicit_path: str | None = None) -> PricingBook:
    return _load(explicit_path, _catalog_sku_deployments)


@lru_cache
def load_model_pricing(explicit_path: str | None = None) -> PricingBook:
    """The same price book and calculator, keyed by model id alone, without the catalog.

    Every deployment-free lookup equals ``load_pricing()``'s. SKU-scoped token rows
    have no deployments here, so a deployment-scoped lookup of one is unknown,
    never a different price. The operational canary runs on this stdlib-only path
    because its workflow installs none of the API's runtime dependencies.
    """
    return _load(explicit_path, _no_deployments)
