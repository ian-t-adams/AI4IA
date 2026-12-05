"""Compile Bicep and pin warning-free, behavior-preserving ARM output.

The tests invoke the same pinned compiler installed by infra-validate. They inspect
the generated ARM template so source-only edits cannot claim safety while changing
the conditional outputs or endpoint normalization that Azure evaluates.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts._json_transport import TRANSPORTS
from scripts._private_metadata import Expression
from scripts.tests._production_fixture import production_document

ROOT = Path(__file__).resolve().parents[2]
MAIN = ROOT / "infra" / "main.bicep"
MODELS = ROOT / "infra" / "models.json"


def _provisioning_projection(template: dict, expression: str, catalog: list[dict]):
    """Evaluate only the emitted provisioning-filter subset, not the ARM runtime."""
    functions = {
        name.lower(): member
        for row in template["functions"] if row["namespace"] == "__bicep"
        for name, member in row["members"].items()
    }

    def evaluate(node, scope):
        if node[0] == "literal":
            return node[1]
        if node[0] == "get":
            return evaluate(node[1], scope)[evaluate(node[2], scope)]
        if node[0] != "call":
            raise AssertionError(f"Unsupported provisioning node: {node[0]}")
        _, name, args = node
        if name == "if":
            return evaluate(args[1] if evaluate(args[0], scope) else args[2], scope)
        if name == "filter":
            _, function, (binding, body) = args[1]
            assert function == "lambda"
            key = evaluate(binding, scope)
            return [row for row in evaluate(args[0], scope) if evaluate(body, {**scope, key: row})]
        values = [evaluate(arg, scope) for arg in args]
        if name in ("parameters", "lambdavariables"):
            return scope[values[0]]
        if name == "variables":
            assert values[0] in ("catalog", "models")
            return catalog if values[0] == "catalog" else {"catalog": catalog}
        if name.startswith("__bicep_"):
            member = functions[name.removeprefix("__bicep_")]
            bindings = dict(zip((p["name"] for p in member["parameters"]), values, strict=True))
            value = evaluate(Expression(member["output"]["value"][1:-1]).parse(), bindings)
            if member["output"]["type"] == "bool" and type(value) is not bool:
                raise ValueError("Boolean UDF output required")
            return value
        if name in ("true", "false"):
            return name == "true"
        if name == "createarray":
            return values
        if name == "contains":
            container, item = values
            if isinstance(container, dict):
                return item.casefold() in (key.casefold() for key in container)
            return any(type(value) is type(item) and value == item for value in container)
        if name == "tryget":
            return values[0].get(values[1])
        if name == "coalesce":
            return next((value for value in values if value is not None), None)
        if name == "equals":
            return type(values[0]) is type(values[1]) and values[0] == values[1]
        if name == "not":
            return not values[0]
        if name == "and":
            return all(values)
        raise AssertionError(f"Unsupported provisioning function: {name}")

    # The shared parser has no namespaced-call syntax; retain each member name.
    return evaluate(Expression(expression[1:-1].replace("__bicep.", "__bicep_")).parse(), {})


def _compile(main: Path = MAIN) -> subprocess.CompletedProcess[str]:
    bicep = shutil.which("bicep")
    if bicep:
        command = [bicep, "build", str(main), "--stdout"]
    else:
        az = shutil.which("az")
        if not az:
            raise AssertionError(
                "Bicep clean-diagnostics tests require standalone `bicep` or Azure CLI `az`."
            )
        command = [az, "bicep", "build", "--file", str(main), "--stdout"]
    return subprocess.run(
        command,
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        timeout=180,
    )


class BicepCompiledBehaviorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.build = _compile()
        if cls.build.returncode != 0:
            raise AssertionError(
                f"Bicep compilation failed ({cls.build.returncode}):\n{cls.build.stderr}"
            )
        cls.template = json.loads(cls.build.stdout)

    def test_build_has_no_bicep_diagnostics(self) -> None:
        # Azure CLI can print a version-update notice. A compiler diagnostic is a
        # source-positioned Warning/Error and must fail even though `bicep build`
        # normally exits zero for warnings.
        diagnostics = re.findall(
            r"(?im)^.*\(\d+,\d+\)\s*:\s*(?:warning|error)\s+\S+.*$",
            self.build.stderr,
        )
        self.assertEqual(
            diagnostics,
            [],
            "Bicep emitted diagnostics despite a successful exit code:\n"
            + "\n".join(diagnostics),
        )

    def test_location_allowlist_matches_catalog_primary_regions(self) -> None:
        models = json.loads(MODELS.read_text(encoding="utf-8"))
        expected = sorted(
            name
            for name, config in models["regions"].items()
            if config.get("primary") is True
        )
        actual = sorted(self.template["parameters"]["location"]["allowedValues"])
        self.assertEqual(actual, expected)
        self.assertIn("swedencentral", actual)

    def test_web_explicit_probe_list_preserves_backend_health_probes(self) -> None:
        def container(module: str) -> dict:
            resources = self.template["resources"][module]["properties"]["template"]["resources"]
            rows = resources.values() if isinstance(resources, dict) else resources
            apps = [row for row in rows if row["type"] == "Microsoft.App/containerApps" and not row.get("existing")]
            self.assertEqual(len(apps), 1)
            containers = apps[0]["properties"]["template"]["containers"]
            self.assertEqual(len(containers), 1)
            return containers[0]

        web = container("web")
        self.assertIn("probes", web)
        self.assertEqual(web["probes"], [])
        for module, expected in (
            ("api", {"Liveness": "/health/live", "Readiness": "/health/ready"}),
            ("gateway", {"Startup": "/startup", "Liveness": "/liveness", "Readiness": "/readiness"}),
        ):
            with self.subTest(module=module):
                probes = container(module)["probes"]
                self.assertEqual(len(probes), len(expected))
                self.assertEqual(
                    {probe["type"]: probe["httpGet"]["path"] for probe in probes}, expected,
                )
                self.assertTrue(all(probe["httpGet"]["port"] == 8080 for probe in probes))

    def test_capacity_profile_defaults_and_real_module_selection(self) -> None:
        parameter = self.template["parameters"]["modelCapacityProfile"]
        self.assertEqual(parameter["defaultValue"], "baseline")
        self.assertEqual(parameter["allowedValues"], ["baseline", "production", "maximum"])
        inputs = [
            row["input"] for row in self.template["variables"]["copy"]
            if row["name"] == "modelDeploymentsByRegion"
        ]
        self.assertEqual(len(inputs), 1)
        self.assertIn("__bicep.selectedCapacity", inputs[0])
        self.assertIn("parameters('modelCapacityProfile')", inputs[0])
        model_module = self.template["resources"]["modelDeployments"]["properties"]
        self.assertEqual(
            model_module["parameters"]["deployments"]["value"],
            "[variables('modelDeploymentsByRegion')[copyIndex()]]",
        )
        resources = model_module["template"]["resources"]
        deployment = next(r for r in resources if r["type"] == "Microsoft.CognitiveServices/accounts/deployments")
        self.assertIn("capacity", deployment["sku"]["capacity"])

    def test_claude_entitlement_defaults_off(self) -> None:
        self.assertFalse(self.template["parameters"]["claudeEnabled"]["defaultValue"])
        self.assertFalse(self.template["parameters"]["claudeExternalEnabled"]["defaultValue"])
        self.assertEqual(self.template["parameters"]["claudeBindingJsonBase64"]["defaultValue"], "")
        self.assertIn("deployableCatalog", self.template["variables"])
        self.assertIn(
            "__bicep.deploymentTarget",
            json.dumps(self.template["variables"]["deployableCatalog"]),
        )
        self.assertIn("not(equals(lambdaVariables('model').format, 'Anthropic'))", self.template["variables"]["deployableCatalog"])

    def test_model_provisioning_opt_out_filters_both_deployment_entrypoints(self) -> None:
        main_filter = json.dumps(self.template["variables"]["deployableCatalog"])
        self.assertIn("__bicep.deploymentProvisioningEnabled", main_filter)

        result = _compile(ROOT / "infra" / "claude-target.bicep")
        self.assertEqual(result.returncode, 0, result.stderr)
        target = json.loads(result.stdout)
        external_filter = json.dumps(target["variables"]["external"])
        self.assertIn("__bicep.deploymentProvisioningEnabled", external_filter)
        deployment_rows = json.dumps(target["variables"]["deploymentRows"])
        self.assertIn("variables('external')", deployment_rows)

        resources = target["resources"]
        rows = list(resources.values()) if isinstance(resources, dict) else resources
        account = next(row for row in rows if row["type"] == "Microsoft.CognitiveServices/accounts")
        deployment_module = next(row for row in rows if row["type"] == "Microsoft.Resources/deployments")
        self.assertIn("not(empty(variables('deploymentRows')))", account["condition"])
        self.assertIn("not(empty(variables('deploymentRows')))", deployment_module["condition"])

        expected = (
            "[if(contains(parameters('model'), 'provisioningEnabled'), "
            "tryGet(parameters('model'), 'provisioningEnabled'), true())]"
        )
        for template, variable, deployment_target in (
            (self.template, "deployableCatalog", "source"),
            (target, "external", "external-claude"),
        ):
            functions = next(row["members"] for row in template["functions"] if row["namespace"] == "__bicep")
            self.assertEqual(functions["deploymentProvisioningEnabled"]["output"]["value"], expected)
            cases = [
                ("omitted", {}),
                ("true", {"provisioningEnabled": True}),
                ("false", {"provisioningEnabled": False}),
            ]
            catalog = [
                {
                    "name": label,
                    "format": "Anthropic" if deployment_target == "external-claude" else "OpenAI",
                    "deploymentTarget": deployment_target,
                    **fields,
                }
                for label, fields in cases
            ]
            with self.subTest(entrypoint=variable):
                admitted = _provisioning_projection(template, template["variables"][variable], catalog)
                self.assertEqual([row["name"] for row in admitted], ["omitted", "true"])
                for value in (None, "true", "false", 0, 1, 1.0, [], {}):
                    with self.subTest(value=value), self.assertRaisesRegex(ValueError, "Boolean"):
                        _provisioning_projection(
                            template, template["variables"][variable],
                            [{**catalog[0], "provisioningEnabled": value}],
                        )
                legacy = json.loads(MODELS.read_text(encoding="utf-8"))["catalog"]
                expected_legacy = [
                    row for row in legacy
                    if row.get("deploymentTarget", "source") == deployment_target
                    and (deployment_target != "source" or row["format"] != "Anthropic")
                ]
                self.assertEqual(
                    _provisioning_projection(template, template["variables"][variable], legacy),
                    expected_legacy,
                )

    def test_provisioning_helper_in_offline_bicep_evaluator(self) -> None:
        bicep = shutil.which("bicep")
        if not bicep:
            self.skipTest("Local expression evaluation requires standalone Bicep console.")
        source = (ROOT / "infra" / "model-targets.bicep").read_text(encoding="utf-8")
        declarations = re.findall(r"^func deploymentProvisioningEnabled\(.*$", source, re.MULTILINE)
        self.assertEqual(len(declarations), 1)
        rows = [{}] + [
            {"provisioningEnabled": value}
            for value in (True, False, None, "true", "false", 0, 1, 1.0, [], {})
        ]
        for index, row in enumerate(rows):
            with self.subTest(row=row):
                expression = f"deploymentProvisioningEnabled(json('{json.dumps(row)}'))"
                result = subprocess.run(
                    [bicep, "console"], input=f"{declarations[0]}\n{expression}\n",
                    capture_output=True, text=True, timeout=30, check=False,
                )
                output = result.stdout + result.stderr
                if index < 3:
                    self.assertEqual(result.returncode, 0, output)
                    self.assertEqual(output.split(), ["true" if index < 2 else "false"])
                else:
                    # Console can exit zero on errors: require a typed diagnostic,
                    # never a success-shaped false result.
                    self.assertIn("bool", output.lower())
                    self.assertNotIn(output.strip(), ("true", "false", ""))

    def test_decision_alias_changes_resource_token_not_provider_model(self) -> None:
        inputs = next(row["input"] for row in self.template["variables"]["copy"]
                      if row["name"] == "modelDeploymentsByRegion")
        self.assertIn("__bicep.deploymentNameBase(lambdaVariables('m'))", inputs)
        functions = next(row["members"] for row in self.template["functions"] if row["namespace"] == "__bicep")
        self.assertEqual(
            functions["deploymentNameBase"]["output"]["value"],
            "[coalesce(tryGet(parameters('model'), 'deploymentNameBase'), parameters('model').name)]",
        )
        self.assertIn("'modelName', lambdaVariables('m').name", inputs)
        module = self.template["resources"]["modelDeployments"]["properties"]["template"]
        row = next(r for r in module["resources"] if r["type"] == "Microsoft.CognitiveServices/accounts/deployments")
        self.assertIn(".deploymentName", row["name"])
        self.assertIn("'name', parameters('deployments')[copyIndex()].modelName", row["properties"])
        source = json.loads(MODELS.read_text(encoding="utf-8"))
        decision = next(row for row in source["catalog"] if row["name"] == "Microsoft-Decision-1")
        self.assertEqual(decision["deploymentNameBase"], "decision-1")
        self.assertEqual(decision["deployments"], [
            {"region": "eastus2", "sku": "DataZoneStandard", "capacity": 5, "version": "1"},
        ])

    def test_router_subset_reaches_deployment_properties_not_only_catalog_labels(self) -> None:
        inputs = next(row["input"] for row in self.template["variables"]["copy"]
                      if row["name"] == "modelDeploymentsByRegion")
        self.assertIn("__bicep.deploymentRouting", inputs)
        module = self.template["resources"]["modelDeployments"]["properties"]["template"]
        row = next(resource for resource in module["resources"]
                   if resource["type"] == "Microsoft.CognitiveServices/accounts/deployments")
        self.assertIn("'routing'", row["properties"])
        self.assertIn(".routing", row["properties"])
        actual = json.loads(MODELS.read_text(encoding="utf-8"))
        router = next(model for model in actual["catalog"] if model["name"] == "model-router")
        self.assertEqual(len(router["routing"]["models"]), 3)

    def test_upstream_claude_key_stays_only_in_the_gateway_and_defaults_off(self) -> None:
        params = self.template["parameters"]
        self.assertFalse(params["claudeGatewayEnabled"]["defaultValue"])
        self.assertEqual(params["claudeGatewayApiKey"]["type"], "securestring")
        gateway = self.template["resources"]["gateway"]["properties"]
        api = self.template["resources"]["api"]["properties"]
        self.assertNotIn("claudeGatewayApiKey", api["parameters"])
        self.assertNotIn("claudeGatewayUrl", api["parameters"])
        self.assertEqual(gateway["parameters"]["claudeGatewayApiKey"]["value"], "[parameters('claudeGatewayApiKey')]")
        resources = gateway["template"]["resources"]
        rows = resources.values() if isinstance(resources, dict) else resources
        key = next(row for row in rows if row["type"] == "Microsoft.ApiManagement/service/namedValues"
                   and row["properties"].get("displayName") == "claude-gateway-key")
        self.assertNotIn("condition", key)
        self.assertEqual(
            key["properties"]["value"],
            "[if(parameters('claudeGatewayEnabled'), parameters('claudeGatewayApiKey'), 'disabled')]",
        )
        self.assertIs(key["properties"]["secret"], True)
        self.assertNotIn("claudeGatewayApiKey", json.dumps(self.template["outputs"]))

    def test_json_transports_decode_into_the_values_consumers_received_before(self) -> None:
        """azd substitutes parameter values unescaped, so JSON arrives as base64.

        main.bicep decodes each transport once. The API environment value and
        the parsed Claude binding keep the expressions
        they had when these were raw string parameters, and empty stays empty.
        """
        parameters, variables = self.template["parameters"], self.template["variables"]
        for transport in TRANSPORTS:
            with self.subTest(parameter=transport.transport_parameter):
                spec = parameters[transport.transport_parameter]
                self.assertEqual(spec["type"], "securestring" if transport.secret else "string")
                self.assertEqual(spec["defaultValue"], "")
                self.assertEqual(spec.get("maxLength"), transport.transport_max_length)
                self.assertNotIn(transport.parameter, parameters)
        decoded = "[if(empty(parameters('{0}')), '', base64ToString(parameters('{0}')))]"

        self.assertEqual(variables["groupPolicyJson"], decoded.format("groupPolicyJsonBase64"))
        api = self.template["resources"]["api"]["properties"]
        self.assertEqual(api["parameters"]["groupPolicyJson"], {"value": "[variables('groupPolicyJson')]"})
        self.assertEqual(api["template"]["parameters"]["groupPolicyJson"]["maxLength"], 65536)
        self.assertIn(
            {"name": "AI4IA_GROUP_POLICY_JSON", "value": "[parameters('groupPolicyJson')]"},
            api["template"]["variables"]["groupPolicyEnv"],
        )

        self.assertEqual(variables["claudeBindingJson"], decoded.format("claudeBindingJsonBase64"))
        self.assertEqual(
            variables["claudeBinding"],
            "[if(parameters('claudeExternalEnabled'), json(variables('claudeBindingJson')), createObject())]",
        )

    def test_retired_planes_have_no_parameters_modules_or_runtime_activation(self) -> None:
        for name in (
            "vnetIsolationEnabled", "dataTierPrivate", "proxyProfilesEnabled",
            "proxyProfileProjectionJsonBase64", "proxyEventHubTelemetryEnabled",
            "proxyAsyncEnabled", "companionAppEnabled", "companionAppImage",
        ):
            self.assertNotIn(name, self.template["parameters"])
        for name in ("network", "privateEndpoints", "proxyasync", "eventhubs", "companion"):
            self.assertNotIn(name, self.template["resources"])
        gateway = self.template["resources"]["gateway"]["properties"]["template"]
        env = {row["name"]: row for row in gateway["variables"]["staticEnv"]}
        for name, value in (
            ("UseProfiles", "false"), ("AsyncModeEnabled", "false"), ("EVENT_LOGGERS", "none"),
            ("ValidateAuthConfig", "enabled=true;mode=key;header=S7P-KEY"),
        ):
            self.assertEqual(env[name]["value"], value)
        self.assertEqual(env["ValidateAuthKey1"]["secretRef"], "api-proxy-inbound-key")
        container = gateway["resources"]["proxyApp"]["properties"]["template"]
        self.assertEqual(container["volumes"], [])
        self.assertEqual(container["containers"][0]["volumeMounts"], [])
        for retired in ("profile-projection", "AsyncBlobStorageConfig", "AsyncSBConfig", "EVENTHUB_NAMESPACE"):
            self.assertNotIn(retired, json.dumps(gateway))

    def test_public_identity_gated_resources_keep_their_names_and_auth_posture(self) -> None:
        def resources(module: str) -> list[dict]:
            rows = self.template["resources"][module]["properties"]["template"]["resources"]
            return list(rows.values()) if isinstance(rows, dict) else rows

        data = [
            row for row in resources("data")
            if row["type"] in ("Microsoft.DocumentDB/databaseAccounts", "Microsoft.Storage/storageAccounts")
        ]
        self.assertEqual(len(data), 3)
        for row in data:
            self.assertEqual(
                row["properties"]["publicNetworkAccess"],
                "Disabled" if row["type"] == "Microsoft.DocumentDB/databaseAccounts" else "Enabled",
            )
            key = "disableLocalAuth" if row["type"] == "Microsoft.DocumentDB/databaseAccounts" else "allowSharedKeyAccess"
            self.assertIs(row["properties"][key], key == "disableLocalAuth")
        vault = next(row for row in resources("keyvault") if row["type"] == "Microsoft.KeyVault/vaults")
        self.assertEqual(vault["properties"]["publicNetworkAccess"], "Enabled")
        self.assertIs(vault["properties"]["enableRbacAuthorization"], True)
        platform = self.template["resources"]["platform"]["properties"]["template"]
        self.assertNotIn("infrastructureSubnetId", platform["parameters"])
        self.assertEqual(
            platform["variables"]["containerEnvName"],
            "[format('cae-{0}-{1}', parameters('workload'), parameters('environmentName'))]",
        )
        managed = next(row for row in resources("platform") if row["type"] == "Microsoft.App/managedEnvironments")
        self.assertNotIn("vnetConfiguration", managed["properties"])

    def test_private_recovery_is_api_only_and_preserves_phase_and_image_boundaries(self) -> None:
        root = self.template
        self.assertEqual(root["parameters"]["apiNetworkPhase"]["defaultValue"], "legacy")
        self.assertEqual(root["parameters"]["apiNetworkPhase"]["allowedValues"],
                         ["legacy", "candidate", "activate", "private"])
        network = root["resources"]["apiPrivateNetwork"]
        self.assertEqual(network["condition"], "[not(equals(parameters('apiNetworkPhase'), 'legacy'))]")
        rows = network["properties"]["template"]["resources"]
        resources = dict(zip(
            ("apiNsg", "cosmosNsg", "vnet", "zone", "link", "endpoint", "zoneGroup", "environment"), rows, strict=True,
        ))
        self.assertEqual(
            {row["type"] for row in resources.values()},
            {"Microsoft.Network/virtualNetworks", "Microsoft.Network/privateDnsZones",
             "Microsoft.Network/privateDnsZones/virtualNetworkLinks", "Microsoft.Network/privateEndpoints",
             "Microsoft.Network/privateEndpoints/privateDnsZoneGroups", "Microsoft.App/managedEnvironments",
             "Microsoft.Network/networkSecurityGroups"},
        )
        for name, subnet in (("apiNsg", "api"), ("cosmosNsg", "cosmos")):
            nsg = resources[name]
            self.assertEqual(nsg["name"], f"[format('vnet-{{0}}-{subnet}-nsg-{{1}}', variables('name'), parameters('location'))]")
            self.assertEqual(nsg["location"], "[parameters('location')]")
            self.assertEqual(nsg["tags"], "[parameters('tags')]")
            self.assertEqual(nsg["properties"], {"securityRules": []})
        subnets = resources["vnet"]["properties"]["subnets"]
        self.assertEqual(len(subnets), 2)
        for subnet, name in zip(subnets, ("api", "cosmos"), strict=True):
            self.assertEqual(subnet["name"], name)
            self.assertEqual(subnet["properties"]["networkSecurityGroup"], {
               "id": "[resourceId('Microsoft.Network/networkSecurityGroups', "
                     f"format('vnet-{{0}}-{name}-nsg-{{1}}', variables('name'), parameters('location')))]",
            })
        self.assertEqual(subnets[0]["properties"]["delegations"][0]["properties"]["serviceName"], "Microsoft.App/environments")
        self.assertEqual(subnets[1]["properties"]["privateEndpointNetworkPolicies"], "Disabled")
        self.assertEqual(resources["vnet"]["properties"]["dhcpOptions"], {"dnsServers": []})
        self.assertEqual(resources["zone"]["name"], "privatelink.documents.azure.com")
        self.assertIs(resources["link"]["properties"]["registrationEnabled"], False)
        self.assertEqual(resources["endpoint"]["properties"]["privateLinkServiceConnections"][0]["properties"]["groupIds"], ["Sql"])
        self.assertIs(resources["environment"]["properties"]["vnetConfiguration"]["internal"], False)
        self.assertEqual(resources["environment"]["properties"]["workloadProfiles"],
                         [{"name": "Consumption", "workloadProfileType": "Consumption"}])
        api = root["resources"]["api"]["properties"]["parameters"]
        self.assertEqual(api["recoveryCandidate"]["value"], "[equals(parameters('apiNetworkPhase'), 'candidate')]")
        self.assertIn("apiPrivateInitialImage", api["apiImage"])
        self.assertIn("apiPrivateNetwork", api["containerEnvId"])
        web = root["resources"]["web"]["properties"]["parameters"]
        serving = (
            "[if(or(equals(parameters('apiNetworkPhase'), 'private'), equals(parameters('apiNetworkPhase'), 'legacy')), "
            "createObject('value', reference('api').outputs.apiUrl.value), "
            "createObject('value', format('https://ca-api-{0}.{1}', parameters('environmentName'), "
            "reference('platform').outputs.containerEnvDefaultDomain.value)))]"
        )
        self.assertEqual(web["apiBaseUrl"], serving)
        self.assertEqual(web["apiPublicUrl"], serving)
        self.assertIn("privateWebImage", web["webImage"])
        self.assertIn("platform", web["containerEnvId"]["value"])
        gateway = root["resources"]["gateway"]["properties"]["parameters"]
        self.assertIn("privateProxyImage", gateway["proxyImage"])
        self.assertIn("platform", gateway["containerEnvId"]["value"])
        self.assertIn("parameters('apiNetworkPhase'), 'private'", root["outputs"]["AZURE_API_URL"]["value"])

    def test_claude_operator_units_compile_default_off_without_application_or_key_resources(self) -> None:
        for filename, gate, allowed in (
            ("claude-target.bicep", "provisionClaude", {
                "Microsoft.CognitiveServices/accounts", "Microsoft.Resources/deployments",
            }),
            ("claude-identity.bicep", "createIdentity", {"Microsoft.ManagedIdentity/userAssignedIdentities"}),
            ("claude-access.bicep", "grantInferenceAccess", {
                "Microsoft.Authorization/roleDefinitions", "Microsoft.Authorization/roleAssignments",
            }),
        ):
            with self.subTest(filename=filename):
                result = _compile(ROOT / "infra" / filename)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotRegex(result.stderr, r"\(\d+,\d+\)\s*:\s*(?:Warning|Error)")
                template = json.loads(result.stdout)
                self.assertIs(template["parameters"][gate]["defaultValue"], False)
                resources = template["resources"]
                rows = list(resources.values()) if isinstance(resources, dict) else resources
                self.assertEqual({row["type"] for row in rows}, allowed)
                expected_condition = f"[parameters('{gate}')]"
                if filename == "claude-target.bicep":
                    expected_condition = (
                        f"[and(parameters('{gate}'), not(empty(variables('deploymentRows'))))]"
                    )
                self.assertTrue(all(row["condition"] == expected_condition for row in rows))
                if filename == "claude-target.bicep":
                    network = template["parameters"]["networkMode"]
                    self.assertNotIn("defaultValue", network)
                    self.assertEqual(network["allowedValues"], ["public-keyless"])
                    account = next(row for row in rows if row["type"] == "Microsoft.CognitiveServices/accounts")
                    self.assertIs(account["properties"]["disableLocalAuth"], True)
                if filename == "claude-access.bicep":
                    role = next(row for row in rows if row["type"] == "Microsoft.Authorization/roleDefinitions")
                    self.assertEqual(role["properties"]["permissions"], [{
                        "actions": [], "notActions": [],
                        "dataActions": ["Microsoft.CognitiveServices/accounts/AIServices/*"], "notDataActions": [],
                    }])

    def test_versioned_gateway_has_only_conditional_exact_operations_and_api_only_key(self) -> None:
        flag = "gatewayAttemptsV1Staged"
        self.assertIs(self.template["parameters"][flag]["defaultValue"], False)
        gateway_module = self.template["resources"]["gateway"]["properties"]
        api_module = self.template["resources"]["api"]["properties"]
        for module in (gateway_module, api_module):
            self.assertEqual(module["parameters"][flag]["value"], f"[parameters('{flag}')]")
            self.assertIs(module["template"]["parameters"][flag]["defaultValue"], False)
        gateway = gateway_module["template"]
        resources = gateway["resources"]
        expected = {
            "sharedAttemptsApi": "Microsoft.ApiManagement/service/apis",
            "sharedAttemptsOperations": "Microsoft.ApiManagement/service/apis/operations",
            "sharedAttemptsApiPolicy": "Microsoft.ApiManagement/service/apis/policies",
            "sharedProxyAttemptsSubscription": "Microsoft.ApiManagement/service/subscriptions",
        }
        staged = {name: value for name, value in resources.items() if flag in value.get("condition", "")}
        self.assertEqual(set(staged), set(expected))
        for name, kind in expected.items():
            self.assertEqual(resources[name]["type"], kind)
            self.assertEqual(resources[name]["condition"], f"[parameters('{flag}')]")
        self.assertTrue(resources["sharedApim"]["existing"])
        self.assertEqual(resources["sharedAttemptsApi"]["properties"], {
            "displayName": "AI4IA versioned one-attempt model boundary",
            "path": "ai4ia-attempts-v1", "protocols": ["https"],
            "serviceUrl": "[variables('foundryOpenAiUrl')]",
            "subscriptionRequired": True, "apiType": "http",
        })
        operations = gateway["variables"]["attemptsOperations"]
        self.assertEqual(operations, [
            {"name": "responses", "path": "/openai/responses", "deployment": False},
            {"name": "chat-completions", "path": "/openai/deployments/{deployment}/chat/completions", "deployment": True},
            {"name": "embeddings", "path": "/openai/deployments/{deployment}/embeddings", "deployment": True},
        ])
        operation = resources["sharedAttemptsOperations"]
        self.assertEqual(operation["copy"]["count"], "[length(variables('attemptsOperations'))]")
        self.assertEqual(operation["properties"]["method"], "POST")
        self.assertEqual(
            operation["properties"]["urlTemplate"], "[variables('attemptsOperations')[copyIndex()].path]",
        )
        self.assertIn("ai4ia-attempts-v1", operation["name"])
        subscription = resources["sharedProxyAttemptsSubscription"]
        self.assertIn("ai4ia-attempts-v1", subscription["properties"]["scope"])
        self.assertNotEqual(subscription["properties"]["scope"], resources["sharedProxyModelSubscription"]["properties"]["scope"])
        self.assertIn("sharedAttemptsApiPolicy", subscription["dependsOn"])
        self.assertIn("sharedAttemptsOperations", resources["sharedAttemptsApiPolicy"]["dependsOn"])
        self.assertEqual(
            resources["sharedAttemptsApiPolicy"]["properties"]["value"], "[variables('attemptsApiPolicyValue')]",
        )
        self.assertIn("proxyAttemptsSubscriptionName", gateway["variables"]["attemptsApiPolicyValue"])
        self.assertIn("normalizedModelPolicyFragmentDefinitions", gateway["variables"]["attemptsApiPolicyValue"])
        policy_input = re.search(r"replace\(variables\('([^']+)'\), '__AI4IA_ATTEMPTS_SUBSCRIPTION_ID__'", gateway["variables"]["attemptsApiPolicyValue"])
        self.assertIsNotNone(policy_input)
        deployed_policy = gateway["variables"][policy_input[1]]
        self.assertIn("ai4ia-attempts-v1", deployed_policy)
        self.assertIn("__AI4IA_ATTEMPTS_SUBSCRIPTION_ID__", deployed_policy)
        self.assertNotIn("<base", deployed_policy)
        for enabled in (False, True):
            # All four emitted conditions are the exact parameter, not a second
            # independently interpreted flag or an always-created child.
            count = sum((3 if name == "sharedAttemptsOperations" else 1) for name in staged if enabled)
            self.assertEqual(count, 6 if enabled else 0)
        host_env = gateway["variables"]["hostEnv"]
        self.assertIn(f"if(parameters('{flag}')", host_env)
        self.assertIn("path=/ai4ia-attempts-v1;stripprefix=false", host_env)
        self.assertIn("mode=apim;probe=/;processor=OpenAI", host_env)
        self.assertRegex(host_env, r"'Host2', 'value', format\('[^']*;retryafter=false'")
        self.assertIn("Host2-api-key", host_env)
        secrets = resources["proxyApp"]["properties"]["configuration"]["secrets"]
        self.assertIn(f"if(parameters('{flag}')", secrets)
        self.assertIn("proxy-apim-attempts-v1-key", secrets)
        self.assertIn("listSecrets(", secrets)
        self.assertNotIn("proxy-apim-attempts-v1-key", json.dumps(api_module))

    def test_photo_avatar_gateway_is_default_off_exact_and_proxy_scoped(self) -> None:
        flag = "photoAvatarsEnabled"
        self.assertIs(self.template["parameters"][flag]["defaultValue"], False)
        for limit in ("photoAvatarMaxPerUser", "photoAvatarMaxCreationsPerDay"):
            parameter = self.template["parameters"][limit]
            self.assertEqual(
                (parameter["defaultValue"], parameter["minValue"], parameter["maxValue"]), (5, 1, 50),
            )
        for limit, bounds in (
            ("photoAvatarLiveMaxMinutesPerSession", (10, 1, 60)),
            ("photoAvatarLiveIdleTimeoutSeconds", (120, 30, 900)),
        ):
            parameter = self.template["parameters"][limit]
            self.assertEqual(
                (parameter["defaultValue"], parameter["minValue"], parameter["maxValue"]), bounds,
            )
        gateway_module = self.template["resources"]["gateway"]["properties"]
        self.assertEqual(gateway_module["parameters"][flag]["value"], f"[parameters('{flag}')]")
        gateway = gateway_module["template"]
        self.assertIs(gateway["parameters"][flag]["defaultValue"], False)
        resources = gateway["resources"]
        expected = {
            "photoAvatarProjectValue": "Microsoft.ApiManagement/service/namedValues",
            "sharedPhotoAvatarApi": "Microsoft.ApiManagement/service/apis",
            "sharedPhotoAvatarOperations": "Microsoft.ApiManagement/service/apis/operations",
            "sharedPhotoAvatarApiPolicy": "Microsoft.ApiManagement/service/apis/policies",
            "sharedProxyPhotoAvatarSubscription": "Microsoft.ApiManagement/service/subscriptions",
        }
        gated = {name for name, value in resources.items() if flag in value.get("condition", "")}
        self.assertEqual(gated, set(expected))
        for name, kind in expected.items():
            self.assertEqual(resources[name]["type"], kind)
            self.assertEqual(resources[name]["condition"], f"[parameters('{flag}')]")
        api = resources["sharedPhotoAvatarApi"]["properties"]
        self.assertEqual(api["path"], "ai4ia-photo-avatars-v1")
        self.assertIs(api["subscriptionRequired"], True)
        self.assertEqual(api["protocols"], ["https"])
        self.assertEqual(gateway["variables"]["photoAvatarOperations"], [
            {"name": "photo-avatar-features", "method": "GET", "path": "/features", "avatar": False},
            {"name": "photo-avatar-project-read", "method": "GET", "path": "/project", "avatar": False},
            {"name": "photo-avatar-project-create", "method": "PUT", "path": "/project", "avatar": False},
            {"name": "photo-avatar-create", "method": "PUT", "path": "/photoavatars/{avatarId}", "avatar": True},
            {"name": "photo-avatar-read", "method": "GET", "path": "/photoavatars/{avatarId}", "avatar": True},
            {"name": "photo-avatar-delete", "method": "DELETE", "path": "/photoavatars/{avatarId}", "avatar": True},
        ])
        operation = resources["sharedPhotoAvatarOperations"]
        self.assertEqual(operation["copy"]["count"], "[length(variables('photoAvatarOperations'))]")
        self.assertNotIn("*", json.dumps(gateway["variables"]["photoAvatarOperations"]))
        policy = resources["sharedPhotoAvatarApiPolicy"]["properties"]["value"]
        self.assertIn("'__AI4IA_PHOTO_AVATAR_SUBSCRIPTION_ID__', variables('proxyPhotoAvatarSubscriptionName')", policy)
        subscription = resources["sharedProxyPhotoAvatarSubscription"]
        self.assertIn("ai4ia-photo-avatars-v1", subscription["properties"]["scope"])
        self.assertIs(subscription["properties"]["allowTracing"], False)
        self.assertNotEqual(
            subscription["properties"]["scope"], resources["sharedProxyModelSubscription"]["properties"]["scope"],
        )
        self.assertIn("sharedPhotoAvatarApiPolicy", json.dumps(subscription["dependsOn"]))
        # The proxy holds the only key, under a named host that survives an absent Host2.
        host_env = gateway["variables"]["hostEnv"]
        self.assertIn(f"if(parameters('{flag}')", host_env)
        self.assertIn("'Host-photoavatars'", host_env)
        self.assertIn("path=/ai4ia-photo-avatars-v1;stripprefix=false", host_env)
        self.assertRegex(host_env, r"'Host-photoavatars', 'value', format\('[^']*probe=/;[^']*retryafter=false'")
        self.assertNotIn("'Host3'", host_env)
        secrets = resources["proxyApp"]["properties"]["configuration"]["secrets"]
        self.assertIn("proxy-apim-photo-avatars-key", secrets)
        api_module = json.dumps(self.template["resources"]["api"])
        self.assertNotIn("proxy-apim-photo-avatars-key", api_module)
        self.assertNotIn("photoAvatarSubscription", api_module)
        # The home account and project come from the catalog, never a literal.
        self.assertIn(".photoAvatars.homeRegion", self.template["variables"]["photoAvatarHomeRegion"])
        self.assertIn("variables('photoAvatarHomeRegion')", self.template["variables"]["photoAvatarIndex"])
        self.assertIn(
            "variables('photoAvatarIndex')", gateway_module["parameters"]["photoAvatarProjectName"]["value"],
        )

    def test_photo_avatar_storage_and_api_settings_follow_the_flag(self) -> None:
        data_module = self.template["resources"]["data"]["properties"]
        self.assertEqual(
            data_module["parameters"]["deployPhotoAvatarStorage"]["value"], "[parameters('photoAvatarsEnabled')]",
        )
        data = data_module["template"]

        def one(kind: str, marker: str) -> dict:
            (match,) = [r for r in data["resources"] if r["type"] == kind and marker in r["name"]]
            return match

        container = one("Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers", "'photoAvatars'")
        self.assertEqual(container["condition"], "[parameters('deployPhotoAvatarStorage')]")
        resource = container["properties"]["resource"]
        self.assertEqual(resource["partitionKey"]["paths"], ["/userId"])
        self.assertEqual(resource["defaultTtl"], -1)
        blob = one(
            "Microsoft.Storage/storageAccounts/blobServices/containers", "parameters('photoAvatarBlobContainer')",
        )
        self.assertEqual(blob["condition"], "[parameters('deployPhotoAvatarStorage')]")
        self.assertEqual(blob["properties"]["publicAccess"], "None")
        self.assertIn("parameters('deployPhotoAvatarStorage')", data["variables"]["deployMediaStorage"])
        api = self.template["resources"]["api"]["properties"]["template"]
        env = api["variables"]["photoAvatarEnv"]
        self.assertIn(
            "createObject('name', 'AI4IA_PHOTO_AVATARS_ENABLED', 'value', string(parameters('photoAvatarsEnabled')))",
            env,
        )
        self.assertIn("if(parameters('photoAvatarsEnabled')", env)
        for name in (
            "AI4IA_PHOTO_AVATAR_BLOB_ACCOUNT_URL", "AI4IA_PHOTO_AVATAR_BLOB_CONTAINER",
            "AI4IA_PHOTO_AVATAR_MAX_PER_USER", "AI4IA_PHOTO_AVATAR_MAX_CREATIONS_PER_DAY",
            "AI4IA_PHOTO_AVATAR_LIVE_MAX_MINUTES_PER_SESSION",
            "AI4IA_PHOTO_AVATAR_LIVE_IDLE_TIMEOUT_SECONDS",
        ):
            self.assertIn(name, env)
        self.assertIn("variables('photoAvatarEnv')", api["variables"]["apiEnv"])

    def test_photo_avatar_live_browser_and_relay_share_the_root_voice_gate(self) -> None:
        api = self.template["resources"]["api"]["properties"]
        web = self.template["resources"]["web"]["properties"]
        self.assertEqual(
            api["parameters"]["realtimeEnabled"]["value"], "[parameters('voiceLiveEnabled')]",
        )
        self.assertEqual(
            web["parameters"]["voiceLiveEnabled"]["value"], "[parameters('voiceLiveEnabled')]",
        )
        self.assertEqual(
            api["parameters"]["speechVoiceLiveEnabled"]["value"],
            "[parameters('speechVoiceLiveEnabled')]",
        )
        self.assertEqual(
            web["parameters"]["apiPublicUrl"], web["parameters"]["apiBaseUrl"],
        )
        frontend = web["template"]
        ready = frontend["variables"]["voiceLiveReady"]
        self.assertIn("parameters('voiceLiveEnabled')", ready)
        self.assertIn("parameters('apiPublicUrl')", ready)
        self.assertIn("VOICE_LIVE_ENABLED", frontend["variables"]["voiceLiveEnv"])
        self.assertNotIn("photoAvatarsEnabled", frontend["parameters"])
        self.assertNotIn("AI4IA_PHOTO_AVATARS_ENABLED", json.dumps(frontend["variables"]))
        self.assertIn(
            "AI4IA_PHOTO_AVATARS_ENABLED", api["template"]["variables"]["photoAvatarEnv"],
        )

    def test_proxy_hosts_and_header_policy_keep_upstream_caller_controls_off(self) -> None:
        gateway = self.template["resources"]["gateway"]["properties"]["template"]
        host_env = gateway["variables"]["hostEnv"]
        # Since the b0066b0e refresh, retryafter=true lets one tracked 5xx carrying
        # APIM's retry-after-ms block the only catch-all host, and every model with it.
        self.assertRegex(host_env, r"'Host1', 'value', format\('[^']*;retryafter=false'")
        self.assertNotIn("retryafter=true", host_env)
        static_env = json.dumps(gateway["variables"]["staticEnv"])
        self.assertIn(
            '"name": "DisallowedHeaders", "value": '
            "\"[string(createArray('S7P-Model-Override', 'S7PDEBUGBODY', 'S7PDEBUGSTREAM'))]\"",
            static_env,
        )

    def test_versioned_prefix_cannot_resolve_to_any_legacy_gateway_api(self) -> None:
        resources = self.template["resources"]["gateway"]["properties"]["template"]["resources"]
        apis = {
            name: value["properties"]["path"] for name, value in resources.items()
            if value["type"] == "Microsoft.ApiManagement/service/apis"
        }
        self.assertEqual(set(apis.values()), {
            "openai", "openai/realtime", "openai/v1/realtime",
            "code-interpreter", "speech/voice-live/realtime", "ai4ia-attempts-v1",
            "ai4ia-photo-avatars-v1",
        })
        for name, path in apis.items():
            self.assertTrue(path and "*" not in path)
            if name != "sharedAttemptsApi":
                self.assertFalse("ai4ia-attempts-v1/openai/responses".startswith(path + "/"))
            if name != "sharedPhotoAvatarApi":
                self.assertFalse("ai4ia-photo-avatars-v1/photoavatars".startswith(path + "/"))
        wildcard = resources["sharedModelOperations"]
        self.assertEqual(wildcard["properties"]["urlTemplate"], "/{*path}")
        self.assertNotIn("ai4ia-attempts-v1", wildcard["name"])

    def test_tool_auto_approval_is_an_explicit_default_off_api_gate(self) -> None:
        self.assertFalse(
            self.template["parameters"]["toolAutoApproveEnabled"]["defaultValue"]
        )
        module = self.template["resources"]["api"]["properties"]
        self.assertEqual(
            module["parameters"]["toolAutoApproveEnabled"]["value"],
            "[parameters('toolAutoApproveEnabled')]",
        )
        api = module["template"]
        self.assertFalse(api["parameters"]["toolAutoApproveEnabled"]["defaultValue"])
        self.assertEqual(
            api["variables"]["toolApprovalEnv"],
            [
                {
                    "name": "AI4IA_TOOL_AUTO_APPROVE_ENABLED",
                    "value": "[string(parameters('toolAutoApproveEnabled'))]",
                }
            ],
        )
        self.assertIn(
            "variables('toolApprovalEnv')",
            json.dumps(api["variables"]["apiEnv"]),
        )

    def test_resumable_deletion_defaults_off_and_reaches_api(self) -> None:
        module = self.template["resources"]["api"]["properties"]
        api = module["template"]
        for name, default in (
            ("sessionDeletionEnabled", False), ("sessionDeletionRolloutId", "")
        ):
            self.assertEqual(self.template["parameters"][name]["defaultValue"], default)
            self.assertEqual(api["parameters"][name]["defaultValue"], default)
            self.assertEqual(module["parameters"][name]["value"], f"[parameters('{name}')]")
        self.assertEqual(api["variables"]["sessionDeletionEnv"], [
            {
                "name": "AI4IA_SESSION_DELETION_ENABLED",
                "value": "[string(parameters('sessionDeletionEnabled'))]",
            },
            {
                "name": "AI4IA_SESSION_DELETION_ROLLOUT_ID",
                "value": "[parameters('sessionDeletionRolloutId')]",
            },
        ])
        self.assertIn("variables('sessionDeletionEnv')", json.dumps(api["variables"]["apiEnv"]))

    def test_shared_gateway_consumer_mode_env_is_emitted_only_for_thin(self) -> None:
        module = self.template["resources"]["api"]["properties"]
        api = module["template"]
        for template in (self.template, api):
            parameter = template["parameters"]["sharedGatewayConsumerMode"]
            self.assertEqual(parameter["defaultValue"], "legacy")
            self.assertEqual(parameter["allowedValues"], ["legacy", "thin"])
        self.assertEqual(
            module["parameters"]["sharedGatewayConsumerMode"]["value"],
            "[parameters('sharedGatewayConsumerMode')]",
        )

        def evaluate(node, params):
            if node[0] == "literal":
                return node[1]
            _, name, args = node
            if name == "if":
                return evaluate(args[1] if evaluate(args[0], params) else args[2], params)
            values = [evaluate(arg, params) for arg in args]
            if name == "parameters":
                return params[values[0]]
            if name == "concat":
                return [item for value in values for item in value]
            if name == "createarray":
                return values
            if name == "createobject":
                return dict(zip(values[::2], values[1::2], strict=True))
            if name == "string":
                return str(values[0]).lower() if type(values[0]) is bool else str(values[0])
            if name == "empty":
                return not values[0]
            if name == "not":
                return not values[0]
            if name == "equals":
                return values[0] == values[1]
            raise AssertionError(f"Unsupported function: {name}")

        expression = Expression(api["variables"]["sharedGatewayEnv"][1:-1]).parse()
        base = {
            "sharedGatewayEnabled": False,
            "sharedGatewayActivationManifest": "",
            "sharedGatewayDeployments": "",
            "sharedGatewayStrict": False,
        }
        # Legacy (the default) must keep the pre-thin container template unchanged.
        self.assertEqual(
            evaluate(expression, {**base, "sharedGatewayConsumerMode": "legacy"}),
            [{"name": "AI4IA_SHARED_GATEWAY_ENABLED", "value": "false"}],
        )
        self.assertEqual(
            evaluate(expression, {**base, "sharedGatewayConsumerMode": "thin"}),
            [
                {"name": "AI4IA_SHARED_GATEWAY_ENABLED", "value": "false"},
                {"name": "AI4IA_SHARED_GATEWAY_CONSUMER_MODE", "value": "thin"},
            ],
        )
        self.assertIn("variables('sharedGatewayEnv')", json.dumps(api["variables"]["apiEnv"]))
        for template in (self.template, api):
            self.assertIs(template["parameters"]["sharedGatewayStrict"]["defaultValue"], False)
        self.assertEqual(
            module["parameters"]["sharedGatewayStrict"]["value"], "[parameters('sharedGatewayStrict')]",
        )
        self.assertEqual(
            evaluate(expression, {**base, "sharedGatewayConsumerMode": "thin", "sharedGatewayStrict": True}),
            [
                {"name": "AI4IA_SHARED_GATEWAY_ENABLED", "value": "false"},
                {"name": "AI4IA_SHARED_GATEWAY_CONSUMER_MODE", "value": "thin"},
                {"name": "AI4IA_SHARED_GATEWAY_STRICT", "value": "true"},
            ],
        )

    def test_hard_quota_rollout_defaults_off_and_reaches_api(self) -> None:
        module = self.template["resources"]["api"]["properties"]
        api = module["template"]
        for name, default in (("hardQuotaEnabled", False), ("hardQuotaRolloutId", "")):
            self.assertEqual(self.template["parameters"][name]["defaultValue"], default)
            self.assertEqual(api["parameters"][name]["defaultValue"], default)
            self.assertEqual(module["parameters"][name]["value"], f"[parameters('{name}')]")
        self.assertEqual(api["variables"]["hardQuotaEnv"], [
            {
                "name": "AI4IA_HARD_QUOTA_ENABLED",
                "value": "[string(parameters('hardQuotaEnabled'))]",
            },
            {
                "name": "AI4IA_HARD_QUOTA_ROLLOUT_ID",
                "value": "[parameters('hardQuotaRolloutId')]",
            },
        ])
        self.assertIn("variables('hardQuotaEnv')", json.dumps(api["variables"]["apiEnv"]))

    def test_webiq_limits_and_endpoint_reach_the_api_without_exposing_credentials(self) -> None:
        module = self.template["resources"]["api"]["properties"]
        api = module["template"]
        for name, default, maximum in (
            ("webSearchMaxResults", 5, 50),
            ("webSearchMaxContentChars", 6000, 500000),
        ):
            with self.subTest(parameter=name):
                self.assertEqual(self.template["parameters"][name]["defaultValue"], default)
                self.assertEqual(self.template["parameters"][name]["minValue"], 1)
                self.assertEqual(self.template["parameters"][name]["maxValue"], maximum)
                self.assertEqual(
                    module["parameters"][name]["value"], f"[parameters('{name}')]"
                )
                self.assertEqual(api["parameters"][name]["defaultValue"], default)
                self.assertEqual(api["parameters"][name]["maxValue"], maximum)
                self.assertIn(
                    f"string(parameters('{name}'))",
                    json.dumps(api["variables"]["webSearchEnv"]),
                )
        self.assertEqual(
            module["parameters"]["webIqBaseUrl"]["value"], "[parameters('webIqBaseUrl')]"
        )
        self.assertEqual(api["parameters"]["webIqApiKey"]["type"].lower(), "securestring")
        emitted = json.dumps(api["variables"]["webSearchEnv"])
        self.assertIn("AI4IA_WEB_SEARCH_MAX_RESULTS", emitted)
        self.assertIn("AI4IA_WEB_SEARCH_MAX_CONTENT_CHARS", emitted)
        self.assertIn("AI4IA_WEBIQ_BASE_URL", emitted)
        self.assertNotIn("value', parameters('webIqApiKey')", emitted)

    def test_media_gates_emit_both_boolean_values_independently_of_storage(self) -> None:
        module = self.template["resources"]["api"]["properties"]
        api = module["template"]
        expected = []
        for parameter, env_name in (
            ("imageGenerationEnabled", "AI4IA_IMAGE_GENERATION_ENABLED"),
            ("imageEditingEnabled", "AI4IA_IMAGE_EDITING_ENABLED"),
        ):
            self.assertFalse(self.template["parameters"][parameter]["defaultValue"])
            self.assertEqual(
                module["parameters"][parameter]["value"], f"[parameters('{parameter}')]"
            )
            self.assertFalse(api["parameters"][parameter]["defaultValue"])
            expected.append(
                {"name": env_name, "value": f"[string(parameters('{parameter}'))]"}
            )
        self.assertEqual(api["variables"].get("mediaFeatureEnv"), expected)
        self.assertIn("variables('mediaFeatureEnv')", api["variables"]["apiEnv"])

    def test_video_generation_and_clip_playback_emit_no_configuration(self) -> None:
        module = self.template["resources"]["api"]["properties"]
        api = module["template"]
        data = self.template["resources"]["data"]["properties"]["template"]
        for name in ("videoGenerationEnabled", "legacyVideoBlobAccountUrl", "legacyVideoBlobContainer"):
            self.assertNotIn(name, self.template["parameters"])
        for name in ("videoGenerationEnabled", "videoBlobAccountUrl", "videoBlobContainer"):
            self.assertNotIn(name, api["parameters"])
            self.assertNotIn(name, module["parameters"])
        self.assertNotIn("videoEnv", api["variables"])
        compiled = json.dumps(self.template)
        for env_name in ("AI4IA_VIDEO_BLOB_ACCOUNT_URL", "AI4IA_VIDEO_BLOB_CONTAINER", "AI4IA_VIDEO_GENERATION_ENABLED"):
            self.assertNotIn(env_name, compiled)
        self.assertIn("variables('imageEnv')", api["variables"]["apiEnv"])
        self.assertNotIn("deployVideoStorage", data["parameters"])
        self.assertNotIn("videoContainer", data["resources"])

    def test_openapi_false_is_emitted_rather_than_treated_as_unset(self) -> None:
        module = self.template["resources"]["api"]["properties"]
        api = module["template"]
        self.assertEqual(
            module["parameters"]["apiOpenapiEnabled"]["value"],
            "[parameters('apiOpenapiEnabled')]",
        )
        self.assertEqual(
            api["variables"]["openapiEnv"],
            [
                {
                    "name": "AI4IA_OPENAPI_ENABLED",
                    "value": "[string(parameters('apiOpenapiEnabled'))]",
                }
            ],
        )
        self.assertIn("variables('openapiEnv')", api["variables"]["apiEnv"])

    def test_search_metrics_use_the_search_deployment_location(self) -> None:
        self.assertEqual(
            self.template["variables"].get("effectiveSearchLocation"),
            "[if(empty(parameters('searchLocation')), parameters('location'), "
            "parameters('searchLocation'))]",
        )
        search = self.template["resources"]["search"]["properties"]
        api = self.template["resources"]["api"]["properties"]
        self.assertEqual(
            search["parameters"]["location"]["value"],
            "[variables('effectiveSearchLocation')]",
        )
        self.assertEqual(
            api["parameters"]["metricsSearchLocation"]["value"],
            "[variables('effectiveSearchLocation')]",
        )
        emitted = api["template"]["variables"]["resourceMetricsEnv"]
        self.assertIn("AI4IA_METRICS_SEARCH_ENDPOINT", emitted)
        self.assertIn(
            "format('https://{0}.metrics.monitor.azure.com', "
            "if(empty(parameters('metricsSearchLocation')), parameters('location'), "
            "parameters('metricsSearchLocation')))",
            emitted,
        )

    def test_null_forgiving_access_preserves_conditional_durable_outputs(self) -> None:
        parameters = self.template["resources"]["api"]["properties"]["parameters"]
        self.assertEqual(
            parameters["durableTaskEndpoint"],
            "[if(parameters('enableDurableWorkflows'), createObject('value', "
            "reference('durabletask').outputs.endpoint.value), createObject('value', ''))]",
        )
        self.assertEqual(
            parameters["durableTaskHubName"],
            "[if(parameters('enableDurableWorkflows'), createObject('value', "
            "reference('durabletask').outputs.taskHubName.value), createObject('value', ''))]",
        )

    def test_endpoint_normalization_has_contracts_and_nonnegative_bounds(self) -> None:
        gateway = self.template["resources"]["gateway"]["properties"]["template"]
        for parameter in (
            "primaryFoundryEndpoint",
            "speechVoiceLiveAccountEndpoint",
        ):
            self.assertEqual(gateway["parameters"][parameter]["minLength"], 1)

        realtime = gateway["variables"]["primaryFoundryRealtimeWssUrl"]
        speech = gateway["variables"]["speechVoiceLiveAccountBase"]
        self.assertIn(
            "max(sub(length(parameters('primaryFoundryEndpoint')), 1), 0)",
            realtime,
        )
        self.assertIn(
            "max(sub(length(parameters('speechVoiceLiveAccountEndpoint')), 1), 0)",
            speech,
        )
        self.assertIn("'https://', 'wss://'", realtime)

    def test_primary_cu_outputs_use_the_same_records_sent_to_model_modules(self) -> None:
        module_parameters = self.template["resources"]["modelDeployments"]["properties"][
            "parameters"
        ]
        module_value = module_parameters["deployments"]["value"]
        self.assertEqual(
            module_value,
            "[variables('modelDeploymentsByRegion')[copyIndex()]]",
        )
        self.assertEqual(
            module_parameters["claudeOrganizationName"]["value"],
            "[parameters('claudeOrganizationName')]",
        )
        self.assertEqual(
            module_parameters["claudeCountryCode"]["value"],
            "[parameters('claudeCountryCode')]",
        )
        self.assertEqual(
            module_parameters["claudeIndustry"]["value"],
            "[parameters('claudeIndustry')]",
        )
        api_parameters = self.template["resources"]["api"]["properties"]["parameters"]
        self.assertEqual(
            api_parameters["claudeEnabled"]["value"],
            "[parameters('claudeEnabled')]",
        )
        variables = self.template["variables"]
        self.assertEqual(
            variables["primaryModelDeployments"],
            "[variables('modelDeploymentsByRegion')[variables('primaryFoundryIndex')]]",
        )
        self.assertIn("'gpt-5.2'", variables["primaryCuCompletionDeployment"])
        self.assertIn(
            "'text-embedding-3-large'",
            variables["primaryCuEmbeddingDeployment"],
        )
        outputs = self.template["outputs"]
        expected_models = outputs["AZURE_EXPECTED_MODEL_DEPLOYMENTS"]["copy"]["input"]
        self.assertIn(
            "variables('modelDeploymentsByRegion')",
            expected_models["deploymentNames"],
        )
        self.assertIn("deploymentName", expected_models["deploymentNames"])
        self.assertEqual(expected_models["verificationVersion"], 1)
        self.assertEqual(
            expected_models["deploymentEvidence"],
            "[variables('modelEvidenceByRegion')[copyIndex()]]",
        )
        self.assertIn("resourceId(subscription().subscriptionId", expected_models["accountId"])
        self.assertIn("variables('resourceGroupName')", expected_models["accountId"])
        self.assertIn("Microsoft.CognitiveServices/accounts", expected_models["accountId"])
        self.assertEqual(
            outputs["AZURE_PRIMARY_FOUNDRY_REGION"]["value"],
            "[parameters('location')]",
        )
        self.assertEqual(
            outputs["AZURE_CONTENT_UNDERSTANDING_COMPLETION_DEPLOYMENT"]["value"],
            "[variables('primaryCuCompletionDeployment').deploymentName]",
        )
        self.assertEqual(
            outputs["AZURE_CONTENT_UNDERSTANDING_EMBEDDING_DEPLOYMENT"]["value"],
            "[variables('primaryCuEmbeddingDeployment').deploymentName]",
        )


class ProductionCapacityCompiledTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        shutil.copy2(ROOT / "infra" / "capacity.bicep", self.directory / "capacity.bicep")
        self.document = production_document()

    def build_parameters(
        self, document: dict, profiles: tuple[str, ...] = ("baseline", "maximum", "production"),
    ) -> subprocess.CompletedProcess[str]:
        (self.directory / "models.json").write_text(json.dumps(document), encoding="utf-8")
        source = """using none
import { selectedCapacity } from './capacity.bicep'
var models = loadJsonContent('models.json')
param selections = {
"""
        source += "\n".join(
            f"  {profile}: map(models.catalog[0].deployments, d => selectedCapacity(d, '{profile}'))"
            for profile in profiles
        ) + "\n}\n"
        parameters = self.directory / "fixture.bicepparam"
        parameters.write_text(source, encoding="utf-8")
        bicep, az = shutil.which("bicep"), shutil.which("az")
        if bicep:
            command = [bicep, "build-params", str(parameters), "--stdout"]
        elif az:
            command = [az, "bicep", "build-params", "--file", str(parameters), "--stdout"]
        else:
            self.fail("The same Bicep compiler used by infra-validate is required.")
        return subprocess.run(command, capture_output=True, text=True, timeout=180, check=False)

    def test_real_bicep_evaluates_configured_profile_and_maximum_fallback(self) -> None:
        from scripts.tests.test_model_capacity_profile import preflight

        del self.document["catalog"][0]["deployments"][1]["maxCapacity"]
        result = self.build_parameters(self.document)
        self.assertEqual(result.returncode, 0, result.stderr)
        envelope = json.loads(result.stdout)
        parameters = json.loads(envelope["parametersJson"]) if "parametersJson" in envelope else envelope
        actual = parameters["parameters"]["selections"]["value"]
        self.assertEqual(actual, {"baseline": [10, 10], "maximum": [100, 10], "production": [40, 20]})
        for profile, capacities in actual.items():
            required = preflight.catalog_requirements(self.document, capacity_profile=profile)
            self.assertEqual(capacities, [d["capacity"] for region in required.values() for d in region])

    def test_missing_production_metadata_is_a_real_bicep_error_not_zero_or_fallback(self) -> None:
        allowed = self.build_parameters(self.document)
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        for missing in ("production", "capacity"):
            document = production_document()
            deployment = document["catalog"][0]["deployments"][0]
            if missing == "production":
                del deployment["production"]
            else:
                del deployment["production"]["capacity"]
            with self.subTest(missing=missing):
                unchanged = self.build_parameters(document, ("baseline", "maximum"))
                self.assertEqual(unchanged.returncode, 0, unchanged.stderr)
                denied = self.build_parameters(document)
                self.assertNotEqual(denied.returncode, 0)
                self.assertIn("Error", denied.stderr)

    def test_full_root_compiles_with_the_same_configured_catalog(self) -> None:
        infra = self.directory / "infra"
        shutil.copytree(ROOT / "infra", infra)
        document = production_document(include_cu=True)
        (infra / "models.json").write_text(json.dumps(document), encoding="utf-8")
        result = _compile(infra / "main.bicep")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotRegex(result.stderr, r"\(\d+,\d+\)\s*:\s*(?:Warning|Error)")
        template = json.loads(result.stdout)
        self.assertIn(document, template["variables"].values())
        self.assertIn("production", template["parameters"]["modelCapacityProfile"]["allowedValues"])
        self.assertIn("__bicep.selectedCapacity", json.dumps(template["variables"]["copy"]))


class ExternalClaudeFlagsCompiledTests(unittest.TestCase):
    """Evaluate the operator target's actual filter, without provisioning."""

    def evaluate(self, flags: dict) -> subprocess.CompletedProcess[str]:
        document = production_document()
        document["catalog"][0].update(deploymentTarget="external-claude", format="Anthropic", **flags)
        source = (ROOT / "infra" / "claude-target.bicep").read_text(encoding="utf-8")
        declaration = re.search(r"^var external = .+$", source, re.MULTILINE)
        imports = re.search(r"^import \{.+\} from './model-targets\.bicep'$", source, re.MULTILINE)
        self.assertIsNotNone(declaration)
        self.assertIsNotNone(imports)
        assert declaration is not None and imports is not None
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copy2(ROOT / "infra" / "model-targets.bicep", root)
            (root / "models.json").write_text(json.dumps(document), encoding="utf-8")
            parameters = root / "fixture.bicepparam"
            parameters.write_text("\n".join((
                "using none", imports[0], "var models = loadJsonContent('models.json')",
                declaration[0], "param projection = external", "",
            )), encoding="utf-8")
            bicep = shutil.which("bicep")
            self.assertIsNotNone(bicep, "The infra-validate Bicep compiler is required.")
            return subprocess.run(
                [str(bicep), "build-params", str(parameters), "--stdout"],
                capture_output=True, text=True, timeout=180, check=False,
            )

    def test_valid_flags_preserve_provisioning_only_selection(self):
        for runtime in ("omitted", True, False):
            for provisioning in ("omitted", True, False):
                flags = {key: value for key, value in (
                    ("runtimeEnabled", runtime), ("provisioningEnabled", provisioning),
                ) if value != "omitted"}
                with self.subTest(flags=flags):
                    result = self.evaluate(flags)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    envelope = json.loads(result.stdout)
                    payload = json.loads(envelope["parametersJson"]) if "parametersJson" in envelope else envelope
                    rows = payload["parameters"]["projection"]["value"]
                    self.assertEqual(len(rows), 0 if provisioning is False else 1)

    def test_both_malformed_flags_fail_with_peer_omitted_true_or_false(self):
        for field in ("runtimeEnabled", "provisioningEnabled"):
            peer = "provisioningEnabled" if field == "runtimeEnabled" else "runtimeEnabled"
            for peer_value in ("omitted", True, False):
                for value in (None, "false", 0):
                    flags = {field: value}
                    if peer_value != "omitted":
                        flags[peer] = peer_value
                    with self.subTest(flags=flags):
                        result = self.evaluate(flags)
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn("Error BCP338", result.stderr)


class SourceInventoryCompiledTests(unittest.TestCase):
    """Evaluate the actual root projections locally, then drive the actual PS gate."""

    def build_evidence(
        self, document: dict, profile: str = "baseline", projection: str = "both",
    ) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("capacity.bicep", "model-targets.bicep"):
                shutil.copy2(ROOT / "infra" / name, root / name)
            (root / "models.json").write_text(json.dumps(document), encoding="utf-8")
            source = MAIN.read_text(encoding="utf-8")
            deployable = re.search(r"^var deployableCatalog = .+$", source, re.MULTILINE)
            self.assertIsNotNone(deployable)
            assert deployable is not None
            # Extract both complete declarations; do not recreate their naming or filters.
            records = source.split("var modelDeploymentsByRegion = ", 1)[1].split(
                "\nvar uniqueSuffix", 1,
            )[0]
            fixture = """using none
import { selectedCapacity, verificationCapacity } from './capacity.bicep'
import { deploymentNameBase, deploymentTarget, deploymentProvisioningEnabled, deploymentRuntimeEnabled, deploymentRouting } from './model-targets.bicep'
var models = loadJsonContent('models.json')
var catalog = models.catalog
var skuShort = models.naming.skuShort
var subscriptionToken = models.naming.subscriptionToken
var regionList = map(items(models.regions), r => { name: r.key })
"""
            fixture += f"var modelCapacityProfile = '{profile}'\n{deployable[0]}\n"
            fixture += "var modelDeploymentsByRegion = " + records
            if projection in ("both", "evidence"):
                fixture += "\nparam evidence = modelEvidenceByRegion\n"
            if projection in ("both", "deployments"):
                fixture += "\nparam deployments = modelDeploymentsByRegion\n"
            parameters = root / "fixture.bicepparam"
            parameters.write_text(fixture, encoding="utf-8")
            bicep = shutil.which("bicep")
            self.assertIsNotNone(bicep, "The infra-validate Bicep compiler is required.")
            return subprocess.run(
                [str(bicep), "build-params", str(parameters), "--stdout"],
                capture_output=True, text=True, timeout=180, check=False,
            )

    def selections(self, document: dict, profile: str = "baseline") -> dict:
        result = self.build_evidence(document, profile)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotRegex(result.stderr, r"\(\d+,\d+\)\s*:\s*(?:Warning|Error)")
        envelope = json.loads(result.stdout)
        parameters = json.loads(envelope["parametersJson"]) if "parametersJson" in envelope else envelope
        return {key: value["value"] for key, value in parameters["parameters"].items()}

    def test_flags_required_vs_staged_and_resource_projection_are_independent(self) -> None:
        for flags, required, provisioned in (
            ({}, True, True),
            ({"runtimeEnabled": True}, True, True),
            ({"runtimeEnabled": False}, True, True),
            ({"provisioningEnabled": True}, True, True),
            ({"provisioningEnabled": True, "runtimeEnabled": True}, True, True),
            ({"provisioningEnabled": True, "runtimeEnabled": False}, True, True),
            ({"provisioningEnabled": False}, True, False),
            ({"provisioningEnabled": False, "runtimeEnabled": True}, True, False),
            ({"provisioningEnabled": False, "runtimeEnabled": False}, False, False),
        ):
            with self.subTest(flags=flags):
                document = production_document()
                document["catalog"][0].update(flags, deploymentNameBase="azure-safe-synthetic")
                actual = self.selections(document)
                for projection in ("evidence", "deployments"):
                    isolated = self.build_evidence(document, projection=projection)
                    self.assertEqual(isolated.returncode, 0, isolated.stderr)
                for index, region in enumerate(sorted(document["regions"])):
                    evidence = actual["evidence"][index][0]
                    self.assertIs(evidence["required"], required)
                    self.assertEqual(evidence["name"], f"azure-safe-synthetic-example-{region}-glbl")
                    deployments = actual["deployments"][index]
                    self.assertEqual(len(deployments), int(provisioned))
                    if provisioned:
                        self.assertEqual(evidence["name"], deployments[0]["deploymentName"])
                        self.assertEqual(evidence["capacity"], deployments[0]["capacity"])
                        self.assertEqual(evidence["model"]["name"], deployments[0]["modelName"])

    def test_external_targets_are_not_source_inventory_or_resources(self) -> None:
        document = production_document()
        document["catalog"][0].update(deploymentTarget="external-claude", format="Anthropic")
        actual = self.selections(document)
        self.assertEqual(actual, {"evidence": [[], []], "deployments": [[], []]})

    def test_verification_upgrade_policy_matches_the_compiled_resource(self) -> None:
        result = _compile(ROOT / "infra" / "modules" / "models.bicep")
        self.assertEqual(result.returncode, 0, result.stderr)
        resource = next(
            row for row in json.loads(result.stdout)["resources"]
            if row["type"] == "Microsoft.CognitiveServices/accounts/deployments"
        )
        properties = resource["properties"]
        node = Expression(properties[1:-1]).parse()
        self.assertEqual(node[:2], ("call", "union"))
        base = node[2][0]
        self.assertEqual(base[:2], ("call", "createobject"))
        fields = {base[2][i][1]: base[2][i + 1] for i in range(0, len(base[2]), 2)}
        policy = fields["versionUpgradeOption"]
        self.assertEqual(policy[0], "literal")
        actual = self.selections(production_document())
        self.assertEqual(actual["evidence"][0][0]["versionUpgradeOption"], policy[1])

    def test_present_malformed_flags_fail_actual_evaluation(self) -> None:
        for field in ("runtimeEnabled", "provisioningEnabled"):
            other = "provisioningEnabled" if field == "runtimeEnabled" else "runtimeEnabled"
            for other_value in ("omitted", True, False):
                for value in (None, "false", 0):
                    document = production_document()
                    model = document["catalog"][0]
                    model.pop(other, None)
                    if other_value != "omitted":
                        model[other] = other_value
                    model[field] = value
                    for projection in ("evidence", "deployments"):
                        with self.subTest(
                            field=field, other=other_value, value=value, projection=projection,
                        ):
                            denied = self.build_evidence(document, projection=projection)
                            self.assertNotEqual(denied.returncode, 0)
                            self.assertIn("Error BCP338", denied.stderr)

    def test_profiles_unknown_optional_capacity_and_required_failure(self) -> None:
        document = production_document()
        for profile, capacities in (
            ("baseline", [10, 10]), ("maximum", [100, 100]), ("production", [40, 20]),
        ):
            actual = self.selections(document, profile)
            self.assertEqual([rows[0]["capacity"] for rows in actual["evidence"]], capacities)
        model = document["catalog"][0]
        model.update(provisioningEnabled=False, runtimeEnabled=False)
        for deployment in model["deployments"]:
            del deployment["production"]
        actual = self.selections(document, "production")
        self.assertEqual([rows[0]["capacity"] for rows in actual["evidence"]], [None, None])
        self.assertEqual(actual["deployments"], [[], []])
        model["runtimeEnabled"] = True
        denied = self.build_evidence(document, "production")
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn("Error", denied.stderr)

    def test_bicep_evidence_drives_absent_retained_and_unknown_capacity_ps_gate(self) -> None:
        from scripts.tests.test_postprovision_hard_gates import _run_model

        document = production_document()
        model = document["catalog"][0]
        model.update(provisioningEnabled=False, runtimeEnabled=False)
        account_id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-ai4ia-test/providers/Microsoft.CognitiveServices/accounts/mf-example-sweden"
        for missing_capacity in (False, True):
            if missing_capacity:
                for deployment in model["deployments"]:
                    del deployment["production"]
            selections = self.selections(document, "production")
            # Use the actual compiled root output's schema, not a second PS fixture.
            target = {
                "accountName": "mf-example-sweden", "region": "eastus2",
                "deploymentNames": [row["deploymentName"] for row in selections["deployments"][0]],
                "verificationVersion": 1, "accountId": account_id,
                "deploymentEvidence": selections["evidence"][0],
            }
            evidence = target["deploymentEvidence"][0]
            actual = {
                "name": evidence["name"], "id": account_id + "/deployments/" + evidence["name"],
                "sku": {"name": evidence["sku"], "capacity": 40},
                "properties": {
                    "model": evidence["model"], "provisioningState": "Succeeded",
                    "versionUpgradeOption": evidence["versionUpgradeOption"],
                },
            }
            for deployments in ([], [actual]):
                payload = _run_model(
                    overrides={"AZURE_EXPECTED_MODEL_DEPLOYMENTS": json.dumps([target])},
                    deployments=deployments,
                )
                expected = "FAIL" if missing_capacity and deployments else "PASS"
                self.assertEqual(payload["results"][0]["status"], expected, payload)


if __name__ == "__main__":
    unittest.main()
