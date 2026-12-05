"""Canonical, secret-free thin state projection under a source-reviewed inventory."""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from typing import Any, Mapping

from scripts import thin_production_readiness as common

API_VERSION = "2025-01-01"
TEMPLATE_SCHEMA = "ai4ia-effective-template/v1"
APP_SCHEMA = "ai4ia-effective-app-state/v1"
TRAFFIC_SCHEMA = "ai4ia-traffic-state/v1"
VOLATILE = frozenset({
    "app.etag", "app.systemData", "revision.etag", "revision.systemData",
    "revision.properties.createdTime", "revision.properties.lastModifiedTime",
})


@dataclass(frozen=True)
class Policy:
    """Source-only classification, never learned from a snapshot or readiness artifact."""

    api_version: str
    fields: Mapping[str, frozenset[str]]
    nonsecret_env: frozenset[str]
    excluded_secret_proofs: Mapping[str, str]


STATE_POLICY: Policy | None = None


@dataclass(frozen=True)
class State:
    template: bytes
    app_state: bytes
    traffic: bytes


def project(
    app: dict[str, Any], revision: dict[str, Any], auth: dict[str, Any], *,
    policy: Policy | None = None,
) -> State:
    """Retain every classified field; unknown fields or secret relevance refuse."""
    policy = STATE_POLICY if policy is None else policy
    common.require(policy is not None, "thin-prod-projection-unavailable")
    assert policy is not None
    common.require(policy.api_version == API_VERSION, "thin-prod-projection-shape")

    def walk(value: Any, path: str, depth: int = 0) -> Any:
        common.require(depth <= common.MAX_DEPTH, "thin-prod-projection-shape")
        if isinstance(value, dict):
            common.require(path in policy.fields and set(value) <= policy.fields[path],
                           "thin-prod-projection-shape")
            children = {key: path + "." + key if path else key for key in value}
            return {key: walk(child, children[key], depth + 1)
                    for key, child in value.items() if children[key] not in VOLATILE}
        if isinstance(value, list):
            return [walk(child, path + "[]", depth + 1) for child in value]
        common.require(value is None or type(value) in (str, int, float, bool),
                       "thin-prod-projection-shape")
        return value

    try:
        app_id = app["id"]
        common.require(common.matches(common.APP_ID, app_id)
                       and common.matches(common.REVISION_ID, revision["id"])
                       and revision["id"].startswith(app_id + "/revisions/"),
                       "thin-prod-projection-shape")
        configuration = app["properties"]["configuration"]
        common.require(configuration["activeRevisionsMode"] == "Multiple",
                       "thin-prod-projection-shape")
        common.require(isinstance(app["identity"], dict)
                       and isinstance(app["properties"]["environmentId"], str)
                       and isinstance(auth, dict), "thin-prod-projection-shape")
        secrets = configuration["secrets"]
        common.require(isinstance(secrets, list), "thin-prod-secret-state")
        secret_names = set()
        for secret in secrets:
            common.require(isinstance(secret, dict) and set(secret) <= {"name", "keyVaultUrl", "identity"}
                           and common.matches(r"[a-z0-9-]{1,253}", secret.get("name"))
                           and secret["name"] not in secret_names, "thin-prod-secret-state")
            secret_names.add(secret["name"])
            if "keyVaultUrl" in secret:
                common.require(common.matches(
                    r"https://[a-z0-9-]+\.vault\.azure\.net/secrets/[A-Za-z0-9-]+/[A-Za-z0-9-]+",
                    secret["keyVaultUrl"],
                ), "thin-prod-secret-state")
            else:
                common.require(common.matches(
                    common.HEX64, policy.excluded_secret_proofs.get(secret["name"]),
                ), "thin-prod-secret-state")
        template = revision["properties"]["template"]
        common.require(isinstance(template["containers"], list) and bool(template["containers"]),
                       "thin-prod-projection-shape")
        for container in [*template["containers"], *template.get("initContainers", [])]:
            common.require(isinstance(container, dict) and common.matches(
                r"[a-z0-9][a-z0-9./:_-]+@sha256:" + common.HEX64, container.get("image"),
            ), "thin-prod-projection-shape")
            env_names = set()
            for env in container.get("env", []):
                common.require(isinstance(env, dict)
                               and common.matches(r"[A-Za-z_][A-Za-z0-9_]{0,255}", env.get("name"))
                               and env["name"] not in env_names, "thin-prod-secret-state")
                env_names.add(env["name"])
                if "value" in env:
                    common.require(set(env) == {"name", "value"}
                                   and env["name"] in policy.nonsecret_env
                                   and isinstance(env["value"], str), "thin-prod-secret-state")
                else:
                    common.require(set(env) == {"name", "secretRef"}
                                   and env["secretRef"] in secret_names, "thin-prod-secret-state")
        # Desired template can differ from the selected revision. Classify both;
        # never persist an unclassified literal merely because it was not serving.
        desired = app["properties"].get("template")
        common.require(common.encode(desired) == common.encode(template), "thin-prod-projection-shape")
        traffic = configuration["ingress"]["traffic"]
        common.require(isinstance(traffic, list) and bool(traffic), "thin-prod-traffic")
        names = set()
        for row in traffic:
            common.require(
                isinstance(row, dict) and set(row) <= {"revisionName", "weight", "label", "latestRevision"}
                and isinstance(row.get("revisionName"), str) and row["revisionName"] not in names
                and common.matches(re.escape(app["name"]) + r"--[a-z0-9-]{1,40}", row["revisionName"])
                and type(row.get("weight")) is int and 0 <= row["weight"] <= 100
                and ("latestRevision" not in row or row["latestRevision"] is False)
                and ("label" not in row or row["label"] is None
                     or common.matches(r"[a-z][a-z0-9-]{0,62}", row["label"])),
                "thin-prod-traffic",
            )
            names.add(row["revisionName"])
        common.require(sum(row["weight"] for row in traffic) == 100, "thin-prod-traffic")
        clean = walk({"app": app, "revision": revision, "auth": auth}, "")
        template_bytes = common.encode({
            "schema": TEMPLATE_SCHEMA, "apiVersion": API_VERSION, "revisionId": revision["id"],
            "identity": clean["app"]["identity"], "template": clean["revision"]["properties"]["template"],
        })
        app_bytes = common.encode({
            "schema": APP_SCHEMA, "apiVersion": API_VERSION, "app": clean["app"], "auth": clean["auth"],
        })
        traffic_bytes = common.encode({
            "schema": TRAFFIC_SCHEMA, "apiVersion": API_VERSION, "appId": app_id,
            "activeRevisionsMode": configuration["activeRevisionsMode"], "traffic": traffic,
        })
        for data in (template_bytes, app_bytes, traffic_bytes):
            common.bounded_json(data)
        return State(template_bytes, app_bytes, traffic_bytes)
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        if isinstance(error, common.Refused):
            raise
        raise common.Refused("thin-prod-projection-shape") from None


def inverse_traffic_state(app: dict[str, Any], preimage: bytes, previous: str, target: str) -> dict[str, Any]:
    """Reconstruct only the proved traffic inverse, never mask any other state drift."""
    traffic = common.bounded_json(preimage)
    common.exact(traffic, ("schema", "apiVersion", "appId", "activeRevisionsMode", "traffic"))
    common.require(traffic["schema"] == TRAFFIC_SCHEMA and traffic["apiVersion"] == API_VERSION
                   and traffic["appId"] == app["id"]
                   and traffic["activeRevisionsMode"] == "Multiple", "thin-prod-rollback")
    common.require(traffic["traffic"] == [{"revisionName": previous, "weight": 100}]
                   and app["properties"]["configuration"]["ingress"]["traffic"]
                   == [{"revisionName": target, "weight": 100}], "thin-prod-rollback")
    restored = copy.deepcopy(app)
    restored["properties"]["configuration"]["ingress"]["traffic"] = traffic["traffic"]
    return restored
