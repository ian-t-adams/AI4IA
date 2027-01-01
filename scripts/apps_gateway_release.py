"""Steady-state API-only apps-lane rollout, rollback, retirement and staged proof.

No gateway writes, Azure secret reads or model calls. Every action requires the apps
gateway switch on; the retired app-local proxy is never a rollback target.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import parse_qsl, urlsplit

import hosted_gateway_release as transport

SUBSCRIPTION = "e852113b-6cb5-441c-ac68-26cff884e479"
GROUP = "rg-ai4ia-slurmfactory"
APP = "ca-api-private-slurmfactory"
APP_ID = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{GROUP}/providers/Microsoft.App/containerApps/{APP}"
IDENTITY_ID = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{GROUP}/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-api-slurmfactory"
ENVIRONMENT_ID = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{GROUP}/providers/Microsoft.App/managedEnvironments/cae-ai4ia-slurmfactory-api-private"
FLAG = "AI4IA_APPS_GATEWAY_ENABLED"
AVATAR_PROFILES = ("avatar-use-v1", "avatar-text-v1")
AVATAR_ONLY = "AI4IA_APPS_SPEECH_AVATAR_ONLY"
# The one Voice Live model issued on the private apps avatar WSS path.
AVATAR_MODEL = "gpt-realtime"
# Exactly the rows project_avatar adds; carry_avatar re-derives them on every ordinary release.
AVATAR_ROWS = frozenset({
    "AI4IA_SPEECH_TRANSPORT", "AI4IA_SPEECH_APPS_REALTIME_ORIGIN", "AI4IA_SPEECH_APPS_MODEL",
    "AI4IA_SPEECH_VOICE_LIVE_ENABLED", "AI4IA_REALTIME_ALLOWED_ORIGINS", "AI4IA_PHOTO_AVATARS_ENABLED",
    AVATAR_ONLY, "AI4IA_APPS_AVATAR_LIVE_MAX_SECONDS", "AI4IA_APPS_AVATAR_TEXT_CREATE_ENABLED",
    "AI4IA_APPS_AVATAR_DELETE_ENABLED",
})
# Reserved avatar/apps Speech namespaces. Their only defined names are the AVATAR_ROWS members.
AVATAR_PREFIXES = ("AI4IA_APPS_AVATAR_", "AI4IA_APPS_SPEECH_", "AI4IA_SPEECH_APPS_")
AVATAR_CONTEXT = AVATAR_ROWS | {"AI4IA_VOICE_PROVIDER_ALLOWLIST", "AI4IA_VOICE_DEFAULT_PROVIDER",
                                "AI4IA_ADMIN_SUBJECTS", "AI4IA_ENTRA_TENANT_ID"}
# Names the standalone video header observation refuses (observe_headers._require_isolation).
VIDEO_ISOLATION_PREFIXES = ("AI4IA_APPS_VIDEO_", "AI4IA_APPS_MEDIA_")
WEB_DOMAIN = r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}"
VIDEO_PROFILE = "video-qualification-v1"
# Candidate fingerprint only. The independently issued package must actually match.
VIDEO_CANDIDATE_SHA256 = "e847781f6be12a91e636f547ba85701b97da387cb5946e1051fc4218d5904560"
VIDEO_WINDOW = "AI4IA_APPS_VIDEO_QUALIFICATION_WINDOW"
VIDEO_ENV = frozenset({
    "AI4IA_APPS_VIDEO_JOBS_MODE", "AI4IA_APPS_VIDEO_JOBS_PILOT_PRINCIPALS",
    "AI4IA_APPS_VIDEO_JOBS_PAID_MODELS", "AI4IA_APPS_VIDEO_QUALIFICATION_RELEASE", VIDEO_WINDOW,
})
# Ordinary signed-in member video: no approval document, enrollment, window or app-side counter.
MEMBER_PROFILE = "video-member-v1"
MEMBER_FLAG = "AI4IA_APPS_VIDEO_MEMBER_ACCESS"
MEMBER_FEATURES = "video-create,video-status,video-content"
# Exactly the rows project_member adds; carry_member re-derives them on every ordinary release.
MEMBER_ROWS = frozenset({
    "AI4IA_APPS_VIDEO_JOBS_MODE", "AI4IA_APPS_VIDEO_JOBS_PAID_MODELS", MEMBER_FLAG,
    "AI4IA_APPS_MEDIA_ATTRIBUTION_FEATURES",
})
MEDIA_PROFILES = (VIDEO_PROFILE, MEMBER_PROFILE, *AVATAR_PROFILES)
# The only serving avatar profile a video window may keep, unchanged: avatar-text-v1 for the admins.
VIDEO_AVATAR_GRANT = {"claim": "admins", "value": "AI4IA_ADMIN_SUBJECTS", "allow": ["use", "create"]}
VIDEO_AVATAR_SECONDS = "60"
API_DATA = Path(__file__).resolve().parents[1] / "app" / "api" / "src" / "ai4ia_api" / "data"
GW_SUFFIX = r"gw-[a-f0-9]{7}-[1-9][0-9]{0,13}"
ON_SUFFIX = r"gwon-[a-f0-9]{7}-[1-9][0-9]{0,13}"
ON_NAME = re.escape(APP) + "--" + ON_SUFFIX
# Historical lane revisions of this app only; never the serving revision.
RETIRABLE = re.escape(APP) + r"--(?:gw|gwon|c2|c3)-[a-f0-9]{7}-[1-9][0-9]{0,13}"
# The single out-of-band revision created on 2026-12-18 by `az containerapp update`
# (a second admin subject on the gwon-a8b1802-50213030753 template). It is accepted
# only by exact name and resource ID, as the serving revision of rollout/rollback/
# retire and as the rollback candidate, and only while the live revision matches
# every pin below. It is never created, staged from or deactivated. Remove once it
# is inactive.
EXCEPTION_REVISION = APP + "--gwon-a8b1802-adm2"
EXCEPTION_REVISION_ID = f"{APP_ID}/revisions/{EXCEPTION_REVISION}"
EXCEPTION_IMAGE_DIGEST = "sha256:4811b366938b78d4bde03dab004126c84c43b81978369f10e049258af1df7031"
# SHA-256 (UTF-8) of the exact ordered AI4IA_ADMIN_SUBJECTS value; identities stay out of source.
EXCEPTION_ADMIN_SUBJECTS_SHA256 = "929aea8a3c64942a95db7aaebfed12fe6044a8ffbb388c4b029da71c3621967e"
ACTIONS = ("rollout", "rollback", "retire", "stage", "promote", "discard")
# apps-rollback only: the exact gwon revision to serve when several are eligible.
ROLLBACK_REVISION = "AI4IA_APPS_ROLLBACK_REVISION"
# A staged proof revision holds weight 0 under this single traffic label only.
PROOF_LABEL = "proof"
API = "2024-10-02-preview"
MAX_REVISION_PAGES = 16
MAX_REVISION_ROWS = 128  # Total rows received, including identical duplicates, must be below this.
MAX_WEB_REVISION_ROWS = 256  # Web retains more inactive history than the API.
# Env rows the retired app-local proxy/realtime/voice/code-interpreter lanes left
# on the serving template (#750 removed them from infra/modules/api.bicep). The
# apps lane forces their features off, so a new revision drops them.
LEGACY_ENV = frozenset({
    "AI4IA_MODEL_GATEWAY_URL", "AI4IA_MODEL_GATEWAY_ALLOWED_HOSTS", "AI4IA_MODEL_GATEWAY_AUTH_MODE",
    "AI4IA_MODEL_GATEWAY_API_KEY_HEADER",
    "AI4IA_MODEL_GATEWAY_API_KEY",
    "AI4IA_GATEWAY_ATTEMPTS_V1_STAGED", "AI4IA_CLAUDE_GATEWAY_ENABLED", "AI4IA_PROXY_PRIORITIES_ENABLED",
    "AI4IA_REALTIME_GA_ENABLED", "AI4IA_REALTIME_PROTOCOL", "AI4IA_REALTIME_GA_BASE_URL",
    "AI4IA_REALTIME_ENABLED", "AI4IA_REALTIME_API_VERSION", "AI4IA_REALTIME_BASE_URL",
    "AI4IA_REALTIME_ALLOWED_ORIGINS", "AI4IA_REALTIME_TOOLS_ENABLED",
    "AI4IA_REALTIME_GATEWAY_API_KEY",
    "AI4IA_REALTIME_GA_GATEWAY_API_KEY",
    "AI4IA_SPEECH_VOICE_LIVE_ENABLED", "AI4IA_SPEECH_VOICE_LIVE_BASE_URL",
    "AI4IA_SPEECH_VOICE_LIVE_GATEWAY_API_KEY",
    "AI4IA_CODE_INTERPRETER_BASE_URL", "AI4IA_CODE_INTERPRETER_MODEL", "AI4IA_CODE_INTERPRETER_AUTH_MODE",
    "AI4IA_CODE_INTERPRETER_RAW_FILES_ENABLED",
    "AI4IA_CODE_INTERPRETER_API_KEY",
    "AI4IA_PHOTO_AVATARS_ENABLED",
    "AI4IA_SHARED_GATEWAY_ENABLED", "AI4IA_SHARED_GATEWAY_DEPLOYMENTS",
    "AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST",
})
# Their Container App secrets stay in configuration (values are never read) but
# must be unreferenced; the next Bicep reconcile drops them.
LEGACY_SECRETS = frozenset({
    "model-gateway-api-key", "realtime-gateway-api-key", "realtime-ga-gateway-api-key",
    "speech-voice-live-gateway-api-key", "code-interpreter-api-key",
})


class Refused(ValueError):
    pass


def require(value: bool, reason: str) -> None:
    if not value:
        raise Refused(reason)


# ARM continuation links may carry its pageSize; only canonical 1..100 is accepted.
PAGE_SIZES = frozenset(str(size) for size in range(1, 101))


def revision_nextlink(value: object, *, app_id: str = APP_ID) -> str:
    reason = "revision-inventory-nextlink-out-of-scope"
    require(isinstance(value, str) and bool(value), reason)
    if not isinstance(value, str):
        raise Refused(reason)
    require(not any(char.isspace() or ord(char) < 32 for char in value)
            and "\\" not in value and "#" not in value, reason)
    try:
        url = urlsplit(value)
        query = parse_qsl(url.query, keep_blank_values=True, strict_parsing=True, errors="strict")
    except (ValueError, UnicodeError):
        raise Refused(reason) from None
    require(url.scheme == "https" and url.netloc.casefold() == "management.azure.com"
            and url.path.casefold() == (app_id + "/revisions").casefold()
            and not url.fragment and url.username is None and url.password is None, reason)
    keys = [key for key, _ in query]
    require(len(keys) == len(set(keys))
            and set(keys) <= {"api-version", "pageSize", "$skiptoken", "skipToken"}
            and dict(query).get("api-version") == API
            and dict(query).get("pageSize", "1") in PAGE_SIZES
            and len({"$skiptoken", "skipToken"} & set(keys)) == 1
            and all(bool(item) for _, item in query), reason)
    return value


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()


def load_script(name: str):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), Path(__file__).with_name(name))
    if spec is None or spec.loader is None:
        raise Refused("module-unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


PROVENANCE = load_script("verify-image-provenance.py")
ROLLOUT = load_script("post-deploy-verify.py")
NETWORK = load_script("check-api-private-network.py")


def secret_env_projection(template: dict) -> dict:
    result = deepcopy(template)
    for collection in ("containers", "initContainers"):
        containers = result.get(collection)
        for container in containers if isinstance(containers, list) else ():
            rows = container.get("env") if isinstance(container, dict) else None
            for row in rows if isinstance(rows, list) else ():
                # ARM's native projection of a secretRef env row: the app carries value "", the revision omits it.
                if (isinstance(row, dict) and isinstance(row.get("secretRef"), str) and row["secretRef"]
                        and "value" in row and type(row["value"]) is str and row["value"] == ""):
                    del row["value"]
    return result


def same_template(left: dict, right: dict) -> bool:
    return (ROLLOUT._comparable_template(secret_env_projection(left))
            == ROLLOUT._comparable_template(secret_env_projection(right)))


def env_rows(template: dict) -> dict:
    containers = template.get("containers")
    require(isinstance(containers, list) and len(containers) == 1, "api-container-inventory")
    if not isinstance(containers, list):
        raise Refused("api-container-inventory")
    rows = containers[0].get("env")
    require(isinstance(rows, list) and all(
        isinstance(row, dict) and isinstance(row.get("name"), str) for row in rows
    ), "api-env-inventory")
    require(len({row["name"] for row in rows}) == len(rows), "duplicate-env")
    return {row["name"]: row for row in rows}


def protected_state(app: dict) -> dict:
    props = app["properties"]
    return {
        "id": app.get("id"), "location": app.get("location"), "identity": app.get("identity"),
        "tags": app.get("tags"), "environmentId": props.get("environmentId"),
        "workloadProfileName": props.get("workloadProfileName"), "configuration": props["configuration"],
    }


def check_app(app: dict) -> None:
    require(app.get("id", "").casefold() == APP_ID.casefold(), "wrong-app")
    props = app["properties"]
    require(props.get("environmentId", "").casefold() == ENVIRONMENT_ID.casefold(), "wrong-api-environment")
    identity = app.get("identity", {})
    assigned = identity.get("userAssignedIdentities")
    require(identity.get("type") == "UserAssigned" and isinstance(assigned, dict) and len(assigned) == 1,
            "wrong-api-identity")
    if not isinstance(assigned, dict) or any(
        not isinstance(key, str) or not isinstance(value, dict) for key, value in assigned.items()
    ):
        raise Refused("wrong-api-identity")
    require(list(assigned)[0].casefold() == IDENTITY_ID.casefold()
            and next(iter(assigned.values())).get("clientId") == "39f0bdd7-4df0-4862-858c-fd96208d87cc",
            "wrong-api-caller")
    require(props["configuration"].get("activeRevisionsMode") == "Multiple", "multiple-mode-required")



class Azure:
    app_id = APP_ID
    retirable = RETIRABLE

    def __init__(self):
        result = subprocess.run(
            ["az", "account", "get-access-token", "--subscription", SUBSCRIPTION,
             "--resource", "https://management.azure.com/", "--query", "accessToken", "-o", "tsv"],
            capture_output=True, timeout=30, check=False,
        )
        require(result.returncode == 0 and 0 < len(result.stdout) < 32768, "arm-token-unavailable")
        self.token = result.stdout.decode("utf-8").strip()
        require(bool(self.token) and "\n" not in self.token and "\r" not in self.token, "arm-token-invalid")

    def call(self, method: str, path: str, body: dict | None = None, etag: str | None = None):
        require(method in ("GET", "PATCH", "POST"), "method-out-of-scope")
        continuation = not path.startswith("/")
        if continuation:
            require(method == "GET" and body is None, "target-out-of-scope")
            url = revision_nextlink(path, app_id=self.app_id)
        else:
            require(path in (self.app_id, self.app_id + "/revisions")
                    or re.fullmatch(re.escape(self.app_id) + r"/revisions/[a-z0-9-]+(?:/deactivate)?", path)
                    or self.app_id == APP_ID and method == "GET"
                    and path == NETWORK.APPS_GATEWAY_VNET + "/virtualNetworkPeerings",
                    "target-out-of-scope")
            url = transport.Arm.url(
                path, api="2024-05-01" if "virtualNetworkPeerings" in path else API,
            )
        if etag is not None:
            require(isinstance(etag, str) and bool(etag), "etag-invalid")
        if method == "PATCH":
            if body is None:
                raise Refused("patch-out-of-scope")
            require(path == self.app_id and set(body) == {"properties"}
                    and set(body["properties"]) in ({"template"}, {"configuration"}), "patch-out-of-scope")
            if "configuration" in body["properties"]:
                require(body["properties"]["configuration"].keys() == {"ingress"}
                        and body["properties"]["configuration"]["ingress"].keys() == {"traffic"},
                        "configuration-out-of-scope")
        if method == "POST":
            require(re.fullmatch(re.escape(self.app_id) + "/revisions/" + self.retirable + "/deactivate", path)
                    is not None and body is None, "post-out-of-scope")
        headers = {"Authorization": "Bearer " + self.token}
        if etag:
            headers["If-Match"] = etag
        encoded = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            encoded = json.dumps(body, separators=(",", ":"), allow_nan=False).encode()
        status, response_headers, raw = transport.http_request(
            method, url, hosts={"management.azure.com"},
            headers=headers, body=encoded, limit=524288, timeout=30,
        )
        require(status == 200 if method == "GET" else status in (200, 201, 202, 204),
                f"arm-{method.lower()}-status-{status}")
        value = PROVENANCE.strict_json(raw) if raw else {}
        if method == "POST" and not isinstance(value, dict):
            # Deactivate answers with a bare JSON string; its effect is confirmed by readback.
            value = {}
        require(isinstance(value, dict), "arm-shape")
        return value, response_headers.get("etag") or value.get("etag")

    def get(self, path: str):
        return self.call("GET", path)

    def patch(self, body: dict, etag: str | None):
        return self.call("PATCH", self.app_id, body, etag)

    def deactivate(self, revision: str, serving: str | set[str]):
        serving_names = {serving} if isinstance(serving, str) else serving
        require(re.fullmatch(self.retirable, revision) is not None and revision not in serving_names,
                "deactivate-out-of-scope")
        return self.call("POST", self.app_id + "/revisions/" + revision + "/deactivate")


def health(revision: dict) -> dict:
    host = revision["properties"].get("fqdn")
    require(isinstance(host, str) and re.fullmatch(
        re.escape(APP) + "--(?:" + GW_SUFFIX + "|" + ON_SUFFIX + r")\.[a-z0-9.-]+\.azurecontainerapps\.io",
        host,
    ) is not None, "revision-health-origin")
    results = {}
    for path in ("/health/live", "/health/ready"):
        status, _, raw = transport.http_request(
            "GET", f"https://{host}{path}", hosts={host}, limit=4096, timeout=20,
        )
        value = PROVENANCE.strict_json(raw)
        require(status == 200 and isinstance(value, dict) and value.get("status") == "ok", "revision-health")
        results[path] = status
    return results


def wait_traffic(azure, expected: list, failure: str):
    # Ingress traffic PATCHes are accepted asynchronously (202); poll the same app read.
    sleep, clock = time.sleep, time.monotonic
    deadline = clock() + 300
    while True:
        app, _ = azure.get(APP_ID)
        if app["properties"]["configuration"]["ingress"]["traffic"] == expected:
            return app
        require(clock() < deadline, failure)
        sleep(10)


def wait_revision(azure, name: str, template: dict, *, sleep=time.sleep, clock=time.monotonic,
                  app_id: str = APP_ID):
    deadline = clock() + 600
    while clock() < deadline:
        try:
            revision, _ = azure.get(app_id + "/revisions/" + name)
        except Refused as exc:
            if str(exc) != "arm-get-status-404":
                raise
            sleep(10)
            continue
        props = revision.get("properties", {})
        if props.get("healthState") == "Healthy" and props.get("provisioningState") == "Provisioned":
            require(revision.get("name") == name and props.get("active") is True
                    and same_template(props["template"], template), "new-revision-template")
            return revision
        require(props.get("provisioningState") not in ("Failed", "Canceled"), "new-revision-failed")
        sleep(10)
    raise Refused("revision-readiness-timeout")


EVENT_LIMIT = 1 << 20


def dispatch_binding(env: dict, operation: str) -> str:
    """The preview binding typed into this exact dispatch, read only from the runner's event payload.

    Job and step environments are printed in public run logs, so the workflow never expands it there.
    """
    require("MEDIA_BINDING" not in env, "dispatch-binding-in-environment")
    path, event = env.get("GITHUB_EVENT_PATH", ""), None
    if path:
        try:
            with open(path, "rb") as handle:
                raw = handle.read(EVENT_LIMIT + 1)
            event = PROVENANCE.strict_json(raw) if len(raw) <= EVENT_LIMIT else None
        except (OSError, PROVENANCE.ProvenanceError):
            event = None
    inputs = event.get("inputs") if isinstance(event, dict) else None
    if not (env.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and isinstance(inputs, dict)
            and inputs.get("operation") == operation
            and inputs.get("media_profile", "") == env.get("MEDIA_PROFILE", "")
            and isinstance(inputs.get("preview_binding", ""), str)):
        raise Refused("dispatch-event")
    return inputs.get("preview_binding", "")


def admit_release(env: dict, *, dry_run: bool) -> None:
    require(env.get("GITHUB_REPOSITORY") == "ian-t-adams/AI4IA"
            and env.get("GITHUB_REF") == "refs/heads/main"
            and env.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
            and env.get("GITHUB_RUN_ATTEMPT") == "1"
            and env.get("AZURE_SUBSCRIPTION_ID") == SUBSCRIPTION
            and env.get("AZURE_ENV_NAME") == "slurmfactory"
            and env.get("AI4IA_API_NETWORK_PHASE") == "private"
            and env.get("AI4IA_APPS_GATEWAY_STAGE_ENABLED") == "true"
            and env.get("AI4IA_APPS_RELEASE_ACTION") in ACTIONS
            # Flag-off is not a lane: startup refuses it once the app-local proxy is gone.
            and env.get(FLAG) == "true", "release-admission")
    action = env["AI4IA_APPS_RELEASE_ACTION"]
    binding = dispatch_binding(env, "apps-preview" if dry_run and action == "rollout" else "apps-" + action)
    if env.get("MEDIA_PROFILE"):
        # The member profile has no approval document: the reviewed source and gateway grant are the approval.
        approval = len(env.get("MEDIA_APPROVAL", "").encode())
        require(env["MEDIA_PROFILE"] in MEDIA_PROFILES
                and env["AI4IA_APPS_RELEASE_ACTION"] == "rollout"
                and env.get("AI4IA_DEPLOYMENT_ENABLED") == "false"
                and env.get("AI4IA_PRIVATE_STEP") == "foundation" and env.get("AI4IA_RELEASE_PROVISION") == "false"
                and env.get("MEDIA_EXTRA_RELEASE_INPUTS") == "false"
                and env.get("AI4IA_RELEASE_SOURCE_SHA") == env.get("GITHUB_SHA")
                and (approval == 0 if env["MEDIA_PROFILE"] == MEMBER_PROFILE else 0 < approval <= 4096),
                "media-profile-admission")
    else:
        require(not env.get("MEDIA_APPROVAL") and not binding, "media-profile-required")


def rollout_template(serving_template: dict, image: str, suffix: str) -> dict:
    require(re.fullmatch(ON_SUFFIX, suffix) is not None, "revision-suffix")
    # ACA caps the combined app/revision name at 54 characters.
    require(len(APP + "--" + suffix) <= 54, "revision-name-too-long")
    require(re.fullmatch(r"[a-z0-9-]+\.azurecr\.io/ai4ia/api-slurmfactory@sha256:[a-f0-9]{64}", image) is not None,
            "immutable-api-image")
    rows = env_rows(serving_template)
    require(VIDEO_WINDOW not in map(str.upper, rows), "rollback-video-pilot-before-another-rollout")
    require(rows.get(FLAG) == {"name": FLAG, "value": "true"}, "serving-switch-not-on")
    require(rows.get("AI4IA_PRIVATE_RECOVERY_CANDIDATE", {}).get("value") == "false",
            "private-api-not-activated")
    result = deepcopy(serving_template)
    result["revisionSuffix"] = suffix
    container = result["containers"][0]
    container["image"] = image
    # A serving avatar profile re-enabled three of these rows; rollout validates what it keeps.
    dropped = LEGACY_ENV - AVATAR_ROWS if AVATAR_ONLY in rows else LEGACY_ENV
    container["env"] = [row for row in container["env"] if row["name"] not in dropped]
    for collection in ("containers", "initContainers"):
        for item in result.get(collection) or []:
            resources = item.get("resources")
            if isinstance(resources, dict):
                resources.pop("ephemeralStorage", None)
    env_rows(result)
    require(not [row for row in container["env"] if row.get("secretRef") in LEGACY_SECRETS],
            "legacy-secret-reference")
    return result


def serving(revision: dict, name: str, failure: str) -> dict:
    props = revision.get("properties", {})
    require(revision.get("name") == name and props.get("active") is True
            and props.get("healthState") == "Healthy"
            and props.get("provisioningState") == "Provisioned", failure)
    return props


def traffic_state(app: dict) -> tuple[str, str | None]:
    """Return the serving revision and any staged proof revision.

    Accepted shapes: the steady single unlabeled gwon row at 100%, or that row
    followed by exactly one other gwon row at weight 0 under ``PROOF_LABEL``.
    """
    check_app(app)
    traffic = app["properties"]["configuration"]["ingress"].get("traffic")
    require(isinstance(traffic, list) and len(traffic) in (1, 2)
            and all(isinstance(row, dict) for row in traffic), "serving-traffic-not-exact")
    if not isinstance(traffic, list):
        raise Refused("serving-traffic-not-exact")
    first = traffic[0]
    require(set(first) == {"revisionName", "weight"}
            and type(first["weight"]) is int and first["weight"] == 100,
            "serving-traffic-not-exact")
    name = first["revisionName"]
    require(isinstance(name, str) and (
        re.fullmatch(ON_NAME, name) is not None
        # The exception serves only alone; it is never paired with a staged proof.
        or name == EXCEPTION_REVISION and len(traffic) == 1
    ), "serving-traffic-not-exact")
    if len(traffic) == 1:
        return name, None
    staged = traffic[1]
    require(set(staged) == {"revisionName", "weight", "label"}
            and type(staged["weight"]) is int and staged["weight"] == 0
            and staged["label"] == PROOF_LABEL
            and isinstance(staged["revisionName"], str)
            and re.fullmatch(ON_NAME, staged["revisionName"]) is not None
            and staged["revisionName"] != name, "serving-traffic-not-exact")
    return name, staged["revisionName"]


def serving_name(app: dict) -> str:
    """The single unlabeled gwon row at 100% is the only accepted steady state."""
    name, staged = traffic_state(app)
    # Rollout and retire never run over a pending proof: promote or discard it first.
    require(staged is None, "staged-proof-pending")
    return name


def check_exception(revision: dict, matches) -> None:
    """Pin the live out-of-band revision before it is used as serving or rollback target."""
    props = serving(revision, EXCEPTION_REVISION, "exception-revision-not-healthy")
    running = props.get("runningState")
    require(isinstance(running, str) and running.casefold() in ROLLOUT.RUNNING_STATES,
            "exception-revision-not-running")
    template = props.get("template")
    # ARM serializes the revision's own suffix as null (or omits it); any value refuses.
    require(revision.get("id") == EXCEPTION_REVISION_ID and isinstance(template, dict)
            and template.get("revisionSuffix") is None, "exception-revision-identity")
    if not isinstance(template, dict):
        raise Refused("exception-revision-identity")
    image = container_image(revision)
    require(isinstance(image, str) and image.endswith("@" + EXCEPTION_IMAGE_DIGEST) and re.fullmatch(
        r"[a-z0-9-]+\.azurecr\.io/ai4ia/api-slurmfactory@sha256:[a-f0-9]{64}", image) is not None,
        "exception-revision-image")
    admins = env_rows(template).get("AI4IA_ADMIN_SUBJECTS")
    require(isinstance(admins, dict) and set(admins) == {"name", "value"}
            and isinstance(admins["value"], str)
            and hashlib.sha256(admins["value"].encode("utf-8")).hexdigest() == EXCEPTION_ADMIN_SUBJECTS_SHA256,
            "exception-revision-admins")
    require(matches(template), "exception-revision-template-drift")


def matches_desired(template: dict, desired: dict) -> bool:
    """The pinned template is the desired one, or desired is its rollout (image/suffix only)."""
    if same_template(template, desired):
        return True
    image = container_image({"properties": {"template": desired}})
    suffix = desired.get("revisionSuffix")
    if not isinstance(image, str) or not isinstance(suffix, str) or re.fullmatch(ON_SUFFIX, suffix) is None:
        return False
    try:
        return same_template(rollout_template(template, image, suffix), desired)
    except Refused:
        return False


def pin_exception(azure, app: dict, name: str) -> None:
    if name == EXCEPTION_REVISION:
        revision, _ = azure.get(APP_ID + "/revisions/" + name)
        check_exception(revision, lambda template: matches_desired(template, app["properties"]["template"]))


def staged_traffic(serving_revision: str, staged: str) -> list:
    return [{"revisionName": serving_revision, "weight": 100},
            {"revisionName": staged, "weight": 0, "label": PROOF_LABEL}]


def label_fqdn(app: dict) -> str:
    """ACA label host: ``<app>---<label>.<environment domain>``."""
    host = app["properties"]["configuration"]["ingress"].get("fqdn")
    require(isinstance(host, str) and re.fullmatch(
        re.escape(APP) + r"\.[a-z0-9.-]+\.azurecontainerapps\.io", host,
    ) is not None, "label-fqdn-unavailable")
    return APP + "---" + PROOF_LABEL + host[len(APP):]


def container_image(revision: dict) -> object:
    containers = revision.get("properties", {}).get("template", {}).get("containers")
    if not isinstance(containers, list) or len(containers) != 1 or not isinstance(containers[0], dict):
        return None
    return containers[0].get("image")


def inventory(azure, *, app_id: str = APP_ID) -> list:
    path = app_id + "/revisions"
    row_limit = MAX_WEB_REVISION_ROWS if app_id == transport.APPS["web"] else MAX_REVISION_ROWS
    seen = set()
    revisions = {}
    total = 0
    for _ in range(MAX_REVISION_PAGES):
        existing, _ = azure.get(path)
        require(isinstance(existing, dict) and set(existing) <= {"value", "nextLink"}
                and isinstance(existing.get("value"), list)
                and all(isinstance(row, dict) and isinstance(row.get("name"), str)
                        and isinstance(row.get("properties"), dict) for row in existing["value"]),
                "revision-inventory-incomplete")
        total += len(existing["value"])
        require(total < row_limit, "revision-inventory-incomplete")
        for row in existing["value"]:
            previous = revisions.get(row["name"])
            require(previous is None or digest(previous) == digest(row),
                    "revision-inventory-duplicate-conflict")
            revisions[row["name"]] = row
        nextlink = existing.get("nextLink")
        if nextlink is None:
            return list(revisions.values())
        path = revision_nextlink(nextlink, app_id=app_id)
        require(path not in seen, "revision-inventory-nextlink-loop")
        seen.add(path)
    raise Refused("revision-inventory-incomplete")


def check_peering(azure) -> None:
    peerings, _ = azure.get(NETWORK.APPS_GATEWAY_VNET + "/virtualNetworkPeerings")
    require(set(peerings) <= {"value", "nextLink"} and peerings.get("nextLink") is None
            and isinstance(peerings.get("value"), list)
            and len(peerings["value"]) == 1, "gateway-peering")
    raw_peer = peerings["value"][0]
    require(isinstance(raw_peer, dict) and isinstance(raw_peer.get("properties"), dict),
            "gateway-peering-shape")
    peer = {
        key: raw_peer["properties"].get(key) for key in (
            "remoteVirtualNetwork", "remoteAddressSpace", "peeringState", "peeringSyncLevel",
            "allowVirtualNetworkAccess", "allowForwardedTraffic", "allowGatewayTransit", "useRemoteGateways",
        )
    }
    peer["id"] = raw_peer.get("id")
    require(NETWORK.valid_apps_gateway_peering(peer, NETWORK.APPS_GATEWAY_VNET),
            "gateway-peering")


def record(output: Path, result: dict) -> None:
    # Exclusive creation persists the dispatch decision before any ARM write.
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, sort_keys=True)


CONSOLE_REDACTED = "[redacted: read execution.json from the release artifact]"


def console_result(result: dict) -> dict:
    """Workflow logs are public, so only the retained receipt carries a media preview binding."""
    media = result.get("media")
    if not isinstance(media, dict) or "previewBinding" not in media:
        return result
    return {**result, "media": {**media, "previewBinding": CONSOLE_REDACTED}}


def confirm_unchanged(azure, app: dict, etag) -> str:
    again, fresh_etag = azure.get(APP_ID)
    require(digest(again) == digest(app) and etag == fresh_etag, "app-changed-before-dispatch")
    return fresh_etag


def with_traffic(app: dict, traffic: list) -> str:
    expected = deepcopy(protected_state(app))
    expected["configuration"]["ingress"]["traffic"] = traffic
    return digest(expected)


def lane_baseline(app: dict, rows: list, staged: str | None) -> dict:
    """The stage-time state promote/discard must still observe: serving traffic and
    every active revision except the proof, with its image digest."""
    current, live_staged = traffic_state(app)
    require(live_staged == staged, "staged-label-missing" if staged else "staged-proof-pending")
    active = sorted(
        ({"name": row["name"], "image": container_image(row)} for row in rows
         if row["name"] != staged and row["properties"].get("active") is not False),
        key=lambda item: item["name"],
    )
    return {"traffic": [{"revisionName": current, "weight": 100}], "activeRevisions": active}


def discard_baseline(traffic: list, rows: list, staged: str) -> dict:
    active = sorted(
        ({"name": row["name"], "image": container_image(row)} for row in rows
         if row["name"] != staged and row["properties"].get("active") is not False),
        key=lambda item: item["name"],
    )
    return {"traffic": deepcopy(traffic), "activeRevisions": active}


def discarded_proof(app: dict, rows: list) -> bool:
    """After apps-discard the desired template is the deactivated proof's template."""
    return any(
        re.fullmatch(ON_NAME, row["name"]) is not None
        and row["properties"].get("active") is False
        and isinstance(row["properties"].get("template"), dict)
        and same_template(app["properties"]["template"], row["properties"]["template"])
        for row in rows
    )


def retired_video_template(app: dict, rows: list, serving_template: dict) -> bool:
    """Traffic rollback leaves ACA's desired template on the retired pilot."""
    desired = app["properties"]["template"]
    if not VIDEO_ENV.issubset(env_rows(desired)) or not discarded_proof(app, rows):
        return False
    if VIDEO_ENV.intersection(env_rows(serving_template)):
        return False
    ordinary = deepcopy(desired)
    container = ordinary["containers"][0]
    container["env"] = [row for row in container["env"] if row["name"] not in VIDEO_ENV]
    return matches_desired(serving_template, ordinary)


def retired_member_template(app: dict, rows: list, serving_template: dict) -> bool:
    """After rollback and retirement ACA's desired template stays on the retired member revision."""
    desired = app["properties"]["template"]
    if (MEMBER_FLAG not in env_rows(desired) or MEMBER_FLAG in env_rows(serving_template)
            or not discarded_proof(app, rows)):
        return False
    ordinary = deepcopy(desired)
    container = ordinary["containers"][0]
    container["env"] = [row for row in container["env"] if row["name"] not in MEMBER_ROWS]
    return matches_desired(serving_template, ordinary)


# Settings whose workers would start in a 0% revision and consume shared work.
BACKGROUND_WORKER_ENV = frozenset({
    "AI4IA_DURABLE_WORKFLOWS_ENABLED", "AI4IA_WORKFLOW_APPROVALS_ENABLED",
    "AI4IA_WORKFLOW_SCHEDULING_ENABLED",
})
PROOF_OWNER_ENV = "AI4IA_PROOF_OWNER_OID"
GUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"


def video_grant_bytes() -> bytes:
    return (API_DATA / "apps_video_models.json").read_bytes()


def media_main(env: dict) -> None:
    head = PROVENANCE.strict_json(PROVENANCE.run_bounded(
        ["gh", "api", f"repos/{env['GITHUB_REPOSITORY']}/git/ref/heads/main"], limit=32768, timeout=30,
    ))
    require(isinstance(head, dict) and isinstance(head.get("object"), dict)
            and head["object"].get("sha") == env["GITHUB_SHA"], "media-main-drift")


def media_time(value: str) -> datetime:
    require(isinstance(value, str) and bool(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{3})?Z", value)),
            "media-time")
    return datetime.fromisoformat(value)


def env_literal(rows: dict, name: str, default: str | None = None) -> str:
    if name not in rows and default is not None:
        return default
    row = rows.get(name, {})
    require(set(row) == {"name", "value"} and isinstance(row["value"], str), "media-env-shape")
    return row["value"]


def media_rows(template: dict, *, avatar: bool = False) -> dict:
    """Shared media prerequisites. ``avatar`` only after video_avatar verified the serving profile;
    otherwise no avatar row may remain, so a missing marker never reads as an avatar-free template."""
    rows = env_rows(template)

    def literal(name: str, default: str | None = None) -> str:
        return env_literal(rows, name, default)

    require(all(key == key.upper() and not key.startswith("AI4IA_APPS_VIDEO_") for key in rows
                if key.upper().startswith("AI4IA_"))
            and (AVATAR_ONLY in rows if avatar else not AVATAR_ROWS & rows.keys())
            and literal("AI4IA_ENV") == "prod" and literal("AI4IA_AUTH_PROVIDER") == "entra"
            and literal("AI4IA_ALLOW_DEV_AUTH", "false").lower() == "false"
            and literal("AI4IA_SESSION_STORE") == "cosmos" and literal("AI4IA_PRIVATE_COSMOS_REQUIRED") == "true"
            and literal("AI4IA_GROUP_POLICY_ENABLED").lower() == "true" and literal("AI4IA_GROUP_POLICY_JSON")
            and literal("AI4IA_HARD_QUOTA_ENABLED", "false").lower() == "false"
            and literal("AI4IA_USAGE_METERING_ENABLED", "true").lower() == "true"
            and literal("AI4IA_ENTITLEMENTS_ENABLED", "true").lower() == "true"
            and literal("AI4IA_DATA_RESIDENCY", "global") == "global"
            and not literal("AI4IA_APPS_GATEWAY_CONFIG_PATH", "")
            and literal("AI4IA_IMAGE_BLOB_CONTAINER", "images") == "images"
            and re.fullmatch(r"https://[a-z0-9]{3,24}\.blob\.core\.windows\.net/?",
                             literal("AI4IA_IMAGE_BLOB_ACCOUNT_URL")), "media-prerequisites")
    return rows


def video_isolated(rows: dict) -> bool:
    """No video, media-attribution or manifest-override row, so video jobs stay off."""
    return not any(name.upper().startswith(VIDEO_ISOLATION_PREFIXES)
                   or name.upper() == "AI4IA_APPS_GATEWAY_CONFIG_PATH" for name in rows)


def role_or_group(claim: str, selector: str) -> bool:
    return (isinstance(selector, str) and 0 < len(selector) <= 256 and selector == selector.strip()
            and selector.isprintable() and "*" not in selector
            and (claim == "roles" or claim == "groups" and re.fullmatch(GUID, selector) is not None))


def avatar_selector(claim: str, selector: str, rows: dict) -> bool:
    """A role, group, or the fixed admins selector over the existing admin subjects.

    ``admins`` names AI4IA_ADMIN_SUBJECTS rather than carrying an identity, and
    requires that setting to remain a plain list of canonical object IDs beside a
    canonical home tenant. Neither value is copied into the result.
    """
    if claim != "admins":
        return role_or_group(claim, selector)
    subjects = [item.strip() for item in env_literal(rows, "AI4IA_ADMIN_SUBJECTS", "").split(",")]
    return (selector == "AI4IA_ADMIN_SUBJECTS"
            and re.fullmatch(GUID, env_literal(rows, "AI4IA_ENTRA_TENANT_ID", "")) is not None
            and all(re.fullmatch(GUID, subject) for subject in subjects))


def video_profile(receipt: dict, template: dict, approval: dict, *, serving: dict | None = None,
                  domain: str = "") -> dict:
    """Project only five API settings. Do not change claims or the global policy.

    The candidate may keep only the serving admin text avatar profile (video_avatar), unchanged.
    """
    require(set(approval) == {"profile", "receiptSha256", "grantSha256", "pilotSha256", "authorizationId", "claim", "value",
                              "startsAt", "expiresAt"}
            and approval["profile"] == VIDEO_PROFILE and approval["receiptSha256"] == digest(receipt),
            "video-approval")
    authorization = approval["authorizationId"]
    require(isinstance(authorization, str) and re.fullmatch(
        r"[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}", authorization,
    ), "video-authorization")
    start, end = map(media_time, (approval["startsAt"], approval["expiresAt"]))
    now = datetime.fromtimestamp(time.time(), timezone.utc)
    require(timedelta(0) < end - start <= timedelta(minutes=30)
            and now < end and start <= now + timedelta(minutes=30), "video-window")
    claim, selector = approval["claim"], approval["value"]
    require(role_or_group(claim, selector) or (
        claim == "subject" and isinstance(selector, str) and re.fullmatch(r"[a-f0-9]{64}", selector)
    ), "video-selector")
    grant_bytes = video_grant_bytes()
    require(len(grant_bytes) == 275 and hashlib.sha256(grant_bytes).hexdigest()
            == approval["grantSha256"] == VIDEO_CANDIDATE_SHA256, "video-grant-digest")
    grant = PROVENANCE.strict_json(grant_bytes)
    prices = PROVENANCE.strict_json((API_DATA / "apps_video_prices.json").read_bytes())
    models = [row["id"] for row in prices["models"]]
    require(prices["schemaVersion"] == 2 and len(models) == len(set(models)) == 5
            and media_time(prices["validFrom"]) <= start < end <= media_time(prices["validUntil"])
            and isinstance(grant, dict) and type(grant.get("schemaVersion")) is int
            and grant == {"schemaVersion": 1, "models": [{"id": model} for model in models]}, "video-grant")
    names = env_rows(template).keys()
    require(not any(name.startswith(AVATAR_PREFIXES) for name in names - AVATAR_ROWS),
            "video-avatar-profile")
    avatar = AVATAR_ONLY in names and video_avatar(template, serving, domain)
    rows = media_rows(template, avatar=avatar)
    if avatar:
        turbo = "fal-minimax-h3-max-turbo"
        require(turbo in models, "video-grant")
        models = [turbo]
    require(not env_literal(rows, "AI4IA_ADMIN_API_SECRET", ""), "video-prerequisites")
    tenant = env_literal(rows, "AI4IA_ENTRA_TENANT_ID")
    subjects = [item.strip() for item in env_literal(rows, "AI4IA_ADMIN_SUBJECTS").split(",")]
    selected = [subject for subject in subjects if re.fullmatch(GUID, subject)
                and hashlib.sha256(f"ai4ia.video-pilot/v1\n{tenant}\n{subject}".encode()).hexdigest()
                == approval["pilotSha256"]]
    require(re.fullmatch(GUID, tenant) and len(selected) == 1 and authorization not in [tenant, *subjects],
            "video-pilot-identity")
    if claim == "subject":
        # Only this selector is derived from the release. Bind every other approval field first.
        release = digest({k: v for k, v in approval.items() if k != "value"})
        require(selector == hashlib.sha256(
            f"ai4ia.video-subject/v1\n{release}\n{tenant}\n{selected[0]}".encode()
        ).hexdigest(), "video-selector")
    else:
        release = digest(approval)
    principal = hashlib.sha256(
        f"ai4ia.video-qualification/v1\n{release}\n{tenant}\n{selected[0]}".encode()
    ).hexdigest()
    window = {
        "version": 2, "release": release, "principal": principal,
        "authorization": hashlib.sha256(f"ai4ia.video-authorization/v2\n{authorization}".encode()).hexdigest(),
        "startsAt": approval["startsAt"], "expiresAt": approval["expiresAt"],
        "domains": {
            name: {"default": {}, "mappings": [{"claim": claim, "value": selector, "allow": allowed}]}
            for name, allowed in (("models", ["video"]), ("videoModels", models))
        },
    }
    additions = {
        "AI4IA_APPS_VIDEO_JOBS_MODE": "paid",
        "AI4IA_APPS_VIDEO_JOBS_PILOT_PRINCIPALS": f"{tenant}/{selected[0]}",
        "AI4IA_APPS_VIDEO_JOBS_PAID_MODELS": ",".join(models),
        "AI4IA_APPS_VIDEO_QUALIFICATION_RELEASE": release,
        VIDEO_WINDOW: json.dumps(window, separators=(",", ":"), ensure_ascii=False),
    }
    template["containers"][0]["env"].extend({"name": k, "value": v} for k, v in additions.items())
    return {"profile": VIDEO_PROFILE, "release": release, "models": models,
            "startsAt": approval["startsAt"], "expiresAt": approval["expiresAt"], "addedEnv": sorted(additions)}


def project_avatar(template: dict, *, claim: str, selector: str, create: bool, voice_origin: str,
                   model: str, seconds: int, domain: str) -> dict:
    require(type(seconds) is int and 1 <= seconds <= 3600, "avatar-selector-or-limit")
    require(isinstance(voice_origin, str) and re.fullmatch(
        r"wss://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.azure-api\.net", voice_origin,
    ) and len(domain) <= 253 and re.fullmatch(WEB_DOMAIN, domain), "avatar-origins")
    catalog = PROVENANCE.strict_json((API_DATA / "voice_provider_catalog.json").read_bytes())
    speech = [p for p in catalog["providers"] if p["id"] == "speech_voice_live"]
    require(model == AVATAR_MODEL and len(speech) == 1
            and len([m for m in speech[0]["managedModels"] if m["id"] == model
                     and m["initialRegion"] == catalog["photoAvatars"]["homeRegion"]
                     and m["apiVersion"] == "2026-04-10"]) == 1, "avatar-model")
    rows = media_rows(template)
    require(avatar_selector(claim, selector, rows), "avatar-selector-or-limit")
    require(env_literal(rows, "AI4IA_PHOTO_AVATAR_BLOB_ACCOUNT_URL") == env_literal(rows, "AI4IA_IMAGE_BLOB_ACCOUNT_URL")
            and env_literal(rows, "AI4IA_PHOTO_AVATAR_BLOB_CONTAINER") == "avatars"
            and env_literal(rows, "AI4IA_VOICE_PROVIDER_ALLOWLIST") in ("azure_openai", "azure_openai,speech_voice_live")
            and env_literal(rows, "AI4IA_VOICE_DEFAULT_PROVIDER") == "azure_openai", "avatar-prerequisites")
    policy = PROVENANCE.strict_json(env_literal(rows, "AI4IA_GROUP_POLICY_JSON").encode())
    require(isinstance(policy, dict), "avatar-policy")
    domains = policy.setdefault("domains", {})
    grant = {"default": {"allow": []}, "mappings": [
        {"claim": claim, "value": selector, "allow": ["use", "create"] if create else ["use"]},
    ]}
    require(isinstance(domains, dict) and "zones" not in domains
            and domains.get("avatars", grant) == grant, "avatar-policy-conflict")
    changes = {"AI4IA_VOICE_PROVIDER_ALLOWLIST": "speech_voice_live", "AI4IA_VOICE_DEFAULT_PROVIDER": "speech_voice_live"}
    if "avatars" not in domains:
        domains["avatars"] = grant
        changes["AI4IA_GROUP_POLICY_JSON"] = json.dumps(policy, separators=(",", ":"), ensure_ascii=False)
        require(len(changes["AI4IA_GROUP_POLICY_JSON"].encode()) <= 65536, "avatar-policy-size")
    additions = {
        "AI4IA_SPEECH_TRANSPORT": "apps_gateway", "AI4IA_SPEECH_APPS_REALTIME_ORIGIN": voice_origin,
        "AI4IA_SPEECH_APPS_MODEL": model, "AI4IA_SPEECH_VOICE_LIVE_ENABLED": "true",
        "AI4IA_REALTIME_ALLOWED_ORIGINS": "https://" + domain, "AI4IA_PHOTO_AVATARS_ENABLED": "true",
        AVATAR_ONLY: "true", "AI4IA_APPS_AVATAR_LIVE_MAX_SECONDS": str(seconds),
        "AI4IA_APPS_AVATAR_TEXT_CREATE_ENABLED": str(create).lower(), "AI4IA_APPS_AVATAR_DELETE_ENABLED": "false",
    }
    require(not additions.keys() & rows.keys(), "avatar-settings-already-present")
    for key, value in changes.items():
        rows[key]["value"] = value
    template["containers"][0]["env"].extend({"name": k, "value": v} for k, v in additions.items())
    require(video_isolated(env_rows(template)), "avatar-video-isolation")
    return {"model": model, "liveMaxSeconds": seconds, "previewCopy": create,
            "addedEnv": sorted(additions), "changedEnv": sorted(changes)}


def avatar_profile(receipt: dict, template: dict, approval: dict, domain: str) -> dict:
    require(set(approval) == {"profile", "receiptSha256", "claim", "value", "voiceOrigin", "model",
                              "liveMaxSeconds", "previewCopy"}
            and approval["profile"] in AVATAR_PROFILES and approval["receiptSha256"] == digest(receipt),
            "avatar-approval")
    create = approval["profile"] == "avatar-text-v1"
    require(approval["previewCopy"] is create, "avatar-preview-approval")
    details = project_avatar(template, claim=approval["claim"], selector=approval["value"], create=create,
                             voice_origin=approval["voiceOrigin"], model=approval["model"],
                             seconds=approval["liveMaxSeconds"], domain=domain)
    return {"profile": approval["profile"], **details}


def carry_avatar(template: dict, domain: str) -> None:
    """Ordinary releases copy serving avatar rows only while they are exactly a valid projection.

    The rows are removed and re-projected from their own selector, limits, model and
    origin against today's checks (including the admins designation) and the
    configured web domain; any difference refuses rather than carrying unverified rows.
    """
    rows = env_rows(template)
    if AVATAR_ONLY not in rows:
        return
    # Serving member video rows are carry_member's to verify; they ride along unchanged here.
    member = {name: rows[name] for name in MEMBER_ROWS & rows.keys()} if MEMBER_FLAG in rows else {}
    try:
        values = {name: env_literal(rows, name) for name in AVATAR_ROWS}
        mappings = PROVENANCE.strict_json(
            env_literal(rows, "AI4IA_GROUP_POLICY_JSON").encode())["domains"]["avatars"]["mappings"]
        require(isinstance(mappings, list) and len(mappings) == 1 and isinstance(mappings[0], dict)
                and re.fullmatch(r"[1-9][0-9]{0,3}", values["AI4IA_APPS_AVATAR_LIVE_MAX_SECONDS"]) is not None,
                "avatar-carry-shape")
        base = deepcopy(template)
        container = base["containers"][0]
        container["env"] = [row for row in container["env"] if row["name"] not in AVATAR_ROWS | member.keys()]
        for name in ("AI4IA_VOICE_PROVIDER_ALLOWLIST", "AI4IA_VOICE_DEFAULT_PROVIDER"):
            require(env_literal(rows, name) == "speech_voice_live", "avatar-carry-shape")
            env_rows(base)[name]["value"] = "azure_openai"
        project_avatar(
            base, claim=mappings[0].get("claim"), selector=mappings[0].get("value"),
            create=values["AI4IA_APPS_AVATAR_TEXT_CREATE_ENABLED"] == "true",
            voice_origin=values["AI4IA_SPEECH_APPS_REALTIME_ORIGIN"], model=values["AI4IA_SPEECH_APPS_MODEL"],
            seconds=int(values["AI4IA_APPS_AVATAR_LIVE_MAX_SECONDS"]), domain=domain,
        )
        container["env"].extend(deepcopy(list(member.values())))
        require(env_rows(base) == rows, "avatar-carry-drift")
    except Refused as exc:
        raise Refused(f"avatar-carry-unverified ({exc})") from None
    except (KeyError, TypeError, ValueError, AttributeError):
        raise Refused("avatar-carry-unverified") from None


def video_avatar(template: dict, serving: dict | None, domain: str) -> bool:
    """Admit only the serving admin avatar-text-v1 60-second profile beside a video window.

    The candidate env must equal the serving env, so legacy cleanup removes nothing and no
    row changes, and remain carry_avatar's exact re-projection (Speech only, fixed model,
    approved origin, web domain, matching store, deletion off). Nothing is projected here.
    """
    rows = env_rows(template)
    require(isinstance(serving, dict) and env_rows(serving) == rows, "video-avatar-profile")
    try:
        carry_avatar(deepcopy(template), domain)
        mappings = PROVENANCE.strict_json(
            env_literal(rows, "AI4IA_GROUP_POLICY_JSON").encode())["domains"]["avatars"]["mappings"]
    except (Refused, KeyError, TypeError, ValueError):
        raise Refused("video-avatar-profile") from None
    require(mappings == [VIDEO_AVATAR_GRANT]
            and env_literal(rows, "AI4IA_APPS_AVATAR_LIVE_MAX_SECONDS") == VIDEO_AVATAR_SECONDS,
            "video-avatar-profile")
    return True


def project_member(template: dict, domain: str) -> dict:
    """Ordinary signed-in member video: add four API settings, change no policy, identity or row.

    The governed policy must define none of the models, videoModels or zones domains, so the
    API's member grant (video category, the five issued profiles) applies unchanged. A serving
    avatar profile must remain carry_avatar's exact re-projection. Prices must be current:
    after they expire every projection, including carry_member, refuses until they are refreshed.
    """
    rows = env_rows(template)
    require(video_isolated(rows)
            and not any(name.startswith(AVATAR_PREFIXES) for name in rows.keys() - AVATAR_ROWS),
            "member-isolation")
    avatar = AVATAR_ONLY in rows
    rows = media_rows(template, avatar=avatar)
    policy = PROVENANCE.strict_json(env_literal(rows, "AI4IA_GROUP_POLICY_JSON").encode())
    domains = policy.get("domains", {}) if isinstance(policy, dict) else None
    require(isinstance(domains, dict) and not {"models", "videoModels", "zones"} & domains.keys(), "member-policy")
    tenant = env_literal(rows, "AI4IA_ENTRA_TENANT_ID", "")
    allowed = [item.strip() for item in env_literal(rows, "AI4IA_ENTRA_ALLOWED_TENANTS", tenant).split(",")]
    require(re.fullmatch(GUID, tenant) is not None and tenant in allowed
            and env_literal(rows, "AI4IA_CHAT_PILOT_ISOLATION_ENABLED", "false").lower() == "false"
            and not env_literal(rows, "AI4IA_ADMIN_API_SECRET", ""), "member-prerequisites")
    if avatar:
        try:
            carry_avatar(deepcopy(template), domain)
        except Refused:
            raise Refused("member-avatar-profile") from None
    grant_bytes = video_grant_bytes()
    require(len(grant_bytes) == 275 and hashlib.sha256(grant_bytes).hexdigest() == VIDEO_CANDIDATE_SHA256,
            "video-grant-digest")
    grant = PROVENANCE.strict_json(grant_bytes)
    prices = PROVENANCE.strict_json((API_DATA / "apps_video_prices.json").read_bytes())
    models = [row["id"] for row in prices["models"]]
    now = datetime.fromtimestamp(time.time(), timezone.utc)
    require(prices["schemaVersion"] == 2 and len(models) == len(set(models)) == 5
            and grant == {"schemaVersion": 1, "models": [{"id": model} for model in models]}, "video-grant")
    require(media_time(prices["validFrom"]) <= now < media_time(prices["validUntil"]), "member-prices-expired")
    additions = {
        "AI4IA_APPS_VIDEO_JOBS_MODE": "paid",
        "AI4IA_APPS_VIDEO_JOBS_PAID_MODELS": ",".join(models),
        MEMBER_FLAG: "true",
        "AI4IA_APPS_MEDIA_ATTRIBUTION_FEATURES": MEMBER_FEATURES,
    }
    require(additions.keys() == MEMBER_ROWS, "member-rows")
    template["containers"][0]["env"].extend({"name": k, "value": v} for k, v in additions.items())
    return {"profile": MEMBER_PROFILE, "models": models, "pricesValidUntil": prices["validUntil"],
            "addedEnv": sorted(additions)}


def member_profile(template: dict, serving: dict, domain: str) -> dict:
    """Enable member video on exactly the serving settings: legacy cleanup may remove nothing."""
    require(isinstance(serving, dict) and env_rows(serving) == env_rows(template), "member-serving-env")
    return project_member(template, domain)


def carry_member(template: dict, domain: str) -> None:
    """Ordinary releases copy serving member rows only while they are exactly a valid projection."""
    rows = env_rows(template)
    if MEMBER_FLAG not in rows:
        return
    try:
        base = deepcopy(template)
        container = base["containers"][0]
        container["env"] = [row for row in container["env"] if row["name"] not in MEMBER_ROWS]
        project_member(base, domain)
        require(env_rows(base) == rows, "member-carry-drift")
    except Refused as exc:
        raise Refused(f"member-carry-unverified ({exc})") from None
    except (KeyError, TypeError, ValueError, AttributeError):
        raise Refused("member-carry-unverified") from None


def member_settings(rows: dict) -> dict | None:
    """Everything a member-video rollback target must share with the serving revision."""
    if MEMBER_FLAG not in rows:
        return None
    try:
        domains = PROVENANCE.strict_json(env_literal(rows, "AI4IA_GROUP_POLICY_JSON").encode())["domains"]
        governed = sorted({"models", "videoModels", "zones"} & domains.keys())
    except (KeyError, TypeError, ValueError, AttributeError):
        governed = None
    return {"governedDomains": governed, **{name: rows.get(name) for name in sorted(MEMBER_ROWS)}}


def avatar_settings(rows: dict) -> dict | None:
    """Everything an avatar rollback target must share with the serving revision."""
    if AVATAR_ONLY not in rows:
        return None
    try:
        domain = PROVENANCE.strict_json(env_literal(rows, "AI4IA_GROUP_POLICY_JSON").encode())["domains"]["avatars"]
    except (KeyError, TypeError, ValueError):
        domain = None
    return {"avatars": domain, **{name: rows.get(name) for name in sorted(AVATAR_CONTEXT)}}


def retired_avatar_template(app: dict, rows: list, serving_template: dict) -> bool:
    """Compare an inactive desired template only; never use its settings to roll forward."""
    desired = app["properties"]["template"]
    values = env_rows(desired)
    # From an avatar revision this is an ordinary rollback: the desired template is drift.
    if AVATAR_ONLY not in values or AVATAR_ONLY in env_rows(serving_template) or not discarded_proof(app, rows):
        return False
    expected = rollout_template(serving_template, container_image({"properties": {"template": desired}}),
                                desired["revisionSuffix"])
    policy = PROVENANCE.strict_json(env_literal(values, "AI4IA_GROUP_POLICY_JSON").encode())
    mappings = policy["domains"]["avatars"]["mappings"]
    require(isinstance(mappings, list) and len(mappings) == 1, "retired-avatar-policy")
    project_avatar(
        expected, claim=mappings[0]["claim"], selector=mappings[0]["value"],
        create=env_literal(values, "AI4IA_APPS_AVATAR_TEXT_CREATE_ENABLED") == "true",
        voice_origin=env_literal(values, "AI4IA_SPEECH_APPS_REALTIME_ORIGIN"),
        model=env_literal(values, "AI4IA_SPEECH_APPS_MODEL"),
        seconds=int(env_literal(values, "AI4IA_APPS_AVATAR_LIVE_MAX_SECONDS")),
        domain=env_literal(values, "AI4IA_REALTIME_ALLOWED_ORIGINS").removeprefix("https://"),
    )
    return same_template(expected, desired)


def media_binding(env: dict, operation: str, intent: dict) -> str:
    binding, dry_run = dispatch_binding(env, operation), operation.endswith("-preview")
    now = int(time.time())
    require(not binding if dry_run else bool(re.fullmatch(r"[0-9]{10}:[a-f0-9]{64}", binding)), "media-binding")
    issued = now if dry_run else int(binding.split(":")[0])
    token = digest({**intent, "issued": issued})
    reviewed = f"{issued}:{token}"
    require(dry_run or (binding == reviewed and 0 <= now - issued <= 1800), "media-preview-changed")
    return reviewed


def media_plan(env: dict, receipt: dict, app: dict, previous: str, rows: list, template: dict, dry_run: bool,
               serving: dict) -> dict:
    require(receipt["sourceCommit"] == env["GITHUB_SHA"]
            and [row["name"] for row in rows if row["properties"].get("active") is not False] == [previous],
            "media-exact-source-and-retired-lane")
    domain = env.get("AI4IA_WEB_CUSTOM_DOMAIN", "")
    if env["MEDIA_PROFILE"] == MEMBER_PROFILE:
        details = member_profile(template, serving, domain)
    else:
        approval = PROVENANCE.strict_json(env["MEDIA_APPROVAL"].encode())
        require(isinstance(approval, dict) and approval.get("profile") == env["MEDIA_PROFILE"], "media-approval")
        if env["MEDIA_PROFILE"] == VIDEO_PROFILE:
            details = video_profile(receipt, template, approval, serving=serving, domain=domain)
        else:
            details = avatar_profile(receipt, template, approval, domain)
    media_main(env)
    # Only the run-specific revision suffix may differ between preview and apply.
    reviewed = media_binding(env, "apps-preview" if dry_run else "apps-rollout", {
        "previous": previous, "protected": protected_state(app),
        "serving": app["properties"]["template"], "receipt": receipt,
        "candidate": {k: v for k, v in template.items() if k != "revisionSuffix"},
    })
    return {**details, "previewBinding": reviewed}


def stage_template(template: dict, owner: str) -> dict:
    rows = env_rows(template)
    for name in BACKGROUND_WORKER_ENV:
        row = rows.get(name)
        require(row is None or set(row) == {"name", "value"}
                and str(row["value"]).strip().lower() in ("false", "0", ""), "background-worker-enabled")
    container = template["containers"][0]
    container["env"] = [row for row in container["env"] if row["name"] != PROOF_OWNER_ENV]
    container["env"].append({"name": PROOF_OWNER_ENV, "value": owner})
    env_rows(template)
    return template


def rollout(env: dict, azure, receipt: dict, output: Path, *, dry_run: bool, health_read,
            stage: bool = False) -> dict:
    app, etag = azure.get(APP_ID)
    previous = serving_name(app)
    # A proof staged beside the exception could be neither promoted nor discarded.
    require(not (stage and previous == EXCEPTION_REVISION), "stage-from-exception-revision")
    pin_exception(azure, app, previous)
    current, _ = azure.get(APP_ID + "/revisions/" + previous)
    props = serving(current, previous, "serving-revision-not-healthy")
    rows = inventory(azure)
    require(same_template(app["properties"]["template"], props["template"])
            or stage and discarded_proof(app, rows)
            or retired_video_template(app, rows, props["template"])
            or retired_member_template(app, rows, props["template"])
            or retired_avatar_template(app, rows, props["template"]), "desired-template-drift")
    run_id = env.get("GITHUB_RUN_ID", "")
    require(re.fullmatch(r"[1-9][0-9]{0,13}", run_id) is not None, "rollout-run-id")
    suffix = "gwon-" + receipt["sourceCommit"][:7] + "-" + run_id
    name = APP + "--" + suffix
    template = rollout_template(props["template"], receipt["image"], suffix)
    if not env.get("MEDIA_PROFILE"):
        # Member rows first: carry_avatar sets them aside only once they are a verified projection.
        carry_member(template, env.get("AI4IA_WEB_CUSTOM_DOMAIN", ""))
        carry_avatar(template, env.get("AI4IA_WEB_CUSTOM_DOMAIN", ""))
    require(not [row for row in rows if row["name"] == name], "revision-already-exists-no-replay")
    before = [{"revisionName": previous, "weight": 100}]
    if stage:
        owner = env.get("AI4IA_APPS_PROOF_OWNER_OID", "").strip().lower()
        require(re.fullmatch(GUID, owner) is not None, "proof-owner-required")
        template = stage_template(template, owner)
        # Only the serving revision may be active, so the stage-time state is the
        # single deterministic rollback/discard target.
        require([row["name"] for row in rows if row["properties"].get("active") is not False] == [previous],
                "stage-requires-retired-lane")
        target = staged_traffic(previous, name)
    else:
        target = [{"revisionName": name, "weight": 100}]
    plan = {"properties": {"template": template}}
    result = {
        "schemaVersion": 2, "action": "stage" if stage else "rollout",
        "previousRevision": previous, "revision": name,
        "image": receipt["image"], "sourceCommit": receipt["sourceCommit"],
        "producerRunId": receipt["runId"], "producerRunAttempt": receipt["runAttempt"],
        "removedEnv": sorted((set(env_rows(props["template"])) & LEGACY_ENV) - env_rows(template).keys()),
        "payloadSha256": digest(plan), "dryRun": dry_run, "trafficBefore": before,
        "asOf": datetime.now(timezone.utc).isoformat(), "dispatched": False,
    }
    if stage:
        baseline = lane_baseline(app, rows, None)
        result.update({"label": PROOF_LABEL, "labelFqdn": label_fqdn(app),
                       "baseline": baseline, "baselineSha256": digest(baseline)})
    if env.get("MEDIA_PROFILE"):
        result["media"] = media_plan(env, receipt, app, previous, rows, template, dry_run, props["template"])
        result["removedEnv"] = sorted(env_rows(props["template"]).keys() - env_rows(template).keys())
        result["payloadSha256"] = digest(plan)
    if dry_run:
        record(output, result)
        return result
    fresh_etag = confirm_unchanged(azure, app, etag)
    if env.get("MEDIA_PROFILE") == VIDEO_PROFILE:
        require(datetime.fromtimestamp(time.time(), timezone.utc) < media_time(result["media"]["expiresAt"]),
                "media-window-expired")
    result["dispatched"] = True
    record(output, result)
    # Multiple mode with traffic pinned: the new revision starts at 0%.
    azure.patch(plan, fresh_etag)
    revision = wait_revision(azure, name, template)
    result["health"] = health_read(revision)
    after, traffic_etag = azure.get(APP_ID)
    require(digest(protected_state(after)) == digest(protected_state(app))
            and same_template(after["properties"]["template"], template), "rollout-protected-state-changed")
    if "media" in result:
        media_main(env)
    if env.get("MEDIA_PROFILE") == VIDEO_PROFILE:
        require(datetime.fromtimestamp(time.time(), timezone.utc) < media_time(result["media"]["expiresAt"]),
                "media-window-expired")
    azure.patch({"properties": {"configuration": {"ingress": {"traffic": target}}}}, traffic_etag)
    final = wait_traffic(azure, target, "rollout-traffic-unconfirmed")
    require(digest(protected_state(final)) == with_traffic(app, target), "rollout-protected-state-changed")
    retained, _ = azure.get(APP_ID + "/revisions/" + previous)
    serving(retained, previous, "previous-revision-not-retained")
    result["trafficAfter"] = target
    output.write_text(json.dumps(result, sort_keys=True), encoding="utf-8")
    return result


def staged_inputs(env: dict, *, image: bool) -> tuple[str, str | None, str]:
    name = env.get("AI4IA_APPS_STAGED_REVISION", "")
    require(re.fullmatch(ON_NAME, name) is not None, "staged-revision-required")
    baseline = env.get("AI4IA_APPS_STAGED_BASELINE", "")
    require(re.fullmatch(r"[a-f0-9]{64}", baseline) is not None, "staged-baseline-required")
    expected = None
    if image:
        expected = env.get("AI4IA_APPS_STAGED_IMAGE", "")
        require(re.fullmatch(r"[a-z0-9-]+\.azurecr\.io/ai4ia/api-slurmfactory@sha256:[a-f0-9]{64}",
                             expected) is not None, "staged-image-required")
    return name, expected, baseline


def staged_view(azure, name: str, baseline: str) -> tuple[dict, object, str, list]:
    app, etag = azure.get(APP_ID)
    current, staged = traffic_state(app)
    require(staged is not None, "staged-label-missing")
    require(staged == name, "staged-revision-mismatch")
    rows = inventory(azure)
    require(digest(lane_baseline(app, rows, staged)) == baseline, "staged-baseline-changed")
    return app, etag, current, rows


def staged_discard_view(azure, name: str, image: str, baseline: str):
    app, etag = azure.get(APP_ID)
    check_app(app)
    ingress = app["properties"]["configuration"]["ingress"]
    traffic = ingress.get("traffic")
    require(isinstance(traffic, list) and 1 <= len(traffic) <= 128, "discard-traffic-shape")
    if not isinstance(traffic, list):
        raise Refused("discard-traffic-shape")

    identities = []
    proof_rows = []
    for row in traffic:
        require(isinstance(row, dict) and set(row) in (
            {"revisionName", "weight"}, {"revisionName", "weight", "label"},
        ), "discard-traffic-shape")
        require(isinstance(row.get("revisionName"), str)
                and re.fullmatch(ON_NAME, row["revisionName"]) is not None
                and type(row.get("weight")) is int and 0 <= row["weight"] <= 100,
                "discard-traffic-shape")
        if "label" in row:
            require(isinstance(row["label"], str) and bool(row["label"]), "discard-traffic-shape")
            identities.append(("label", row["label"]))
        identities.append(("revision", row["revisionName"]))
        if row.get("label") == PROOF_LABEL:
            proof_rows.append(row)
    require(len(proof_rows) == 1, "staged-proof-row-ambiguous" if proof_rows else "staged-label-missing")
    require(len(identities) == len(set(identities)), "discard-traffic-row-ambiguous")
    proof_row = proof_rows[0]
    require(set(proof_row) == {"revisionName", "weight", "label"}, "staged-proof-row-ambiguous")
    require(proof_row["revisionName"] == name, "staged-revision-mismatch")
    require(type(proof_row["weight"]) is int and proof_row["weight"] == 0,
            "staged-proof-receiving-traffic")
    references = [row for row in traffic if row["revisionName"] == name]
    require(len(references) == 1 and references[0] is proof_row, "staged-proof-row-ambiguous")
    require(sum(row["weight"] for row in traffic) == 100, "discard-traffic-shape")

    rows = inventory(azure)
    require(len({row["name"] for row in rows}) == len(rows), "staged-revision-identity-ambiguous")
    matches = [row for row in rows if row["name"] == name]
    require(len(matches) == 1, "staged-revision-identity-ambiguous")
    inventory_revision = matches[0]
    require(inventory_revision["properties"].get("active") is True, "staged-revision-not-active")

    revision, _ = azure.get(APP_ID + "/revisions/" + name)
    require(revision.get("name") == name, "staged-revision-identity-ambiguous")
    props = revision.get("properties")
    require(isinstance(props, dict) and props.get("active") is True, "staged-revision-not-active")

    suffix = name[len(APP) + 2:]

    def proof_identity(value: dict) -> tuple[str, object]:
        template_value = value.get("properties", {}).get("template")
        require(isinstance(template_value, dict) and template_value.get("revisionSuffix") == suffix,
                "staged-revision-identity-ambiguous")
        owner = env_rows(template_value).get(PROOF_OWNER_ENV)
        require(isinstance(owner, dict) and set(owner) == {"name", "value"}
                and isinstance(owner.get("value"), str)
                and re.fullmatch(GUID, owner["value"]) is not None,
                "staged-revision-owner-ambiguous")
        return owner["value"], container_image(value)

    inventory_owner, inventory_image = proof_identity(inventory_revision)
    revision_owner, revision_image = proof_identity(revision)
    require(inventory_owner == revision_owner, "staged-revision-owner-ambiguous")
    require(inventory_image == image and revision_image == image, "staged-image-mismatch")

    target = [deepcopy(row) for row in traffic if row is not proof_row]
    observed = discard_baseline(target, rows, name)
    observed_hash = digest(observed)
    return app, etag, traffic, target, rows, observed_hash, observed_hash != baseline


def promote(env: dict, azure, output: Path, *, dry_run: bool, health_read) -> dict:
    name, image, baseline = staged_inputs(env, image=True)
    app, etag, previous, _ = staged_view(azure, name, baseline)
    current, _ = azure.get(APP_ID + "/revisions/" + previous)
    serving(current, previous, "serving-revision-not-healthy")
    revision, _ = azure.get(APP_ID + "/revisions/" + name)
    props = serving(revision, name, "staged-revision-not-healthy")
    require(container_image(revision) == image, "staged-image-mismatch")
    require(same_template(app["properties"]["template"], props["template"]), "desired-template-drift")
    before = staged_traffic(previous, name)
    target = [{"revisionName": name, "weight": 100}]
    plan = {"properties": {"configuration": {"ingress": {"traffic": target}}}}
    result = {
        "schemaVersion": 2, "action": "promote", "previousRevision": previous, "revision": name,
        "image": image, "baselineSha256": baseline, "payloadSha256": digest(plan), "dryRun": dry_run,
        "trafficBefore": before, "asOf": datetime.now(timezone.utc).isoformat(), "dispatched": False,
    }
    result["health"] = health_read(revision)
    if dry_run:
        record(output, result)
        return result
    fresh_etag = confirm_unchanged(azure, app, etag)
    result["dispatched"] = True
    record(output, result)
    azure.patch(plan, fresh_etag)
    final = wait_traffic(azure, target, "promote-traffic-unconfirmed")
    require(digest(protected_state(final)) == with_traffic(app, target), "promote-protected-state-changed")
    promoted, _ = azure.get(APP_ID + "/revisions/" + name)
    serving(promoted, name, "promoted-revision-not-serving")
    # The stage-time serving revision stays active at 0% as the rollback target.
    retained, _ = azure.get(APP_ID + "/revisions/" + previous)
    serving(retained, previous, "previous-revision-not-retained")
    result["trafficAfter"] = target
    output.write_text(json.dumps(result, sort_keys=True), encoding="utf-8")
    return result


def discard(env: dict, azure, output: Path, *, dry_run: bool) -> dict:
    name, image, baseline = staged_inputs(env, image=True)
    if image is None:
        raise Refused("staged-image-required")
    app, etag, before, target, rows, observed_hash, baseline_drift = staged_discard_view(
        azure, name, image, baseline,
    )
    plan = {
        "properties": {"configuration": {"ingress": {"traffic": target}}},
        "deactivate": [name], "baselineSha256": baseline,
        "observedBaselineSha256": observed_hash, "baselineDrift": baseline_drift,
    }
    serving_revisions = {row["revisionName"] for row in target if row["weight"] > 0}
    for serving_name in serving_revisions:
        candidates = [row for row in rows if row["name"] == serving_name]
        require(len(candidates) == 1, "discard-serving-revision-ambiguous")
        serving(candidates[0], serving_name, "serving-revision-not-healthy")
    single_serving = (
        target[0]["revisionName"]
        if len(target) == 1 and target[0]["weight"] == 100 and "label" not in target[0]
        else None
    )
    result = {
        "schemaVersion": 2, "action": "discard", "revision": single_serving, "discarded": name,
        "image": image, "baselineSha256": baseline, "observedBaselineSha256": observed_hash,
        "baselineDrift": baseline_drift, "baselineRestored": False,
        "payloadSha256": digest(plan), "dryRun": dry_run,
        "trafficBefore": deepcopy(before), "trafficAfter": deepcopy(target),
        "asOf": datetime.now(timezone.utc).isoformat(), "dispatched": False,
    }
    if dry_run:
        record(output, result)
        return result
    fresh_etag = confirm_unchanged(azure, app, etag)
    result["dispatched"] = True
    record(output, result)
    azure.patch({"properties": plan["properties"]}, fresh_etag)
    final = wait_traffic(azure, target, "discard-traffic-unconfirmed")
    require(digest(protected_state(final)) == with_traffic(app, target), "discard-protected-state-changed")
    require(digest(final["properties"]["template"]) == digest(app["properties"]["template"]),
            "discard-template-changed")
    fresh, _ = azure.get(APP_ID)
    check_app(fresh)
    live_traffic = fresh["properties"]["configuration"]["ingress"].get("traffic")
    require(isinstance(live_traffic, list) and all(isinstance(row, dict) for row in live_traffic),
            "discard-state-changed-before-deactivation")
    require(not any(row.get("revisionName") == name and type(row.get("weight")) is int
                    and row["weight"] > 0 for row in live_traffic),
            "staged-proof-receiving-traffic")
    require(live_traffic == target
            and digest(protected_state(fresh)) == with_traffic(app, target)
            and digest(fresh["properties"]["template"]) == digest(app["properties"]["template"]),
            "discard-state-changed-before-deactivation")
    azure.deactivate(name, serving_revisions)
    inactive, _ = azure.get(APP_ID + "/revisions/" + name)
    require(inactive.get("name") == name and inactive.get("properties", {}).get("active") is False
            and container_image(inactive) == image,
            "discard-deactivation-unconfirmed")
    after, _ = azure.get(APP_ID)
    after_rows = inventory(azure)
    require(after["properties"]["configuration"]["ingress"].get("traffic") == target
            and digest(protected_state(after)) == with_traffic(app, target)
            and digest(after["properties"]["template"]) == digest(app["properties"]["template"])
            and digest(discard_baseline(target, after_rows, name)) == observed_hash,
            "discard-unrelated-state-changed")
    if not baseline_drift:
        require(digest(lane_baseline(after, after_rows, None)) == baseline, "discard-baseline-not-restored")
        result["baselineRestored"] = True
    output.write_text(json.dumps(result, sort_keys=True), encoding="utf-8")
    return result


def active_revisions(rows: list) -> list:
    """Every active revision and its template digest: an explicit rollback changes none of them."""
    return sorted([row["name"], digest(row["properties"].get("template"))]
                  for row in rows if row["properties"].get("active") is not False)


def zero_weight(revision: dict) -> bool:
    weight = revision["properties"].get("trafficWeight", 0)
    return type(weight) is int and weight == 0


def rollback(azure, output: Path, *, dry_run: bool, explicit: str = "", health_read=health) -> dict:
    app, etag = azure.get(APP_ID)
    # A staged proof is never a rollback target or a rollback source: discard
    # (or promote) it first, so rollback only ever swaps two steady revisions.
    current = serving_name(app)
    pin_exception(azure, app, current)
    rows = inventory(azure)
    others = [row for row in rows if row["name"] != current
              and (re.fullmatch(ON_NAME, row["name"]) is not None or row["name"] == EXCEPTION_REVISION)
              and row["properties"].get("active") is True]
    ready = [row for row in others if row["properties"].get("healthState") == "Healthy"
             and row["properties"].get("provisioningState") == "Provisioned"]
    candidates = sorted(row["name"] for row in ready)
    if explicit:
        # The explicit choice selects among the same candidates; it never widens them.
        require(explicit != current, "rollback-target-is-serving")
        ready = [row for row in ready if row["name"] == explicit]
    else:
        require(len(ready) <= 1, "rollback-target-ambiguous")
    require(len(ready) == 1, "rollback-target-unavailable")
    name = ready[0]["name"]
    fresh, _ = azure.get(APP_ID + "/revisions/" + name)
    serving(fresh, name, "rollback-target-unavailable")
    require(VIDEO_WINDOW not in map(str.upper, env_rows(fresh["properties"]["template"])),
            "rollback-cannot-enable-video-pilot")
    wanted = avatar_settings(env_rows(fresh["properties"]["template"]))
    members = member_settings(env_rows(fresh["properties"]["template"]))
    if wanted is not None or members is not None:
        # Rolling back may keep identical avatar or member-video settings or turn them off,
        # never enable or change them.
        live, _ = azure.get(APP_ID + "/revisions/" + current)
        serving(live, current, "serving-revision-not-healthy")
        live_rows = env_rows(live["properties"]["template"])
        require(wanted is None or wanted["avatars"] is not None and wanted == avatar_settings(live_rows),
                "rollback-cannot-enable-avatar")
        require(members is None or members["governedDomains"] == [] and members == member_settings(live_rows),
                "rollback-cannot-enable-member-video")
    pin_exception(azure, app, name)
    before = [{"revisionName": current, "weight": 100}]
    target = [{"revisionName": name, "weight": 100}]
    plan = {"properties": {"configuration": {"ingress": {"traffic": target}}}}
    result = {
        "schemaVersion": 2, "action": "rollback", "previousRevision": current, "revision": name,
        "payloadSha256": digest(plan), "dryRun": dry_run, "trafficBefore": before,
        "asOf": datetime.now(timezone.utc).isoformat(), "dispatched": False,
    }
    active = active_revisions(rows)
    if explicit:
        require(zero_weight(ready[0]) and zero_weight(fresh), "rollback-target-receiving-traffic")
        result.update(explicitRevision=explicit, candidates=candidates,
                      activeBefore=[row[0] for row in active], health=health_read(fresh))
    if dry_run:
        record(output, result)
        return result
    if explicit:
        # Nothing the choice was made over may change before the single traffic write.
        again, _ = azure.get(APP_ID + "/revisions/" + name)
        serving(again, name, "rollback-target-unavailable")
        require(zero_weight(again) and digest(again["properties"]["template"]) == digest(fresh["properties"]["template"])
                and digest(active_revisions(inventory(azure))) == digest(active), "rollback-inventory-changed")
    fresh_etag = confirm_unchanged(azure, app, etag)
    result["dispatched"] = True
    record(output, result)
    azure.patch(plan, fresh_etag)
    final = wait_traffic(azure, target, "rollback-traffic-unconfirmed")
    require(digest(protected_state(final)) == with_traffic(app, target), "rollback-protected-state-changed")
    target_after, _ = azure.get(APP_ID + "/revisions/" + name)
    serving(target_after, name, "rollback-target-not-serving")
    # The swapped-out revision stays active at 0% so re-running rolls forward.
    prior, _ = azure.get(APP_ID + "/revisions/" + current)
    require(prior.get("name") == current and prior.get("properties", {}).get("active") is True,
            "previous-revision-not-retained")
    if explicit:
        # Traffic-only: every revision active before stays active with an unchanged template.
        after = active_revisions(inventory(azure))
        require(after == active, "rollback-active-set-changed")
        result["activeAfter"] = [row[0] for row in after]
    result["trafficAfter"] = target
    output.write_text(json.dumps(result, sort_keys=True), encoding="utf-8")
    return result


def retire(azure, output: Path, *, dry_run: bool, domain: str = "") -> dict:
    app, etag = azure.get(APP_ID)
    current = serving_name(app)
    pin_exception(azure, app, current)
    revision, _ = azure.get(APP_ID + "/revisions/" + current)
    serving(revision, current, "serving-revision-not-healthy")
    require(VIDEO_WINDOW not in map(str.upper, env_rows(revision["properties"]["template"])), "keep-video-pilot-rollback")
    try:
        # Retirement commits a serving avatar profile: afterwards no avatar-off revision remains.
        carry_avatar(deepcopy(revision["properties"]["template"]), domain)
    except Refused:
        raise Refused("keep-avatar-rollback") from None
    try:
        # Likewise for member video; retire only once its operator confirms the profile is final.
        carry_member(deepcopy(revision["properties"]["template"]), domain)
    except Refused:
        raise Refused("keep-member-video-rollback") from None
    targets = sorted(row["name"] for row in inventory(azure)
                     if row["name"] != current and row["properties"].get("active") is not False)
    require(all(re.fullmatch(RETIRABLE, name) is not None for name in targets), "retire-target-out-of-scope")
    plan = {"deactivate": targets}
    result = {
        "schemaVersion": 2, "action": "retire", "revision": current, "retired": targets,
        "payloadSha256": digest(plan), "dryRun": dry_run,
        "asOf": datetime.now(timezone.utc).isoformat(), "dispatched": False,
    }
    if dry_run or not targets:
        record(output, result)
        return result
    confirm_unchanged(azure, app, etag)
    result["dispatched"] = True
    record(output, result)
    for name in targets:
        azure.deactivate(name, current)
        inactive, _ = azure.get(APP_ID + "/revisions/" + name)
        require(inactive.get("name") == name and inactive.get("properties", {}).get("active") is False,
                "retire-deactivation-unconfirmed")
    after, _ = azure.get(APP_ID)
    require(serving_name(after) == current
            and digest(protected_state(after)) == digest(protected_state(app)), "retire-protected-state-changed")
    still, _ = azure.get(APP_ID + "/revisions/" + current)
    serving(still, current, "serving-revision-not-retained")
    pin_exception(azure, after, current)
    output.write_text(json.dumps(result, sort_keys=True), encoding="utf-8")
    return result


def execute(env: dict, azure, receipt: dict | None, output: Path, *, dry_run=False,
            verifier=PROVENANCE.consume_private_api, health_read=health) -> dict:
    admit_release(env, dry_run=dry_run)
    action = env["AI4IA_APPS_RELEASE_ACTION"]
    for name in ("AI4IA_APPS_PROOF_OWNER_OID", "AI4IA_APPS_STAGED_REVISION",
                 "AI4IA_APPS_STAGED_IMAGE", "AI4IA_APPS_STAGED_BASELINE"):
        allowed = {"AI4IA_APPS_PROOF_OWNER_OID": ("stage",),
                   "AI4IA_APPS_STAGED_IMAGE": ("promote", "discard")}.get(name, ("promote", "discard"))
        require(action in allowed or not env.get(name, "").strip(), "staged-input-not-applicable")
    explicit = env.get(ROLLBACK_REVISION, "")
    require(action == "rollback" or not explicit, "rollback-revision-not-applicable")
    # An exact steady gwon name only (never the pinned exception, whose host health cannot read).
    require(not explicit or re.fullmatch(ON_NAME, explicit) is not None, "rollback-revision")
    if action in ("rollout", "stage"):
        require(isinstance(receipt, dict), "receipt-required")
        if not isinstance(receipt, dict):
            raise Refused("receipt-required")
        proof = verifier(receipt, env)
        require(proof.get("receipt") == receipt, "image-proof")
    else:
        require(receipt is None, "receipt-not-applicable")
    check_peering(azure)
    if action in ("rollout", "stage") and isinstance(receipt, dict):
        return rollout(env, azure, receipt, output, dry_run=dry_run, health_read=health_read,
                       stage=action == "stage")
    if action == "promote":
        return promote(env, azure, output, dry_run=dry_run, health_read=health_read)
    if action == "discard":
        return discard(env, azure, output, dry_run=dry_run)
    if action == "rollback":
        return rollback(azure, output, dry_run=dry_run, explicit=explicit, health_read=health_read)
    return retire(azure, output, dry_run=dry_run, domain=env.get("AI4IA_WEB_CUSTOM_DOMAIN", ""))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        env = dict(os.environ)
        os.environ.pop("MEDIA_APPROVAL", None)
        admit_release(env, dry_run=args.dry_run)
        receipt = None
        if env["AI4IA_APPS_RELEASE_ACTION"] in ("rollout", "stage"):
            require(args.receipt is not None, "receipt-required")
            receipt = PROVENANCE.read_object(args.receipt, 8192)
            image = PROVENANCE.release_images(
                [f"api={receipt['image']}"], "slurmfactory", private_api=True,
            )["api"]
            registry = image.split("/", 1)[0].split(".", 1)[0]
            login = subprocess.run(
                ["az", "acr", "login", "--subscription", SUBSCRIPTION, "--name", registry],
                capture_output=True, timeout=60, check=False,
            )
            require(login.returncode == 0, "registry-entra-authentication")
        else:
            require(args.receipt is None, "receipt-not-applicable")
        result = execute(env, Azure(), receipt, args.output, dry_run=args.dry_run)
        print(json.dumps(console_result(result), sort_keys=True))
        return 0
    except (Refused, PROVENANCE.ProvenanceError, transport.Refused,
            OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        # Raw ARM bodies, tokens and template values never enter diagnostics.
        reason = str(exc) if isinstance(exc, Refused) else type(exc).__name__
        print(f"Apps gateway release refused or uncertain ({reason}); retain the dispatch receipt.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
