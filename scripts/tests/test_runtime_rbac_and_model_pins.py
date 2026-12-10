"""Least-privilege runtime RBAC and explicit model-version posture."""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


class RuntimeRbacTests(unittest.TestCase):
    def test_key_vault_reader_list_excludes_runtime_identities(self) -> None:
        module = (REPO / "infra" / "modules" / "keyvault.bicep").read_text(encoding="utf-8")
        main = (REPO / "infra" / "main.bicep").read_text(encoding="utf-8")
        self.assertNotIn("readerPrincipalIds", module)
        self.assertIn("keyVaultReaderPrincipalIds array", module)
        self.assertRegex(main, r"keyVaultReaderPrincipalIds:\s*\[\]")
        self.assertNotIn("proxyIdentity", main)
        # The public web identity must not be threaded into the vault data plane.
        keyvault_call = re.search(
            r"module keyvault .*?\n\}", main, re.S
        )
        self.assertIsNotNone(keyvault_call)
        assert keyvault_call is not None
        self.assertNotIn("webIdentity.principalId", keyvault_call.group(0))


class ModelVersionPinTests(unittest.TestCase):
    def test_tts_ga_repin_preserves_region_sku_and_capacities(self) -> None:
        models = json.loads((REPO / "infra" / "models.json").read_text(encoding="utf-8"))
        tts = next(model for model in models["catalog"] if model["name"] == "gpt-4o-mini-tts")
        self.assertEqual(tts["deployments"], [{
            "region": "eastus2",
            "sku": "GlobalStandard",
            "capacity": 10,
            "version": "2025-12-15",
            "maxCapacity": 600,
            "maxCapacityPool": "global",
        }])

    def test_deployments_roll_to_new_defaults_and_ai4ia_never_writes_them(self) -> None:
        module = (REPO / "infra" / "modules" / "models.bicep").read_text(encoding="utf-8")
        main = (REPO / "infra" / "main.bicep").read_text(encoding="utf-8")
        # The catalog version is the creation baseline recorded as evidence.
        self.assertIn("version: d.version", main)
        self.assertIn("versionUpgradeOption: 'OnceNewDefaultVersionAvailable'", main)
        for retired in ("NoAutoUpgrade", "OnceCurrentVersionExpired"):
            self.assertNotIn(f"versionUpgradeOption: '{retired}'", main)
        # The gateway is the sole writer: AI4IA only references existing deployments.
        self.assertIn(
            "'Microsoft.CognitiveServices/accounts/deployments@2025-10-01-preview' existing =",
            module,
        )
        self.assertNotIn("properties:", module)
        self.assertNotIn("versionUpgradeOption", module)


if __name__ == "__main__":
    unittest.main()
