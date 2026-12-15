"""Mutation controls for the offline one-writer boundary."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from scripts._infra_ownership import inspect, inspect_operations

ROOT = Path(__file__).resolve().parents[2]
POLICY = json.loads((ROOT / "infra" / "resource-ownership.json").read_text(encoding="utf-8"))


class InfraOwnershipTests(unittest.TestCase):
    def check(self, text: str, path: str = "infra/modules/example.bicep") -> list[str]:
        return inspect({path: text}, POLICY)[1]

    def test_real_inventory_and_no_gateway_writes(self) -> None:
        sources = {
            path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8")
            for path in (ROOT / "infra").rglob("*.bicep")
        }
        rows, errors = inspect(sources, POLICY)
        self.assertEqual(errors, [])
        self.assertGreater(len(rows), 50)
        self.assertEqual(rows, POLICY["declarations"])

    def test_reintroduced_gateway_resources_fail_with_existing_control(self) -> None:
        for resource_type in (
            "Microsoft.ApiManagement/service",
            "Microsoft.ApiManagement/service/apis/policies",
            "Microsoft.CognitiveServices/accounts",
            "Microsoft.CognitiveServices/accounts/deployments",
            "Microsoft.CognitiveServices/accounts/projects",
        ):
            with self.subTest(resource_type=resource_type):
                text = f"resource target '{resource_type}@2024-01-01' existing = {{ name: 'target' }}"
                self.assertEqual(self.check(text), [])
                self.assertTrue(self.check(text.replace(" existing", "")))

    def test_extension_scope_and_alias_mutations(self) -> None:
        for scope in ("account", "alias"):
            text = f"""
resource account 'Microsoft.CognitiveServices/accounts@2024-01-01' existing = {{ name: 'account' }}
var alias = account
resource grant 'Microsoft.Authorization/roleAssignments@2022-04-01' existing = {{
  name: 'grant'
  scope: {scope}
}}
"""
            with self.subTest(scope=scope):
                self.assertEqual(self.check(text), [])
                self.assertTrue(self.check(text.replace("roleAssignments@2022-04-01' existing", "roleAssignments@2022-04-01'")))
                self.assertEqual(self.check(text.replace("Microsoft.CognitiveServices/accounts", "Microsoft.Storage/storageAccounts").replace("roleAssignments@2022-04-01' existing", "roleAssignments@2022-04-01'")), [])

    def test_computed_gateway_scope_role_definition_and_proxy(self) -> None:
        cases = [
            "resource grant 'Microsoft.Authorization/roleAssignments@2022-04-01' = { name: 'grant' scope: resourceId('Microsoft.CognitiveServices/accounts', 'account') }",
            "resource role 'Microsoft.Authorization/roleDefinitions@2022-04-01' = { name: 'role' properties: { permissions: [{ dataActions: ['Microsoft.CognitiveServices/accounts/AIServices/*'] }] } }",
            "resource proxy 'Microsoft.App/containerApps@2024-01-01' = { name: 'ca-proxy-${environmentName}' }",
        ]
        for text in cases:
            with self.subTest(text=text):
                self.assertTrue(self.check(text))
                self.assertEqual(self.check(text.replace("' = ", "' existing = ")), [])

    def test_comments_do_not_create_resources_and_new_types_refuse(self) -> None:
        self.assertEqual(self.check("// resource bad 'Microsoft.CognitiveServices/accounts@2024-01-01' = {}\n/* resource bad 'Microsoft.ApiManagement/service@2024-01-01' = {} */"), [])
        self.assertTrue(self.check("resource unknown 'Microsoft.Unknown/widgets@2024-01-01' = { name: 'x' }"))

    def test_opaque_or_external_modules_cannot_hide_gateway_writes(self) -> None:
        self.assertTrue(self.check("module hidden 'gateway.json' = { name: 'hidden' }"))
        self.assertTrue(self.check("module hidden 'br:example.azurecr.io/gateway:v1' = { name: 'hidden' }"))
        self.assertTrue(self.check("resource hidden 'Microsoft.Resources/deployments@2024-01-01' = { name: 'hidden' }"))

    def test_gateway_supporting_module_cannot_write_app_typed_resource(self) -> None:
        text = "resource proxy 'Microsoft.App/containerApps@2024-01-01' existing = { name: 'old-name' }"
        self.assertEqual(self.check(text, "infra/modules/gateway.bicep"), [])
        self.assertTrue(self.check(text.replace(" existing", ""), "infra/modules/gateway.bicep"))

    def test_unlisted_and_changed_operational_writer_fail(self) -> None:
        import hashlib

        text = "az apim api create --name retained\n"
        policy = {
            "operationalSourceInventory": [{"file": "scripts/retained.ps1", "sha256": hashlib.sha256(text.encode()).hexdigest()}],
            "pendingGatewayAdoptionWriters": [{
                "name": "retained", "file": "scripts/retained.ps1",
                "marker": "az apim api create", "status": "pending gateway adoption",
            }],
        }
        sources = {"scripts/retained.ps1": text}
        self.assertEqual(inspect_operations(sources, policy)[1], [])
        retired_policy = {**policy, "pendingGatewayAdoptionWriters": []}
        self.assertEqual(inspect_operations(sources, retired_policy)[1], [])
        self.assertTrue(inspect_operations({"scripts/retained.ps1": text + "az apim delete\n"}, retired_policy)[1])
        self.assertTrue(inspect_operations({**sources, "scripts/new.ps1": text}, policy)[1])
        self.assertTrue(inspect_operations({"scripts/retained.ps1": text + "az apim delete\n"}, policy)[1])
        self.assertTrue(inspect_operations({}, policy)[1])

    def test_gateway_owned_operation_marker_fails_even_when_pinned(self) -> None:
        import hashlib

        text = "az cognitiveservices account purge --name x\n"
        policy = {
            "operationalSourceInventory": [{"file": "scripts/p.ps1", "sha256": hashlib.sha256(text.encode()).hexdigest()}],
            "pendingGatewayAdoptionWriters": [],
            "gatewayOwnedOperations": [{"name": "purge", "forbiddenMarkers": ["cognitiveservices account purge"]}],
        }
        errors = inspect_operations({"scripts/p.ps1": text}, policy)[1]
        self.assertTrue(any("gateway-owned operation" in error for error in errors))
        self.assertEqual(inspect_operations({"scripts/p.ps1": text}, {**policy, "gatewayOwnedOperations": []})[1], [])

    def test_exact_app_child_write_keeps_gateway_parent_read_only(self) -> None:
        source = """
resource apim 'Microsoft.ApiManagement/service@2024-01-01' existing = {
  name: 'parent'
}
resource toolApi 'Microsoft.ApiManagement/service/apis@2024-01-01' = {
  name: 'owned-mcp'
  parent: apim
}
"""
        child = {
            "file": "infra/modules/example.bicep", "symbol": "toolApi",
            "type": "Microsoft.ApiManagement/service/apis", "scope": "apim",
            "nameExpression": "'owned-mcp'", "writerKey": "owned-mcp",
            "writeAllowed": True,
        }
        policy = {**POLICY, "appOwnedChildren": [child]}
        self.assertEqual(inspect({child["file"]: source}, policy)[1], [])
        self.assertTrue(inspect({child["file"]: source.replace("service@2024-01-01' existing", "service@2024-01-01'")}, policy)[1])
        self.assertTrue(inspect({child["file"]: source.replace("'owned-mcp'", "'other-model-api'")}, policy)[1])
        self.assertTrue(inspect({"infra/modules/unlisted.bicep": source}, policy)[1])
        reference_only = {**policy, "appOwnedChildren": [{**child, "writeAllowed": False}]}
        self.assertTrue(inspect({child["file"]: source}, reference_only)[1])
        self.assertEqual(inspect({child["file"]: source.replace("apis@2024-01-01' =", "apis@2024-01-01' existing =")}, reference_only)[1], [])

    def test_second_writer_for_same_app_child_fails_but_reference_passes(self) -> None:
        source = """
resource apim 'Microsoft.ApiManagement/service@2024-01-01' existing = {
  name: 'parent'
}
resource toolApi 'Microsoft.ApiManagement/service/apis@2024-01-01' = {
  name: 'owned-mcp'
  parent: apim
}
"""
        children = [
            {"file": path, "symbol": "toolApi", "type": "Microsoft.ApiManagement/service/apis",
             "scope": "apim", "nameExpression": "'owned-mcp'", "writerKey": "owned-mcp",
             "writeAllowed": True}
            for path in ("infra/modules/first.bicep", "infra/modules/second.bicep")
        ]
        policy = {**POLICY, "appOwnedChildren": children}
        sources = {child["file"]: source for child in children}
        self.assertTrue(any("duplicate app child writer" in error for error in inspect(sources, policy)[1]))
        sources[children[1]["file"]] = source.replace("apis@2024-01-01' =", "apis@2024-01-01' existing =")
        self.assertEqual(inspect(sources, policy)[1], [])

    def test_nested_subscription_scope_cannot_replace_the_resource_parent(self) -> None:
        source = """
resource apim 'Microsoft.ApiManagement/service@2024-01-01' existing = {
  name: 'parent'
}
resource otherApim 'Microsoft.ApiManagement/service@2024-01-01' existing = {
  name: 'other'
}
resource subscription 'Microsoft.ApiManagement/service/subscriptions@2024-01-01' = {
  properties: {
    scope: '/products/owned-mcp'
    displayName: 'Owned MCP'
  }
  name: 'owned-mcp'
  parent: apim
}
"""
        child = {
            "file": "infra/modules/example.bicep", "symbol": "subscription",
            "type": "Microsoft.ApiManagement/service/subscriptions", "scope": "apim",
            "nameExpression": "'owned-mcp'", "writerKey": "owned-mcp-subscription",
            "writeAllowed": True,
        }
        policy = {**POLICY, "appOwnedChildren": [child]}
        self.assertEqual(inspect({child["file"]: source}, policy)[1], [])
        self.assertTrue(inspect({child["file"]: source.replace("parent: apim", "parent: otherApim")}, policy)[1])


if __name__ == "__main__":
    unittest.main()
