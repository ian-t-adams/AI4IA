"""Default-off apps-lane text-to-video pilot: fakes and synthetic data only, no live calls.

The whole ASGI app runs with the real router, service, store and HTTP transport;
only the gateway is an ``httpx.MockTransport`` on a synthetic base, the caller is
a dependency override and storage is in memory.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from ai4ia_api.auth.base import AuthenticatedUser
from ai4ia_api.auth.dependencies import get_current_user
from ai4ia_api.library.blob_store import InMemoryBlobStore
from ai4ia_api.main import create_app
from ai4ia_api.video_jobs import contract
from ai4ia_api.video_jobs.allowance import PaidAllowance, PaidAllowanceExhausted, parse_paid_models
from ai4ia_api.video_jobs.idempotency import is_canonical_uuid7
from ai4ia_api.video_jobs.issuance import (
    PACKAGED_PATH,
    PRICES_PATH,
    load_issued_profiles,
    load_video_prices,
    parse_issued_profiles,
    parse_video_prices,
)
from ai4ia_api.video_jobs.profiles import PROFILES, profile
from ai4ia_api.video_jobs.service import CONSENT_VERSION, parse_pilot_principals, validate_prompt
from ai4ia_api.video_jobs.store import VideoJobStore
from ai4ia_api.video_jobs.transport import HttpVideoJobsTransport
from tests.conftest import make_settings
from tests.test_video_gateway_proof import _apps_settings

BASE = "https://apps.example.invalid/ai4ia/v1"
TOKEN = "synthetic-bearer"
GATEWAY_ID = "0123456789abcdef0123456789abcdef"
PROMPT = "A synthetic lighthouse at dusk, slow pan"
TENANT = "00000000-0000-4000-8000-000000000001"
OIDS = {
    "owner-a": "00000000-0000-4000-8000-00000000000a",
    "owner-b": "00000000-0000-4000-8000-00000000000b",
    "outsider": "00000000-0000-4000-8000-00000000000c",
}
PRINCIPALS = f"{TENANT}/{OIDS['owner-a']},{TENANT}/{OIDS['owner-b']}"
NOW = datetime(2031, 1, 15, 12, 0, tzinfo=timezone.utc)
# Obviously synthetic estimate fixtures: not gateway prices, never packaged.
WINDOW = {"validFrom": "2031-01-01T00:00:00Z", "validUntil": "2031-02-01T00:00:00Z"}
FROM = datetime(2031, 1, 1, tzinfo=timezone.utc)
UNTIL = datetime(2031, 2, 1, tzinfo=timezone.utc)
PRICES = {"fal-minimax-h3-max": 1.11, "fal-ltx-2-5-fast": 2.22, "fal-kling-v3-pro-dz": 3.33}
ALL_IDS = tuple(item.id for item in PROFILES)
ISSUED_ALL = json.dumps({"schemaVersion": 1, "models": [{"id": model_id} for model_id in ALL_IDS]}).encode()
PRICES_JSON = json.dumps({"schemaVersion": 1, "models": [
    {"id": model_id, "price": (
        {"usd": PRICES[model_id], **WINDOW, "priceId": f"synthetic-{n}"} if model_id in PRICES else None
    )} for n, model_id in enumerate(ALL_IDS)
]}).encode()
EXPECTED_BODIES = {
    "fal-minimax-h3-max": {"duration": 5, "resolution": "480P", "prompt_expansion_mode": "disabled"},
    "fal-minimax-h3-max-turbo": {"duration": 5, "resolution": "480P", "prompt_expansion_mode": "disabled"},
    "fal-ltx-2-5-fast": {"duration": 6, "resolution": "720p", "aspect_ratio": "16:9", "generate_audio": False},
    "fal-ltx-2-5-pro": {"duration": 6, "resolution": "720p", "aspect_ratio": "16:9", "generate_audio": False},
    "fal-kling-v3-pro-dz": {"duration": "3", "aspect_ratio": "16:9", "generate_audio": False},
}
PLACED = ("fal-minimax-h3-max", "fal-ltx-2-5-fast", "fal-kling-v3-pro-dz")
CONSENT = {"version": CONSENT_VERSION, "nonSensitiveText": True, "externalProcessing": True}


def _user(request: Request) -> AuthenticatedUser:
    name = request.headers.get("x-test-user", "owner-a")
    provider = "dev" if name == "dev" else "entra"
    return AuthenticatedUser(
        internal_user_id=name, subject=name, issuer="synthetic-issuer", provider=provider,
        tid=TENANT if provider == "entra" else None, oid=OIDS.get(name),
    )


async def _token():
    return TOKEN


def _raise(exc: Exception):
    def handler(request: httpx.Request) -> httpx.Response:
        raise exc
    return handler


class Gateway:
    """MockTransport handler for the synthetic issued base; records every request."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.submit = self.accept
        self.statuses: list = []
        self.on_status = None

    @staticmethod
    def accept(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            202, json={"id": GATEWAY_ID, "status": "queued", "model": json.loads(request.content)["model"]},
            headers={"Retry-After": "5"},
        )

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.method == "POST" and request.url.path == "/ai4ia/v1/video/jobs":
            return self.submit(request)
        if request.method == "GET" and request.url.path == f"/ai4ia/v1/video/jobs/{GATEWAY_ID}":
            if self.on_status:
                self.on_status()
            item = self.statuses.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        return httpx.Response(599)

    def calls(self, method: str, suffix: str = "") -> int:
        return sum(1 for r in self.requests if r.method == method and r.url.path == f"/ai4ia/v1/video/jobs{suffix}")


def _job(status="succeeded", model="fal-minimax-h3-max", retry_after="5", **extra):
    payload = {"id": GATEWAY_ID, "status": status, "model": model, **extra}
    headers = {"Retry-After": retry_after} if retry_after else {}
    return httpx.Response(200, json=payload, headers=headers)


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now

    def advance(self, seconds: float):
        self.now += timedelta(seconds=seconds)


class Env(SimpleNamespace):
    def submit(self, model="fal-minimax-h3-max", prompt=PROMPT, user="owner-a", consent=None, headers=None):
        return self.client.post(
            "/api/video-jobs", json={"model": model, "prompt": prompt, "consent": consent or CONSENT},
            headers={"x-test-user": user, **(headers or {})},
        )

    def get(self, path="", user="owner-a"):
        return self.client.get(f"/api/video-jobs{path}", headers={"x-test-user": user})

    def post(self, path, user="owner-a"):
        return self.client.post(f"/api/video-jobs{path}", headers={"x-test-user": user})

    def close(self):
        self.client.__exit__(None, None, None)


def _env(*, mode="paid", models=",".join(ALL_IDS), principals=PRINCIPALS, issued=ISSUED_ALL, **settings):
    app = create_app(_apps_settings(
        apps_video_jobs_mode=mode, apps_video_jobs_paid_models=models,
        apps_video_jobs_pilot_principals=principals, **settings,
    ))
    app.dependency_overrides[get_current_user] = _user
    gateway, clock = Gateway(), Clock()
    client = TestClient(app)
    with patch("ai4ia_api.video_jobs.service.load_issued_profiles", return_value=parse_issued_profiles(issued)):
        client.__enter__()
    service = app.state.video_jobs
    if mode != "off":
        service.transport = HttpVideoJobsTransport(
            BASE, _token, http_client=httpx.AsyncClient(transport=httpx.MockTransport(gateway)),
        )
    service.store = VideoJobStore(InMemoryBlobStore(), window=service.settings.video_qualification)
    if service.allowance is not None:
        service.allowance = PaidAllowance(parse_paid_models(models), service.store)
    service.prices = parse_video_prices(PRICES_JSON)
    service.clock = clock
    return Env(client=client, app=app, service=service, gateway=gateway, clock=clock)


@pytest.fixture
def env():
    item = _env()
    yield item
    item.close()


def _accept(env, model="fal-minimax-h3-max", user="owner-a") -> str:
    response = env.submit(model=model, user=user)
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "queued", response.text
    return response.json()["handle"]


# --- Default-off, lane and isolation --------------------------------------


def test_default_settings_are_off_and_all_five_packaged_profiles_are_held():
    settings = make_settings()
    assert settings.apps_video_jobs_mode == "off"
    assert settings.apps_video_jobs_paid_models is None and settings.apps_video_jobs_pilot_principals is None
    app = create_app(settings)
    app.dependency_overrides[get_current_user] = _user
    with TestClient(app) as client:
        assert app.state.video_jobs.transport is None
        app.state.video_jobs.clock = lambda: NOW  # outside the packaged price window
        body = client.get("/api/video-jobs/capability").json()
        assert body["mode"] == "off" and body["submitAvailable"] is False and body["readAvailable"] is False
        assert [item["id"] for item in body["profiles"]] == [item.id for item in PROFILES]
        assert {item["status"] for item in body["profiles"]} == {"held"}
        assert all(not item["submissionAllowed"] for item in body["profiles"])
        assert not body["callerMaySubmit"] and not body["qualificationModel"] and "qualificationPilot" not in body
        assert not contract.QUALIFIED_MODELS
        assert all(item["estimate"] == {"usd": None, "known": False, "validFrom": None, "validUntil": None}
                   for item in body["profiles"])
        response = client.post("/api/video-jobs", json={"model": "fal-minimax-h3-max", "prompt": PROMPT,
                                                         "consent": CONSENT})
        assert response.status_code == 404
        assert client.get("/api/video-jobs").status_code == 404
        assert client.get(f"/api/video-jobs/{GATEWAY_ID}").status_code == 404


def test_packaged_grant_is_exact_and_stops_the_proof_before_initialization(capsys):
    from ai4ia_api.video_jobs import verify_gateway

    expected = {"schemaVersion": 1, "models": [{"id": model} for model in sorted(ALL_IDS)]}
    assert PACKAGED_PATH.read_bytes() == (json.dumps(expected, indent=2) + "\n").encode("utf-8")
    assert [p.id for p in load_issued_profiles()] == sorted(ALL_IDS)
    assert verify_gateway.ISSUED_VIDEO_MODELS_PATH == PACKAGED_PATH
    assert verify_gateway.video_issuance_state() == "not_empty"
    assert verify_gateway.main(
        ["--run-ref", "synthetic", "--confirm"], settings_factory=lambda: pytest.fail("must not initialize"),
    ) == 2
    assert json.loads(capsys.readouterr().out)["reason"] == "video_issuance_not_empty"


def test_empty_issued_list_keeps_paid_mode_from_submitting():
    env = _env(issued=json.dumps({"schemaVersion": 1, "models": []}).encode())
    try:
        body = env.get("/capability").json()
        assert body["mode"] == "paid" and body["reason"] == "not_issued" and body["submitAvailable"] is False
        assert env.submit().status_code == 404 and env.gateway.requests == []
    finally:
        env.close()


def test_off_mode_never_builds_a_transport_even_when_principals_and_families_are_set():
    env = _env(mode="off")
    try:
        assert env.service.transport is None and env.service.mode == "off"
        assert env.submit().status_code == 404 and env.gateway.requests == []
    finally:
        env.close()


def test_non_off_mode_requires_the_strict_lane_and_no_hard_quota():
    _apps_settings(apps_video_jobs_mode="read_only").validate_apps_video_jobs()
    with pytest.raises(RuntimeError, match="strict apps gateway lane"):
        make_settings().model_copy(update={"apps_video_jobs_mode": "read_only"}).validate_apps_video_jobs()
    with pytest.raises(RuntimeError, match="hard quota"):
        _apps_settings(apps_video_jobs_mode="paid", hard_quota_enabled=True).validate_apps_video_jobs()


@pytest.mark.parametrize(("name", "value"), [
    ("apps_video_jobs_paid_models", "fal-ltx-2-5-pro,fal-ltx-2-5-pro"),
    ("apps_video_jobs_paid_models", "minimax"),
    ("apps_video_jobs_paid_models", "fal-unconfirmed-model"),
    ("apps_video_jobs_pilot_principals", "not-a-guid/also-not"),
    ("apps_video_jobs_pilot_principals", TENANT),
])
def test_invalid_operator_lists_refuse_startup(name, value):
    with pytest.raises(RuntimeError):
        make_settings().model_copy(update={name: value}).validate_apps_video_jobs()


def test_chat_pilot_isolation_hides_every_route(env):
    env.app.state.settings = env.app.state.settings.model_copy(update={"chat_pilot_isolation_enabled": True})
    assert env.get("/capability").status_code == 404
    assert env.submit().status_code == 404 and env.gateway.requests == []


def test_isolation_refuses_a_non_off_mode():
    settings = make_settings().model_copy(
        update={"apps_video_jobs_mode": "paid", "chat_pilot_isolation_enabled": True},
    )
    with pytest.raises(RuntimeError, match="AI4IA_APPS_VIDEO_JOBS_MODE=off"):
        settings.validate_chat_pilot_isolation()


# --- Profiles, issuance and estimates --------------------------------------


@pytest.mark.parametrize("model_id", list(EXPECTED_BODIES))
def test_each_profile_body_is_exact_with_exact_json_types(model_id):
    item = profile(model_id)
    assert item is not None
    body = item.body(PROMPT)
    expected = {"model": model_id, "prompt": PROMPT, **EXPECTED_BODIES[model_id]}
    assert body == expected
    assert [(key, type(value)) for key, value in body.items()] == [
        (key, type(value)) for key, value in expected.items()
    ]


def test_capability_lists_all_five_with_boundaries_and_gateway_estimates_only(env):
    body = env.get("/capability").json()
    assert body["providerNotice"] == contract.PAID_VIDEO_PROCESSING_NOTICE
    assert "http" not in json.dumps(body).lower() and "fal.ai" not in json.dumps(body).lower()
    rows = {item["id"]: item for item in body["profiles"]}
    assert [item["id"] for item in body["profiles"]] == [item.id for item in PROFILES]
    assert {key: (rows[key]["fullName"], rows[key]["dataBoundary"]) for key in rows} == {
        "fal-minimax-h3-max": ("MiniMax H3 Max", "Global Standard"),
        "fal-minimax-h3-max-turbo": ("MiniMax H3 Max Turbo", "Global Standard"),
        "fal-ltx-2-5-fast": ("LTX 2.5 Fast", "Global Standard"),
        "fal-ltx-2-5-pro": ("LTX 2.5 Pro", "Global Standard"),
        "fal-kling-v3-pro-dz": ("Kling v3 Pro (US Data Zone)", "US Data Zone"),
    }
    assert all(row["status"] == "available" and row["submissionAllowed"] for row in rows.values())
    for key, usd in PRICES.items():
        assert rows[key]["estimate"]["usd"] == usd and rows[key]["estimate"]["known"] is True
    for key in ("fal-minimax-h3-max-turbo", "fal-ltx-2-5-pro"):
        assert rows[key]["estimate"] == {"usd": None, "known": False, "validFrom": None, "validUntil": None}
    assert rows["fal-kling-v3-pro-dz"]["settings"]["durationSeconds"] == 3
    assert body["submitAvailable"] is True and body["reason"] == "available"


def test_reviewed_setting_selects_one_wire_tuple_and_its_own_price_before_claim(env, monkeypatch):
    from dataclasses import replace

    from ai4ia_api.video_jobs import profiles, service

    original = PROFILES[0]
    alternate = profiles.VideoOption("long", {**EXPECTED_BODIES[original.id], "duration": 8})
    model = replace(original, options=(original.option("default"), alternate))
    monkeypatch.setitem(profiles._BY_ID, model.id, model)
    monkeypatch.setattr(service, "PROFILES", (model,))
    env.service.issued = (model,)
    env.service.prices = parse_video_prices(json.dumps({"schemaVersion": 1, "models": [
        {"id": model.id, "price": {"usd": 0.1, **WINDOW, "priceId": "short"}},
        {"id": model.id, "optionId": "long", "price": {"usd": 0.3, **WINDOW, "priceId": "long"}},
    ]}).encode())
    [offered] = env.get("/capability").json()["profiles"]
    assert [(x["id"], x["settings"]["durationSeconds"], x["estimate"]["usd"])
            for x in offered["options"]] == [("default", 5, 0.1), ("long", 8, 0.3)]
    body = {"model": model.id, "prompt": PROMPT, "consent": CONSENT}
    for invalid in ({"optionId": "unknown"}, {"optionId": "long", "duration": 15}):
        assert env.client.post("/api/video-jobs", json={**body, **invalid}).status_code == 422
    assert not env.gateway.requests
    result = env.client.post("/api/video-jobs", json={**body, "optionId": "long"})
    assert result.status_code == 202
    [sent] = env.gateway.requests
    assert json.loads(sent.content) == {"model": model.id, "prompt": PROMPT, **alternate.fields}
    assert result.json()["estimate"]["usd"] == 0.3
    assert result.json()["settings"] == offered["options"][1]["settings"]
    [stored] = env.get().json()["jobs"]
    assert stored["settings"] == result.json()["settings"]


@pytest.mark.parametrize(("model", "choice", "settings", "expected", "total"), [
    ("fal-minimax-h3-max", "default", {"durationSeconds": 0.92, "seed": 0},
     {"duration": 0.92, "seed": 0}, 0.046),
    ("fal-minimax-h3-max-turbo", "1080p",
     {"durationSeconds": 15, "audio": False, "aspectRatio": "21:9", "promptExpansion": "quality", "seed": 2147483647},
     {"duration": 15, "generate_audio": False, "aspect_ratio": "21:9", "prompt_expansion_mode": "quality",
      "seed": 2147483647, "resolution": "1080P"}, 1.2),
    ("fal-ltx-2-5-fast", "1080p-24",
     {"durationSeconds": 20, "cameraMotion": "focus_shift", "audio": True, "aspectRatio": "9:16"},
     {"duration": 20, "resolution": "1080p", "fps": 24, "camera_motion": "focus_shift",
      "generate_audio": True, "aspect_ratio": "9:16"}, 2.6),
    ("fal-ltx-2-5-fast", "2160p-50", {"durationSeconds": 10},
     {"duration": 10, "resolution": "2160p", "fps": 50}, 3.0),
    ("fal-ltx-2-5-pro", "720p-50", {"durationSeconds": "auto", "cameraMotion": "static"},
     {"duration": "auto", "fps": 50, "camera_motion": "static"}, None),
    ("fal-kling-v3-pro-dz", "audio-on",
     {"durationSeconds": 15, "aspectRatio": "1:1", "cfgScale": 0, "negativePrompt": "Private exclusions"},
     {"duration": "15", "generate_audio": True, "aspect_ratio": "1:1", "cfg_scale": 0,
      "negative_prompt": "Private exclusions"}, 2.772),
])
def test_selected_settings_bind_wire_and_frozen_requested_estimate(
    env, caplog, model, choice, settings, expected, total,
):
    env.service.prices = load_video_prices()
    env.clock.now = next(iter(env.service.prices.values())).valid_from
    row = next(p for p in env.get("/capability").json()["profiles"] if p["id"] == model)
    option = next(o for o in row["options"] if o["id"] == choice)
    assert option["rate"]["known"]
    body = {"model": model, "optionId": choice, "prompt": PROMPT, "consent": CONSENT, **settings}
    response = env.client.post("/api/video-jobs", json=body)
    assert response.status_code == 202
    [request] = env.gateway.requests
    wire = json.loads(request.content)
    assert wire == {"model": model, "prompt": PROMPT, **EXPECTED_BODIES[model], **expected}
    assert type(wire["duration"]) is type(expected["duration"])
    value = response.json()
    assert value["settings"]["durationSeconds"] == settings["durationSeconds"]
    assert value["estimate"]["known"] is (total is not None) and value["estimate"]["usd"] == total
    assert value["costKnown"] is False
    if "negativePrompt" in settings:
        assert value["settings"]["negativePromptProvided"] and value["settings"]["cfgScale"] == 0
        assert "Private exclusions" not in response.text + caplog.text
        assert all(b"Private exclusions" not in data for data in env.service.store._blob._data.values())
    env.service.prices = {}
    stored = env.get(f"/{value['handle']}?poll=false").json()
    assert stored["settings"] == value["settings"] and stored["estimate"] == value["estimate"]


@pytest.mark.parametrize(("model", "bad", "good"), [
    ("fal-minimax-h3-max",
     [{"durationSeconds": v} for v in (0.91, 0.921, 15.01, "5", "auto", True, None)]
     + [{"seed": v} for v in (-1, 2147483648, True, 0.1, "42", None)]
     + [{"cameraMotion": "static"}, {"promptExpansion": "on"}, {"aspectRatio": "2:1"}, {"audio": 1}],
     {"durationSeconds": 1.15, "promptExpansion": "balanced", "seed": 42}),
    ("fal-ltx-2-5-fast",
     [{"optionId": option, "durationSeconds": 12} for option in ("720p-48", "1080p-50", "1440p-24", "2160p-25")]
     + [{"durationSeconds": 7}, {"durationSeconds": "8"}, {"aspectRatio": "1:1"}, {"cameraMotion": "pan"}],
     {"optionId": "1080p-25", "durationSeconds": 12}),
    ("fal-ltx-2-5-pro",
     [{"optionId": "720p-48"}, {"optionId": "1440p-25"}, {"durationSeconds": 12}, {"seed": 0}],
     {"optionId": "1080p-50", "durationSeconds": 10}),
    ("fal-kling-v3-pro-dz",
     [{"durationSeconds": v} for v in (2, 3.5, 15.0, 16, "3", "auto")]
     + [{"cfgScale": v} for v in (-0.1, 1.01, False, "0.5")]
     + [{"negativePrompt": v} for v in (" ", "line\nbreak", "https://example.invalid", "\U0001f600" * 501)]
     + [{"audio": True}, {"promptExpansion": "balanced"}, {"cameraMotion": "static"}],
     {"cfgScale": 1, "negativePrompt": "No lettering", "durationSeconds": 4}),
])
def test_invalid_or_cross_model_settings_cost_no_claim(env, model, bad, good):
    body = {"model": model, "prompt": PROMPT, "consent": CONSENT}
    for change in [*bad, {"enable_safety_checker": False}, {"sync_mode": True}, {"target_audio_url": "ignored"}]:
        assert env.client.post("/api/video-jobs", json={**body, **change}).status_code == 422, change
    assert not env.gateway.requests
    accepted = env.client.post("/api/video-jobs", json={**body, **good})
    assert accepted.status_code == 202 and env.gateway.calls("POST") == 1
    assert accepted.json()["estimate"]["known"] is False  # a legacy fixed-tuple quote must not be reused
    assert env.submit(model=model).status_code == 403 and env.gateway.calls("POST") == 1


@pytest.mark.parametrize(("when", "known"), [
    (FROM - timedelta(seconds=1), False), (FROM, True), (UNTIL - timedelta(seconds=1), True), (UNTIL, False),
])
def test_estimate_window_is_start_inclusive_end_exclusive_and_never_zero(env, when, known):
    env.clock.now = when
    row = next(item for item in env.get("/capability").json()["profiles"] if item["id"] == "fal-minimax-h3-max")
    assert row["estimate"]["known"] is known
    assert row["estimate"]["usd"] == (1.11 if known else None)


@pytest.mark.parametrize("entry", [
    {"id": "fal-unconfirmed-model", "price": None},
    {"id": "fal-minimax-h3-max"},
    {"id": "fal-minimax-h3-max", "price": None, "fixedFields": {}},
    {"id": "fal-minimax-h3-max", "price": {"usd": 1.0, **WINDOW}},
    {"id": "fal-minimax-h3-max", "price": {"usd": 0, **WINDOW, "priceId": "p"}},
    {"id": "fal-minimax-h3-max", "price": {"usd": True, **WINDOW, "priceId": "p"}},
    {"id": "fal-minimax-h3-max", "price": {"usd": 0.25, "validFrom": WINDOW["validUntil"],
                                           "validUntil": WINDOW["validFrom"], "priceId": "p"}},
])
def test_price_package_refuses_unknown_profiles_extra_fields_and_bad_prices(entry):
    with pytest.raises(ValueError):
        parse_video_prices(json.dumps({"schemaVersion": 1, "models": [entry]}).encode())


@pytest.mark.parametrize("entry", [
    {"id": "fal-unconfirmed-model"}, {"id": "fal-minimax-h3-max", "price": None}, {}, "fal-minimax-h3-max",
])
def test_grant_is_exactly_ids_and_never_carries_prices(entry):
    with pytest.raises(ValueError):
        parse_issued_profiles(json.dumps({"schemaVersion": 1, "models": [entry]}).encode())


def test_packaged_price_package_matches_its_pin_and_other_bytes_are_refused(tmp_path):
    packaged = load_video_prices()
    assert set(packaged) == {option.price_key(item.id) for item in PROFILES for option in item.options}
    assert PRICES_PATH.read_bytes().count(b"\r") == 0
    assert PRICES_PATH.name == "apps_video_prices.json"
    other = tmp_path / "apps_video_prices.json"
    other.write_bytes(PRICES_JSON)
    with pytest.raises(ValueError, match="pin"):
        load_video_prices(other)
    assert set(load_video_prices(other, pin=__import__("hashlib").sha256(PRICES_JSON).hexdigest())) == set(PRICES)


def test_seconds_prices_are_not_issuance_and_remain_unknown_without_matching_current_rates(env):
    before = load_issued_profiles()
    data = {"schemaVersion": 2, **WINDOW, "priceId": "a" * 64, "models": [
        {"id": "fal-ltx-2-5-fast", "rateBy": "resolution", "usdPerSecond": {"720p": 0.09}},
    ]}
    env.service.prices = parse_video_prices(json.dumps(data).encode())
    for when, expected in ((FROM, 0.54), (UNTIL, None)):
        env.clock.now = when
        rows = env.get("/capability").json()["profiles"]
        fast = next(row for row in rows if row["id"] == "fal-ltx-2-5-fast")
        assert fast["estimate"]["usd"] == expected
        for opt in fast["options"]:
            assert opt["estimate"]["usd"] == (expected if opt["settings"]["resolution"] == "720p" else None)
    [entry] = data["models"]
    for bad in ({"rateBy": "generate_audio"}, {"usdPerSecond": {"720P": 0.09}},
                {"usdPerSecond": {"720p": True}}, {"usdPerSecond": {"720p": 0}}, {"grant": True}):
        with pytest.raises(ValueError):
            parse_video_prices(json.dumps({**data, "models": [{**entry, **bad}]}).encode())
    with pytest.raises(ValueError):
        parse_issued_profiles(json.dumps(data).encode())
    assert load_issued_profiles() == before


def test_estimates_show_in_off_mode_without_any_issuance():
    env = _env(mode="off", issued=b'{"schemaVersion":1,"models":[]}')
    try:
        body = env.get("/capability").json()
        assert body["mode"] == "off" and body["submitAvailable"] is False
        rows = {item["id"]: item for item in body["profiles"]}
        assert {row["status"] for row in rows.values()} == {"not_issued"}
        assert rows["fal-ltx-2-5-fast"]["estimate"]["usd"] == 2.22
        assert rows["fal-ltx-2-5-pro"]["estimate"]["known"] is False
    finally:
        env.close()


def test_issuance_refuses_duplicates():
    with pytest.raises(ValueError):
        parse_issued_profiles(b'{"schemaVersion":1,"models":[{"id":"fal-ltx-2-5-fast"},{"id":"fal-ltx-2-5-fast"}]}')
    with pytest.raises(ValueError):
        parse_video_prices(b'{"schemaVersion":1,"models":[{"id":"fal-ltx-2-5-fast","price":null},'
                           b'{"id":"fal-ltx-2-5-fast","price":null}]}')
    with pytest.raises(ValueError):
        parse_issued_profiles(b'{"schemaVersion":1,"models":[],"models":[]}')


@pytest.mark.parametrize("model_id", ["fal-minimax-h3-max-turbo", "fal-ltx-2-5-pro"])
def test_issued_profile_without_placement_stays_held(env, monkeypatch, model_id):
    import dataclasses

    from ai4ia_api.video_jobs import service as service_module

    unplaced = dataclasses.replace(profile(model_id), data_boundary=None)
    monkeypatch.setattr(service_module, "PROFILES", tuple(
        unplaced if item.id == model_id else item for item in PROFILES
    ))
    monkeypatch.setattr(service_module, "profile", lambda value: unplaced if value == model_id else profile(value))
    row = next(item for item in env.get("/capability").json()["profiles"] if item["id"] == model_id)
    assert row["status"] == "held" and row["submissionAllowed"] is False and row["dataBoundary"] is None
    response = env.submit(model=model_id)
    assert response.status_code == 409 and response.json()["detail"]["code"] == "profile_held"
    assert env.gateway.requests == []


# --- Pilot identity, consent and prompt ------------------------------------


@pytest.mark.parametrize("user", ["outsider", "dev"])
def test_submission_needs_a_verified_pilot_principal(env, user):
    capability = env.get("/capability", user=user).json()
    assert capability["callerMaySubmit"] is False and capability["submitAvailable"] is False
    assert capability["reason"] == "not_pilot"
    assert not any(item["submissionAllowed"] for item in capability["profiles"])
    response = env.submit(user=user)
    assert response.status_code == 403 and response.json()["detail"]["code"] == "not_pilot"
    assert env.gateway.requests == []


def test_pilot_principals_parse_strictly():
    assert parse_pilot_principals(None) == frozenset()
    assert parse_pilot_principals(PRINCIPALS) == {(TENANT, OIDS["owner-a"]), (TENANT, OIDS["owner-b"])}
    with pytest.raises(ValueError):
        parse_pilot_principals(TENANT)


@pytest.mark.parametrize("consent", [
    {**CONSENT, "version": "fal-text-v0"},
    {**CONSENT, "nonSensitiveText": False},
    {**CONSENT, "externalProcessing": False},
])
def test_each_submission_needs_current_explicit_consent(env, consent):
    response = env.submit(consent=consent)
    assert response.status_code == 400 and response.json()["detail"]["code"] == "consent_required"
    assert env.gateway.requests == []


@pytest.mark.parametrize("payload", [
    {"model": "fal-minimax-h3-max", "prompt": PROMPT},
    {"model": "fal-minimax-h3-max", "prompt": PROMPT, "consent": CONSENT, "duration": 10},
    {"model": "fal-minimax-h3-max", "prompt": PROMPT, "consent": CONSENT, "image_url": "x"},
    {"model": "fal-minimax-h3-max", "prompt": PROMPT, "consent": {**CONSENT, "extra": True}},
    {"model": "fal-minimax-h3-max", "prompt": PROMPT, "consent": {**CONSENT, "externalProcessing": "true"}},
])
def test_browser_cannot_send_provider_controls_or_skip_consent(env, payload):
    assert env.client.post("/api/video-jobs", json=payload).status_code == 422
    assert env.gateway.requests == []


@pytest.mark.parametrize("prompt", [
    " ", "line\nbreak", "zero\u200bwidth", "a\\b", "mail me@x", "see //host", "HTTPS:thing", "ftp:x",
    "go to www.thing", "encoded %2F path", "a %3a b", "visit example.com now", "ip 10.0.0.1", "<<<ref",
    "ref>>>", "x" * 1001, "\U0001F600" * 501,
])
def test_refused_prompts_never_leave_the_app(env, prompt):
    assert env.submit(prompt=prompt).status_code == 422
    assert env.gateway.requests == []


@pytest.mark.parametrize("prompt", [
    "A cat, slowly. Then a dog", "Version 2. Then a dog", "e.g. a sunset", "x" * 1000, "\U0001F600" * 500,
    "Ocean waves; calm: 16:9 feel", "Caf\u00e9 at dusk", "<< two >>",
])
def test_near_miss_plain_prompts_are_accepted(prompt):
    validate_prompt(prompt)


# --- Paid allowance --------------------------------------------------------


def test_default_allowance_is_zero():
    env = _env(models=None)
    try:
        assert env.service.allowance is None
        assert {item["status"] for item in env.get("/capability").json()["profiles"]} == {"held"}
        response = env.submit()
        assert response.status_code == 403 and response.json()["detail"]["code"] == "allowance_exhausted"
        assert env.gateway.requests == []
    finally:
        env.close()


def test_model_claim_is_shared_across_identities_but_not_across_models(env):
    _accept(env, user="owner-a")
    response = env.submit(user="owner-b")
    assert response.status_code == 403 and response.json()["detail"]["code"] == "allowance_exhausted"
    rows = {item["id"]: item for item in env.get("/capability", user="owner-b").json()["profiles"]}
    assert rows["fal-minimax-h3-max"]["status"] == "held"
    assert rows["fal-minimax-h3-max-turbo"]["status"] == "available"  # same family, separate claim
    _accept(env, "fal-minimax-h3-max-turbo", user="owner-b")
    assert env.gateway.calls("POST") == 2


def test_release_is_capped_at_three_even_with_all_five_allowed(env):
    for model_id in ("fal-minimax-h3-max", "fal-ltx-2-5-pro", "fal-kling-v3-pro-dz"):
        _accept(env, model_id)
    body = env.get("/capability").json()
    assert body["submitAvailable"] is False and len(body["profiles"]) == 5
    assert not any(item["status"] == "available" for item in body["profiles"])
    response = env.submit(model="fal-ltx-2-5-fast")
    assert response.status_code == 403 and response.json()["detail"]["code"] == "allowance_exhausted"
    assert env.gateway.calls("POST") == 3


@pytest.mark.parametrize("model_id", ALL_IDS)
def test_each_of_the_five_profiles_is_independently_issuable(model_id):
    env = _env(models=model_id, issued=json.dumps({"schemaVersion": 1, "models": [{"id": model_id}]}).encode())
    try:
        rows = {item["id"]: item["status"] for item in env.get("/capability").json()["profiles"]}
        assert rows == {item: ("available" if item == model_id else "not_issued") for item in ALL_IDS}
        for other in ALL_IDS:
            if other != model_id:
                assert env.submit(model=other).status_code == 404
        _accept(env, model_id)
        [request] = env.gateway.requests
        assert json.loads(request.content) == {"model": model_id, "prompt": PROMPT, **EXPECTED_BODIES[model_id]}
    finally:
        env.close()


def test_unknown_outcome_still_consumes_the_family_claim(env):
    env.gateway.submit = _raise(httpx.ReadTimeout("synthetic"))
    assert env.submit().json()["status"] == "unknown"
    env.gateway.submit = Gateway.accept
    assert env.submit().status_code == 403
    assert env.gateway.calls("POST") == 1


def test_release_total_is_durable_and_needs_create_only_storage():
    store = VideoJobStore(InMemoryBlobStore())
    allowance = PaidAllowance(frozenset(ALL_IDS), store)
    for slot in range(1, contract.PAID_MAX_TOTAL + 1):
        assert asyncio.run(store.claim_paid_slot(f"total-{slot}", NOW))
    assert not asyncio.run(allowance.available("fal-ltx-2-5-fast"))
    with pytest.raises(PaidAllowanceExhausted):
        asyncio.run(allowance.claim("fal-ltx-2-5-fast", NOW))

    class OverwriteOnly(InMemoryBlobStore):
        create = None  # type: ignore[assignment]

    with pytest.raises(PaidAllowanceExhausted):
        asyncio.run(PaidAllowance(frozenset({"fal-ltx-2-5-pro"}), VideoJobStore(OverwriteOnly())).claim(
            "fal-ltx-2-5-pro", NOW,
        ))
    assert parse_paid_models(",".join(ALL_IDS)) == frozenset(ALL_IDS)


# --- Submit ----------------------------------------------------------------


@pytest.mark.parametrize("model_id", PLACED)
def test_submit_sends_exact_body_once_on_the_issued_base_with_workload_auth_only(env, model_id):
    response = env.submit(model=model_id, headers={"Idempotency-Key": "client-supplied", "x-gw-end-user": "x"})
    assert response.status_code == 202
    [request] = env.gateway.requests
    assert str(request.url) == f"{BASE}/video/jobs"
    expected = {"model": model_id, "prompt": PROMPT, **EXPECTED_BODIES[model_id]}
    assert request.content == json.dumps(expected, separators=(",", ":")).encode()
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert request.headers["Content-Type"] == "application/json"
    key = request.headers["Idempotency-Key"]
    assert is_canonical_uuid7(key) and key != "client-supplied"
    assert not any(name.lower().startswith("x-gw") for name in request.headers)
    public = response.json()
    assert public["status"] == "queued" and public["clipAvailable"] is False and public["costKnown"] is False
    assert GATEWAY_ID not in response.text and public["handle"] != GATEWAY_ID
    assert public["estimate"]["usd"] == PRICES[model_id]


def test_each_submission_mints_a_fresh_key(env):
    _accept(env, "fal-minimax-h3-max")
    _accept(env, "fal-ltx-2-5-fast")
    keys = [r.headers["Idempotency-Key"] for r in env.gateway.requests]
    assert len(set(keys)) == 2 and all(is_canonical_uuid7(key) for key in keys)


@pytest.mark.parametrize("failure", [
    _raise(httpx.ReadTimeout("synthetic")),
    _raise(httpx.RemoteProtocolError("synthetic")),
    lambda request: httpx.Response(409, json={"error": {"code": "duplicate_submission"}}),
    lambda request: httpx.Response(503),
    lambda request: httpx.Response(200, json={"id": GATEWAY_ID, "status": "queued", "model": "fal-minimax-h3-max"}),
    lambda request: httpx.Response(302, headers={"Location": "https://elsewhere.example.invalid/"}),
    lambda request: httpx.Response(202, json={"id": GATEWAY_ID, "status": "queued",
                                              "model": "fal-minimax-h3-max", "url": "x"}),
    lambda request: httpx.Response(202, json={"id": GATEWAY_ID, "status": "queued"}),
    lambda request: httpx.Response(202, json={"id": GATEWAY_ID, "status": "running",
                                              "model": "fal-minimax-h3-max"}),
    lambda request: httpx.Response(202, json={"id": "provider-123", "status": "queued",
                                              "model": "fal-minimax-h3-max"}),
    lambda request: httpx.Response(202, json={"id": GATEWAY_ID, "status": "queued", "model": "other"}),
    lambda request: httpx.Response(202, content=b'{"id":"x"}', headers={"Content-Type": "text/plain"}),
])
def test_uncertain_submit_outcome_is_unknown_and_never_resubmitted(env, failure):
    env.gateway.submit = failure
    response = env.submit()
    assert response.status_code == 202
    public = response.json()
    assert public["status"] == "unknown" and public["failure"] == "outcome_unknown"
    env.clock.advance(60)
    assert env.get(f"/{public['handle']}").json()["status"] == "unknown"
    assert len(env.gateway.requests) == 1


@pytest.mark.parametrize(("failure", "kind"), [
    (_raise(httpx.ConnectError("synthetic")), "not_sent"),
    (lambda request: httpx.Response(400, json={"error": {"code": "invalid_body"}}), "rejected"),
    (lambda request: httpx.Response(429, headers={"Retry-After": "30"}), "throttled"),
])
def test_definite_refusals_are_failed_not_unknown_and_not_retried(env, failure, kind):
    env.gateway.submit = failure
    public = env.submit().json()
    assert public["status"] == "failed" and public["failure"] == kind
    assert len(env.gateway.requests) == 1


def test_accepted_success_at_submit_is_confirmed_by_a_poll_not_marked_expired(env):
    env.gateway.submit = lambda request: httpx.Response(
        202, json={"id": GATEWAY_ID, "status": "succeeded", "model": "fal-minimax-h3-max"},
        headers={"Retry-After": "5"},
    )
    handle = env.submit().json()["handle"]
    assert env.get(f"/{handle}").json()["status"] == "in_progress"
    env.clock.advance(5)
    env.gateway.statuses.append(_job("succeeded"))
    assert env.get(f"/{handle}").json()["status"] == "content_held"


@pytest.mark.parametrize("terminal", ["failed", "expired"])
def test_terminal_status_at_submit_is_never_polled(env, terminal):
    env.gateway.submit = lambda request: httpx.Response(
        202, json={"id": GATEWAY_ID, "status": terminal, "model": "fal-minimax-h3-max"},
    )
    public = env.submit().json()
    assert public["status"] == terminal
    env.clock.advance(30)
    response = env.get(f"/{public['handle']}")
    if terminal == "expired":
        assert response.status_code == 410
    else:
        assert response.json()["status"] == "failed"
    assert env.gateway.calls("GET", f"/{GATEWAY_ID}") == 0


# --- Polling ---------------------------------------------------------------


def test_poll_waits_max_of_five_seconds_and_retry_after_anchored_to_the_response(env):
    handle = _accept(env)
    env.clock.advance(4)
    assert env.get(f"/{handle}").json()["nextPollSeconds"] == 1
    assert env.gateway.calls("GET", f"/{GATEWAY_ID}") == 0
    env.clock.advance(1)
    env.gateway.statuses.append(_job("in_progress", retry_after="12"))
    env.gateway.on_status = lambda: env.clock.advance(3)  # a slow response
    assert env.get(f"/{handle}").json()["status"] == "in_progress"
    env.gateway.on_status = None
    env.clock.advance(11)  # 14 s after the request, 11 s after the response
    env.get(f"/{handle}")
    assert env.gateway.calls("GET", f"/{GATEWAY_ID}") == 1
    env.clock.advance(1)
    env.gateway.statuses.append(_job("queued", retry_after="1"))
    env.get(f"/{handle}")
    assert env.gateway.calls("GET", f"/{GATEWAY_ID}") == 2
    env.clock.advance(4)  # Retry-After 1 still waits the 5 s floor
    env.get(f"/{handle}")
    assert env.gateway.calls("GET", f"/{GATEWAY_ID}") == 2


def test_waiting_stops_after_ten_minutes_without_another_call(env):
    handle = _accept(env)
    env.clock.advance(contract.MAX_WAIT_SECONDS)
    assert env.get(f"/{handle}").json()["status"] == "timed_out"
    assert env.gateway.calls("GET", f"/{GATEWAY_ID}") == 0


@pytest.mark.parametrize(("response", "status", "failure"), [
    (httpx.Response(404), "failed", "unknown_job"),
    (httpx.Response(410), "expired", None),
    (_job("failed"), "failed", None),
    (_job("expired"), "expired", None),
    (_job("running"), "unknown", "unknown_status"),
    (_job("queued", id="fedcba9876543210fedcba9876543210"), "unknown", "unknown_status"),
    (_job("queued", url="x"), "unknown", "unknown_status"),
    (_job("queued", model="fal-ltx-2-5-fast"), "unknown", "unknown_status"),
    (httpx.Response(302, headers={"Location": "https://elsewhere.example.invalid/"}), "unknown", "unknown_status"),
])
def test_status_outcomes_are_terminal_and_never_resubmit(env, response, status, failure):
    handle = _accept(env)
    env.clock.advance(5)
    env.gateway.statuses.append(response)
    response = env.get(f"/{handle}")
    if status == "expired":
        assert response.status_code == 410 and response.json()["detail"]["code"] == "expired"
        assert env.get("").json() == {"jobs": []}
    else:
        assert response.json()["status"] == status and response.json()["failure"] == failure
    env.clock.advance(30)
    env.get(f"/{handle}")
    assert env.gateway.calls("GET", f"/{GATEWAY_ID}") == 1 and env.gateway.calls("POST") == 1


@pytest.mark.parametrize("response", [httpx.Response(409), httpx.Response(503), httpx.ConnectError("synthetic")])
def test_not_ready_or_transient_status_keeps_waiting_with_no_immediate_retry(env, response):
    handle = _accept(env)
    env.clock.advance(5)
    env.gateway.statuses.append(response)
    assert env.get(f"/{handle}").json()["status"] == "queued"
    assert env.get(f"/{handle}").json()["status"] == "queued"
    assert env.gateway.calls("GET", f"/{GATEWAY_ID}") == 1


def test_linked_job_read_is_owner_only_and_never_polls_the_gateway(env):
    handle = _accept(env)
    env.clock.advance(5)
    env.gateway.statuses.append(_job("in_progress"))
    path = f"/{handle}?poll=false"
    assert env.get(path, user="owner-b").status_code == 404
    assert env.get(path).json()["status"] == "queued"
    assert len(env.gateway.requests) == 1
    assert env.get(f"/{handle}").json()["status"] == "in_progress"
    assert len(env.gateway.requests) == 2


def test_stop_waiting_is_local_only(env):
    handle = _accept(env)
    assert env.post(f"/{handle}/stop-waiting").json()["status"] == "stopped"
    env.clock.advance(30)
    assert env.get(f"/{handle}").json()["status"] == "stopped"
    assert [r.method for r in env.gateway.requests] == ["POST"]


# --- No ordinary media permits ---------------------------------------------


def test_success_is_content_held_and_no_content_request_is_sent(env):
    assert contract.QUALIFIED_MODELS == frozenset()
    assert not any("content" in name for name in type(env.app.state.settings).model_fields if "video" in name)
    handle = _accept(env)
    env.clock.advance(5)
    env.gateway.statuses.append(_job("succeeded"))
    public = env.get(f"/{handle}").json()
    assert public["status"] == "content_held" and public["clipAvailable"] is False
    for suffix in ("/content", "/download"):
        response = env.get(f"/{handle}{suffix}")
        assert response.status_code == 409 and response.json()["detail"]["code"] == "content_held"
    assert not any(r.url.path.endswith("/content") for r in env.gateway.requests)
    env.clock.advance(contract.JOB_LIFETIME_SECONDS)
    assert env.get(f"/{handle}/content").status_code == 410


def test_clip_of_an_active_job_is_not_ready(env):
    handle = _accept(env)
    response = env.get(f"/{handle}/download")
    assert response.status_code == 409 and response.json()["detail"]["code"] == "not_ready"


# --- Ownership and privacy -------------------------------------------------


def test_other_users_cannot_read_stop_or_download_a_job(env):
    handle = _accept(env)
    for path in (f"/{handle}", f"/{handle}/content", f"/{handle}/download"):
        assert env.get(path, user="owner-b").status_code == 404
    assert env.post(f"/{handle}/stop-waiting", user="owner-b").status_code == 404
    assert env.get("", user="owner-b").json() == {"jobs": []}
    assert [job["handle"] for job in env.get("").json()["jobs"]] == [handle]
    assert env.get("/not-a-handle").status_code == 404
    assert env.get(f"/{GATEWAY_ID}").status_code == 404


def test_owner_is_reverified_after_the_gateway_await(env):
    handle = _accept(env)
    env.clock.advance(5)
    blob = env.service.store._blob

    def replace_record():
        path = f"owner-a/video-jobs/{handle}.json"
        blob._data[path] = json.dumps({**json.loads(blob._data[path]), "owner": "owner-b"}).encode()

    env.gateway.statuses.append(_job("in_progress"))
    env.gateway.on_status = replace_record
    assert env.get(f"/{handle}").status_code == 404


def test_disabled_accounts_are_refused_on_reads_and_submit(env):
    class Disabled:
        async def check(self, user_id):
            return SimpleNamespace(allowed=False, code=403, reason="Account disabled.", retry_after_seconds=None)

    env.app.state.entitlements = Disabled()
    assert env.get("/capability").status_code == 403
    assert env.get("").status_code == 403
    assert env.submit().status_code == 403 and env.gateway.requests == []


def test_prompt_ids_keys_tokens_and_hosts_are_never_logged_or_returned(env, caplog):
    caplog.set_level(logging.DEBUG)
    handle = _accept(env)
    env.clock.advance(5)
    env.gateway.statuses.append(_job("succeeded"))
    texts = [env.get(f"/{handle}").text, env.get("").text, env.get("/capability").text]
    key = env.gateway.requests[0].headers["Idempotency-Key"]
    logged = "\n".join(record.getMessage() for record in caplog.records)
    for secret in (PROMPT, GATEWAY_ID, key, TOKEN, "apps.example.invalid"):
        assert secret not in logged
        assert all(secret not in text for text in texts)
    assert all("fal.ai" not in text and "fal.run" not in text for text in texts)


def test_after_expiry_every_owner_read_is_gone_and_the_list_drops_it(env):
    handle = _accept(env)
    env.clock.advance(5)
    env.gateway.statuses.append(_job("failed"))
    assert env.get(f"/{handle}").json()["status"] == "failed"
    env.clock.advance(contract.JOB_LIFETIME_SECONDS)
    for response in (env.get(f"/{handle}"), env.post(f"/{handle}/stop-waiting"), env.get(f"/{handle}/download")):
        assert response.status_code == 410 and response.json()["detail"]["code"] == "expired"
    assert env.get("").json() == {"jobs": []}
    assert env.get(f"/{handle}", user="owner-b").status_code == 404
    assert env.gateway.calls("GET", f"/{GATEWAY_ID}") == 1


def test_group_policy_holds_video_without_loosening_it():
    env = _env()
    try:
        env.service.settings = env.service.settings.model_copy(update={"group_policy_enabled": True})
        body = env.get("/capability").json()
        assert body["reason"] == "policy_held" and body["submitAvailable"] is False
        assert len(body["profiles"]) == 5
        assert all(item["status"] != "available" and not item["submissionAllowed"] for item in body["profiles"])
        response = env.submit()
        assert response.status_code == 403 and response.json()["detail"]["code"] == "policy_held"
        assert env.gateway.requests == []
        assert asyncio.run(env.service.allowance.available("fal-minimax-h3-max"))  # nothing claimed
    finally:
        env.close()


def test_entitlement_limited_caller_is_never_shown_available(env):
    class Limited:
        async def check(self, user_id):
            return SimpleNamespace(allowed=False, code=429, reason="Rate limited.", retry_after_seconds=30)

    env.app.state.entitlements = Limited()
    body = env.get("/capability").json()
    assert body["reason"] == "entitlement_limited" and body["submitAvailable"] is False
    assert len(body["profiles"]) == 5 and not any(item["status"] == "available" for item in body["profiles"])
    response = env.submit()
    assert response.status_code == 429 and response.headers["Retry-After"] == "30"
    assert env.gateway.requests == []


@pytest.mark.parametrize("event", ["stop", "expiry", "abandoned", "cancelled", "handoff"])
def test_independent_workers_fence_polls_and_lost_responses(event):
    from ai4ia_api.video_jobs.service import VideoJobsService
    from ai4ia_api.video_jobs.transport import GatewayJob

    class SlowTransport:
        def __init__(self):
            self.started, self.release = asyncio.Event(), asyncio.Event()

        async def submit(self, body, *, idempotency_key, before_send, signed_qualification):
            assert not signed_qualification
            await before_send()
            return GatewayJob(id=GATEWAY_ID, status="queued", model=body["model"], retry_after=5)

        async def status(self, job_id, *, expected_model, before_send):
            await before_send()
            assert not self.started.is_set(), "duplicate poll"
            self.started.set()
            await self.release.wait()
            return GatewayJob(id=GATEWAY_ID, status="in_progress", model=expected_model, retry_after=5)

    async def scenario():
        clock, transport = Clock(), SlowTransport()
        blob = InMemoryBlobStore()
        store = VideoJobStore(blob)
        settings = _apps_settings(apps_video_jobs_mode="paid", apps_video_jobs_paid_models="fal-minimax-h3-max",
                                  apps_video_jobs_pilot_principals=PRINCIPALS)
        service = VideoJobsService.build(settings, transport, store)
        service.issued, service.clock = parse_issued_profiles(ISSUED_ALL), clock
        other = VideoJobsService.build(settings, transport, VideoJobStore(blob))
        other.issued, other.clock = service.issued, clock
        user = AuthenticatedUser(internal_user_id="owner-a", subject="owner-a", issuer="synthetic-issuer",
                                 provider="entra", tid=TENANT, oid=OIDS["owner-a"])
        from ai4ia_api.video_jobs.service import SubmitConsent, VideoJobError

        record = await service.submit(user, model_id="fal-minimax-h3-max", prompt=PROMPT,
                                      consent=SubmitConsent(CONSENT_VERSION, True, True))
        clock.advance(5)
        poll = asyncio.create_task(service.status(user, record.handle))
        await asyncio.wait_for(transport.started.wait(), 2)
        assert (await other.status(user, record.handle)).status == "queued"
        if event == "stop":
            assert (await other.stop_waiting(user, record.handle)).status == "stopped"
        elif event == "expiry":
            clock.advance(contract.JOB_LIFETIME_SECONDS)
            transport.release.set()
            with pytest.raises(VideoJobError) as error:
                await poll
            assert error.value.status == 410 and not await other.jobs(user)
            return
        elif event in {"abandoned", "cancelled"}:
            if event == "cancelled":
                poll.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await poll
            clock.advance(120)
            assert (await other.status(user, record.handle)).status == "unknown"
        transport.release.set()
        expected = {"stop": "stopped", "handoff": "in_progress"}.get(event, "unknown")
        if not poll.cancelled():
            assert (await poll).status == expected
        assert (await other.status(user, record.handle)).status == expected
        with pytest.raises(VideoJobError, match="used up"):
            await other.submit(user, model_id=record.model, prompt=PROMPT,
                               consent=SubmitConsent(CONSENT_VERSION, True, True))

    asyncio.run(scenario())


@pytest.mark.parametrize("rewritten", [False, True])
def test_send_guard_is_fenced_by_the_admission_records_etag(rewritten):
    """Another worker's write, even one leaving the record current, ends this admission unsent."""
    from ai4ia_api.video_jobs.service import SubmitConsent, VideoJobError, VideoJobsService
    from ai4ia_api.video_jobs.transport import GatewayJob

    sent: list[dict] = []
    blob = InMemoryBlobStore()

    class Transport:
        async def submit(self, body, *, idempotency_key, before_send, signed_qualification):
            assert not signed_qualification
            if rewritten:
                other = VideoJobStore(blob)
                (handle,) = await other.handles("owner-a")
                current, etag = await other.read("owner-a", handle)
                assert await other.write(current, etag=etag)
            await before_send()
            sent.append(body)
            return GatewayJob(id=GATEWAY_ID, status="queued", model=body["model"], retry_after=5)

    async def scenario():
        settings = _apps_settings(apps_video_jobs_mode="paid", apps_video_jobs_paid_models="fal-minimax-h3-max",
                                  apps_video_jobs_pilot_principals=PRINCIPALS)
        service = VideoJobsService.build(settings, Transport(), VideoJobStore(blob))
        service.issued, service.clock = parse_issued_profiles(ISSUED_ALL), Clock()
        user = AuthenticatedUser(internal_user_id="owner-a", subject="owner-a", issuer="synthetic-issuer",
                                 provider="entra", tid=TENANT, oid=OIDS["owner-a"])
        submit = service.submit(user, model_id="fal-minimax-h3-max", prompt=PROMPT,
                                consent=SubmitConsent(CONSENT_VERSION, True, True))
        if rewritten:
            with pytest.raises(VideoJobError) as error:
                await submit
            assert error.value.status == 409 and not sent
        else:
            assert (await submit).status == "queued" and len(sent) == 1

    asyncio.run(scenario())


def test_azure_claim_requires_exact_etag_and_no_replay():
    from azure.core import MatchConditions
    from azure.core.exceptions import ResourceModifiedError

    from ai4ia_api.library.blob_store import AzureBlobStore

    class Client:
        def get_blob_client(self, **kwargs):
            return self

        async def download_blob(self, **kwargs):
            return SimpleNamespace(properties=SimpleNamespace(etag='"old"'), readall=self.readall)

        async def readall(self):
            return b"old"

        async def upload_blob(self, data, **kwargs):
            assert kwargs["retry_total"] == 0 and kwargs["overwrite"] is True
            assert kwargs["match_condition"] == MatchConditions.IfNotModified
            if kwargs["etag"] != '"old"':
                raise ResourceModifiedError("conflict")
            return {"etag": '"next"'}

    blob = AzureBlobStore("unused", "unused", service_client=Client())
    assert asyncio.run(blob.get_versioned("record")) == (b"old", '"old"')
    assert asyncio.run(blob.write_if_current("record", b"new", etag='"old"')) == '"next"'
    assert asyncio.run(blob.write_if_current("record", b"new", etag='"other"')) is None
    with pytest.raises(ValueError):
        asyncio.run(blob.write_if_current("record", b"new", etag="*"))
