"""Synthetic Decision catalog for offline adapter and browser controls."""

from pathlib import Path

from ai4ia_api.catalog import ModelCatalog, load_catalog


def decision_catalog() -> ModelCatalog:
    return ModelCatalog.model_validate({
        "models": [{
            "id": "Microsoft-Decision-1",
            "displayName": "Synthetic Decision",
            "format": "Microsoft",
            "category": "decision",
            "api": "decision",
            "toolCalling": False,
            "samplingSupported": False,
            "inputModalities": ["text", "json"],
            "reasoningEffort": [],
            "options": [{
                "deploymentName": "decision-1-slurmfactory-eastus2-dz",
                "region": "eastus2",
                "dataZone": "US",
                "sku": "DataZoneStandard",
                "modelVersion": "1",
            }],
        }],
    })


def write_decision_catalog(directory: Path) -> Path:
    catalog = load_catalog().model_copy(deep=True)
    catalog.models = [entry for entry in catalog.models if entry.category != "decision"]
    catalog.models.extend(decision_catalog().models)
    path = directory / "decision-catalog.json"
    path.write_text(catalog.model_dump_json(), encoding="utf-8")
    return path


def write_apps_decision_catalog(directory: Path) -> Path:
    """Synthetic Decision-1.1 v1 GlobalStandard option, not a live grant."""
    entry = decision_catalog().models[0].model_copy(update={
        "id": "Microsoft-Decision-1.1", "displayName": "Synthetic Decision 1.1",
    })
    entry.options[0] = entry.options[0].model_copy(update={
        "deploymentName": "decision-1-1", "sku": "GlobalStandard", "dataZone": None,
    })
    catalog = load_catalog().model_copy(deep=True)
    catalog.models = [model for model in catalog.models if model.category != "decision"] + [entry]
    path = directory / "apps-decision-catalog.json"
    path.write_text(catalog.model_dump_json(), encoding="utf-8")
    return path
