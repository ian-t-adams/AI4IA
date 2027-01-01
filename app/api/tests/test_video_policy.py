"""Synthetic authenticated policy and app dispatch, never a live gateway."""
import asyncio
import json
import time

import pytest

from ai4ia_api.auth.base import AuthenticatedUser
from ai4ia_api.auth.dependencies import get_current_user
from ai4ia_api.auth.policy_claims import verified_policy_claims
from ai4ia_api.auth.userid import internal_user_id
from ai4ia_api.policy.context import bind_authenticated, clear_policy_context
from ai4ia_api.policy.dispatch import authorize_dispatch
from ai4ia_api.policy.models import PolicyError, parse_policy_config
from tests.test_apps_video_jobs import ALL_IDS, OIDS, TENANT, TOKEN, _env


def policy_for(*ids):
    return {"domains": {
        "models": {"default": {"allow": ["video"]}},
        "videoModels": {"default": {}, "mappings": [{"claim": "roles", "value": "admin", "allow": ids}]},
    }}


def pilot(**claims):
    issuer = f"https://login.microsoftonline.com/{TENANT}/v2.0"
    oid = OIDS["owner-a"]
    token = {"roles": ["admin"], "exp": int(time.time()) + 600, **claims}
    return AuthenticatedUser(
        provider="entra", issuer=issuer, tid=TENANT, tenant_id=TENANT, subject=oid, oid=oid,
        internal_user_id=internal_user_id(provider="entra", issuer=issuer, tenant_id=TENANT, subject=oid),
        claims={"roles": token["roles"]}, policy_claims=verified_policy_claims(token),
    )


def governed(config, user=None, **settings):
    env = _env(env="prod", group_policy_enabled=True, group_policy_json=json.dumps(config), entra_tenant_id=TENANT,
               **settings)
    env.user = user or pilot()

    class Provider:
        async def authenticate(self, credentials):
            return env.user

    del env.app.dependency_overrides[get_current_user]
    env.app.state.auth_provider = Provider()
    return env


@pytest.mark.parametrize("model", ALL_IDS)
def test_only_explicit_video_choice_is_callable_not_chat_or_agent(model):
    env = governed(policy_for(model))
    try:
        policy = env.app.state.policy
        assert all(policy.catalog.get(mid) is None for mid in ALL_IDS)
        assert not policy.video_catalog.conversational_models()
        entry = policy.video_catalog.get(model)
        assert entry.category == "video" and entry.toolCalling is False
        option = policy.video_catalog.resolve_deployment(model)
        assert (option.sku, option.residency) == (
            ("DataZoneStandard", "us") if model == ALL_IDS[-1] else ("GlobalStandard", "global")
        )
        rows = env.get("/capability").json()["profiles"]
        assert [r["id"] for r in rows if r["submissionAllowed"]] == [model]
        assert env.submit(model=next(mid for mid in ALL_IDS if mid != model)).status_code == 403
        assert env.submit(model=model).status_code == 202
        assert len(env.gateway.requests) == 1

        async def wrong_surface():
            bind_authenticated(policy, env.user)
            try:
                for surface, owner, payload in (
                    ("chat", env.user.internal_user_id, model), ("video", "other", model),
                    ("video", env.user.internal_user_id, "different"),
                ):
                    with pytest.raises(PolicyError):
                        await authorize_dispatch(surface, deployment=model, expected_owner=owner,
                                                 payload={"model": payload}, required=True, final=True)
            finally:
                clear_policy_context()

        asyncio.run(wrong_surface())
    finally:
        env.close()


def test_video_attempt_is_linked_once_and_never_reported_as_free():
    env = governed(policy_for(ALL_IDS[0]), usage_metering_enabled=True)
    try:
        handle = env.submit().json()["handle"]
        assert env.get(f"/{handle}?poll=false").status_code == 200
        usage = env.app.state.usage
        [row] = usage._repo._by_user[env.user.internal_user_id]
        assert row.resourceRef == handle[:8] and row.calls == 1 and not row.usageComplete
        assert not row.providerCompleted and not row.costKnown and row.estCostMicroUsd is None
        assert asyncio.run(usage.summarize(env.user.internal_user_id)).costUnknownRequests == 1
    finally:
        env.close()


@pytest.mark.parametrize("reason", [
    "missing", "category", "denied", "restricted", "role", "overage", "expired", "owner", "spend",
    "canaryActor", "evaluationActor", "realtimeCanaryActor", "zone", "residency",
])
def test_policy_hold_never_claims_or_sends(reason):
    config = policy_for(*ALL_IDS)
    domains = config["domains"]
    user = pilot()
    if reason == "missing":
        del domains["videoModels"]
    elif reason == "category":
        del domains["models"]
    elif reason == "denied":
        domains["videoModels"]["default"]["deny"] = [ALL_IDS[0]]
    elif reason == "restricted":
        domains["videoModels"]["default"]["restrict"] = [ALL_IDS[-1]]
    elif reason == "role":
        user = pilot(roles=["other"])
    elif reason == "overage":
        user = pilot(hasgroups=True)
    elif reason == "expired":
        user = pilot(exp=1)
    elif reason == "owner":
        user = user.model_copy(update={"internal_user_id": "other"})
    elif reason == "spend":
        config["spend"] = {"default": {"disabled": True}}
    elif reason == "zone":
        domains["zones"] = {"default": {"allow": ["us"]}}
    elif reason.endswith("Actor"):
        config[reason] = {"tenantId": TENANT, "subject": user.subject}
    env = governed(config, user, entitlements_enabled=True, usage_metering_enabled=True)
    try:
        if reason == "residency":
            env.app.state.policy.video_catalog.residencyPolicy = "us"
        response = env.get("/capability")
        if response.status_code == 200:
            rows = response.json()["profiles"]
            assert not rows[0]["submissionAllowed"]
            if reason in {"zone", "residency"}:
                assert rows[-1]["submissionAllowed"]
        else:
            assert reason in {"expired", "spend"} and response.status_code in {403, 503}
        assert env.submit().status_code in {403, 503}
        assert not env.gateway.requests and asyncio.run(env.service.allowance.available(ALL_IDS[0]))
    finally:
        env.close()


def test_no_default_wildcard_or_unknown_video_grants():
    for grant in (["*"], [ALL_IDS[0]]):
        config = policy_for(*grant)
        if grant == [ALL_IDS[0]]:
            config["domains"]["videoModels"]["default"]["allow"] = grant
        with pytest.raises(ValueError):
            parse_policy_config(json.dumps(config))
    env = governed(policy_for(*ALL_IDS))
    try:
        env.service.settings.group_policy_json = json.dumps(policy_for("unknown"))
        with pytest.raises(PolicyError):
            asyncio.run(env.app.state.policy.resolve(env.user))
    finally:
        env.close()


def test_revocation_during_token_await_blocks_dispatch_after_claim():
    env = governed(policy_for(*ALL_IDS))
    try:
        async def revoke():
            env.service.settings.group_policy_json = json.dumps(policy_for())
            return TOKEN

        env.service.transport._token_provider = revoke
        assert env.get("/capability").json()["submitAvailable"]
        assert env.submit().status_code == 403
        assert not env.gateway.requests and not asyncio.run(env.service.allowance.available(ALL_IDS[0]))
    finally:
        env.close()
