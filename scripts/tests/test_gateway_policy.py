from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path
from xml.etree import ElementTree

from scripts._json_transport import TRANSPORTS
from scripts.tests._loader import load_script

ROOT = Path(__file__).resolve().parents[2]


docs_generator = load_script(
    "gen_docs_catalog", ROOT / "scripts/gen-docs-catalog.py"
)


class GatewayPolicyTests(unittest.TestCase):
    """APIM contracts that remain after the legacy model gateway was retired.

    Model inference uses the gateway-owned shared apps lane. The app's shared
    APIM keeps only the official MCP (Foundry toolbox) children, and azd
    parameters must stay reachable from the deploy workflow.
    """

    def test_every_azd_parameter_token_is_reachable_from_ci(self) -> None:
        """Every ``${VAR}`` in main.parameters.json must be plumbed through deploy.yml.

        azd only substitutes environment variables that are actually present, so a
        parameter token with no export silently deploys its placeholder default no
        matter what the repo variable says. That is not hypothetical: the live APIM
        was provisioned with ``ai4ia@example.com`` and every resource tagged
        ``owner=ai4ia-operator`` while both repo variables were set correctly,
        because neither was exported. The AI4IA_MEMORY_STORE comment in deploy.yml
        records the same bug being found once before for a single variable.
        """
        params = (ROOT / "infra/main.parameters.json").read_text(encoding="utf-8")
        workflow = (ROOT / ".github/workflows/deploy.yml").read_text(encoding="utf-8")
        tokens = set(
            re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?:=[^}]*)?\}", params)
        )
        # azd owns these itself (`azd env new` / the pipeline login), so they are
        # resolved without an explicit export.
        azd_native = {
            "AZURE_ENV_NAME",
            "AZURE_LOCATION",
            "AZURE_SUBSCRIPTION_ID",
            "AZURE_PRINCIPAL_ID",
        }
        # The shared-gateway selector is reserved for an explicitly approved,
        # isolated operator canary. Its production pipeline exports are still
        # required for parameter reachability, but both must remain unset in
        # production; the secret manifest must never be sourced from vars.
        operator_canary = {
            "AI4IA_SHARED_GATEWAY_ENABLED",
            "AI4IA_SHARED_GATEWAY_DEPLOYMENTS",
            "AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST",
        }
        self.assertIn(
            '"value": "${AI4IA_SHARED_GATEWAY_ENABLED=false}"',
            params,
        )
        self.assertIn(
            '"value": "${AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST_B64=}"',
            params,
        )
        deploy_start = workflow.index("\n  deploy:\n")
        env_start = workflow.index("\n    env:\n", deploy_start)
        steps_start = workflow.index("\n    steps:\n", env_start)
        deploy_env = workflow[env_start:steps_start]
        exported = set(
            re.findall(r"^\s{6}([A-Z][A-Z0-9_]*):", deploy_env, re.M)
        )
        self.assertGreater(
            len(tokens - azd_native), 25, "parameter token scan looks vacuous"
        )
        # azd substitutes values unescaped, so a JSON-valued variable is read
        # through a base64 transport. The deploy job derives the transport at run
        # time from the raw variable, which is what must be exported.
        transports = {t.transport_variable: t.variable for t in TRANSPORTS}
        self.assertEqual(tokens & set(transports), set(transports))
        self.assertIn(
            "run: python scripts/derive-json-transport.py --github-env",
            workflow[steps_start:],
        )
        derived = {transports[token] for token in tokens & set(transports)}
        missing = sorted((tokens - azd_native - set(transports) - exported) | (derived - exported))
        missing = [token for token in missing if token not in operator_canary]
        self.assertEqual(
            missing,
            [],
            "main.parameters.json reads these but deploy.yml never exports them, so "
            f"they always take their placeholder default: {missing}",
        )
        self.assertTrue(operator_canary <= exported)
        self.assertIn(
            "AI4IA_SHARED_GATEWAY_ENABLED: ${{ vars.AI4IA_SHARED_GATEWAY_ENABLED }}",
            deploy_env,
        )
        self.assertIn(
            "AI4IA_SHARED_GATEWAY_DEPLOYMENTS: ${{ vars.AI4IA_SHARED_GATEWAY_DEPLOYMENTS }}",
            deploy_env,
        )
        self.assertIn(
            "AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST: "
            "${{ secrets.AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST }}",
            deploy_env,
        )
        self.assertNotIn(
            "AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST: "
            "${{ vars.AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST }}",
            deploy_env,
        )

    def test_no_azd_parameter_export_shadows_its_parameter_file_default(self) -> None:
        """A ``|| 'fallback'`` in deploy.yml makes the parameter file's default dead.

        ``${{ vars.X || 'y' }}`` always expands to something non-empty, so azd never
        sees an empty value and never reaches the ``${X=default}`` default in
        main.parameters.json. The workflow becomes a second, invisible source of
        truth for the same setting.

        This is not theoretical and it fails silently by construction. The durable
        workflow flag was flipped to ``true`` in main.parameters.json, CI went green,
        the deploy went green -- and no scheduler was ever provisioned, because
        ``|| 'false'`` on the export pinned it off. Two of the fourteen shadowed
        tokens had already drifted away from the default they shadowed. The comment
        directly above the durable export even said not to add such a fallback,
        while the very next line carried one.

        The existing reachability test cannot catch this: the token IS exported, so
        it looks correctly plumbed.
        """
        workflow = (ROOT / ".github/workflows/deploy.yml").read_text(encoding="utf-8")
        shadowed = re.findall(
            r"^\s+([A-Z][A-Z0-9_]*):\s*\$\{\{\s*vars\.[A-Z0-9_]+\s*\|\|", workflow, re.M
        )
        exports = re.findall(r"^\s+([A-Z][A-Z0-9_]*):\s*\$\{\{\s*vars\.", workflow, re.M)
        self.assertGreater(
            len(exports), 25, "export scan looks vacuous; the pattern stopped matching"
        )
        self.assertEqual(
            sorted(shadowed),
            [],
            "these deploy.yml exports carry a `|| fallback`, which shadows the "
            "${VAR=default} in main.parameters.json and makes that default dead: "
            f"{sorted(shadowed)}. Drop the fallback and let the parameter file own "
            "the default -- azd already resolves an empty value to it.",
        )

    def test_legacy_model_gateway_sources_are_removed(self) -> None:
        main = (ROOT / "infra/main.bicep").read_text(encoding="utf-8")
        azure_yaml = (ROOT / "azure.yaml").read_text(encoding="utf-8")
        self.assertIn("module apimcore 'modules/apimcore.bicep'", main)
        self.assertIn("module mcpgateway 'modules/mcpgateway.bicep' = if (enableOfficialMcp)", main)
        self.assertNotIn("modules/gateway.bicep", main)
        self.assertFalse((ROOT / "infra/modules/gateway.bicep").exists())
        self.assertFalse((ROOT / "infra/policies").exists())
        self.assertFalse((ROOT / "scripts/gen-gateway-policy.py").exists())
        self.assertNotIn("\n  proxy:\n", azure_yaml)
        for retired in (
            "AI4IA_MODEL_GATEWAY_URL", "model-gateway-api-key", "AI4IA_REALTIME_BASE_URL",
            "AI4IA_REALTIME_GA_BASE_URL", "AI4IA_SPEECH_VOICE_LIVE_BASE_URL",
            "AI4IA_CODE_INTERPRETER_BASE_URL", "AI4IA_PHOTO_AVATAR_GATEWAY_URL",
        ):
            for path in ("infra/main.bicep", "infra/modules/api.bicep", "infra/modules/web.bicep"):
                with self.subTest(path=path, name=retired):
                    self.assertNotIn(retired, (ROOT / path).read_text(encoding="utf-8"))

    def _build_bicep_template(self, path: Path) -> dict[str, object]:
        bicep = shutil.which("bicep")
        if bicep:
            command = [bicep, "build", str(path), "--stdout"]
        else:
            az = shutil.which("az")
            if not az:
                self.skipTest("Bicep CLI and Azure CLI are unavailable")
            command = [
                az,
                "bicep",
                "build",
                "--file",
                str(path),
                "--stdout",
                "--only-show-errors",
            ]
        completed = subprocess.run(
            command, check=True, capture_output=True, text=True, encoding="utf-8", errors="replace"
        )
        return json.loads(completed.stdout.lstrip("﻿"))

    @staticmethod
    def _collect_resources(template: dict[str, object]) -> list[dict[str, object]]:
        collected: list[dict[str, object]] = []
        resources = template.get("resources", {})
        values = resources.values() if isinstance(resources, dict) else resources
        for resource in values:
            if not isinstance(resource, dict):
                continue
            collected.append(resource)
            properties = resource.get("properties", {})
            nested = properties.get("template") if isinstance(properties, dict) else None
            if isinstance(nested, dict):
                collected.extend(GatewayPolicyTests._collect_resources(nested))
        return collected

    def test_compiled_mcp_subscription_scrubs_precede_provider_policies(self) -> None:
        template = self._build_bicep_template(ROOT / "infra/modules/mcpgateway.bicep")
        [inbound] = [
            item for item in template["variables"]["copy"] if item["name"] == "serverInboundPolicies"
        ]
        selected = (
            "coalesce(tryGet(parameters('servers')[copyIndex('serverInboundPolicies')], "
            "'protocolVersion'), '2025-06-18')"
        )
        self.assertTrue(inbound["input"].startswith(
            f"[join(concat(if(equals({selected}, '2026-07-28'), "
            "createArray(variables('statelessProtocolPolicy')), "
            "createArray(replace(variables('statefulProtocolPolicy'), "
            f"'__MCP_PROTOCOL_VERSION__', {selected}))), "
        ), "compiled stateful guard must bind the exact catalog version before provider policies")
        resources = self._collect_resources(template)
        apis = [
            r for r in resources if r["type"] == "Microsoft.ApiManagement/service/apis"
        ]
        policies = [
            r
            for r in resources
            if r["type"] == "Microsoft.ApiManagement/service/apis/policies"
        ]
        self.assertEqual(len(apis), 1)
        self.assertEqual(len(policies), 1)
        self.assertFalse(apis[0].get("existing"))
        self.assertFalse(policies[0].get("existing"))
        names = apis[0]["properties"]["subscriptionKeyParameterNames"]
        expression = policies[0]["properties"]["value"]
        match = re.fullmatch(
            r"\[format\('(<policies>.*</policies>)', variables\('serverInboundPolicies'\)\[copyIndex\(\)\]\)\]",
            expression,
        )
        self.assertIsNotNone(
            match, "inspect the app MCP policy expression ARM receives"
        )
        xml = match.group(1)
        self.assertEqual(xml.count("{0}"), 1)
        inbound = ElementTree.fromstring(
            xml.replace("{0}", "<provider-policies />")
        ).find("inbound")
        children = list(inbound)
        boundary_index = children.index(inbound.find("provider-policies"))
        for tag, name in (
            ("set-header", names["header"]),
            ("set-query-parameter", names["query"]),
        ):
            strips = inbound.findall(f"{tag}[@name='{name}']")
            self.assertEqual(len(strips), 1, f"compiled MCP policy must strip {name}")
            self.assertEqual(strips[0].get("exists-action"), "delete")
            self.assertLess(children.index(strips[0]), boundary_index)
        self.assertEqual(inbound.findall("set-header[@name='Authorization']"), [])

    def test_compiled_arm_creates_exactly_one_apim_service(self) -> None:
        template = self._build_bicep_template(ROOT / "infra/main.bicep")
        all_resources = self._collect_resources(template)
        service_resources = [
            resource for resource in all_resources
            if resource.get("type", "").lower() == "microsoft.apimanagement/service"
            and not resource.get("existing")
        ]
        # Exactly one billable gateway. This was 2 while the Consumption service
        # was retained as a rollback plane during the Basic v2 migration; that
        # service has been deleted, so a second one here would silently recreate it.
        self.assertEqual(0, len(service_resources))
        serialized = json.dumps(template)
        self.assertNotIn("apim-v2-", serialized)
        self.assertNotIn("apim-rt-", serialized)
        shared = template["resources"]["apimcore"]["properties"]["template"]["resources"]["apim"]
        # Scoped to APIM SKUs: "Consumption" is also a Container Apps workload
        # profile name, so a whole-template search would false-positive.
        self.assertNotIn(
            "Consumption",
            json.dumps([resource.get("sku") for resource in service_resources]),
        )
        self.assertIs(shared["existing"], True)
        self.assertNotIn("sku", shared)
        self.assertNotIn("identity", shared)
        self.assertIn("apim-mcp-", json.dumps(shared["name"]))

        # The legacy model gateway module (SimpleL7Proxy app plus its APIM model,
        # realtime, Speech, Code Interpreter and photo-avatar APIs) is retired: the
        # shared APIM carries only the app-owned official MCP children.
        self.assertNotIn("gateway", template["resources"])
        for retired in (
            "proxyApp", "sharedModelsApi", "sharedRealtimeApi", "sharedRealtimeGaApi",
            "sharedSpeechVoiceLiveApi", "sharedCodeInterpreterApi", "sharedPhotoAvatarApi",
            "simplel7proxy", "S7P-KEY",
        ):
            self.assertNotIn(retired, serialized)

        apimcore_template = template["resources"]["apimcore"]["properties"]["template"]
        apimcore_text = json.dumps(apimcore_template["resources"])
        self.assertIn("Microsoft.ApiManagement/service", apimcore_text)
        self.assertNotIn("Microsoft.Insights/diagnosticSettings", apimcore_text)

        mcp_template = template["resources"]["mcpgateway"]["properties"]["template"]
        mcp_resources = mcp_template["resources"]
        mcp_text = json.dumps(mcp_resources)
        app_children = [
            row for row in self._collect_resources(mcp_template) if not row.get("existing")
        ]
        self.assertEqual(
            sorted(row["type"] for row in app_children),
            sorted(f"Microsoft.ApiManagement/service/{kind}" for kind in (
                "backends", "apis", "apis/policies", "products/apis",
            )),
        )
        self.assertIn("Microsoft.ApiManagement/service/products/apis", mcp_text)
        self.assertNotIn('"scope": "/apis"', mcp_text)
        self.assertIn("\"condition\": \"[parameters('enableOfficialMcp')]\"", json.dumps(template["resources"]["mcpgateway"]))
        self.assertIn("parameters('apimName')", mcp_template["outputs"]["mcpApimName"]["value"])
        mcp_values = mcp_resources.values() if isinstance(mcp_resources, dict) else mcp_resources
        mcp_types = {resource["type"] for resource in mcp_values if isinstance(resource, dict) and "type" in resource}
        self.assertNotIn("Microsoft.ApiManagement/service", mcp_types)
        self.assertNotIn("Microsoft.Insights/diagnosticSettings", mcp_types)
        self.assertIn("mcpGatewayBaseUrl", mcp_template["outputs"])
        self.assertNotIn("mcpGatewaySubscriptionKey", mcp_template["outputs"])
        self.assertIn("mcpSubscriptionKey", apimcore_template["outputs"])
        apimcore_resources = apimcore_template["resources"]
        apimcore_values = (
            list(apimcore_resources.values())
            if isinstance(apimcore_resources, dict)
            else apimcore_resources
        )
        core_subscription = next(
            resource
            for resource in apimcore_values
            if resource["type"] == "Microsoft.ApiManagement/service/subscriptions"
        )
        self.assertFalse(core_subscription.get("existing"))
        self.assertEqual(
            "[format('/products/{0}', variables('mcpProductName'))]",
            core_subscription["properties"]["scope"],
        )
        self.assertIn("variables('mcpProductName')", core_subscription["name"])
        self.assertTrue(
            any(
                resource["type"] == "Microsoft.ApiManagement/service/products"
                for resource in apimcore_values
            )
        )

        resource_types = {resource["type"].lower() for resource in all_resources if "type" in resource}
        self.assertFalse(any(resource_type.endswith("/delete") for resource_type in resource_types))

    def test_proxy_pin_is_consistent(self) -> None:
        pin = "b0066b0e53f89abb5e84cfeacda2fdcaca8b081e"
        self.assertIn(pin, (ROOT / "proxy/README.md").read_text(encoding="utf-8"))
        self.assertIn(pin, (ROOT / "proxy/Dockerfile").read_text(encoding="utf-8"))

    def test_warm_config_changes_never_log_values(self) -> None:
        factory = (
            ROOT / "proxy/SimpleL7Proxy/Config/ConfigFactory.cs"
        ).read_text(encoding="utf-8")
        self.assertNotIn("[WARM-V2]", factory)

    def test_docs_posture_understands_parameter_placeholder_defaults(self) -> None:
        errors: list[str] = []
        docs_generator.check_meta_posture(errors)
        self.assertEqual([], errors)


class SubscriptionCredentialPolicyTests(unittest.TestCase):
    """Literal policy boundary contracts, not an emulator for APIM/C# routing."""

    HEADER = "Ocp-Apim-Subscription-Key"
    QUERY = "subscription-key"

    def test_mcp_protocol_boundary_is_catalog_owned_not_header_selected(self) -> None:
        source = (ROOT / "infra/modules/mcpgateway.bicep").read_text(encoding="utf-8")
        policies = {}
        for name in ("statefulProtocolPolicy", "statelessProtocolPolicy"):
            match = re.search(rf"var {name} = '''\n(.*?)\n'''", source, re.DOTALL)
            self.assertIsNotNone(match)
            assert match is not None
            policies[name] = ElementTree.fromstring(match.group(1))
            self.assertEqual(policies[name].find(".//set-status").get("code"), "400")
        selection = (
            "(s.?protocolVersion ?? '2025-06-18') == '2026-07-28' ? [\n"
            "    statelessProtocolPolicy\n  ] : [\n"
            "    replace(statefulProtocolPolicy, '__MCP_PROTOCOL_VERSION__', s.?protocolVersion ?? '2025-06-18')\n  ]"
        )
        self.assertIn(selection, source)
        self.assertLess(source.index(selection), source.index("s.upstreamAuthMode == 'managed_identity'"))
        stateful = policies["statefulProtocolPolicy"].find("when").get("condition")
        for version in ("2025-06-18", "2025-11-25"):
            with self.subTest(version=version):
                self.assertEqual(
                    stateful.replace("__MCP_PROTOCOL_VERSION__", version),
                    '@(context.Request.Headers.Any(h => h.Key.Equals("Mcp-Method", StringComparison.OrdinalIgnoreCase) '
                    '|| h.Key.Equals("Mcp-Name", StringComparison.OrdinalIgnoreCase) '
                    '|| h.Key.StartsWith("Mcp-Param-", StringComparison.OrdinalIgnoreCase)) '
                    '|| (context.Request.Headers.ContainsKey("MCP-Protocol-Version") '
                    f'&& context.Request.Headers.GetValueOrDefault("MCP-Protocol-Version", "") != "{version}"))',
                )
        modern = policies["statelessProtocolPolicy"].find("when").get("condition")
        self.assertEqual(
            modern,
            '@(context.Request.Headers.GetValueOrDefault("MCP-Protocol-Version", "") != "2026-07-28" '
            '|| String.IsNullOrEmpty(context.Request.Headers.GetValueOrDefault("Mcp-Method", "")) '
            '|| context.Request.Headers.ContainsKey("Mcp-Session-Id") '
            '|| context.Request.Headers.ContainsKey("Last-Event-ID"))',
        )
        # Routing and upstream authentication remain independent of every mirror.
        self.assertIn('<set-backend-service backend-id="${s.name}-backend" />', source)
        self.assertNotRegex(source, r'<set-backend-service[^>]*context\.Request')
        self.assertNotRegex(source, r'<authentication-managed-identity[^>]*context\.Request')
        self.assertNotIn("context.Response.Body", source.split("var statefulProtocolPolicy", 1)[1].split("// Per-server", 1)[0])

    def test_mcp_stateful_boundary_covers_case_insensitive_mirrors_with_plain_controls(self) -> None:
        source = (ROOT / "infra/modules/mcpgateway.bicep").read_text(encoding="utf-8")
        match = re.search(r"var statefulProtocolPolicy = '''\n(.*?)\n'''", source, re.DOTALL)
        assert match is not None
        condition = ElementTree.fromstring(match.group(1)).find("when").get("condition")
        names = re.findall(r'h.Key.Equals\("([^"]+)", StringComparison.OrdinalIgnoreCase\)', condition)
        prefixes = re.findall(r'h.Key.StartsWith\("([^"]+)", StringComparison.OrdinalIgnoreCase\)', condition)
        self.assertEqual(set(names), {"Mcp-Method", "Mcp-Name"})
        self.assertEqual(prefixes, ["Mcp-Param-"])
        # Project only the literal mirror-name guard, not an APIM/C# emulator.
        def is_mirror(header):
            return header.lower() in {name.lower() for name in names} or any(
                header.lower().startswith(prefix.lower()) for prefix in prefixes
            )
        for header in ("Mcp-Method", "mCP-nAME", "MCP-PARAM-Region"):
            self.assertTrue(is_mirror(header))
        for header in ("MCP-Protocol-Version", "Mcp-Session-Id", "Foundry-Features", self.HEADER):
            self.assertFalse(is_mirror(header))

    def _mcp_inbound(self):
        source = (ROOT / "infra/modules/mcpgateway.bicep").read_text(encoding="utf-8")
        templates = re.findall(
            r"^\s*value: '(<policies>.*</policies>)'\s*$", source, re.MULTILINE
        )
        self.assertEqual(len(templates), 1, "inspect the app-owned MCP resource policy")
        marker = "${serverInboundPolicies[i]}"
        self.assertEqual(templates[0].count(marker), 1)
        # Provider policies remain opaque here: the actual Bicep template must
        # run the unconditional boundary before this MI/header/query/backend block.
        root = ElementTree.fromstring(
            templates[0].replace(marker, "<provider-policies />")
        )
        inbound = root.find("inbound")
        assert inbound is not None
        names = re.search(
            r"subscriptionKeyParameterNames:\s*\{\s*header: '([^']+)'\s*query: '([^']+)'",
            source,
        )
        self.assertIsNotNone(names)
        assert names is not None
        return inbound, names.group(1), names.group(2), source

    def _assert_boundary(self, inbound, header=HEADER, query=QUERY):
        children = list(inbound)
        boundaries = [
            node
            for node in children
            if node.tag in {"authentication-managed-identity", "provider-policies"}
        ]
        self.assertEqual(
            len(boundaries), 1, "exactly one upstream auth/provider boundary"
        )
        boundary_index = children.index(boundaries[0])
        for tag, name in (("set-header", header), ("set-query-parameter", query)):
            matches = inbound.findall(f"./{tag}[@name='{name}']")
            self.assertEqual(
                len(matches), 1, f"missing unconditional {tag} strip: {name}"
            )
            self.assertEqual(matches[0].get("exists-action"), "delete")
            self.assertEqual(
                list(matches[0]), [], "a delete must not carry a replacement value"
            )
            self.assertLess(children.index(matches[0]), boundary_index)
        for node in children[boundary_index + 1 :]:
            for header_policy in node.iter("set-header"):
                self.assertFalse(
                    header_policy.get("name", "").lower() == "authorization"
                    and header_policy.get("exists-action") == "delete",
                    "never strip the newly established managed-identity Authorization",
                )

    @staticmethod
    def _delete_projection(inbound, headers, query):
        """Apply direct literal deletes only; retain all values of unrelated keys."""
        headers = {name.lower(): list(values) for name, values in headers.items()}
        query = {name: list(values) for name, values in query.items()}
        for node in inbound:
            if node.get("exists-action") != "delete":
                continue
            if node.tag == "set-header":
                headers.pop(node.attrib["name"].lower(), None)
            elif node.tag == "set-query-parameter":
                query.pop(node.attrib["name"], None)
        return headers, query

    def test_mcp_strips_configured_credentials_before_provider_policies(self) -> None:
        inbound, header, query_name, source = self._mcp_inbound()
        self._assert_boundary(inbound, header, query_name)
        headers, query = self._delete_projection(
            inbound,
            {
                header.swapcase(): ["synthetic-subscription-key", "second-value"],
                "Authorization": ["Bearer synthetic-upstream-token"],
                "Mcp-Session-Id": ["synthetic-session"],
            },
            {
                query_name: ["synthetic-subscription-key", "second-value"],
                "api-version": ["v1"],
                "toolbox-option": ["keep"],
            },
        )
        self.assertEqual(
            headers,
            {
                "authorization": ["Bearer synthetic-upstream-token"],
                "mcp-session-id": ["synthetic-session"],
            },
        )
        self.assertEqual(query, {"api-version": ["v1"], "toolbox-option": ["keep"]})
        self.assertIn("s.upstreamAuthMode == 'managed_identity'", source)
        self.assertIn(
            'output-token-variable-name="msi-access-token" ignore-error="false"', source
        )
        self.assertIn(
            '<set-header name="Authorization" exists-action="override">', source
        )
        self.assertIn("map(items(s.?upstreamQueryParams ?? {}), q =>", source)
        self.assertIn(
            'name="${q.key}" exists-action="override"><value>${q.value}</value>', source
        )
        self.assertIn('<set-backend-service backend-id="${s.name}-backend" />', source)

    def test_boundary_guards_reject_old_conditional_and_late_policies_in_memory(
        self,
    ) -> None:
        variants = []
        mcp, header, query_name, _ = self._mcp_inbound()
        variants.append(("mcp", mcp, header, query_name))
        for label, inbound, header, query_name in variants:
            self._assert_boundary(
                inbound, header, query_name
            )  # same fixture passes before mutation
            for tag, name in (
                ("set-header", header),
                ("set-query-parameter", query_name),
            ):
                for mutation in ("remove", "conditional", "after-auth"):
                    with self.subTest(policy=label, credential=name, mutation=mutation):
                        altered = ElementTree.fromstring(ElementTree.tostring(inbound))
                        strip = altered.find(f"{tag}[@name='{name}']")
                        altered.remove(strip)
                        if mutation == "conditional":
                            choose = ElementTree.SubElement(altered, "choose")
                            ElementTree.SubElement(
                                choose, "when", condition="@(false)"
                            ).append(strip)
                        elif mutation == "after-auth":
                            altered.append(strip)
                        with self.assertRaises(AssertionError):
                            self._assert_boundary(altered, header, query_name)
                        if mutation == "remove":
                            # A positive leakage control: the old policy actually
                            # retains this credential, not just a failed regex.
                            headers, query = self._delete_projection(
                                altered,
                                {header: ["synthetic-key"]},
                                {query_name: ["synthetic-key"]},
                            )
                            if tag == "set-header":
                                self.assertEqual(
                                    headers[header.lower()], ["synthetic-key"]
                                )
                            else:
                                self.assertEqual(query[query_name], ["synthetic-key"])


if __name__ == "__main__":
    unittest.main()
