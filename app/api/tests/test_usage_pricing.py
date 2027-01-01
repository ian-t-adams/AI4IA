"""Pricing book estimation: micro-USD math, snapshots, and unknown handling."""
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ai4ia_api.model_evidence import ModelCallRecorder
from ai4ia_api.usage.pricing import PriceRate, PricingBook, load_model_pricing, load_pricing

_CATALOG_PATH = Path(__file__).resolve().parents[3] / "infra" / "models.json"


def _book() -> PricingBook:
    return PricingBook(
        {"gpt-x": PriceRate(input_per_1m=2.0, output_per_1m=8.0)},
        currency="USD",
        version="test-1",
    )


def test_estimate_known_model_micro_usd():
    est = _book().estimate("gpt-x", prompt_tokens=1_000_000, completion_tokens=1_000_000)
    assert est.known is True
    # 1M * 2.0 + 1M * 8.0 = 10.0 USD = 10_000_000 micro-USD.
    assert est.micro_usd == 10_000_000
    assert est.input_per_1m == 2.0
    assert est.output_per_1m == 8.0
    assert est.version == "test-1"


def test_estimate_small_token_counts_round_to_micro():
    est = _book().estimate("gpt-x", prompt_tokens=100, completion_tokens=50)
    # 100*2.0 + 50*8.0 = 600 micro-USD.
    assert est.micro_usd == 600
    assert est.known is True


@pytest.mark.parametrize("total", [82, 80, 26, 27, None])
def test_unreconciled_token_totals_have_unknown_cost_without_losing_frozen_prices(total):
    estimate = _book().estimate(
        "gpt-x", prompt_tokens=22, completion_tokens=5, total_tokens=total,
    )
    known = total in (None, 27)
    assert estimate.known is known
    assert estimate.micro_usd == (84 if known else None)
    assert estimate.reason == (None if known else "usage_totals_mismatch")
    assert (estimate.input_per_1m, estimate.output_per_1m, estimate.version) == (2.0, 8.0, "test-1")


@pytest.mark.parametrize("mismatch", [False, True])
def test_aggregate_mismatch_remains_unpriced_even_when_the_summed_totals_agree(mismatch):
    estimate = _book().estimate(
        "gpt-x", prompt_tokens=122, completion_tokens=10, total_tokens=132,
        totals_mismatch=mismatch,
    )
    assert estimate.known is not mismatch
    assert estimate.micro_usd == (None if mismatch else 324)


def test_estimate_unknown_model_is_not_known():
    est = _book().estimate("nope", prompt_tokens=10, completion_tokens=10)
    assert est.known is False
    assert est.micro_usd is None
    assert est.input_per_1m is None


def test_estimate_missing_tokens_is_unknown():
    est = _book().estimate("gpt-x", prompt_tokens=None, completion_tokens=5)
    assert est.known is False
    assert est.micro_usd is None
    # The rate snapshot is still surfaced even when tokens are missing.
    assert est.input_per_1m == 2.0


def test_load_pricing_missing_path_returns_empty_book():
    book = load_pricing("F:/definitely/not/here/pricing.json")
    assert book.rate("gpt-5.2") is None
    est = book.estimate("gpt-5.2", prompt_tokens=10, completion_tokens=10)
    assert est.known is False


def test_packaged_pricing_loads_and_has_token_models():
    book = load_pricing()
    # The packaged book should price at least one common chat model.
    est = book.estimate("gpt-5.2", prompt_tokens=1_000_000, completion_tokens=0)
    assert est.known is True
    assert est.micro_usd is not None and est.micro_usd > 0


def test_packaged_price_version_survives_receipts_without_weakening_redaction():
    packaged = load_pricing()
    assert packaged.version
    for book in (
        packaged,
        PricingBook({"gpt-5.2": packaged.rate("gpt-5.2")}, currency="USD", version="a" * 40),
    ):
        recorder = ModelCallRecorder(
            model_id="gpt-5.2", deployment="synthetic-deployment", pricing=book,
        )
        call = recorder.start("synthetic-deployment", "chat")
        call.request({"messages": [{"role": "user", "content": "synthetic"}]})
        call.report_usage({"prompt_tokens": 10, "completion_tokens": 5}, completed=True)
        evidence = json.loads(call.snapshot().model_dump_json())
        assert evidence["cost"]["coverage"] == "known"
        assert evidence["cost"]["priceVersion"] == (packaged.version if book is packaged else None)


def test_disabled_model_retains_exact_sku_prices_for_accepted_work(tmp_path, monkeypatch):
    from ai4ia_api import catalog as catalog_module

    catalog = catalog_module.load_catalog().model_copy(deep=True)
    entry = catalog.get("claude-opus-5")
    assert entry is not None
    option = next(option for option in entry.options if option.sku == "DataZoneStandard")
    monkeypatch.setattr(catalog_module, "load_catalog", lambda: catalog)
    packaged = Path(__file__).parents[1] / "src" / "ai4ia_api" / "data" / "pricing.json"
    for enabled in (True, False):
        entry.runtimeEnabled = enabled
        path = tmp_path / f"pricing-{enabled}.json"
        path.write_bytes(packaged.read_bytes())
        book = load_pricing(str(path))
        estimate = book.estimate(
            entry.id, deployment=option.deploymentName,
            prompt_tokens=100, completion_tokens=10, cache_read_tokens=0, cache_write_tokens=0,
        )
        assert estimate.known and estimate.micro_usd == 825
        assert (estimate.input_per_1m, estimate.output_per_1m) == (5.5, 27.5)
        assert catalog.get(entry.id) is entry
        assert catalog.for_deployment(option.deploymentName) is entry
        assert (catalog.resolve_deployment(entry.id) is not None) is enabled


_PACKAGED_PRICING = Path(__file__).parents[1] / "src" / "ai4ia_api" / "data" / "pricing.json"


def test_catalog_free_view_prices_every_deployment_free_lookup_identically():
    from ai4ia_api.catalog import load_catalog

    full, view = load_pricing(), load_model_pricing()
    raw = json.loads(_PACKAGED_PRICING.read_text(encoding="utf-8"))
    scoped = raw["tokenRatesBySku"]
    assert scoped, "the SKU-scoped branch this view exists for is no longer exercised"
    assert (view.version, view.currency) == (full.version, full.currency)
    for model_id in sorted(set(raw["models"]) | set(scoped) | {"not-in-the-price-book"}):
        assert view.rate(model_id) == full.rate(model_id), model_id
        for book in (full, view):
            assert book.snapshot_token_prices(model_id).version == full.version
        assert view.estimate_token_bound(
            model_id, prompt_tokens=1024, completion_tokens=64,
        ) == full.estimate_token_bound(model_id, prompt_tokens=1024, completion_tokens=64)
        assert view.estimate(model_id, prompt_tokens=12, completion_tokens=1) == full.estimate(
            model_id, prompt_tokens=12, completion_tokens=1,
        )
    # Control: the scoped rows stay unknown without a deployment in both books
    # (their base `models` rows must not leak through), and only the catalog
    # book prices an exact deployment.
    for model_id, sku_rates in scoped.items():
        assert model_id in raw["models"] or all("longContext" in rate for rate in sku_rates.values())
        assert full.rate(model_id) is None and view.rate(model_id) is None
        entry = load_catalog().get(model_id)
        assert entry is not None
        for option in (option for option in entry.options if option.sku in sku_rates):
            for prompt in (0, 100_000, 100_001, 1_000_000):
                assert full.rate(model_id, deployment=option.deploymentName, prompt_tokens=prompt) is not None
                assert view.rate(model_id, deployment=option.deploymentName, prompt_tokens=prompt) is None


def test_catalog_free_view_never_imports_the_catalog_or_application_settings():
    probe = (
        "import sys\n"
        "from ai4ia_api.usage import pricing\n"
        "assert getattr(pricing, sys.argv[1])().version\n"
        "print(sorted(name for name in sys.modules if name.startswith(('pydantic', 'ai4ia_api.'))))\n"
    )
    loaded = {}
    for loader in ("load_model_pricing", "load_pricing"):
        result = subprocess.run(
            [sys.executable, "-c", probe, loader], capture_output=True, text=True, timeout=60,
            cwd=Path(__file__).parents[1],
            env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[1] / "src")},
        )
        assert result.returncode == 0, result.stderr
        loaded[loader] = set(ast.literal_eval(result.stdout.strip()))
    assert loaded["load_model_pricing"] == {"ai4ia_api.usage", "ai4ia_api.usage.pricing"}
    # Control: the same probe observes the catalog path, so the check is not vacuous.
    assert {"ai4ia_api.catalog", "pydantic"} <= loaded["load_pricing"]


def test_packaged_flux_image_rates_preserve_each_meter_basis():
    book = load_pricing()

    fixed = book.estimate_image(
        "FLUX-1.1-pro", size="1024x1024", quality="auto"
    )
    tiered = book.estimate_image(
        "FLUX.2-pro", size="1024x1024", quality="auto"
    )
    megapixel = book.estimate_image(
        "FLUX.2-flex", size="1024x1440", quality="auto"
    )

    assert fixed.known and fixed.micro_usd == 40_000
    assert fixed.pricing_basis == "image"
    assert tiered.known and tiered.micro_usd == 30_729
    assert tiered.pricing_basis == "megapixel_tiered"
    assert megapixel.known and megapixel.micro_usd == 73_728
    assert megapixel.billable_units == 1.47456


def test_openai_and_mai_image_models_remain_unknown_without_azure_meter():
    book = load_pricing()

    openai = book.estimate_image(
        "gpt-image-1.5", size="1024x1536", quality="high"
    )
    assert openai.known is False and openai.micro_usd is None
    for model in ("MAI-Image-2.5", "MAI-Image-2.6", "MAI-Image-2.6-Flash"):
        mai = book.estimate_image(model, size="1024x1024", quality="auto")
        assert mai.known is False and mai.micro_usd is None, model


def test_astra_uses_published_azure_short_context_estimate():
    estimate = load_pricing().estimate(
        "gpt-6-astra", prompt_tokens=1_000_000, completion_tokens=1_000_000
    )
    assert estimate.known is True
    assert estimate.input_per_1m == 10.0
    assert estimate.output_per_1m == 50.0
    assert estimate.micro_usd == 60_000_000


def test_transcription_retail_candidate_is_not_runtime_pricing():
    path = Path(__file__).parents[1] / "src" / "ai4ia_api" / "data" / "pricing.json"
    reference = json.loads(path.read_text(encoding="utf-8"))["referenceModalityModels"]["gpt-transcribe"]
    assert reference["basis"] == "per_audio_hour" and reference["audio"]["perHourUsd"] == 0.297
    assert reference["runtimeEstimate"] == "unknown" and reference["azureBillingVerified"] is False
    assert reference["retailSource"]["meterId"] == "1b91bea6-9590-5683-bc7b-cb9fced28e3a"
    estimate = load_pricing().estimate("gpt-transcribe", prompt_tokens=1_000_000, completion_tokens=1_000_000)
    assert not estimate.known and estimate.micro_usd is None


def test_realtime_modality_reference_is_not_a_flat_azure_price():
    root = Path(__file__).resolve().parents[3]
    raw = json.loads(
        (root / "app/api/src/ai4ia_api/data/pricing.json").read_text(encoding="utf-8")
    )
    source = json.loads((root / "infra/models.json").read_text(encoding="utf-8"))
    references = raw["referenceModalityModels"]
    # Every GA-only realtime addition needs an explicitly sourced schedule,
    # even though the current mixed-modality ledger must remain cost-unknown.
    required = [m for m in source["catalog"] if m.get("requiredRealtimeProtocol") == "ga"]
    assert required
    for model in required:
        reference = references[model["name"]]
        assert {d["version"] for d in model["deployments"]} == {reference["catalogVersion"]}
        assert reference["provider"] == "OpenAI"
        assert reference["currency"] == "USD"
        assert reference["basis"] == "per_1m_modality_tokens"
        assert reference["azureBillingVerified"] is False
        assert reference["runtimeEstimate"] == "unknown"
        assert model["name"] not in raw["models"]

    reference = references["gpt-realtime-1.5"]
    assert reference["sourceUrl"] == "https://developers.openai.com/api/docs/models/gpt-realtime-1.5"
    assert reference["observedAt"] == "2026-09-10"
    assert reference["text"] == {"inputPer1M": 4.0, "cachedInputPer1M": 0.4, "outputPer1M": 16.0}
    assert reference["audio"] == {"inputPer1M": 32.0, "cachedInputPer1M": 0.4, "outputPer1M": 64.0}
    assert reference["image"] == {"inputPer1M": 5.0, "cachedInputPer1M": 0.5}

    for model in required:
        # Known text-only control; identical mixed-modality totals stay unknown.
        text = references[model["name"]]["text"]
        fixture = PricingBook(
            {"text-only-fixture": PriceRate(text["inputPer1M"], text["outputPer1M"])},
            currency="USD", version=raw["version"],
        )
        known = fixture.estimate(
            "text-only-fixture", prompt_tokens=1_000_000, completion_tokens=1_000_000,
        )
        assert known.known
        assert known.micro_usd == round((text["inputPer1M"] + text["outputPer1M"]) * 1_000_000)
        for prompt, completion in ((1_000_000, 1_000_000), (None, None)):
            unknown = load_pricing().estimate(
                model["name"], prompt_tokens=prompt, completion_tokens=completion,
            )
            assert not unknown.known and unknown.micro_usd is None
            assert unknown.input_per_1m is None and unknown.output_per_1m is None
        bound = load_pricing().snapshot_token_prices(model["name"]).estimate_token_bound(
            model["name"], prompt_tokens=1_000_000, completion_tokens=1_000_000,
        )
        assert not bound.known and bound.micro_usd is None


@pytest.mark.parametrize("model_id,rates,meter_ids", [
    (
        "gpt-realtime-2.1",
        ((4.0, 0.4, 24.0), (32.0, 0.4, 64.0), (5.0, 0.5)),
        {
            "textInput": "9f9064f0-859d-581c-bd0b-f7d23e2e7b2c",
            "textCachedInput": "b573bf6c-f8e6-541f-8b4b-da854e7bcbc3",
            "textOutput": "a419ed11-a11c-527b-8957-9afb58b77e6e",
            "audioInput": "34344c3d-465f-56e2-b406-d0ebd58f91d1",
            "audioCachedInput": "568b8b5a-1a0f-576b-b563-4d3473d68e35",
            "audioOutput": "b75a1221-f3ec-5f84-9c09-8da9d28f88e8",
            "imageInput": "3a6187e4-2485-571a-b9fa-28c264222c8e",
            "imageCachedInput": "2a1b9107-c0ff-5610-b467-584e6b29616c",
        },
    ),
    (
        "gpt-realtime-2.1-mini",
        ((0.6, 0.06, 2.4), (10.0, 0.3, 20.0), (0.8, 0.08)),
        {
            "textInput": "28fd376c-06fd-55db-88f8-4e6202e0dfcd",
            "textCachedInput": "e0f0c184-582e-50df-8b78-a78dd108b79b",
            "textOutput": "a433c97d-a133-56ff-b822-3e8b341da41f",
            "audioInput": "e4abdb4e-4667-5834-b124-f232bf081887",
            "audioCachedInput": "57ce43f3-a7ac-5bbd-a0ef-b121eb813caf",
            "audioOutput": "9e679ddd-f3f6-5e37-94ce-52db891b35d9",
            "imageInput": "cfee3566-a2b7-5cab-9693-b082202e3b9b",
            "imageCachedInput": "54eea545-94db-5418-9242-102cd4753cff",
        },
    ),
])
def test_realtime_successor_retail_references_keep_exact_modality_meters(model_id, rates, meter_ids):
    path = Path(__file__).parents[1] / "src" / "ai4ia_api" / "data" / "pricing.json"
    reference = json.loads(path.read_text(encoding="utf-8"))["referenceModalityModels"][model_id]
    assert reference["sourceUrl"] == "https://prices.azure.com/api/retail/prices?api-version=2023-01-01-preview"
    assert reference["observedAt"] == "2026-09-23"
    assert reference["retailPricesVerified"] is True
    assert reference["azureBillingVerified"] is False
    assert reference["runtimeEstimate"] == "unknown"
    assert reference["retailSource"] == {
        "serviceName": "Foundry Models", "productName": "Azure OpenAI Media",
        "armRegionName": "eastus2", "deploymentSku": "GlobalStandard",
        "type": "Consumption", "unitOfMeasure": "1M", "tierMinimumUnits": 0,
        "isPrimaryMeterRegion": True, "effectiveStartDate": "2026-07-01T00:00:00Z",
        "meterIds": meter_ids,
    }
    for modality, expected in zip(("text", "audio", "image"), rates, strict=True):
        keys = ("inputPer1M", "cachedInputPer1M", "outputPer1M")[:len(expected)]
        assert reference[modality] == dict(zip(keys, expected, strict=True))


@pytest.mark.parametrize(("model_id", "input_rate", "output_rate", "micro_usd"), [
    # Microsoft's 2026-09-22 GPT-6 Sol/Luna launch post, Global Standard short context.
    ("gpt-6-sol", 2.0, 10.0, 12_000_000),
    ("gpt-6-luna", 0.1, 0.5, 600_000),
    # Azure Retail Prices API '5.5 ShortCo inp Gl' / '5.5 ShortCo opt Gl'.
    ("gpt-5.5", 5.0, 30.0, 35_000_000),
])
def test_new_gpt_deployments_use_sourced_short_context_estimates(
    model_id, input_rate, output_rate, micro_usd,
):
    catalog = json.loads(_CATALOG_PATH.read_text(encoding="utf-8"))
    naming = catalog["naming"]
    entry = next(model for model in catalog["catalog"] if model["name"] == model_id)
    book = load_pricing()
    assert len(entry["deployments"]) == 4
    for deployment in entry["deployments"]:
        name = (
            f"{model_id}-{naming['subscriptionToken']}-{deployment['region']}"
            f"-{naming['skuShort'][deployment['sku']]}"
        )
        estimate = book.estimate(
            model_id, prompt_tokens=1_000_000, completion_tokens=1_000_000, deployment=name,
        )
        assert estimate.known is True, name
        assert (estimate.input_per_1m, estimate.output_per_1m) == (input_rate, output_rate), name
        assert estimate.micro_usd == micro_usd, name


@pytest.mark.parametrize("model_id", ["gpt-6-sol", "gpt-6-luna", "gpt-5.5"])
def test_new_model_receipts_keep_known_cost_and_the_packaged_price_version(model_id):
    packaged = load_pricing()
    assert packaged.version
    for book, expected in (
        (packaged, packaged.version),
        # Control: the unchanged receipt identifier/redaction path drops a
        # token-shaped version, so the packaged assertion is not vacuous.
        (PricingBook({model_id: packaged.rate(model_id)}, currency="USD", version="a" * 40), None),
    ):
        recorder = ModelCallRecorder(model_id=model_id, deployment="synthetic-deployment", pricing=book)
        call = recorder.start("synthetic-deployment", "responses")
        call.request({"input": [{"role": "user", "content": "synthetic"}], "max_output_tokens": 16})
        call.report_usage({"prompt_tokens": 10, "completion_tokens": 5}, completed=True)
        evidence = json.loads(call.snapshot().model_dump_json())
        assert evidence["api"] == "responses"
        assert evidence["cost"]["coverage"] == "known"
        assert evidence["cost"]["priceVersion"] == expected


def test_gpt_image_25_token_meters_stay_cost_unknown_beside_a_mapped_image_meter():
    book = load_pricing()
    for model_id in ("gpt-image-2.5-flare", "gpt-image-2.5-sunburst"):
        for quality in ("auto", "high"):
            estimate = book.estimate_image(model_id, size="1024x1024", quality=quality)
            assert estimate.known is False and estimate.micro_usd is None, (model_id, quality)
        # Their per-token retail meters are not flattened into the token book.
        assert book.rate(model_id) is None
    # Control: the same call shape is priced for an image model with a mapped meter.
    control = book.estimate_image("FLUX.2-pro", size="1024x1024", quality="auto")
    assert control.known is True and control.micro_usd == 30_729


def test_quality_size_basis_is_supported_without_inventing_packaged_rates():
    book = PricingBook(
        {},
        currency="USD",
        version="test",
        image_rates={
            "future-image": {
                "basis": "quality_size",
                "pricesUsd": {"high:1024x1024": 0.125},
            }
        },
    )

    estimate = book.estimate_image(
        "future-image", size="1024x1024", quality="high"
    )

    assert estimate.known is True
    assert estimate.micro_usd == 125_000


def test_mistral_document_rates_are_page_based():
    book = load_pricing()

    document_ai = book.estimate_pages("mistral-document-ai-2512", pages=7)
    ocr = book.estimate_pages("mistral-ocr-4-0", pages=7)

    assert document_ai.known and document_ai.micro_usd == 21_000
    assert document_ai.billing_unit == "page"
    assert ocr.known and ocr.micro_usd == 28_000


def test_content_understanding_page_and_contextualization_rates():
    book = load_pricing()

    minimal = book.estimate_pages(
        "content-understanding-document-minimal", pages=3
    )
    basic = book.estimate_pages(
        "content-understanding-document-basic", pages=3
    )
    standard = book.estimate_pages(
        "content-understanding-document-standard", pages=3
    )
    context = book.estimate(
        "content-understanding-contextualization-standard",
        prompt_tokens=1_000_000,
        completion_tokens=0,
    )
    advanced = book.estimate(
        "content-understanding-contextualization-advanced",
        prompt_tokens=1_000_000,
        completion_tokens=0,
    )

    assert minimal.micro_usd == 30
    assert basic.micro_usd == 3_000
    assert standard.micro_usd == 15_000
    assert context.micro_usd == 1_000_000
    # Microsoft publishes advanced contextualization at $3.00 per 1M tokens --
    # 3x standard, not 1.5x. Pinning the ratio here keeps the two rows honest
    # relative to each other if either rate is ever re-sourced.
    assert advanced.micro_usd == 3_000_000
    assert advanced.micro_usd == context.micro_usd * 3


# Categories billed per token. Other modalities use their own explicit price-book
# sections where an unambiguous meter exists and remain cost-unknown otherwise.
_TOKEN_BILLED_CATEGORIES = frozenset(
    {"chat", "chat-fast", "reasoning", "reasoning-oss", "research", "router", "embedding"}
)


def test_every_token_billed_catalog_model_has_a_price() -> None:
    """A token-billed model must never ship unpriced.

    Without this gate a catalog addition silently books every call at *cost
    unknown*, which reads as zero spend on the usage dashboard. That is exactly
    how the gpt-5.6 family shipped with no rates. Adding a model to
    infra/models.json is therefore a two-file change: the catalog and this book.
    """
    catalog = json.loads(
        (Path(__file__).resolve().parents[3] / "infra" / "models.json").read_text(
            encoding="utf-8"
        )
    )
    book = load_pricing()
    missing = sorted(
        f"{model['name']}/{deployment['sku']}"
        for model in catalog["catalog"]
        for deployment in model["deployments"]
        if model["category"] in _TOKEN_BILLED_CATEGORIES and book.rate(
            model["name"], deployment=(
                f"{model['name']}-{catalog['naming']['subscriptionToken']}-{deployment['region']}"
                f"-{catalog['naming']['skuShort'][deployment['sku']]}"
            ), prompt_tokens=0,
        ) is None
    )
    assert not missing, (
        "token-billed catalog models with no entry in pricing.json: "
        f"{missing}. Add per-1M USD rates from the Azure Retail Prices API "
        "(serviceName eq 'Foundry Models') or official provider documentation, for the exact SKU."
    )


def test_packaged_pricing_rates_are_positive_and_sane() -> None:
    """Guard against a zero/negative rate silently zeroing out cost."""
    raw = json.loads(
        (
            Path(__file__).resolve().parents[1]
            / "src"
            / "ai4ia_api"
            / "data"
            / "pricing.json"
        ).read_text(encoding="utf-8")
    )
    for name, entry in raw["models"].items():
        assert entry["inputPer1M"] > 0, f"{name} has a non-positive input rate"
        # Embeddings legitimately have no output charge; everything else must.
        assert entry["outputPer1M"] >= 0, f"{name} has a negative output rate"
        assert entry["outputPer1M"] >= entry["inputPer1M"] or entry["outputPer1M"] == 0.0, (
            f"{name} prices output below input, which no Foundry meter does — "
            "likely a transposed or stale rate"
        )
    for name, entry in raw["imageModels"].items():
        numeric_rates = [
            value
            for key, value in entry.items()
            if key.endswith("Usd") and isinstance(value, (int, float))
        ]
        if isinstance(entry.get("pricesUsd"), dict):
            numeric_rates.extend(entry["pricesUsd"].values())
        assert numeric_rates and all(rate > 0 for rate in numeric_rates), (
            f"{name} has a missing or non-positive image rate"
        )
    for name, entry in raw["documentModels"].items():
        assert entry["perPageUsd"] > 0, (
            f"{name} has a non-positive per-page rate"
        )
    rate_fields = {"avatar": "perAvatarUsd", "second": "perMinuteUsd"}
    for name, entry in raw["avatarModels"].items():
        assert entry["basis"] in rate_fields, f"{name} has an unknown avatar billing basis"
        assert set(entry) == {"basis", rate_fields[entry["basis"]]}, (
            f"{name} must carry exactly the rate its basis prices"
        )
        assert entry[rate_fields[entry["basis"]]] > 0, f"{name} has a non-positive avatar rate"


def test_the_catalog_photo_avatar_meter_is_priced_and_sourced() -> None:
    """Creating an avatar is billable; its meter must not ship unpriced.

    An unpriced meter would record every creation as cost-unknown and refuse
    creation for anyone under a cost cap, so the catalog's billing id and the
    price book move together.
    """
    catalog = json.loads(
        (Path(__file__).resolve().parents[3] / "infra" / "voice-providers.json").read_text(
            encoding="utf-8"
        )
    )["photoAvatars"]
    raw = json.loads(
        (Path(__file__).resolve().parents[1] / "src" / "ai4ia_api" / "data" / "pricing.json")
        .read_text(encoding="utf-8")
    )
    assert catalog["billingModelId"] in raw["avatarModels"]
    assert "azure.microsoft.com/pricing/details/cognitive-services/speech-services" in raw["_avatarSource"]
    estimate = load_pricing().estimate_avatar(catalog["billingModelId"])
    assert estimate.known is True
    assert estimate.micro_usd == 2_000_000
    assert estimate.billing_unit == "avatar" and estimate.billable_units == 1.0
    assert estimate.version == raw["version"]


def test_avatar_estimates_are_unknown_rather_than_free_without_a_valid_rate() -> None:
    priced = PricingBook(
        {}, currency="USD", version="v1",
        avatar_rates={"avatar": {"basis": "avatar", "perAvatarUsd": 2.0}},
    )
    assert priced.estimate_avatar("avatar", count=2).micro_usd == 4_000_000
    for book, model, count in (
        (priced, "missing", 1),
        (priced, "avatar", 0),
        (PricingBook({}, currency="USD", version="v1", avatar_rates={
            "avatar": {"basis": "image", "perAvatarUsd": 2.0},
        }), "avatar", 1),
        (PricingBook({}, currency="USD", version="v1", avatar_rates={
            "avatar": {"basis": "avatar", "perAvatarUsd": 0},
        }), "avatar", 1),
        (PricingBook({}, currency="USD", version="v1", avatar_rates={
            "avatar": {"basis": "avatar", "perAvatarUsd": "NaN"},
        }), "avatar", 1),
    ):
        estimate = book.estimate_avatar(model, count=count)
        assert estimate.known is False and estimate.micro_usd is None


def test_the_catalog_live_avatar_meter_is_priced_per_second_and_sourced() -> None:
    """Live avatar time is billed per second; its meter must not ship unpriced.

    An unpriced live meter would record every session as cost-unknown and
    refuse live avatars for anyone under a cost cap.
    """
    catalog = json.loads(
        (Path(__file__).resolve().parents[3] / "infra" / "voice-providers.json").read_text(
            encoding="utf-8"
        )
    )["photoAvatars"]
    raw = json.loads(
        (Path(__file__).resolve().parents[1] / "src" / "ai4ia_api" / "data" / "pricing.json")
        .read_text(encoding="utf-8")
    )
    live = catalog["liveBillingModelId"]
    assert live != catalog["billingModelId"]
    assert raw["avatarModels"][live] == {"basis": "second", "perMinuteUsd": 0.6}
    assert "billed per second" in raw["_avatarSource"]
    book = load_pricing()
    one_second = book.estimate_avatar_seconds(live, seconds=1)
    assert one_second.known is True and one_second.micro_usd == 10_000
    assert one_second.billing_unit == "second" and one_second.pricing_basis == "second"
    minute = book.estimate_avatar_seconds(live, seconds=61)
    assert minute.micro_usd == 610_000 and minute.billable_units == 61.0
    assert minute.version == raw["version"]
    # The live meter is not a per-avatar meter, and creation's is not per second.
    assert book.estimate_avatar(live).known is False
    assert book.estimate_avatar_seconds(catalog["billingModelId"], seconds=1).known is False


def test_live_avatar_second_estimates_are_unknown_rather_than_free_without_a_valid_rate() -> None:
    priced = PricingBook(
        {}, currency="USD", version="v1",
        avatar_rates={"live": {"basis": "second", "perMinuteUsd": 0.6}},
    )
    assert priced.estimate_avatar_seconds("live", seconds=90).micro_usd == 900_000
    for book, model, seconds in (
        (priced, "missing", 1),
        (priced, "live", 0),
        (priced, "live", -5),
        (priced, "live", 1.5),
        (priced, "live", True),
        (PricingBook({}, currency="USD", version="v1", avatar_rates={
            "live": {"basis": "avatar", "perMinuteUsd": 0.6},
        }), "live", 1),
        (PricingBook({}, currency="USD", version="v1", avatar_rates={
            "live": {"basis": "second", "perMinuteUsd": 0},
        }), "live", 1),
        (PricingBook({}, currency="USD", version="v1", avatar_rates={
            "live": {"basis": "second", "perMinuteUsd": "Infinity"},
        }), "live", 1),
        (PricingBook({}, currency="USD", version="v1", avatar_rates={
            "live": {"basis": "second", "perAvatarUsd": 0.6},
        }), "live", 1),
    ):
        estimate = book.estimate_avatar_seconds(model, seconds=seconds)  # type: ignore[arg-type]
        assert estimate.known is False and estimate.micro_usd is None
