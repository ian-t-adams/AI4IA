from __future__ import annotations

import contextlib
import html
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

from scripts._json_transport import TRANSPORTS
from scripts.tests._loader import load_script

ROOT = Path(__file__).resolve().parents[2]


gateway_generator = load_script(
    "gen_gateway_policy", ROOT / "scripts/gen-gateway-policy.py"
)
docs_generator = load_script(
    "gen_docs_catalog", ROOT / "scripts/gen-docs-catalog.py"
)


class GatewayPolicyTests(unittest.TestCase):
    def test_runtime_disabled_rt2_keeps_inventory_but_gets_no_route(self) -> None:
        models = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
        retained = next(m for m in models["catalog"] if m["name"] == "gpt-realtime-2")
        self.assertIs(retained["runtimeEnabled"], False)
        self.assertNotIn("requiredRealtimeProtocol", retained)
        inventory = load_script("voice_migration_inventory", ROOT / "scripts/check-model-availability.py")
        before = inventory.catalog_requirements(models)
        name = next(
            row["deploymentName"] for row in before["eastus2"] if row["name"] == retained["name"]
        )
        default = next(
            row["deploymentName"] for row in before["eastus2"] if row["name"] == "gpt-realtime"
        )
        policies = ROOT / "infra/policies"
        realtime = [
            (policies / f).read_text(encoding="utf-8")
            for f in ("realtime-routing.xml", "realtime-ga-routing.xml")
        ]
        catalog = [p.read_text(encoding="utf-8") for p in policies.glob("simplel7proxy-endpoints-catalog-*.xml")]
        # The committed routes drop only RT2; the default model keeps both realtime routes.
        self.assertFalse(any(name in text for text in [*realtime, *catalog]))
        self.assertTrue(all(default in text for text in realtime))
        self.assertTrue(any(default in text for text in catalog))
        for enabled in (False, True, False):
            if enabled:
                retained.pop("runtimeEnabled", None)
            else:
                retained["runtimeEnabled"] = False
            self.assertEqual(
                name in "\n".join(gateway_generator.render_catalog(models)[0]), enabled,
            )
            for ga in (False, True):
                self.assertEqual(
                    name in gateway_generator.generate_realtime_policy(models, ga=ga), enabled,
                )
            # The runtime marker cannot drop desired inventory or free allocation.
            self.assertEqual(inventory.catalog_requirements(models), before)

    def test_required_ga_protocol_excludes_only_the_preview_route(self) -> None:
        models = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
        required = [m for m in models["catalog"] if m.get("requiredRealtimeProtocol") == "ga"]
        self.assertTrue(required)
        for model in required:
            deployment = model["deployments"][0]
            name = gateway_generator.deployment_name(
                model=model.get("deploymentNameBase", model["name"]), subscription_token=models["naming"]["subscriptionToken"],
                region=deployment["region"], sku=deployment["sku"],
                sku_short=models["naming"]["skuShort"],
            )
            self.assertNotIn(name, gateway_generator.generate_realtime_policy(models))
            self.assertIn(name, gateway_generator.generate_realtime_policy(models, ga=True))
            # Flip only the requirement: the identical deployment must appear.
            del model["requiredRealtimeProtocol"]
            self.assertIn(name, gateway_generator.generate_realtime_policy(models))
            model["requiredRealtimeProtocol"] = "ga"

        retained = next(m for m in models["catalog"] if m["name"] == "gpt-realtime-2")
        for ga in (False, True):
            policy = gateway_generator.generate_realtime_policy(models, ga=ga)
            self.assertNotIn("gpt-realtime-2-", policy)
            # Control: the same catalog with only RT2's runtime flag removed routes it.
            del retained["runtimeEnabled"]
            self.assertIn("gpt-realtime-2-", gateway_generator.generate_realtime_policy(models, ga=ga))
            retained["runtimeEnabled"] = False

    # APIM's policy schema types these forward-request attributes as literal
    # xs:boolean values. Deployment validation rejects expressions there, even
    # though the offline harness can evaluate them.
    _LITERAL_BOOLEAN_FORWARD_ATTRIBUTES = (
        "buffer-request-body", "buffer-response", "fail-on-error-status-code",
    )

    @classmethod
    def _non_literal_forward_booleans(cls, xml_text: str, source: str) -> list[str]:
        problems = []
        for element in ElementTree.fromstring(xml_text).iter("forward-request"):
            for name in cls._LITERAL_BOOLEAN_FORWARD_ATTRIBUTES:
                value = element.attrib.get(name)
                if value is not None and value not in ("true", "false"):
                    problems.append(f"{source}: {name}={value!r}")
        return problems

    def test_forward_request_boolean_attributes_are_schema_literals(self) -> None:
        policies = sorted((ROOT / "infra/policies").glob("*.xml"))
        checked = 0
        problems = []
        for path in policies:
            text = path.read_text(encoding="utf-8")
            checked += len(ElementTree.fromstring(text).findall(".//forward-request"))
            problems += self._non_literal_forward_booleans(text, path.name)
        self.assertEqual(problems, [])
        self.assertGreaterEqual(checked, 16, "the scan must reach the generated backend forwards")
        # Control: the rejected 2026-09-25 shape is detected by the same check.
        rejected = (
            '<fragment><forward-request buffer-request-body="@(!context.Variables'
            '.GetValueOrDefault&lt;bool&gt;(&quot;noReplay&quot;, false))" /></fragment>'
        )
        self.assertEqual(len(self._non_literal_forward_booleans(rejected, "fixture")), 1)

    def test_fragment_compaction_preserves_code_and_string_bytes(self) -> None:
        source = (
            '<fragment><!-- remove this XML comment -->\n'
            '<set-variable name="fixture" value="@{\n'
            '// keep this C# comment\n'
            'return &quot;&lt;!-- keep this string --&gt;&quot;;\n'
            '}" />\n'
            '<set-body><![CDATA[<!-- keep this literal -->]]></set-body>'
            '</fragment>\n'
        )
        expected = source.replace("<!-- remove this XML comment -->", "")
        self.assertEqual(gateway_generator._without_xml_comments(source), expected)
        self.assertEqual(gateway_generator._without_xml_comments(expected), expected)

    def test_ga_routes_are_generated_from_the_same_realtime_catalog(self) -> None:
        models = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
        generated = gateway_generator.generate_realtime_policy(models, ga=True)
        self.assertEqual(generated, gateway_generator.REALTIME_GA_OUTPUT_PATH.read_text(encoding="utf-8"))
        gateway_generator.validate_realtime_policy(generated, "GA fixture", ga=True)
        root = ElementTree.fromstring(generated)
        routes = root.findall("./inbound/choose/when")
        naming = models["naming"]
        expected = {
            gateway_generator.deployment_name(
                model=model.get("deploymentNameBase", model["name"]), subscription_token=naming["subscriptionToken"],
                region=deployment["region"], sku=deployment["sku"], sku_short=naming["skuShort"],
            ): f"{{{{foundry-{deployment['region']}-realtime-wss-endpoint}}}}/openai/v1/realtime"
            for model in models["catalog"]
            if model["category"] == "realtime" and model.get("runtimeEnabled", True)
            for deployment in model["deployments"]
        }
        self.assertGreater(len(expected), 1)
        self.assertEqual(len(routes), len(expected))
        for route in routes:
            selector = route.find("./set-query-parameter[@name='model']/value").text
            self.assertIn(selector, route.attrib["condition"])
            self.assertIn('GetValueOrDefault("model", "")', route.attrib["condition"])
            self.assertEqual(route.find("set-backend-service").get("base-url"), expected[selector])
        self.assertEqual(root.find("./inbound/choose/otherwise/return-response/set-status").get("code"), "404")

    def test_category_without_a_gateway_surface_fails_generation(self) -> None:
        """A capability the gateway cannot serve must not get a fabricated route.

        `provider_path` falls back to "openai" for any unrecognised api, so a
        category with no real surface silently produced a plausible-looking
        OpenAI backend that could only ever 404. `Cohere-rerank-v4.0-pro` shipped
        that way: deployed in two regions, emitted into the APIM catalog under
        `path: "openai"`, callable by nothing.
        """
        models = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
        models["catalog"].append(
            {
                "name": "Some-rerank-v1",
                "format": "Cohere",
                "category": "rerank",
                "deployments": [
                    {
                        "region": "eastus2",
                        "sku": "GlobalStandard",
                        "capacity": 50,
                        "version": "1",
                    }
                ],
            }
        )
        with self.assertRaises(ValueError) as captured:
            gateway_generator.render_catalog(models)
        self.assertIn("no gateway surface", str(captured.exception))

    def test_every_shipped_category_is_routable(self) -> None:
        models = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
        categories = {model["category"] for model in models["catalog"]}
        self.assertTrue(
            categories <= gateway_generator.ROUTABLE_CATEGORIES,
            f"unroutable categories shipped: "
            f"{sorted(categories - gateway_generator.ROUTABLE_CATEGORIES)}",
        )

    def test_mixed_case_catalog_keys_match_normalized_model_headers(self) -> None:
        models = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
        blocks, _ = gateway_generator.render_catalog(models)
        mai = next(
            block
            for block in blocks
            if 'new JProperty("mai-thinking-1-slurmfactory-eastus2-glbl"' in block
        )
        self.assertIn(
            'new JProperty("deployment", "MAI-Thinking-1-slurmfactory-eastus2-glbl")',
            mai,
        )
        for block in blocks:
            lookup = re.search(r'new JProperty\("([^"]+)", new JObject', block)
            self.assertIsNotNone(lookup)
            assert lookup is not None
            self.assertEqual(lookup.group(1), lookup.group(1).lower())

    def test_mai_uses_its_fixed_chat_completions_backend(self) -> None:
        models = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
        blocks, _ = gateway_generator.render_catalog(models)
        mai = [
            block
            for block in blocks
            if 'new JProperty("mai-thinking-1-' in block
        ]
        self.assertEqual(len(mai), 2)
        for block in mai:
            self.assertIn('new JProperty("path", "mai")', block)
            self.assertIn("-services-endpoint}}", block)
            self.assertNotIn('new JProperty("path", "openai")', block)

        priority = gateway_generator.PRIORITY_POLICY_PATH.read_text(encoding="utf-8")
        self.assertIn('<rewrite-uri template="/v1/chat/completions"', priority)
        self.assertIn(
            'provider base path (`/openai`, `/anthropic`, `/mai`,',
            priority,
        )
        self.assertIn(
            'body["model"] = context.Variables.GetValueOrDefault&lt;string&gt;("selectedDeployment", "")',
            priority,
        )
        self.assertIn('copy-unmatched-params="false"', priority)

    def test_flux_uses_governed_bfl_provider_routes(self) -> None:
        models = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
        blocks, _ = gateway_generator.render_catalog(models)
        flux = [
            block
            for block in blocks
            if re.search(r'new JProperty\("flux[.-]', block, re.IGNORECASE)
        ]
        self.assertEqual(len(flux), 4)
        for model, operation in {
            "FLUX.2-pro": "flux-2-pro",
            "FLUX.2-flex": "flux-2-flex",
        }.items():
            with self.subTest(model=model):
                model_blocks = [
                    block for block in flux
                    if f'new JProperty("{model.lower()}-' in block
                ]
                self.assertEqual(len(model_blocks), 2)
                for block in model_blocks:
                    self.assertIn(
                        'new JProperty("path", "providers/blackforestlabs/v1")',
                        block,
                    )
                    self.assertIn(f'new JProperty("operation", "/{operation}")', block)

        priority = gateway_generator.PRIORITY_POLICY_PATH.read_text(encoding="utf-8")
        self.assertIn('name="backendOperationPath"', priority)
        self.assertIn(
            'name="api-version" exists-action="override"',
            priority,
        )
        self.assertIn("<value>preview</value>", priority)
        self.assertIn("selected.ToLowerInvariant()", priority)

    def test_mai_images_have_catalog_owned_generation_operation(self) -> None:
        models = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
        blocks, _ = gateway_generator.render_catalog(models)
        images = [block for block in blocks if 'new JProperty("mai-image-' in block]
        self.assertEqual(len(images), 2)
        for block in images:
            self.assertIn('new JProperty("path", "mai")', block)
            self.assertIn('new JProperty("operation", "/v1/images/generations")', block)
            self.assertIn(
                'new JProperty("url", "{{foundry-westus-services-endpoint}}")',
                block,
            )
            self.assertNotIn('new JProperty("path", "openai")', block)

        root = ElementTree.parse(gateway_generator.PRIORITY_POLICY_PATH).getroot()
        image_branch = next(
            node
            for node in root.iter("when")
            if "backendOperationPath" in node.attrib.get("condition", "")
            and "/v1/images/generations" in node.attrib["condition"]
        )
        self.assertIn('"mai"', image_branch.attrib["condition"])
        rewrite = image_branch.find("rewrite-uri")
        self.assertIsNotNone(rewrite)
        assert rewrite is not None
        self.assertEqual(rewrite.attrib["template"], "/v1/images/generations")
        self.assertEqual(rewrite.attrib["copy-unmatched-params"], "false")
        body = image_branch.findtext("set-body") or ""
        self.assertIn('"selectedDeployment"', body)
        self.assertIn('body["model"]', body)
        self.assertIn('selected.StartsWith("MAI-Image-2.6"', body)
        self.assertIn('body["web_grounding"] = false', body)
        self.assertIn('body["auto_aspect_ratio"] = false', body)
        self.assertIn('body.Remove("web_grounding")', body)
        self.assertIn('body.Remove("auto_aspect_ratio")', body)

    @staticmethod
    def _deployment_blocks(models: dict, blocks: list[str]) -> dict[str, list[str]]:
        """Each runtime-enabled image model's lookup blocks, keyed by model name."""
        naming = models["naming"]
        out: dict[str, list[str]] = {}
        for model in models["catalog"]:
            if model["category"] != "image" or model.get("runtimeEnabled", True) is False:
                continue
            names = [
                gateway_generator.deployment_name(
                    model=model.get("deploymentNameBase", model["name"]), subscription_token=naming["subscriptionToken"],
                    region=deployment["region"], sku=deployment["sku"],
                    sku_short=naming["skuShort"],
                )
                for deployment in model["deployments"]
            ]
            out[model["name"]] = [
                block for block in blocks
                if any(
                    block.lstrip().startswith(f'new JProperty("{name.lower()}", new JObject(')
                    for name in names
                )
            ]
            assert len(out[model["name"]]) == len(names), model["name"]
        return out

    def test_images_edits_route_is_generated_only_for_image_editing_rows(self) -> None:
        models = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
        blocks, _ = gateway_generator.render_catalog(models)
        both = 'new JProperty("operations", "images/generations images/edits")'
        generation_only = 'new JProperty("operations", "images/generations")'
        by_model = self._deployment_blocks(models, blocks)
        editing = {m["name"] for m in models["catalog"] if m.get("imageEditing") is True}
        self.assertEqual(editing, {
            "gpt-image-1-mini", "gpt-image-1.5", "gpt-image-2",
            "gpt-image-2.5-flare", "gpt-image-2.5-sunburst",
        })
        self.assertTrue(set(by_model) - editing, "fixture needs non-editing image rows")
        for name, model_blocks in by_model.items():
            with self.subTest(model=name):
                for block in model_blocks:
                    rows = block.count('new JProperty("deployment", ')
                    self.assertGreater(rows, 0)
                    if name in editing:
                        self.assertEqual(block.count(both), rows)
                        self.assertNotIn(generation_only, block)
                    else:
                        self.assertEqual(block.count(generation_only), rows)
                        self.assertNotIn("images/edits", block)
        # Rows without a surface-specific allowlist keep path pass-through.
        others = [
            block for block in blocks
            if block not in sum(by_model.values(), [])
            and 'new JProperty("path", "providers/microsoft/v1")' not in block
        ]
        self.assertTrue(others)
        self.assertFalse(any('new JProperty("operations", ' in block for block in others))

        # Paired control on the same document: withdrawing the flag withdraws edits.
        target = next(m for m in models["catalog"] if m["name"] == "gpt-image-2")
        del target["imageEditing"]
        withdrawn, _ = gateway_generator.render_catalog(models)
        for block in self._deployment_blocks(models, withdrawn)["gpt-image-2"]:
            self.assertNotIn("images/edits", block)
            self.assertIn(generation_only, block)

    def test_runtime_disabled_editing_row_gets_no_route_at_all(self) -> None:
        source = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
        for enabled in (True, False):
            with self.subTest(runtimeEnabled=enabled):
                models = json.loads(json.dumps(source))
                target = next(m for m in models["catalog"] if m["name"] == "gpt-image-2.5-sunburst")
                target["runtimeEnabled"] = enabled
                blocks, _ = gateway_generator.render_catalog(models)
                routes = [b for b in blocks if 'new JProperty("gpt-image-2.5-sunburst-' in b]
                self.assertEqual(len(routes), 1 if enabled else 0)
                self.assertEqual(
                    any("images/edits" in b for b in blocks if "gpt-image-2.5-flare-" in b), True,
                )

    def test_misplaced_image_editing_fails_generation(self) -> None:
        for name in ("gpt-5.4", "MAI-Image-2.6", "FLUX.2-pro"):
            with self.subTest(model=name):
                models = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
                next(m for m in models["catalog"] if m["name"] == name)["imageEditing"] = True
                with self.assertRaisesRegex(ValueError, "imageEditing requires an Azure OpenAI image row"):
                    gateway_generator.render_catalog(models)
        for value in ("true", 1, None):
            with self.subTest(value=value):
                models = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
                next(m for m in models["catalog"] if m["name"] == "gpt-image-2")["imageEditing"] = value
                with self.assertRaisesRegex(ValueError, "imageEditing must be a Boolean"):
                    gateway_generator.render_catalog(models)

    def test_operation_allowlist_is_enforced_before_any_rewrite_or_send(self) -> None:
        root = ElementTree.parse(gateway_generator.PRIORITY_POLICY_PATH).getroot()
        inbound = root.find("inbound")
        self.assertIsNotNone(inbound)
        assert inbound is not None
        children = list(inbound)
        allowed = next(
            index for index, node in enumerate(children)
            if node.tag == "set-variable" and node.get("name") == "operationAllowed"
        )
        expression = children[allowed].get("value") or ""
        self.assertIn('first?.Value<string>("operations")', expression)
        self.assertIn('MatchedParameters.GetValueOrDefault("path", "")', expression)
        self.assertIn("StringComparison.OrdinalIgnoreCase", expression)
        refusal = next(
            node for node in inbound.iter("when")
            if "operationAllowed" in node.get("condition", "")
        )
        self.assertEqual(refusal.find("./return-response/set-status").get("code"), "404")
        self.assertIn("operation_not_allowed", refusal.findtext("./return-response/set-body") or "")
        # The refusal sits in the inbound phase, before the backend retry loop
        # performs any rewrite-uri, set-body or forward-request.
        self.assertEqual(
            [node.tag for node in inbound.iter() if node.tag in {"rewrite-uri", "forward-request"}],
            [],
        )
        fragment = (ROOT / "infra/policies/simplel7proxy_inbound_post_32.xml").read_text(encoding="utf-8")
        self.assertIn('name="operationAllowed"', fragment)
        self.assertIn("operation_not_allowed", fragment)

    def test_video_generation_has_no_desired_deployments_or_gateway_surface(self) -> None:
        models = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
        self.assertFalse(any(row["category"] == "video" for row in models["catalog"]))
        self.assertNotIn("sora-2", {row["name"] for row in models["catalog"]})
        inventory = load_script("video_retirement_inventory", ROOT / "scripts/check-model-availability.py")
        requirements = inventory.catalog_requirements(models)
        desired = [row for rows in requirements.values() for row in rows]
        self.assertTrue(any(row["name"] == "gpt-5.4" for row in desired))
        self.assertFalse(any(row["name"] == "sora-2" for row in desired))
        self.assertNotIn("video", gateway_generator.ROUTABLE_CATEGORIES)
        blocks, _ = gateway_generator.render_catalog(models)
        self.assertTrue(any('new JProperty("gpt-5.4-' in block for block in blocks))
        self.assertNotIn("sora-2-", "".join(blocks))
        for path in (
            gateway_generator.PRIORITY_POLICY_PATH,
            *gateway_generator.PRIORITY_OUTPUT_PATHS,
            *gateway_generator.CATALOG_OUTPUT_PATHS,
        ):
            self.assertNotIn("/videos", path.read_text(encoding="utf-8"), str(path))
        unsupported = json.loads(json.dumps(models))
        unsupported["catalog"][0]["category"] = "video"
        with self.assertRaisesRegex(ValueError, "video"):
            gateway_generator.render_catalog(unsupported)

    def test_runtime_disabled_rows_keep_inventory_but_get_no_http_route(self) -> None:
        source = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
        row = next(model for model in source["catalog"] if model["name"] == "gpt-5.4")
        route_prefix = f'new JProperty("{row["name"]}-{source["naming"]["subscriptionToken"]}-'
        original_deployments = json.loads(json.dumps(row["deployments"]))
        self.assertTrue(original_deployments)
        for enabled in (False, True):
            with self.subTest(runtimeEnabled=enabled):
                models = json.loads(json.dumps(source))
                target = next(m for m in models["catalog"] if m["name"] == row["name"])
                target["runtimeEnabled"] = enabled
                blocks, _ = gateway_generator.render_catalog(models)
                routes = [block for block in blocks if route_prefix in block]
                self.assertEqual(len(routes), len(original_deployments) if enabled else 0)
                self.assertEqual(target["deployments"], original_deployments)
                self.assertTrue(any('new JProperty("gpt-5.6-' in block for block in blocks))
        shards = "".join(
            path.read_text(encoding="utf-8")
            for path in gateway_generator.CATALOG_OUTPUT_PATHS
        )
        self.assertIn("gpt-5.4-", shards)

    def test_runtime_enabled_must_be_a_boolean(self) -> None:
        for value in ("false", 0, 1, None, "true"):
            with self.subTest(value=value):
                models = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
                next(m for m in models["catalog"] if m["name"] == "gpt-5.4")["runtimeEnabled"] = value
                with self.assertRaisesRegex(ValueError, "runtimeEnabled must be a Boolean"):
                    gateway_generator.render_catalog(models)

    def test_retry_loop_preserves_request_local_throttle_state(self) -> None:
        root = ElementTree.parse(gateway_generator.PRIORITY_POLICY_PATH).getroot()
        backend = root.find("backend")
        self.assertIsNotNone(backend)
        assert backend is not None
        self.assertEqual(
            list(backend.iter("cache-lookup-value")),
            [],
            "retry cycles must not replace request-local throttle state with an "
            "eventually-consistent cache read",
        )

    def test_mistral_document_models_share_governed_ocr_route(self) -> None:
        models = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
        blocks, _ = gateway_generator.render_catalog(models)
        mistral = [
            block
            for block in blocks
            if 'new JProperty("mistral-' in block
            and (
                "document-ai-2512" in block
                or "ocr-4-0" in block
            )
        ]
        self.assertEqual(len(mistral), 4)
        for block in mistral:
            self.assertIn(
                'new JProperty("path", "providers/mistral/azure")',
                block,
            )
            self.assertIn('new JProperty("operation", "/ocr")', block)

        priority = gateway_generator.PRIORITY_POLICY_PATH.read_text(encoding="utf-8")
        self.assertIn(
            "&quot;providers/mistral/azure&quot;",
            priority,
        )
        self.assertIn("<value>2024-05-01-preview</value>", priority)

    def test_anthropic_models_use_the_messages_backend_only(self) -> None:
        models = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
        blocks, _ = gateway_generator.render_catalog(models)
        claude = [
            block
            for block in blocks
            if 'new JProperty("claude-' in block
        ]
        self.assertEqual(len(claude), 9)
        for block in claude:
            self.assertIn('new JProperty("path", "anthropic")', block)
            self.assertNotIn('new JProperty("path", "openai")', block)
            self.assertIn('new JProperty("url", "{{claude-target-endpoint}}")', block)
            self.assertIn('new JProperty("auth", "CLAUDE_FEDERATED")', block)
            self.assertNotIn("{{foundry-", block)

        non_claude = next(
            block for block in blocks if 'new JProperty("gpt-5.4-' in block
        )
        self.assertIn('new JProperty("path", "openai")', non_claude)

    def test_anthropic_auth_and_path_are_server_owned(self) -> None:
        setup = gateway_generator.TEMPLATE_PATH.read_text(encoding="utf-8")
        priority = gateway_generator.PRIORITY_POLICY_PATH.read_text(encoding="utf-8")
        self.assertIn("/ai.azure.com", setup)
        self.assertIn('providerPath, &quot;anthropic&quot;', setup)
        self.assertIn(
            'rawUrl + &quot;/&quot; + rawPath',
            setup,
            "provider path must be part of the set-backend-service base URL",
        )
        self.assertIn("<rewrite-uri template=\"/v1/messages\"", priority)
        self.assertIn('name="anthropic-version" exists-action="override"', priority)
        self.assertIn("<value>2023-06-01</value>", priority)
        self.assertIn('copy-unmatched-params="false"', priority)

    def test_backend_labels_are_unique_within_every_deployment_block(self) -> None:
        """A duplicate backend label is a production outage, not a cosmetic clash.

        Each label becomes a JSON *property name* in the APIM catalog. Newtonsoft
        throws `Can not add property EASTUS2 ... Property with the same name
        already exists` when the expression runs, so APIM answers 500
        (`ExpressionValueEvaluationFailure`) for **every** request through the
        gateway -- chat and embeddings alike -- and SimpleL7Proxy's circuit
        breaker then reports "No active hosts".

        This happened. Adding DataZoneStandard deployments gave 28 model/region
        pairs two deployments in the same region, the label was the region alone,
        and the collision took the whole model plane down. Nothing caught it:
        `--check` only proves the generated file matches its source, and the
        policy is *syntactically* valid C# so the APIM compiler harness accepts
        it too. Only executing a real request finds it.
        """
        models = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
        blocks, _ = gateway_generator.render_catalog(models)
        for block in blocks:
            deployment = re.search(r'new JProperty\("([^"]+)", new JObject', block)
            self.assertIsNotNone(deployment)
            assert deployment is not None
            labels = re.findall(r'new JProperty\("([A-Z0-9]+)", new JObject', block)
            self.assertEqual(
                sorted(labels),
                sorted(set(labels)),
                f"duplicate backend label in the block for {deployment.group(1)}",
            )

    def test_generator_rejects_colliding_labels(self) -> None:
        """The guard must fire, not just happen to be satisfied today."""
        models = {
            "naming": {"subscriptionToken": "tok", "skuShort": {"GlobalStandard": "glbl"}},
            "regions": {"eastus2": {"dataZone": "US"}},
            "catalog": [
                {
                    "name": "m",
                    "category": "chat",
                    # Two GlobalStandard deployments in one region: same label twice.
                    "deployments": [
                        {"region": "eastus2", "sku": "GlobalStandard"},
                        {"region": "eastus2", "sku": "GlobalStandard"},
                    ],
                }
            ],
        }
        with self.assertRaises(ValueError) as caught:
            gateway_generator.render_catalog(models)
        self.assertIn("labels collide", str(caught.exception))

    def test_failover_never_leaves_the_requested_residency(self) -> None:
        """A non-global deployment must not fail over outside its own SKU/zone.

        The residency ladder promises that a `DataZoneStandard` request stays in
        its data zone. Listing a `GlobalStandard` deployment as a failover
        backend would quietly serve that request from anywhere the moment the
        first backend hiccuped -- a residency breach with no signal, which is
        worse than an error.
        """
        models = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
        regions = models["regions"]
        blocks, _ = gateway_generator.render_catalog(models)
        sku_short = models["naming"]["skuShort"]
        global_suffix = sku_short["GlobalStandard"]

        for block in blocks:
            requested = re.search(r'new JProperty\("([^"]+)", new JObject', block)
            assert requested is not None
            name = requested.group(1)
            suffix = name.rsplit("-", 1)[-1]
            backends = re.findall(r'new JProperty\("deployment", "([^"]+)"', block)
            if suffix == global_suffix:
                continue
            for backend in backends:
                self.assertEqual(
                    backend.rsplit("-", 1)[-1],
                    suffix,
                    f"{name} may fail over to {backend}, which changes residency",
                )
            # And within the same data zone.
            requested_zone = next(
                regions[r]["dataZone"] for r in regions if f"-{r}-" in name
            )
            for backend in backends:
                backend_zone = next(
                    regions[r]["dataZone"] for r in regions if f"-{r}-" in backend
                )
                self.assertEqual(
                    backend_zone,
                    requested_zone,
                    f"{name} may fail over to {backend}, crossing data zones",
                )

    def test_global_deployments_still_fail_over_across_regions(self) -> None:
        """Non-vacuity control.

        Without this, grouping candidates too tightly would satisfy every
        assertion above by giving each deployment exactly one backend and
        silently removing all redundancy.
        """
        models = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
        blocks, _ = gateway_generator.render_catalog(models)
        global_suffix = models["naming"]["skuShort"]["GlobalStandard"]
        multi = 0
        for block in blocks:
            requested = re.search(r'new JProperty\("([^"]+)", new JObject', block)
            assert requested is not None
            if requested.group(1).rsplit("-", 1)[-1] != global_suffix:
                continue
            if len(re.findall(r'new JProperty\("deployment", "', block)) > 1:
                multi += 1
        self.assertGreater(
            multi, 0, "no GlobalStandard deployment has a cross-region failover left"
        )

    def test_new_ga_rows_route_through_residency_preserving_openai_backends(self) -> None:
        """The 2026-09 GA rows reach their own regional deployment first.

        From the same generated catalog, GlobalStandard keeps its cross-region
        failover while DataZoneStandard stays on its single in-zone deployment.
        """
        models = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
        naming = models["naming"]
        blocks, _ = gateway_generator.render_catalog(models)
        by_key = {}
        for block in blocks:
            key = re.search(r'new JProperty\("([^"]+)", new JObject', block)
            assert key is not None
            by_key[key.group(1)] = block
        timeouts = {
            "gpt-6-sol": "120", "gpt-6-luna": "120", "gpt-5.5": "120",
            "gpt-image-2.5-flare": "240", "gpt-image-2.5-sunburst": "240",
        }
        checked = {"GlobalStandard": 0, "DataZoneStandard": 0}
        for model in models["catalog"]:
            if model["name"] not in timeouts:
                continue
            global_regions = {
                row["region"] for row in model["deployments"] if row["sku"] == "GlobalStandard"
            }
            for deployment in model["deployments"]:
                region = deployment["region"]
                name = gateway_generator.deployment_name(
                    model=model.get("deploymentNameBase", model["name"]), subscription_token=naming["subscriptionToken"],
                    region=region, sku=deployment["sku"], sku_short=naming["skuShort"],
                )
                block = by_key[name.lower()]
                backends = re.findall(r'new JProperty\("deployment", "([^"]+)"\)', block)
                urls = re.findall(r'new JProperty\("url", "([^"]+)"\)', block)
                priorities = re.findall(r'new JProperty\("priority", (\d+)\)', block)
                self.assertEqual((backends[0], urls[0], priorities[0]), (
                    name, f"{{{{foundry-{region}-endpoint}}}}", "1",
                ))
                paths = re.findall(r'new JProperty\("path", "([^"]+)"\)', block)
                self.assertEqual(paths, ["openai"] * len(backends))
                self.assertNotIn('new JProperty("operation"', block)
                self.assertEqual(
                    set(re.findall(r'new JProperty\("timeout", (\d+)\)', block)),
                    {timeouts[model["name"]]},
                )
                if deployment["sku"] == "GlobalStandard" and len(global_regions) > 1:
                    # Multi-region GlobalStandard rows fail over to the other region.
                    self.assertEqual(len(backends), 2, name)
                    self.assertEqual(priorities, ["1", "2"])
                    self.assertNotEqual(urls[1], urls[0])
                else:
                    # Data Zone rows, and GlobalStandard models deployed in one region
                    # (gpt-image-2.5 fits only one replica in its shared global quota),
                    # route to their own deployment only; no route is invented.
                    self.assertEqual(backends, [name])
                checked[deployment["sku"]] += 1
        self.assertEqual(checked, {"GlobalStandard": 8, "DataZoneStandard": 6})

    def test_astra_us_zone_row_keeps_one_in_zone_backend(self) -> None:
        """Astra's eastus2 DataZoneStandard row never fails over across regions.

        Control: the same model's GlobalStandard rows, from the same generated
        catalog, keep their two-region failover.
        """
        models = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
        naming = models["naming"]
        blocks, _ = gateway_generator.render_catalog(models)
        by_key = {}
        for block in blocks:
            key = re.search(r'new JProperty\("([^"]+)", new JObject', block)
            assert key is not None
            by_key[key.group(1)] = block
        astra = next(model for model in models["catalog"] if model["name"] == "gpt-6-astra")
        seen = []
        for deployment in astra["deployments"]:
            region = deployment["region"]
            name = gateway_generator.deployment_name(
                model=astra["name"], subscription_token=naming["subscriptionToken"],
                region=region, sku=deployment["sku"], sku_short=naming["skuShort"],
            )
            block = by_key[name.lower()]
            backends = re.findall(r'new JProperty\("deployment", "([^"]+)"\)', block)
            urls = re.findall(r'new JProperty\("url", "([^"]+)"\)', block)
            self.assertEqual((backends[0], urls[0]), (name, f"{{{{foundry-{region}-endpoint}}}}"))
            if deployment["sku"] == "DataZoneStandard":
                self.assertEqual(backends, [name])
            else:
                self.assertEqual(len(backends), 2, name)
                self.assertNotEqual(urls[1], urls[0])
            seen.append((region, deployment["sku"]))
        self.assertEqual(seen, [
            ("eastus2", "GlobalStandard"),
            ("eastus2", "DataZoneStandard"),
            ("swedencentral", "GlobalStandard"),
        ])

    def test_policy_fragments_normalize_crlf_before_hashing_and_storage(
        self,
    ) -> None:
        gateway = (ROOT / "infra/modules/gateway.bicep").read_text(encoding="utf-8")

        self.assertIn(
            "var normalizedModelPolicyFragmentDefinitions = [for definition in modelPolicyFragmentDefinitions:",
            gateway,
        )
        self.assertIn(
            r"value: replace(definition.value, '\r\n', '\n')",
            gateway,
        )
        self.assertIn(
            "reduce(\n  normalizedModelPolicyFragmentDefinitions,",
            gateway,
        )
        # One fragment loop: the shared Basic v2 plane. This was 2 while the
        # retired Consumption service ran alongside it as a rollback plane.
        self.assertEqual(
            1,
            gateway.count(
                "for definition in normalizedModelPolicyFragmentDefinitions"
            ),
        )
        self.assertNotIn(
            "reduce(\n  modelPolicyFragmentDefinitions,",
            gateway,
        )
        self.assertNotIn(
            "for definition in modelPolicyFragmentDefinitions: {\n  parent:",
            gateway,
        )

        lf_value = "<fragment>\n  <set-header />\n</fragment>\n"
        crlf_value = lf_value.replace("\n", "\r\n")
        self.assertEqual(lf_value, lf_value.replace("\r\n", "\n"))
        self.assertEqual(lf_value, crlf_value.replace("\r\n", "\n"))

    def test_generated_fragment_is_current_and_well_formed(self) -> None:
        expected, expected_catalog_fragments = (
            gateway_generator.generate_endpoint_policies()
        )
        output = (
            ROOT / "infra/policies/simplel7proxy-endpoints.xml"
        ).read_text(encoding="utf-8")
        self.assertEqual(output, expected)
        gateway_generator.validate_policy_fragment(
            output, "infra/policies/simplel7proxy-endpoints.xml"
        )
        for path, catalog_expected in zip(
            gateway_generator.CATALOG_OUTPUT_PATHS,
            expected_catalog_fragments,
            strict=True,
        ):
            catalog_output = path.read_text(encoding="utf-8")
            self.assertEqual(catalog_output, catalog_expected)
            gateway_generator.validate_policy_fragment(
                catalog_output, str(path.relative_to(ROOT))
            )
        ElementTree.parse(ROOT / "infra/policies/simplel7proxy-priority-retry.xml")
        gateway_generator.validate_policy_expressions(
            (
                ROOT / "infra/policies/simplel7proxy-priority-retry.xml"
            ).read_text(encoding="utf-8"),
            "infra/policies/simplel7proxy-priority-retry.xml",
        )
        priority_expected, priority_fragments = (
            gateway_generator.generate_priority_policies()
        )
        priority_output = gateway_generator.PRIORITY_OUTPUT_PATH.read_text(
            encoding="utf-8"
        )
        self.assertEqual(priority_output, priority_expected)
        gateway_generator.validate_policy_expressions(
            priority_output,
            str(gateway_generator.PRIORITY_OUTPUT_PATH.relative_to(ROOT)),
        )
        self.assertLessEqual(
            len(priority_output.encode("utf-8")),
            gateway_generator.APIM_API_POLICY_MAX_BYTES,
        )
        attempts_output = gateway_generator.ATTEMPTS_OUTPUT_PATH.read_text(encoding="utf-8")
        self.assertEqual(attempts_output, gateway_generator.generate_attempts_policy(priority_output))
        gateway_generator.validate_policy_expressions(attempts_output, "attempts-v1-policy.xml")
        self.assertLessEqual(len(attempts_output.encode("utf-8")), gateway_generator.APIM_API_POLICY_MAX_BYTES)
        attempts = ElementTree.fromstring(attempts_output)
        self.assertEqual(attempts.findall(".//base"), [])
        self.assertEqual(
            [node.get("fragment-id") for node in attempts.findall(".//include-fragment")],
            [node.get("fragment-id") for node in ElementTree.fromstring(priority_output).findall(".//include-fragment")],
        )
        inbound = list(attempts.find("inbound"))
        self.assertEqual(inbound[0].get("name"), "attemptsV1Path")
        self.assertEqual(inbound[1].tag, "choose")
        self.assertEqual(inbound[2].get("fragment-id"), "simplel7proxy_inbound_pre_32")
        rollback_policy = (
            ROOT / "infra/policies/simplel7proxy-rollback-policy.xml"
        ).read_text(encoding="utf-8")
        ElementTree.fromstring(rollback_policy)
        gateway_generator.validate_policy_expressions(
            rollback_policy,
            "infra/policies/simplel7proxy-rollback-policy.xml",
        )
        self.assertLessEqual(
            len(rollback_policy.encode("utf-8")),
            gateway_generator.APIM_API_POLICY_MAX_BYTES,
        )
        for path, fragment_expected in zip(
            gateway_generator.PRIORITY_OUTPUT_PATHS,
            priority_fragments,
            strict=True,
        ):
            fragment_output = path.read_text(encoding="utf-8")
            self.assertEqual(fragment_output, fragment_expected)
            gateway_generator.validate_policy_fragment(
                fragment_output,
                str(path.relative_to(ROOT)),
            )
            self.assertNotIn("<base", fragment_output)
        realtime_models = json.loads(
            (ROOT / "infra/models.json").read_text(encoding="utf-8")
        )
        realtime_expected = gateway_generator.generate_realtime_policy(realtime_models)
        realtime_output = (
            ROOT / "infra/policies/realtime-routing.xml"
        ).read_text(encoding="utf-8")
        self.assertEqual(realtime_output, realtime_expected)
        ElementTree.fromstring(realtime_output)
        gateway_generator.validate_policy_expressions(
            realtime_output, "infra/policies/realtime-routing.xml"
        )
        gateway_generator.validate_realtime_policy(
            realtime_output, "infra/policies/realtime-routing.xml"
        )

    def test_catalog_expressions_stay_below_apim_limit(self) -> None:
        output, catalog_fragments = gateway_generator.generate_endpoint_policies()
        roots = [
            ElementTree.fromstring(fragment)
            for fragment in (*catalog_fragments, output)
        ]
        catalog_expressions = [
            element.attrib["value"]
            for root in roots
            for element in root.findall("set-variable")
            if element.attrib.get("name", "").startswith("backendCatalog")
        ]
        self.assertEqual(
            len(catalog_expressions),
            gateway_generator.CATALOG_FRAGMENT_COUNT + 1,
        )
        self.assertTrue(
            all(
                len(expression) < gateway_generator.APIM_EXPRESSION_MAX_CHARS
                for expression in catalog_expressions
            )
        )

    def test_every_generated_fragment_stays_below_compiler_ceiling(self) -> None:
        setup_fragment, catalog_fragments = (
            gateway_generator.generate_endpoint_policies()
        )
        for fragment in (*catalog_fragments, setup_fragment):
            self.assertLessEqual(
                len(fragment.encode("utf-8")),
                gateway_generator.APIM_FRAGMENT_COMPILER_SAFE_BYTES,
            )
            self.assertLessEqual(
                len(html.unescape(fragment).encode("utf-8")),
                gateway_generator.APIM_FRAGMENT_COMPILER_SAFE_BYTES,
            )

    def test_catalog_fragment_count_matches_bicep_and_compiler_script(self) -> None:
        """Pin the shard count across the three files that must agree.

        CATALOG_FRAGMENT_COUNT lives in Python, but Bicep's loadTextContent needs
        literal paths and the compiler smoke-test script hardcodes its own list,
        so neither can import the constant. Bicep deploys only the fragments it
        names: if the generator emitted more shards than gateway.bicep lists, the
        models in the extra shards would vanish from gateway routing silently —
        no build error, no deploy error, just requests failing to resolve a
        backend. This test is the only thing standing between that and prod.
        """
        count = gateway_generator.CATALOG_FRAGMENT_COUNT

        gateway = (ROOT / "infra/modules/gateway.bicep").read_text(encoding="utf-8")
        compiler = (ROOT / "scripts/test-apim-policy-compiler.ps1").read_text(
            encoding="utf-8"
        )

        for index in range(count):
            path_ref = f"simplel7proxy-endpoints-catalog-{index}.xml"
            fragment_id = f"endpoint_selection_catalog_{index}_32"
            self.assertIn(
                f"loadTextContent('../policies/{path_ref}')",
                gateway,
                f"gateway.bicep does not load catalog shard {index}",
            )
            self.assertIn(
                fragment_id,
                gateway,
                f"gateway.bicep does not declare fragment {fragment_id}",
            )
            self.assertIn(
                f"infra/policies/{path_ref}",
                compiler,
                f"test-apim-policy-compiler.ps1 does not cover catalog shard {index}",
            )

        # And nothing beyond the configured count, so lowering the constant can
        # never leave an orphaned reference to a file the generator stopped writing.
        self.assertNotIn(f"simplel7proxy-endpoints-catalog-{count}.xml", gateway)
        self.assertNotIn(f"simplel7proxy-endpoints-catalog-{count}.xml", compiler)
        self.assertEqual(
            count,
            gateway.count("simplel7proxy-endpoints-catalog-"),
            "gateway.bicep catalog shard references do not match "
            "CATALOG_FRAGMENT_COUNT",
        )

    def test_catalog_has_headroom_before_the_next_shard_is_required(self) -> None:
        """Fail while there is still room to add models, not after.

        chunk_catalog packs greedily, so the last shard is the only one with
        slack. Once every shard is full the next catalog addition raises in
        render_catalog_fragments, which is correct but arrives at the worst
        moment — mid-change, with the three-file edit above still to do. Warn
        early instead by requiring at least one spare shard.
        """
        models = json.loads(gateway_generator.MODELS_PATH.read_text(encoding="utf-8"))
        blocks, _ = gateway_generator.render_catalog(models)
        used = len(gateway_generator.chunk_catalog(blocks))
        self.assertLess(
            used,
            gateway_generator.CATALOG_FRAGMENT_COUNT,
            f"the catalog now fills all {used} configured shards. Raise "
            "CATALOG_FRAGMENT_COUNT in scripts/gen-gateway-policy.py and add the "
            "matching entries to infra/modules/gateway.bicep and "
            "scripts/test-apim-policy-compiler.ps1 before adding more models.",
        )

    def test_priority_splitter_rejects_lossy_inbound_order(self) -> None:
        source = (
            ROOT / "infra/policies/simplel7proxy-priority-retry.xml"
        ).read_text(encoding="utf-8")
        cases = {
            "base policy must be the first": source.replace(
                "<inbound>\n\t\t<base />",
                '<inbound>\n\t\t<set-header name="before-base" '
                'exists-action="override"><value>x</value></set-header>\n'
                "\t\t<base />",
                1,
            ),
            "fragment chain must be contiguous": source.replace(
                '<include-fragment fragment-id="endpoint_selection_catalog_1_32" />',
                '<include-fragment fragment-id="endpoint_selection_catalog_1_32" />'
                '\n\t\t<set-header name="interleaved" exists-action="override">'
                "<value>x</value></set-header>",
                1,
            ),
        }
        for expected_error, malformed in cases.items():
            with self.subTest(expected_error=expected_error):
                with tempfile.TemporaryDirectory() as temp_dir:
                    path = Path(temp_dir) / "priority.xml"
                    path.write_text(malformed, encoding="utf-8")
                    with (
                        patch.object(
                            gateway_generator,
                            "PRIORITY_POLICY_PATH",
                            path,
                        ),
                        self.assertRaisesRegex(ValueError, expected_error),
                    ):
                        gateway_generator.generate_priority_policies()

    def test_policy_validator_rejects_unterminated_csharp_string(self) -> None:
        malformed = (
            '<fragment><set-variable name="broken" '
            'value="@(&quot;unterminated)" /></fragment>'
        )
        ElementTree.fromstring(malformed)
        with self.assertRaisesRegex(ValueError, "unterminated string literal"):
            gateway_generator.validate_policy_expressions(
                malformed, "malformed-policy.xml"
            )

    def test_policy_validator_rejects_oversized_expression(self) -> None:
        oversized = (
            '<fragment><set-variable name="oversized" value="@(&quot;'
            + ("x" * gateway_generator.APIM_EXPRESSION_MAX_CHARS)
            + '&quot;)" /></fragment>'
        )
        ElementTree.fromstring(oversized)
        with self.assertRaisesRegex(ValueError, "APIM requires"):
            gateway_generator.validate_policy_expressions(
                oversized, "oversized-policy.xml"
            )

    def test_policy_validator_rejects_jobject_index_initializers(self) -> None:
        policy = (
            '<fragment><set-variable name="unsupported" '
            'value="@{ return new JObject { [&quot;key&quot;] = 1 }; }" />'
            "</fragment>"
        )
        with self.assertRaisesRegex(ValueError, "JObject index initializers"):
            gateway_generator.validate_policy_fragment(
                policy, "unsupported-initializer.xml"
            )

    def test_fragment_validator_rejects_literal_uri_tokens(self) -> None:
        policy = (
            '<fragment><set-variable name="unsupported" '
            'value="@{ return &quot;https://example.com&quot;; }" />'
            "</fragment>"
        )
        with self.assertRaisesRegex(ValueError, "literal '://'"):
            gateway_generator.validate_policy_fragment(
                policy, "unsupported-uri.xml"
            )

    def test_policy_validator_checks_interpolation_delimiters(self) -> None:
        malformed_expressions = (
            '@{ return $&quot;broken {context.RequestId&quot;; }',
            '@{ return $&quot;broken {context.RequestId)&quot;; }',
        )
        for expression in malformed_expressions:
            with self.subTest(expression=expression):
                malformed = (
                    '<fragment><set-variable name="broken" value="'
                    + expression
                    + '" /></fragment>'
                )
                ElementTree.fromstring(malformed)
                with self.assertRaisesRegex(
                    ValueError, "unmatched|unterminated"
                ):
                    gateway_generator.validate_policy_expressions(
                        malformed, "malformed-interpolation.xml"
                    )

    def test_only_runtime_enabled_catalog_deployments_are_allowlisted(self) -> None:
        models = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
        fragment = "\n".join(
            path.read_text(encoding="utf-8")
            for path in gateway_generator.CATALOG_OUTPUT_PATHS
        )
        naming = models["naming"]
        disabled = 0
        for model in models["catalog"]:
            enabled = gateway_generator.runtime_enabled(model)
            disabled += not enabled
            for deployment in model["deployments"]:
                name = gateway_generator.deployment_name(
                    model=model.get("deploymentNameBase", model["name"]),
                    subscription_token=naming["subscriptionToken"],
                    region=deployment["region"],
                    sku=deployment["sku"],
                    sku_short=naming["skuShort"],
                )
                if not enabled:
                    # Runtime-disabled inventory keeps its deployments but no route.
                    self.assertNotIn(name.lower(), fragment.lower())
                    continue
                self.assertIn(name, fragment)
                endpoint = "services-endpoint" if model.get("api") in {"mai", "decision"} else "endpoint"
                url = (
                    "{{claude-target-endpoint}}"
                    if model.get("deploymentTarget") == "external-claude"
                    else f"{{{{foundry-{deployment['region']}-{endpoint}}}}}"
                )
                self.assertIn(
                    url, fragment
                )
        self.assertGreater(disabled, 0)

    def test_retry_contract_and_regional_rewrite_are_present(self) -> None:
        policy = (
            ROOT / "infra/policies/simplel7proxy-priority-retry.xml"
        ).read_text(encoding="utf-8")
        self.assertIn('name="S7PREQUEUE"', policy)
        self.assertIn('name="retry-after-ms"', policy)
        self.assertIn('name="backendRelativePath"', policy)
        self.assertIn('name="selectedDeployment"', policy)
        self.assertIn("model_not_allowed", policy)
        self.assertIn("model_path_mismatch", policy)
        fragment = (
            ROOT / "infra/policies/simplel7proxy-endpoints.xml"
        ).read_text(encoding="utf-8")
        self.assertIn(
            "catalog[&quot;DEFAULT&quot;] as JObject ?? new JObject()",
            fragment,
        )

    def test_a_malformed_400_is_a_permanent_error(self) -> None:
        """A 400 must not be retried, throttle a backend, or become a 429.

        The classifier used to call *every* 400 a temporary error. The intent was
        narrow: an Azure OpenAI ``context_length_exceeded`` 400 really is worth
        retrying, because it depends on which backend the request landed on (a PTU
        deployment with a smaller window), and the retry loop deliberately skips
        PTU backends once ``contextWindowExceeded`` is set.

        Widening that to all 400s meant a merely malformed request (an unsupported
        ``reasoning_effort`` value, say) was retried twice, parked a perfectly
        healthy backend for 10 seconds for every other caller in the region, and
        came back to the client as ``429 Requeue Message`` with an EMPTY body, so
        the provider's own explanation of what was wrong was destroyed. The proxy
        then honoured the 429 and retried across backends, multiplying the cost of
        a request that could never succeed.
        """
        for path in (
            ROOT / "infra/policies/simplel7proxy-priority-retry.xml",
            ROOT / "infra/policies/simplel7proxy_backend_32.xml",
        ):
            text = path.read_text(encoding="utf-8")
            root = ElementTree.fromstring(text)
            setters = {
                el.get("name"): (el.get("value") or "")
                for el in root.iter("set-variable")
            }

            temp = setters.get("isTempError")
            self.assertIsNotNone(temp, f"{path.name} no longer classifies isTempError")
            assert temp is not None
            # The bug was the bare `statusCode == 400` disjunct.
            self.assertNotRegex(
                temp.replace(" ", ""),
                r"\|\|statusCode==400\|\|",
                f"{path.name}: every 400 is classified as a temporary error again",
            )
            self.assertIn(
                "isRetryableBadRequest",
                temp,
                f"{path.name}: isTempError must gate 400 on the context-length check",
            )
            # The legitimate case must still be retryable.
            self.assertIn("statusCode == 400", temp)

            gate = setters.get("isRetryableBadRequest")
            self.assertIsNotNone(
                gate, f"{path.name} lost the retryable-400 classification"
            )
            assert gate is not None
            self.assertIn("context_length_exceeded", gate)

            perm = setters.get("isPermError")
            self.assertIsNotNone(perm)
            assert perm is not None
            # >= 400, not > 400: a malformed 400 that is neither temp nor perm
            # leaves RetryRemaining true and the retry loop comes straight back.
            self.assertIn(
                "statusCode >= 400",
                perm,
                f"{path.name}: a malformed 400 is neither temporary nor permanent, "
                "so it would still be retried",
            )

    def test_the_context_length_rule_is_defined_exactly_once(self) -> None:
        """The retry decision and the PTU skip must read the same answer.

        Two copies of the "is this 400 a context-length error" body parse could
        disagree about the same response, retrying on a backend the skip logic
        had already ruled out.
        """
        path = ROOT / "infra/policies/simplel7proxy-priority-retry.xml"
        root = ElementTree.fromstring(path.read_text(encoding="utf-8"))
        # Parse rather than grep the raw text: ElementTree drops comments, so
        # prose explaining the rule is not miscounted as a second definition.
        definitions = [
            el.get("name")
            for el in root.iter("set-variable")
            if "context_length_exceeded" in (el.get("value") or "")
        ]
        self.assertEqual(
            definitions,
            ["isRetryableBadRequest"],
            "the context-length rule must be evaluated in exactly one place",
        )

    def test_a_malformed_400_does_not_throttle_the_backend(self) -> None:
        """Throttling parks a backend for all callers; only backend health may do it."""
        for path in (
            ROOT / "infra/policies/simplel7proxy-priority-retry.xml",
            ROOT / "infra/policies/simplel7proxy_backend_32.xml",
        ):
            text = path.read_text(encoding="utf-8")
            flat = " ".join(text.split())
            self.assertNotIn(
                "new[] { 429, 408, 400 }",
                flat,
                f"{path.name}: an unqualified 400 still parks a healthy backend",
            )

    def test_a_permanent_error_returns_the_upstream_body(self) -> None:
        """<return-response> replaces the response, so an absent <set-body> returns nothing.

        Verified live: before this, a 400 from Foundry reached the caller as
        ``400 Permanent Error`` with ``Content-Length: 0`` -- correct status, zero
        diagnostic. The provider's body is the only place the actual reason lives
        (which parameter, which value, which content-filter category), so dropping
        it makes every terminal 4xx unactionable from the app.
        """
        for path in (
            ROOT / "infra/policies/simplel7proxy-priority-retry.xml",
            ROOT / "infra/policies/simplel7proxy_backend_32.xml",
        ):
            text = path.read_text(encoding="utf-8")
            root = ElementTree.fromstring(text)
            perm_responses = [
                node
                for node in root.iter("return-response")
                if (node.find("set-status") is not None)
                and node.find("set-status").get("reason") == "Permanent Error"
            ]
            self.assertTrue(
                perm_responses,
                f"{path.name}: no permanent-error return-response found",
            )
            for node in perm_responses:
                body = node.find("set-body")
                self.assertIsNotNone(
                    body,
                    f"{path.name}: permanent-error response has no <set-body>, so it "
                    "returns Content-Length: 0 and destroys the provider's diagnostic",
                )
                self.assertIn(
                    "preserveContent: true",
                    (body.text or ""),
                    f"{path.name}: the upstream body must be read with preserveContent",
                )

    def test_tokenprocessor_is_only_set_for_text_response_bodies(self) -> None:
        """TOKENPROCESSOR must never be applied to a binary response body.

        The header tells SimpleL7Proxy to stream the response through
        JsonStreamProcessor, which reads it with a StreamReader and re-emits it with
        WriteLineAsync. That is lossy for non-text: bytes that are not valid UTF-8
        become U+FFFD and raw 0x0D/0x0A bytes are rewritten as the platform newline.
        Setting it unconditionally corrupted every /audio/speech response -- the mp3
        reached the browser as UTF-8 mojibake while the audio/mpeg Content-Type
        survived, so no content-type check anywhere in the chain could detect it and
        playback failed with a bare MEDIA_ERR_SRC_NOT_SUPPORTED.
        """
        for path in (
            ROOT / "infra/policies/simplel7proxy-priority-retry.xml",
            ROOT / "infra/policies/simplel7proxy_outbound_32.xml",
        ):
            root = ElementTree.fromstring(path.read_text(encoding="utf-8"))
            setters = [
                el
                for el in root.iter("set-header")
                if el.get("name") == "TOKENPROCESSOR"
                and el.get("exists-action") != "delete"
            ]
            self.assertTrue(setters, f"{path.name} no longer sets TOKENPROCESSOR")

            # Every setter has to sit under a <when> that inspects the content type.
            parents = {child: parent for parent in root.iter() for child in parent}
            for setter in setters:
                guards = []
                node = setter
                while node in parents:
                    node = parents[node]
                    if node.tag == "when":
                        guards.append(node.get("condition") or "")
                self.assertTrue(
                    any("Content-Type" in g for g in guards),
                    f"{path.name}: TOKENPROCESSOR is set without a Content-Type guard, "
                    "so binary responses will be corrupted by the proxy's text "
                    "stream processor",
                )
                guard = next(g for g in guards if "Content-Type" in g)
                # A guard that does not admit JSON and SSE would silently drop token
                # usage telemetry for every chat call.
                self.assertIn("application/json", guard)
                self.assertIn("text/", guard)

    def test_policy_xml_is_ascii_only(self) -> None:
        """Non-ASCII in a policy file breaks the ARM compile step on Windows.

        ``az bicep build`` emits the embedded policy on stdout using the console
        code page, so a single smart quote or em dash comes back as an undecodable
        byte and the compile reads as an empty template rather than a syntax error.
        Every policy file is ASCII today; keep it that way.
        """
        for path in sorted((ROOT / "infra/policies").glob("*.xml")):
            text = path.read_text(encoding="utf-8")
            offenders = sorted({c for c in text if ord(c) > 127})
            self.assertEqual(
                offenders,
                [],
                f"{path.name} contains non-ASCII characters: "
                + ", ".join(f"U+{ord(c):04X}" for c in offenders),
            )

    def test_documented_model_header_matches_the_policy(self) -> None:
        """deployment.md section 7.11 hardcodes the gateway's model header name.

        The gateway resolves the backend from a *request header*, not from the URL
        path or the body's ``model`` field, and rejects any mismatch with
        ``400 model_path_mismatch``. That is unguessable from the error text, so the
        runbook documents the header by name -- which makes the runbook wrong, in a
        way nothing else would catch, the moment ``modelHeaderName`` is renamed.
        Two separate debugging sessions were lost to this exact call contract.
        """
        header_decl = re.search(
            r'<set-variable name="modelHeaderName" value="([^"]+)"',
            (ROOT / "infra/policies/simplel7proxy-endpoints.xml").read_text(
                encoding="utf-8"
            ),
        )
        self.assertIsNotNone(
            header_decl, "modelHeaderName is no longer a literal set-variable"
        )
        header = header_decl.group(1)

        runbook = (ROOT / "docs/runbooks/deployment.md").read_text(encoding="utf-8")
        self.assertIn(
            header,
            runbook,
            f"deployment.md must document the model header {header!r}",
        )
        # The template the generator renders from has to agree, or a regenerate
        # silently swaps the header out from under both the docs and the app.
        self.assertIn(
            f'<set-variable name="modelHeaderName" value="{header}"',
            (ROOT / "infra/policies/simplel7proxy-endpoints.template.xml").read_text(
                encoding="utf-8"
            ),
        )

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

    def test_pre_routing_failures_are_not_reported_as_throttling(self) -> None:
        """A request that dies before backend selection must not be laundered into a 429.

        Observed live: an APIM subscription-key rejection never reaches the
        endpoint-selection fragments, so ``listBackends`` stays empty, the
        throttling loop counts zero un-throttled backends, and on-error answers
        ``429 No Backends Available`` with ``S7PREQUEUE``/``retry-after-ms`` and an
        empty ``X-Policy-LastError``. That inverts the diagnosis -- it points the
        operator at backend capacity for what is actually a rejected credential --
        and tells the caller to retry a request that can never succeed.
        """
        for relative in (
            "infra/policies/simplel7proxy-priority-retry.xml",
            "infra/policies/simplel7proxy_on_error_32.xml",
        ):
            with self.subTest(policy=relative):
                text = (ROOT / relative).read_text(encoding="utf-8")
                # The master carries an outbound copy of the throttling verdict too,
                # but that one defaults unThrottledBackends to -1 and so cannot
                # misfire on an unrouted request. Scope the assertions to on-error.
                start = text.find("<on-error>")
                policy = text[start if start >= 0 else 0 :]
                self.assertIn(
                    'name="preRoutingFailure"',
                    policy,
                    "on-error must classify failures that never reached routing",
                )
                # The empty-list guard has to run BEFORE the throttling verdict,
                # otherwise the 429 still wins.
                guard = policy.index("preRoutingFailure&quot;, false)) {")
                throttle = policy.index("if (unthrottledBackends == 0) {")
                self.assertLess(
                    guard,
                    throttle,
                    "the pre-routing guard must short-circuit the throttling branch",
                )
                # LastError must survive even when the inbound fragments never ran
                # and so never appended to lastPolicyError.
                last_error = policy.index('name="X-Policy-LastError"')
                self.assertIn(
                    "context.LastError?.Reason",
                    policy[last_error:],
                    "X-Policy-LastError must fall back to the real APIM error",
                )
                # Requeue/retry hints are only meaningful for a throttled backend.
                for header in (
                    'name="S7PREQUEUE" exists-action="override"',
                    'name="retry-after-ms" exists-action="override"',
                ):
                    self.assertLess(
                        policy.index(
                            'condition="@(!context.Variables.GetValueOrDefault'
                            "&lt;bool>(&quot;preRoutingFailure&quot;, false))\""
                        ),
                        policy.index(header),
                        f"{header} must be suppressed for pre-routing failures",
                    )

    def test_every_realtime_deployment_has_only_compatible_catalog_routes(self) -> None:
        models = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
        naming = models["naming"]
        for protocol in ("preview", "ga"):
            filename = "realtime-ga-routing.xml" if protocol == "ga" else "realtime-routing.xml"
            policy = (ROOT / "infra/policies" / filename).read_text(encoding="utf-8")
            path = "/openai/v1/realtime" if protocol == "ga" else "/openai/realtime"
            for model in models["catalog"]:
                if model["category"] != "realtime":
                    continue
                for deployment in model["deployments"]:
                    name = gateway_generator.deployment_name(
                        model=model["name"],
                        subscription_token=naming["subscriptionToken"],
                        region=deployment["region"],
                        sku=deployment["sku"],
                        sku_short=naming["skuShort"],
                    )
                    if (
                        not model.get("runtimeEnabled", True)
                        or model.get("requiredRealtimeProtocol") not in (None, protocol)
                    ):
                        self.assertNotIn(name, policy)
                    else:
                        self.assertIn(name, policy)
                        self.assertIn(
                            f"{{{{foundry-{deployment['region']}-realtime-wss-endpoint}}}}{path}",
                            policy,
                        )

    def test_topology_is_proxy_then_apim_then_foundry(self) -> None:
        gateway = (ROOT / "infra/modules/gateway.bicep").read_text(encoding="utf-8")
        main = (ROOT / "infra/main.bicep").read_text(encoding="utf-8")
        self.assertIn("host=${sharedApimGatewayUrl};mode=apim", gateway)
        self.assertIn("output proxyIngressUrl string = '${proxyUrl}/openai'", gateway)
        self.assertIn("var foundryOpenAiUrl = '${foundryBase}openai'", gateway)
        self.assertNotIn("serviceUrl:", gateway)
        self.assertNotIn("serviceUrl: '${proxyUrl}", gateway)
        self.assertNotIn("foundryBackends[0]", gateway)
        self.assertIn(
            "loadTextContent('../policies/realtime-routing.xml')", gateway
        )
        self.assertIn(
            "loadTextContent('../policies/simplel7proxy-priority-policy.xml')",
            gateway,
        )
        self.assertIn("uniqueString(definition.value)", gateway)
        self.assertIn("var modelApiPolicyValue = reduce(", gateway)
        self.assertNotIn("simplel7proxy-rollback-policy.xml", gateway)
        for path in gateway_generator.PRIORITY_OUTPUT_PATHS:
            self.assertIn(
                f"loadTextContent('../policies/{path.name}')",
                gateway,
            )
        for index, path in enumerate(gateway_generator.CATALOG_OUTPUT_PATHS):
            self.assertIn(
                f"loadTextContent('../policies/{path.name}')",
                gateway,
            )
            self.assertIn(
                f'fragment-id="{gateway_generator.CATALOG_FRAGMENT_IDS[index]}"',
                (
                    ROOT / "infra/policies/simplel7proxy-priority-retry.xml"
                ).read_text(encoding="utf-8"),
            )
        policy = (
            ROOT / "infra/policies/simplel7proxy-priority-retry.xml"
        ).read_text(encoding="utf-8")
        ordered_ids = [
            *gateway_generator.CATALOG_FRAGMENT_IDS,
            gateway_generator.SETUP_FRAGMENT_ID,
        ]
        positions = [
            policy.index(f'fragment-id="{fragment_id}"')
            for fragment_id in ordered_ids
        ]
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn("endpoint_selection_setup_31", policy)
        self.assertNotIn("endpoint_selection_catalog_0_31", policy)
        self.assertNotIn('fragment-id="endpoint_selection_frag_30"', policy)
        self.assertNotIn("name: 'endpoint_selection_frag_30'", gateway)
        self.assertIn("resource proxyApp 'Microsoft.App/containerApps@2024-10-02-preview' existing", gateway)
        self.assertNotIn("probes:", gateway)
        self.assertEqual(gateway.count("port: 8080"), 0)
        self.assertNotIn("port: 9000", gateway)
        self.assertIn("endsWith(primaryFoundryEndpoint, '/')", gateway)
        self.assertIn("realtimeBaseUrl: gateway.outputs.realtimeGatewayUrl", main)
        self.assertIn("dataPlanePrincipalIds: nativeFoundryPrincipalIds", main)
        self.assertNotIn("proxyIdentity.principalId\n]", main.split(
            "var nativeFoundryPrincipalIds =", 1
        )[1].split("]", 1)[0])

    def test_shared_basic_v2_apim_is_the_only_gateway_plane(self) -> None:
        gateway = (ROOT / "infra/modules/gateway.bicep").read_text(encoding="utf-8")
        apimcore = (ROOT / "infra/modules/apimcore.bicep").read_text(encoding="utf-8")
        mcp = (ROOT / "infra/modules/mcpgateway.bicep").read_text(encoding="utf-8")
        main = (ROOT / "infra/main.bicep").read_text(encoding="utf-8")
        api = (ROOT / "infra/modules/api.bicep").read_text(encoding="utf-8")

        # The retired Consumption service and every child it owned are gone. It was
        # kept as an inactive rollback plane through the Basic v2 migration and
        # deleted once the shared service had carried production traffic. Leaving
        # the Bicep behind would recreate a second billable gateway on next deploy.
        self.assertNotIn("legacyConsumptionApim", gateway)
        self.assertNotIn("name: 'Consumption'", gateway)
        self.assertNotIn("realtime-routing-legacy", gateway)
        self.assertFalse((ROOT / "infra/policies/realtime-routing-legacy.xml").exists())
        for retired in (
            "resource foundryEndpointValues", "resource modelPolicyFragments",
            "resource modelsApi ", "resource modelOperations",
            "resource modelsApiPolicy", "resource proxyModelSubscription",
            "resource realtimeApi ", "resource realtimeOperation",
            "resource realtimeApiPolicy", "resource apiRealtimeSubscription",
            "resource apimOpenAiUsers", "resource apimCognitiveUsers",
        ):
            self.assertNotIn(retired, gateway)
        # gateway creates no APIM service now, so it needs neither the publisher
        # fields nor the uniqueSuffix that only the Consumption service name consumed.
        # `workload` is deliberately NOT retired: gateway no longer uses it to build a
        # service name, but it does use it to derive the APIM *child* entity names, which
        # share one flat namespace on the shared plane.
        for retired_param in (
            "param apimPublisherEmail", "param apimPublisherName",
            "param uniqueSuffix string",
        ):
            self.assertNotIn(retired_param, gateway)
        self.assertIn("param workload string", gateway)
        self.assertNotIn("take('apim-mcp-${workload}", gateway)
        # apimcore still owns the one real service, its publisher identity, and the
        # uniqueSuffix that keeps globally-unique APIM names deployable elsewhere.
        self.assertIn("param apimPublisherEmail", apimcore)
        self.assertIn("param apimPublisherName", apimcore)
        self.assertIn(
            "take('apim-mcp-${workload}-${environmentName}-${uniqueSuffix}', 50)",
            apimcore,
        )

        # gateway creates no BasicV2 service; it consumes apimcore's shared contract.
        self.assertIn("param sharedApimName string", gateway)
        self.assertIn("param sharedApimResourceId string", gateway)
        self.assertIn("param sharedApimGatewayUrl string", gateway)
        self.assertIn("param sharedApimPrincipalId string", gateway)
        self.assertIn("resource sharedApim 'Microsoft.ApiManagement/service@2024-06-01-preview' existing", gateway)
        self.assertNotIn("name: 'BasicV2'", gateway)
        self.assertNotIn("resource sharedApimDiagnostics", gateway)
        for shared_child in (
            "sharedFoundryEndpointValues", "sharedFoundryServicesEndpointValues",
            "sharedModelPolicyFragments",
            "sharedModelsApi", "sharedModelOperations", "sharedModelsApiPolicy",
            "sharedProxyModelSubscription", "sharedRealtimeApi",
            "sharedRealtimeApiPolicy", "sharedApiRealtimeSubscription",
            "codeInterpreterFoundryEndpointValue", "codeInterpreterModelValue",
            "sharedCodeInterpreterApi", "sharedCodeInterpreterResponsesOperation",
            "sharedCodeInterpreterFilesOperation",
            "sharedCodeInterpreterFileDeleteOperation",
            "sharedCodeInterpreterApiPolicy",
            "sharedCodeInterpreterSubscription",
            "sharedApimOpenAiUsers", "sharedApimCognitiveUsers",
        ):
            self.assertIn(f"resource {shared_child}", gateway)
        self.assertNotIn("principalId: sharedApimPrincipalId", gateway)
        self.assertIn("guid(foundryAccounts[i].id, sharedApimResourceId", gateway)
        self.assertIn("host=${sharedApimGatewayUrl};mode=apim", gateway)
        self.assertIn("value: sharedProxyModelSubscription.listSecrets().primaryKey", gateway)
        self.assertIn("value: sharedProxyIngressSubscription.listSecrets().primaryKey", gateway)

        # The shared service is unconditional; official MCP children are conditional.
        self.assertIn("module apimcore 'modules/apimcore.bicep'", main)
        self.assertIn("sharedApimName: apimcore.outputs.apimName", main)
        self.assertIn("sharedApimResourceId: apimcore.outputs.apimId", main)
        self.assertIn("sharedApimGatewayUrl: apimcore.outputs.gatewayUrl", main)
        self.assertIn("sharedApimPrincipalId: apimcore.outputs.principalId", main)
        self.assertIn("module mcpgateway 'modules/mcpgateway.bicep' = if (enableOfficialMcp)", main)
        self.assertIn("apimName: apimcore.outputs.apimName", main)
        self.assertIn("gatewayBaseUrl: apimcore.outputs.gatewayUrl", main)
        self.assertIn("[apimcore.outputs.principalId]", main)

        self.assertTrue(
            "take('apim-mcp-${workload}-${environmentName}-${uniqueSuffix}', 50)" in apimcore,
            "apimcore must name the shared BasicV2 service with the uniqueness suffix",
        )
        self.assertNotIn("name: 'BasicV2'", apimcore)
        self.assertIn("resource apim 'Microsoft.ApiManagement/service@2024-05-01' existing", apimcore)
        self.assertNotIn("resource apimDiagnostics", apimcore)

        self.assertIn("param apimName string", mcp)
        self.assertIn("resource apim 'Microsoft.ApiManagement/service@2024-06-01-preview' existing", mcp)
        self.assertNotIn("param enableOfficialMcp", mcp)
        self.assertNotIn("resource apimDiagnostics", mcp)
        self.assertNotIn("name: 'BasicV2'", mcp)
        self.assertNotIn("take('apim-mcp-${workload}", mcp)
        self.assertIn("resource mcpProduct", mcp)
        self.assertIn("resource mcpProductApis", mcp)
        self.assertIn("name: mcpProductName", apimcore)
        for symbol in ("mcpProduct", "mcpSubscription"):
            self.assertIn(
                f"resource {symbol} 'Microsoft.ApiManagement/service/",
                apimcore,
            )
        self.assertIn("scope: '/products/${mcpProductName}'", apimcore)
        self.assertNotIn("scope: '/products/", mcp)
        self.assertNotIn("scope: '/apis'", mcp)
        self.assertIn("output mcpGatewayBaseUrl string = gatewayBaseUrl", mcp)
        self.assertIn(
            "officialMcpSubscriptionKey: enableOfficialMcp ? apimcore.outputs.mcpSubscriptionKey : ''",
            main,
        )

        self.assertIn("modelGatewayUrl: gateway.outputs.proxyIngressUrl", main)
        self.assertIn("modelGatewayApiKey: gateway.outputs.proxyIngressKey", main)
        self.assertIn("realtimeGatewayApiKey: gateway.outputs.realtimeGatewayKey", main)
        self.assertIn("#disable-next-line no-unnecessary-dependson\n    gateway", main)
        # Product has no API association, making this ingress credential opaque.
        self.assertIn("resource sharedProxyIngressProduct", gateway)
        self.assertIn("name: proxyIngressProductName", gateway)
        self.assertNotIn("sharedProxyIngressProductApi", gateway)
        self.assertIn("AI4IA_REALTIME_GATEWAY_API_KEY", api)
        self.assertIn("realtime-gateway-api-key", api)
        self.assertIn("modelGatewayApiKeyHeader: 'S7P-KEY'", main)
        self.assertIn("header=S7P-KEY", gateway)
        strip_headers = gateway.split("name: 'StripRequestHeaders'", 1)[1].split("]", 1)[0]
        self.assertIn("'S7P-KEY'", strip_headers)
        self.assertNotIn("'Ocp-Apim-Subscription-Key'", strip_headers)

    def test_code_interpreter_uses_an_isolated_apim_api_and_no_fastapi_foundry_role(
        self,
    ) -> None:
        gateway = (ROOT / "infra/modules/gateway.bicep").read_text(encoding="utf-8")
        main = (ROOT / "infra/main.bicep").read_text(encoding="utf-8")
        api = (ROOT / "infra/modules/api.bicep").read_text(encoding="utf-8")
        policy_path = ROOT / "infra/policies/code-interpreter-routing.xml"
        policy = policy_path.read_text(encoding="utf-8")

        api_block = gateway.split("resource sharedCodeInterpreterApi ", 1)[1].split(
            "resource sharedCodeInterpreterResponsesOperation", 1
        )[0]
        self.assertIn("if (codeInterpreterEnabled)", api_block)
        self.assertIn("name: 'code-interpreter'", api_block)
        self.assertIn("existing =", api_block)
        self.assertNotIn("properties:", api_block)
        for name in (
            "code-interpreter-responses",
            "code-interpreter-files-create",
            "code-interpreter-file-delete",
        ):
            self.assertIn(f"name: '{name}'", gateway)
        self.assertNotIn("scope: sharedCodeInterpreterApi.id", gateway)
        self.assertIn(
            "output codeInterpreterGatewayUrl string = codeInterpreterEnabled ? "
            "'${sharedApimGatewayUrl}/code-interpreter' : ''",
            gateway,
        )
        self.assertIn(
            "codeInterpreterBaseUrl: gateway.outputs.codeInterpreterGatewayUrl",
            main,
        )
        self.assertIn(
            "codeInterpreterApiKey: gateway.outputs.codeInterpreterGatewayKey",
            main,
        )
        self.assertIn("codeInterpreterAuthMode: 'api_key'", main)
        direct_principals = main.split(
            "var nativeFoundryPrincipalIds =", 1
        )[1].split("\n", 1)[0]
        self.assertIn("[]", direct_principals)
        self.assertIn("name: 'AI4IA_CODE_INTERPRETER_AUTH_MODE'", api)
        self.assertIn("name: 'AI4IA_CODE_INTERPRETER_API_KEY'", api)
        self.assertIn("secretRef: 'code-interpreter-api-key'", api)
        self.assertIn('name="ai4ia-correlation-id"', policy)
        self.assertIn('name="x-apim-request-id"', policy)

        gateway_generator.validate_policy_expressions(
            policy, "code-interpreter-routing.xml"
        )
        gateway_generator.validate_code_interpreter_policy(
            policy, "code-interpreter-routing.xml"
        )

    def test_photo_avatar_policy_is_exact_isolated_and_single_send(self) -> None:
        policy = (ROOT / "infra/policies/photo-avatars.xml").read_text(encoding="utf-8")
        gateway_generator.validate_policy_expressions(policy, "photo-avatars.xml")
        gateway_generator.validate_photo_avatar_policy(policy, "photo-avatars.xml")
        root = ElementTree.fromstring(policy)
        self.assertEqual(root.findall(".//retry"), [])
        self.assertEqual(root.findall(".//base"), [])
        self.assertEqual(len(root.findall(".//forward-request")), 1)

    def test_photo_avatar_policy_guards_are_non_vacuous(self) -> None:
        policy = (ROOT / "infra/policies/photo-avatars.xml").read_text(encoding="utf-8")
        identity = '<authentication-managed-identity resource="https://cognitiveservices.azure.com" />'
        strip = '<set-header name="S7PTTL" exists-action="delete" />'
        delete_line = (
            "operation == &quot;photo-avatar-delete&quot; ? &quot;DELETE /photoavatars&quot; :"
        )
        mutations = {
            "api path check": (
                "(context.Api.Path ?? &quot;&quot;).Trim('/') != &quot;ai4ia-photo-avatars-v1&quot;", "false",
            ),
            "subscription check": (
                "context.Subscription.Id != &quot;__AI4IA_PHOTO_AVATAR_SUBSCRIPTION_ID__&quot;", "false",
            ),
            "provider id pattern": ("ai4ia-[0-9a-f]{20}", r"[A-Za-z][\w.-]{1,62}[\dA-Za-z]"),
            "caller query": ("string.IsNullOrEmpty(query)", "true"),
            "method binding": ("context.Request.Method + &quot; &quot; + route != expected", "false"),
            "path parameter binding": (
                "context.Request.MatchedParameters[&quot;avatarId&quot;] != match.Groups[2].Value", "false",
            ),
            "body keys": ("body.Properties().Count() != 1", "false"),
            "prompt bound": ("text.Length &gt; 1000", "text.Length &gt; 4000"),
            "enum widened": (
                "&quot;Male&quot;, &quot;Female&quot;", "&quot;Male&quot;, &quot;Female&quot;, &quot;Other&quot;",
            ),
            "extra operation": (
                delete_line,
                delete_line + "\n        operation == &quot;photo-avatar-list&quot; ? &quot;GET /photoavatars&quot; :",
            ),
            "retry": ("  <backend>\n", '  <backend>\n    <retry condition="@(true)" count="1" interval="1" />\n'),
            "base inheritance": ("  <inbound>\n", "  <inbound>\n    <base />\n"),
            "identity audience": (identity, identity.replace("cognitiveservices.azure.com", "ai.azure.com")),
            "strip after identity": (strip + "\n", ""),
            "redirects": ('follow-redirects="false"', 'follow-redirects="true"'),
            "timeout": ('timeout="30"', 'timeout="600"'),
            "requeue": ('<set-header name="S7PREQUEUE" exists-action="delete" />', ""),
            "caller query copy": ('copy-unmatched-params="false"', 'copy-unmatched-params="true"'),
            "project body": (
                '"foundryProjectName":"{{photo-avatar-project}}"',
                '"foundryProjectName":"@(context.Request.Headers.GetValueOrDefault(&quot;x-project&quot;, &quot;&quot;))"',
            ),
            "canonical body": ('new JProperty("properties", canonical)', 'new JProperty("properties", properties)'),
            "backend": ("{{foundry-eastus2-endpoint}}", "{{foundry-swedencentral-endpoint}}"),
            "rejection status": (
                '<set-status code="400" reason="Invalid photo avatar request" />',
                '<set-status code="200" reason="Invalid photo avatar request" />',
            ),
        }
        for label, (before, after) in mutations.items():
            with self.subTest(mutation=label):
                self.assertIn(before, policy, "the mutation must target the actual policy")
                mutated = policy.replace(before, after, 1)
                if label == "strip after identity":
                    mutated = mutated.replace(identity, f"{identity}\n    {strip}", 1)
                with self.assertRaises(ValueError):
                    gateway_generator.validate_photo_avatar_policy(mutated, "photo-avatars.xml")

    @staticmethod
    def _api_path_guard_mutations(guard: str, api_path: str) -> dict[str, tuple[str, str]]:
        """Removed, slashless-only and weakened forms of an isolated API's path guard."""
        return {
            "removed": (guard + " ||\n        ", ""),
            "slashless only": (guard, f"context.Api.Path != &quot;{api_path}&quot;"),
            "never refuses": (guard + " ||", guard + " &amp;&amp; false ||"),
            "prefix match": (
                guard, f"!(context.Api.Path ?? &quot;&quot;).Trim('/').StartsWith(&quot;{api_path}&quot;)",
            ),
            "bypassed first": (
                "@{\n    if (", "@{\n    if (context.Operation != null) { return context.Operation.Id; }\n    if (",
            ),
        }

    def test_photo_avatar_api_path_guard_is_the_exact_normalized_comparison(self) -> None:
        # APIM supplies context.Api.Path as "/ai4ia-photo-avatars-v1": the slashless-only
        # comparison refused every call in production. The actual policy is the control.
        policy = (ROOT / "infra/policies/photo-avatars.xml").read_text(encoding="utf-8")
        gateway_generator.validate_photo_avatar_policy(policy, "photo-avatars.xml")
        guard = "(context.Api.Path ?? &quot;&quot;).Trim('/') != &quot;ai4ia-photo-avatars-v1&quot;"
        for label, (before, after) in self._api_path_guard_mutations(guard, "ai4ia-photo-avatars-v1").items():
            with self.subTest(mutation=label):
                self.assertEqual(policy.count(before), 1, "the mutation must target the actual guard")
                with self.assertRaisesRegex(ValueError, "must open with exactly"):
                    gateway_generator.validate_photo_avatar_policy(
                        policy.replace(before, after), "photo-avatars.xml",
                    )

    def test_attempts_api_path_guard_is_the_exact_normalized_comparison(self) -> None:
        policy = gateway_generator.ATTEMPTS_OUTPUT_PATH.read_text(encoding="utf-8")
        gateway_generator.validate_attempts_policy(policy, "attempts-v1-policy.xml")
        guard = "(context.Api.Path ?? &quot;&quot;).Trim('/') != &quot;ai4ia-attempts-v1&quot;"
        mutations = self._api_path_guard_mutations(guard, "ai4ia-attempts-v1") | {
            "subscription check": (
                "context.Subscription.Id != &quot;__AI4IA_ATTEMPTS_SUBSCRIPTION_ID__&quot;", "false",
            ),
            "method check": ("context.Request.Method != &quot;POST&quot;", "false"),
        }
        for label, (before, after) in mutations.items():
            with self.subTest(mutation=label):
                self.assertEqual(policy.count(before), 1, "the mutation must target the actual guard")
                with self.assertRaisesRegex(ValueError, "must open with exactly"):
                    gateway_generator.validate_attempts_policy(
                        policy.replace(before, after), "attempts-v1-policy.xml",
                    )
        with self.assertRaisesRegex(ValueError, "must be the first inbound policy"):
            gateway_generator.validate_attempts_policy(
                policy.replace('name="attemptsV1Path"', 'name="attemptsV1PathLater"', 1),
                "attempts-v1-policy.xml",
            )

    def test_generation_refuses_a_slashless_attempts_guard_source(self) -> None:
        # The guard is authored in attempts-v1-guard.xml and spliced by the generator,
        # so generation itself must refuse the old form. The current source is the
        # control; the stale-output message alone would not prove the validator ran.
        source = gateway_generator.ATTEMPTS_GUARD_PATH.read_text(encoding="utf-8")
        guard = "(context.Api.Path ?? &quot;&quot;).Trim('/') != &quot;ai4ia-attempts-v1&quot;"
        self.assertEqual(source.count(guard), 1)
        for slashless in (False, True):
            with self.subTest(slashless=slashless), tempfile.TemporaryDirectory() as temp_dir:
                path = Path(temp_dir) / "attempts-v1-guard.xml"
                path.write_text(
                    source.replace(guard, "context.Api.Path != &quot;ai4ia-attempts-v1&quot;")
                    if slashless else source,
                    encoding="utf-8",
                )
                stderr = io.StringIO()
                with (
                    patch.object(gateway_generator, "ATTEMPTS_GUARD_PATH", path),
                    patch.object(sys, "argv", ["gen-gateway-policy.py", "--check"]),
                    contextlib.redirect_stdout(io.StringIO()),
                    contextlib.redirect_stderr(stderr),
                ):
                    self.assertEqual(gateway_generator.main(), 1 if slashless else 0, stderr.getvalue())
                self.assertEqual(
                    "versioned membership guard must open with exactly" in stderr.getvalue(), slashless,
                )

    def test_code_interpreter_policy_guards_are_non_vacuous(self) -> None:
        policy = (
            ROOT / "infra/policies/code-interpreter-routing.xml"
        ).read_text(encoding="utf-8")
        mutations = (
            '&quot;{{code-interpreter-model}}&quot;.Equals',
            'tools.Count == 1',
            'container.Properties().Any',
            'upload.Length &gt; 26300000',
            'MatchedParameters[&quot;fileId&quot;].StartsWith',
            '<set-header name="api-key" exists-action="delete" />',
            '<set-query-parameter name="subscription-key" exists-action="delete" />',
            '<set-query-parameter name="api-version" exists-action="delete" />',
            '<authentication-managed-identity resource="https://ai.azure.com" />',
        )
        for required in mutations:
            with self.subTest(required=required):
                with self.assertRaises(ValueError):
                    gateway_generator.validate_code_interpreter_policy(
                        policy.replace(required, "", 1),
                        "code-interpreter-routing.xml",
                    )

    def test_realtime_shared_api_is_a_websocket_api_with_supported_policy(self) -> None:
        gateway = (ROOT / "infra/modules/gateway.bicep").read_text(encoding="utf-8")
        policy = (ROOT / "infra/policies/realtime-routing.xml").read_text(encoding="utf-8")
        self.assertIn("resource sharedRealtimeApi", gateway)
        replacement = gateway.split("resource sharedRealtimeApi ", 1)[1].split(
            "resource sharedRealtimeApiPolicy", 1
        )[0]
        self.assertIn("existing =", replacement)
        self.assertIn("name: 'openai-realtime'", replacement)
        self.assertNotIn("properties:", replacement)
        self.assertNotIn("resource sharedRealtimeOperation", gateway)
        self.assertIn("resource sharedRealtimeHandshake", gateway)
        self.assertIn("name: 'onHandshake'", gateway)
        self.assertIn(
            "Microsoft.ApiManagement/service/apis/operations/policies@2024-05-01",
            gateway,
        )
        self.assertIn("sharedRealtimeWssEndpointValues", gateway)
        self.assertIn("replace(endsWith(primaryFoundryEndpoint, '/')", gateway)
        self.assertIn("'https://', 'wss://'", gateway)
        self.assertIn("/openai/realtime", policy)
        self.assertIn("-realtime-wss-endpoint", policy)
        self.assertNotIn("<set-body>", policy)
        self.assertIn("<set-status code=\"404\"", policy)
        self.assertIn("<set-backend-service", policy)
        self.assertIn("<authentication-managed-identity", policy)
        gateway_generator.validate_realtime_policy(policy, "realtime-routing.xml")

    def test_speech_voice_live_shared_api_is_a_websocket_api_with_supported_policy(self) -> None:
        gateway = (ROOT / "infra/modules/gateway.bicep").read_text(encoding="utf-8")
        policy = (ROOT / "infra/policies/speech-voice-live.xml").read_text(encoding="utf-8")
        self.assertIn("resource sharedSpeechVoiceLiveApi", gateway)
        replacement = gateway.split("resource sharedSpeechVoiceLiveApi ", 1)[1].split(
            "resource sharedSpeechVoiceLiveHandshake", 1
        )[0]
        self.assertIn("existing =", replacement)
        self.assertIn("name: 'speech-voice-live-realtime'", replacement)
        self.assertNotIn("properties:", replacement)
        self.assertIn("resource sharedSpeechVoiceLiveHandshake", gateway)
        self.assertIn("name: 'onHandshake'", gateway)
        self.assertIn("resource speechVoiceLiveWssEndpointValue", gateway)
        self.assertIn("resource speechVoiceLiveAudienceValue", gateway)
        self.assertIn("resource sharedSpeechVoiceLiveSubscription", gateway)
        self.assertIn("name: speechVoiceLiveSubscriptionName", gateway)
        for query_name in (
            "deployment",
            "subscription-key",
            "api-key",
            "agent_id",
            "project_id",
        ):
            self.assertIn(
                f'<set-query-parameter name="{query_name}" exists-action="delete" />',
                policy,
            )
        for header_name in (
            "Ocp-Apim-Subscription-Key",
            "api-key",
            "Authorization",
        ):
            self.assertIn(
                f'<set-header name="{header_name}" exists-action="delete" />',
                policy,
            )
        self.assertIn("<choose>", policy)
        self.assertIn('<set-status code="400"', policy)
        self.assertIn("String.IsNullOrWhiteSpace", policy)
        self.assertIn("StringComparison.Ordinal", policy)
        for model_id in (
            "gpt-realtime",
            "gpt-realtime-mini",
            "gpt-realtime-1.5",
            "gpt-realtime-2.1",
            "gpt-realtime-2.1-mini",
            "gpt-4.1",
            "gpt-4.1-mini",
            "gpt-5-mini",
            "gpt-5.1",
            "gpt-5.2",
            "gpt-5.4",
            "gpt-5.6-terra",
            "gpt-5.6-luna",
        ):
            self.assertIn(f"&quot;{model_id}&quot;.Equals(model", policy)
        self.assertNotIn("<set-body>", policy)
        gateway_generator.validate_policy_expressions(policy, "speech-voice-live.xml")
        gateway_generator.validate_speech_voice_live_policy(policy, "speech-voice-live.xml")

    def test_speech_voice_live_policy_allowlist_must_equal_the_managed_catalog(
        self,
    ) -> None:
        policy = (ROOT / "infra/policies/speech-voice-live.xml").read_text(
            encoding="utf-8"
        )
        gateway_generator.validate_speech_voice_live_policy(policy, "speech-voice-live.xml")

        def clause(model_id: str) -> str:
            return f"&quot;{model_id}&quot;.Equals(model, StringComparison.Ordinal) ||"

        mutations = {}
        for model_id in ("gpt-realtime-2.1", "gpt-5.4", "gpt-5.6-terra"):
            self.assertIn(clause(model_id), policy)
            mutations[f"missing {model_id}"] = policy.replace(clause(model_id), "", 1)
        for unsupported in ("gpt-6", "gpt-6.1", "gpt-5.5", "azure-realtime"):
            mutations[f"extra {unsupported}"] = policy.replace(
                clause("gpt-realtime"),
                f"{clause('gpt-realtime')}\n              {clause(unsupported)}",
                1,
            )
        for label, mutated in mutations.items():
            with self.subTest(label=label):
                self.assertNotEqual(mutated, policy)
                with self.assertRaisesRegex(
                    ValueError, "must allow exactly the managed-model catalog"
                ):
                    gateway_generator.validate_speech_voice_live_policy(
                        mutated, "speech-voice-live.xml"
                    )

    def test_speech_voice_live_policy_rejects_missing_selector_or_credential_strip(
        self,
    ) -> None:
        policy = (ROOT / "infra/policies/speech-voice-live.xml").read_text(
            encoding="utf-8"
        )
        cases = (
            '<set-query-parameter name="subscription-key" exists-action="delete" />',
            '<set-query-parameter name="agent_id" exists-action="delete" />',
            '<set-header name="api-key" exists-action="delete" />',
        )
        for required_strip in cases:
            with self.subTest(required_strip=required_strip):
                with self.assertRaisesRegex(ValueError, "must strip caller"):
                    gateway_generator.validate_speech_voice_live_policy(
                        policy.replace(required_strip, "", 1),
                        "speech-voice-live.xml",
                    )

    def test_speech_voice_live_policy_rejects_strip_after_managed_identity(
        self,
    ) -> None:
        policy = (ROOT / "infra/policies/speech-voice-live.xml").read_text(
            encoding="utf-8"
        )
        strip = '<set-query-parameter name="api-key" exists-action="delete" />'
        identity = (
            '<authentication-managed-identity '
            'resource="{{speech-voice-live-mi-audience}}" />'
        )
        reordered = policy.replace(strip, "", 1).replace(
            identity,
            f"{identity}\n    {strip}",
            1,
        )
        with self.assertRaisesRegex(
            ValueError,
            "before managed-identity authentication",
        ):
            gateway_generator.validate_speech_voice_live_policy(
                reordered,
                "speech-voice-live.xml",
            )

    def test_speech_voice_live_policy_rejects_extra_non_inbound_backend_or_identity(
        self,
    ) -> None:
        policy = (ROOT / "infra/policies/speech-voice-live.xml").read_text(
            encoding="utf-8"
        )
        additions = (
            '<set-backend-service base-url="wss://other.example/realtime" />',
            '<authentication-managed-identity resource="https://other.example" />',
        )
        for addition in additions:
            with self.subTest(addition=addition):
                mutated = policy.replace("<backend>", f"<backend>\n    {addition}", 1)
                with self.assertRaisesRegex(ValueError, "expected exactly one"):
                    gateway_generator.validate_speech_voice_live_policy(
                        mutated,
                        "speech-voice-live.xml",
                    )

    def test_speech_voice_live_policy_leaves_its_version_only_for_the_exact_echo_pair(
        self,
    ) -> None:
        policy = (ROOT / "infra/policies/speech-voice-live.xml").read_text(
            encoding="utf-8"
        )
        # Control: the shipped policy carries both pins and passes.
        gateway_generator.validate_speech_voice_live_policy(policy, "speech-voice-live.xml")
        root = ElementTree.fromstring(policy)
        branches = root.findall("./inbound/choose/when")
        self.assertEqual(
            branches[1].attrib["condition"],
            '@(context.Request.Url.Query.ContainsKey("features") && '
            '!(context.Request.Url.Query.GetValueOrDefault("features", "") == '
            '"client_ec_reference:true" && '
            'context.Request.Url.Query.GetValueOrDefault("api-version", "") == "2026-07-15"))',
        )
        api_version = root.find("./inbound/set-query-parameter[@name='api-version']")
        assert api_version is not None
        self.assertEqual(
            api_version.findtext("value"),
            '@((context.Request.Url.Query.GetValueOrDefault("features", "") == '
            '"client_ec_reference:true" && '
            'context.Request.Url.Query.GetValueOrDefault("api-version", "") == "2026-07-15")'
            ' ? "2026-07-15" : "2026-04-10")',
        )
        echo_check = (
            ' &amp;&amp; context.Request.Url.Query.GetValueOrDefault('
            '&quot;api-version&quot;, &quot;&quot;) == &quot;2026-07-15&quot;))'
        )
        mutations = {
            # Without the version check the flag could ride the pinned version.
            "feature branch ignores the version": (
                policy.replace(echo_check, "))", 1),
                "feature rejection branch",
            ),
            # Without the branch any features value would pass through.
            "feature branch removed": (
                re.sub(
                    r'\n      <when condition="@\(context\.Request\.Url\.Query\.ContainsKey.*?</when>',
                    "",
                    policy,
                    count=1,
                    flags=re.DOTALL,
                ),
                "one feature rejection branch",
            ),
            "feature branch allows a request through": (
                policy.replace(
                    '<set-status code="400" reason="Voice Live feature is not in the AI4IA catalog" />',
                    '<set-status code="200" reason="Voice Live feature is not in the AI4IA catalog" />',
                    1,
                ),
                "unsupported features",
            ),
            "every session on the echo-reference version": (
                policy.replace(
                    ' ? "2026-07-15" : "2026-04-10")</value>',
                    ' ? "2026-07-15" : "2026-07-15")</value>',
                    1,
                ),
                "api-version query parameter",
            ),
            "pinned version restored as a literal": (
                re.sub(
                    r'(<set-query-parameter name="api-version" exists-action="override">\s*<value>).*?(</value>)',
                    r"\g<1>2026-04-10\g<2>",
                    policy,
                    count=1,
                    flags=re.DOTALL,
                ),
                "api-version query parameter",
            ),
            "features rewritten after the check": (
                policy.replace(
                    '    <set-query-parameter name="deployment" exists-action="delete" />',
                    '    <set-query-parameter name="features" exists-action="override">\n'
                    "      <value>client_ec_reference:true</value>\n"
                    "    </set-query-parameter>\n"
                    '    <set-query-parameter name="deployment" exists-action="delete" />',
                    1,
                ),
                "features may only pass through",
            ),
        }
        for label, (mutated, message) in mutations.items():
            with self.subTest(label=label):
                self.assertNotEqual(mutated, policy)
                with self.assertRaisesRegex(ValueError, message):
                    gateway_generator.validate_speech_voice_live_policy(
                        mutated,
                        "speech-voice-live.xml",
                    )

    def test_speech_voice_live_is_additive_and_isolated_from_other_gateway_planes(self) -> None:
        gateway = (ROOT / "infra/modules/gateway.bicep").read_text(encoding="utf-8")
        main = (ROOT / "infra/main.bicep").read_text(encoding="utf-8")
        api = (ROOT / "infra/modules/api.bicep").read_text(encoding="utf-8")

        # Every pre-existing plane (the shared active /openai + /openai/realtime
        # APIs and their subscriptions) is untouched: still present and unrenamed.
        for untouched in (
            "resource sharedModelsApi", "resource sharedProxyModelSubscription",
            "resource sharedProxyIngressSubscription", "resource sharedRealtimeApi",
            "resource sharedApiRealtimeSubscription",
        ):
            self.assertIn(untouched, gateway)

        # The new API/operation/policy/subscription/named values are their own,
        # distinctly named resources -- not edits to any of the above.
        for new_resource in (
            "resource speechVoiceLiveWssEndpointValue",
            "resource speechVoiceLiveAudienceValue",
            "resource sharedSpeechVoiceLiveApi",
            "resource sharedSpeechVoiceLiveHandshake",
            "resource sharedSpeechVoiceLiveApiPolicy",
            "resource sharedSpeechVoiceLiveSubscription",
            "resource speechVoiceLiveAccount",
            "resource sharedApimSpeechVoiceLiveFoundryUser",
        ):
            self.assertIn(new_resource, gateway)
            declaration = gateway.split(new_resource, 1)[1].split("{", 1)[0]
            self.assertIn(
                "if (speechVoiceLiveEnabled)",
                declaration,
                f"{new_resource} must remain default-off",
            )

        # Distinct subscription scope/name from every other gateway credential.
        self.assertNotIn("scope: sharedSpeechVoiceLiveApi.id", gateway)
        self.assertIn("name: speechVoiceLiveSubscriptionName", gateway)

        # Cognitive Services User remains supplied by the existing account loop.
        # The additional Foundry User grant is scoped to ONE selected account,
        # never the foundryBackends loop, and has a disambiguated guid seed.
        self.assertIn("resource sharedApimCognitiveUsers", gateway)
        self.assertIn(
            "var cognitiveUserRoleId = 'a97b65f3-24c7-4388-baec-2e87135dc908'",
            gateway,
        )
        cognitive_rbac = gateway.split("resource sharedApimCognitiveUsers ", 1)[1].split(
            "resource speechVoiceLiveAccount", 1
        )[0]
        self.assertIn("for (backend, i) in foundryBackends", cognitive_rbac)
        self.assertIn("scope: foundryAccounts[i]", cognitive_rbac)
        self.assertIn("existing =", cognitive_rbac)
        self.assertNotIn("properties:", cognitive_rbac)
        self.assertIn(
            "var foundryUserRoleId = '53ca6127-db72-4b80-b1b0-d745d6d5456d'",
            gateway,
        )
        speech_rbac = gateway.split(
            "resource sharedApimSpeechVoiceLiveFoundryUser ", 1
        )[1]
        self.assertIn("scope: speechVoiceLiveAccount", speech_rbac)
        self.assertNotIn("for (backend, i) in foundryBackends", speech_rbac.split("}", 1)[0])
        self.assertIn(
            "guid(speechVoiceLiveAccount.id, sharedApimResourceId, foundryUserRoleId, 'speech-voice-live')",
            gateway,
        )

        # main.bicep wires the dedicated account (reused, not created) and
        # gateway outputs (never a repo/user-suppliable secret) to the api.
        self.assertIn("speechVoiceLiveAccountName: speechVoiceLiveAccountName", main)
        self.assertIn("speechVoiceLiveAccountEndpoint: speechVoiceLiveAccountEndpoint", main)
        self.assertIn("speechVoiceLiveEnabled: speechVoiceLiveEnabled", main)
        self.assertIn(
            "var speechVoiceLiveAccountName = foundry[speechVoiceLiveIndex].outputs.accountName",
            main,
        )
        self.assertIn(
            "var speechVoiceLiveAccountEndpoint = foundry[speechVoiceLiveIndex].outputs.endpoint",
            main,
        )
        self.assertIn("speechVoiceLiveBaseUrl: gateway.outputs.speechVoiceLiveGatewayUrl", main)
        self.assertIn("speechVoiceLiveGatewayApiKey: gateway.outputs.speechVoiceLiveGatewayKey", main)
        self.assertIn("var speechVoiceLiveRegionName = 'eastus2'", main)

        # api.bicep never lets the Speech key flow anywhere but its own env var,
        # and never emits it unless BOTH the master gate and the feature flag
        # are on.
        self.assertIn("AI4IA_SPEECH_VOICE_LIVE_GATEWAY_API_KEY", api)
        self.assertIn("AI4IA_SPEECH_VOICE_LIVE_BASE_URL", api)
        self.assertIn("AI4IA_VOICE_PROVIDER_ALLOWLIST", api)
        self.assertIn("AI4IA_VOICE_DEFAULT_PROVIDER", api)
        self.assertIn(
            "var hasSpeechVoiceLiveGatewayKey = realtimeEnabled && speechVoiceLiveEnabled && "
            "(!empty(speechVoiceLiveGatewayApiKey) || contains(inheritedSecretNames, 'speech-voice-live-gateway-api-key'))",
            api,
        )
        self.assertIn("speech-voice-live-gateway-api-key", api)
        # web.bicep never receives any Speech Voice Live setting: the browser
        # only ever talks to the FastAPI relay, never APIM, for voice.
        web = (ROOT / "infra/modules/web.bicep").read_text(encoding="utf-8")
        self.assertNotIn("speechVoiceLive", web)
        self.assertNotIn("SpeechVoiceLive", web)
        self.assertNotIn("SPEECH_VOICE_LIVE", web)

        policy = (ROOT / "infra/policies/speech-voice-live.xml").read_text(encoding="utf-8")
        self.assertIn(
            '<set-backend-service base-url="{{speech-voice-live-wss-endpoint}}/voice-live/realtime" />',
            policy,
        )
        self.assertIn('? "gpt-realtime" :', policy)
        # Pinned to 2026-04-10; only the exact opt-in echo-reference pair leaves it.
        self.assertIn(' ? "2026-07-15" : "2026-04-10")</value>', policy)
        self.assertNotIn("<value>2026-07-15</value>", policy)
        self.assertIn(
            '<set-query-parameter name="deployment" exists-action="delete" />',
            policy,
        )
        self.assertNotIn("/openai", policy)
        self.assertNotIn("proxy-ingress", policy)
        self.assertNotIn("mcp", policy.lower())
        self.assertNotIn("consumption", policy.lower())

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

        gateway_template = template["resources"]["gateway"]["properties"]["template"]
        self.assertIn("mcpgateway", template["resources"]["gateway"]["dependsOn"])
        gateway_resources = gateway_template["resources"]
        self.assertIn("sharedApim", gateway_resources)
        self.assertTrue(gateway_resources["sharedApim"].get("existing"))
        self.assertNotIn("sharedApimDiagnostics", gateway_resources)
        realtime = gateway_resources["sharedRealtimeApi"]
        self.assertIs(realtime["existing"], True)
        self.assertNotIn("properties", realtime)
        self.assertNotIn("sharedRealtimeOperation", gateway_resources)
        self.assertTrue(gateway_resources["sharedRealtimeHandshake"].get("existing"))
        self.assertEqual(
            "Microsoft.ApiManagement/service/apis/operations/policies",
            gateway_resources["sharedRealtimeApiPolicy"]["type"],
        )
        self.assertIn(
            "onHandshake",
            json.dumps(gateway_resources["sharedRealtimeApiPolicy"]["name"]),
        )
        for name in ("sharedProxyModelSubscription", "sharedApiRealtimeSubscription", "proxyApp"):
            self.assertIs(gateway_resources[name]["existing"], True)
            self.assertNotIn("dependsOn", gateway_resources[name])
            self.assertNotIn("properties", gateway_resources[name])
        self.assertIn("parameters('sharedApimName')", json.dumps(gateway_resources["sharedModelsApi"]))
        self.assertNotIn("properties", gateway_resources["sharedApimOpenAiUsers"])
        self.assertIn("parameters('sharedApimGatewayUrl')", json.dumps(gateway_template["variables"]["hostEnv"]))

        ga_api = gateway_resources["sharedRealtimeGaApi"]
        self.assertIs(ga_api["existing"], True)
        self.assertNotIn("properties", ga_api)
        self.assertNotEqual(gateway_resources["sharedRealtimeGaApi"]["name"], gateway_resources["sharedRealtimeApi"]["name"])
        self.assertTrue(gateway_resources["sharedRealtimeGaHandshake"].get("existing"))
        self.assertEqual(
            "Microsoft.ApiManagement/service/apis/operations/policies",
            gateway_resources["sharedRealtimeGaApiPolicy"]["type"],
        )
        for name in ("sharedRealtimeGaApi", "sharedRealtimeGaHandshake", "sharedRealtimeGaApiPolicy", "sharedApiRealtimeGaSubscription"):
            self.assertEqual(gateway_resources[name].get("condition"), "[parameters('realtimeGaEnabled')]")
        ga_subscription = gateway_resources["sharedApiRealtimeGaSubscription"]
        self.assertIs(ga_subscription["existing"], True)
        self.assertNotIn("properties", ga_subscription)
        self.assertNotEqual(ga_subscription["name"], gateway_resources["sharedApiRealtimeSubscription"]["name"])
        self.assertFalse(template["parameters"]["realtimeGaEnabled"]["defaultValue"])
        self.assertFalse(gateway_template["parameters"]["realtimeGaEnabled"]["defaultValue"])
        self.assertEqual(template["parameters"]["realtimeProtocol"]["defaultValue"], "preview")
        self.assertEqual(template["parameters"]["realtimeProtocol"]["allowedValues"], ["preview", "ga"])
        self.assertEqual(gateway_template["outputs"]["realtimeGaGatewayKey"]["type"].lower(), "securestring")
        self.assertIn("[if(parameters('realtimeGaEnabled'),", gateway_template["outputs"]["realtimeGaGatewayKey"]["value"])
        self.assertIn("[if(parameters('realtimeGaEnabled'),", gateway_template["outputs"]["realtimeGaGatewayUrl"]["value"])
        api_template = template["resources"]["api"]["properties"]["template"]
        self.assertFalse(api_template["parameters"]["realtimeGaEnabled"]["defaultValue"])
        self.assertEqual(api_template["parameters"]["realtimeProtocol"]["defaultValue"], "preview")
        self.assertEqual(api_template["parameters"]["realtimeGaGatewayApiKey"]["type"].lower(), "securestring")
        self.assertIn("AI4IA_REALTIME_GA_ENABLED", json.dumps(api_template["variables"]["realtimeGaEnv"]))
        self.assertIn("AI4IA_REALTIME_PROTOCOL", json.dumps(api_template["variables"]["realtimeGaEnv"]))
        self.assertIn("realtime-ga-gateway-api-key", json.dumps(api_template["variables"]["realtimeGaGatewaySecrets"]))

        speech_api = gateway_resources["sharedSpeechVoiceLiveApi"]
        self.assertIs(speech_api["existing"], True)
        self.assertNotIn("properties", speech_api)
        self.assertNotEqual(gateway_resources["sharedSpeechVoiceLiveApi"]["name"], gateway_resources["sharedRealtimeApi"]["name"])
        self.assertTrue(gateway_resources["sharedSpeechVoiceLiveHandshake"].get("existing"))
        self.assertEqual(
            "Microsoft.ApiManagement/service/apis/operations/policies",
            gateway_resources["sharedSpeechVoiceLiveApiPolicy"]["type"],
        )
        self.assertIn(
            "onHandshake",
            json.dumps(gateway_resources["sharedSpeechVoiceLiveApiPolicy"]["name"]),
        )
        speech_subscription = gateway_resources["sharedSpeechVoiceLiveSubscription"]
        self.assertIs(speech_subscription["existing"], True)
        self.assertNotIn("properties", speech_subscription)
        self.assertIn(
            "variables('speechVoiceLiveSubscriptionName')",
            json.dumps(gateway_resources["sharedSpeechVoiceLiveSubscription"]["name"]),
        )
        # Resolving through the variable proves the workload-derived name still yields
        # the original 'ai4ia-api-speech-voice-live' for the default workload, so the
        # parameterization did not silently rename (and re-key) a live subscription.
        self.assertEqual(
            "[format('{0}-api-speech-voice-live', parameters('workload'))]",
            gateway_template["variables"]["speechVoiceLiveSubscriptionName"],
        )
        self.assertNotEqual(
            speech_subscription["name"],
            gateway_resources["sharedApiRealtimeSubscription"]["name"],
        )
        speech_rbac = gateway_resources[
            "sharedApimSpeechVoiceLiveFoundryUser"
        ]
        self.assertIs(speech_rbac["existing"], True)
        self.assertNotIn("properties", speech_rbac)
        # Voice Live 2026-04-10 requires both roles. The existing account loop
        # supplies Cognitive Services User; the scalar assignment supplies
        # Foundry User (formerly Azure AI User) only to the selected account.
        self.assertEqual(
            "a97b65f3-24c7-4388-baec-2e87135dc908",
            gateway_template["variables"]["cognitiveUserRoleId"],
        )
        self.assertEqual(
            "53ca6127-db72-4b80-b1b0-d745d6d5456d",
            gateway_template["variables"]["foundryUserRoleId"],
        )
        self.assertFalse(
            gateway_template["parameters"]["speechVoiceLiveEnabled"]["defaultValue"]
        )
        self.assertFalse(
            template["parameters"]["speechVoiceLiveEnabled"]["defaultValue"]
        )
        self.assertEqual(
            {"value": "[parameters('speechVoiceLiveEnabled')]"},
            template["resources"]["gateway"]["properties"]["parameters"][
                "speechVoiceLiveEnabled"
            ],
        )
        speech_resource_names = (
            "speechVoiceLiveWssEndpointValue",
            "speechVoiceLiveAudienceValue",
            "sharedSpeechVoiceLiveApi",
            "sharedSpeechVoiceLiveHandshake",
            "sharedSpeechVoiceLiveApiPolicy",
            "sharedSpeechVoiceLiveSubscription",
            "speechVoiceLiveAccount",
            "sharedApimSpeechVoiceLiveFoundryUser",
        )
        for name in speech_resource_names:
            self.assertEqual(
                "[parameters('speechVoiceLiveEnabled')]",
                gateway_resources[name].get("condition"),
                f"{name} must be controlled by the Speech feature flag",
            )
        speech_url_output = gateway_template["outputs"]["speechVoiceLiveGatewayUrl"][
            "value"
        ]
        speech_key_output = gateway_template["outputs"]["speechVoiceLiveGatewayKey"][
            "value"
        ]
        self.assertEqual(
            "[if(parameters('speechVoiceLiveEnabled'), format('{0}/speech/voice-live', parameters('sharedApimGatewayUrl')), '')]",
            speech_url_output,
        )
        self.assertEqual(
            "[if(parameters('speechVoiceLiveEnabled'), listSecrets('sharedSpeechVoiceLiveSubscription', '2024-05-01').primaryKey, '')]",
            speech_key_output,
        )
        self.assertIn("sharedApimCognitiveUsers", gateway_resources)
        self.assertIn("foundryUserRoleId", json.dumps(speech_rbac))
        self.assertTrue(gateway_resources["speechVoiceLiveAccount"].get("existing"))
        # RBAC is a single scalar assignment (one account), never a `copy`/array
        # loop like sharedApimCognitiveUsers/sharedApimOpenAiUsers above.
        self.assertNotIn(
            "copy", gateway_resources["sharedApimSpeechVoiceLiveFoundryUser"]
        )
        self.assertNotIn("sharedApimSpeechVoiceLiveUser", gateway_resources)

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

    def test_compiled_arm_creates_fragments_before_api_policy(self) -> None:
        gateway_path = ROOT / "infra/modules/gateway.bicep"
        bicep = shutil.which("bicep")
        if bicep:
            command = [bicep, "build", str(gateway_path), "--stdout"]
        else:
            az = shutil.which("az")
            if not az:
                self.skipTest("Bicep CLI and Azure CLI are unavailable")
            command = [
                az,
                "bicep",
                "build",
                "--file",
                str(gateway_path),
                "--stdout",
                "--only-show-errors",
            ]
        completed = subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        template = json.loads(completed.stdout.lstrip("\ufeff"))
        resources = template["resources"]
        self.assertIs(resources["sharedModelsApiPolicy"]["existing"], True)
        self.assertNotIn("dependsOn", resources["sharedModelsApiPolicy"])
        self.assertNotIn("properties", resources["sharedModelsApiPolicy"])
        definitions = [
            *template["variables"]["endpointSelectionFragmentDefinitions"],
            *template["variables"]["priorityPolicyFragmentDefinitions"],
        ]
        self.assertEqual(
            [
                *gateway_generator.CATALOG_FRAGMENT_IDS,
                gateway_generator.SETUP_FRAGMENT_ID,
                *gateway_generator.PRIORITY_FRAGMENT_IDS,
            ],
            [definition["baseName"] for definition in definitions],
        )
        fragment_resource = resources["sharedModelPolicyFragments"]
        self.assertIn("uniqueString", fragment_resource["name"])
        normalized_copy = next(
            variable
            for variable in template["variables"]["copy"]
            if variable["name"] == "normalizedModelPolicyFragmentDefinitions"
        )
        self.assertEqual(
            "[length(variables('modelPolicyFragmentDefinitions'))]",
            normalized_copy["count"],
        )
        self.assertEqual(
            "[replace(variables('modelPolicyFragmentDefinitions')[copyIndex('normalizedModelPolicyFragmentDefinitions')].value, '\r\n', '\n')]",
            normalized_copy["input"]["value"],
        )
        compiled_fragment = resources["sharedModelPolicyFragments"]
        self.assertIn(
            "normalizedModelPolicyFragmentDefinitions",
            compiled_fragment["name"],
        )
        self.assertIs(compiled_fragment["existing"], True)
        self.assertNotIn("properties", compiled_fragment)
        self.assertIn(
            "reduce(variables('normalizedModelPolicyFragmentDefinitions')",
            template["variables"]["modelApiPolicyValue"],
        )
        compiled_fragment_contract = json.dumps(
            {
                "policy": template["variables"]["modelApiPolicyValue"],
                "shared": resources["sharedModelPolicyFragments"],
            }
        )
        self.assertNotIn(
            "uniqueString(variables('modelPolicyFragmentDefinitions')",
            compiled_fragment_contract,
        )
        self.assertNotIn(
            "variables('modelPolicyFragmentDefinitions')[copyIndex()].value",
            compiled_fragment_contract,
        )
        self.assertIs(resources["sharedModelsApiPolicy"]["existing"], True)
        self.assertNotIn("properties", resources["sharedModelsApiPolicy"])

    def test_live_compiler_harness_has_exact_name_cleanup_guards(self) -> None:
        harness = (
            ROOT / "scripts/test-apim-policy-compiler.ps1"
        ).read_text(encoding="utf-8")
        self.assertIn("[guid]::NewGuid()", harness)
        self.assertIn("Assert-DiagnosticName", harness)
        self.assertIn("'If-Match' = '*'", harness)
        self.assertIn("finally {", harness)
        self.assertIn("CLEANUP_VERIFIED_ABSENT_API=", harness)
        self.assertIn("CLEANUP_VERIFIED_ABSENT_FRAGMENT=", harness)
        self.assertNotIn("azd provision", harness)
        self.assertNotIn("az deployment", harness)
        for fragment_id in (
            *gateway_generator.CATALOG_FRAGMENT_IDS,
            gateway_generator.SETUP_FRAGMENT_ID,
            *gateway_generator.PRIORITY_FRAGMENT_IDS,
        ):
            self.assertIn(fragment_id, harness)

    def test_governance_features_default_off_and_fail_closed(self) -> None:
        main = (ROOT / "infra/main.bicep").read_text(encoding="utf-8")
        gateway = (ROOT / "infra/modules/gateway.bicep").read_text(encoding="utf-8")
        parameters = json.loads(
            (ROOT / "infra/main.parameters.json").read_text(encoding="utf-8")
        )["parameters"]
        self.assertIn("param proxyPrioritiesEnabled bool = false", main)
        self.assertEqual(parameters["proxyPrioritiesEnabled"]["value"].rsplit("=", 1)[-1], "false}")
        for name in ("UseProfiles", "AsyncModeEnabled"):
            self.assertIn(f"{{ name: '{name}', value: 'false' }}", gateway)
        self.assertIn("{ name: 'EVENT_LOGGERS', value: 'none' }", gateway)
        self.assertNotIn("UserConfigUrl", gateway)
        self.assertIn("LogAllRequestHeaders', value: 'false'", gateway)
        self.assertIn("LogAllResponseHeaders', value: 'false'", gateway)

    def test_priority_reservation_uses_the_env_name_the_parser_reads(self) -> None:
        """gateway.bicep must emit `PriorityWorkers` (plural), not `PriorityWorker`.

        Only the plural key reaches `PriorityWorkerDict`, which is what
        `WorkerFactory` reserves from. The singular name is a real property on
        `ProxyConfig` but nothing converts it into that dictionary, so it parses,
        validates, and is discarded -- leaving band 1 (admins) with zero reserved
        workers while every surface reports the feature as enabled. The parser
        side of this coupling is pinned by
        `proxy/AI4IA.Proxy.Tests/PriorityWorkerConfigTests.cs`.
        """
        gateway = (ROOT / "infra/modules/gateway.bicep").read_text(encoding="utf-8")
        self.assertIn(
            "{ name: 'PriorityWorkers', value: proxyPrioritiesEnabled "
            "? proxyPriorityWorkers : '' }",
            gateway,
        )
        # The singular name must not come back, including as a second "belt and
        # braces" entry -- two variables that look interchangeable but are not is
        # exactly what made this inert the first time.
        self.assertNotIn("name: 'PriorityWorker'", gateway)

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

    def _model_parts(self):
        source = ElementTree.parse(gateway_generator.PRIORITY_POLICY_PATH).getroot()
        wrapper, fragments = gateway_generator.generate_priority_policies()
        self.assertLess(
            wrapper.index('fragment-id="simplel7proxy_inbound_pre_32"'),
            wrapper.index('fragment-id="simplel7proxy_inbound_post_32"'),
        )
        generated_inbound = ElementTree.Element("inbound")
        for fragment in fragments[:2]:
            generated_inbound.extend(ElementTree.fromstring(fragment))
        inbound, backend = source.find("inbound"), source.find("backend")
        assert inbound is not None and backend is not None
        # Resolve the actual default-off auth fragment's ordinary branch. Its
        # system-MI boundary is still unconditional after provider selection.
        auth = ElementTree.parse(ROOT / "infra/policies/claude-disabled.xml").getroot()
        ordinary = auth.find("./choose/otherwise/authentication-managed-identity")
        assert ordinary is not None
        auth_reference = inbound.find("./include-fragment[@fragment-id='claude_auth_v1']")
        self.assertIsNotNone(auth_reference)
        self.assertIs(list(inbound)[-1], auth_reference)
        inbound.remove(auth_reference)
        inbound.append(ElementTree.fromstring(ElementTree.tostring(ordinary)))
        self.assertIn('fragment-id="claude_auth_v1"', wrapper)
        generated_inbound.append(ElementTree.fromstring(ElementTree.tostring(ordinary)))
        return (
            ("source", inbound, backend),
            ("generated", generated_inbound, ElementTree.fromstring(fragments[2])),
        )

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

    @staticmethod
    def _branch_query(branch, query):
        rewrite = branch.find("rewrite-uri")
        assert rewrite is not None
        result = dict(query) if rewrite.get("copy-unmatched-params") == "true" else {}
        for node in branch.findall("set-query-parameter"):
            assert node.get("exists-action") == "override"
            result[node.attrib["name"]] = [node.findtext("value")]
        return result

    def test_model_source_and_generated_boundary_preserve_managed_identity(
        self,
    ) -> None:
        for label, inbound, backend in self._model_parts():
            with self.subTest(policy=label):
                self._assert_boundary(inbound)
                identity = inbound.find("authentication-managed-identity")
                self.assertEqual(
                    identity.get("output-token-variable-name"),
                    "managed-id-access-token",
                )
                mi_branches = [
                    node
                    for node in backend.iter("when")
                    if '"MI"' in node.get("condition", "")
                ]
                self.assertEqual(len(mi_branches), 1)
                auth = mi_branches[0].find("set-header[@name='Authorization']")
                self.assertIsNotNone(auth)
                self.assertEqual(auth.get("exists-action"), "override")
                self.assertIn('"Bearer "', auth.findtext("value"))
                self.assertIn('"managed-id-access-token"', auth.findtext("value"))
                self.assertEqual(
                    backend.findall(
                        ".//set-header[@name='Authorization'][@exists-action='delete']"
                    ),
                    [],
                    "backend retries must preserve the newly established MI bearer",
                )

    def test_every_model_rewrite_branch_keeps_its_provider_query_contract(self) -> None:
        request_query = {
            self.QUERY: ["synthetic-subscription-key", "second-value"],
            "api-version": ["2024-10-21"],
            "tracking": ["preserve-on-openai"],
        }
        expected = (
            ("decision", "false", {}),
            ("anthropic", "false", {}),
            ("mai-image", "false", {}),
            ("mai-chat", "false", {}),
            ("bfl", "false", {"api-version": ["preview"]}),
            ("mistral-ocr", "false", {"api-version": ["2024-05-01-preview"]}),
            # This one shared branch serves Chat/Responses, embeddings, audio,
            # image operation paths. Keep its query
            # passthrough; credential deletion must happen before every branch.
            (
                "openai",
                "true",
                {"api-version": ["2024-10-21"], "tracking": ["preserve-on-openai"]},
            ),
        )
        for label, inbound, backend in self._model_parts():
            self._assert_boundary(inbound)
            _, query = self._delete_projection(inbound, {}, request_query)
            branches = [
                node for node in backend.iter() if node.find("rewrite-uri") is not None
            ]
            self.assertEqual(
                len(branches), len(expected), "every real provider rewrite is covered"
            )
            for branch, (provider, copy_query, wanted) in zip(
                branches, expected, strict=True
            ):
                with self.subTest(policy=label, provider=provider):
                    self.assertEqual(
                        branch.find("rewrite-uri").get("copy-unmatched-params"),
                        copy_query,
                    )
                    self.assertEqual(self._branch_query(branch, query), wanted)

    def test_realtime_preserves_deployment_and_api_version(self) -> None:
        models = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
        for policy in (
            gateway_generator.generate_realtime_policy(models),
            gateway_generator.REALTIME_OUTPUT_PATH.read_text(encoding="utf-8"),
        ):
            inbound = ElementTree.fromstring(policy).find("inbound")
            self._assert_boundary(inbound)
            selector = next(
                name
                for name in re.findall(r"&quot;([^&]+)&quot;\.Equals", policy)
                if "-glbl" in name
            )
            _, query = self._delete_projection(
                inbound,
                {},
                {
                    self.QUERY: ["synthetic-subscription-key"],
                    "deployment": [selector],
                    "api-version": ["2025-04-01-preview"],
                },
            )
            self.assertEqual(
                query, {"deployment": [selector], "api-version": ["2025-04-01-preview"]}
            )
            self.assertEqual(
                inbound.find("authentication-managed-identity").get("resource"),
                "https://cognitiveservices.azure.com",
            )
            gateway_generator.validate_realtime_policy(policy, "realtime fixture")

    def test_ga_strips_preview_selectors_and_credentials_only_on_its_route(self) -> None:
        models = json.loads((ROOT / "infra/models.json").read_text(encoding="utf-8"))
        headers = {
            self.HEADER: ["subscription"], "OpenAI-Beta": ["realtime=v1"],
            "Authorization": ["Bearer synthetic"], "api-key": ["synthetic"],
            "x-api-key": ["synthetic"], "S7P-KEY": ["synthetic"],
        }
        query = {
            self.QUERY: ["subscription"], "model": ["catalog-target"],
            "api-version": ["preview"], "deployment": ["wrong-target"],
            "api-key": ["synthetic"], "intent": ["transcription"],
        }
        for ga in (False, True):
            policy = gateway_generator.generate_realtime_policy(models, ga=ga)
            inbound = ElementTree.fromstring(policy).find("inbound")
            projected_headers, projected_query = self._delete_projection(inbound, headers, query)
            if ga:
                self.assertEqual(projected_headers, {})
                self.assertEqual(projected_query, {"model": ["catalog-target"]})
                for tag, name in (
                    ("set-header", "OpenAI-Beta"), ("set-query-parameter", "api-version"),
                    ("set-query-parameter", "deployment"), ("set-query-parameter", "intent"),
                ):
                    strip = f'    <{tag} name="{name}" exists-action="delete" />\n'
                    self.assertIn(strip, policy)
                    with self.assertRaises(ValueError):
                        gateway_generator.validate_realtime_policy(
                            policy.replace(strip, ""), "missing GA strip", ga=True,
                        )
            else:
                self.assertEqual(projected_headers["openai-beta"], ["realtime=v1"])
                self.assertEqual(projected_query["api-version"], ["preview"])
                self.assertEqual(projected_query["deployment"], ["wrong-target"])
            gateway_generator.validate_realtime_policy(policy, "control", ga=ga)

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
        variants = [
            (label, inbound, self.HEADER, self.QUERY)
            for label, inbound, _ in self._model_parts()
        ]
        realtime = gateway_generator.REALTIME_OUTPUT_PATH.read_text(encoding="utf-8")
        variants.append(
            (
                "realtime",
                ElementTree.fromstring(realtime).find("inbound"),
                self.HEADER,
                self.QUERY,
            )
        )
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

    def test_realtime_validator_rejects_missing_and_post_identity_strips(self) -> None:
        policy = gateway_generator.REALTIME_OUTPUT_PATH.read_text(encoding="utf-8")
        gateway_generator.validate_realtime_policy(policy, "valid realtime")
        for tag, name in (
            ("set-header", self.HEADER),
            ("set-query-parameter", self.QUERY),
            ("set-header", "Authorization"),
        ):
            for mutation in ("remove", "skip", "after-auth"):
                with self.subTest(credential=name, mutation=mutation):
                    root = ElementTree.fromstring(policy)
                    inbound = root.find("inbound")
                    strip = inbound.find(f"{tag}[@name='{name}']")
                    self.assertIsNotNone(strip, f"missing strip: {name}")
                    if mutation == "skip":
                        strip.set("exists-action", "skip")
                    else:
                        inbound.remove(strip)
                        if mutation == "after-auth":
                            inbound.append(strip)
                    with self.assertRaisesRegex(ValueError, "must strip caller"):
                        gateway_generator.validate_realtime_policy(
                            ElementTree.tostring(root, encoding="unicode"),
                            "mutated realtime",
                        )

    def test_existing_speech_and_code_interpreter_boundaries_stay_valid(self) -> None:
        for filename, header, validator in (
            (
                "speech-voice-live.xml",
                self.HEADER,
                gateway_generator.validate_speech_voice_live_policy,
            ),
            (
                "code-interpreter-routing.xml",
                "api-key",
                gateway_generator.validate_code_interpreter_policy,
            ),
            (
                "photo-avatars.xml",
                self.HEADER,
                gateway_generator.validate_photo_avatar_policy,
            ),
        ):
            with self.subTest(policy=filename):
                policy = (ROOT / "infra/policies" / filename).read_text(
                    encoding="utf-8"
                )
                self._assert_boundary(
                    ElementTree.fromstring(policy).find("inbound"), header
                )
                validator(policy, filename)

if __name__ == "__main__":
    unittest.main()
