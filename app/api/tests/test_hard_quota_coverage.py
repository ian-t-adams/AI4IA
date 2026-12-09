"""New gateway write surfaces cannot silently avoid the common admission seam."""
from __future__ import annotations

import ast
from pathlib import Path

import httpx
import pytest

from ai4ia_api.gateway.client import ModelGatewayClient
from ai4ia_api.hard_quota.dispatch import admission_scope
from ai4ia_api.hard_quota.coverage import COVERAGE, AttemptEnvelope, actual_amounts, reservation_bounds
from ai4ia_api.hard_quota.models import MAX_QUANTITY, Amounts, Bounds, QuotaError
from ai4ia_api.usage.pricing import PriceRate, PricingBook, conservative_token_cost
from tests.test_hard_quota_dispatch import DEPLOYMENT, Harness
from tests.test_shared_gateway_staging import (
    DEPLOYMENT as SHARED_DEPLOYMENT, _manifest, _settings, _token,
)

ROOT = Path(__file__).resolve().parents[1] / "src" / "ai4ia_api"


def test_every_gateway_post_and_stream_uses_the_guarded_transport_seams():
    tree = ast.parse((ROOT / "gateway" / "client.py").read_text(encoding="utf-8"))
    client = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "ModelGatewayClient")
    sites = set()
    for method in client.body:
        if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(method):
            if (
                isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "client"
                and node.func.attr in {"post", "put", "patch", "request", "send", "stream"}
            ):
                sites.add((method.name, node.func.attr))
    assert sites == {
        ("_post", "post"), ("_post", "stream"), ("_post", "send"),
        ("_stream_request", "stream"), ("decide", "stream"),
        ("_probe_send", "send"),
    }
    # The no-model OCR parity probes bypass admission, so they must refuse
    # whenever hard quota is enforced, and only the probe entry may reach them.
    probe = next(method for method in client.body if getattr(method, "name", None) == "ocr_parity_probe")
    assert any(
        isinstance(node, ast.Attribute) and node.attr == "_hard_quota_enabled"
        for node in ast.walk(probe)
    )
    callers = {
        method.name for method in client.body
        if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef))
        and any(
            isinstance(node, ast.Attribute) and node.attr == "_probe_send"
            for node in ast.walk(method)
        )
    }
    assert callers == {"ocr_parity_probe"}
    for name in ("_post", "_stream_request", "decide"):
        method = next(method for method in client.body if getattr(method, "name", None) == name)
        assert any(
            isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "admitted_dispatch" for node in ast.walk(method)
        )
    post = next(method for method in client.body if getattr(method, "name", None) == "_post")
    assert any(
        isinstance(node, ast.AsyncWith)
        and any(
            isinstance(item.context_expr, ast.Call)
            and isinstance(item.context_expr.func, ast.Name)
            and item.context_expr.func.id == "admitted_dispatch"
            for item in node.items
        )
        and any(
            isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
            and isinstance(call.func.value, ast.Name) and call.func.value.id == "client"
            and call.func.attr == "stream"
            for statement in node.body for call in ast.walk(statement)
        )
        for node in ast.walk(post)
    ), "the shared _post streaming transport must stay inside admitted_dispatch"


@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("api", ["chat", "responses"])
async def test_gateway_transport_refuses_unavailable_admission_before_send(shared, streaming, api):
    requests: list[httpx.Request] = []
    harness = Harness()
    harness.store.available = False

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"choices": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = ModelGatewayClient(
            _settings(enabled=shared, manifest=_manifest()).model_copy(
                update={"hard_quota_enabled": True},
            ),
            http_client=http,
            shared_gateway_token_provider=_token,
        )
        with admission_scope(harness.controller, "alice"):
            with pytest.raises(QuotaError, match="unavailable"):
                if streaming:
                    async for _ in client.stream(
                        deployment=SHARED_DEPLOYMENT if shared else DEPLOYMENT,
                        messages=[{"role": "user", "content": "synthetic"}],
                        api=api,
                        shared_gateway_eligible=shared,
                        shared_gateway_sku="GlobalStandard" if shared else None,
                    ):
                        pass
                else:
                    await client.complete(
                        deployment=SHARED_DEPLOYMENT if shared else DEPLOYMENT,
                        messages=[{"role": "user", "content": "synthetic"}],
                        api=api,
                        shared_gateway_eligible=shared,
                        shared_gateway_sku="GlobalStandard" if shared else None,
                    )

    assert requests == []


def _client_write_sites(path: Path, class_name: str) -> dict[tuple[str, str], ast.AST]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == class_name)
    sites: dict[tuple[str, str], ast.AST] = {}
    for method in cls.body:
        if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(method):
            if (
                isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Attribute)
                and node.func.value.attr == "_client"
                and node.func.attr in {"post", "put", "patch", "delete", "request", "send", "stream"}
            ):
                sites[(method.name, node.func.attr)] = method
    return sites


def test_photo_avatar_writes_are_the_admitted_create_plus_pinned_setup_and_cleanup():
    """The only metered avatar write is admitted; no other write can appear silently."""
    sites = _client_write_sites(ROOT / "photo_avatars" / "provider.py", "PhotoAvatarGateway")
    assert set(sites) == {
        ("create_avatar", "put"),  # metered: one admitted, single-attempt create
        ("create_project", "put"),  # free avatar container, only after a 404 read
        ("delete_avatar", "delete"),  # cleanup stays available under any cap
    }

    def admits(method: ast.AST) -> bool:
        return any(
            isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "admitted_dispatch" for node in ast.walk(method)
        )

    assert admits(sites[("create_avatar", "put")])
    assert not admits(sites[("create_project", "put")])
    assert not admits(sites[("delete_avatar", "delete")])


def test_meter_coverage_is_explicit_and_shipping_gateway_has_no_attempt_envelope():
    h = Harness()
    assert set(COVERAGE) == {
        "chat", "embedding", "image", "video", "transcription", "speech",
        "realtime", "compute", "document", "web_search", "mcp", "external_tool", "avatar",
        "avatar_live", "decision",
    }
    body = {"messages": [{"role": "user", "content": "text"}]}
    unknown = reservation_bounds(
        "chat", body, deployment=DEPLOYMENT, catalog=h.catalog, pricing=h.pricing,
    )
    assert unknown.amounts.tokens is None and unknown.amounts.microUsd is None
    bounded = reservation_bounds(
        "chat", body, deployment=DEPLOYMENT, catalog=h.catalog, pricing=h.pricing,
        attempts=AttemptEnvelope("fixture-single-send-v1", 1),
    )
    assert bounded.amounts.tokens == 120 and bounded.amounts.microUsd == 140
    for key, value in (("n", 2), ("tools", [{"type": "web_search_preview"}]),
                       ("previous_response_id", "opaque")):
        unsupported = reservation_bounds(
            "chat", {**body, key: value}, deployment=DEPLOYMENT,
            catalog=h.catalog, pricing=h.pricing, attempts=AttemptEnvelope("fixture-v1", 1),
        )
        assert unsupported.amounts.tokens is None


def test_unpriced_fixture_cannot_become_a_free_dollar_bound():
    h = Harness()
    bounded = reservation_bounds(
        "chat", {"messages": []}, deployment=DEPLOYMENT, catalog=h.catalog,
        pricing=PricingBook({}, currency="USD", version=None),
        attempts=AttemptEnvelope("fixture-single-send-v1", 1),
    )
    assert bounded.amounts.tokens == 120
    assert bounded.amounts.microUsd is None


def test_shared_pricing_bound_is_versioned_and_rounds_conservatively():
    from pydantic import ValidationError
    import pytest

    book = PricingBook({"fixture": PriceRate(0.1, 0.2)}, currency="USD", version="v1")
    bounded = book.estimate_token_bound("fixture", prompt_tokens=1, completion_tokens=1)
    assert bounded.micro_usd == 1
    assert bounded.micro_usd >= book.estimate("fixture", prompt_tokens=1, completion_tokens=1).micro_usd
    assert bounded.version == "v1"
    for rate in ("NaN", "Infinity", "-1", "invalid"):
        assert conservative_token_cost(
            prompt_tokens=1, completion_tokens=1, input_rate=rate, output_rate="1",
        ) is None
    with pytest.raises(ValidationError, match="versioned"):
        Bounds(amounts=Amounts(microUsd=0), basis="request-v1")


def test_total_usage_overflow_is_unknown_not_a_failed_accounting_construction():
    bounds = Bounds(
        amounts=Amounts(tokens=MAX_QUANTITY), basis="catalog-text-v1",
        attemptVersion="fixture-v1", maxAttempts=1,
    )
    at_limit = {"prompt_tokens": MAX_QUANTITY - 1, "completion_tokens": 1, "total_tokens": MAX_QUANTITY}
    known = actual_amounts(bounds, at_limit)
    assert known is not None and known.tokens == MAX_QUANTITY
    for explicit_total in (True, False):
        too_large = {"prompt_tokens": MAX_QUANTITY, "completion_tokens": 1}
        if explicit_total:
            too_large["total_tokens"] = MAX_QUANTITY + 1
        assert actual_amounts(bounds, too_large) is None
