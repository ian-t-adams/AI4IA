"""RAI reference compatibility after gateway ownership adoption.

The gateway owns policy configuration and model deployment writes. These source
controls preserve the legacy policy identity and inputs, not live safety proof.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
FOUNDRY = REPO / "infra" / "modules" / "foundry.bicep"
MODELS = REPO / "infra" / "modules" / "models.bicep"
MAIN = REPO / "infra" / "main.bicep"


class AnnotateOnlyRaiPolicyTests(unittest.TestCase):
    def test_policy_is_a_name_only_existing_reference(self):
        text = FOUNDRY.read_text(encoding="utf-8")
        match = re.search(
            r"resource annotateOnlyRaiPolicy "
            r"'Microsoft.CognitiveServices/accounts/raiPolicies@2024-10-01' "
            r"existing = \{(.*?)\n\}",
            text,
            re.DOTALL,
        )
        self.assertIsNotNone(match)
        self.assertEqual(
            match[1].split(),
            ["parent:", "account", "name:", "'ai4ia-annotate-only'"],
        )
        self.assertNotIn("contentFilters:", text)
        self.assertNotIn("basePolicyName:", text)


class RaiPolicyIsAppliedToEveryDeploymentTests(unittest.TestCase):
    def test_model_deployments_are_name_only_references(self):
        text = MODELS.read_text(encoding="utf-8")
        match = re.search(
            r"resource modelDeployments "
            r"'Microsoft.CognitiveServices/accounts/deployments@2025-10-01-preview' "
            r"existing = \[for d in deployments: \{(.*?)\n\}\]",
            text,
            re.DOTALL,
        )
        self.assertIsNotNone(match)
        self.assertEqual(
            match[1].split(),
            ["parent:", "account", "name:", "d.deploymentName"],
        )
        self.assertIn("param raiPolicyName string = ''", text)
        self.assertIn(
            "output deploymentNames array = [for (d, i) in deployments: d.deploymentName]",
            text,
        )

    def test_foundry_exports_the_policy_name(self):
        self.assertIn(
            "output raiPolicyName string = annotateOnlyRaiPolicy.name",
            FOUNDRY.read_text(encoding="utf-8"),
        )

    def test_main_wires_the_foundry_output_into_the_models_module(self):
        self.assertIn(
            "raiPolicyName: foundry[i].outputs.raiPolicyName",
            MAIN.read_text(encoding="utf-8"),
        )


class AnthropicMarketplaceAttestationTests(unittest.TestCase):
    def test_claude_deployments_use_the_required_preview_api(self):
        self.assertIn(
            "accounts/deployments@2025-10-01-preview",
            MODELS.read_text(encoding="utf-8"),
        )

    def test_provider_data_is_not_written_by_the_reference_module(self):
        text = MODELS.read_text(encoding="utf-8")
        self.assertNotIn("modelProviderData:", text)
        for name in ("claudeOrganizationName", "claudeCountryCode", "claudeIndustry"):
            self.assertIn(f"param {name} string", text)

    def test_main_wires_explicit_attestation_parameters(self):
        text = MAIN.read_text(encoding="utf-8")
        for name in ("claudeOrganizationName", "claudeCountryCode", "claudeIndustry"):
            self.assertIn(f"{name}: {name}", text)


if __name__ == "__main__":
    unittest.main()
