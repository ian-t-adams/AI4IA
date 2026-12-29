"""The avatars policy domain: parse, decide, route inventory and dispatch, paired."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from ai4ia_api.photo_avatars.availability import policy_state
from ai4ia_api.policy.context import bind_authenticated, clear_policy_context
from ai4ia_api.policy.dispatch import authorize_dispatch
from ai4ia_api.policy.models import PolicyError, PolicyRequest, parse_policy_config
from ai4ia_api.policy.routes import (
    PHOTO_AVATAR_OPERATIONS,
    PHOTO_AVATAR_UNGRANTED,
    authorize_http_operation,
)
from ai4ia_api.routers import photo_avatars as router_module
from tests.test_group_policy import GROUP, service, user

PILOT = {"domains": {"avatars": {
    "default": {"allow": []},
    "mappings": [{"claim": "groups", "value": GROUP, "allow": ["create", "use"]}],
}}}


def test_the_domain_accepts_only_its_two_actions():
    parse_policy_config(json.dumps(PILOT))
    for bad in (["delete"], ["create", "CREATE"], ["*"]):
        with pytest.raises(ValueError):
            parse_policy_config(json.dumps({"domains": {"avatars": {"default": {"allow": bad}}}}))


@pytest.mark.parametrize("groups, allowed", [([GROUP], True), ([], False)])
async def test_a_pilot_group_mapping_grants_creation_and_use_to_members_only(groups, allowed):
    policy, _ = service(PILOT)
    actor = await policy.resolve(user(groups=groups))
    for operation in ("avatar.create", "avatar.use"):
        assert (await policy.authorize(actor, PolicyRequest(operation))).allowed is allowed


async def test_an_absent_domain_keeps_existing_behavior():
    policy, _ = service({"domains": {"documents": {"default": {"allow": ["read"]}}}})
    actor = await policy.resolve(user())
    assert (await policy.authorize(actor, PolicyRequest("avatar.create"))).allowed


async def test_creation_is_consumption_and_a_disabled_account_is_refused():
    policy, store = service(PILOT)
    member = user(groups=[GROUP])
    from ai4ia_api.entitlements.models import Entitlement

    await store.put(Entitlement(id="owner", userId="owner", disabled=True))
    policy.entitlements._cache.clear()
    actor = await policy.resolve(member)
    assert not (await policy.authorize(actor, PolicyRequest("avatar.create"))).allowed
    # Using an existing avatar is not consumption.
    assert (await policy.authorize(actor, PolicyRequest("avatar.use"))).allowed


async def test_restricted_execution_actors_never_create_or_use_avatars():
    config = {
        **PILOT,
        "canaryActor": {"tenantId": "tenant", "subject": "subject"},
        "domains": {**PILOT["domains"], "tools": {"default": {"allow": []}},
                    "documents": {"default": {"allow": []}}},
    }
    policy, _ = service(config)
    actor = await policy.resolve(user(groups=[GROUP]).model_copy(update={
        "internal_user_id": policy.profile_owner("monitor-canary"),
    }))
    for operation in ("avatar.create", "avatar.use"):
        decision = policy.decide(actor, PolicyRequest(operation))
        assert not decision.allowed and decision.reason == "canary_policy_incompatible"


def test_every_photo_avatar_route_is_classified():
    names = {route.endpoint.__name__ for route in router_module.router.routes}
    assert names == set(PHOTO_AVATAR_OPERATIONS) | PHOTO_AVATAR_UNGRANTED
    assert PHOTO_AVATAR_OPERATIONS == {
        "create_photo_avatar": ("avatar.create",),
        "get_photo_avatar_preview": ("avatar.use",),
    }


def _request(name: str):
    endpoint = SimpleNamespace(__module__="ai4ia_api.routers.photo_avatars", __name__=name)
    return SimpleNamespace(scope={"route": SimpleNamespace(endpoint=endpoint)})


@pytest.mark.parametrize("name", sorted(PHOTO_AVATAR_UNGRANTED))
async def test_owner_reads_cleanup_and_reports_need_no_grant(name):
    policy, _ = service(PILOT)
    bind_authenticated(policy, user(groups=[]))
    try:
        await authorize_http_operation(_request(name))  # a non-member still passes
        with pytest.raises(PolicyError):
            await authorize_http_operation(_request("create_photo_avatar"))
    finally:
        clear_policy_context()


async def test_an_unclassified_route_in_the_module_is_refused():
    policy, _ = service(PILOT)
    bind_authenticated(policy, user(groups=[GROUP]))
    try:
        await authorize_http_operation(_request("create_photo_avatar"))
        with pytest.raises(PolicyError) as refused:
            await authorize_http_operation(_request("list_provider_avatars"))
        assert refused.value.decision.reason == "policy_surface_unsupported"
    finally:
        clear_policy_context()


@pytest.mark.parametrize("groups, allowed", [([GROUP], True), ([], False)])
async def test_the_dispatch_seam_rechecks_avatar_creation(groups, allowed):
    policy, _ = service(PILOT)
    bind_authenticated(policy, user(groups=groups))
    try:
        if allowed:
            await authorize_dispatch("avatar", deployment=None, required=True, final=True)
        else:
            with pytest.raises(PolicyError):
                await authorize_dispatch("avatar", deployment=None, required=True, final=True)
    finally:
        clear_policy_context()


async def test_a_zones_restriction_cannot_silently_cover_avatar_dispatch():
    config = {"domains": {**PILOT["domains"], "zones": {"default": {"allow": ["global"]}}}}
    policy, _ = service(config)
    bind_authenticated(policy, user(groups=[GROUP]))
    try:
        with pytest.raises(PolicyError) as refused:
            await authorize_dispatch("avatar", deployment=None, required=True)
        assert refused.value.decision.reason == "policy_surface_unsupported"
    finally:
        clear_policy_context()


@pytest.mark.parametrize("zoned", [True, False])
async def test_availability_advertises_creation_exactly_when_dispatch_would_admit_it(zoned):
    domains = {**PILOT["domains"], **({"zones": {"default": {"allow": ["global"]}}} if zoned else {})}
    policy, _ = service({"domains": domains})
    bind_authenticated(policy, user(groups=[GROUP]))
    try:
        try:
            await authorize_dispatch("avatar", deployment=None, required=True)
            admitted = True
        except PolicyError:
            admitted = False
        assert admitted is not zoned
        assert await policy_state("avatar.create") == ("allowed" if admitted else "unavailable")
        # Using an existing avatar is not model processing scope.
        assert await policy_state("avatar.use") == "allowed"
    finally:
        clear_policy_context()


ISSUER = "https://login.microsoftonline.com/tenant/v2.0"
APPS_AVATARS = {"domains": {"avatars": {
    "default": {"allow": []},
    "mappings": [{"claim": "roles", "value": "avatar-tester", "allow": ["use"]}],
}}}


def entra_user(*, subject="subject", tenant="tenant", issuer=ISSUER, derived=None, **changes):
    from ai4ia_api.auth.userid import internal_user_id

    tenant_from, subject_from, issuer_from = derived or (tenant, subject, issuer)
    owner = internal_user_id(provider="entra", issuer=issuer_from, subject=subject_from, tenant_id=tenant_from)
    return user(roles=["avatar-tester"]).model_copy(update={
        "internal_user_id": owner, "subject": subject, "tenant_id": tenant, "issuer": issuer,
        "oid": subject, "tid": tenant, **changes,
    })


def apps_avatar_service(**settings):
    return service(APPS_AVATARS, **{
        "env": "prod", "auth_provider": "entra", "photo_avatars_enabled": True,
        "speech_transport": "apps_gateway", **settings,
    })[0]


@pytest.mark.parametrize("case", [
    "valid", "no-raw-oid", "raw-oid-differs",
    "dev-provider", "spoofable-auth", "lookalike-subject", "unvalidated-subject",
    "wrong-tenant", "unlisted-tenant", "wrong-issuer", "incomplete-claims",
])
async def test_apps_avatars_use_the_canonical_validated_identity(case):
    policy = apps_avatar_service(**(
        {"auth_provider": "dev", "allow_dev_auth": True} if case == "spoofable-auth" else {}
    ))
    principal = {
        "valid": lambda: entra_user(),
        # Raw token claims are not the identity: the provider-derived subject is.
        "no-raw-oid": lambda: entra_user(oid=None, tid=None),
        "raw-oid-differs": lambda: entra_user(oid="another-object"),
        "dev-provider": lambda: entra_user(provider="dev"),
        "spoofable-auth": lambda: entra_user(),
        "lookalike-subject": lambda: entra_user(subject="Subject", derived=("tenant", "subject", ISSUER)),
        "unvalidated-subject": lambda: entra_user(subject="subject ", derived=("tenant", "subject", ISSUER)),
        "wrong-tenant": lambda: entra_user(tenant="other", issuer="https://login.microsoftonline.com/other/v2.0"),
        "unlisted-tenant": lambda: entra_user(tenant="other"),
        "wrong-issuer": lambda: entra_user(issuer="https://sts.windows.net/tenant/"),
        "incomplete-claims": lambda: entra_user(policy_claims=user(roles=["avatar-tester"], hasgroups=True).policy_claims),
    }[case]()
    actor = await policy.resolve(principal)
    allowed = case in {"valid", "no-raw-oid", "raw-oid-differs"}
    assert policy.decide(actor, PolicyRequest("avatar.use")).allowed is allowed
    # Control: the same principal is unaffected by the apps avatar identity rule when it is off.
    if case in {"wrong-issuer", "lookalike-subject", "unvalidated-subject"}:
        ordinary, _ = service(APPS_AVATARS)
        assert ordinary.decide(await ordinary.resolve(principal), PolicyRequest("avatar.use")).allowed


def test_the_shared_identity_predicate_refuses_an_unlisted_tenant_on_its_own():
    from ai4ia_api.auth.identity import verified_entra_identity

    settings = apps_avatar_service().settings
    other = "https://login.microsoftonline.com/other/v2.0"
    assert verified_entra_identity(entra_user(), settings)
    assert not verified_entra_identity(entra_user(tenant="other", issuer=other), settings)


ADMINS = {"domains": {"avatars": {
    "default": {"allow": []},
    "mappings": [{"claim": "admins", "value": "AI4IA_ADMIN_SUBJECTS", "allow": ["use", "create"]}],
}}}
OTHER_ISSUER = "https://login.microsoftonline.com/other/v2.0"


def admins_service(**settings):
    return service(ADMINS, **{
        "env": "prod", "auth_provider": "entra", "photo_avatars_enabled": True, "speech_transport": "apps_gateway",
        "apps_avatar_text_create_enabled": True, "admin_subjects": "first-admin,subject", **settings,
    })[0]


@pytest.mark.parametrize("case", [
    "designated", "no-raw-oid", "undesignated", "admin-role-only", "admin-email-only", "lookalike-subject",
    "unvalidated-subject", "dev-provider", "spoofable-auth", "other-allowed-tenant", "wrong-issuer",
    "incomplete-claims", "selector-off",
])
async def test_the_admins_selector_matches_only_verified_designated_admin_subjects(case):
    settings = {
        "undesignated": {"admin_subjects": "first-admin"},
        "admin-role-only": {"admin_subjects": "first-admin"},
        "admin-email-only": {"admin_subjects": "first-admin", "admin_emails": "admin@example.invalid"},
        "spoofable-auth": {"auth_provider": "dev", "allow_dev_auth": True},
    }.get(case, {})
    policy = admins_service(**settings) if case != "selector-off" else apps_avatar_service(admin_subjects="subject")
    if case == "other-allowed-tenant":
        policy.settings.entra_allowed_tenants = "tenant,other"
    principal = {
        "no-raw-oid": lambda: entra_user(oid=None, tid=None),
        "admin-role-only": lambda: entra_user(claims={"roles": ["admin"]}),
        "admin-email-only": lambda: entra_user(email="admin@example.invalid"),
        "lookalike-subject": lambda: entra_user(subject="Subject"),
        "unvalidated-subject": lambda: entra_user(derived=("tenant", "first-admin", ISSUER)),
        "dev-provider": lambda: entra_user(provider="dev"),
        "other-allowed-tenant": lambda: entra_user(tenant="other", issuer=OTHER_ISSUER),
        "wrong-issuer": lambda: entra_user(issuer="https://sts.windows.net/tenant/"),
        "incomplete-claims": lambda: entra_user(policy_claims=user(hasgroups=True).policy_claims),
        "selector-off": lambda: entra_user(policy_claims=user().policy_claims),
    }.get(case, entra_user)()
    actor = await policy.resolve(principal)
    allowed = case in {"designated", "no-raw-oid"}
    for operation in ("avatar.use", "avatar.create"):
        assert policy.decide(actor, PolicyRequest(operation)).allowed is allowed, operation
    if case != "selector-off":
        # The selector itself holds without the apps avatar admission branch (legacy transport).
        policy.settings.speech_transport = "off"
        assert not policy.settings.apps_avatars_enabled
        actor = await policy.resolve(principal)
        assert policy.decide(actor, PolicyRequest("avatar.use")).allowed is allowed
    if case == "other-allowed-tenant":
        # Control: the same settings admit the designated subject in the home tenant.
        assert policy.decide(await policy.resolve(entra_user()), PolicyRequest("avatar.use")).allowed


async def test_an_admin_still_needs_record_ownership():
    from ai4ia_api.policy.dispatch import require_apps_avatar_owner

    policy = admins_service()
    admin = entra_user()
    bind_authenticated(policy, admin)
    try:
        await require_apps_avatar_owner(policy.settings, admin.internal_user_id)
        with pytest.raises(PolicyError):
            await require_apps_avatar_owner(policy.settings, "another-owner")
    finally:
        clear_policy_context()


@pytest.mark.parametrize("domain", ["documents", "models", "admin"])
def test_the_admins_selector_is_avatars_only_and_never_denies(domain):
    parse_policy_config(json.dumps(ADMINS))
    rule = ADMINS["domains"]["avatars"]["mappings"][0]
    for bad in (
        {"domains": {domain: {"default": {"allow": []}, "mappings": [{**rule, "allow": []}]}}},
        {"domains": {"avatars": {"default": {"allow": []}, "mappings": [{**rule, "deny": ["use"]}]}}},
        {"domains": {"avatars": {"default": {"allow": []}, "mappings": [{**rule, "restrict": ["use"]}]}}},
        {"domains": {"avatars": {"default": {"allow": []}, "mappings": [{**rule, "value": "subject"}]}}},
    ):
        with pytest.raises(ValueError):
            parse_policy_config(json.dumps(bad))
