#!/usr/bin/env python3
"""Fail fast on contradictory deployment parameters.

This validates relationships that Bicep cannot express cleanly in
main.parameters.json. It intentionally does not require feature endpoints that
main.bicep derives from provisioned resources.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app" / "api" / "src"))
from _capacity_evidence import EvidenceError
from _claude_binding import configured_binding
from _json_transport import TRANSPORTS, TransportError, decode
from _production_capacity import PROFILES, bind_scope, effective_capacity, parse_policy
from _api_private import validate_prefixes
from _model_targets import provisioning_enabled
from ai4ia_api.shared_gateway_contract import load_shared_gateway_manifest
from ai4ia_api.thin_gateway_contract import load_thin_gateway_manifest

ROOT = Path(__file__).resolve().parents[1]
PARAMETERS_FILE = ROOT / "infra" / "main.parameters.json"
MODELS_FILE = ROOT / "infra" / "models.json"
PLACEHOLDER_RE = re.compile(r"^\$\{(?P<name>[A-Z0-9_]+)(?:=(?P<default>.*))?\}$")
RAW_JSON_TOKEN_RE = re.compile(
    r"\$\{("
    + "|".join(re.escape(transport.variable) for transport in TRANSPORTS)
    + r")(?:=[^}]*)?\}"
)


def parameter_value(parameters: dict[str, Any], name: str, default: Any = None) -> Any:
    return parameters.get(name, {}).get("value", default)


def resolve_placeholder(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    match = PLACEHOLDER_RE.match(value)
    if match is None:
        return value
    env_value = os.environ.get(match.group("name"))
    if env_value is not None and env_value.strip():
        return env_value
    return match.group("default") or ""


def truthy(value: Any) -> bool:
    value = resolve_placeholder(value)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def text(value: Any) -> str:
    value = resolve_placeholder(value)
    if value is None:
        return ""
    return str(value).strip()


def transported_json(parameters: dict[str, Any], errors: list[str]) -> dict[str, str]:
    """Decode each JSON transport azd will pass; return the raw values, stripped.

    azd substitutes values into main.parameters.json unescaped, so a JSON-valued
    variable crosses it only as its base64 transport (scripts/_json_transport.py).
    A transport resolved from the environment must decode back to the operator's
    raw variable exactly: a missing, stale or hand-set transport would deploy
    something other than what was configured and validated. Keys are the decoded
    Bicep value names (groupPolicyJson, ...).
    """
    for name, entry in parameters.items():
        value = entry.get("value") if isinstance(entry, dict) else None
        for variable in RAW_JSON_TOKEN_RE.findall(value if isinstance(value, str) else ""):
            errors.append(
                f"{name} substitutes {variable} directly, but azd inserts values into "
                f"main.parameters.json unescaped; read its {variable}_B64 transport instead."
            )
    decoded: dict[str, str] = {}
    for transport in TRANSPORTS:
        label = f"{transport.transport_parameter} ({transport.transport_variable})"
        declared = parameter_value(parameters, transport.transport_parameter, "")
        placeholder = PLACEHOLDER_RE.match(declared) if isinstance(declared, str) else None
        if placeholder is not None and placeholder.group("name") != transport.transport_variable:
            errors.append(f"{transport.transport_parameter} must read {transport.transport_variable}.")
        # Exactly what azd substitutes: an empty or unset variable takes the
        # default, and nothing is stripped.
        carried = declared
        if placeholder is not None:
            carried = os.environ.get(placeholder.group("name")) or placeholder.group("default") or ""
        if carried is None:
            carried = ""
        decoded[transport.parameter] = ""
        if not isinstance(carried, str):
            errors.append(f"{label} must be a base64 string.")
            continue
        limit = transport.transport_max_length
        if limit is not None and len(carried) > limit:
            errors.append(
                f"{label} exceeds {limit} characters, the encoding of the "
                f"{transport.max_bytes}-byte bound."
            )
        try:
            raw = decode(carried)
        except TransportError:
            errors.append(
                f"{label} is not the canonical UTF-8 base64 transport of {transport.variable}; "
                "derive it with scripts/derive-json-transport.py."
            )
            continue
        expected = os.environ.get(transport.variable, "")
        if placeholder is not None and raw != expected:
            if not carried:
                problem = f"it is empty while {transport.variable} is set"
            elif not expected:
                problem = f"it is set while {transport.variable} is empty"
            else:
                problem = f"it decodes to a different value than {transport.variable}"
            errors.append(
                f"{transport.transport_variable} does not carry {transport.variable}: {problem}. "
                "deploy.yml and the azd preprovision hook derive it from the raw variable; "
                "set only the raw variable."
            )
        decoded[transport.parameter] = raw.strip()
    return decoded


RETIRED_PARAMETERS = frozenset({
    "vnetIsolationEnabled", "dataTierPrivate",
    "proxyProfilesEnabled", "proxyProfileProjectionJson", "proxyProfileProjectionJsonBase64",
    "proxyEventHubTelemetryEnabled", "proxyAsyncEnabled",
    "companionAppEnabled", "companionAppImage", "companionAppEntraClientId",
    "companionAppAdminGroupIds", "companionAppAdminPrincipalIds",
    "companionAppAllowedIpRanges", "companionAppMinReplicas",
})
RETIRED_FLAG_VARIABLES = (
    "AI4IA_PROXY_PROFILES_ENABLED", "AI4IA_PROXY_EVENTHUB_TELEMETRY_ENABLED",
    "AI4IA_PROXY_ASYNC_ENABLED", "AI4IA_COMPANION_APP_ENABLED",
)
RETIRED_VALUE_VARIABLES = (
    "AI4IA_PROXY_PROFILE_PROJECTION_JSON", "AI4IA_PROXY_PROFILE_PROJECTION_JSON_B64",
    "AI4IA_COMPANION_APP_IMAGE", "AI4IA_COMPANION_APP_ENTRA_CLIENT_ID",
    "AI4IA_COMPANION_APP_ADMIN_GROUP_IDS", "AI4IA_COMPANION_APP_ADMIN_PRINCIPAL_IDS",
    "AI4IA_COMPANION_APP_ALLOWED_IP_RANGES", "AI4IA_COMPANION_APP_MIN_REPLICAS",
)


def retired_configuration_errors(parameters: dict[str, Any]) -> list[str]:
    """Reject stale configuration without reading or printing retired payloads."""
    names = set(parameters) & RETIRED_PARAMETERS
    for name in RETIRED_FLAG_VARIABLES:
        value = os.environ.get(name, "").strip().lower()
        if value and value != "false":
            names.add(name)
    for name in RETIRED_VALUE_VARIABLES:
        if os.environ.get(name, "").strip():
            names.add(name)
    return [
        f"{name} has been removed; remove this setting before provisioning. "
        "Retained Azure resources and user data require separate cleanup approval."
        for name in sorted(names)
    ]


def main(*, require_deployment_attestation: bool = False) -> int:
    raw = json.loads(PARAMETERS_FILE.read_text(encoding="utf-8"))
    parameters = raw.get("parameters", {})
    models = json.loads(MODELS_FILE.read_text(encoding="utf-8"))
    errors = retired_configuration_errors(parameters)
    warnings: list[str] = []
    deployable_catalog = []
    for model in models.get("catalog", []):
        try:
            enabled = provisioning_enabled(model)
        except ValueError as exc:
            errors.append(f"Model {model.get('name')!r}: {exc}.")
            continue
        if (
            enabled
            and model.get("deploymentTarget", "source") == "source"
            and model.get("format") != "Anthropic"
        ):
            deployable_catalog.append(model)
    try:
        validate_prefixes(
            text(parameter_value(parameters, "apiNetworkPhase", "legacy")),
            text(parameter_value(parameters, "apiPrivateVnetPrefix", "")),
            text(parameter_value(parameters, "apiPrivateSubnetPrefix", "")),
            text(parameter_value(parameters, "cosmosPrivateEndpointSubnetPrefix", "")),
        )
    except ValueError as exc:
        errors.append(str(exc))
    json_values = transported_json(parameters, errors)
    revisions_mode = text(parameter_value(parameters, "apiActiveRevisionsMode", "Single"))
    traffic_revision = text(parameter_value(parameters, "apiTrafficRevisionName", "")).strip()
    if revisions_mode not in {"Single", "Multiple"}:
        errors.append("apiActiveRevisionsMode must be Single or Multiple.")
    elif revisions_mode == "Multiple" and not re.fullmatch(
        r"[a-z][a-z0-9-]{0,30}--[a-z0-9][a-z0-9-]{0,62}", traffic_revision
    ):
        errors.append(
            "apiActiveRevisionsMode=Multiple requires apiTrafficRevisionName to name the exact "
            "serving revision; provisioning must never fall back to latestRevision traffic."
        )
    elif revisions_mode == "Single" and traffic_revision:
        errors.append("apiTrafficRevisionName must be empty when apiActiveRevisionsMode=Single.")
    shared_enabled = truthy(parameter_value(parameters, "sharedGatewayEnabled", False))
    consumer_mode = text(parameter_value(parameters, "sharedGatewayConsumerMode", "legacy"))
    if consumer_mode not in {"legacy", "thin"}:
        errors.append("sharedGatewayConsumerMode must be legacy or thin.")
    if consumer_mode == "thin" and not shared_enabled:
        errors.append("sharedGatewayConsumerMode=thin requires sharedGatewayEnabled=true.")
    if truthy(parameter_value(parameters, "sharedGatewayStrict", False)) and (
        not shared_enabled or consumer_mode != "thin"
    ):
        errors.append("sharedGatewayStrict requires sharedGatewayEnabled=true and sharedGatewayConsumerMode=thin.")
    opted_in = {
        item.strip()
        for item in text(parameter_value(parameters, "sharedGatewayDeployments", "")).split(",")
        if item.strip()
    }
    if opted_in and not shared_enabled:
        errors.append("sharedGatewayDeployments requires sharedGatewayEnabled=true.")
    if shared_enabled:
        if text(parameter_value(parameters, "apiNetworkPhase", "legacy")).lower() != "private":
            errors.append(
                "Shared gateway routing requires apiNetworkPhase=private for the "
                "active private-API pilot."
            )
        if text(parameter_value(parameters, "apiAuthProvider", "dev")).lower() != "entra":
            errors.append("Shared gateway routing requires apiAuthProvider=entra.")
        if text(parameter_value(parameters, "appEnvironment", "dev")).lower() == "local":
            errors.append("Shared gateway routing is unavailable in the local environment.")
        try:
            # The deployed API compares this caller id with its actual AZURE_CLIENT_ID.
            if consumer_mode == "thin":
                thin = load_thin_gateway_manifest(
                    json_values.get("sharedGatewayActivationManifest"),
                    api_identity_client_id=None, require_api_identity=False,
                )
                if opted_in:
                    raise ValueError("Thin gateway does not accept deployment opt-ins.")
                catalog = {row["name"]: row for row in models["catalog"]}
                for model_id in thin.models:
                    row = catalog.get(model_id)
                    if (
                        row is None or row.get("runtimeEnabled", True) is not True
                        or row.get("category") != "embedding" and (
                            row.get("category") not in {
                                "chat", "chat-fast", "reasoning", "reasoning-oss", "router", "research",
                            } or row.get("api", "chat") not in {"chat", "responses"}
                        )
                    ):
                        raise ValueError("Thin gateway model is unavailable or unsupported.")
            else:
                manifest = load_shared_gateway_manifest(
                    json_values.get("sharedGatewayActivationManifest"),
                    api_identity_client_id=None,
                    require_api_identity=False,
                )
                # The loader accepts schema-only fixtures; only resolved configuration may provision.
                if manifest.status != "resolved":
                    raise ValueError("a resolved manifest is required; schema-only cannot enable routing.")
                if not opted_in:
                    raise ValueError(
                        "sharedGatewayEnabled requires a non-empty sharedGatewayDeployments opt-in list."
                    )
                unresolved = manifest.unresolved_opt_ins(opted_in)
                if unresolved:
                    raise ValueError(
                        f"opt-in deployment {unresolved[0]!r} is not in the manifest."
                    )
        except ValueError as exc:
            errors.append(f"Shared gateway activation: {exc}")
    model_capacity_profile = text(
        parameter_value(parameters, "modelCapacityProfile", "baseline")
    ).lower()
    capacity_policy_valid = True
    if model_capacity_profile not in PROFILES:
        errors.append("modelCapacityProfile must be baseline, production or maximum.")
        capacity_policy_valid = False
    try:
        policy = parse_policy(
            models, required=model_capacity_profile == "production",
            include_anthropic=truthy(parameter_value(parameters, "claudeEnabled", False)),
        )
        if policy is not None and model_capacity_profile == "production" and require_deployment_attestation:
            environment = text(parameter_value(parameters, "environmentName"))
            workload_token = text(parameter_value(parameters, "workload", "ai4ia"))
            bind_scope(
                policy, os.environ.get("AZURE_SUBSCRIPTION_ID", ""),
                f"rg-{workload_token}-{environment}", environment,
            )
    except EvidenceError as exc:
        errors.append(f"production capacity policy: {exc.code}")
        capacity_policy_valid = False

    workload = text(parameter_value(parameters, "workload", "ai4ia"))
    environment_name = text(parameter_value(parameters, "environmentName"))
    name_pattern = re.compile(r"[a-z0-9](?:[a-z0-9-]{1,18}[a-z0-9])")
    if re.fullmatch(name_pattern, workload) is None:
        errors.append(
            "workload must be 3-20 lowercase letters, digits, or internal hyphens."
        )
    if environment_name:
        if re.fullmatch(name_pattern, environment_name) is None:
            errors.append(
                "environmentName must be 3-20 lowercase letters, digits, or internal "
                "hyphens so every derived Azure resource name is valid."
            )
    elif require_deployment_attestation:
        errors.append(
            "A real provision requires AZURE_ENV_NAME; placeholders cannot identify "
            "the deployment or produce valid Azure resource names."
        )

    if environment_name:
        # Keep existing names; reject inputs that take() would truncate before
        # the complete 13-character uniqueString suffix reaches ARM.
        suffix = "x" * 13
        if len(f"cosmos-{workload}-{environment_name}-{suffix}") > 44:
            errors.append(
                "workload and environmentName must total at most 22 characters "
                "to preserve the Cosmos account's complete unique suffix."
            )
        foundry_token = text((models.get("naming") or {}).get("foundryToken"))
        for region in models.get("regions", {}):
            if len(f"mf-{foundry_token}-{environment_name}-{region}-{suffix}") > 60:
                errors.append(
                    f"Foundry account naming in {region} would truncate its unique suffix; "
                    "shorten naming.foundryToken or environmentName before provisioning."
                )

    # Claude deployments auto-accept Anthropic Marketplace terms through the
    # modelProviderData block in modules/models.bicep. These are legal
    # attestations, not harmless deployment labels, so never infer them from
    # owner/cost tags or ship plausible-looking defaults.
    has_anthropic = any(
        model.get("format") == "Anthropic" and model.get("deployments")
        for model in models.get("catalog", [])
    )
    organization = text(parameter_value(parameters, "claudeOrganizationName"))
    country = text(parameter_value(parameters, "claudeCountryCode"))
    industry = text(parameter_value(parameters, "claudeIndustry"))
    claude_enabled = truthy(parameter_value(parameters, "claudeEnabled", False))
    claude_external = truthy(parameter_value(parameters, "claudeExternalEnabled", False))
    claude_gateway = truthy(parameter_value(parameters, "claudeGatewayEnabled", False))
    try:
        configured_binding({
            **os.environ,
            "AI4IA_CLAUDE_ENABLED": str(claude_enabled).lower(),
            "AI4IA_CLAUDE_EXTERNAL_ENABLED": str(claude_external).lower(),
            "AI4IA_CLAUDE_GATEWAY_ENABLED": str(claude_gateway).lower(),
            "AI4IA_CLAUDE_GATEWAY_URL": text(parameter_value(parameters, "claudeGatewayUrl")),
            "AI4IA_CLAUDE_GATEWAY_API_KEY": text(parameter_value(parameters, "claudeGatewayApiKey")),
            "AI4IA_CLAUDE_BINDING_JSON": json_values["claudeBindingJson"],
        })
    except EvidenceError as exc:
        errors.append(f"Cross-tenant Claude configuration: {exc.code}.")
    if claude_enabled and not has_anthropic:
        errors.append(
            "claudeEnabled=true but infra/models.json contains no Anthropic deployment."
        )
    if has_anthropic and (
        (claude_enabled and not claude_gateway) or claude_external or any((organization, country, industry))
    ):
        if not organization or organization.casefold() in {
            "your organization",
            "example",
            "contoso",
        }:
            errors.append(
                "Anthropic deployments require claudeOrganizationName to be the real "
                "legal entity accepting the Marketplace terms."
            )
        if not re.fullmatch(r"[A-Z]{2}", country):
            errors.append(
                "Anthropic deployments require claudeCountryCode as an uppercase "
                "ISO-2 country code (for example US)."
            )
        if not re.fullmatch(r"[a-z][a-z0-9_-]*", industry):
            errors.append(
                "Anthropic deployments require a non-empty lowercase claudeIndustry "
                "value matching the Foundry Marketplace selection."
            )

    # The primary Foundry account and all CU postprovision outputs are selected by
    # this value. Validate it against the same catalog Bicep loads before ARM can
    # create shared/paid resources; an array-index failure late in deployment is
    # not an acceptable location-validation strategy.
    location = text(parameter_value(parameters, "location", "eastus2"))
    region_config = (models.get("regions") or {}).get(location)
    if region_config is None:
        errors.append(
            f"location={location!r} is not defined in infra/models.json regions."
        )
    elif not region_config.get("primary", False):
        errors.append(
            f"location={location!r} exists in infra/models.json but is not marked primary."
        )

    if region_config:
        required_cu_deployments = {
            ("gpt-5.2", "GlobalStandard"),
            ("text-embedding-3-large", "GlobalStandard"),
        }
        available = {
            (model.get("name"), deployment.get("sku"))
            for model in deployable_catalog
            for deployment in model.get("deployments", [])
            if deployment.get("region") == location
        }
        missing = sorted(required_cu_deployments - available)
        if missing:
            rendered = ", ".join(f"{name}/{sku}" for name, sku in missing)
            errors.append(
                "Bicep primary-region outputs require Content Understanding model "
                f"deployments in {location}: missing {rendered}. "
                "Required rows must remain source-targeted, non-Anthropic and "
                "provisioningEnabled=true (or omitted), even when "
                "documentUnderstandingEnabled=false."
            )
        cu_completion_versions = {
            deployment.get("version")
            for model in deployable_catalog
            if model.get("name") == "gpt-5.2"
            for deployment in model.get("deployments", [])
            if deployment.get("region") == location
            and deployment.get("sku") == "GlobalStandard"
        }
        if "2025-12-11" not in cu_completion_versions:
            errors.append(
                "Content Understanding requires the supported gpt-5.2 "
                "2025-12-11 model version in the primary region."
            )

    app_environment = text(parameter_value(parameters, "appEnvironment", "dev")).lower()
    auth_provider = text(parameter_value(parameters, "apiAuthProvider", "dev")).lower()
    approvals = truthy(parameter_value(parameters, "workflowApprovalsEnabled", False))
    scheduling = truthy(parameter_value(parameters, "workflowSchedulingEnabled", False))
    if scheduling and not approvals:
        errors.append("workflowSchedulingEnabled=true requires workflowApprovalsEnabled=true.")
    if approvals:
        if not truthy(parameter_value(parameters, "enableDurableWorkflows", False)):
            errors.append("workflowApprovalsEnabled=true requires the existing durable workflow host.")
        if not truthy(parameter_value(parameters, "sessionDeletionEnabled", False)):
            errors.append("workflowApprovalsEnabled=true requires protocol-v1 session deletion readiness.")
        if app_environment != "local" and auth_provider != "entra":
            errors.append("workflowApprovalsEnabled=true requires Entra authentication outside local.")
        try:
            timeout = int(text(parameter_value(parameters, "durableWorkflowTimeoutSeconds", 1800)))
        except (ValueError, TypeError):
            timeout = 0
        if not 1 <= timeout <= 86400:
            errors.append("Workflow automation requires a finite positive runtime of at most 86400 seconds.")
    if app_environment not in {"dev", "prod"}:
        errors.append("appEnvironment must be dev or prod.")
    if auth_provider not in {"dev", "entra"}:
        errors.append("apiAuthProvider must be dev or entra.")

    if app_environment == "prod" and auth_provider != "entra":
        errors.append("appEnvironment=prod requires apiAuthProvider=entra.")

    if truthy(parameter_value(parameters, "toolAutoApproveEnabled", False)) and (
        auth_provider != "entra"
    ):
        errors.append(
            "toolAutoApproveEnabled=true requires apiAuthProvider=entra so durable "
            "user consent cannot be granted through spoofable development identity."
        )

    group_policy = truthy(parameter_value(parameters, "groupPolicyEnabled", False))
    publishing = truthy(parameter_value(parameters, "assetPublishingEnabled", False))
    policy_json = json_values["groupPolicyJson"]
    # Whether the policy composes soft spend limits (group or execution-actor).
    policy_spend = False
    if group_policy or publishing:
        if auth_provider != "entra":
            errors.append("Group policy and asset publishing require apiAuthProvider=entra.")
        if publishing and not group_policy:
            errors.append("assetPublishingEnabled=true requires groupPolicyEnabled=true.")
        if not policy_json or len(policy_json.encode("utf-8")) > 65536:
            errors.append("Enabled group policy requires bounded, nonempty groupPolicyJson.")
        else:
            try:
                policy_config = json.loads(policy_json)
            except (ValueError, RecursionError):
                errors.append("groupPolicyJson must be valid JSON.")
            else:
                if not isinstance(policy_config, dict) or (
                    type(policy_config.get("version", 1)) is not int
                    or policy_config.get("version", 1) != 1
                    or not isinstance(policy_config.get("domains", {}), dict)
                ):
                    errors.append("groupPolicyJson requires the version-1 object contract.")
                elif set(policy_config) - {
                    "version", "domains", "spend", "adminCeiling", "canaryActor", "evaluationActor",
                    "realtimeCanaryActor",
                }:
                    errors.append("groupPolicyJson contains unsupported top-level policy fields.")
                else:
                    policy_spend = policy_config.get("spend") is not None or any(
                        isinstance(policy_config.get(name), dict)
                        and isinstance(policy_config[name].get("restrictions"), dict)
                        and policy_config[name]["restrictions"].get("spend") is not None
                        for name in ("canaryActor", "evaluationActor", "realtimeCanaryActor")
                    )

    if auth_provider == "entra":
        for name in ("entraTenantId", "entraAudience", "entraWebClientId"):
            if not text(parameter_value(parameters, name)):
                errors.append(f"apiAuthProvider=entra requires {name}.")

    if truthy(parameter_value(parameters, "sessionDeletionEnabled", False)):
        if auth_provider != "entra":
            errors.append("sessionDeletionEnabled=true requires apiAuthProvider=entra.")
        rollout_id = text(parameter_value(parameters, "sessionDeletionRolloutId"))
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", rollout_id):
            errors.append(
                "sessionDeletionEnabled=true requires sessionDeletionRolloutId "
                "identifying separately approved cutover/recovery evidence."
            )
        warnings.append(
            "Resumable deletion is new-session-only. Offline preflight does not "
            "prove worker drain: API startup requires the approved durable rollout "
            "record, single-write-region Cosmos, and compatible no-TTL partitions. "
            "No record initialization, legacy enrollment, or background cleanup is automatic."
        )

    if truthy(parameter_value(parameters, "enablePrivateToolCatalog", False)) and not truthy(
        parameter_value(parameters, "enableOfficialMcp", False)
    ):
        errors.append(
            "enablePrivateToolCatalog=true requires enableOfficialMcp=true so every catalog "
            "deployment resolves to an active APIM-fronted MCP route."
        )

    # main.bicep derives the realtime Origin allowlist from the web app this
    # deployment actually creates (Container Apps default FQDN + webCustomDomain
    # when bound), so it is never empty and needs no per-environment value. What
    # does need guarding is the reverse mistake, which is what this file used to
    # mandate: pinning a literal hostname here. A stale hardcoded origin is still
    # "non-empty", so it satisfies both this validator and the API's startup
    # check while naming whatever tenant it was written for -- the stack then
    # comes up green and rejects every browser on the Voice Live handshake.
    # Additional origins belong in the AI4IA_REALTIME_ALLOWED_ORIGINS variable,
    # which Bicep unions into the derived set.
    raw_realtime_origins = parameter_value(parameters, "realtimeAllowedOrigins", "")
    if (
        isinstance(raw_realtime_origins, str)
        and raw_realtime_origins.strip()
        and PLACEHOLDER_RE.match(raw_realtime_origins.strip()) is None
    ):
        errors.append(
            "realtimeAllowedOrigins must not hardcode a hostname in main.parameters.json "
            "(found a literal value): the deployed web origins are derived in main.bicep, "
            "and a literal is tenant-coupled. Use the AI4IA_REALTIME_ALLOWED_ORIGINS "
            "variable to add extra origins."
        )

    if truthy(parameter_value(parameters, "voiceLiveToolsEnabled", False)) and not truthy(
        parameter_value(parameters, "voiceLiveEnabled", False)
    ):
        errors.append("voiceLiveToolsEnabled=true is inert unless voiceLiveEnabled=true.")

    if truthy(parameter_value(parameters, "gatewayAttemptsV1Staged", False)):
        warnings.append(
            "gatewayAttemptsV1Staged provisions only an isolated API, three POST operations, "
            "policy and API-scoped proxy key on the existing APIM. Runtime capability is "
            "still unavailable: exact serving/topology/key-scope readback and "
            "transition-fenced proof are required. Hard quota activation remains refused."
        )

    realtime_ga_enabled = truthy(parameter_value(parameters, "realtimeGaEnabled", False))
    realtime_protocol = text(parameter_value(parameters, "realtimeProtocol", "preview"))
    if realtime_protocol not in {"preview", "ga"}:
        errors.append("realtimeProtocol must be preview or ga.")
    if realtime_ga_enabled and not truthy(parameter_value(parameters, "voiceLiveEnabled", False)):
        errors.append("realtimeGaEnabled=true requires voiceLiveEnabled=true.")
    if realtime_protocol == "ga" and not realtime_ga_enabled:
        errors.append("realtimeProtocol=ga requires realtimeGaEnabled=true.")

    # Speech Voice Live is a second, additive realtime provider. It must never be
    # reachable unless the master Voice Live gate is also on, its allowlist entry
    # is present, and its default (if pointed at Speech) is actually allowlisted.
    # These mirror the fail-closed checks app/api/src/ai4ia_api/config.py enforces
    # at runtime, so a contradictory deployment fails here (at plan time) too.
    speech_voice_live_enabled = truthy(parameter_value(parameters, "speechVoiceLiveEnabled", False))
    voice_provider_allowlist = [
        entry.strip().lower()
        for entry in text(parameter_value(parameters, "voiceProviderAllowlist", "azure_openai")).split(",")
        if entry.strip()
    ]
    voice_default_provider = text(parameter_value(parameters, "voiceDefaultProvider", "azure_openai")).lower()

    if speech_voice_live_enabled and not truthy(parameter_value(parameters, "voiceLiveEnabled", False)):
        errors.append("speechVoiceLiveEnabled=true is inert unless voiceLiveEnabled=true.")

    if "azure_openai" not in voice_provider_allowlist:
        errors.append("voiceProviderAllowlist must always include azure_openai.")

    if voice_default_provider and voice_provider_allowlist and voice_default_provider not in voice_provider_allowlist:
        errors.append("voiceDefaultProvider must be a member of voiceProviderAllowlist.")

    if speech_voice_live_enabled and "speech_voice_live" not in voice_provider_allowlist:
        errors.append(
            "speechVoiceLiveEnabled=true requires voiceProviderAllowlist to include speech_voice_live."
        )

    if not speech_voice_live_enabled and "speech_voice_live" in voice_provider_allowlist:
        errors.append(
            "voiceProviderAllowlist includes speech_voice_live but speechVoiceLiveEnabled is not true; "
            "the provider would be allowlisted but never reachable (or the enablement flag was forgotten)."
        )

    if not text(parameter_value(parameters, "speechVoiceLiveManagedIdentityAudience", "https://ai.azure.com")):
        errors.append(
            "speechVoiceLiveManagedIdentityAudience must not be blanked out; "
            "leave it at its documented default unless a live-validated override is available."
        )

    # Custom photo avatars: default-off, and creation still refuses at runtime
    # until the account reports the Limited Access capability. These checks catch
    # a contradictory deployment at plan time; the API enforces the same posture.
    photo_avatars_enabled = truthy(parameter_value(parameters, "photoAvatarsEnabled", False))
    for name in ("photoAvatarMaxPerUser", "photoAvatarMaxCreationsPerDay"):
        raw_limit = text(parameter_value(parameters, name, 5))
        if not raw_limit.isdigit() or not 1 <= int(raw_limit) <= 50:
            errors.append(f"{name} must be an integer from 1 to 50.")
    for name, default, low, high in (
        ("photoAvatarLiveMaxMinutesPerSession", 10, 1, 60),
        ("photoAvatarLiveIdleTimeoutSeconds", 120, 30, 900),
    ):
        raw_limit = text(parameter_value(parameters, name, default))
        if not raw_limit.isdigit() or not low <= int(raw_limit) <= high:
            errors.append(f"{name} must be an integer from {low} to {high}.")
    if photo_avatars_enabled:
        if text(parameter_value(parameters, "apiAuthProvider", "dev")).lower() != "entra":
            errors.append("photoAvatarsEnabled=true requires apiAuthProvider=entra.")
        warnings.append(
            "photoAvatarsEnabled provisions a Cosmos container, a Blob container and the "
            "exact-operation photo avatar APIM API. Creation stays refused until the home "
            "account reports the CustomAvatar Limited Access capability; the RAI trigger-3 "
            "re-approval and the enablement checks in docs/runbooks/feature-enablement.md "
            "remain prerequisites."
        )

    if truthy(parameter_value(parameters, "documentComputeEnabled", False)) and not truthy(
        parameter_value(parameters, "documentUnderstandingEnabled", False)
    ):
        errors.append("documentComputeEnabled=true requires documentUnderstandingEnabled=true.")
    if truthy(parameter_value(parameters, "imageEditingEnabled", False)) and not truthy(
        parameter_value(parameters, "imageGenerationEnabled", False)
    ):
        # The API refuses to start in this combination: edits read and store
        # generated-image artifacts, whose durable storage ships with generation.
        errors.append("imageEditingEnabled=true requires imageGenerationEnabled=true.")
    cu_enabled = truthy(
        parameter_value(parameters, "documentUnderstandingEnabled", False)
    )
    if cu_enabled and not truthy(parameter_value(parameters, "searchEnabled", False)):
        errors.append(
            "documentUnderstandingEnabled=true requires searchEnabled=true. "
            "Enabled deployed libraries require durable Azure AI Search retrieval; "
            "enable/provision Search with approval or disable the library."
        )
    cu_preview_enabled = truthy(
        parameter_value(parameters, "cuPreviewEnabled", False)
    )
    cu_agentic_analyzer_id = text(
        parameter_value(parameters, "cuAgenticAnalyzerId")
    )
    if cu_preview_enabled and not cu_enabled:
        errors.append(
            "cuPreviewEnabled=true requires documentUnderstandingEnabled=true."
        )
    if cu_agentic_analyzer_id:
        if not cu_preview_enabled:
            errors.append(
                "cuAgenticAnalyzerId requires cuPreviewEnabled=true."
            )
        if re.fullmatch(r"[A-Za-z0-9._-]{1,64}", cu_agentic_analyzer_id) is None:
            errors.append(
                "cuAgenticAnalyzerId must be a valid Content Understanding analyzer id."
            )
        capacities = [
            int(effective_capacity(deployment, model_capacity_profile) or 0)
            for model in deployable_catalog
            if model.get("name") == "gpt-5.2"
            for deployment in model.get("deployments", [])
            if deployment.get("region") == location
            and deployment.get("sku") == "GlobalStandard"
        ] if capacity_policy_valid else []
        if not capacities or max(capacities) < 400:
            errors.append(
                "cuAgenticAnalyzerId requires at least 400K TPM on the primary "
                "gpt-5.2 GlobalStandard deployment."
            )

    for domain_name, cert_name in (
        ("webCustomDomain", "webManagedCertName"),
        ("proxyCustomDomain", "proxyManagedCertName"),
    ):
        domain = text(parameter_value(parameters, domain_name))
        cert = text(parameter_value(parameters, cert_name))
        if cert and not domain:
            errors.append(f"{cert_name} is set but {domain_name} is empty.")
        if domain and not cert:
            warnings.append(f"{domain_name} is set without {cert_name}; Bicep will derive a cert name.")
        if domain:
            # Managed-cert issuance uses domainControlValidation: 'CNAME', so ARM
            # fails this resource unless public DNS for the host already resolves
            # to *this* environment. On a first provision in a new tenant it does
            # not (and cannot — the app does not exist yet), which kills the run
            # after the expensive resources are already built. See
            # docs/runbooks/deployment.md §3 step 3a for the working order.
            warnings.append(
                f"{domain_name}={domain} requires public DNS (CNAME + asuid TXT) to already point "
                "at this environment's container app; a first provision in a new subscription/tenant "
                "must run with the custom-domain variables EMPTY and bind them on a second pass."
            )

    if truthy(parameter_value(parameters, "hardQuotaEnabled", False)):
        if auth_provider != "entra":
            errors.append("hardQuotaEnabled=true requires apiAuthProvider=entra.")
        rollout_id = text(parameter_value(parameters, "hardQuotaRolloutId"))
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", rollout_id):
            errors.append(
                "hardQuotaEnabled=true requires hardQuotaRolloutId identifying a separately "
                "approved request-count rollout record."
            )
        warnings.append(
            "Hard admission is request-count only. Offline preflight does not prove writer "
            "drain or owner bootstrap: API startup requires the approved hard_quota_rollout_v1 "
            "record, single-write-region Session Cosmos and a no-TTL usage container. Owners "
            "without a bootstrapped document are refused; token/USD caps, durable execution "
            "and workflow automation stay refused."
        )
        if group_policy and policy_spend:
            warnings.append(
                "Group policy spend limits, including execution-actor restrictions, remain soft "
                "policy restrictions under hard request-count admission; they are not "
                "hard-enforced caps."
            )

    priorities_enabled = truthy(
        parameter_value(parameters, "proxyPrioritiesEnabled", False)
    )
    priority_workers = text(parameter_value(parameters, "proxyPriorityWorkers"))
    if priorities_enabled and not re.fullmatch(r"\d+:\d+(?:\s*,\s*\d+:\d+)*", priority_workers):
        errors.append(
            "proxyPrioritiesEnabled=true requires proxyPriorityWorkers in "
            "priority:count format (for example 1:2,3:1)."
        )

    min_replicas = int(text(parameter_value(parameters, "proxyMinReplicas", 1)) or "1")
    max_replicas = int(text(parameter_value(parameters, "proxyMaxReplicas", 3)) or "3")
    if min_replicas < 1:
        errors.append("proxyMinReplicas must be at least 1 for the active gateway path.")
    if min_replicas > max_replicas:
        errors.append("proxyMinReplicas must not exceed proxyMaxReplicas.")

    owner = text(parameter_value(parameters, "owner"))
    cost_center = text(parameter_value(parameters, "costCenter"))
    publisher = text(parameter_value(parameters, "apimPublisherEmail"))
    if owner in {"", "ian-t-adams"}:
        errors.append("owner must be set to the current accountable operator, not a personal default.")
    elif owner == "ai4ia-operator":
        message = (
            "owner is still the shipped placeholder 'ai4ia-operator'; set "
            "AI4IA_OWNER so cost and ownership tags are accountable."
        )
        (errors if require_deployment_attestation else warnings).append(message)
    if require_deployment_attestation and cost_center in {"", "genai-demo"}:
        errors.append(
            "A real provision requires AI4IA_COST_CENTER to identify the owning "
            "billing or business unit, not the shipped 'genai-demo' placeholder."
        )
    if publisher in {"", "ianadams@microsoft.com"}:
        errors.append("apimPublisherEmail must be deployment-owned, not a personal mailbox.")
    elif publisher.endswith("@example.com"):
        message = "apimPublisherEmail is still an example address; set it for live deploys."
        (errors if require_deployment_attestation else warnings).append(message)

    budget_start_date = text(parameter_value(parameters, "budgetStartDate"))
    if not budget_start_date:
        if require_deployment_attestation:
            errors.append(
                "A real provision requires AI4IA_BUDGET_START_DATE in yyyy-MM-01 "
                "form so later months cannot mutate the existing Azure budget."
            )
    else:
        try:
            parsed_budget_start = date.fromisoformat(budget_start_date)
        except ValueError:
            errors.append("budgetStartDate must be a real date in yyyy-MM-01 form.")
        else:
            if parsed_budget_start.day != 1:
                errors.append("budgetStartDate must be the first day of a month.")

    # An action group with no receiver is legal ARM and deploys clean, so nothing
    # else fails when alerts are enabled without a recipient -- the rules evaluate
    # and record, but no one is ever notified. That is the "looks enabled, is inert"
    # shape, so warn rather than stay silent. Not an error: recording alert history
    # is still worth having, and the remedy is one variable.
    if truthy(parameter_value(parameters, "enableAlerts", False)) and not text(
        parameter_value(parameters, "alertEmail")
    ):
        warnings.append(
            "enableAlerts=true with no alertEmail: alert rules will record but "
            "notify nobody. Set AI4IA_ALERT_EMAIL to a deliverable mailbox."
        )

    # Same shape one layer down, and it bit us: the budget is created
    # unconditionally, but budgetAlertEmails is not surfaced in
    # main.parameters.json, so it stayed [] and the deployed budget carried an
    # empty notifications map. A $1500/month guardrail that emails nobody looks
    # identical in the portal to one that works. main.bicep now falls back to
    # alertEmail, so the only remaining silent case is both being empty.
    if not text(parameter_value(parameters, "alertEmail")) and not parameter_value(
        parameters, "budgetAlertEmails", []
    ):
        message = (
            "budget has no notification recipient: thresholds will be tracked but "
            "never emailed. Set AI4IA_ALERT_EMAIL (it feeds the budget too)."
        )
        (errors if require_deployment_attestation else warnings).append(message)

    for warning in warnings:
        print(f"WARNING: {warning}")
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1

    print("Deployment parameter prerequisites look sane.")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--require-deployment-attestation",
        action="store_true",
        help=(
            "Require deployment-owned identity, cost, budget, and environment values "
            "in addition to any enabled Marketplace attestation."
        ),
    )
    args = parser.parse_args()
    raise SystemExit(
        main(require_deployment_attestation=args.require_deployment_attestation)
    )
