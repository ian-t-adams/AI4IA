"""Default-off member video access: synthetic Entra members, in-memory Blob and mocked HTTP only."""
import asyncio
import contextlib
import json
import re
import time
from datetime import timedelta
from unittest.mock import patch

import httpx
import pytest

from ai4ia_api.auth.base import AuthenticatedUser
from ai4ia_api.auth.policy_claims import verified_policy_claims
from ai4ia_api.auth.userid import internal_user_id
from ai4ia_api.usage.service import telemetry_identifier
from ai4ia_api.video_jobs.contract import PAID_MAX_TOTAL
from ai4ia_api.video_jobs.issuance import parse_video_prices
from ai4ia_api.video_jobs.profiles import profile
from ai4ia_api.video_jobs.service import VideoJobError, validate_member_prompt, validate_prompt
from ai4ia_api.video_jobs.transport import HttpVideoJobsTransport
from tests.conftest import make_settings
from tests.test_apps_video_jobs import (
    ALL_IDS, BASE, CONSENT, NOW, OIDS, TENANT, UNTIL, WINDOW, _accept, _apps_settings, _job, _token,
)
from tests.test_video_media import FRAME, REQUESTS, media_response
from tests.test_video_policy import governed, policy_for

FEATURES = "video-create,video-status,video-content"
OTHER_TENANT = "00000000-0000-4000-8000-000000000002"
NO_MODEL_DOMAINS = {"domains": {}}
# The gateway's fixed-v1 vectors: each member body is exactly model, prompt and these fields.
GATEWAY_FIXED_V1 = {
    "fal-minimax-h3-max": {"duration": 5, "resolution": "480P", "prompt_expansion_mode": "disabled"},
    "fal-minimax-h3-max-turbo": {"duration": 5, "resolution": "480P", "prompt_expansion_mode": "disabled"},
    "fal-ltx-2-5-fast": {"duration": 6, "resolution": "720p", "aspect_ratio": "16:9", "generate_audio": False},
    "fal-ltx-2-5-pro": {"duration": 6, "resolution": "720p", "aspect_ratio": "16:9", "generate_audio": False},
    "fal-kling-v3-pro-dz": {"duration": "3", "aspect_ratio": "16:9", "generate_audio": False},
}
# Obviously synthetic member estimates for all five fixed defaults, current at NOW.
MEMBER_PRICES_JSON = json.dumps({"schemaVersion": 1, "models": [
    {"id": model_id, "price": {"usd": 0.5 + n, **WINDOW, "priceId": f"synthetic-member-{n}"}}
    for n, model_id in enumerate(ALL_IDS)
]}).encode()


def member(name="owner-a", tenant=TENANT) -> AuthenticatedUser:
    """An ordinary verified member: no role, group, enrollment or admin subject."""
    issuer = f"https://login.microsoftonline.com/{tenant}/v2.0"
    oid = OIDS[name]
    return AuthenticatedUser(
        provider="entra", issuer=issuer, tid=tenant, tenant_id=tenant, subject=oid, oid=oid,
        internal_user_id=internal_user_id(provider="entra", issuer=issuer, tenant_id=tenant, subject=oid),
        claims={}, policy_claims=verified_policy_claims({"exp": int(time.time()) + 600}),
    )


def member_settings(**changes):
    return _apps_settings(**{
        "env": "prod", "group_policy_enabled": True, "group_policy_json": json.dumps(NO_MODEL_DOMAINS),
        "entra_tenant_id": TENANT, "apps_video_jobs_mode": "paid", "apps_video_jobs_paid_models": ",".join(ALL_IDS),
        "apps_video_member_access": True, "apps_media_attribution_features": FEATURES, **changes,
    })


def member_env(*, policy=None, user=None):
    env = governed(
        policy or NO_MODEL_DOMAINS, user or member(), principals=None, apps_video_member_access=True,
        apps_media_attribution_features=FEATURES,
    )
    env.service.member_access = True
    env.service.prices = parse_video_prices(MEMBER_PRICES_JSON)

    def respond(request):
        if request.url.path.endswith("/content"):
            env.gateway.requests.append(request)
            response, index = media_response(), 2
        else:
            response, index = env.gateway(request), 0 if request.method == "POST" else 1
        response.headers.setdefault("x-gw-request-id", REQUESTS[index])
        return response

    env.service.transport = HttpVideoJobsTransport(
        BASE, _token, http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    )
    return env


def ledger_untouched(env) -> bool:
    return asyncio.run(env.service.allowance.claimed_total()) == 0


def test_member_access_is_off_by_default_and_its_governed_configuration_starts():
    assert not make_settings().apps_video_member_access
    member_settings().validate_runtime()


@pytest.mark.parametrize("change", [
    {"apps_video_jobs_pilot_principals": f"{TENANT}/{OIDS['owner-a']}"},
    {"apps_video_jobs_mode": "read_only"},
    {"apps_video_jobs_paid_models": None},
    {"apps_video_qualification_release": "synthetic-release-1"},
    {"apps_media_attribution_features": "video-create,video-status"},
    {"group_policy_enabled": False},
    {"entitlements_enabled": False},
    {"usage_metering_enabled": False},
    {"entra_allowed_tenants": OTHER_TENANT},
])
def test_member_access_refuses_startup_without_every_bound(change):
    with pytest.raises(RuntimeError):
        member_settings(**change).validate_runtime()


def test_verified_member_generates_with_consent_and_full_attribution_and_only_the_owner_plays():
    env = member_env()
    try:
        body = env.get("/capability").json()
        assert body["reason"] == "available" and body["callerMaySubmit"] and body["submitAvailable"]
        assert [row["id"] for row in body["profiles"] if row["submissionAllowed"]] == list(ALL_IDS)
        refused = env.submit(consent={**CONSENT, "externalProcessing": False})
        assert refused.status_code == 400 and not env.gateway.requests

        env.gateway.statuses.append(_job())
        handle = _accept(env)
        env.clock.advance(5)
        job = env.get(f"/{handle}").json()
        assert job["status"] == "succeeded" and job["clipAvailable"]
        assert env.get(f"/{handle}/content").content == FRAME
        sends = env.gateway.requests
        assert [(r.method, r.headers["x-gw-feature"]) for r in sends] == [
            ("POST", "video-create"), ("GET", "video-status"), ("GET", "video-content"),
        ]
        for request in sends:
            assert request.headers["x-gw-session"] == f"vid.{handle}"
            assert request.headers["x-gw-end-user"] == telemetry_identifier("user", env.user.internal_user_id)
            assert re.fullmatch(r"00-[0-9a-f]{32}-[0-9a-f]{16}-01", request.headers["traceparent"])
        assert len({request.headers["traceparent"] for request in sends}) == 3
        assert ledger_untouched(env)

        env.user = member("owner-b")
        for path in ("", "/content", "/download"):
            assert env.get(f"/{handle}{path}").status_code == 404
        assert env.get("").json() == {"jobs": []}

        # Rollback: clearing the flag holds the owner's playback and generation without deleting anything.
        env.user = member()
        env.service.settings = env.service.settings.model_copy(update={"apps_video_member_access": False})
        assert env.get(f"/{handle}/content").status_code == 409
        body = env.get("/capability").json()
        assert body["reason"] == "not_pilot" and not body["submitAvailable"]
        assert env.submit().status_code == 403 and len(env.gateway.requests) == 3
    finally:
        env.close()


def test_members_are_not_bound_by_the_release_ledger_and_a_gateway_throttle_fails_without_retry():
    env = member_env()
    try:
        for index in range(PAID_MAX_TOTAL + 2):
            env.user = member("owner-b" if index % 2 else "owner-a")
            _accept(env, model=ALL_IDS[index % len(ALL_IDS)])
        assert env.gateway.calls("POST") == PAID_MAX_TOTAL + 2 and ledger_untouched(env)
        assert env.get("/capability").json()["submitAvailable"]

        env.gateway.submit = lambda request: httpx.Response(429, headers={"Retry-After": "30"})
        public = env.submit().json()
        assert public["status"] == "failed" and public["failure"] == "throttled"
        env.clock.advance(60)
        assert env.get(f"/{public['handle']}").json()["status"] == "failed"
        assert env.gateway.calls("POST") == PAID_MAX_TOTAL + 3
        env.gateway.submit = env.gateway.accept
        _accept(env)
        assert env.gateway.calls("POST") == PAID_MAX_TOTAL + 4
    finally:
        env.close()


def _handles(env) -> list[str]:
    return asyncio.run(env.service.store.handles(env.user.internal_user_id))


@pytest.mark.parametrize("lapse", ["expired", "missing"])
def test_member_video_is_held_without_a_current_estimate_and_sends_nothing(lapse):
    env = member_env()
    try:
        # Control: the identical member submit is offered and sent while its estimate is current.
        row = next(r for r in env.get("/capability").json()["profiles"] if r["id"] == ALL_IDS[0])
        assert row["submissionAllowed"] and row["estimate"]["known"]
        _accept(env, model=ALL_IDS[0])
        assert env.gateway.calls("POST") == 1 and len(_handles(env)) == 1

        if lapse == "expired":
            env.clock.now = UNTIL  # the window end is exclusive, as at the gateway
        else:
            env.service.prices = {}
        body = env.get("/capability").json()
        assert body["reason"] == "held" and not body["submitAvailable"]
        assert all(r["status"] == "held" and not r["submissionAllowed"] and not r["estimate"]["known"]
                   for r in body["profiles"])
        for model in ALL_IDS:
            refused = env.submit(model=model)
            assert refused.status_code == 409 and refused.json()["detail"]["code"] == "profile_held"
        assert env.gateway.calls("POST") == 1 and len(_handles(env)) == 1
    finally:
        env.close()


def test_a_member_estimate_that_lapses_at_the_send_boundary_is_not_sent():
    env = member_env()
    transport = env.service.transport

    async def token_then_lapse():
        token = await _token()
        env.clock.now = UNTIL
        return token

    try:
        env.clock.now = UNTIL - timedelta(seconds=1)
        transport._token_provider = token_then_lapse
        public = env.submit(model=ALL_IDS[0]).json()
        assert public["status"] == "failed" and public["failure"] == "not_sent"
        assert not env.gateway.requests

        # Control: the same send proceeds when the estimate is still current after the token await.
        env.clock.now = UNTIL - timedelta(seconds=1)
        transport._token_provider = _token
        _accept(env, model=ALL_IDS[0])
        assert env.gateway.calls("POST") == 1 and UNTIL > NOW
    finally:
        env.close()


ACCEPTED = ["A 2.5 meter waterfall at dusk", "metadata: none, just waves", "Version 1.2 of a paper kite", "A cat."]
REFUSED = [
    "a\\b", "a@b", "a//b", "<<<x", "x>>>", "visit www.", "WWW.x", "%2fpath", "%3A", "Example.COM", "a.bc",
    "1.2.3.4", "line\nbreak", "a\u200bb", " ",
    *(f"see {scheme}:x" for scheme in ("http", "HTTPS", "ftp", "file", "data", "blob", "mailto", "cid")),
]


def test_member_prompts_follow_the_fixed_v1_rule_and_pilot_prompts_keep_theirs():
    for text in ACCEPTED:
        validate_member_prompt(text)
    validate_member_prompt("\U0001f30a" * 500)
    for text in [*REFUSED, "\U0001f30a" * 500 + "x"]:
        with pytest.raises(VideoJobError):
            validate_member_prompt(text)
    for text in ACCEPTED[:2]:
        with pytest.raises(VideoJobError):
            validate_prompt(text)


def test_member_submits_apply_the_fixed_v1_prompt_rule_and_send_only_the_fixed_default_body():
    env = member_env()
    try:
        rows = env.get("/capability").json()["profiles"]
        assert [row["id"] for row in rows] == list(ALL_IDS)
        for row in rows:
            fixed = profile(row["id"]).option("default").settings().model_dump()
            assert row["settings"] == fixed and row["controls"] == {} and row["submissionAllowed"]
            assert row["options"] == [{"id": "default", "settings": fixed, "estimate": row["estimate"]}]

        refused = env.client.post("/api/video-jobs", json={
            "model": ALL_IDS[-1], "prompt": "Try example.com", "consent": CONSENT,
        })
        assert refused.status_code == 422 and refused.json()["detail"]["code"] == "invalid_prompt"
        assert not env.gateway.requests
        for model in ALL_IDS:
            accepted = env.client.post("/api/video-jobs", json={
                "model": model, "prompt": ACCEPTED[0], "consent": CONSENT,
            })
            assert accepted.status_code == 202, accepted.text
            request = env.gateway.requests[-1]
            # Canonical text keeps JSON types strict: 5 is not 5.0 and false is not 0.
            sent = json.dumps(json.loads(request.content), sort_keys=True)
            assert request.method == "POST" and sent == json.dumps(
                {"model": model, "prompt": ACCEPTED[0], **GATEWAY_FIXED_V1[model]}, sort_keys=True)
        assert env.gateway.calls("POST") == len(ALL_IDS)
    finally:
        env.close()


@pytest.mark.parametrize(("model", "change"), [
    ("fal-kling-v3-pro-dz", {"optionId": "audio-on"}),
    ("fal-ltx-2-5-fast", {"optionId": "1080p-25"}),
    ("fal-minimax-h3-max", {"optionId": "1080p"}),
    ("fal-minimax-h3-max", {"durationSeconds": 6}),
    ("fal-minimax-h3-max", {"durationSeconds": 5}),
    ("fal-minimax-h3-max-turbo", {"aspectRatio": "9:16"}),
    ("fal-ltx-2-5-pro", {"audio": True}),
    ("fal-minimax-h3-max", {"promptExpansion": "quality"}),
    ("fal-minimax-h3-max", {"seed": 7}),
    ("fal-ltx-2-5-pro", {"cameraMotion": "static"}),
    ("fal-kling-v3-pro-dz", {"cfgScale": 0.5}),
    ("fal-kling-v3-pro-dz", {"negativePrompt": "blur"}),
])
def test_member_submits_refuse_every_option_and_override_before_any_send(model, change):
    env = member_env()
    try:
        response = env.client.post("/api/video-jobs", json={
            "model": model, "prompt": ACCEPTED[0], "consent": CONSENT, **change,
        })
        assert response.status_code == 422 and response.json()["detail"]["code"] == "invalid_settings"
        assert not env.gateway.requests and env.get("").json() == {"jobs": []}
    finally:
        env.close()


@pytest.mark.parametrize("case", ["foreign_tenant", "issuer", "partial_policy", "narrowed_policy", "unattributed"])
def test_unverified_callers_partial_policy_and_unattributed_sends_cost_nothing(case):
    user, policy = member(), None
    if case == "foreign_tenant":
        user = member(tenant=OTHER_TENANT)
    elif case == "issuer":
        user = user.model_copy(update={"issuer": "https://login.microsoftonline.com/common/v2.0"})
    elif case == "partial_policy":
        policy = {"domains": {"models": {"default": {"allow": ["video"]}}}}
    elif case == "narrowed_policy":
        policy = policy_for(*ALL_IDS)  # an operator may narrow members to an exact role; this member lacks it
    env = member_env(policy=policy, user=user)
    try:
        capability = env.get("/capability")
        if case != "unattributed" and capability.status_code == 200:
            assert not capability.json()["submitAvailable"]
        unlabelled = patch("ai4ia_api.video_jobs.service.media_headers", return_value={})
        with unlabelled if case == "unattributed" else contextlib.nullcontext():
            response = env.submit()
        if case == "foreign_tenant":
            # The governed policy layer refuses a foreign tenant before video code runs.
            assert response.status_code == 503 and response.json()["detail"] == "reauthentication_required"
        else:
            assert response.status_code == 403, response.text
            assert response.json()["detail"]["code"] == ("not_pilot" if case == "issuer" else "policy_held")
        assert not env.gateway.requests and ledger_untouched(env)
        assert env.get("").json() == {"jobs": []}
    finally:
        env.close()
