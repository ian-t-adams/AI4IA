#!/usr/bin/env python3
"""Validate infra/models.json internal consistency beyond JSON-schema shape.

Checks that the data-driven catalog cannot silently drop deployments:
  * every deployment.region is defined under `regions`
  * every deployment.sku has a short token under `naming.skuShort`
  * generated deployment names (model + region + skuShort) are unique
  * no duplicate (model, region) pairs
  * ``runtimeEnabled``, when present, is a strict Boolean
  * ``imageEditing`` / ``imageEditingDefault``, when present, are strict
    Booleans on Azure OpenAI image rows only, and at most one row is the
    default editing model

Exit non-zero on any violation. Safe to run locally or in CI.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _capacity_evidence import EvidenceError
from _production_capacity import parse_policy
from _model_targets import (
    image_editing, image_editing_default, model_target, provisioning_enabled, runtime_enabled,
)
from _model_routing import routing_configuration
from _model_naming import deployment_base, deployment_name

HERE = Path(__file__).resolve().parent
MODELS = HERE.parent / "infra" / "models.json"


def main() -> int:
    data = json.loads(MODELS.read_text(encoding="utf-8"))
    regions = set(data["regions"].keys())
    sku_short = data["naming"]["skuShort"]
    errors: list[str] = []
    seen_names: dict[str, str] = {}
    # (model, region, sku). NOT (model, region): a model may legitimately have
    # both a GlobalStandard and a DataZoneStandard deployment in one region --
    # that is exactly how the data-residency policy gets a zone-bounded option
    # to route to. The deployment NAME carries the skuShort token, so the two
    # stay distinct; `seen_names` below is what actually enforces that.
    seen_triples: set[tuple[str, str, str]] = set()
    try:
        parse_policy(data)
    except EvidenceError as exc:
        errors.append(f"production capacity policy: {exc.code}")

    editing_defaults: list[str] = []
    for model in data["catalog"]:
        name = model["name"]
        try:
            deployment_base(model)
        except ValueError as exc:
            errors.append(f"{name}: {exc}")
            continue
        try:
            model_target(model)
        except ValueError as exc:
            errors.append(f"{name}: {exc}")
        try:
            runtime_enabled(model)
        except ValueError as exc:
            errors.append(f"{name}: {exc}")
        try:
            provisioning_enabled(model)
        except ValueError as exc:
            errors.append(f"{name}: {exc}")
        try:
            routing_configuration(model, data)
        except ValueError as exc:
            errors.append(f"{name}: {exc}")
        try:
            image_editing(model)
            if image_editing_default(model):
                editing_defaults.append(name)
        except ValueError as exc:
            errors.append(f"{name}: {exc}")
        thinking = model.get("anthropicThinking")
        if thinking is not None and (
            model.get("api") != "anthropic"
            or thinking not in ("disabled", "adaptive")
            or not model.get("reasoningEffort")
            or set(model["reasoningEffort"]) - {"low", "medium", "high"}
            or model.get("samplingSupported") is not False
            or (thinking == "adaptive" and (
                model.get("toolCalling") is not False or model.get("inputModalities") != ["text"]
            ))
        ):
            errors.append(f"{name}: unsupported Anthropic Claude profile")
        if model.get("requiredRealtimeProtocol") not in (None, "ga") or (
            "requiredRealtimeProtocol" in model and model["category"] != "realtime"
        ):
            errors.append(f"{name}: requiredRealtimeProtocol is only valid as 'ga' on realtime models")
        api = model.get("api", "chat")
        placement = model.get("transcriptionGatewayPlacement")
        if placement is not None and (
            not isinstance(placement, dict) or set(placement) != {"region", "sku", "version"}
            or model["format"] != "OpenAI" or model["category"] != "transcription"
            or api != "chat" or model["deployments"]
            or not isinstance(placement["region"], str) or placement["region"] not in regions
            or placement["sku"] != "DataZoneStandard"
            or not isinstance(placement["version"], str) or not placement["version"].strip()
        ):
            errors.append(f"{name}: invalid gateway-only transcription placement")
        if placement is None and not model["deployments"] and "chatGatewayPlacement" not in model:
            errors.append(f"{name}: no deployments or gateway transcription placement")
        chat_placement = model.get("chatGatewayPlacement")
        if chat_placement is not None and (
            not isinstance(chat_placement, dict)
            or set(chat_placement) - {"sku", "dataZone", "version"}
            or chat_placement.get("sku") not in {"GlobalStandard", "DataZoneStandard"}
            or (chat_placement["sku"] == "DataZoneStandard") is ("dataZone" not in chat_placement)
            or chat_placement.get("dataZone", "US") not in {"US", "EU"}
            or not isinstance(chat_placement.get("version"), str) or not chat_placement["version"].strip()
            or model["category"] not in {"chat", "chat-fast", "reasoning", "reasoning-oss", "router", "research"}
            or api not in {"chat", "responses"} or model["deployments"] or placement is not None
            or "deploymentTarget" in model or "routing" in model
        ):
            errors.append(f"{name}: invalid gateway-only chat placement")
        conditional_sampling = model.get("samplingRequiresNoReasoning", False)
        if type(conditional_sampling) is not bool or (
            conditional_sampling and (
                api != "responses" or model.get("samplingSupported") is not True
                or "none" not in model.get("reasoningEffort", [])
            )
        ):
            errors.append(f"{name}: conditional sampling requires Responses and explicit none effort")
        token_parameter = model.get("maxTokensParameter")
        if token_parameter is not None and (
            api != "chat" or token_parameter not in {"max_tokens", "max_completion_tokens"}
        ):
            errors.append(f"{name}: invalid Chat Completions token parameter")
        default_output = model.get("defaultMaxOutputTokens")
        if default_output is not None and (
            type(default_output) is not int or default_output <= 0
            or not isinstance(model.get("maxOutputTokens"), int)
            or default_output > model["maxOutputTokens"]
            or (
                isinstance(model.get("contextWindow"), int)
                and default_output >= model["contextWindow"]
            )
        ):
            errors.append(f"{name}: default output must fit the output ceiling and leave room for input")
        if api not in {
            "chat",
            "responses",
            "anthropic",
            "mai",
            "bfl",
            "mistral_ocr",
            "decision",
        }:
            errors.append(
                f"{name}: api '{api}' must be 'chat', 'responses', 'anthropic', "
                "'mai', 'bfl', 'mistral_ocr', or 'decision'"
            )
        if (api == "decision" or model["category"] == "decision") and (
            api != "decision" or model["category"] != "decision" or model["format"] != "Microsoft"
            or model.get("toolCalling") is not False or model.get("samplingSupported") is not False
            or model.get("inputModalities") != ["text", "json"]
        ):
            errors.append(f"{name}: decision requires a nonchat Microsoft text/JSON profile")
        for dep in model["deployments"]:
            if dep.keys() - {
                "region",
                "sku",
                "capacity",
                "version",
                "production",
                "deploymentNameOverride",
            }:
                errors.append(f"{name}: unsupported deployment fields")
            region = dep["region"]
            sku = dep["sku"]
            if region not in regions:
                errors.append(
                    f"{name}: deployment region '{region}' is not defined in regions "
                    f"({sorted(regions)})"
                )
                continue
            if sku not in sku_short:
                errors.append(
                    f"{name}: sku '{sku}' has no naming.skuShort token "
                    f"({sorted(sku_short)})"
                )
                continue
            triple = (name, region, sku)
            if triple in seen_triples:
                errors.append(
                    f"{name}: duplicate deployment for region '{region}' sku '{sku}'"
                )
            seen_triples.add(triple)
            dep_name = deployment_name(data, name, dep)
            name_key = dep_name.casefold()
            if name_key in seen_names:
                errors.append(
                    f"duplicate deployment name '{dep_name}' "
                    f"({seen_names[name_key]} and {name})"
                )
            seen_names[name_key] = name

    if len(editing_defaults) > 1:
        errors.append(
            "imageEditingDefault may mark at most one model; found "
            f"{', '.join(editing_defaults)}"
        )

    deployments = sum(len(m["deployments"]) for m in data["catalog"])
    if errors:
        print(f"FAIL: {len(errors)} catalog issue(s) in {MODELS}:")
        for e in errors:
            print(f"  - {e}")
        return 1

    print(
        f"OK: {len(data['catalog'])} models, {deployments} deployments across "
        f"{len(regions)} regions; all regions/SKUs/names consistent."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
