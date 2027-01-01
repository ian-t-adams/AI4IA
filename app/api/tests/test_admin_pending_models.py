"""Admin-pending gateway choices: visible and callable only for verified app admins."""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from ai4ia_api.admin_pending import admin_pending_admitted, admin_pending_scope
from ai4ia_api.auth.base import AuthenticatedUser
from ai4ia_api.catalog import load_catalog
from ai4ia_api.gateway.client import ModelGatewayClient, ModelGatewayError
from ai4ia_api.policy.context import clear_policy_context
from ai4ia_api.thin_gateway_contract import SharedGatewayManifestError, load_thin_gateway_manifest
from tests.test_apps_gateway import _packaged_settings
from tests.test_thin_gateway_consumer import _settings

# The packaged manifest binds its own caller identity; read it, never restate it.
CALLER = json.loads(
    (Path(__file__).parents[1] / "src/ai4ia_api/data/apps_gateway.json").read_text(encoding="utf-8")
)["callerClientId"]
ADMIN = "synthetic-admin"
# Pending choice -> (exact dispatched name, Claude placement or None).
PENDING = {
    "gpt-6-1-terra": ("gpt-6-1-terra", None),
    "gpt-6-2-sol-dz": ("gpt-6-2-sol-dz", None),
    "gpt-6-2-astra-dz": ("gpt-6-2-astra-dz", None),
    "gpt-6-3-astra": ("gpt-6-3-astra", None),
    "claude-sonnet-5-5": ("claude-sonnet-5-5", "global"),
    "claude-haiku-5-5": ("claude-haiku-5-5", "global"),
    "claude-opus-5-5": ("claude-opus-5-5", "global"),
    "claude-opus-5": ("claude-opus-5", "us-data-zone"),
}
ESTABLISHED = ("gpt-6-astra", "claude-sonnet-5")
NOT_ADMITTED = (
    "claude-sonnet-5--us-data-zone", "claude-sonnet-5-5--us-data-zone",
    "claude-opus-5-5--us-data-zone", "claude-haiku-5-5--us-data-zone", "claude-opus-5--global",
)
CLAUDE_REPLY = {
    "type": "message", "content": [{"type": "text", "text": "synthetic answer"}],
    "usage": {"input_tokens": 3, "output_tokens": 2}, "stop_reason": "end_turn",
}
RESPONSES_REPLY = {
    "status": "completed",
    "output": [{"type": "message", "role": "assistant",
                "content": [{"type": "output_text", "text": "synthetic answer"}]}],
    "usage": {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5},
}


async def _token(scope):
    return "synthetic-bearer"


def _deployment(model_id: str) -> str:
    name, placement = PENDING[model_id]
    return f"{name}--{placement}" if placement else name


def _reply(request: httpx.Request) -> httpx.Response:
    if request.url.path.endswith("/messages"):
        return httpx.Response(200, json={**CLAUDE_REPLY, "model": json.loads(request.content)["model"]})
    if request.url.path.endswith("/responses"):
        return httpx.Response(200, json=RESPONSES_REPLY)
    return httpx.Response(200, json={
        "choices": [{"message": {"role": "assistant", "content": "synthetic answer"}}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
    })


class _Identities:
    """Synthetic verified identities; ``demoted`` shares the admin's owner partition."""

    users = {
        "admin": AuthenticatedUser(
            internal_user_id="owner-admin", subject=ADMIN, issuer="synthetic", provider="entra",
        ),
        "demoted": AuthenticatedUser(
            internal_user_id="owner-admin", subject="synthetic-former-admin", issuer="synthetic",
            provider="entra",
        ),
        "member": AuthenticatedUser(
            internal_user_id="owner-member", subject="synthetic-member", issuer="synthetic",
            provider="entra",
        ),
    }

    async def authenticate(self, credentials):
        return self.users[credentials.headers["x-synthetic-user"]]


@pytest.fixture
async def app_client():
    from ai4ia_api.main import create_app

    calls: list[httpx.Request] = []

    def handle(request):
        calls.append(request)
        return _reply(request)

    app = create_app(_settings(apps_gateway_enabled=True, AZURE_CLIENT_ID=CALLER, admin_subjects=ADMIN))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.MockTransport(handle)) as native,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as browser,
    ):
        app.state.auth_provider = _Identities()
        app.state.gateway._http = native
        app.state.gateway._shared_token_provider = _token
        yield browser, calls
    clear_policy_context()


def _as(who: str) -> dict[str, str]:
    return {"x-synthetic-user": who}


async def _chat(browser, who: str, model: str, *, override: str | None = None):
    created = await browser.post("/api/sessions", json={"model": model}, headers=_as(who))
    assert created.status_code == 201, created.text
    sid = created.json()["id"]
    body = {"sessionId": sid, "content": "synthetic", "stream": False,
            "allowTools": False, "allowAutomaticMemory": False}
    if override is not None:
        body["model"] = override
    return sid, await browser.post("/api/chat", json=body, headers=_as(who))


async def test_listing_is_per_request_with_no_cross_user_leak(app_client):
    browser, calls = app_client
    views = {}
    for who in ("admin", "member", "admin", "member"):
        body = (await browser.get("/api/models", headers=_as(who))).json()
        listed = {entry["id"]: entry for entry in body["models"]}
        discovery = {item["id"]: item for item in body["gatewayDiscovery"]}
        assert set(ESTABLISHED) <= listed.keys()
        for model_id in PENDING:
            assert discovery[model_id]["adminPending"] is True
        if who == "admin":
            assert set(PENDING) <= listed.keys()
            for model_id in PENDING:
                option, = listed[model_id]["options"]
                assert option["adminPending"] is True and option["deploymentName"] == _deployment(model_id)
                assert discovery[model_id]["state"] == "callable"
                assert "admin-only" in discovery[model_id]["runtimeNote"]
        else:
            assert not set(PENDING) & listed.keys()
            for model_id in PENDING:
                assert discovery[model_id]["state"] == "release-held"
                assert not discovery[model_id]["callable"]
                assert "admin-pending" in discovery[model_id]["releaseHolds"]
        for model_id in ESTABLISHED:
            assert "adminPending" not in json.dumps(listed[model_id])
            assert discovery[model_id]["adminPending"] is False
        views.setdefault(who, []).append(body)
    # Interleaving never changes either caller's view.
    assert views["admin"][0] == views["admin"][1] and views["member"][0] == views["member"][1]
    assert calls == []


@pytest.mark.parametrize("model_id", PENDING)
async def test_admin_dispatches_exact_name_and_member_gets_the_unknown_model_refusal(app_client, model_id):
    browser, calls = app_client
    _, admitted = await _chat(browser, "admin", model_id)
    assert admitted.status_code == 200, admitted.text
    request, = calls
    name, placement = PENDING[model_id]
    assert json.loads(request.content)["model"] == name
    if placement is None:
        assert request.url.path.endswith("/responses")
        assert json.loads(request.content)["store"] is False
    else:
        assert request.url.path.endswith("/messages")
        assert request.headers.get_list("x-claude-placement") == [placement]
    calls.clear()
    _, unknown = await _chat(browser, "member", "synthetic-unknown-model")
    _, refused = await _chat(browser, "member", model_id)
    _, overridden = await _chat(browser, "member", "gpt-6-astra", override=model_id)
    for response, shown in ((refused, model_id), (overridden, model_id)):
        assert response.status_code == unknown.status_code == 400
        assert response.json()["detail"] == unknown.json()["detail"].replace("synthetic-unknown-model", shown)
    assert calls == []


async def test_saved_session_model_cannot_be_resumed_without_admin(app_client):
    browser, calls = app_client
    sid, first = await _chat(browser, "admin", "gpt-6-3-astra")
    assert first.status_code == 200 and len(calls) == 1
    resumed = await browser.post("/api/chat", json={
        "sessionId": sid, "content": "again", "stream": False,
        "allowTools": False, "allowAutomaticMemory": False,
    }, headers=_as("demoted"))
    assert resumed.status_code == 400
    assert resumed.json()["detail"] == "Unknown or unavailable model: gpt-6-3-astra"
    assert len(calls) == 1


async def test_established_choices_and_defaults_are_unchanged_for_members(app_client):
    browser, calls = app_client
    for model_id in ESTABLISHED:
        _, response = await _chat(browser, "member", model_id)
        assert response.status_code == 200, response.text
    assert len(calls) == 2
    # The web picks its default as the first conversational "chat" entry, so
    # the listing order must keep gpt-6-astra first for admins as well.
    for who in ("member", "admin"):
        body = (await browser.get("/api/models", headers=_as(who))).json()
        chat = [e["id"] for e in body["models"] if e["conversational"] and e["category"] == "chat"]
        assert chat[0] == "gpt-6-astra"
        assert [e["id"] for e in body["models"] if e["category"] in {"chat", "reasoning"}][0] == "gpt-6-astra"


@pytest.mark.parametrize("model_id", PENDING)
async def test_dispatch_seam_refuses_before_token_or_egress(model_id):
    requests, scopes = [], []

    async def token(scope):
        scopes.append(scope)
        return "synthetic-bearer"

    api = "anthropic" if PENDING[model_id][1] else "responses"
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: (requests.append(request), _reply(request))[1],
    )) as http:
        gateway = ModelGatewayClient(_packaged_settings(), http, shared_gateway_token_provider=token)
        with pytest.raises(ModelGatewayError, match="not issued"):
            await gateway.complete(deployment=_deployment(model_id), api=api, messages=[])
        assert requests == [] and scopes == []
        with admin_pending_scope(True):
            await gateway.complete(
                deployment=_deployment(model_id), api=api,
                messages=[{"role": "user", "content": "synthetic"}],
            )
    assert len(requests) == 1


@pytest.mark.parametrize("deployment", NOT_ADMITTED)
async def test_unadmitted_placements_stay_excluded_even_for_admins(deployment):
    requests = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(requests.append)) as http:
        gateway = ModelGatewayClient(_packaged_settings(), http, shared_gateway_token_provider=_token)
        with admin_pending_scope(True), pytest.raises(ModelGatewayError):
            await gateway.complete(deployment=deployment, api="anthropic", messages=[])
    assert requests == []


def test_each_claude_choice_binds_exactly_one_placement_without_fallback():
    projected = _packaged_settings().gateway_consumer_catalog(load_catalog())
    with admin_pending_scope(True):
        for model_id, (_, placement) in PENDING.items():
            if placement is None:
                continue
            option, = projected.get(model_id).options
            assert option.deploymentName == _deployment(model_id) and option.adminPending
            assert option.residency == ("us" if placement == "us-data-zone" else "global")
        us = _packaged_settings(data_residency="us").gateway_consumer_catalog(load_catalog(residency="us"))
        assert us.resolve_deployment("claude-opus-5").deploymentName == "claude-opus-5--us-data-zone"
        assert us.resolve_deployment("claude-sonnet-5-5") is None
    assert projected.get("claude-opus-5").displayName == "Claude Opus 5 (US Data Zone)"
    sonnet, = projected.get("claude-sonnet-5").options
    assert sonnet.deploymentName == "claude-sonnet-5--global" and not sonnet.adminPending


def test_unattended_scopes_never_inherit_admin_admission():
    from ai4ia_api.policy.context import unattended_policy_scope

    class _Service:
        def canary_owner(self, cached=False):
            return None

        def restricted_profile(self, owner, cached=False):
            return None

    with admin_pending_scope(True):
        assert admin_pending_admitted()
        with unattended_policy_scope(_Service(), "owner-admin"):  # type: ignore[arg-type]
            assert not admin_pending_admitted()
        assert admin_pending_admitted()



async def test_an_undecidable_admin_check_never_admits_or_breaks_the_request():
    from types import SimpleNamespace

    from ai4ia_api.auth.dependencies import _admin_pending_admitted

    user = _Identities.users["admin"]
    broken = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        settings=SimpleNamespace(), policy=object(),
    )), headers={})
    assert await _admin_pending_admitted(broken, user) is False  # type: ignore[arg-type]



async def test_a_raising_admin_lookup_fails_closed_with_a_content_free_diagnostic(
    monkeypatch, caplog,
):
    import logging
    from types import SimpleNamespace

    import ai4ia_api.auth.admin as admin
    from ai4ia_api.auth.dependencies import _admin_pending_admitted

    secret = "synthetic-sensitive-detail"

    def raising(*_args, **_kwargs):
        raise RuntimeError(secret)

    monkeypatch.setattr(admin, "evaluate_admin", raising)
    user = _Identities.users["admin"]
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        settings=SimpleNamespace(), policy=None,
    )), headers={"X-Admin-Secret": "synthetic-header"})
    with caplog.at_level(logging.WARNING, logger="ai4ia_api.auth.dependencies"):
        assert await _admin_pending_admitted(request, user) is False  # type: ignore[arg-type]
    records = [r for r in caplog.records if r.name == "ai4ia_api.auth.dependencies"]
    assert [r.getMessage() for r in records] == [
        "admin-pending admission check failed (RuntimeError)"
    ]
    record = records[0]
    assert record.exc_info is None and record.stack_info is None
    rendered = record.getMessage() + repr(record.args)
    for leaked in (secret, "synthetic-header", user.subject, user.internal_user_id):
        assert leaked not in rendered


def _manifest(**changes):
    from pathlib import Path

    path = Path(__file__).parents[1] / "src/ai4ia_api/data/apps_gateway.json"
    value = json.loads(path.read_text(encoding="utf-8"))
    value.update(changes)
    return json.dumps(value)


@pytest.mark.parametrize("changes", [
    {"adminPending": []},
    {"adminPending": ["gpt-6-3-astra", "gpt-6-3-astra"]},
    {"adminPending": ["gpt-6-9-unissued"]},
    {"adminPending": ["claude-opus-5"]},
    {"adminPending": ["text-embedding-3-large"]},
    {"adminPending": "gpt-6-3-astra"},
    {"claudeMessages": {"claude-opus-5": {"us-data-zone": "pending"}}},
    {"claudeMessages": {"claude-opus-5": {"us-data-zone": "qualified"}}},
    {"claudeMessages": {"claude-opus-5": {"us-data-zone": 1}}},
])
def test_admin_pending_contract_is_strict(changes):
    with pytest.raises(SharedGatewayManifestError):
        load_thin_gateway_manifest(_manifest(**changes), api_identity_client_id=CALLER, allow_transcription=True)


def test_promotion_is_a_one_line_data_change():
    value = json.loads(_manifest())
    value["adminPending"].remove("gpt-6-3-astra")
    value["claudeMessages"]["claude-opus-5"]["us-data-zone"] = True
    manifest = load_thin_gateway_manifest(json.dumps(value), api_identity_client_id=CALLER, allow_transcription=True)
    assert "gpt-6-3-astra" not in manifest.admin_pending_deployments
    assert "claude-opus-5--us-data-zone" not in manifest.admin_pending_deployments
    assert len(manifest.admin_pending_deployments) == 6
