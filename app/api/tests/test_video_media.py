"""Offline qualification controls: real app, synthetic auth, in-memory Blob and mocked HTTP."""
import asyncio
import base64
import hashlib
import json
import logging
import re
from dataclasses import replace
from datetime import timedelta

import httpx
import pytest

from ai4ia_api.auth.policy_claims import verified_policy_claims
from ai4ia_api.auth.userid import internal_user_id
from ai4ia_api.library.blob_store import InMemoryBlobStore
from ai4ia_api.policy.models import parse_policy_config
from ai4ia_api.video_jobs import contract, qualification as gates
from ai4ia_api.video_jobs.allowance import PaidAllowance, PaidAllowanceExhausted
from ai4ia_api.video_jobs.media import validate_mp4
from ai4ia_api.video_jobs.store import PAID_LEDGER_PREFIX, VideoJobStore
from ai4ia_api.video_jobs.transport import HttpVideoJobsTransport, VideoGatewayError
from tests.test_apps_video_jobs import (
    ALL_IDS, BASE, CONSENT, EXPECTED_BODIES, GATEWAY_ID, NOW, OIDS, PROMPT, TENANT, TOKEN, _apps_settings, _job, _token,
)
from tests.test_video_policy import governed, pilot, policy_for

# One locally encoded 16x16 black frame, AVC, SEI removed; decoded with ffmpeg.
FRAME = base64.b64decode("""
AAAAIGZ0eXBpc29tAAACAGlzb21pc28yYXZjMW1wNDEAAAMVbW9vdgAAAGxtdmhkAAAAAAAAAAAA
AAAAAAAD6AAAA+gAAQAAAQAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAA
AABAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAgAAAj90cmFrAAAAXHRraGQAAAADAAAA
AAAAAAAAAAABAAAAAAAAA+gAAAAAAAAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAA
AAAAAAAAAABAAAAAABAAAAAQAAAAAAAkZWR0cwAAABxlbHN0AAAAAAAAAAEAAAPoAAAAAAABAAAA
AAG3bWRpYQAAACBtZGhkAAAAAAAAAAAAAAAAAABAAAAAQABVxAAAAAAALWhkbHIAAAAAAAAAAHZp
ZGUAAAAAAAAAAAAAAABWaWRlb0hhbmRsZXIAAAABYm1pbmYAAAAUdm1oZAAAAAEAAAAAAAAAAAAA
ACRkaW5mAAAAHGRyZWYAAAAAAAAAAQAAAAx1cmwgAAAAAQAAASJzdGJsAAAAvnN0c2QAAAAAAAAA
AQAAAK5hdmMxAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAAAABAAEABIAAAASAAAAAAAAAABFUxhdmM2
My4yNC4xMDAgbGlieDI2NAAAAAAAAAAAAAAAGP//AAAANGF2Y0MBZAAK/+EAF2dkAAqs2V7ARAAA
AwAEAAADAAg8SJZYAQAGaOvjyyLA/fj4AAAAABBwYXNwAAAAAQAAAAEAAAAUYnRydAAAAAAAAACg
AAAAAAAAABhzdHRzAAAAAAAAAAEAAAABAABAAAAAABxzdHNjAAAAAAAAAAEAAAABAAAAAQAAAAEA
AAAUc3RzegAAAAAAAAAUAAAAAQAAABRzdGNvAAAAAAAAAAEAAANFAAAAYnVkdGEAAABabWV0YQAA
AAAAAAAhaGRscgAAAAAAAAAAbWRpcmFwcGwAAAAAAAAAAAAAAAAtaWxzdAAAACWpdG9vAAAAHWRh
dGEAAAABAAAAAExhdmY2My4xNi4xMDAAAAAIZnJlZQAAABxtZGF0AAAAEGWIhAAV//73ye/Apuvb
34E=
""")
# Four 16x16 black frames interleaved with 44.1 kHz stereo silence, encoded and decoded locally with ffmpeg.
AVC_AAC = base64.b64decode("""
AAAAIGZ0eXBpc29tAAACAGlzb21pc28yYXZjMW1wNDEAAAWhbW9vdgAAAGxtdmhkAAAAAAAAAAAA
AAAAAAFYiAAArEQAAQAAAQAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAA
AABAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAwAAAp90cmFrAAAAXHRraGQAAAADAAAA
AAAAAAAAAAABAAAAAAAArEQAAAAAAAAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAA
AAAAAAAAAABAAAAAABAAAAAQAAAAAAAkZWR0cwAAABxlbHN0AAAAAAAAAAEAAKxEAAAQAAABAAAA
AAIXbWRpYQAAACBtZGhkAAAAAAAAAAAAAAAAAABAAAAAIABVxAAAAAAALWhkbHIAAAAAAAAAAHZp
ZGUAAAAAAAAAAAAAAABWaWRlb0hhbmRsZXIAAAABwm1pbmYAAAAUdm1oZAAAAAEAAAAAAAAAAAAA
ACRkaW5mAAAAHGRyZWYAAAAAAAAAAQAAAAx1cmwgAAAAAQAAAYJzdGJsAAAAvnN0c2QAAAAAAAAA
AQAAAK5hdmMxAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAAAABAAEABIAAAASAAAAAAAAAABDExhdmMg
bGlieDI2NAAAAAAAAAAAAAAAAAAAAAAAAAAAGP//AAAANGF2Y0MBZAAK/+EAF2dkAAqs2V7ARAAA
AwAEAAADAEA8SJZYAQAGaOvjyyLA/fj4AAAAABBwYXNwAAAAAQAAAAEAAAAUYnRydAAAAAAAAANw
AAAAAAAAABhzdHRzAAAAAAAAAAEAAAAEAAAIAAAAABRzdHNzAAAAAAAAAAEAAAABAAAAKGN0dHMA
AAAAAAAAAwAAAAEAABAAAAAAAQAAIAAAAAACAAAIAAAAAChzdHNjAAAAAAAAAAIAAAABAAAAAgAA
AAEAAAACAAAAAQAAAAEAAAAkc3RzegAAAAAAAAAAAAAABAAAABMAAAAMAAAADAAAAAwAAAAcc3Rj
bwAAAAAAAAADAAAF0QAABfYAAAYmAAACUXRyYWsAAABcdGtoZAAAAAMAAAAAAAAAAAAAAAIAAAAA
AACsRAAAAAAAAAAAAAAAAQEAAAAAAQAAAAAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAEAAAAAA
AAAAAAAAAAAAACRlZHRzAAAAHGVsc3QAAAAAAAAAAQAArEQAAAQAAAEAAAAAAcltZGlhAAAAIG1k
aGQAAAAAAAAAAAAAAAAAAKxEAABcAFXEAAAAAAAtaGRscgAAAAAAAAAAc291bgAAAAAAAAAAAAAA
AFNvdW5kSGFuZGxlcgAAAAF0bWluZgAAABBzbWhkAAAAAAAAAAAAAAAkZGluZgAAABxkcmVmAAAA
AAAAAAEAAAAMdXJsIAAAAAEAAAE4c3RibAAAAH5zdHNkAAAAAAAAAAEAAABubXA0YQAAAAAAAAAB
AAAAAAAAAAAAAgAQAAAAAKxEAAAAAAA2ZXNkcwAAAAADgICAJQACAASAgIAXQBUAAAAAAfQAAAAI
EwWAgIAFEhBW5QAGgICAAQIAAAAUYnRydAAAAAAAAfQAAAAIEwAAABhzdHRzAAAAAAAAAAEAAAAX
AAAEAAAAADRzdHNjAAAAAAAAAAMAAAABAAAAAQAAAAEAAAACAAAABgAAAAEAAAADAAAAEAAAAAEA
AAAUc3RzegAAAAAAAAAGAAAAFwAAABxzdGNvAAAAAAAAAAMAAAXwAAAGAgAABjIAAAAac2dwZAEA
AAByb2xsAAAAAgAAAAH//wAAABxzYmdwAAAAAHJvbGwAAAABAAAAFwAAAAEAAAA9dWR0YQAAADVt
ZXRhAAAAAAAAACFoZGxyAAAAAAAAAABtZGlyYXBwbAAAAAAAAAAAAAAAAAhpbHN0AAAACGZyZWUA
AADJbWRhdAAAAA9liIQAEP/+94G/MstkP7kAAAAIQZojbEO//uAhEAAAABwAAAAIQZ5BeId/t4Eh
EAAAABwhEAAAABwhEAAAABwhEAAAABwhEAAAABwhEAAAABwAAAAIAZ5iakO/t4AhEAAAABwhEAAA
ABwhEAAAABwhEAAAABwhEAAAABwhEAAAABwhEAAAABwhEAAAABwhEAAAABwhEAAAABwhEAAAABwh
EAAAABwhEAAAABwhEAAAABwhEAAAABwhEAAAABw=
""")
MODEL = gates.FIRST_MODEL
PILOT = f"{TENANT}/{OIDS['owner-a']}"
REQUESTS = [f"00000000-0000-4000-8000-00000000000{i}" for i in (1, 2, 3)]
RELEASE = "synthetic-release-1"
OTHERS = tuple(mid for mid in ALL_IDS if mid != gates.FIRST_MODEL)
# The release window cutoff every synthetic gate repeats unless a test moves it.
CUTOFF = NOW + gates.MAX_WINDOW


def media_response(data=FRAME, *, code=200, **headers):
    return httpx.Response(code, stream=httpx.ByteStream(data), headers={
        "Content-Type": "video/mp4", "Content-Length": str(len(data)), **headers,
    })


def gate_bytes(env, model, *, state="open", lifetime=600, issued=0, release=RELEASE, oid=OIDS["owner-a"],
               window=CUTOFF, **extra):
    """What the operator writes create-only: no identity, only its release-bound digest."""
    now = env.clock()
    return json.dumps({
        "schema": gates.GATE_SCHEMA, "app": "ai4ia", "release": release, "model": model,
        "principal": gates.principal_digest(release, TENANT, oid),
        "issuedAt": (now + timedelta(seconds=issued)).isoformat(),
        "expiresAt": (now + timedelta(seconds=issued + lifetime)).isoformat(),
        "windowEndsAt": window.isoformat(), "state": state, **extra,
    }).encode()


def blob(env):
    return env.service.store._blob


def open_gate(env, model=MODEL, **kwargs):
    assert asyncio.run(blob(env).create(gates.gate_path(model), gate_bytes(env, model, **kwargs)))


def overwrite_gate(env, model, data):
    path = gates.gate_path(model)
    assert asyncio.run(blob(env).write_if_current(path, data, etag=blob(env)._versions[path]))


def gate_state(env, model):
    return json.loads(blob(env)._data[gates.gate_path(model, env.service.settings.video_qualification)])


def accept(env, model):
    """The operator's conditional overwrite after verified private playback and accounting."""
    overwrite_gate(env, model, json.dumps({
        **gate_state(env, model), "state": "accepted", "acceptedAt": env.clock().isoformat(),
    }).encode())


def ledger(env):
    window = env.service.settings.video_qualification
    prefix = window.control_prefix + "paid/" if window else PAID_LEDGER_PREFIX
    return sorted(path.removeprefix(prefix) for path in blob(env)._data if path.startswith(prefix))


def expected_ledger(models):
    return sorted([f"model-{m}.json" for m in models] + [f"total-{i}.json" for i in range(1, len(models) + 1)])


def attempt(env, model):
    env.gateway.statuses.append(_job(model=model))
    env.media = media_response()
    accepted = qualify(env, model)
    assert accepted.status_code == 202, accepted.text
    env.clock.advance(5)
    assert env.get("/" + accepted.json()["handle"]).json()["status"] == "succeeded"
    return accepted.json()["handle"]


def _media_env(model=MODEL, *, qualifying=True, grants=None, models=None, gate=True, features="", **settings):
    history = qualifying and gate and model != gates.FIRST_MODEL
    chosen = grants or ((gates.FIRST_MODEL, model) if history else (model,))
    env = governed(settings.pop("base_policy", policy_for(*chosen)), principals=PILOT, models=models or ",".join(chosen),
                   apps_video_qualification_release=settings.pop("release", RELEASE) if qualifying else None,
                   apps_media_attribution_features=features, **settings)
    env.media = media_response()
    env.on_content = None

    def respond(request):
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        if request.url.path.endswith("/content"):
            assert str(request.url) == f"{BASE}/video/jobs/{GATEWAY_ID}/content"
            assert request.method == "GET" and request.headers["Accept-Encoding"] == "identity"
            env.gateway.requests.append(request)
            if env.on_content is not None:
                env.on_content()
            response = env.media
            index = 2
        else:
            response = env.gateway(request)
            index = 0 if request.method == "POST" else 1
        response.headers.setdefault("x-gw-request-id", REQUESTS[index])
        return response

    env.service.transport = HttpVideoJobsTransport(
        BASE, _token, http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    )
    if history:
        open_gate(env, gates.FIRST_MODEL)
        attempt(env, gates.FIRST_MODEL)
        accept(env, gates.FIRST_MODEL)
        env.gateway.requests.clear()
    env.gateway.statuses.append(_job(model=model))
    env.media = media_response()
    if qualifying and gate:
        open_gate(env, model)
    return env


def qualify(env, model=MODEL, consent=CONSENT, prompt=gates.PROMPT):
    return env.client.post("/api/video-jobs/qualify", json={"model": model, "prompt": prompt, "consent": consent})


PILOT_RELEASE = "b" * 64
AUTHORIZATION = "d" * 64
START = "/api/video-jobs/qualification/start"
OPEN = {"release": PILOT_RELEASE, "open": True}
PILOT_ORDER = (MODEL, *OTHERS)


def approved_window(*, claim="roles", **changes):
    selector = {
        "roles": "admin",
        "groups": "11111111-2222-4333-8444-555555555555",
        "subject": hashlib.sha256(
            f"ai4ia.video-subject/v1\n{PILOT_RELEASE}\n{TENANT}\n{OIDS['owner-a']}".encode()
        ).hexdigest(),
    }[claim]
    return json.dumps({
        "version": 2, "release": PILOT_RELEASE, "authorization": AUTHORIZATION,
        "principal": gates.principal_digest(PILOT_RELEASE, TENANT, OIDS["owner-a"]),
        "startsAt": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"), "expiresAt": CUTOFF.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "domains": {
            name: {"default": {}, "mappings": [{"claim": claim, "value": selector, "allow": allowed}]}
            for name, allowed in (("models", ["video"]), ("videoModels", ALL_IDS))
        }, **changes,
    })


def browser_env(**changes):
    from ai4ia_api.video_jobs.issuance import parse_video_prices

    env = _media_env(gate=False, grants=ALL_IDS, **{
        "release": PILOT_RELEASE, "apps_video_qualification_window": approved_window(),
        "admin_subjects": OIDS["owner-a"], "base_policy": {"version": 1},
        "usage_metering_enabled": True, **changes,
    })
    env.service.prices = parse_video_prices(json.dumps({"schemaVersion": 1, "models": [
        {"id": model, "price": {"usd": 0.12, "priceId": "fixture", "validFrom": NOW.isoformat(),
                                 "validUntil": (CUTOFF + timedelta(minutes=1)).isoformat()}}
        for model in ALL_IDS
    ]}).encode())
    return env


def pilot_submit(env, model=MODEL, **changes):
    return env.client.post("/api/video-jobs/qualify", json={
        "model": model, "prompt": gates.PROMPT, "consent": CONSENT, "release": PILOT_RELEASE, **changes,
    })


def confirm(env, job, **changes):
    return env.client.post(f"/api/video-jobs/{job['handle']}/accept-playback", json={
        "release": PILOT_RELEASE, "played": True, "sha256": hashlib.sha256(FRAME).hexdigest(),
        "requestIds": job["requestIds"], **changes,
    })


@pytest.mark.parametrize("claim", ["roles", "groups", "subject"])
def test_five_manual_admin_choices_use_one_window_and_require_private_receipts(claim):
    window = approved_window(claim=claim)
    env = browser_env(apps_video_qualification_window=window)
    try:
        if claim == "groups":
            env.user = pilot(roles=[], groups=["11111111-2222-4333-8444-555555555555"])
        if claim == "subject":
            with pytest.raises(ValueError):
                parse_policy_config(json.dumps({"domains": json.loads(window)["domains"]}))
            env.user = pilot().model_copy(update={
                "claims": {}, "policy_claims": verified_policy_claims({"exp": env.user.policy_claims.expires_at}),
            })
        control = env.get("/capability").json()
        assert control["qualificationPilot"]["phase"] == "start"
        assert not control["submitAvailable"] and not env.gateway.requests and not blob(env)._data
        assert env.submit().status_code == 403
        assert pilot_submit(env).status_code == 403
        assert env.client.post(START, json=OPEN).status_code == 204
        assert env.client.post(START, json=OPEN).status_code == 409
        for index, model in enumerate(PILOT_ORDER):
            capability = env.get("/capability").json()
            assert capability["qualificationModel"] == model and not capability["submitAvailable"]
            step = capability["qualificationPilot"]
            assert step["phase"] == "submit" and step["prompt"] == gates.PROMPT and step["model"] == model
            assert step["step"] == index + 1 and step["total"] == 5
            assert ledger(env) == expected_ledger(PILOT_ORDER[:index])
            assert len(env.gateway.requests) == 3 * index
            assert qualify(env, model).status_code == 403
            assert pilot_submit(env, model, release="a" * 64).status_code == 403
            assert pilot_submit(env, model, durationSeconds=5).status_code == 422
            assert pilot_submit(env, model, consent={**CONSENT, "nonSensitiveText": False}).status_code == 400
            env.media = media_response()
            env.gateway.statuses = [_job(model=model)]
            result = pilot_submit(env, model)
            assert result.status_code == 202, result.text
            assert json.loads(env.gateway.requests[-1].content) == {
                "model": model, "prompt": gates.PROMPT, **EXPECTED_BODIES[model],
            }
            assert pilot_submit(env, model).status_code == 409
            review = env.get("/capability").json()["qualificationPilot"]
            assert review["phase"] == "review" and review["job"]["handle"] == result.json()["handle"]
            path = "/" + result.json()["handle"]
            env.clock.advance(5)
            job = env.get(path).json()
            assert job["clipAvailable"] and env.get(path + "/content").content == FRAME
            assert confirm(env, job, sha256="a" * 64).status_code == 409
            assert confirm(env, job, played=False).status_code == 422
            assert confirm(env, job, requestIds={**job["requestIds"], "submit": REQUESTS[2]}).status_code == 409
            rows = env.app.state.usage._repo._by_user[env.user.internal_user_id]
            assert len(rows) == index + 1
            entry = rows.pop()
            assert confirm(env, job).status_code == 409
            rows.append(entry)
            assert gate_state(env, model)["state"] == "consumed"
            assert confirm(env, job).status_code == 204
            assert confirm(env, job).status_code == 409
            accepted = gate_state(env, model)
            assert accepted["state"] == "accepted"
            assert gates.parse_gate(json.dumps(accepted).encode(), model).windowEndsAt == CUTOFF
            assert len(env.gateway.requests) == 3 * (index + 1)
        assert env.get("/capability").json()["qualificationPilot"]["phase"] == "complete"
        assert env.gateway.calls("POST") == 5 and ledger(env) == expected_ledger(ALL_IDS)
        assert all(not any(h.startswith("x-gw-") or h == "traceparent" for h in r.headers)
                   for r in env.gateway.requests)
        assert not contract.QUALIFIED_MODELS
    finally:
        env.close()


@pytest.mark.parametrize("change", [
    "tenant", "oid", "issuer", "owner", "incomplete", "admin", "models", "videoModels", "zones", "spend", "actor",
])
def test_subject_qualification_still_requires_current_identity_admin_and_policy(change):
    env = browser_env(apps_video_qualification_window=approved_window(claim="subject"))
    try:
        env.user = pilot(roles=[])
        assert env.get("/capability").json()["qualificationPilot"]["phase"] == "start"
        if change == "issuer":
            issuer = "https://other.example.invalid"
            env.user = env.user.model_copy(update={"issuer": issuer, "internal_user_id": internal_user_id(
                provider="entra", issuer=issuer, tenant_id=TENANT, subject=env.user.subject,
            )})
        elif change in {"tenant", "oid", "owner"}:
            env.user = env.user.model_copy(update={
                "tenant": {"tid": OIDS["owner-b"]}, "oid": {"oid": OIDS["owner-b"]},
                "owner": {"internal_user_id": "other"},
            }[change])
        elif change == "incomplete":
            env.user = pilot(roles=[], hasgroups=True)
        elif change == "admin":
            env.user = pilot()  # A general admin role cannot replace the selected admin subject.
            env.service.settings.admin_subjects = OIDS["owner-b"]
        else:
            policy = {
                "models": {"domains": {"models": {"default": {"allow": []}}}},
                "videoModels": policy_for(MODEL),  # Still requires its own role.
                "zones": {"domains": {"zones": {"default": {"allow": ["us"]}}}},
                "spend": {"spend": {"default": {"disabled": True}}},
                "actor": {"canaryActor": {"tenantId": TENANT, "subject": env.user.subject}},
            }[change]
            env.service.settings.group_policy_json = json.dumps(policy)
        assert env.get("/capability").json().get("qualificationPilot") is None
        assert env.client.post(START, json=OPEN).status_code in (403, 503)
        assert not blob(env)._data and not env.gateway.requests
    finally:
        env.close()


@pytest.mark.parametrize("change", ["other_subject", "release", "mixed", "extra", "missing"])
def test_subject_window_rejects_mismatched_or_incomplete_signed_evidence(change):
    window = json.loads(approved_window(claim="subject"))
    if change == "release":
        window["release"] = "c" * 64
        window["principal"] = gates.principal_digest(window["release"], TENANT, OIDS["owner-a"])
    elif change == "other_subject":
        for domain in window["domains"].values():
            domain["mappings"][0]["value"] = hashlib.sha256(
                f"ai4ia.video-subject/v1\n{PILOT_RELEASE}\n{TENANT}\n{OIDS['owner-b']}".encode()
            ).hexdigest()
    elif change == "mixed":
        window["domains"]["models"] = json.loads(approved_window())["domains"]["models"]
    elif change == "extra":
        window["domains"]["videoModels"]["mappings"][0]["allow"].append("unissued")
    else:
        del window["domains"]["videoModels"]["mappings"][0]["value"]
    with pytest.raises(RuntimeError, match="video qualification|Video qualification"):
        browser_env(release=window["release"], apps_video_qualification_window=json.dumps(window))


@pytest.mark.parametrize("case", ["wrong_pilot", "no_claim", "deny", "not_started", "expired", "no_window",
                                  "model_denied", "unavailable_price", "admin_disabled"])
def test_browser_qualification_does_not_grant_itself_access(case):
    policy = {"version": 1}
    if case == "deny":
        policy = {"domains": {"videoModels": {"default": {"deny": [MODEL]}}}}
    if case == "model_denied":
        policy = {"domains": {"models": {"default": {"allow": []}}}}
    env = browser_env(base_policy=policy, apps_video_qualification_window=None if case == "no_window" else approved_window())
    try:
        if case == "wrong_pilot":
            env.user = pilot().model_copy(update={"oid": OIDS["owner-b"]})
        elif case == "no_claim":
            env.user = pilot(roles=[])
        elif case == "admin_disabled":
            env.service.settings.admin_api_secret = "synthetic-only"
        elif case == "expired":
            env.clock.advance(1800)
        elif case == "not_started":
            env.clock.advance(-1)
        elif case == "unavailable_price":
            env.service.prices = {}
        assert env.get("/capability").json().get("qualificationPilot") is None
        assert env.client.post(START, json=OPEN).status_code in (403, 404)
        assert not blob(env)._data and not env.gateway.requests
    finally:
        env.close()


def test_turbo_only_window_never_offers_or_opens_a_second_gate():
    window = json.loads(approved_window(claim="subject"))
    window["domains"]["videoModels"]["mappings"][0]["allow"] = [MODEL]
    with pytest.raises(RuntimeError, match="Video qualification"):
        browser_env(apps_video_qualification_window=json.dumps(window))
    env = browser_env(models=MODEL, apps_video_qualification_window=json.dumps(window))
    try:
        assert env.client.post(START, json=OPEN).status_code == 204
        pilot = env.get("/capability").json()["qualificationPilot"]
        assert (pilot["model"], pilot["step"], pilot["total"], pilot["phase"]) == (MODEL, 1, 5, "submit")
        for model in OTHERS:
            assert pilot_submit(env, model).status_code == 403
        assert not ledger(env) and not env.gateway.requests
        path = "/" + pilot_submit(env).json()["handle"]
        env.clock.advance(5)
        job = env.get(path).json()
        assert env.get(path + "/content").content == FRAME
        assert confirm(env, job).status_code == 204
        assert gate_state(env, MODEL)["state"] == "accepted"
        assert "qualificationPilot" not in env.get("/capability").json()
        for model in OTHERS:
            assert asyncio.run(env.service.store.read_gate(model)) is None
            assert pilot_submit(env, model).status_code == 403
        assert env.client.post(START, json=OPEN).status_code == 409
        assert ledger(env) == expected_ledger([MODEL]) and len(env.gateway.requests) == 3
    finally:
        env.close()


def test_signed_authorization_is_not_a_new_budget_per_deployment(monkeypatch):
    env = browser_env()
    replica = browser_env()
    other_release = "c" * 64
    replacement = browser_env(release=other_release, apps_video_qualification_window=approved_window(
        release=other_release, principal=gates.principal_digest(other_release, TENANT, OIDS["owner-a"]),
    ))
    fresh_release = "f" * 64
    fresh = browser_env(release=fresh_release, apps_video_qualification_window=approved_window(
        authorization="e" * 64, release=fresh_release,
        principal=gates.principal_digest(fresh_release, TENANT, OIDS["owner-a"]),
    ))
    try:
        shared = blob(env)
        for worker in (replica, replacement, fresh):
            worker.service.store._blob = shared
        legacy = {gates.GATE_PREFIX + "window.json": b"spent",
                  gates.gate_path(MODEL): b"spent", PAID_LEDGER_PREFIX + "total-1.json": b"spent"}
        shared._data.update(legacy)

        def guard(method):
            async def checked(path, *args, **kwargs):
                assert not path.startswith((gates.GATE_PREFIX, PAID_LEDGER_PREFIX))
                return await method(path, *args, **kwargs)
            return checked

        for method in ("get", "get_versioned", "write_if_current", "create"):
            monkeypatch.setattr(shared, method, guard(getattr(shared, method)))
        assert env.client.post(START, json=OPEN).status_code == 204
        assert replica.client.post(START, json=OPEN).status_code == 409
        submitted = pilot_submit(replica)
        assert submitted.status_code == 202
        assert pilot_submit(env).status_code == 409 and not env.gateway.requests
        prefix = f"_ai4ia-control/video-jobs/qualification/v2/{AUTHORIZATION}/"
        assert {path.removeprefix(prefix) for path in shared._data if path.startswith(prefix)} == {
            "window.json", f"{MODEL}.json", f"paid/model-{MODEL}.json", "paid/total-1.json",
        }
        spent = dict(shared._data)
        assert replacement.client.post(START, json={**OPEN, "release": other_release}).status_code == 409
        assert pilot_submit(replacement, release=other_release).status_code == 403
        assert not replacement.gateway.requests and shared._data == spent
        assert asyncio.run(replacement.service.allowance.claimed_total()) == 1
        assert asyncio.run(fresh.service.allowance.claimed_total()) == 0
        assert asyncio.run(fresh.service.store.window_marker()) is None
        # A new approval cannot displace an active job or read another release's result.
        start_fresh = {**OPEN, "release": fresh_release}
        assert fresh.client.post(START, json=start_fresh).status_code == 409
        path = "/" + submitted.json()["handle"]
        replica.clock.advance(5)
        assert replica.get(path).json()["status"] == "succeeded"
        assert fresh.get(path).status_code == 404
        assert fresh.client.post(START, json=start_fresh).status_code == 204
        assert not fresh.gateway.requests
        assert replacement.client.post(START, json={**OPEN, "release": other_release}).status_code == 409
        assert {k: v for k, v in shared._data.items() if k.startswith(prefix)} == {
            k: v for k, v in spent.items() if k.startswith(prefix)
        }
        assert {key: shared._data[key] for key in legacy} == legacy
    finally:
        fresh.close()
        replacement.close()
        replica.close()
        env.close()


def test_signed_service_refuses_unscoped_control_storage():
    env = browser_env()
    try:
        with pytest.raises(RuntimeError, match="Video control storage"):
            env.service.build(env.service.settings, env.service.transport, VideoJobStore(blob(env)))
        assert not blob(env)._data and not env.gateway.requests
    finally:
        env.close()


@pytest.mark.parametrize("bad", [None, "A" * 64, "1" * 63, "../foo", 1])
def test_signed_window_refuses_invalid_or_legacy_authorization(bad):
    window = json.loads(approved_window())
    if bad is None:
        del window["authorization"]
        window["version"] = 1
    else:
        window["authorization"] = bad
    with pytest.raises(RuntimeError, match="video qualification"):
        browser_env(apps_video_qualification_window=json.dumps(window))


@pytest.mark.parametrize("phase", ["start", "accept", "next"])
def test_lost_gate_write_cannot_be_replayed_or_extend_the_window(phase):
    env = browser_env()
    try:
        owner_store = blob(env)
        original = owner_store.write_if_current
        writes = []
        window = env.service.settings.video_qualification
        marker = window.control_prefix + "window.json"

        async def lose_ack(path, data, *, etag):
            saved = await original(path, data, etag=etag)
            if path.startswith(window.control_prefix):
                writes.append(path)
            if saved and (
                phase == "start" and path == marker
                or phase == "accept" and path == gates.gate_path(MODEL, window) and json.loads(data)["state"] == "accepted"
                or phase == "next" and path == gates.gate_path(OTHERS[0], window)
            ):
                raise OSError("synthetic acknowledgement lost")
            return saved

        owner_store.write_if_current = lose_ack
        if phase == "start":
            assert env.client.post(START, json=OPEN).status_code == 503
            assert env.client.post(START, json=OPEN).status_code == 409
            assert writes == [marker] and not env.gateway.requests
        else:
            assert env.client.post(START, json=OPEN).status_code == 204
            job = pilot_submit(env).json()
            env.clock.advance(5)
            done = env.get("/" + job["handle"]).json()
            assert confirm(env, done).status_code == 503
            before = list(writes)
            assert confirm(env, done).status_code == 409
            assert writes == before and env.gateway.calls("POST") == 1
            current = env.get("/capability").json()
            assert current["qualificationModel"] == (OTHERS[0] if phase == "next" else None)
            env.clock.advance(1795)
            assert env.get("/capability").json().get("qualificationPilot") is None
            assert pilot_submit(env, OTHERS[0]).status_code == 403
            assert env.gateway.calls("POST") == 1
    finally:
        env.close()


@pytest.mark.parametrize("claim", ["roles", "subject"])
@pytest.mark.parametrize("change", ["expiry", "authorization", "pilot", "gate", "transient", "unchanged"])
def test_approved_pilot_does_not_retry_or_send_after_revocation(claim, change):
    env = browser_env(apps_video_qualification_window=approved_window(claim=claim),
                      user=pilot(roles=[]) if claim == "subject" else pilot())
    try:
        if change == "expiry":
            env.clock.advance(1790)
        assert env.client.post(START, json=OPEN).status_code == 204
        job = pilot_submit(env).json()
        path = "/" + job["handle"]
        env.clock.advance(5)

        async def before_status():
            if change == "expiry":
                env.clock.advance(5)
            if change == "authorization":
                env.service.settings.group_policy_json = json.dumps({"domains": {"models": {"default": {}}}})
            if change == "pilot":
                env.service.settings.apps_video_jobs_pilot_principals = None
            if change == "gate":
                await blob(env).delete(gates.gate_path(MODEL, env.service.settings.video_qualification))
            return TOKEN

        env.service.transport._token_provider = before_status
        if change == "transient":
            env.gateway.statuses = [httpx.Response(503)]
        result = env.get(path)
        if change in {"authorization", "pilot"}:
            assert result.status_code == 403
        else:
            assert result.json()["status"] == ("succeeded" if change == "unchanged" else "unknown")
        count = {"unchanged": 3, "transient": 2}.get(change, 1)
        assert len(env.gateway.requests) == count
        env.clock.advance(10)
        env.get(path)
        assert len(env.gateway.requests) == count
    finally:
        env.close()


@pytest.mark.parametrize("code", [
    "unexpected_query_parameter", "unsupported_framing", "length_required", "length_mismatch",
    "invalid_idempotency_key", "invalid_json_body", "invalid_video_profile", "unsupported_video_headers",
])
def test_signed_submit_refusal_preserves_the_consumed_attempt_and_receipt(code, caplog, monkeypatch):
    env = browser_env()
    try:
        logger = logging.getLogger("ai4ia_api.video_jobs.service")
        monkeypatch.setattr(logger, "handlers", [caplog.handler])
        caplog.set_level(logging.INFO, logger.name)
        assert env.client.post(START, json=OPEN).status_code == 204
        raw = json.dumps({"error": {"code": code}}).encode()
        env.gateway.submit = lambda _: httpx.Response(400, headers={
            "Content-Type": "application/json; charset=utf-8", "x-gw-error": code, "x-other": "private-value",
        }, content=raw.ljust(contract.MAX_ERROR_JSON_BYTES))
        result = pilot_submit(env)
        assert result.status_code == 202
        job = result.json()
        assert job["status"] == "failed" and job["failure"] == "rejected"
        assert job["gatewayErrorCode"] == code
        assert job["requestIds"] == {"submit": REQUESTS[0], "status": None, "content": None}
        assert not job["costKnown"] and not job["clipAvailable"] and job["nextPollSeconds"] == 0
        assert env.get("/capability").json()["qualificationPilot"]["job"] == job
        assert env.get("/" + job["handle"]).json() == job
        assert pilot_submit(env).status_code == 409
        assert gate_state(env, MODEL)["state"] == "consumed" and ledger(env) == expected_ledger([MODEL])
        assert [r.method for r in env.gateway.requests] == ["POST"]
        [usage] = env.app.state.usage._repo._by_user[env.user.internal_user_id]
        assert usage.calls == 1 and usage.status == "error" and not usage.costKnown
        assert f"kind=rejected status=400 gatewayErrorCode={code}" in caplog.text
        assert all(value not in caplog.text for value in (REQUESTS[0], TOKEN, gates.PROMPT, "private-value"))
        assert "private-value" not in result.text
    finally:
        env.close()


@pytest.mark.parametrize("case", [
    "ordinary", "unsigned", "wrong_status", "proof_only", "other_code", "wrong_header", "duplicate_header",
    "duplicate_code", "extra_field", "wrong_type", "bad_id", "oversized", "link",
])
def test_other_submit_refusals_stay_generic(case, caplog, monkeypatch):
    env = _media_env(qualifying=case == "unsigned") if case in {"ordinary", "unsigned"} else browser_env()
    try:
        logger = logging.getLogger("ai4ia_api.video_jobs.service")
        monkeypatch.setattr(logger, "handlers", [caplog.handler])
        caplog.set_level(logging.INFO, logger.name)
        code = {"proof_only": "state_proof_body_required", "other_code": "private_value"}.get(
            case, "unsupported_video_headers",
        )
        raw = json.dumps({"error": {"code": code}}).encode()
        if case == "duplicate_code":
            raw = b'{"error":{"code":"private_value","code":"unsupported_video_headers"}}'
        if case == "extra_field":
            raw = json.dumps({"error": {"code": code, "message": "private_value"}}).encode()
        if case == "oversized":
            raw = raw.ljust(contract.MAX_ERROR_JSON_BYTES + 1)
        headers = [
            ("Content-Type", "text/plain" if case == "wrong_type" else "application/json"),
            ("x-gw-error", "private_value" if case == "wrong_header" else code),
            ("x-gw-request-id", "private_value" if case == "bad_id" else REQUESTS[0]),
        ]
        if case == "duplicate_header":
            headers.append(("x-gw-error", code))
        if case == "link":
            headers.append(("Link", "private_value"))
        env.gateway.submit = lambda _: httpx.Response(422 if case == "wrong_status" else 400,
                                                      headers=headers, content=raw)
        if case == "ordinary":
            result = env.submit(model=MODEL)
        elif case == "unsigned":
            result = qualify(env)
        else:
            assert env.client.post(START, json=OPEN).status_code == 204
            result = pilot_submit(env)
        job = result.json()
        assert job["status"] == "failed" and job["failure"] == "rejected"
        assert "kind=rejected status=" in caplog.text
        assert all(value not in result.text + caplog.text for value in ("gatewayErrorCode", code, "private_value"))
        assert len(env.gateway.requests) == 1 and ledger(env) == expected_ledger([MODEL])
    finally:
        env.close()


@pytest.mark.parametrize("case", ["verified_error", "wrong_header", "wrong_status", "extra_field", "oversized", "link"])
def test_unverified_status_after_progress_holds_the_attempt_without_content_or_retry(case):
    env = browser_env()
    try:
        assert env.client.post(START, json=OPEN).status_code == 204
        path = "/" + pilot_submit(env).json()["handle"]
        reason = "video_content_unverified"
        payload = {"error": {"code": reason}}
        if case == "extra_field":
            payload["error"]["detail"] = "private"
        raw = json.dumps(payload).encode()
        if case == "oversized":
            raw += b" " * contract.MAX_ERROR_JSON_BYTES
        env.gateway.statuses = [
            _job("in_progress", model=MODEL),
            httpx.Response(503 if case == "wrong_status" else 502, content=raw, headers={
                "Content-Type": "application/json", "x-gw-error": "other" if case == "wrong_header" else reason,
                "x-gw-request-id": REQUESTS[2],
                **({"Link": "<https://private.example.invalid>"} if case == "link" else {}),
            }),
        ]
        env.clock.advance(5)
        assert env.get(path).json()["status"] == "in_progress"
        for _ in range(2):
            env.clock.advance(5)
            job = env.get(path).json()
            assert (job["status"], job["failure"]) == (
                ("content_held", reason) if case == "verified_error" else ("unknown", "unknown_status")
            )
            assert job["requestIds"] == {"submit": REQUESTS[0], "status": REQUESTS[2], "content": None}
            assert not job["clipAvailable"] and not job["costKnown"] and job["nextPollSeconds"] == 0
            assert "private" not in json.dumps(job)
        assert env.get(path + "/content").status_code == 409
        assert pilot_submit(env).status_code == 409
        assert gate_state(env, MODEL)["state"] == "consumed" and ledger(env) == expected_ledger([MODEL])
        assert [r.method for r in env.gateway.requests] == ["POST", "GET", "GET"]
    finally:
        env.close()


@pytest.mark.parametrize("change", ["role", "mixed", "allow", "duplicate", "models", "principal", "release", "long"])
def test_ambiguous_or_widened_pilot_approval_is_rejected_without_showing_the_selector(change):
    approval = json.loads(approved_window())
    domain = approval["domains"]["videoModels"]
    if change == "role":
        domain["mappings"][0]["value"] = "*"
    if change == "mixed":
        domain["mappings"][0]["value"] = "sensitive-role"
    if change == "allow":
        domain["default"]["allow"] = list(ALL_IDS)
    if change == "duplicate":
        domain["mappings"].append(domain["mappings"][0])
    if change == "models":
        domain["mappings"][0]["allow"].pop()
    if change in {"principal", "release"}:
        approval[change] = "8" * 64
    if change == "long":
        approval["expiresAt"] = (CUTOFF + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with pytest.raises(RuntimeError, match="video qualification|Video qualification") as error:
        browser_env(apps_video_qualification_window=json.dumps(approval))
    assert "sensitive-role" not in str(error.value)


@pytest.mark.parametrize("model", ALL_IDS)
def test_one_admin_owner_attempt_per_model_with_private_playback_after_handoff(model, caplog):
    env = _media_env(model)
    try:
        prior = [] if model == gates.FIRST_MODEL else [gates.FIRST_MODEL]
        assert ledger(env) == expected_ledger(prior)
        capability = env.get("/capability").json()
        assert capability["qualificationModel"] == model
        assert capability["qualificationExpiresAt"] == (env.clock() + timedelta(seconds=600)).isoformat()
        assert capability["mode"] == "paid" and capability["readAvailable"] and capability["callerMaySubmit"]
        assert capability["reason"] == "policy_held"
        assert not capability["submitAvailable"] and not any(r["submissionAllowed"] for r in capability["profiles"])
        assert {r["status"] for r in capability["profiles"]} == {"held"}
        assert env.submit(model=model).status_code == 403
        assert qualify(env, model, {**CONSENT, "externalProcessing": False}).status_code == 400
        for prompt in (PROMPT, gates.PROMPT[:-1], gates.PROMPT + " ", gates.PROMPT.lower()):
            assert qualify(env, model, prompt=prompt).json()["detail"]["code"] == "invalid_prompt"
        for override in ({"durationSeconds": 8}, {"aspectRatio": "9:16"}):
            response = env.client.post("/api/video-jobs/qualify", json={
                "model": model, "prompt": gates.PROMPT, "consent": CONSENT, **override,
            })
            assert response.status_code == 422 and response.json()["detail"]["code"] == "invalid_settings"
        assert not env.gateway.requests and gate_state(env, model)["state"] == "open"
        assert ledger(env) == expected_ledger(prior)
        accepted = qualify(env, model)
        assert accepted.status_code == 202 and accepted.json()["qualification"]
        assert set(accepted.json()) >= {"handle", "model", "status", "requestIds", "clipAvailable", "estimate"}
        assert gate_state(env, model)["state"] == "consumed"
        assert gate_state(env, model)["handle"] == accepted.json()["handle"]
        assert ledger(env) == expected_ledger([*prior, model])
        path = "/" + accepted.json()["handle"]
        assert qualify(env, model).json()["detail"]["code"] == "qualification_busy"
        assert env.get("/capability").json()["qualificationModel"] is None
        assert env.get("/capability").json()["qualificationExpiresAt"] is None
        assert env.get(path + "/content").status_code == 409
        env.clock.advance(5)
        original = env.service
        env.app.state.video_jobs = replace(original, store=VideoJobStore(original.store._blob))
        done = env.get(path).json()
        assert done["status"] == "succeeded" and done["clipAvailable"]
        assert done["requestIds"] == dict(zip(("submit", "status", "content"), REQUESTS, strict=True))
        env.app.state.video_jobs = original
        for action, kind in (("content", "inline"), ("download", "attachment")):
            response = env.get(f"{path}/{action}")
            assert response.status_code == 200 and response.content == FRAME
            assert response.headers["Content-Length"] == str(len(FRAME))
            assert response.headers["Content-Type"] == "video/mp4"
            assert response.headers["Content-Disposition"].startswith(kind)
            assert response.headers["Cache-Control"] == "private, no-store"
            assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert [r.method for r in env.gateway.requests] == ["POST", "GET", "GET"]
        assert json.loads(env.gateway.requests[0].content)["prompt"] == gates.PROMPT
        gate_text = blob(env)._data[gates.gate_path(model)].decode()
        for private in (gates.PROMPT, GATEWAY_ID, env.user.internal_user_id, OIDS["owner-a"], BASE, TOKEN):
            assert private not in json.dumps(done) and private not in caplog.text
        for private in (env.user.internal_user_id, OIDS["owner-a"], TENANT):
            assert private not in gate_text
        env.user = pilot(roles=[])
        assert env.get(path).status_code == 404 and env.get(path + "/download").status_code == 404
        assert env.get("").json() == {"jobs": []}
        env.user = pilot()
        store = original.store._blob
        store._data[f"{env.user.internal_user_id}/video-jobs{path}.mp4"] = FRAME[:-1]
        assert env.get(path + "/content").status_code == 409
        # Digest-consistent but structurally invalid bytes are still never served.
        malformed, record_path = FRAME.replace(b"vide", b"abcd"), f"{env.user.internal_user_id}/video-jobs{path}.json"
        store._data[f"{env.user.internal_user_id}/video-jobs{path}.mp4"] = malformed
        stored = json.loads(store._data[record_path])
        store._data[record_path] = json.dumps({**stored, "clipDigest": hashlib.sha256(malformed).hexdigest()}).encode()
        assert env.get(path + "/content").status_code == 409
        env.clock.advance(contract.JOB_LIFETIME_SECONDS)
        assert env.get(path + "/content").status_code == 410
    finally:
        env.close()


@pytest.mark.parametrize("failure", ["502", "truncated", "invalid", "request_id", "lost_storage_ack", "expired"])
def test_terminal_media_failure_never_replays_or_serves(failure):
    env = _media_env()
    try:
        reason = "content_held"
        if failure == "502":
            reason = "video_content_unverified"
            env.media = media_response(
                json.dumps({"error": {"code": reason}}).encode(), code=502,
                **{"Content-Type": "application/json", "x-gw-error": reason},
            )
        elif failure == "truncated":
            env.media = media_response(FRAME[:-1], **{"Content-Length": str(len(FRAME))})
        elif failure == "invalid":
            env.media = media_response(FRAME.replace(b"vide", b"abcd"))
        elif failure == "request_id":
            reason = "missing_request_id"
            env.media.headers["x-gw-request-id"] = "https://not-a-request.invalid"
        elif failure == "expired":
            env.on_content = lambda: env.clock.advance(contract.JOB_LIFETIME_SECONDS)
        else:
            reason = "storage_unverified"
            blob = env.service.store._blob
            create = blob.create

            async def lost(path, *args):
                result = await create(path, *args)
                if path.endswith(".mp4"):
                    raise TimeoutError
                return result

            blob.create = lost
        path = "/" + qualify(env).json()["handle"]
        env.clock.advance(5)
        for _ in range(2):
            response = env.get(path)
            if failure == "expired":
                assert response.status_code == 410
            else:
                assert response.json()["status"] == "content_held" and not response.json()["clipAvailable"]
                assert response.json()["failure"] == reason and "https:" not in response.text
            assert env.get(path + "/content").status_code in {409, 410}
        assert len(env.gateway.requests) == 3 and qualify(env).status_code == 409
    finally:
        env.close()


def test_unqualified_pilot_cannot_use_admin_method_or_another_models_permit(monkeypatch):
    for permit in (ALL_IDS[-1], MODEL):
        monkeypatch.setattr(contract, "QUALIFIED_MODELS", frozenset({permit}))
        env = _media_env(qualifying=False)
        try:
            assert qualify(env).status_code == 403
            path = "/" + env.submit(model=MODEL).json()["handle"]
            env.clock.advance(5)
            result = env.get(path).json()
            assert result["clipAvailable"] is (permit == MODEL) and "requestIds" not in result
            assert len(env.gateway.requests) == (3 if permit == MODEL else 2)
            assert env.get(path + "/download").status_code == (200 if permit == MODEL else 409)
            monkeypatch.setattr(contract, "QUALIFIED_MODELS", frozenset())
            assert env.get(path + "/download").status_code == 409
        finally:
            env.close()


@pytest.mark.parametrize("features", ["", "video-create,video-status,video-content", "video-status"])
def test_media_tags_are_per_operation_and_use_only_the_authenticated_app_record(monkeypatch, features):
    monkeypatch.setattr(contract, "QUALIFIED_MODELS", frozenset({MODEL}))
    env = _media_env(qualifying=False, features=features)
    try:
        injected = {"x-gw-session": f"vid.{GATEWAY_ID}", "x-gw-end-user": "untrusted", "x-gw-feature": "other",
                    "traceparent": "00-" + "1" * 32 + "-" + "2" * 16 + "-01"}
        handle = env.submit(model=MODEL, headers=injected).json()["handle"]
        env.clock.advance(5)
        assert env.get(f"/{handle}").json()["clipAvailable"]
        assert env.get(f"/{handle}/content").content == FRAME
        assert len(env.gateway.requests) == 3
        pseudo = hashlib.sha256(f"ai4ia:user:{env.user.internal_user_id}".encode()).hexdigest()[:24]
        for request, feature in zip(env.gateway.requests, ("video-create", "video-status", "video-content"), strict=True):
            if feature in features.split(","):
                assert request.headers["x-gw-session"] == f"vid.{handle}" and handle != GATEWAY_ID
                assert request.headers["x-gw-end-user"] == pseudo
                assert request.headers["x-gw-feature"] == feature
                assert re.fullmatch(r"00-[0-9a-f]{32}-[0-9a-f]{16}-0[01]", request.headers["traceparent"])
            else:
                assert not set(injected).intersection(request.headers)
            assert all(request.headers.get(k) != v for k, v in injected.items())
        stored, _ = asyncio.run(env.service.store.read(env.user.internal_user_id, handle))
        assert [stored.submitRequestId, stored.statusRequestId, stored.contentRequestId] == REQUESTS
    finally:
        env.close()


@pytest.mark.parametrize("features", ["video", "video-create,video-create", "video-create,", "*"])
def test_unknown_or_ambiguous_media_feature_refuses_at_startup(features):
    with pytest.raises(RuntimeError, match="APPS_MEDIA_ATTRIBUTION_FEATURES"):
        _apps_settings(apps_media_attribution_features=features).validate_runtime()


def test_qualification_requires_admin_even_with_exact_claim_grant():
    env = _media_env()
    try:
        config = policy_for(MODEL)
        config["domains"]["videoModels"]["mappings"][0]["value"] = "pilot"
        env.service.settings.group_policy_json = json.dumps(config)
        env.user = pilot(roles=["pilot"])
        assert env.get("/capability").json()["qualificationModel"] is None
        assert qualify(env).status_code == 403 and not env.gateway.requests
    finally:
        env.close()


@pytest.mark.parametrize("problem", [
    "missing", "expired", "too_long", "before_issue", "wrong_release", "wrong_identity", "revoked", "malformed",
    "wrong_model", "unverified", "release_changed", "no_window", "window_too_long", "outlives_window",
])
def test_gate_refusals_fail_closed_before_any_claim_or_egress(problem):
    env = _media_env(gate=False)
    try:
        if problem == "expired":
            open_gate(env, lifetime=600)
            env.clock.advance(600)
        elif problem == "too_long":
            open_gate(env, lifetime=1801)
        elif problem == "before_issue":
            open_gate(env, issued=1)
        elif problem == "no_window":
            raw = json.loads(gate_bytes(env, MODEL))
            del raw["windowEndsAt"]
            assert asyncio.run(blob(env).create(gates.gate_path(MODEL), json.dumps(raw).encode()))
        elif problem == "window_too_long":
            open_gate(env, window=env.clock() + gates.MAX_WINDOW + timedelta(seconds=1))
        elif problem == "outlives_window":
            open_gate(env, lifetime=600, window=env.clock() + timedelta(seconds=599))
        elif problem == "wrong_release":
            open_gate(env, release="synthetic-release-2")
        elif problem == "wrong_identity":
            open_gate(env, oid=OIDS["owner-b"])
        elif problem == "revoked":
            open_gate(env, state="revoked")
        elif problem == "malformed":
            open_gate(env, note="extra")
        elif problem == "wrong_model":
            asyncio.run(blob(env).create(gates.gate_path(MODEL), gate_bytes(env, OTHERS[0])))
        elif problem == "unverified":
            open_gate(env)
            env.user = pilot(roles=[])
        elif problem == "release_changed":
            open_gate(env)
            env.service.settings.apps_video_qualification_release = "synthetic-release-2"
        before = dict(blob(env)._data)
        capability = env.get("/capability").json()
        assert capability["qualificationModel"] is None and capability["qualificationExpiresAt"] is None
        assert qualify(env).status_code == 403
        assert not env.gateway.requests and not ledger(env) and blob(env)._data == before
    finally:
        env.close()


@pytest.mark.parametrize("lifetime,advance,issued,window", [
    (1800, 1799, 0, None), (600, 60, 60, None), (600, 599, 0, 600), (600, 0, 0, 1800),
])
def test_gate_boundaries_admit_one_attempt(lifetime, advance, issued, window):
    env = _media_env(gate=False)
    try:
        cutoff = CUTOFF if window is None else env.clock() + timedelta(seconds=window)
        open_gate(env, lifetime=lifetime, issued=issued, window=cutoff)
        env.clock.advance(advance)
        assert env.get("/capability").json()["qualificationModel"] == MODEL
        assert qualify(env).status_code == 202 and env.gateway.calls("POST") == 1
    finally:
        env.close()


@pytest.mark.parametrize("race", ["cas_lost", "lost_ack", "revoked_before_send", "expired_before_send",
                                  "window_moved_before_send", "policy_revoked_before_send"])
def test_gate_races_and_uncertainty_never_send_or_retry(race):
    env = _media_env(gate=False)
    try:
        open_gate(env, lifetime=60)
        store, path = blob(env), gates.gate_path(MODEL)
        write = store.write_if_current
        if race == "cas_lost":
            async def other_worker(target, data, *, etag):
                if target == path:
                    taken = gate_bytes(env, MODEL, state="consumed", lifetime=60, handle="e" * 32,
                                       consumedAt=env.clock().isoformat())
                    await write(target, taken, etag=etag)
                return await write(target, data, etag=etag)

            store.write_if_current = other_worker
        elif race == "lost_ack":
            async def lost(target, data, *, etag):
                result = await write(target, data, etag=etag)
                if target == path:
                    raise TimeoutError
                return result

            store.write_if_current = lost
        else:
            claim = env.service.allowance.claim

            async def after_claim(*args, **kwargs):
                await claim(*args, **kwargs)
                if race == "revoked_before_send":
                    revoked = {**gate_state(env, MODEL), "state": "revoked", "handle": None, "consumedAt": None}
                    await write(path, json.dumps(revoked).encode(), etag=store._versions[path])
                elif race == "expired_before_send":
                    env.clock.advance(60)
                elif race == "window_moved_before_send":
                    moved = {**gate_state(env, MODEL), "windowEndsAt": (CUTOFF - timedelta(seconds=1)).isoformat()}
                    await write(path, json.dumps(moved).encode(), etag=store._versions[path])
                else:
                    env.service.settings.group_policy_json = json.dumps(policy_for(OTHERS[0]))

            env.service.allowance.claim = after_claim
        response = qualify(env)
        if race == "cas_lost":
            assert response.json()["detail"]["code"] == "qualification_busy"
            assert gate_state(env, MODEL)["handle"] == "e" * 32 and not ledger(env)
        elif race == "lost_ack":
            assert response.status_code == 503 and "_ai4ia-control" not in response.text
            assert gate_state(env, MODEL)["state"] == "consumed" and not ledger(env)
        elif race == "policy_revoked_before_send":
            assert response.status_code in {403, 409}
        else:
            assert response.status_code == 202
            assert (response.json()["status"], response.json()["failure"]) == ("failed", "not_sent")
            assert ledger(env) == ["model-" + MODEL + ".json", "total-1.json"]
        store.write_if_current = write
        env.service.settings.group_policy_json = json.dumps(policy_for(MODEL))
        assert qualify(env).status_code == (403 if race == "revoked_before_send" else 409)
        assert env.get("/capability").json()["qualificationModel"] is None
        assert not env.gateway.requests
    finally:
        env.close()


def test_turbo_first_one_at_a_time_then_each_of_five_once():
    env = _media_env(grants=ALL_IDS, models=",".join(ALL_IDS), gate=False)
    try:
        env.gateway.statuses.clear()
        other = OTHERS[0]
        open_gate(env, other)
        assert env.get("/capability").json()["qualificationModel"] is None
        assert qualify(env, other).status_code == 403
        open_gate(env, MODEL)
        assert env.get("/capability").json()["qualificationModel"] is None
        assert qualify(env, MODEL).json()["detail"]["code"] == "qualification_busy"
        assert not env.gateway.requests and not ledger(env)
        assert gate_state(env, MODEL)["state"] == gate_state(env, other)["state"] == "open"
        overwrite_gate(env, other, gate_bytes(env, other, state="revoked"))
        # A revoked gate is unresolved history: the operator must remove it first.
        assert env.get("/capability").json()["qualificationModel"] is None
        assert qualify(env, MODEL).status_code == 403 and not ledger(env)
        del blob(env)._data[gates.gate_path(other)]
        assert env.get("/capability").json()["qualificationModel"] == MODEL
        assert qualify(env, other).status_code == 403
        first = attempt(env, MODEL)
        open_gate(env, other)
        # Delivered but not yet accepted by the operator: nothing else may start.
        assert gate_state(env, MODEL)["state"] == "consumed"
        assert qualify(env, other).json()["detail"]["code"] == "qualification_busy"
        assert env.get("/capability").json()["qualificationModel"] is None
        assert gate_state(env, MODEL)["handle"] == first
        accept(env, MODEL)
        for index, model in enumerate(OTHERS):
            if index:
                open_gate(env, model)
            assert env.get("/capability").json()["qualificationModel"] == model
            attempt(env, model)
            accept(env, model)
        assert ledger(env) == expected_ledger(ALL_IDS)
        assert env.gateway.calls("POST") == len(ALL_IDS)
        assert [json.loads(r.content)["prompt"] for r in env.gateway.requests if r.method == "POST"] == [gates.PROMPT] * 5
        assert env.submit(model=MODEL).status_code == 403
        assert all(qualify(env, model).status_code == 403 for model in ALL_IDS)
        assert env.gateway.calls("POST") == len(ALL_IDS)
    finally:
        env.close()


HISTORY = ["accepted", "consumed", "revoked", "malformed", "foreign_release", "missing_first", "failed_job",
           "missing_job", "extra_claim", "foreign_claim", "forward_gate", "revoked_after_close"]


@pytest.mark.parametrize("history", HISTORY)
def test_each_next_model_needs_accepted_delivered_history(history):
    target = OTHERS[0]
    env = _media_env(grants=ALL_IDS, models=",".join(ALL_IDS), gate=False)
    try:
        env.gateway.statuses.clear()
        open_gate(env)
        first = attempt(env, MODEL)
        if history != "consumed":
            accept(env, MODEL)
        store = blob(env)
        record_path = f"{env.user.internal_user_id}/video-jobs/{first}.json"
        if history == "revoked":
            overwrite_gate(env, MODEL, json.dumps({**gate_state(env, MODEL), "state": "revoked", "acceptedAt": None}).encode())
        elif history == "malformed":
            overwrite_gate(env, MODEL, b"{}")
        elif history == "foreign_release":
            overwrite_gate(env, MODEL, json.dumps({**gate_state(env, MODEL), "release": "synthetic-release-0"}).encode())
        elif history == "missing_first":
            del store._data[gates.gate_path(MODEL)]
        elif history == "failed_job":
            store._data[record_path] = json.dumps({**json.loads(store._data[record_path]), "status": "failed"}).encode()
        elif history == "missing_job":
            del store._data[record_path]
        elif history == "extra_claim":
            assert asyncio.run(env.service.store.claim_paid_slot("total-5", env.clock()))
        elif history == "foreign_claim":
            # Same count, different model: the ledger must name exactly the gated models.
            del store._data[f"{PAID_LEDGER_PREFIX}model-{MODEL}.json"]
            assert asyncio.run(env.service.store.claim_paid_slot(f"model-{OTHERS[1]}", env.clock()))
        elif history == "forward_gate":
            open_gate(env, OTHERS[1])
        open_gate(env, target)
        if history == "revoked_after_close":
            claim, write = env.service.allowance.claim, store.write_if_current

            async def after_claim(*args, **kwargs):
                await claim(*args, **kwargs)
                path = gates.gate_path(MODEL)
                revoked = {**gate_state(env, MODEL), "state": "revoked", "acceptedAt": None}
                await write(path, json.dumps(revoked).encode(), etag=store._versions[path])

            env.service.allowance.claim = after_claim
        env.gateway.statuses.append(_job(model=target))
        env.media = media_response()
        before, posts = ledger(env), env.gateway.calls("POST")
        offered = env.get("/capability").json()["qualificationModel"]
        response = qualify(env, target)
        if history == "accepted":
            assert offered == target and response.status_code == 202
            assert env.gateway.calls("POST") == posts + 1
            return
        assert env.gateway.calls("POST") == posts
        if history == "revoked_after_close":
            assert offered == target and response.json()["failure"] == "not_sent"
            assert ledger(env) == expected_ledger([MODEL, target])
        else:
            assert offered is None
            assert response.status_code == (409 if history in {"consumed", "forward_gate"} else 403)
            assert ledger(env) == before and gate_state(env, target)["state"] == "open"
    finally:
        env.close()


WINDOW = ["control", "extended", "outlives", "at_cutoff", "issued_before_acceptance", "anchor_moved",
          "window_rewritten", "window_moved_before_send"]


@pytest.mark.parametrize("case", WINDOW)
def test_later_gates_share_the_first_gates_release_window(case):
    """One cutoff, fixed by the first model's gate and rechecked at offer, close and egress."""
    target = OTHERS[0]
    env = _media_env(grants=ALL_IDS, models=",".join(ALL_IDS), gate=False)
    try:
        env.gateway.statuses.clear()
        cutoff = env.clock() + timedelta(minutes=20)
        open_gate(env, window=cutoff)
        attempt(env, MODEL)
        if case == "issued_before_acceptance":
            open_gate(env, target, window=cutoff)
            env.clock.advance(1)
        accept(env, MODEL)
        remaining = (cutoff - env.clock()).total_seconds()
        if case == "window_rewritten":
            # A later cutoff (still inside the maximum) written consistently into every
            # gate differs from the one the API recorded when the first attempt consumed its gate.
            cutoff += timedelta(minutes=5)
            overwrite_gate(env, MODEL, json.dumps({**gate_state(env, MODEL), "windowEndsAt": cutoff.isoformat()}).encode())
        if case == "extended":
            open_gate(env, target, window=cutoff + timedelta(seconds=1))
        elif case == "outlives":
            open_gate(env, target, window=cutoff, lifetime=remaining + 1)
        elif case != "issued_before_acceptance":
            open_gate(env, target, window=cutoff, lifetime=remaining)
        store, first = blob(env), gates.gate_path(MODEL)
        if case == "at_cutoff":
            env.clock.advance(remaining)
        elif case == "anchor_moved":
            overwrite_gate(env, MODEL, json.dumps({**gate_state(env, MODEL), "issuedAt": env.clock().isoformat()}).encode())
        elif case == "window_moved_before_send":
            claim = env.service.allowance.claim

            async def after_claim(*args, **kwargs):
                await claim(*args, **kwargs)
                moved = {**gate_state(env, MODEL), "windowEndsAt": (cutoff - timedelta(seconds=1)).isoformat()}
                await store.write_if_current(first, json.dumps(moved).encode(), etag=store._versions[first])

            env.service.allowance.claim = after_claim
        env.gateway.statuses.append(_job(model=target))
        env.media = media_response()
        before, posts = ledger(env), env.gateway.calls("POST")
        offer = env.get("/capability").json()
        response = qualify(env, target)
        if case == "control":
            assert offer["qualificationModel"] == target
            assert offer["qualificationExpiresAt"] == cutoff.isoformat()
            assert response.status_code == 202 and env.gateway.calls("POST") == posts + 1
            return
        assert env.gateway.calls("POST") == posts
        if case == "window_moved_before_send":
            assert offer["qualificationModel"] == target and response.json()["failure"] == "not_sent"
            assert ledger(env) == expected_ledger([MODEL, target])
        else:
            assert offer["qualificationModel"] is None and offer["qualificationExpiresAt"] is None
            assert response.status_code == 403
            assert ledger(env) == before and gate_state(env, target)["state"] == "open"
    finally:
        env.close()


@pytest.mark.parametrize("stage", ["control", "history_reads", "offer_reads", "consume", "egress"])
def test_deadline_is_rechecked_after_slow_reads(stage):
    """Time spent in history, ledger, policy or guard reads never carries a stale admission."""
    env = _media_env(gate=False)
    try:
        open_gate(env, lifetime=60)
        service = env.service

        def expire():
            env.clock.advance(60)

        if stage == "history_reads":
            claimed_total = service.allowance.claimed_total

            async def slow_ledger():
                result = await claimed_total()
                expire()
                return result

            service.allowance.claimed_total = slow_ledger
        elif stage == "offer_reads":
            available = service.allowance.available

            async def slow_available(*args, **kwargs):
                result = await available(*args, **kwargs)
                expire()
                return result

            service.allowance.available = slow_available
        offer = env.get("/capability").json()
        if stage == "consume":
            available = service.allowance.available

            async def slow_before_cas(*args, **kwargs):
                result = await available(*args, **kwargs)
                expire()
                return result

            service.allowance.available = slow_before_cas
        elif stage == "egress":
            history, claim = service._gate_history, service.allowance.claim

            async def after_claim(*args, **kwargs):
                await claim(*args, **kwargs)

                async def slow_history(*args, **kwargs):
                    result = await history(*args, **kwargs)
                    expire()
                    return result

                service._gate_history = slow_history

            service.allowance.claim = after_claim
        response = qualify(env)
        if stage == "control":
            assert offer["qualificationModel"] == MODEL and response.status_code == 202
            assert env.gateway.calls("POST") == 1
            return
        assert not env.gateway.requests
        if stage in {"history_reads", "offer_reads"}:
            assert offer["qualificationModel"] is None and offer["qualificationExpiresAt"] is None
        else:
            assert offer["qualificationModel"] == MODEL
        if stage == "egress":
            assert response.status_code == 202 and response.json()["failure"] == "not_sent"
            assert gate_state(env, MODEL)["state"] == "consumed"
        else:
            assert response.status_code == 403 and response.json()["detail"]["code"] == "policy_held"
            assert gate_state(env, MODEL)["state"] == "open" and not ledger(env)
    finally:
        env.close()


async def test_qualification_scope_alone_reaches_one_per_model():
    allowance = PaidAllowance(frozenset(ALL_IDS), VideoJobStore(InMemoryBlobStore()))
    for model in ALL_IDS[:3]:
        await allowance.claim(model, NOW)
    assert not await allowance.available(ALL_IDS[4])
    assert await allowance.available(ALL_IDS[4], total=gates.MAX_ATTEMPTS)
    await allowance.claim(ALL_IDS[4], NOW, total=gates.MAX_ATTEMPTS)
    with pytest.raises(PaidAllowanceExhausted):
        await allowance.claim(ALL_IDS[4], NOW, total=gates.MAX_ATTEMPTS)
    with pytest.raises(ValueError):
        await allowance.available(ALL_IDS[3], total=4)


QUALIFYING = {
    "env": "prod", "group_policy_enabled": True, "group_policy_json": json.dumps(policy_for(MODEL)),
    "entra_tenant_id": TENANT, "apps_video_jobs_mode": "paid", "apps_video_jobs_paid_models": MODEL,
    "apps_video_jobs_pilot_principals": PILOT, "apps_video_qualification_release": RELEASE,
}


@pytest.mark.parametrize("change", [
    {"apps_video_qualification_release": "short"}, {"apps_video_qualification_release": "bad label!"},
    {"apps_video_qualification_release": ""}, {"apps_video_jobs_mode": "read_only"},
    {"group_policy_enabled": False}, {"apps_video_jobs_paid_models": None},
    {"apps_video_jobs_pilot_principals": f"{PILOT},{TENANT}/{OIDS['owner-b']}"},
])
def test_qualification_release_requires_every_activation_prerequisite(change):
    _apps_settings(**QUALIFYING).validate_apps_video_jobs()
    with pytest.raises(RuntimeError):
        _apps_settings(**{**QUALIFYING, **change}).validate_apps_video_jobs()


@pytest.mark.parametrize("bad", [
    FRAME[:32], FRAME[:-1], FRAME + b"extra", FRAME.replace(b"avcC", b"junk"),
    FRAME.replace(b"vide", b"soun"), FRAME.replace(b"mdat", b"junk"),
    FRAME.replace(b"url \0\0\0\1", b"url \0\0\0\0"), FRAME.replace(b"stco", b"junk"),
    FRAME[:-20] + b"\xff" * 20, FRAME.replace(b"\0\0\3E", b"\0\0\3F"),
])
def test_malformed_structure_is_refused(bad):
    validate_mp4(FRAME)
    with pytest.raises(ValueError):
        validate_mp4(bad)


def _box(kind, payload):
    return (len(payload) + 8).to_bytes(4, "big") + kind + payload


def _manifest(padding=0):
    """Synthetic JUMBF framing only; no provider media, claims or credentials."""
    def jumb(kind, label, body):
        salted = kind == b"cbor"
        desc = kind + bytes.fromhex("00110010800000aa00389b71") + (b"\x13" if salted else b"\x03")
        desc += label + b"\0" + (_box(b"c2sh", bytes(16)) if salted else b"")
        return _box(b"jumb", _box(b"jumd", desc) + body)

    assertions = b"".join(
        jumb(b"cbor", label, _box(b"cbor", b"\xa1\x01\x02"))
        for label in (b"ai.fal.info", b"c2pa.actions.v2", b"c2pa.hash.bmff.v3")
    )
    manifest = jumb(b"c2ma", b"urn:c2pa:11111111-1111-4111-8111-111111111111", (
        jumb(b"c2as", b"c2pa.assertions", assertions)
        + jumb(b"c2cl", b"c2pa.claim.v2", _box(b"cbor", b"\xa1\x01\x02"))
        + jumb(b"c2cs", b"c2pa.signature", _box(b"cbor", b"\xd2\x84\x40\xa0\xf6\x59"
                                                 + padding.to_bytes(2, "big") + bytes(padding)))
    ))
    header = bytes.fromhex("d8fec3d61b0e483c92975828877ec481") + bytes(4) + b"manifest\0" + bytes(8)
    return _box(b"uuid", header + jumb(b"c2pa", b"c2pa", manifest))


def _with_metadata(metadata, *, position=32):
    # Move the actual sample offset too, so a rejection cannot be due to stale stco.
    offset = FRAME.index(b"mdat") + 4
    assert FRAME.count(offset.to_bytes(4, "big")) == 1
    frame = FRAME.replace(offset.to_bytes(4, "big"), (offset + len(metadata)).to_bytes(4, "big"))
    return frame[:position] + metadata + frame[position:]


def test_c2pa_survives_qualification_and_is_rechecked_on_private_reads():
    env = browser_env()
    try:
        assert env.client.post(START, json=OPEN).status_code == 204
        raw = _with_metadata(_manifest())
        env.media = media_response(raw)
        path = "/" + pilot_submit(env).json()["handle"]
        env.clock.advance(5)
        job = env.get(path).json()
        assert job["clipAvailable"] and env.get(path + "/content").content == raw
        assert env.get(path + "/download").content == raw
        assert confirm(env, job, sha256=hashlib.sha256(raw).hexdigest()).status_code == 204
        stored = blob(env)._data
        key = f"{env.user.internal_user_id}/video-jobs{path}"
        corrupt = raw.replace(b"manifest\0", b"external\0")
        stored[key + ".mp4"] = corrupt
        stored[key + ".json"] = json.dumps({
            **json.loads(stored[key + ".json"]), "clipDigest": hashlib.sha256(corrupt).hexdigest(),
        }).encode()
        assert env.get(path + "/download").status_code == 409
        assert len(env.gateway.requests) == 3
    finally:
        env.close()


def test_only_one_bounded_c2pa_manifest_can_immediately_follow_ftyp():
    box = _manifest()
    padding = 16 * 1024 - len(box)
    validate_mp4(_with_metadata(box))
    validate_mp4(_with_metadata(_manifest(padding)))
    for bad in (
        _with_metadata(_manifest(padding + 1)), _with_metadata(box + box),
        _with_metadata(box, position=FRAME.index(b"free") - 4), FRAME + box,
        _with_metadata(_box(b"uuid", box[8:-1])), _with_metadata(_box(b"uuid", box[8:] + b"x")),
        _with_metadata(box).replace(b"url \0\0\0\1", b"url \0\0\0\0"),
        _with_metadata(box).replace(b"stco", b"co64"),
    ):
        with pytest.raises(ValueError):
            validate_mp4(bad)


@pytest.mark.parametrize(("original", "bad"), [
    (b"\xd8\xfe\xc3\xd6", b"\0" * 4), (b"\0\0\0\0manifest", b"\1\0\0\0manifest"),
    (b"manifest\0", b"external\0"), (b"manifest\0\0", b"manifest\0\1"),
    (b"jumb", b"moov"), (b"jumd", b"free"), (b"c2pa\0\x11", b"fake\0\x11"),
    (b"urn:c2pa:", b"ext:c2pa:"), (b"c2sh", b"uuid"), (b"ai.fal.info", b"ai.fal.link"),
    (b"c2pa.claim.v2", b"c2pa.claim.v1"), (b"c2pa.signature", b"c2pa.assertion"),
    (b"cbor\xa1", b"uuid\xa1"), (b"\0\0\0\x0bcbor", b"\0\0\0\x0acbor"),
])
def test_c2pa_refuses_unknown_or_malformed_boxes(original, bad):
    box = _manifest()
    assert original in box and len(original) == len(bad)
    validate_mp4(_with_metadata(box))
    with pytest.raises(ValueError):
        validate_mp4(_with_metadata(box.replace(original, bad, 1)))


@pytest.mark.parametrize("audio", [False, True])
def test_interleaved_soundtrack_requires_requested_audio_through_private_download(monkeypatch, audio):
    monkeypatch.setattr(contract, "QUALIFIED_MODELS", frozenset({MODEL}))
    env = _media_env(qualifying=False)
    try:
        env.media = media_response(AVC_AAC)
        response = env.client.post("/api/video-jobs", json={
            "model": MODEL, "prompt": PROMPT, "consent": CONSENT, "audio": audio,
        })
        path = "/" + response.json()["handle"]
        env.clock.advance(5)
        assert env.get(path).json()["clipAvailable"] is audio
        clip = env.get(path + "/download")
        assert clip.status_code == (200 if audio else 409)
        if audio:
            assert clip.content == AVC_AAC and clip.headers["cache-control"] == "private, no-store"
            # A matching digest is not permission to expose audio on an older job without settings.
            stored = blob(env)._data
            key = f"{env.user.internal_user_id}/video-jobs{path}.json"
            record = json.loads(stored[key])
            del record["settings"]
            stored[key] = json.dumps(record).encode()
            assert env.get(path + "/download").status_code == 409
        assert len(env.gateway.requests) == 3
    finally:
        env.close()


@pytest.mark.parametrize(("original", "bad"), [
    (b"mp4a", b"enca"), (b"soun", b"vide"), (b"esds", b"junk"),
    (b"\x03\x80\x80\x80\x25\0\x02\0", b"\x03\x80\x80\x80\x25\0\x02\x40"),  # external URL flag
    (b"\x05\x80\x80\x80\x05\x12\x10", b"\x05\x80\x80\x80\x05\x2a\x10"),  # not AAC-LC
    (b"\0\0\x05\xf0\0\0\x06\x02", b"\0\0\x05\xef\0\0\x06\x02"),  # overlapping samples
    (b"\0\0\x05\xf0\0\0\x06\x02", b"\0\0\x05\xf1\0\0\x06\x02"),  # unclaimed byte
    (b"\0\0\0\x17\0\0\0\1\0\0\0\x3d", b"\0\0\0\x16\0\0\0\1\0\0\0\x3d"),  # short preroll group
])
def test_soundtrack_cannot_hide_overlapping_samples_external_data_or_unknown_codec(original, bad):
    validate_mp4(AVC_AAC, allow_audio=True)
    assert AVC_AAC.count(original) == 1
    with pytest.raises(ValueError):
        validate_mp4(AVC_AAC.replace(original, bad), allow_audio=True)


@pytest.mark.parametrize("header,value", [
    ("Content-Length", None), ("Content-Length", "0"), ("Content-Length", "33554433"),
    ("Content-Length", "1"), ("Content-Length", "duplicate"), ("Content-Length", "+857"),
    ("Transfer-Encoding", "chunked"), ("Content-Encoding", "gzip"), ("Link", "unsafe"),
    ("Content-Type", "text/html"), ("Content-Range", "partial"), ("Location", "unsafe"), ("redirect", "302"),
])
async def test_content_rejects_unsafe_framing_and_redirects(header, value):
    response = media_response()
    if value is None:
        del response.headers[header]
    elif header == "redirect":
        response.status_code = 302
    elif value == "duplicate":
        response.headers = httpx.Headers([*response.headers.multi_items(), (header, str(len(FRAME)))])
    else:
        response.headers[header] = value
    calls = []

    def send(request):
        calls.append(request)
        return response

    async def guard():
        await asyncio.sleep(0)

    async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as client:
        transport = HttpVideoJobsTransport(BASE, _token, http_client=client)
        with pytest.raises(VideoGatewayError):
            await transport.content(GATEWAY_ID, before_send=guard)
        assert len(calls) == 1
