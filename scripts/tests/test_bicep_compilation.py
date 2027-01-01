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
from xml.etree import ElementTree

from scripts._json_transport import TRANSPORTS
from scripts._private_metadata import Expression, MetadataEvaluator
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

    def test_metrics_reader_is_only_at_app_resource_group_scope(self) -> None:
        resources = self.template["resources"]
        self.assertNotIn("apiMonitoringReaderSub", resources)
        module = resources["apiMonitoringReaderRg"]
        self.assertEqual(module["resourceGroup"], "[variables('resourceGroupName')]")
        self.assertNotIn("condition", module)  # same unconditional grant as before
        properties = module["properties"]
        self.assertEqual(properties["parameters"]["principalId"]["value"],
                         "[filter(reference('identity').outputs.identities.value, "
                         "lambda('x', equals(lambdaVariables('x').service, 'api')))[0].principalId]")
        template = properties["template"]
        role = "43d0d8ad-25c7-4714-9337-8ba259a9fe05"
        self.assertEqual(template["variables"]["monitoringReaderRoleId"], role)
        (assignment,) = template["resources"]
        self.assertEqual(assignment["name"],
                         "[guid(resourceGroup().id, parameters('principalId'), "
                         "variables('monitoringReaderRoleId'))]")
        self.assertEqual(assignment["properties"]["roleDefinitionId"],
                         "[subscriptionResourceId('Microsoft.Authorization/roleDefinitions', "
                         "variables('monitoringReaderRoleId'))]")
        self.assertEqual(assignment["properties"]["principalType"], "ServicePrincipal")

        def inspect(template, subscription_scope):
            rows = template.get("resources", {})
            for row in rows.values() if isinstance(rows, dict) else rows:
                if row["type"] == "Microsoft.Authorization/roleAssignments":
                    if subscription_scope:
                        self.assertNotIn(role, json.dumps(row))
                        self.assertNotIn("monitoringReaderRoleId", json.dumps(row))
                child = row.get("properties", {}).get("template")
                if child:
                    inspect(child, "resourceGroup" not in row and subscription_scope)

        inspect(self.template, True)

    def test_document_blob_private_path_is_gated_and_does_not_write_the_vnet(self) -> None:
        resources = self.template["resources"]
        data = resources["data"]["properties"]
        self.assertEqual(data["parameters"]["documentStoragePrivate"]["value"],
                         "[equals(parameters('apiNetworkPhase'), 'private')]")
        storage = next(row for row in data["template"]["resources"]
                       if row["type"] == "Microsoft.Storage/storageAccounts" and row["name"] == "[variables('documentStorageName')]")
        self.assertEqual(storage["properties"]["publicNetworkAccess"],
                         "[if(parameters('documentStoragePrivate'), 'Disabled', 'Enabled')]")
        self.assertIs(storage["properties"]["allowSharedKeyAccess"], False)
        network = resources["apiPrivateNetwork"]["properties"]
        self.assertEqual(network["parameters"]["documentStorageAccountId"]["value"],
                         "[reference('data').outputs.documentStorageId.value]")
        document = next(row for row in network["template"]["resources"]
                        if row["type"] == "Microsoft.Resources/deployments")
        self.assertEqual(document["condition"], "[not(empty(parameters('documentStorageAccountId')))]")
        rows = document["properties"]["template"]["resources"]
        self.assertEqual(len(rows), 4)
        blob = {row["type"]: row for row in rows}
        self.assertEqual(set(blob), {
            "Microsoft.Network/privateDnsZones", "Microsoft.Network/privateDnsZones/virtualNetworkLinks",
            "Microsoft.Network/privateEndpoints", "Microsoft.Network/privateEndpoints/privateDnsZoneGroups",
        })
        self.assertEqual(blob["Microsoft.Network/privateDnsZones"]["name"],
                         "[format('privatelink.blob.{0}', environment().suffixes.storage)]")
        self.assertIs(blob["Microsoft.Network/privateDnsZones/virtualNetworkLinks"]["properties"]["registrationEnabled"], False)
        endpoint = blob["Microsoft.Network/privateEndpoints"]["properties"]
        self.assertEqual(endpoint["privateLinkServiceConnections"][0]["properties"], {
            "privateLinkServiceId": "[parameters('documentStorageAccountId')]", "groupIds": ["blob"],
        })
        self.assertIn("/subnets/cosmos", endpoint["subnet"]["id"])

    def test_media_storage_stays_private_only_after_private_cutover(self) -> None:
        data = self.template["resources"]["data"]["properties"]
        self.assertEqual(data["parameters"]["mediaStoragePrivate"]["value"],
                         "[equals(parameters('apiNetworkPhase'), 'private')]")
        self.assertIs(data["template"]["parameters"]["mediaStoragePrivate"]["defaultValue"], False)
        media = next(row for row in data["template"]["resources"]
                     if row["type"] == "Microsoft.Storage/storageAccounts" and row["name"] == "[variables('imageStorageName')]")
        self.assertEqual(media["properties"]["publicNetworkAccess"],
                         "[if(parameters('mediaStoragePrivate'), 'Disabled', 'Enabled')]")
        self.assertIs(media["properties"]["allowSharedKeyAccess"], False)
        self.assertIs(media["properties"]["allowBlobPublicAccess"], False)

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

    def test_genai_content_table_declares_only_live_protection_and_retention(self) -> None:
        monitoring = self.template["resources"]["monitoring"]["properties"]["template"]
        resources = monitoring["resources"]
        rows = list(resources.values() if isinstance(resources, dict) else resources)
        tables = [row for row in rows if row["type"] == "Microsoft.OperationalInsights/workspaces/tables"]
        self.assertEqual(len(tables), 1)
        table = tables[0]
        # protectionLevel is ignored by earlier api-versions; this is the only one that applies it.
        self.assertEqual(table["apiVersion"], "2026-03-01")
        self.assertTrue(table["name"].endswith("'AppGenAIContent')]"))
        self.assertEqual(
            table["properties"],
            {"protectionLevel": "Protected", "plan": "Analytics", "retentionInDays": 90, "totalRetentionInDays": 90},
        )

    def test_toolbox_regional_dial_host_and_account_host_reach_mcp_policy(self) -> None:
        template = self.template
        self.assertIs(template["parameters"]["foundryToolboxUseRegionalHost"]["defaultValue"], True)
        foundry = template["resources"]["foundry"]["properties"]["template"]
        self.assertEqual(
            foundry["outputs"]["accountLocation"]["value"],
            "[reference(resourceId('Microsoft.CognitiveServices/accounts', parameters('accountName')), "
            "'2025-04-01-preview', 'full').location]",
        )
        resources = foundry["resources"]
        rows = resources.values() if isinstance(resources, dict) else resources
        self.assertFalse(any(not row.get("existing") for row in rows))
        module = template["resources"]["mcpgateway"]["properties"]
        self.assertEqual(
            template["resources"]["apicenter"]["properties"]["parameters"]["servers"],
            module["parameters"]["servers"],
        )
        test = self

        class ToolboxEvaluator(MetadataEvaluator):
            def evaluate(self, node, mode, scope):
                if node[0] == "call":
                    name, args = node[1:]
                    if name in ("bool", "tolower", "reference", "copyindex", "items", "join", "replace"):
                        values = [self.evaluate(arg, mode, scope) for arg in args]
                        if name == "reference":
                            test.assertEqual(values, ["foundry[0]"])
                            return {"outputs": {"accountLocation": {"value": "swedencentral"}}}
                        if name == "copyindex":
                            test.assertEqual(values, ["serverInboundPolicies"])
                            return 0
                        if name == "bool":
                            test.assertIs(type(values[0]), bool)
                            return values[0]
                        if name == "tolower":
                            return values[0].lower()
                        if name == "items":
                            return [{"key": key, "value": value} for key, value in values[0].items()]
                        if name == "join":
                            return values[1].join(values[0])
                        return values[0].replace(values[1], values[2])
                return super().evaluate(node, mode, scope)

        catalog = json.loads((ROOT / "infra" / "mcp-servers.json").read_text(encoding="utf-8"))["servers"]
        self.assertEqual(len(catalog), 1)
        self.assertIs(catalog[0]["foundryToolbox"], True)
        catalog[0]["upstreamHeaders"].update({"X-Static-Control": "retained", "Host": "old.example"})
        ordinary = {
            "name": "ordinary", "foundryToolbox": False,
            "upstreamUrl": "https://ordinary.example/mcp",
            "upstreamHeaders": {"X-Static-Control": "ordinary"},
        }
        production = json.loads(
            (ROOT / "infra" / "main.parameters.json").read_text(encoding="utf-8")
        )["parameters"]["foundryToolboxUseRegionalHost"]
        self.assertEqual(production, {"value": True})
        self.assertIs(production["value"], True)
        for label, selection in (("production", production), ("on", {"value": True}), ("off", {"value": False})):
            enabled = selection["value"]
            with self.subTest(selection=label):
                evaluator = ToolboxEvaluator(
                    template, {"foundryToolboxUseRegionalHost": selection,
                               "location": {"value": "eastus2"}}, "", "", {},
                )
                evaluator.cache.update({
                    ("primaryFoundryIndex", "plain"): 0,
                    ("foundryAccountNames", "plain"): ["MiXeD-Account"],
                    ("foundryProjectNames", "plain"): ["project-control"],
                    ("rawMcpServers", "plain"): [*catalog, ordinary],
                })
                servers = evaluator.value(module["parameters"]["servers"]["value"])
                self.assertEqual(servers[1], ordinary)
                expected_host = "mixed-account.services.ai.azure.com"
                dial_host = "swedencentral.api.cognitive.microsoft.com" if enabled else expected_host
                self.assertEqual(
                    servers[0]["upstreamUrl"],
                    f"https://{dial_host}/api/projects/project-control/toolboxes/{catalog[0]['name']}/mcp",
                )
                self.assertEqual(
                    servers[0]["upstreamHeaders"],
                    {**catalog[0]["upstreamHeaders"], **({"Host": expected_host} if enabled else {})},
                )
                gateway = module["template"]
                policy_evaluator = ToolboxEvaluator(gateway, {"servers": {"value": servers}}, "", "", {})
                [inbound] = [row for row in gateway["variables"]["copy"]
                             if row["name"] == "serverInboundPolicies"]
                policy = ElementTree.fromstring(f"<inbound>{policy_evaluator.value(inbound['input'])}</inbound>")
                host = policy.find("set-header[@name='Host']")
                self.assertIsNotNone(host)
                self.assertEqual(host.get("exists-action"), "override")
                self.assertEqual(host.findtext("value"), expected_host if enabled else "old.example")
                children = list(policy)
                self.assertLess(children.index(host), children.index(policy.find("set-backend-service")))
                self.assertEqual(
                    policy.find("authentication-managed-identity").get("resource"), "https://ai.azure.com",
                )
                self.assertEqual(
                    policy.findtext("set-header[@name='Foundry-Features']/value"),
                    catalog[0]["upstreamHeaders"]["Foundry-Features"],
                )
                self.assertEqual(policy.findtext("set-query-parameter[@name='api-version']/value"), "v1")
                resources = gateway["resources"]
                rows = resources.values() if isinstance(resources, dict) else resources
                [backend] = [row["properties"] for row in rows
                             if row["type"] == "Microsoft.ApiManagement/service/backends"]
                self.assertEqual(backend["url"], "[parameters('servers')[copyIndex()].upstreamUrl]")
                self.assertEqual(backend["tls"], {"validateCertificateChain": True, "validateCertificateName": True})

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
        self.assertEqual(parameter["allowedValues"], ["baseline", "production"])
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
        rows = resources.values() if isinstance(resources, dict) else resources
        self.assertFalse(any(not row.get("existing") for row in rows))
        self.assertEqual(
            model_module["template"]["outputs"]["deploymentNames"]["copy"]["input"],
            "[parameters('deployments')[copyIndex()].deploymentName]",
        )

    def test_claude_is_never_source_provisioned_or_routed(self) -> None:
        for retired in (
            "claudeEnabled", "claudeExternalEnabled", "claudeGatewayEnabled",
            "claudeGatewayApiKey", "claudeGatewayUrl", "claudeBindingJsonBase64",
        ):
            self.assertNotIn(retired, self.template["parameters"])
        self.assertNotIn("claudeBinding", self.template["variables"])
        self.assertNotIn("claudeEnabled", self.template["resources"]["api"]["properties"]["parameters"])
        self.assertIn(
            "__bicep.deploymentTarget",
            json.dumps(self.template["variables"]["deployableCatalog"]),
        )
        self.assertIn("not(equals(lambdaVariables('model').format, 'Anthropic'))", self.template["variables"]["deployableCatalog"])

    def test_model_provisioning_opt_out_filters_the_deployment_entrypoint(self) -> None:
        main_filter = json.dumps(self.template["variables"]["deployableCatalog"])
        self.assertIn("__bicep.deploymentProvisioningEnabled", main_filter)
        expected = (
            "[if(contains(parameters('model'), 'provisioningEnabled'), "
            "tryGet(parameters('model'), 'provisioningEnabled'), true())]"
        )
        template, variable = self.template, "deployableCatalog"
        functions = next(row["members"] for row in template["functions"] if row["namespace"] == "__bicep")
        self.assertEqual(functions["deploymentProvisioningEnabled"]["output"]["value"], expected)
        cases = [
            ("omitted", {}),
            ("true", {"provisioningEnabled": True}),
            ("false", {"provisioningEnabled": False}),
        ]
        catalog = [
            {"name": label, "format": "OpenAI", "deploymentTarget": "source", **fields}
            for label, fields in cases
        ]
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
            if row.get("deploymentTarget", "source") == "source" and row["format"] != "Anthropic"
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
        resources = module["resources"]
        rows = resources.values() if isinstance(resources, dict) else resources
        self.assertFalse(any(not row.get("existing") for row in rows))
        self.assertIn(".deploymentName", module["outputs"]["deploymentNames"]["copy"]["input"])
        source = json.loads(MODELS.read_text(encoding="utf-8"))
        self.assertFalse(any(row["name"] in {"Microsoft-Decision-1", "o3-deep-research"}
                             for row in source["catalog"]))

    def test_router_subset_reaches_deployment_properties_not_only_catalog_labels(self) -> None:
        inputs = next(row["input"] for row in self.template["variables"]["copy"]
                      if row["name"] == "modelDeploymentsByRegion")
        self.assertIn("__bicep.deploymentRouting", inputs)
        module = self.template["resources"]["modelDeployments"]["properties"]["template"]
        self.assertIn("'routing'", inputs)
        resources = module["resources"]
        rows = resources.values() if isinstance(resources, dict) else resources
        self.assertFalse(any(not row.get("existing") for row in rows))
        actual = json.loads(MODELS.read_text(encoding="utf-8"))
        router = next(model for model in actual["catalog"] if model["name"] == "model-router")
        self.assertEqual(len(router["routing"]["models"]), 3)

    def test_json_transports_decode_into_the_values_consumers_received_before(self) -> None:
        """azd substitutes parameter values unescaped, so JSON arrives as base64.

        main.bicep decodes each transport once. The API environment value keeps
        the expression it had as a raw string parameter, and empty stays empty.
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
        self.assertNotIn("claudeBindingJson", variables)

    def test_retired_planes_have_no_parameters_modules_or_runtime_activation(self) -> None:
        for name in (
            "vnetIsolationEnabled", "dataTierPrivate", "proxyProfilesEnabled",
            "proxyProfileProjectionJsonBase64", "proxyEventHubTelemetryEnabled",
            "proxyAsyncEnabled", "companionAppEnabled", "companionAppImage",
        ):
            self.assertNotIn(name, self.template["parameters"])
        for name in ("network", "privateEndpoints", "proxyasync", "eventhubs", "companion"):
            self.assertNotIn(name, self.template["resources"])

    def test_legacy_model_proxy_lane_is_not_declared(self) -> None:
        # The apps gateway is the only model route. No proxy app, app-local model
        # API, or realtime/voice/avatar/code-interpreter transport is declared,
        # so a flag-off revision cannot silently revive a deleted path.
        self.assertNotIn("gateway", self.template["resources"])
        for name in (
            "proxyImage", "privateProxyImage", "proxyCustomDomain", "gatewayAttemptsV1Staged",
            "photoAvatarsEnabled", "voiceLiveEnabled", "speechVoiceLiveEnabled",
            "realtimeGaEnabled", "realtimeProtocol", "codeInterpreterEnabled",
        ):
            self.assertNotIn(name, self.template["parameters"])
        self.assertTrue(self.template["parameters"]["appsGatewayEnabled"]["defaultValue"])
        api = json.dumps(self.template["resources"]["api"])
        for retired in (
            "AI4IA_MODEL_GATEWAY_URL", "AI4IA_REALTIME_BASE_URL", "AI4IA_REALTIME_GA_BASE_URL",
            "AI4IA_PHOTO_AVATARS_ENABLED", "AI4IA_SPEECH_VOICE_LIVE_ENABLED",
            "model-gateway-api-key", "proxy-apim",
        ):
            self.assertNotIn(retired, api)
        identities = json.dumps(self.template["resources"]["identity"])
        self.assertNotIn("'proxy'", identities)
        self.assertNotIn("AZURE_PROXY_URL", self.template["outputs"])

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
            expected = "Disabled" if row["type"] == "Microsoft.DocumentDB/databaseAccounts" else "Enabled"
            if row["name"] == "[variables('documentStorageName')]":
                expected = "[if(parameters('documentStoragePrivate'), 'Disabled', 'Enabled')]"
            if row["name"] == "[variables('imageStorageName')]":
                expected = "[if(parameters('mediaStoragePrivate'), 'Disabled', 'Enabled')]"
            self.assertEqual(
                row["properties"]["publicNetworkAccess"],
                expected,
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
        rows = [row for row in rows if row["type"] != "Microsoft.Resources/deployments"]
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
        self.assertIn("privateWebImage", web["webImage"])
        self.assertIn("platform", web["containerEnvId"]["value"])
        self.assertIn("parameters('apiNetworkPhase'), 'private'", root["outputs"]["AZURE_API_URL"]["value"])

    def test_photo_avatar_storage_and_api_settings_are_not_activated(self) -> None:
        # Photo avatars are not served on the apps lane. Retained storage is never
        # deleted by an incremental deployment, but nothing new is declared.
        data_module = self.template["resources"]["data"]["properties"]
        self.assertNotIn("deployPhotoAvatarStorage", data_module["parameters"])
        self.assertFalse(data_module["template"]["parameters"]["deployPhotoAvatarStorage"]["defaultValue"])
        api = self.template["resources"]["api"]["properties"]["template"]
        self.assertNotIn("photoAvatarEnv", api["variables"])
        self.assertNotIn("AI4IA_PHOTO_AVATAR", json.dumps(api))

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
            "appsGatewayEnabled": False,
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
            self.assertIs(template["parameters"]["appsGatewayEnabled"]["defaultValue"], True)
        self.assertEqual(
            module["parameters"]["appsGatewayEnabled"]["value"], "[parameters('appsGatewayEnabled')]",
        )
        self.assertEqual(
            evaluate(expression, {**base, "sharedGatewayConsumerMode": "legacy", "appsGatewayEnabled": True}),
            [
                {"name": "AI4IA_SHARED_GATEWAY_ENABLED", "value": "false"},
                {"name": "AI4IA_APPS_GATEWAY_ENABLED", "value": "true"},
            ],
        )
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
        self.assertIn("reference(", expected_models["accountId"])
        self.assertIn(".outputs.accountId.value", expected_models["accountId"])
        self.assertEqual(
            self.template["resources"]["foundry"]["resourceGroup"],
            "[parameters('foundryResourceGroupName')]",
        )
        self.assertNotIn("variables('resourceGroupName')", expected_models["accountId"])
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
        self, document: dict, profiles: tuple[str, ...] = ("baseline", "production"),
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

    def test_real_bicep_evaluates_configured_profile_and_baseline(self) -> None:
        from scripts.tests.test_model_capacity_profile import preflight

        result = self.build_parameters(self.document)
        self.assertEqual(result.returncode, 0, result.stderr)
        envelope = json.loads(result.stdout)
        parameters = json.loads(envelope["parametersJson"]) if "parametersJson" in envelope else envelope
        actual = parameters["parameters"]["selections"]["value"]
        self.assertEqual(actual, {"baseline": [10, 10], "production": [40, 20]})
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
                unchanged = self.build_parameters(document, ("baseline",))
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
        resources = json.loads(result.stdout)["resources"]
        rows = resources.values() if isinstance(resources, dict) else resources
        self.assertFalse(any(not row.get("existing") for row in rows))
        actual = self.selections(production_document())
        self.assertEqual(actual["evidence"][0][0]["versionUpgradeOption"], "OnceNewDefaultVersionAvailable")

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
            ("baseline", [10, 10]), ("production", [40, 20]),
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
