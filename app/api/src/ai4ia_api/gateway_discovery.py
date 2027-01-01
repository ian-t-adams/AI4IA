"""Annotated discovery of the gateway consumer catalog: evidence, never routing.

The packaged ``gateway_consumer_catalog.json`` is a reduced copy of the
gateway-owned consumer catalog. Every model in it, and every app catalog model
the gateway does not issue, receives a discovery annotation so nothing is
silently dropped. Discovery never grants execution: only the projected
``ModelCatalog.models`` (the explicit apps-lane allowlist) is callable, and that
seam is unchanged.

A model is ``callable`` only for the explicit intersection of: the gateway's
ai4ia ``enabledOperations``; an operation the released app actually uses for
the model's catalog category (``thin_gateway_operation``) and that the packaged
apps-lane manifest maps; and no app release hold. A model-name grant alone is
never enough. The Claude bridge is issued separately by model and placement,
not through the consumer snapshot's model-name API.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from .catalog import ModelCatalog, ModelEntry
    from .thin_gateway_contract import ThinGatewayManifest

_DATA = Path(__file__).parent / "data" / "gateway_consumer_catalog.json"

# App release holds, keyed by issued model name. These stay non-callable even
# when the gateway enables an operation; lifting one belongs to its own PR.
RELEASE_HOLDS: dict[str, tuple[str, ...]] = {}

# Issued models whose gateway enablement is not runtime qualification.
RUNTIME_UNQUALIFIED: dict[str, str] = {
    "mistral-large-3": "Unresolved AI4IA-origin backend 429 then 400; not runtime-qualified.",
    "mistral-ocr-4-0": "candidate-not-qualified; app-origin OCR acceptance remains unproven.",
    "mistral-document-ai-2512": "candidate-not-qualified; app-origin OCR acceptance remains unproven.",
    "whisper": "candidate-not-qualified; app-origin transcription acceptance remains unproven.",
    "gpt-4o-mini-tts": "candidate-not-qualified; app-origin speech acceptance remains unproven.",
    "flux-2-pro": "candidate-not-qualified; app-origin image generation acceptance remains unproven.",
    "flux-2-flex": "candidate-not-qualified; app-origin image generation acceptance remains unproven.",
    "embed-v-4-0": "candidate-not-qualified; app-origin embedding acceptance remains unproven.",
    "gpt-6-1-terra": "candidate-not-qualified; app-origin chat acceptance remains unproven.",
    "gpt-6-2-sol-dz": "candidate-not-qualified; app-origin chat acceptance remains unproven.",
    "gpt-6-2-astra-dz": "candidate-not-qualified; app-origin chat acceptance remains unproven.",
    "gpt-6-3-astra": "candidate-not-qualified; app-origin chat acceptance remains unproven.",
}

# Routing promises, not fixed models: never a picker default.
NOT_PICKER_DEFAULT = frozenset({"model-router"})

# Issued choices the packaged apps contract marks pending live proof: callable
# only by verified admins, and a release hold for everyone else.
ADMIN_PENDING_HOLD = "admin-pending"
ADMIN_PENDING_NOTE = "pending proof; admin-only until promoted with recorded evidence."

DiscoveryState = Literal[
    "callable", "release-held", "not-granted", "operation-not-enabled",
    "unsupported-operation", "not-integrated", "not-mapped", "not-issued",
]

_REASONS: dict[str, str] = {
    "callable": "Gateway-enabled operation used by the released app.",
    "release-held": "Held by an app release gate; not callable in this release.",
    "not-granted": "The gateway does not grant this model to AI4IA.",
    "operation-not-enabled": "The gateway grants the model name but enables no AI4IA operation.",
    "unsupported-operation": "No gateway-enabled operation is one the released app uses for this model.",
    "not-integrated": "Gateway-enabled, but the app has no verified catalog profile for this model.",
    "not-mapped": "Gateway-enabled, but not in the app's apps-lane allowlist.",
    "not-issued": "The gateway issues no AI4IA name or operation for this model.",
}


class DiscoveryOperation(BaseModel):
    operation: str
    granted: bool
    enabled: bool
    appSupported: bool
    callable: bool


class GatewayDiscoveryEntry(BaseModel):
    id: str
    displayName: str
    category: str | None = None
    modelVersion: str | None = None
    state: DiscoveryState
    callable: bool
    reason: str
    gatewayAvailability: Literal[
        "enabled", "operation-not-enabled", "not-granted", "not-issued",
    ]
    modelNameGranted: bool
    operations: list[DiscoveryOperation] = Field(default_factory=list)
    configuredButUnavailableOperations: list[str] = Field(default_factory=list)
    releaseHolds: list[str] = Field(default_factory=list)
    runtimeQualified: bool | None = None
    runtimeNote: str | None = None
    pickerDefault: bool = True
    # Issued but admin-only until promoted with recorded live proof.
    adminPending: bool = False
    # Only for discovery-only entries whose provider metadata matched the
    # snapshot version; existing catalog profiles keep their own metadata.
    providerCapabilities: dict[str, Any] | None = None


@lru_cache(maxsize=1)
def load_gateway_consumer_catalog() -> dict[str, Any]:
    value = json.loads(_DATA.read_text(encoding="utf-8"))
    names = [model["name"] for model in value["models"]]
    if len(names) != len(set(names)):
        raise RuntimeError("Gateway consumer catalog has duplicate issued names.")
    return value


def _operation_path(operation: str) -> str:
    return "/" + operation


def build_discovery(
    catalog: ModelCatalog, projected: ModelCatalog, manifest: ThinGatewayManifest,
    snapshot: dict[str, Any] | None = None,
) -> list[GatewayDiscoveryEntry]:
    """Annotate every snapshot model and every unissued catalog model."""
    from .thin_gateway_contract import CLAUDE_MESSAGES_PATH, thin_gateway_operation

    snapshot = snapshot if snapshot is not None else load_gateway_consumer_catalog()
    issued_to_id = {name: model_id for model_id, name in manifest.models.items()}
    by_lower = {entry.id.lower(): entry for entry in catalog.models}
    bridge_models = {binding.model for binding in manifest.claude_messages}
    pending_ids = admin_pending_ids(projected)
    discovered: list[GatewayDiscoveryEntry] = []
    for entry in catalog.models:
        if entry.api != "anthropic" or entry.id not in bridge_models:
            continue
        admitted = projected.get(entry.id) is not None
        state: DiscoveryState = "callable" if admitted else "release-held"
        pending = entry.id in pending_ids
        discovered.append(GatewayDiscoveryEntry(
            id=entry.id, displayName=entry.displayName, category=entry.category,
            state=state, callable=admitted, reason=_REASONS[state],
            gatewayAvailability="enabled", modelNameGranted=True,
            operations=[DiscoveryOperation(
                operation=CLAUDE_MESSAGES_PATH.lstrip("/"), granted=True,
                enabled=True, appSupported=True, callable=admitted,
            )],
            runtimeQualified=False if pending else None,
            runtimeNote=ADMIN_PENDING_NOTE if pending else None,
            adminPending=pending,
        ))
    seen = {item.id for item in discovered}
    for model in snapshot["models"]:
        name, grant = model["name"], model["ai4ia"]
        model_id = issued_to_id.get(name)
        entry: ModelEntry | None = (
            catalog.get(model_id) if model_id is not None
            else by_lower.get(model["displayModel"].lower())
        )
        display_id = entry.id if entry is not None else model["displayModel"]
        if display_id in seen and display_id in bridge_models:
            continue
        seen.add(display_id)
        enabled = set(grant["enabledOperations"])
        app_path = thin_gateway_operation(entry) if entry is not None else None
        mapped_ops = (
            manifest.model_operations.get(display_id, frozenset())
            if manifest.model_operations is not None and display_id in manifest.models
            else frozenset({app_path}) if display_id in manifest.models and app_path else frozenset()
        )
        holds = list(RELEASE_HOLDS.get(name, ()))
        in_projection = projected.get(display_id) is not None
        operations = []
        for op in sorted(enabled | set(grant["configuredButUnavailableOperations"]) | (
            {app_path.lstrip("/")} if app_path else set()
        )):
            supported = app_path == _operation_path(op)
            operations.append(DiscoveryOperation(
                operation=op, granted=grant["modelNameGranted"], enabled=op in enabled,
                appSupported=supported,
                callable=(
                    supported and op in enabled and grant["modelNameGranted"] and not holds and in_projection
                    and manifest.models.get(display_id) == name
                    and _operation_path(op) in mapped_ops
                ),
            ))
        is_callable = any(op.callable for op in operations)
        if is_callable:
            state: DiscoveryState = "callable"
        elif holds:
            state = "release-held"
        elif grant["availability"] == "not-granted":
            state = "not-granted"
        elif not enabled:
            state = "operation-not-enabled"
        elif entry is None:
            state = "not-integrated"
        elif not any(op.appSupported and op.enabled for op in operations):
            state = "unsupported-operation"
        else:
            state = "not-mapped"
        runtime_note = RUNTIME_UNQUALIFIED.get(name)
        if entry is not None and entry.transcriptionGatewayPlacement is not None and is_callable:
            runtime_note = "candidate-not-qualified; app-origin transcription acceptance remains unproven."
        if display_id in pending_ids:
            runtime_note = f"{runtime_note} {ADMIN_PENDING_NOTE}" if runtime_note else ADMIN_PENDING_NOTE
        discovered.append(GatewayDiscoveryEntry(
            id=display_id,
            displayName=entry.displayName if entry is not None else model["displayModel"],
            category=entry.category if entry is not None else None,
            modelVersion=model["modelVersion"],
            state=state, callable=is_callable, reason=_REASONS[state],
            gatewayAvailability=grant["availability"],
            modelNameGranted=grant["modelNameGranted"],
            operations=operations,
            configuredButUnavailableOperations=list(grant["configuredButUnavailableOperations"]),
            releaseHolds=holds,
            runtimeQualified=False if runtime_note else None,
            runtimeNote=runtime_note,
            pickerDefault=name not in NOT_PICKER_DEFAULT,
            adminPending=display_id in pending_ids,
            providerCapabilities=(
                model["providerCapabilities"]
                if entry is None and model["capabilitiesVersionMatched"] else None
            ),
        ))
    for entry in catalog.models:
        if entry.id in seen:
            continue
        discovered.append(GatewayDiscoveryEntry(
            id=entry.id, displayName=entry.displayName, category=entry.category,
            modelVersion=entry.options[0].modelVersion if entry.options else None,
            state="not-issued", callable=False, reason=_REASONS["not-issued"],
            gatewayAvailability="not-issued", modelNameGranted=False,
        ))
    return discovered

def admin_pending_ids(catalog: ModelCatalog) -> frozenset[str]:
    """Catalog ids with any admin-pending option, whoever is asking."""
    return frozenset(
        entry.id for entry in catalog.models if any(option.adminPending for option in entry.options)
    )


def discovery_for_caller(
    catalog: ModelCatalog, listed: set[str],
) -> list[GatewayDiscoveryEntry] | None:
    """This caller's view: never a callable model the caller cannot reach.

    An admin-pending model this caller was not admitted to is a release hold,
    not callable; any other callable model this caller's policy/residency
    removed is omitted.
    """
    discovery = catalog.gatewayDiscovery
    if discovery is None:
        return None
    pending = admin_pending_ids(catalog)
    view = []
    for item in discovery:
        if not item.callable or item.id in listed:
            view.append(item)
        elif item.id in pending:
            view.append(item.model_copy(update={
                "state": "release-held", "callable": False, "reason": _REASONS["release-held"],
                "releaseHolds": [*item.releaseHolds, ADMIN_PENDING_HOLD],
                "operations": [op.model_copy(update={"callable": False}) for op in item.operations],
            }))
    return view
