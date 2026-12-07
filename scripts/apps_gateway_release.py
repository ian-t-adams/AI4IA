"""Exact API-only apps-lane staging. No gateway writes, secret reads or model calls."""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import hosted_gateway_release as transport

SUBSCRIPTION = "e852113b-6cb5-441c-ac68-26cff884e479"
GROUP = "rg-ai4ia-slurmfactory"
APP = "ca-api-private-slurmfactory"
APP_ID = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{GROUP}/providers/Microsoft.App/containerApps/{APP}"
IDENTITY_ID = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{GROUP}/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-api-slurmfactory"
ENVIRONMENT_ID = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{GROUP}/providers/Microsoft.App/managedEnvironments/cae-ai4ia-slurmfactory-api-private"
BASELINE = f"{APP}--c3-d6f03ff-82642864"
FLAG = "AI4IA_APPS_GATEWAY_ENABLED"
LABEL = "apps-off"
ON_LABEL = "apps-on"
GW_SUFFIX = r"gw-[a-f0-9]{7}-[1-9][0-9]{0,13}"
ON_SUFFIX = r"gwon-[a-f0-9]{7}-[1-9][0-9]{0,13}"
ON_ACTIONS = ("activate", "promote", "demote")
API = "2024-10-02-preview"


class Refused(ValueError):
    pass


def require(value: bool, reason: str) -> None:
    if not value:
        raise Refused(reason)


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


def same_template(left: dict, right: dict) -> bool:
    return ROLLOUT._comparable_template(left) == ROLLOUT._comparable_template(right)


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


def stage_template(template: dict, image: str, suffix: str) -> dict:
    require(re.fullmatch(r"gw-[a-f0-9]{7}-[1-9][0-9]{0,13}", suffix) is not None, "revision-suffix")
    # ACA caps the combined app/revision name at 54 characters.
    require(len(APP + "--" + suffix) <= 54, "revision-name-too-long")
    require(re.fullmatch(r"[a-z0-9-]+\.azurecr\.io/ai4ia/api-slurmfactory@sha256:[a-f0-9]{64}", image) is not None,
            "immutable-api-image")
    rows = env_rows(template)
    require(FLAG not in rows or rows[FLAG] == {"name": FLAG, "value": "false"}, "baseline-switch-not-off")
    require(rows.get("AI4IA_PRIVATE_RECOVERY_CANDIDATE", {}).get("value") == "false",
            "private-api-not-activated")
    result = deepcopy(template)
    result["revisionSuffix"] = suffix
    result["containers"][0]["image"] = image
    if FLAG not in rows:
        result["containers"][0]["env"].append({"name": FLAG, "value": "false"})
    for collection in ("containers", "initContainers"):
        for container in result.get(collection) or []:
            resources = container.get("resources")
            if isinstance(resources, dict):
                resources.pop("ephemeralStorage", None)
    return result


def rolled_back_desired(template: dict, baseline: dict, prior: dict | None) -> bool:
    # After a tested rollback (or a refused activation), the desired template remains the
    # deactivated gw/gwon revision, derived exactly from this baseline.
    if not isinstance(prior, dict) or not isinstance(prior.get("properties"), dict):
        return False
    name = prior.get("name")
    props = prior["properties"]
    if not isinstance(name, str) or not name.startswith((APP + "--gw-", APP + "--gwon-")) \
            or props.get("active") is not False:
        return False
    staged = props.get("template")
    if not isinstance(staged, dict) or not same_template(template, staged):
        return False
    suffix = name[len(APP) + 2:]
    try:
        image = staged["containers"][0]["image"]
        if suffix.startswith("gwon-"):
            expected = on_template(stage_template(baseline, image, "gw-" + suffix[len("gwon-"):]), suffix)
        else:
            expected = stage_template(baseline, image, suffix)
    except (Refused, KeyError, IndexError, TypeError):
        return False
    return same_template(staged, expected)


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


def baseline_snapshot(app: dict, revision: dict, *, staged_name: str | None = None,
                      prior: dict | None = None) -> dict:
    check_app(app)
    props = app["properties"]
    traffic = props["configuration"]["ingress"]["traffic"]
    require(isinstance(traffic, list) and len(traffic) == (2 if staged_name else 1)
            and traffic[0].get("revisionName") == BASELINE
            and type(traffic[0].get("weight")) is int and traffic[0]["weight"] == 100
            and not traffic[0].get("latestRevision"), "baseline-traffic-not-exact")
    if staged_name:
        require(traffic[1] == {"revisionName": staged_name, "weight": 0, "label": LABEL},
                "staged-traffic-not-exact")
    current = revision["properties"]
    require(revision.get("name") == BASELINE and current.get("active") is True
            and current.get("healthState") == "Healthy"
            and current.get("provisioningState") == "Provisioned", "baseline-not-healthy")
    if staged_name is None:
        require(same_template(props["template"], current["template"])
                or rolled_back_desired(props["template"], current["template"], prior),
                "baseline-template-mismatch")
    env_rows(current["template"])
    return {"traffic": deepcopy(traffic[:1]), "template": deepcopy(current["template"]),
            "protected": digest(protected_state(app))}


class Azure:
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
        require(path in (APP_ID, APP_ID + "/revisions") or path.startswith(APP_ID + "/revisions/")
                or method == "GET" and path == NETWORK.APPS_GATEWAY_VNET + "/virtualNetworkPeerings",
                "target-out-of-scope")
        require(method in ("GET", "PATCH", "POST"), "method-out-of-scope")
        if method == "PATCH":
            if body is None:
                raise Refused("patch-out-of-scope")
            require(path == APP_ID and set(body) == {"properties"}
                    and set(body["properties"]) in ({"template"}, {"configuration"}), "patch-out-of-scope")
            if "configuration" in body["properties"]:
                require(body["properties"]["configuration"].keys() == {"ingress"}
                        and body["properties"]["configuration"]["ingress"].keys() == {"traffic"},
                        "configuration-out-of-scope")
            require(etag is None or isinstance(etag, str) and bool(etag), "etag-invalid")
        if method == "POST":
            require(path.endswith("/deactivate") and body is None, "post-out-of-scope")
        headers = {"Authorization": "Bearer " + self.token}
        if etag:
            headers["If-Match"] = etag
        encoded = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            encoded = json.dumps(body, separators=(",", ":"), allow_nan=False).encode()
        status, response_headers, raw = transport.http_request(
            method, transport.Arm.url(
                path, api="2024-05-01" if "virtualNetworkPeerings" in path else API,
            ), hosts={"management.azure.com"},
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
        return self.call("PATCH", APP_ID, body, etag)

    def deactivate(self, revision: str):
        require(re.fullmatch(re.escape(APP) + r"--gw-[a-f0-9]{7}-[1-9][0-9]{0,13}", revision) is not None,
                "deactivate-out-of-scope")
        return self.call("POST", APP_ID + "/revisions/" + revision + "/deactivate")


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


def wait_revision(azure, name: str, template: dict, *, sleep=time.sleep, clock=time.monotonic):
    deadline = clock() + 600
    while clock() < deadline:
        try:
            revision, _ = azure.get(APP_ID + "/revisions/" + name)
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


def admit_release(env: dict) -> None:
    require(env.get("GITHUB_REPOSITORY") == "ian-t-adams/AI4IA"
            and env.get("GITHUB_REF") == "refs/heads/main"
            and env.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
            and env.get("GITHUB_RUN_ATTEMPT") == "1"
            and env.get("AZURE_SUBSCRIPTION_ID") == SUBSCRIPTION
            and env.get("AZURE_ENV_NAME") == "slurmfactory"
            and env.get("AI4IA_API_NETWORK_PHASE") == "private"
            and env.get("AI4IA_APPS_GATEWAY_STAGE_ENABLED") == "true",
            "release-admission")
    # The switch variable selects the lane: off for OFF staging, on for the ON revision.
    action = env.get("AI4IA_APPS_RELEASE_ACTION")
    switch = env.get(FLAG, "")
    require(switch in ("", "false") if action in ("stage", "rollback")
            else action in ON_ACTIONS and switch == "true", "release-admission")


def on_template(staged: dict, suffix: str) -> dict:
    require(re.fullmatch(ON_SUFFIX, suffix) is not None, "revision-suffix")
    require(len(APP + "--" + suffix) <= 54, "revision-name-too-long")
    rows = env_rows(staged)
    require(rows.get(FLAG) == {"name": FLAG, "value": "false"}, "staged-switch-not-off")
    result = deepcopy(staged)
    result["revisionSuffix"] = suffix
    for row in result["containers"][0]["env"]:
        if row["name"] == FLAG:
            row["value"] = "true"
    for collection in ("containers", "initContainers"):
        for container in result.get(collection) or []:
            resources = container.get("resources")
            if isinstance(resources, dict):
                resources.pop("ephemeralStorage", None)
    return result


def serving(revision: dict, name: str, failure: str) -> dict:
    props = revision.get("properties", {})
    require(revision.get("name") == name and props.get("active") is True
            and props.get("healthState") == "Healthy"
            and props.get("provisioningState") == "Provisioned", failure)
    return props


def switch_on(env: dict, azure, receipt: dict, output: Path, action: str, *, dry_run: bool,
              health_read) -> dict:
    """Create the flag-on revision at 0%, then move traffic between it and the C3 baseline."""
    off_suffix = f"gw-{receipt['sourceCommit'][:7]}-{receipt['runId']}"
    off_name = APP + "--" + off_suffix
    app, etag = azure.get(APP_ID)
    check_app(app)
    baseline, _ = azure.get(APP_ID + "/revisions/" + BASELINE)
    c3 = serving(baseline, BASELINE, "baseline-not-healthy")
    off, _ = azure.get(APP_ID + "/revisions/" + off_name)
    off_props = serving(off, off_name, "staged-revision-not-healthy")
    require(off_props["template"]["containers"][0]["image"] == receipt["image"], "staged-image")
    require(same_template(off_props["template"],
                          stage_template(c3["template"], receipt["image"], off_suffix)), "staged-template")
    traffic = app["properties"]["configuration"]["ingress"]["traffic"]
    off_row = {"revisionName": off_name, "weight": 0, "label": LABEL}
    if action == "activate":
        require(traffic == [{"revisionName": BASELINE, "weight": 100}, off_row], "activation-traffic-not-exact")
        require(same_template(app["properties"]["template"], off_props["template"]),
                "activation-desired-template")
        run_id = env.get("GITHUB_RUN_ID", "")
        require(re.fullmatch(r"[1-9][0-9]{0,13}", run_id) is not None, "activation-run-id")
        name = APP + "--gwon-" + receipt["sourceCommit"][:7] + "-" + run_id
        template = on_template(off_props["template"], name[len(APP) + 2:])
        existing, _ = azure.get(APP_ID + "/revisions")
        require(set(existing) <= {"value", "nextLink"} and existing.get("nextLink") is None
                and isinstance(existing.get("value"), list)
                and len(existing["value"]) < 128, "revision-inventory-incomplete")
        require(not [row for row in existing["value"] if row.get("name") == name],
                "revision-already-exists-no-replay")
        plan = {"properties": {"template": template}}
        target = [{"revisionName": BASELINE, "weight": 100}, off_row,
                  {"revisionName": name, "weight": 0, "label": ON_LABEL}]
    else:
        labeled = [row for row in traffic if row.get("label") == ON_LABEL]
        require(len(labeled) == 1, "on-revision-unavailable")
        name = labeled[0].get("revisionName")
        require(isinstance(name, str) and re.fullmatch(re.escape(APP) + "--" + ON_SUFFIX, name) is not None,
                "on-revision-unavailable")
        on, _ = azure.get(APP_ID + "/revisions/" + name)
        on_props = serving(on, name, "on-revision-not-healthy")
        template = on_template(off_props["template"], name[len(APP) + 2:])
        require(same_template(on_props["template"], template), "on-template")
        require(same_template(app["properties"]["template"], template), "on-desired-template")
        activated = [{"revisionName": BASELINE, "weight": 100}, off_row,
                     {"revisionName": name, "weight": 0, "label": ON_LABEL}]
        # An unlabeled 0% row is dropped by ARM; C3 stays active for rollback without one.
        promoted = [off_row, {"revisionName": name, "weight": 100, "label": ON_LABEL}]
        source, target = (activated, promoted) if action == "promote" else (promoted, activated)
        require(traffic == source, f"{action}-traffic-not-exact")
        plan = {"properties": {"configuration": {"ingress": {"traffic": target}}}}
    result = {
        "schemaVersion": 1, "action": action, "revision": name, "stagedRevision": off_name,
        "image": receipt["image"], "baselineRevision": BASELINE, "sourceCommit": receipt["sourceCommit"],
        "producerRunId": receipt["runId"], "producerRunAttempt": receipt["runAttempt"],
        "payloadSha256": digest(plan), "dryRun": dry_run,
        "asOf": datetime.now(timezone.utc).isoformat(), "dispatched": False,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    if dry_run:
        with output.open("x", encoding="utf-8") as stream:
            json.dump(result, stream, sort_keys=True)
        return result
    again, fresh_etag = azure.get(APP_ID)
    require(digest(again) == digest(app) and etag == fresh_etag, "app-changed-before-dispatch")
    result["dispatched"] = True
    with output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, sort_keys=True)
    azure.patch(plan, fresh_etag)
    if action == "activate":
        revision = wait_revision(azure, name, template)
        result["health"] = health_read(revision)
        after, label_etag = azure.get(APP_ID)
        require(digest(protected_state(after)) == digest(protected_state(app))
                and same_template(after["properties"]["template"], template), "activate-protected-state-changed")
        azure.patch({"properties": {"configuration": {"ingress": {"traffic": target}}}}, label_etag)
    final = wait_traffic(azure, target, f"{action}-traffic-unconfirmed")
    expected = deepcopy(protected_state(app))
    expected["configuration"]["ingress"]["traffic"] = target
    require(digest(protected_state(final)) == digest(expected), f"{action}-protected-state-changed")
    again_c3, _ = azure.get(APP_ID + "/revisions/" + BASELINE)
    serving(again_c3, BASELINE, "baseline-not-retained")
    result["traffic"] = target
    output.write_text(json.dumps(result, sort_keys=True), encoding="utf-8")
    return result


def execute(env: dict, azure, receipt: dict, output: Path, *, dry_run=False,
            verifier=PROVENANCE.consume_private_api, health_read=health) -> dict:
    admit_release(env)
    action = env.get("AI4IA_APPS_RELEASE_ACTION")
    require(action in ("stage", "rollback", *ON_ACTIONS), "release-action")
    proof = verifier(receipt, env)
    require(proof.get("receipt") == receipt, "image-proof")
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
    if action in ON_ACTIONS:
        return switch_on(env, azure, receipt, output, action, dry_run=dry_run, health_read=health_read)
    suffix = f"gw-{receipt['sourceCommit'][:7]}-{receipt['runId']}"
    name = APP + "--" + suffix
    app, etag = azure.get(APP_ID)
    baseline, _ = azure.get(APP_ID + "/revisions/" + BASELINE)
    prior = None
    latest = app["properties"].get("latestRevisionName")
    if action == "stage" and isinstance(latest, str) and latest.startswith((APP + "--gw-", APP + "--gwon-")):
        prior, _ = azure.get(APP_ID + "/revisions/" + latest)
    original = baseline_snapshot(app, baseline, staged_name=name if action == "rollback" else None,
                                 prior=prior)
    template = stage_template(original["template"], receipt["image"], suffix)
    existing, _ = azure.get(APP_ID + "/revisions")
    require(set(existing) <= {"value", "nextLink"} and existing.get("nextLink") is None
            and isinstance(existing.get("value"), list)
            and len(existing["value"]) < 128, "revision-inventory-incomplete")
    matches = [row for row in existing["value"] if row.get("name") == name]
    if action == "stage":
        require(not matches, "revision-already-exists-no-replay")
        plan = {"properties": {"template": template}}
    else:
        require(len(matches) == 1, "rollback-revision-unavailable")
        staged, _ = azure.get(APP_ID + "/revisions/" + name)
        require(same_template(staged["properties"]["template"], template), "rollback-template")
        require(same_template(app["properties"]["template"], template), "rollback-desired-template")
        plan = {"properties": {"configuration": {"ingress": {"traffic": original["traffic"]}}}}
    result = {
        "schemaVersion": 1, "action": action, "revision": name, "image": receipt["image"],
        "baselineRevision": BASELINE, "sourceCommit": receipt["sourceCommit"],
        "producerRunId": receipt["runId"], "producerRunAttempt": receipt["runAttempt"],
        "payloadSha256": digest(plan), "dryRun": dry_run,
        "asOf": datetime.now(timezone.utc).isoformat(), "dispatched": False,
    }
    if dry_run:
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("x", encoding="utf-8") as stream:
            json.dump(result, stream, sort_keys=True)
        return result
    again, fresh_etag = azure.get(APP_ID)
    require(digest(again) == digest(app) and etag == fresh_etag, "app-changed-before-dispatch")
    # Exclusive creation persists the dispatch decision before the single ARM write.
    output.parent.mkdir(parents=True, exist_ok=True)
    result["dispatched"] = True
    with output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, sort_keys=True)
    azure.patch(plan, fresh_etag)
    if action == "rollback":
        after = wait_traffic(azure, original["traffic"], "rollback-traffic-unconfirmed")
        expected = deepcopy(protected_state(app))
        expected["configuration"]["ingress"]["traffic"] = original["traffic"]
        require(digest(protected_state(after)) == digest(expected), "rollback-protected-state-changed")
        azure.deactivate(name)
        inactive, _ = azure.get(APP_ID + "/revisions/" + name)
        require(inactive["properties"].get("active") is False, "rollback-deactivation-unconfirmed")
        result["rolledBack"] = True
    else:
        revision = wait_revision(azure, name, template)
        result["health"] = health_read(revision)
        after, label_etag = azure.get(APP_ID)
        require(digest(protected_state(after)) == original["protected"]
                and same_template(after["properties"]["template"], template), "stage-protected-state-changed")
        labeled = [*original["traffic"], {"revisionName": name, "weight": 0, "label": LABEL}]
        azure.patch({"properties": {"configuration": {"ingress": {"traffic": labeled}}}}, label_etag)
        final = wait_traffic(azure, labeled, "stage-traffic-unconfirmed")
        expected = deepcopy(protected_state(app))
        expected["configuration"]["ingress"]["traffic"] = labeled
        require(digest(protected_state(final)) == digest(expected), "label-protected-state-changed")
        result["traffic"] = [{"revisionName": BASELINE, "weight": 100},
                             {"revisionName": name, "weight": 0, "label": LABEL}]
    output.write_text(json.dumps(result, sort_keys=True), encoding="utf-8")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        admit_release(dict(os.environ))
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
        result = execute(dict(os.environ), Azure(), receipt, args.output, dry_run=args.dry_run)
        print(json.dumps(result, sort_keys=True))
        return 0
    except (Refused, PROVENANCE.ProvenanceError, transport.Refused,
            OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        # Raw ARM bodies, tokens and template values never enter diagnostics.
        reason = str(exc) if isinstance(exc, Refused) else type(exc).__name__
        print(f"Apps gateway release refused or uncertain ({reason}); retain the dispatch receipt.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
