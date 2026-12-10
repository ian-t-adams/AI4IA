"""Model deployment version-upgrade policy shared by the read-only checks.

The gateway owns and writes every Foundry model deployment with
``versionUpgradeOption = OnceNewDefaultVersionAvailable``. Catalog versions are
therefore creation baselines, not exact pins: a deployment that Azure upgraded
within the same model format and name is current, not drift. AI4IA never writes
the policy itself; ``scripts/postprovision.ps1`` mirrors these rules.
"""
from __future__ import annotations

from typing import Any, Literal

DESIRED_VERSION_UPGRADE_OPTION = "OnceNewDefaultVersionAvailable"
# Azure's default when the property is unset; observed on gateway-written rows
# that predate the policy. It is reportable drift, never an acceptable target.
LEGACY_VERSION_UPGRADE_OPTION = "OnceCurrentVersionExpired"

UpgradePolicyState = Literal["desired", "legacy", "unexpected"]


def upgrade_policy_state(value: Any) -> UpgradePolicyState:
    """Classify an observed deployment policy; missing/null is the legacy default."""
    if value == DESIRED_VERSION_UPGRADE_OPTION:
        return "desired"
    if value is None or value == "" or value == LEGACY_VERSION_UPGRADE_OPTION:
        return "legacy"
    return "unexpected"


def rolling_version_observed(value: Any) -> bool:
    """A rolling deployment needs a concrete observed version, not the catalog's."""
    return isinstance(value, str) and bool(value.strip())
