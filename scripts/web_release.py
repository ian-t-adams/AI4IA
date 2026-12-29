"""Signed, single-send web release on the existing production Container App."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from copy import deepcopy
from datetime import UTC, datetime
from http.client import HTTPException
from pathlib import Path

import apps_gateway_release as shared
import hosted_gateway_release as transport
from _private_recovery_packets import activation_template_projection
from apps_gateway_release import PROVENANCE, Refused, digest, record, require

APP_ID = transport.APPS["web"]
APP = APP_ID.rsplit("/", 1)[1]
ENVIRONMENT = APP.removeprefix("ca-web-")
IDENTITY_ID = f"{transport.RG}/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-web-{ENVIRONMENT}"
ENVIRONMENT_ID = f"{transport.RG}/providers/Microsoft.App/managedEnvironments/cae-ai4ia-{ENVIRONMENT}"
# The initial C2 producer used the last eight digits of its run, including zeros.
REVISION = re.escape(APP) + r"--(?:c2-[0-9a-f]{7}-[0-9]{8}|web-[0-9a-f]{7}-[1-9][0-9]{0,13})"
OPERATIONS = ("web-preview", "web-rollout", "web-rollback", "web-retire")
AVATAR_WEB_PROFILE = "avatar-web-v1"
AVATAR_ORIGIN = "AVATAR_LIVE_API_PUBLIC_URL"
DOMAIN = r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}"


class WebAzure(shared.Azure):
    app_id = APP_ID
    retirable = REVISION


def admit(env: dict) -> str:
    operation = env.get("AI4IA_RELEASE_OPERATION")
    require(operation in OPERATIONS
            and env.get("AI4IA_WEB_RELEASE_ENABLED") == "true"
            and env.get("AI4IA_API_NETWORK_PHASE") == "private"
            and env.get("AI4IA_RELEASE_PROVISION") == "false"
            and env.get("GITHUB_REPOSITORY") == transport.REPOSITORY
            and env.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
            and env.get("GITHUB_RUN_ATTEMPT") == "1"
            and re.fullmatch(r"[1-9][0-9]{0,13}", env.get("GITHUB_RUN_ID", "")) is not None
            and env.get("AZURE_CLIENT_ID") == transport.CLIENT
            and env.get("AZURE_TENANT_ID") == transport.TENANT
            and env.get("AZURE_SUBSCRIPTION_ID") == transport.SUBSCRIPTION
            and env.get("AZURE_ENV_NAME") == ENVIRONMENT
            and env.get("AI4IA_RELEASE_SOURCE_SHA") == PROVENANCE.identity(env)["sourceCommit"],
            "web-release-admission")
    target = env.get("AI4IA_WEB_ROLLBACK_REVISION", "")
    require((re.fullmatch(REVISION, target) is not None if operation == "web-rollback" else not target),
            "web-rollback-revision")
    domain = env.get("AI4IA_WEB_CUSTOM_DOMAIN", "")
    require(len(domain) <= 253 and re.fullmatch(DOMAIN, domain) is not None, "web-domain")
    if env.get("MEDIA_PROFILE"):
        require(env["MEDIA_PROFILE"] == AVATAR_WEB_PROFILE and operation in ("web-preview", "web-rollout")
                and env.get("AI4IA_DEPLOYMENT_ENABLED") == "false", "web-avatar-admission")
    else:
        require(not env.get("MEDIA_BINDING"), "web-avatar-profile-required")
    return operation


def web_image(template: dict) -> str:
    rows = shared.env_rows(template)
    container = template["containers"][0]
    image = container.get("image")
    require(container.get("name") == "web" and isinstance(image, str)
            and re.fullmatch(r"[a-z0-9-]+\.azurecr\.io/ai4ia/web-" + re.escape(ENVIRONMENT)
                             + r"@sha256:[a-f0-9]{64}", image) is not None, "immutable-web-image")
    api = transport.APPS["api"].rsplit("/", 1)[1]
    origin = rows.get("API_BASE_URL", {}).get("value", "")
    require(re.fullmatch(r"https://" + re.escape(api) + r"\.[a-z0-9.-]+\.azurecontainerapps\.io", origin)
            is not None and rows.get("API_PUBLIC_URL", {"value": origin}).get("value") == origin,
            "private-api-origin")
    if AVATAR_ORIGIN in rows:
        require(container["env"][-1] == {"name": AVATAR_ORIGIN, "value": origin}, "web-avatar-origin")
    return image


def with_image(template: dict, image: str, name: str, *, avatar: bool | None = None) -> dict:
    result = deepcopy(template)
    result["containers"][0]["image"] = image
    result["revisionSuffix"] = name.removeprefix(APP + "--")
    if avatar is not None:
        rows = shared.env_rows(result)
        settings = result["containers"][0]["env"]
        if avatar and AVATAR_ORIGIN not in rows:
            settings.append({"name": AVATAR_ORIGIN, "value": rows["API_BASE_URL"]["value"]})
        elif not avatar and AVATAR_ORIGIN in rows:
            # web_image proved this exact final row on the rolled-back template.
            settings.pop()
    return result


def template_digest(template: dict) -> str:
    # Revision GETs may omit their own suffix. The full resource name binds it.
    return digest({k: v for k, v in template.items() if k != "revisionSuffix"})


def serving_name(app: dict, domain: str) -> str:
    require(app["id"].casefold() == APP_ID.casefold() and app["name"] == APP
            and app["type"].casefold() == "microsoft.app/containerapps", "wrong-web-app")
    identity = app.get("identity") or {}
    assigned = identity.get("userAssignedIdentities")
    require(identity.get("type") == "UserAssigned" and isinstance(assigned, dict) and len(assigned) == 1
            and next(iter(assigned)).casefold() == IDENTITY_ID.casefold()
            and isinstance(next(iter(assigned.values())), dict), "wrong-web-identity")
    props = app["properties"]
    environments = [props[k] for k in ("managedEnvironmentId", "environmentId") if k in props]
    require(bool(environments) and all(isinstance(value, str) and value.casefold() == ENVIRONMENT_ID.casefold()
                                       for value in environments), "wrong-web-environment")
    config = props["configuration"]
    ingress = config["ingress"]
    require(config["activeRevisionsMode"] == "Multiple" and ingress["external"] is True
            and re.fullmatch(re.escape(APP) + r"\.[a-z0-9.-]+\.azurecontainerapps\.io",
                             ingress["fqdn"]) is not None, "web-ingress")
    domains = ingress["customDomains"]
    require(isinstance(domains, list) and sum(row["name"] == domain and row["bindingType"] == "SniEnabled"
                                             for row in domains) == 1, "web-domain-not-bound")
    rules = ingress["traffic"]
    require(isinstance(rules, list) and len(rules) == 1
            and set(rules[0]) == {"revisionName", "weight"}
            and type(rules[0]["weight"]) is int and rules[0]["weight"] == 100
            and re.fullmatch(REVISION, rules[0]["revisionName"]) is not None, "web-traffic-not-pinned")
    return rules[0]["revisionName"]


def check_revision(row: dict, name: str) -> None:
    require(row["name"] == name
            and row["id"].casefold() == (APP_ID + "/revisions/" + name).casefold()
            and row["type"].casefold() == "microsoft.app/containerapps/revisions"
            and type(row["properties"]["active"]) is bool, "wrong-web-revision")


def ready(row: dict) -> None:
    props = shared.serving(row, row["name"], "web-revision-not-ready")
    require(props.get("runningState", "").casefold() in shared.ROLLOUT.RUNNING_STATES
            and type(props.get("replicas")) is int and props["replicas"] > 0, "web-revision-not-running")


def wait_app(azure, domain: str, serving: str, *, created: str | None = None) -> None:
    # A 202 can precede both the new latest-ready pointer and a settled ingress pin.
    for _ in range(30):
        app, _ = azure.get(APP_ID)
        current = serving_name(app, domain)
        props = app["properties"]
        require(props["provisioningState"] not in ("Failed", "Canceled"), "web-app-failed")
        if created:
            require(current == serving, "web-traffic-changed-during-creation")
        if (props["provisioningState"] == "Succeeded" and current == serving
                and (not created or props["latestRevisionName"] == props["latestReadyRevisionName"] == created)):
            return
        time.sleep(10)
    raise Refused("web-app-readiness-timeout")


def wait_inactive(azure, name: str) -> None:
    for _ in range(12):
        revision, _ = azure.get(APP_ID + "/revisions/" + name)
        check_revision(revision, name)
        if not revision["properties"]["active"]:
            return
        time.sleep(10)
    raise Refused("web-deactivation-unconfirmed")


def revision_binding(row: dict) -> dict:
    # lastActiveTime and replica counts can move during a probe. Bind readiness,
    # not the exact number of replicas, and retain the raw template and origin.
    props = row["properties"]
    return {
        "template": props["template"], "fqdn": props.get("fqdn"), "active": props["active"],
        "health": props.get("healthState"), "provisioning": props.get("provisioningState"),
        "running": props.get("runningState", "").casefold() in shared.ROLLOUT.RUNNING_STATES,
        "replicated": type(props.get("replicas")) is int and props["replicas"] > 0,
    }


class Snapshot:
    """Bind app intent, the whole active set, and the exact serving and latest revisions."""

    def __init__(self, azure, domain: str):
        self.app, self.etag = azure.get(APP_ID)
        self.current = serving_name(self.app, domain)
        props = self.app["properties"]
        require(props["provisioningState"] == "Succeeded", "web-app-not-settled")
        self.latest = props["latestRevisionName"]
        rows = shared.inventory(azure, app_id=APP_ID)
        self.names = set()
        self.active = {}
        for row in rows:
            name = row["name"]
            check_revision(row, name)
            self.names.add(name)
            if not row["properties"]["active"] and name != self.latest:
                continue
            require(re.fullmatch(REVISION, name) is not None, "web-revision-out-of-scope")
            detail, _ = azure.get(APP_ID + "/revisions/" + name)
            check_revision(detail, name)
            observed = detail["properties"]
            template = observed["template"]
            require(observed["active"] is row["properties"]["active"]
                    and template.get("revisionSuffix") in (None, name.removeprefix(APP + "--"))
                    and digest(template) == digest(row["properties"]["template"]), "web-inventory-drift")
            if observed["active"]:
                for source in (row["properties"], observed):
                    if "trafficWeight" in source:
                        weight = source["trafficWeight"]
                        require(type(weight) is int and weight == (100 if name == self.current else 0),
                                "web-revision-traffic-conflict")
                self.active[name] = detail
            if name == self.latest:
                require(props["template"].get("revisionSuffix") in (None, name.removeprefix(APP + "--"))
                        and shared.same_template(props["template"], template), "web-desired-drift")
        require(self.current in self.active and self.latest in self.names, "web-incomplete-inventory")
        self.template = self.active[self.current]["properties"]["template"]
        self.image = web_image(self.template)
        # Rollback is traffic-only: latest can still be the newer (even retired)
        # web revision. Only image, suffix and the one verified avatar row may differ.
        for template in [props["template"], *(r["properties"]["template"] for r in self.active.values())]:
            image = web_image(template)
            expected = with_image(self.template, image, self.current, avatar=AVATAR_ORIGIN in shared.env_rows(template))
            require(image.partition("@")[0] == self.image.partition("@")[0]
                    and shared.same_template(template, expected),
                    "web-template-drift")
        self.fingerprint = digest([self.app, self.etag, sorted(self.names),
                                   {k: revision_binding(v) for k, v in self.active.items()}])

    def confirm(self, azure, domain: str) -> None:
        fresh = Snapshot(azure, domain)
        app, etag = azure.get(APP_ID)
        require(fresh.fingerprint == self.fingerprint and digest(app) == digest(self.app)
                and self.etag == etag, "web-changed-before-dispatch")

    def check_after(self, before: Snapshot, serving: str, active: set[str], *,
                    created: tuple[str, str, bool] | None = None):
        expected = shared.with_traffic(before.app, [{"revisionName": serving, "weight": 100}])
        require(self.current == serving and set(self.active) == active
                and digest(shared.protected_state(self.app)) == expected
                and self.app["properties"].get("managedEnvironmentId")
                == before.app["properties"].get("managedEnvironmentId")
                and self.app["properties"].get("patchingMode") == before.app["properties"].get("patchingMode"),
                "web-protected-state-changed")
        expected_template = before.app["properties"]["template"]
        if created:
            name, image, avatar = created
            require(self.latest == name and self.app["properties"]["latestReadyRevisionName"] == name,
                    "web-not-latest-ready")
            expected_template = with_image(expected_template, image, name, avatar=avatar)
            require(template_digest(self.app["properties"]["template"]) == template_digest(expected_template),
                    "web-app-template-changed")
        else:
            require(self.latest == before.latest and digest(self.app["properties"]["template"]) == digest(expected_template),
                    "web-app-template-changed")
        for name in active & before.active.keys():
            require(digest(self.active[name]["properties"]["template"])
                    == digest(before.active[name]["properties"]["template"]), "web-revision-template-changed")
        ready(self.active[serving])


def probe(host: str) -> int:
    status, _, _ = transport.http_request("GET", f"https://{host}/", hosts={host},
                                          limit=1024 * 1024, timeout=20, phase="web-health")
    require(status == 200, "web-health")
    return status


def login_registry(registry: str) -> None:
    result = subprocess.run(
        ["az", "acr", "login", "--subscription", transport.SUBSCRIPTION, "--name", registry],
        capture_output=True, timeout=60, check=False,
    )
    require(result.returncode == 0, "registry-entra-authentication")


def execute(env: dict, azure, receipt: dict | None, output: Path) -> dict:
    operation = admit(env)
    domain = env["AI4IA_WEB_CUSTOM_DOMAIN"]
    rollout = operation in ("web-preview", "web-rollout")
    require(isinstance(receipt, dict) if rollout else receipt is None, "web-receipt-scope")
    before = Snapshot(azure, domain)
    current = before.current
    others = sorted(before.active.keys() - {current})
    if operation != "web-rollback":
        ready(before.active[current])
    output.mkdir(parents=True, exist_ok=False)
    result = {
        "schemaVersion": 1, "operation": operation, "sourceCommit": env["GITHUB_SHA"],
        "runId": env["GITHUB_RUN_ID"], "previousRevision": current,
        "asOf": datetime.now(UTC).isoformat(), "beforeSha256": before.fingerprint,
        "dispatches": [],
    }

    def dispatch(state: Snapshot, kind: str, name: str, body: dict) -> None:
        state.confirm(azure, domain)
        step = {"kind": kind, "revision": name, "snapshotSha256": state.fingerprint,
                "payloadSha256": digest(body)}
        result["dispatches"].append(step)
        record(output / f"dispatch-{len(result['dispatches'])}.json", result)
        if kind == "deactivate":
            azure.deactivate(name, state.current)
        else:
            azure.patch(body, state.etag)

    if operation == "web-retire":
        state = before
        for name in others:
            dispatch(state, "deactivate", name, {"deactivate": name})
            wait_inactive(azure, name)
            after = Snapshot(azure, domain)
            after.check_after(state, current, state.active.keys() - {name})
            state = after
        result.update(revision=current, retired=others)
        record(output / "execution.json", result)
        return result

    state = before
    if rollout:
        require(not others, "web-retire-first")
        require(len(before.names) + 1 < shared.MAX_WEB_REVISION_ROWS, "web-revision-inventory-full")
        images = PROVENANCE.private_pair_images(receipt, env)
        image = images["web"]
        require(image.partition("@")[0] == before.image.partition("@")[0], "web-repository-mismatch")
        login_registry(image.split(".", 1)[0])
        proof = PROVENANCE.consume_private_pair(receipt, env)
        suffix = f"web-{env['GITHUB_SHA'][:7]}-{env['GITHUB_RUN_ID']}"
        name = APP + "--" + suffix
        require(len(name) <= 54 and name not in before.names, "web-revision-exists-no-replay")
        profile = env.get("MEDIA_PROFILE")
        active = AVATAR_ORIGIN in shared.env_rows(before.template)
        if profile:
            require(not active, "web-avatar-profile-already-present")
        expected = with_image(before.template, image, name, avatar=active or bool(profile))
        template = activation_template_projection(expected)
        template["revisionSuffix"] = suffix
        plan = {"properties": {"template": template}}
        result.update(revision=name, image=image, producerRunId=receipt["runId"],
                      producerRunAttempt=receipt["runAttempt"], statements=proof["statements"],
                      templatePatchSha256=digest(plan))
        if profile:
            shared.media_main(env)
            binding = shared.media_binding(env, operation == "web-preview", {
                "profile": profile, "receipt": receipt, "previous": current,
                "protected": shared.protected_state(before.app), "serving": before.template,
                "candidate": template_digest(template),
            })
            result["media"] = {"profile": profile, "previewBinding": binding, "addedEnv": [AVATAR_ORIGIN]}
        if operation == "web-preview":
            before.confirm(azure, domain)
            record(output / "execution.json", result)
            return result
        dispatch(before, "template", name, plan)
        shared.wait_revision(azure, name, template, app_id=APP_ID)
        wait_app(azure, domain, current, created=name)
        state = Snapshot(azure, domain)
        state.check_after(before, current, {name, current}, created=(name, image, active or bool(profile)))
        require(template_digest(state.active[name]["properties"]["template"]) == template_digest(expected),
                "web-candidate-template")
    else:
        name = env["AI4IA_WEB_ROLLBACK_REVISION"]
        require(others == [name], "web-rollback-target")
        require(AVATAR_ORIGIN in shared.env_rows(before.template) or
                AVATAR_ORIGIN not in shared.env_rows(state.active[name]["properties"]["template"]),
                "web-rollback-cannot-enable-avatar")
        result.update(revision=name, image=web_image(state.active[name]["properties"]["template"]))

    candidate = state.active[name]
    ready(candidate)
    host = candidate["properties"]["fqdn"]
    ingress = state.app["properties"]["configuration"]["ingress"]
    require(host == name + ingress["fqdn"][len(APP):], "web-revision-origin")
    result["revisionStatus"] = probe(host)
    if env.get("MEDIA_PROFILE"):
        shared.media_main(env)
    traffic = [{"revisionName": name, "weight": 100}]
    dispatch(state, "traffic", name, {"properties": {"configuration": {"ingress": {"traffic": traffic}}}})
    wait_app(azure, domain, name)
    final = Snapshot(azure, domain)
    final.check_after(state, name, {current, name})
    if rollout:
        ready(final.active[current])
    result.update(publicStatus=probe(domain), afterSha256=final.fingerprint, trafficAfter=traffic)
    record(output / "execution.json", result)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        env = dict(os.environ)
        operation = admit(env)
        raw = env.pop("PAIR_IMAGE_RECEIPT", "").encode()
        require(len(raw) <= 8192 and bool(raw) == (operation in ("web-preview", "web-rollout")),
                "web-receipt-scope")
        receipt = PROVENANCE.strict_json(raw) if raw else None
        result = execute(env, WebAzure(), receipt, args.output)
        print(json.dumps(result, sort_keys=True))
        return 0
    except (transport.Refused, OSError, ValueError, KeyError, TypeError, AttributeError, IndexError,
            HTTPException, shared.ROLLOUT.AzError, subprocess.SubprocessError) as exc:
        reason = str(exc) if isinstance(exc, Refused) else type(exc).__name__
        print(f"Web release refused or uncertain ({reason}); inspect dispatch receipts, never replay.",
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
