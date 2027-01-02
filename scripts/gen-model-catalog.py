#!/usr/bin/env python3
"""Generate the runtime model catalog shipped inside the API image.

The API's Docker build context is ``app/api`` and therefore cannot read
``infra/models.json`` at build time. This script transforms the
infrastructure catalog (the source of truth that also drives the Bicep model
deployments) into a UI-friendly catalog bundled into the package:

    infra/models.json  ->  app/api/src/ai4ia_api/data/model_catalog.json

Each catalog entry carries the precomputed *deployment name* that matches the
Bicep naming convention, so the backend can route a request straight to the
correct Foundry deployment through the model gateway.

Run from the repo root:  python scripts/gen-model-catalog.py
Verify-only (CI drift):  python scripts/gen-model-catalog.py --check
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _generator import build_parser, check_or_write
from _model_targets import image_editing, image_editing_default, model_target, runtime_enabled
from _model_naming import deployment_name
from _model_routing import routing_configuration

REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE = REPO_ROOT / "infra" / "models.json"
TARGET = REPO_ROOT / "app" / "api" / "src" / "ai4ia_api" / "data" / "model_catalog.json"


def build_catalog(models: dict) -> dict:
    naming = models["naming"]
    regions = models["regions"]
    # Deployment-name token — the single source of truth in infra/models.json `naming`,
    # matching infra/main.bicep (which reads the same field). Change it there for a tenant move.
    subscription_token = naming["subscriptionToken"]

    items = []
    for model in models["catalog"]:
        target = model_target(model)
        routing = routing_configuration(model, models)
        options = []
        for dep in model["deployments"]:
            region = dep["region"]
            sku = dep["sku"]
            region_meta = regions.get(region, {})
            options.append(
                {
                    "region": region,
                    "dataZone": region_meta.get("dataZone"),
                    "sku": sku,
                    "modelVersion": dep["version"],
                    "deploymentName": deployment_name(models, model["name"], dep),
                }
            )
        items.append(
            {
                "id": model["name"],
                "displayName": model.get("displayName", model["name"]),
                "category": model.get("category", "chat"),
                # Sparse like deploymentTarget: only the non-default state is
                # recorded, so enabled rows stay byte-identical.
                **({} if runtime_enabled(model) else {"runtimeEnabled": False}),
                "format": model["format"],
                "api": model.get("api", "chat"),
                **({"routing": routing} if routing is not None else {}),
                "requiredRealtimeProtocol": model.get("requiredRealtimeProtocol"),
                "contextWindow": model.get("contextWindow"),
                "maxOutputTokens": model.get("maxOutputTokens"),
                "toolCalling": model.get("toolCalling"),
                "inputModalities": model.get("inputModalities", ["text"]),
                "imageSizes": model.get("imageSizes"),
                "imageQualities": model.get("imageQualities"),
                **({"imageRetirement": model["imageRetirement"]} if "imageRetirement" in model else {}),
                # Sparse: only an editing-capable row records these, so every
                # other row stays byte-identical.
                **({"imageEditing": True} if image_editing(model) else {}),
                **({"imageEditingDefault": True} if image_editing_default(model) else {}),
                "reasoningEffort": model.get("reasoningEffort"),
                **({"deploymentTarget": target} if target != "source" else {}),
                **({"transcriptionGatewayPlacement": {
                    "region": placement["region"],
                    "sku": placement["sku"],
                    "modelVersion": placement["version"],
                    "dataZone": regions[placement["region"]]["dataZone"],
                }} if (placement := model.get("transcriptionGatewayPlacement")) else {}),
                **({"chatGatewayPlacement": {
                    "sku": chat_placement["sku"],
                    "modelVersion": chat_placement["version"],
                    **({"dataZone": chat_placement["dataZone"]} if "dataZone" in chat_placement else {}),
                }} if (chat_placement := model.get("chatGatewayPlacement")) else {}),
                **{key: model[key] for key in (
                    "samplingSupported", "samplingRequiresNoReasoning", "maxTokensParameter",
                    "defaultMaxOutputTokens", "anthropicThinking", "defaultReasoningEffort",
                ) if key in model},
                "options": options,
            }
        )

    return {
        "_comment": "GENERATED by scripts/gen-model-catalog.py from infra/models.json. Do not edit by hand.",
        "subscriptionToken": subscription_token,
        "regions": regions,
        "models": items,
    }


def main() -> int:
    parser = build_parser(__doc__)
    args = parser.parse_args()

    models = json.loads(SOURCE.read_text(encoding="utf-8"))
    catalog = build_catalog(models)
    rendered = json.dumps(catalog, indent=2) + "\n"

    if args.check:
        rc = check_or_write(
            TARGET,
            rendered,
            regenerate_hint="model_catalog.json is stale. Run: python scripts/gen-model-catalog.py",
            check=True,
        )
        if rc == 0:
            print("model_catalog.json is up to date.")
        return rc

    check_or_write(TARGET, rendered, regenerate_hint="", check=False)
    print(f"Wrote {TARGET.relative_to(REPO_ROOT)} ({len(catalog['models'])} models).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
