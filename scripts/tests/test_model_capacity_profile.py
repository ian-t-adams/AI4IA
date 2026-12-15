"""Capacity-profile allocation and IaC wiring contracts."""

from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.tests._loader import load_script
from scripts.tests._production_fixture import SUBSCRIPTION, production_document

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from _external_model_deployments import load_external_model_deployments
import _capacity_evidence as evidence
import _production_capacity as production

ROOT = Path(__file__).resolve().parents[2]
PREFLIGHT = ROOT / "scripts" / "check-model-availability.py"

preflight = load_script(
    "check_model_availability_capacity_profile",
    PREFLIGHT,
)
validator = load_script("production_feature_prereqs", ROOT / "scripts" / "validate-feature-prereqs.py")
generator = load_script("production_catalog_generator", ROOT / "scripts" / "gen-model-catalog.py")
catalog_validator = load_script("capacity_catalog_validator", ROOT / "scripts" / "validate-catalog.py")


def _models(sku: str = "GlobalStandard") -> dict:
    return {
        "naming": {
            "subscriptionToken": "sub",
            "pattern": "{model}-{subscriptionToken}-{region}-{skuShort}",
            "skuShort": {
                "GlobalStandard": "glbl",
                "DataZoneStandard": "dz",
                "Standard": "std",
            },
        },
        "regions": {
            "eastus2": {"dataZone": "US", "primary": True},
            "swedencentral": {"dataZone": "EU", "primary": True},
        },
        "catalog": [
            {
                "name": "model-a",
                "format": "OpenAI",
                "category": "chat",
                "deployments": [
                    {"region": "eastus2", "sku": sku, "capacity": 50, "version": "1"},
                    {
                        "region": "swedencentral",
                        "sku": sku,
                        "capacity": 50,
                        "version": "1",
                    },
                ],
            }
        ],
    }


class ExternalDeploymentInventoryTests(unittest.TestCase):
    def test_external_manifest_is_literal_exact_and_unique(self):
        declarations = load_external_model_deployments()
        self.assertEqual(len(declarations), 9)
        self.assertEqual(len({
            (row["accountId"].casefold(), row["deploymentName"].casefold())
            for row in declarations
        }), 9)
        # The Fal video deployments moved to the gateway-owned account.
        self.assertFalse([
            row for row in declarations
            if row["deploymentName"].casefold().startswith("fal-")
        ])
        decision = [row for row in declarations if row["modelName"] == "Microsoft-Decision-1.1"]
        self.assertEqual(decision, [{
            "accountId": (
                "/subscriptions/e852113b-6cb5-441c-ac68-26cff884e479/"
                "resourceGroups/rg-ai4ia-slurmfactory/providers/Microsoft.CognitiveServices/"
                "accounts/mf-aiforia-slurmfactory-eastus2-vypvgrncoed2o"
            ),
            "deploymentName": "decision-1-1-slurmfactory-eastus2-dz",
            "modelFormat": "Microsoft", "modelName": "Microsoft-Decision-1.1",
            "modelVersion": "1", "sku": "DataZoneStandard",
        }])
        self.assertEqual(
            {
                row["deploymentName"]
                for row in declarations
                if row["deploymentName"].startswith("gpt-6.2-")
            },
            {
                "gpt-6.2-astra",
                "gpt-6.2-astra-dz",
                "gpt-6.2-sol",
                "gpt-6.2-sol-dz",
            },
        )
        for deployment_name in ("gpt-6.2-astra-dz", "gpt-6.2-sol-dz"):
            with self.subTest(deployment=deployment_name):
                matches = [
                    row for row in declarations
                    if row["deploymentName"] == deployment_name
                ]
                self.assertEqual(len(matches), 2)
                self.assertNotEqual(matches[0]["accountId"], matches[1]["accountId"])

    def test_external_manifest_rejects_wildcards_and_prefixes(self):
        template = load_external_model_deployments()[0]
        for invalid_name in ("fal-*", "fal-ltx-"):
            with self.subTest(name=invalid_name), tempfile.TemporaryDirectory() as directory:
                row = {**template, "deploymentName": invalid_name}
                path = Path(directory) / "manifest.json"
                path.write_text(
                    json.dumps({"schemaVersion": 1, "deployments": [row]}),
                    encoding="utf-8",
                )
                with self.assertRaisesRegex(ValueError, "literal exact identifier"):
                    load_external_model_deployments(path)
        for invalid_version in ("", "*", "1*", "1-", "1\n", "2", "X"):
            with self.subTest(version=invalid_version), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "manifest.json"
                path.write_text(
                    json.dumps({"schemaVersion": 1, "deployments": [
                        {**template, "modelVersion": invalid_version},
                    ]}),
                    encoding="utf-8",
                )
                with self.assertRaisesRegex(ValueError, "literal exact identifier"):
                    load_external_model_deployments(path)
        for field in ("deploymentName", "modelFormat", "modelName", "sku"):
            for value in ("X", "x*"):
                with self.subTest(field=field, value=value), tempfile.TemporaryDirectory() as directory:
                    path = Path(directory) / "manifest.json"
                    path.write_text(
                        json.dumps({"schemaVersion": 1, "deployments": [
                            {**template, field: value},
                        ]}),
                        encoding="utf-8",
                    )
                    with self.assertRaisesRegex(ValueError, "literal exact identifier"):
                        load_external_model_deployments(path)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "manifest.json"
            extra = {**template, "deploymentNamePrefix": "fal-"}
            path.write_text(
                json.dumps({"schemaVersion": 1, "deployments": [extra]}),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "unsupported shape"):
                load_external_model_deployments(path)
            path.write_text(
                json.dumps({"schemaVersion": 1, "deployments": [template, template]}),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "duplicate identity"):
                load_external_model_deployments(path)


class CliDiagnosticPrivacyTests(unittest.TestCase):
    PAYLOADS = (
        "client_secret=synthetic-secret",
        "Authorization: Basic c3ludGhldGlj",
        "Cookie: synthetic-session",
        "X-Unknown-Credential: synthetic-private-value",
        '{"credentials":{"unrecognized":"synthetic-private-value"}}',
        "synthetic-private-value\n\x1b[31mforged diagnostic\x1b[0m",
        "synthetic-private-value" * 2048,
    )

    def test_preflight_direct_entry_points_withhold_failure_payloads(self):
        for payload in self.PAYLOADS:
            failed = subprocess.CompletedProcess(["az"], 1, stdout=payload, stderr=payload)
            calls = (
                ("account show", lambda: preflight.active_subscription("sub"), [failed]),
                ("account inventory", lambda: preflight._json_result(failed, "account inventory"), []),
                ("quota in eastus2", lambda: preflight.quota_usage("eastus2"), [failed]),
                ("offerings in eastus2", lambda: preflight.offered_models("eastus2"), [failed]),
                ("resource group rg-demo-example", lambda: preflight.existing_deployment_inventory(
                    _models(), resource_group="rg-demo-example", environment_name="example",
                ), [failed]),
                ("accounts in rg-demo-example", lambda: preflight.existing_deployment_inventory(
                    _models(), resource_group="rg-demo-example", environment_name="example",
                ), [subprocess.CompletedProcess(["az"], 0, stdout="true", stderr=""), failed]),
            )
            for operation, call, results in calls:
                output = io.StringIO()
                with (
                    self.subTest(operation=operation, payload=payload[:64]),
                    patch.object(preflight, "_az", side_effect=results) as read,
                    contextlib.redirect_stdout(output),
                    contextlib.redirect_stderr(output),
                    self.assertRaises(SystemExit) as raised,
                ):
                    call()
                diagnostic = str(raised.exception)
                with self.subTest(operation=operation, payload=payload[:64], evidence="diagnostic"):
                    self.assertNotIn(payload, diagnostic)
                    self.assertNotIn("synthetic-", diagnostic)
                    self.assertNotIn("\x1b", diagnostic)
                    self.assertIn(operation, diagnostic)
                    self.assertIn("nonzero exit status", diagnostic)
                    self.assertIn("untrusted error detail withheld", diagnostic)
                    self.assertLess(len(diagnostic), 512)
                    self.assertEqual(output.getvalue(), "")
                    self.assertEqual(read.call_count, len(results))

    def test_preflight_successful_reads_keep_native_results(self):
        for value, call, expected in (
            ({"id": "sub", "name": "fixture", "tenantId": "tenant"},
             lambda: preflight.active_subscription("sub"), {"id": "sub", "name": "fixture", "tenantId": "tenant"}),
            ([{"name": "native quota"}], lambda: preflight.quota_usage("eastus2"), [{"name": "native quota"}]),
            ([], lambda: preflight.offered_models("eastus2"), []),
            (False, lambda: preflight.existing_deployment_inventory(
                _models(), resource_group="rg-demo-example", environment_name="example",
            ), None),
        ):
            result = subprocess.CompletedProcess(["az"], 0, stdout=json.dumps(value), stderr=self.PAYLOADS[0])
            with self.subTest(value=value), patch.object(preflight, "_az", return_value=result) as read:
                actual = call()
            if expected is None:
                self.assertEqual(actual[0], {})
            else:
                self.assertEqual(actual, expected)
            self.assertEqual(preflight._json_result(result, "synthetic operation"), value)
            read.assert_called_once()


class RetainedProductionPreflightTests(unittest.TestCase):
    def fixture(self, runtime=False, provisioning=False):
        models = production_document()
        models["catalog"][0].update(runtimeEnabled=runtime, provisioningEnabled=provisioning)
        policy = production.parse_policy(models, required=True, include_anthropic=False)
        assert policy is not None
        inventory = {}
        for d in policy.scope.catalog.deployments:
            account = f"mf-demo-example-{d.region}-abcdefghijklm"
            inventory[(d.region, d.name.casefold())] = {
                "id": f"{policy.scope.group_path}/providers/Microsoft.CognitiveServices/accounts/{account}/deployments/{d.name}",
                "accountName": account, "region": d.region, "deploymentName": d.name,
                "format": d.model.format, "modelName": d.model.name, "version": d.model.version,
                "sku": d.model.sku, "capacity": 50, "provisioningState": "Succeeded",
                "versionUpgradeOption": "OnceNewDefaultVersionAvailable",
            }
        quotas = {
            region: [{
                "counter": policy.pools[0].assertion["counter"],
                "unit": "Count", "currentValue": 140, "limit": 300,
            }] for region in models["regions"]
        }
        return models, policy, inventory, quotas

    def run_main(
        self, models, inventory, *, limit=300, failure=None, malformed=None,
        profile="production", failure_detail="fixture read failed",
    ):
        calls = []

        def azure(*args):
            calls.append(args)
            operation = args[:4]
            if args[:2] == ("account", "show"):
                result = {"id": SUBSCRIPTION, "name": "fixture"}
            elif args[:2] == ("group", "exists"):
                result = True
            elif args[:3] == ("cognitiveservices", "account", "list"):
                result = [
                    {"name": f"mf-demo-example-{region}-abcdefghijklm", "kind": "AIServices", "location": region}
                    for region in models["regions"]
                ]
                if malformed == "duplicate-account":
                    result.append(dict(result[0]))
                elif malformed == "continued-accounts":
                    result = {"value": result, "nextLink": "unconsumed"}
                elif malformed == "empty-accounts":
                    result = []
                elif isinstance(malformed, tuple):
                    field, value = malformed
                    for account in result:
                        if value is None:
                            account.pop(field)
                        else:
                            account[field] = value
            elif operation == ("cognitiveservices", "account", "deployment", "list"):
                name = args[args.index("--name") + 1]
                if failure == name:
                    return subprocess.CompletedProcess(args, 1, stdout="", stderr=failure_detail)
                result = [{
                    "id": row["id"], "name": row["deploymentName"],
                    "sku": {"name": row["sku"], "capacity": row["capacity"]},
                    "properties": {
                        "model": {"format": row["format"], "name": row["modelName"], "version": row["version"]},
                        "provisioningState": row["provisioningState"],
                        "versionUpgradeOption": row["versionUpgradeOption"],
                    },
                } for row in inventory.values() if row["accountName"] == name]
                if malformed == "continued-deployments":
                    result = {"value": result, "nextLink": "unconsumed"}
                elif malformed == "duplicate-deployment" and result:
                    result.append(dict(result[0]))
            else:
                raise AssertionError(f"unapproved test operation: {args}")
            return subprocess.CompletedProcess(args, 0, stdout=json.dumps(result), stderr="")

        offered = [{
            "model": {
                "format": m["format"], "name": m["name"], "version": d["version"],
                "lifecycleStatus": "GenerallyAvailable", "skus": [{"name": d["sku"]}],
            },
        } for m in models["catalog"] for d in m["deployments"]]
        quota = [{
            "name": {"value": models["productionCapacityPolicy"]["pools"][0]["pool"]["counter"]},
            "unit": "Count", "currentValue": 140, "limit": limit,
        }]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "models.json"
            path.write_text(json.dumps(models), encoding="utf-8")
            env = {
                "AI4IA_MODEL_CAPACITY_PROFILE": profile, "AZURE_SUBSCRIPTION_ID": SUBSCRIPTION,
                "AZURE_ENV_NAME": "example", "AI4IA_WORKLOAD": "demo",
            }
            if malformed == "stale-endpoints":
                env["AZURE_FOUNDRY_ENDPOINTS"] = json.dumps([
                    {"region": region, "accountName": f"mf-demo-example-{region}-nonexistent"}
                    for region in models["regions"]
                ])
            with patch.dict(os.environ, env, clear=True), patch.object(preflight, "MODELS_FILE", path), \
                 patch.object(sys, "argv", ["check-model-availability.py"]), \
                 patch.object(preflight, "_az", side_effect=azure), \
                 patch.object(preflight, "offered_models", return_value=offered) as offers, \
                 patch.object(preflight, "quota_usage", return_value=quota) as quotas, \
                 contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
                try:
                    code = preflight.main()
                except SystemExit as exc:
                    code = str(exc)
        return code, out.getvalue() + err.getvalue(), calls, offers.call_args_list, quotas.call_args_list

    def test_retained_capacity_matches_actual_bicep_and_postprovision_all_profiles(self):
        from scripts.tests.test_bicep_compilation import SourceInventoryCompiledTests
        from scripts.tests.test_postprovision_hard_gates import _run_model

        for profile in ("baseline", "production"):
            for runtime in (False, True):
                for exact in (False, True):
                    with self.subTest(profile=profile, runtime=runtime, exact=exact):
                        models, policy, inventory, _ = self.fixture(runtime=runtime)
                        compiled = SourceInventoryCompiledTests().selections(models, profile)
                        for index, region in enumerate(sorted(models["regions"])):
                            evidence_row = compiled["evidence"][index][0]
                            row = next(item for item in inventory.values() if item["region"] == region)
                            row["capacity"] = evidence_row["capacity"] if exact else 50
                            account_id = policy.scope.account_path(row["accountName"])
                            target = {
                                "accountName": row["accountName"], "accountId": account_id,
                                "region": region, "verificationVersion": 1,
                                "deploymentNames": [],
                                "deploymentEvidence": compiled["evidence"][index],
                            }
                            actual = {
                                "name": row["deploymentName"], "id": row["id"],
                                "sku": {"name": row["sku"], "capacity": row["capacity"]},
                                "properties": {
                                    "model": evidence_row["model"], "provisioningState": "Succeeded",
                                    "versionUpgradeOption": row["versionUpgradeOption"],
                                },
                            }
                            gate = _run_model(overrides={
                                "AZURE_EXPECTED_MODEL_DEPLOYMENTS": json.dumps([target]),
                                "AZURE_SUBSCRIPTION_ID": SUBSCRIPTION,
                                "AZURE_RESOURCE_GROUP": policy.scope.resource_group,
                            }, deployments=[actual])
                            self.assertEqual(gate["results"][0]["status"], "PASS" if exact else "FAIL")
                        code, text, _, _, _ = self.run_main(models, inventory, profile=profile)
                        self.assertEqual(code, 0 if exact else 1, text)
                        if not exact:
                            self.assertIn("retained_deployment_capacity_mismatch", text)

    def test_retained_identity_matches_real_bicep_and_ps_gate_all_profiles(self):
        from scripts.tests.test_bicep_compilation import SourceInventoryCompiledTests
        from scripts.tests.test_postprovision_hard_gates import _run_model

        for profile in ("baseline", "production"):
            for runtime in (False, True):
                models, policy, inventory, _ = self.fixture(runtime=runtime)
                compiled = SourceInventoryCompiledTests().selections(models, profile)
                for index, region in enumerate(sorted(models["regions"])):
                    inventory[(region, compiled["evidence"][index][0]["name"].casefold())]["capacity"] = (
                        compiled["evidence"][index][0]["capacity"]
                    )
                region = "eastus2"
                index = sorted(models["regions"]).index(region)
                key = region, compiled["evidence"][index][0]["name"].casefold()
                for field, value in (
                    (None, None), ("id", inventory[key]["id"].upper()),
                    ("modelName", "different-model"), ("format", "different-format"),
                    ("version", "99"), ("version", ""), ("sku", "Standard"),
                    ("provisioningState", "Failed"), ("versionUpgradeOption", "NoAutoUpgrade"),
                    ("id", inventory[key]["id"].replace(inventory[key]["accountName"], "foreign-account")),
                ):
                    with self.subTest(profile=profile, runtime=runtime, field=field, value=value):
                        actual_inventory = copy.deepcopy(inventory)
                        row = actual_inventory[key]
                        if field is not None:
                            row[field] = value
                        # A rolled version within the same model identity is the desired state.
                        valid = (
                            field is None or value == inventory[key]["id"].upper()
                            or (field == "version" and value == "99")
                        )
                        target = {
                            "region": region, "accountName": row["accountName"],
                            "accountId": policy.scope.account_path(row["accountName"]),
                            "verificationVersion": 1, "deploymentNames": [],
                            "deploymentEvidence": compiled["evidence"][index],
                        }
                        actual = {
                            "name": row["deploymentName"], "id": row["id"],
                            "sku": {"name": row["sku"], "capacity": row["capacity"]},
                            "properties": {
                                "model": {
                                    "name": row["modelName"], "format": row["format"], "version": row["version"],
                                },
                                "provisioningState": row["provisioningState"],
                                "versionUpgradeOption": row["versionUpgradeOption"],
                            },
                        }
                        gate = _run_model(overrides={
                            "AZURE_EXPECTED_MODEL_DEPLOYMENTS": json.dumps([target]),
                            "AZURE_SUBSCRIPTION_ID": SUBSCRIPTION,
                            "AZURE_RESOURCE_GROUP": policy.scope.resource_group,
                        }, deployments=[actual])
                        self.assertEqual(gate["results"][0]["status"], "PASS" if valid else "FAIL")
                        code, text, _, offers, quota_reads = self.run_main(
                            models, actual_inventory, profile=profile,
                        )
                        # Production pool membership stays an operator-reviewed version list:
                        # a rolled version is refused until that review admits it.
                        unreviewed = profile == "production" and field == "version" and value == "99"
                        self.assertEqual(code, 0 if valid and not unreviewed else 1, text)
                        if unreviewed:
                            self.assertIn("unsettled_or_unreviewed_pool_deployment", text)
                        elif not valid:
                            self.assertIn("retained_deployment_", text)
                            self.assertFalse(offers or quota_reads)

    def test_provisioned_identity_drift_still_reconciles_with_legacy_defaults(self):
        for profile in ("baseline",):
            for runtime in ("omitted", False, True):
                with self.subTest(profile=profile, runtime=runtime):
                    models, _, inventory, _ = self.fixture(provisioning=True)
                    del models["catalog"][0]["provisioningEnabled"]
                    if runtime == "omitted":
                        del models["catalog"][0]["runtimeEnabled"]
                    else:
                        models["catalog"][0]["runtimeEnabled"] = runtime
                    for row in inventory.values():
                        row.update(provisioningState="Failed", versionUpgradeOption="NoAutoUpgrade")
                    code, text, _, _, _ = self.run_main(models, inventory, profile=profile)
                    self.assertEqual(code, 0, text)

    def test_retained_identity_requires_each_native_evidence_field(self):
        models, policy, inventory, _ = self.fixture()
        scope = policy.scope
        args = {
            "subscription": scope.subscription, "resource_group": scope.resource_group,
            "environment": scope.environment,
        }
        self.assertEqual(preflight.retained_source_identity_errors(models, inventory, **args), [])
        key = next(iter(inventory))
        for field in (
            "region", "deploymentName", "accountName", "id", "format", "modelName",
            "version", "sku", "provisioningState", "versionUpgradeOption",
        ):
            for value in (None, False, [], {}, 7):
                with self.subTest(field=field, value=value):
                    actual = copy.deepcopy(inventory)
                    actual[key][field] = value
                    errors = preflight.retained_source_identity_errors(models, actual, **args)
                    self.assertEqual(len(errors), 1)
                    self.assertIn("mismatch", errors[0])

    def test_account_filtering_cannot_establish_optional_absence(self):
        models, _, inventory, _ = self.fixture()
        for malformed in (
            ("name", None), ("name", ["account"]), ("name", 123), ("name", " "),
            ("kind", None), ("kind", ["AIServices"]), ("kind", "Other"),
            ("location", None), ("location", ["eastus2"]), ("location", 123),
            ("location", "east-us2"), ("location", "westus"),
            "stale-endpoints",
        ):
            with self.subTest(malformed=malformed):
                code, text, _, offers, quota_reads = self.run_main(
                    models, inventory, limit=190, malformed=malformed,
                )
                self.assertEqual(code, 1, text)
                self.assertIn("production_inventory_unknown", text)
                self.assertFalse(offers or quota_reads)
        code, text, calls, offers, quota_reads = self.run_main(
            models, inventory, limit=190, malformed="empty-accounts",
        )
        self.assertEqual(code, 0, text)
        self.assertFalse(offers or quota_reads)
        self.assertFalse(any(call[:4] == ("cognitiveservices", "account", "deployment", "list") for call in calls))

    def test_confirmed_optional_absence_skips_offers_in_all_profiles(self):
        for profile in ("baseline", "production"):
            models, _, _, _ = self.fixture()
            for model in models["catalog"]:
                for deployment in model["deployments"]:
                    deployment.pop("production", None)
            code, text, _, offers, quota_reads = self.run_main(models, {}, profile=profile)
            self.assertEqual(code, 0, text)
            self.assertFalse(offers or quota_reads)
            for malformed in ("continued-accounts", "continued-deployments", ("kind", None)):
                code, text, _, offers, quota_reads = self.run_main(models, {}, profile=profile, malformed=malformed)
                self.assertNotEqual(code, 0, text)
                self.assertFalse(offers or quota_reads)
            models["catalog"][0]["runtimeEnabled"] = True
            code, text, _, _, _ = self.run_main(models, {}, profile=profile)
            self.assertNotEqual(code, 0, text)

    def test_endpoint_account_identity_requires_strings(self):
        entry = {"region": "eastus2", "accountName": "mf-demo-example-eastus2-abcdefghijklm"}
        self.assertEqual(preflight._foundry_accounts_from_output(json.dumps([entry])), {
            entry["region"]: entry["accountName"],
        })
        for field in entry:
            for value in (None, [], ["eastus2"], 123, True, ""):
                with self.subTest(field=field, value=value):
                    with self.assertRaises(SystemExit):
                        preflight._foundry_accounts_from_output(json.dumps([{**entry, field: value}]))

    def test_retained_capacity_requires_native_positive_integer_evidence(self):
        for profile in ("baseline", "production"):
            models, _, inventory, _ = self.fixture()
            requirements = preflight.catalog_requirements(models, capacity_profile=profile)
            for region, rows in requirements.items():
                inventory[(region, rows[0]["deploymentName"].casefold())]["capacity"] = rows[0]["capacity"]
            self.assertEqual(preflight.retained_capacity_errors(requirements, inventory), [])
            for side in ("expected", "actual"):
                for value in (None, True, False, 0, -1, 1.0, "40"):
                    with self.subTest(profile=profile, side=side, value=value):
                        desired, observed = copy.deepcopy(requirements), copy.deepcopy(inventory)
                        if side == "expected":
                            desired["eastus2"][0]["capacity"] = value
                        else:
                            next(iter(observed.values()))["capacity"] = value
                        errors = preflight.retained_capacity_errors(desired, observed)
                        self.assertEqual(len(errors), 1)
                        self.assertIn("retained_deployment_capacity_unknown", errors[0])

    def test_provisioned_capacity_drift_remains_reconcilable_in_all_profiles(self):
        for profile in ("baseline", "production"):
            for legacy in (False, True):
                with self.subTest(profile=profile, legacy=legacy):
                    models, _, inventory, _ = self.fixture(provisioning=True)
                    if legacy:
                        del models["catalog"][0]["provisioningEnabled"]
                        del models["catalog"][0]["runtimeEnabled"]
                    code, text, _, _, _ = self.run_main(models, inventory, profile=profile)
                    self.assertEqual(code, 0, text)
                    self.assertNotIn("retained_deployment_capacity_", text)

    def test_retained_actual_allocation_with_outside_and_reserves(self):
        for runtime in (False, True):
            models, policy, inventory, quotas = self.fixture(runtime=runtime)
            result = production.check_live_pools(policy, inventory, quotas, include_anthropic=False)[0]
            self.assertEqual(result["currentCatalogAllocation"], 100)
            self.assertEqual(result["proposedCatalogAllocation"], 100)
            self.assertEqual(result["outsideCatalogOrUnattributedAllocation"], 40)
            self.assertEqual(sum(result["reserve"].values()), 90)
            for rows in quotas.values():
                rows[0]["limit"] = 190
            with self.assertRaisesRegex(evidence.EvidenceError, "production_pool_reserve_exceeded"):
                production.check_live_pools(policy, inventory, quotas, include_anthropic=False)
            for limit in (300, 230, 229, 190):
                with self.subTest(runtime=runtime, limit=limit):
                    code, text, _, _, _ = self.run_main(models, inventory, limit=limit)
                    self.assertEqual(code, 1, text)
                    self.assertIn("retained_deployment_capacity_mismatch", text)
                    self.assertNotIn("selected 60", text)
                    if limit < 230:
                        self.assertIn("production_pool_reserve_exceeded", text)
                    else:
                        self.assertIn("selected 100", text)

    def test_provisioned_runtime_off_and_legacy_keep_desired_selection(self):
        for legacy in (False, True):
            models, _, inventory, _ = self.fixture(provisioning=True)
            if legacy:
                del models["catalog"][0]["runtimeEnabled"]
                del models["catalog"][0]["provisioningEnabled"]
            code, text, _, offers, _ = self.run_main(models, inventory, limit=190)
            self.assertEqual(code, 0, text)
            self.assertIn("selected 60", text)
            self.assertEqual(len(offers), 2)

    def test_absence_requires_terminal_inventory_and_only_both_flags_off(self):
        models, policy, _, quotas = self.fixture()
        with self.assertRaisesRegex(evidence.EvidenceError, "optional_deployment_inventory_unknown"):
            production.check_live_pools(policy, {}, quotas, include_anthropic=False)
        self.assertEqual(production.check_live_pools(
            policy, {}, {}, include_anthropic=False, complete_regions=frozenset(models["regions"]),
        ), [])
        for runtime, provisioning in ((False, False), (True, False), (False, True)):
            models, _, _, _ = self.fixture(runtime, provisioning)
            code, text, calls, offers, quota_reads = self.run_main(models, {})
            self.assertEqual(code, 0 if not (runtime or provisioning) else 1, text)
            self.assertEqual(sum(c[:4] == ("cognitiveservices", "account", "deployment", "list") for c in calls), 2)
            if not (runtime or provisioning):
                self.assertEqual(offers, [])
                self.assertEqual(quota_reads, [])

    def test_optional_missing_production_metadata_is_lazy_but_retained_is_not(self):
        models, _, inventory, _ = self.fixture()
        for d in models["catalog"][0]["deployments"]:
            del d["production"]
        self.assertIsNotNone(production.parse_policy(models, required=True, include_anthropic=False))
        code, text, _, offers, quota_reads = self.run_main(models, {})
        self.assertEqual(code, 0, text)
        self.assertFalse(offers or quota_reads)
        code, text, _, offers, quota_reads = self.run_main(models, inventory)
        self.assertEqual(code, 1, text)
        self.assertIn("retained_production_capacity_not_configured", text)
        self.assertFalse(offers or quota_reads)
        models["catalog"][0]["runtimeEnabled"] = True
        with self.assertRaisesRegex(evidence.EvidenceError, "production_deployment_not_configured"):
            production.parse_policy(models, required=True, include_anthropic=False)

    def test_new_staged_identity_does_not_request_offering_or_capacity(self):
        models, _, inventory, _ = self.fixture(provisioning=True)
        staged = copy.deepcopy(models["catalog"][0])
        staged.update(name="staged-model", runtimeEnabled=False, provisioningEnabled=False)
        for d in staged["deployments"]:
            del d["production"]
        models["catalog"].append(staged)
        code, text, _, offers, _ = self.run_main(models, inventory)
        self.assertEqual(code, 0, text)
        self.assertIn("Checking 1 deployments in eastus2", text)
        self.assertEqual(len(offers), 2)
        requirements = preflight.catalog_requirements(models, capacity_profile="production", include_anthropic=False)
        self.assertIsNone(requirements["eastus2"][1]["capacity"])

    def test_retained_exact_evidence_and_integer_bounds_refuse(self):
        mutations = {
            "id": ("wrong", None),
            "accountName": ("other-account", None),
            "deploymentName": ("unknown", None),
            "region": ("other-region", None),
            "format": ("Other", None),
            "modelName": ("unknown", None),
            "version": ("unreviewed", 1, None),
            "sku": ("Standard", None),
            "provisioningState": ("Failed", None),
            "versionUpgradeOption": ("NoAutoUpgrade", None),
            "capacity": (None, True, 0, -1, 50.0, "50", 101, 29),
        }
        for field, values in mutations.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    _, policy, inventory, quotas = self.fixture()
                    next(iter(inventory.values()))[field] = value
                    with self.assertRaises(evidence.EvidenceError):
                        production.check_live_pools(policy, inventory, quotas, include_anthropic=False)

    def test_retained_boolean_capacity_is_not_integer_one(self):
        models, _, inventory, quotas = self.fixture()
        for d in models["catalog"][0]["deployments"]:
            d["capacity"] = 1
            d["production"]["criticalMinimum"] = int(d["production"]["critical"])
        policy = production.parse_policy(models, required=True, include_anthropic=False)
        assert policy is not None
        row = next(iter(inventory.values()))
        row["capacity"] = 1
        self.assertTrue(production.check_live_pools(policy, inventory, quotas, include_anthropic=False))
        row["capacity"] = True
        with self.assertRaisesRegex(evidence.EvidenceError, "invalid_production_integer"):
            production.check_live_pools(policy, inventory, quotas, include_anthropic=False)

    def test_failed_partial_continued_duplicate_inventory_never_establishes_absence(self):
        models, _, inventory, _ = self.fixture()
        for profile in ("baseline", "production"):
            for malformed in ("continued-accounts", "duplicate-account", "continued-deployments", "duplicate-deployment"):
                with self.subTest(profile=profile, malformed=malformed):
                    code, text, _, _, _ = self.run_main(models, inventory, malformed=malformed, profile=profile)
                    self.assertNotEqual(code, 0, text)
            for current in ({}, inventory):
                code, text, _, offers, quota_reads = self.run_main(
                    models, current, failure="mf-demo-example-swedencentral-abcdefghijklm", profile=profile,
                )
                self.assertNotEqual(code, 0, text)
                if profile == "production":
                    self.assertIn("production_inventory_unknown", text)
                self.assertFalse(offers or quota_reads)

    def test_inventory_failures_preserve_region_and_redacted_command_context(self):
        models, _, inventory, _ = self.fixture()
        for profile in ("baseline", "production"):
            with self.subTest(profile=profile):
                code, text, _, offers, quota_reads = self.run_main(
                    models, inventory, profile=profile,
                    failure="mf-demo-example-eastus2-abcdefghijklm",
                    failure_detail=(
                        'synthetic failure\nAuthorization: Bearer private-bearer '
                        '"api_key": "private-key" password=private-password '
                        "https://example.invalid/?sig=private-signature "
                        + "a" * 40
                    ),
                )
                self.assertNotEqual(code, 0)
                self.assertIn("deployment inventory in eastus2", text)
                self.assertIn("SystemExit: account selection/deployment inventory failed", text)
                for private in (
                    "synthetic failure", "private-bearer", "private-key", "private-password",
                    "private-signature", "a" * 40,
                ):
                    self.assertNotIn(private, text)
                self.assertFalse(offers or quota_reads)

    def test_inventory_diagnostic_is_bounded_and_control_safe(self):
        detail = preflight._inventory_diagnostic(SystemExit(
            "synthetic failure\x1b\nabcdefgh.ijklmnop.qrstuvwx " + "word " * 2000,
        ))
        self.assertIn("SystemExit: account selection/deployment inventory failed", detail)
        self.assertNotIn("synthetic failure", detail)
        self.assertNotIn("abcdefgh.ijklmnop.qrstuvwx", detail)
        self.assertLessEqual(len(detail), 512)
        self.assertNotRegex(detail, r"[\x00-\x1f\x7f-\x9f]")

    def test_inventory_diagnostics_never_echo_known_or_unknown_credential_formats(self):
        models, _, inventory, _ = self.fixture()
        for deployment in models["catalog"][0]["deployments"]:
            for row in inventory.values():
                if row["region"] == deployment["region"]:
                    row["capacity"] = deployment["production"]["capacity"]
        payloads = (
            "client_secret=synthetic-secret",
            "Authorization: Basic c3ludGhldGlj",
            "Cookie: synthetic-session",
            "Custom-Unrecognized-Header: short-private-value",
            '{"unknown_credential_field": "unrecognized-private-value"}',
            "not-a-known-header arbitrary-private-text",
            "\x1b[31mclient_secret=private\x1b[0m\n" + "private " * 2000,
        )
        expected = (
            "SystemExit: account selection/deployment inventory failed; "
            "untrusted error detail withheld."
        )
        for payload in payloads:
            with self.subTest(payload=payload[:60]):
                self.assertEqual(preflight._inventory_diagnostic(SystemExit(payload)), expected)
                for profile in ("baseline", "production"):
                    code, text, _, offers, quota_reads = self.run_main(
                        models, inventory, profile=profile,
                        failure="mf-demo-example-eastus2-abcdefghijklm", failure_detail=payload,
                    )
                    self.assertNotEqual(code, 0)
                    self.assertIn(f"ERROR: deployment inventory in eastus2: {expected}", text)
                    self.assertNotIn(payload, text)
                    for private in (
                        "synthetic-secret", "c3ludGhldGlj", "synthetic-session", "short-private-value",
                        "unrecognized-private-value", "arbitrary-private-text", "client_secret=private",
                    ):
                        self.assertNotIn(private, text)
                    self.assertFalse(offers or quota_reads)
        code, text, _, _, _ = self.run_main(models, inventory)
        self.assertEqual(code, 0, text)
        self.assertNotIn(expected, text)

    def test_os_inventory_failure_keeps_typed_reason_without_exception_payload(self):
        models, _, _, _ = self.fixture()
        observed, diagnostics = {}, []
        with patch.object(
            preflight, "_regional_deployment_inventory", side_effect=OSError("private OS payload"),
        ):
            inventory, _ = preflight.existing_deployment_inventory(
                models, resource_group="rg-demo-example", environment_name="example",
                region_reads=observed, diagnostics=diagnostics,
                read=lambda *args: subprocess.CompletedProcess(args, 0, stdout=(
                    "true" if args[:2] == ("group", "exists") else "[]"
                ), stderr=""),
            )
        self.assertEqual(inventory, {})
        self.assertEqual(len(diagnostics), len(models["regions"]))
        self.assertTrue(all(row.status == "unavailable" for row in observed.values()))
        self.assertIn("deployment inventory in eastus2: OSError", diagnostics[0])
        self.assertNotIn("private OS payload", "".join(diagnostics))

    def test_malformed_flags_fail_before_any_reads(self):
        for field in ("runtimeEnabled", "provisioningEnabled"):
            for value in (None, "false", 0, 1, []):
                with self.subTest(field=field, value=value):
                    models, _, _, _ = self.fixture()
                    models["catalog"][0][field] = value
                    for profile in ("baseline", "production"):
                        code, text, calls, offers, quota_reads = self.run_main(models, {}, profile=profile)
                        self.assertEqual(code, 1, text)
                        self.assertIn("invalid_production_model_intent", text)
                        self.assertFalse(calls or offers or quota_reads)


class ProductionProfileTests(unittest.TestCase):
    def test_retired_profile_refuses_without_reading_azure(self):
        parameters = ROOT / "infra" / "main.parameters.json"
        for profile in ("baseline", "maximum"):
            with self.subTest(profile=profile), \
                 patch.dict(os.environ, {"AI4IA_MODEL_CAPACITY_PROFILE": profile}, clear=True), \
                 patch.object(validator, "PARAMETERS_FILE", parameters), \
                 contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(validator.main(), 0 if profile == "baseline" else 1)
            if profile == "baseline":
                self.assertTrue(preflight.catalog_requirements(production_document(), capacity_profile=profile))
            else:
                with self.assertRaisesRegex(evidence.EvidenceError, "invalid_capacity_profile"):
                    preflight.catalog_requirements(production_document(), capacity_profile=profile)

    def test_schema_refuses_retired_deployment_hints(self):
        import jsonschema

        schema = json.loads((ROOT / "infra" / "models.schema.json").read_text(encoding="utf-8"))
        schema_validator = jsonschema.Draft7Validator(schema)
        models = production_document()
        self.assertFalse(list(schema_validator.iter_errors(models)))
        for field, value in (("maxCapacity", 100), ("maxCapacityPool", "global")):
            candidate = copy.deepcopy(models)
            candidate["catalog"][0]["deployments"][0][field] = value
            with self.subTest(field=field):
                self.assertTrue(list(schema_validator.iter_errors(candidate)))
                with tempfile.TemporaryDirectory() as directory:
                    path = Path(directory) / "models.json"
                    for document, expected in ((models, 0), (candidate, 1)):
                        path.write_text(json.dumps(document), encoding="utf-8")
                        with patch.object(catalog_validator, "MODELS", path), \
                             contextlib.redirect_stdout(io.StringIO()):
                            self.assertEqual(catalog_validator.main(), expected)

    def test_configured_selection_and_baseline_parity(self):
        models = production_document()
        for profile, expected in (("baseline", [10, 10]), ("production", [40, 20])):
            requirements = preflight.catalog_requirements(models, capacity_profile=profile)
            self.assertEqual([r["capacity"] for rows in requirements.values() for r in rows], expected)
        self.assertEqual(preflight.catalog_requirements(models, capacity_profile="production")["eastus2"][0]["capacity"], 40)

    def test_missing_policy_review_selection_and_partial_configuration_refuse(self):
        cases = [
            ("productionCapacityPolicy",),
            ("productionCapacityPolicy", "review"),
            ("catalog", 0, "deployments", 0, "production"),
            ("catalog", 0, "deployments", 0, "production", "capacity"),
        ]
        for path in cases:
            with self.subTest(path=path):
                models = production_document()
                parent = models
                for key in path[:-1]:
                    parent = parent[key]
                del parent[path[-1]]
                with self.assertRaises(evidence.EvidenceError):
                    production.parse_policy(models, required=True)
                with self.assertRaises(evidence.EvidenceError):
                    preflight.catalog_requirements(models, capacity_profile="production")
                if path[0] != "productionCapacityPolicy" or len(path) > 1:
                    self.assertEqual(preflight.catalog_requirements(models)["eastus2"][0]["capacity"], 10)

    def test_schema_and_source_validate_configured_fixture(self):
        import jsonschema

        schema = json.loads((ROOT / "infra" / "models.schema.json").read_text())
        models = production_document()
        jsonschema.Draft7Validator(schema).validate(models)
        self.assertIsNotNone(production.parse_policy(models, required=True))
        for value in (None, 0, -1, True, 1.5, 2**53):
            changed = copy.deepcopy(models)
            changed["catalog"][0]["deployments"][0]["production"]["capacity"] = value
            with self.subTest(value=value):
                with self.assertRaises(evidence.EvidenceError):
                    production.parse_policy(changed, required=True)
                with self.assertRaises(jsonschema.ValidationError):
                    jsonschema.Draft7Validator(schema).validate(changed)
        models["productionCapacityPolicy"]["unexpected"] = "typo"
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.Draft7Validator(schema).validate(models)
        with self.assertRaises(evidence.EvidenceError):
            production.parse_policy(models)

    def test_source_bounds_criticality_and_reserves_are_explicit(self):
        for field, value in (
            ("capacity", 29), ("capacity", 101), ("criticalMinimum", 101),
            ("critical", "yes"), ("poolId", "not-a-pool"),
        ):
            models = production_document()
            models["catalog"][0]["deployments"][0]["production"][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(evidence.EvidenceError):
                production.parse_policy(models, required=True)
        models = production_document()
        models["productionCapacityPolicy"]["pools"][0]["reserve"]["replacement"] = 39
        with self.assertRaisesRegex(evidence.EvidenceError, "production_replacement_reserve_too_small"):
            production.parse_policy(models, required=True)
        models["productionCapacityPolicy"]["pools"][0]["reserve"]["replacement"] = 40
        self.assertIsNotNone(production.parse_policy(models, required=True))
        models["catalog"][0]["deployments"][1]["production"]["capacity"] = 41
        with self.assertRaisesRegex(evidence.EvidenceError, "production_replacement_reserve_too_small"):
            production.parse_policy(models, required=True)

    def test_source_rejects_unbound_naming_and_future_review(self):
        models = production_document()
        models["naming"]["pattern"] = "{model}-{region}"
        with self.assertRaisesRegex(evidence.EvidenceError, "unsupported_production_naming_pattern"):
            production.parse_policy(models, required=True)
        models = production_document()
        models["productionCapacityPolicy"]["review"]["reviewedAt"] = "2999-01-01T00:00:00Z"
        with self.assertRaisesRegex(evidence.EvidenceError, "production_review_in_future"):
            production.parse_policy(models, required=True)

    def test_overlapping_counter_or_split_version_policies_are_rejected(self):
        models = production_document()
        extra = copy.deepcopy(models["productionCapacityPolicy"]["pools"][0])
        extra["id"] = "second"
        models["productionCapacityPolicy"]["pools"].append(extra)
        with self.assertRaisesRegex(evidence.EvidenceError, "overlapping_pool_membership"):
            production.parse_policy(models)
        models = production_document()
        models["productionCapacityPolicy"]["pools"][0]["pool"]["model"]["versions"] = ["1"]
        with self.assertRaisesRegex(evidence.EvidenceError, "pool_version_membership_mismatch"):
            production.parse_policy(models)

    def test_disabled_anthropic_does_not_become_an_enabled_missing_deployment(self):
        models = production_document()
        extra = copy.deepcopy(models["catalog"][0])
        extra.update(
            name="partner-model", format="Anthropic", api="anthropic",
            deploymentTarget="external-claude", anthropicThinking="disabled",
            samplingSupported=False, reasoningEffort=["low", "medium", "high"],
        )
        extra["deployments"] = [d for d in extra["deployments"] if d["region"] == "eastus2"]
        for deployment in extra["deployments"]:
            del deployment["production"]
        models["catalog"].append(extra)
        selected = preflight.catalog_requirements(models, capacity_profile="production", include_anthropic=False)
        self.assertEqual(sum(map(len, selected.values())), 2)
        with self.assertRaisesRegex(evidence.EvidenceError, "external_target_production_policy_unsupported"):
            preflight.catalog_requirements(models, capacity_profile="production", include_anthropic=True)

    def test_runtime_catalog_is_allocation_independent(self):
        models = production_document()
        declared = generator.build_catalog(models)
        without_policy = copy.deepcopy(models)
        del without_policy["productionCapacityPolicy"]
        for deployment in without_policy["catalog"][0]["deployments"]:
            del deployment["production"]
        self.assertEqual(declared, generator.build_catalog(without_policy))
        for option in declared["models"][0]["options"]:
            self.assertNotIn("capacity", option)
            self.assertNotIn("production", option)

    def test_real_azd_parameter_validator_refuses_unconfigured_production(self):
        parameters = ROOT / "infra" / "main.parameters.json"
        for profile, expected in (("baseline", 0), ("production", 1)):
            with patch.dict(os.environ, {"AI4IA_MODEL_CAPACITY_PROFILE": profile}, clear=True), \
                 patch.object(validator, "PARAMETERS_FILE", parameters), \
                 contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(validator.main(), expected)
            if expected:
                self.assertIn("production_policy_not_configured", err.getvalue())

    def test_configured_production_through_normal_deployment_parameter_gate(self):
        from scripts.tests.test_feature_prereqs import PROD_ENV

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "models.json"
            path.write_text(json.dumps(production_document(include_cu=True)), encoding="utf-8")
            values = {
                **PROD_ENV, "AI4IA_MODEL_CAPACITY_PROFILE": "production",
                "AZURE_ENV_NAME": "example", "AZURE_SUBSCRIPTION_ID": SUBSCRIPTION,
                "AI4IA_WORKLOAD": "demo",
            }
            for environment, expected in (("example", 0), ("other", 1)):
                with patch.object(validator, "MODELS_FILE", path), \
                     patch.dict(os.environ, {**values, "AZURE_ENV_NAME": environment}, clear=True), \
                     contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(validator.main(require_deployment_attestation=True), expected, err.getvalue())
                if expected:
                    self.assertIn("production_scope_mismatch", err.getvalue())

    def test_unconfigured_production_refuses_before_credential_or_arm_reads_with_control(self):
        class AzureReached(Exception):
            pass

        for profile in production.PROFILES:
            with patch.dict(os.environ, {"AI4IA_MODEL_CAPACITY_PROFILE": profile}, clear=True), \
                 patch.object(sys, "argv", ["check-model-availability.py"]), \
                 patch.object(preflight, "active_subscription", side_effect=AzureReached) as azure, \
                 contextlib.redirect_stderr(io.StringIO()) as err:
                if profile == "production":
                    self.assertEqual(preflight.main(), 1)
                    azure.assert_not_called()
                    self.assertIn("production_policy_not_configured", err.getvalue())
                else:
                    with self.assertRaises(AzureReached):
                        preflight.main()
                    azure.assert_called_once()

    def test_full_normal_preflight_uses_explicit_pools_not_legacy_heuristics(self):
        models = production_document()
        policy = production.parse_policy(models, required=True)
        self.assertIsNotNone(policy)
        calls = []
        accounts = {
            region: f"mf-demo-example-{region}-abcdefghijklm" for region in models["regions"]
        }
        live = {}
        for d in policy.scope.catalog.deployments:
            live[d.region] = [{
                "name": d.name, "sku": {"name": d.model.sku, "capacity": 50},
                "properties": {
                    "model": {"name": d.model.name, "format": d.model.format, "version": d.model.version},
                    "provisioningState": "Succeeded", "versionUpgradeOption": "OnceNewDefaultVersionAvailable",
                },
            }]

        def azure(*args):
            calls.append(args)
            if args[:2] == ("account", "show"):
                result = {"id": SUBSCRIPTION, "name": "fixture"}
            elif args[:2] == ("group", "exists"):
                result = True
            elif args[:3] == ("cognitiveservices", "account", "list"):
                result = [{"name": name, "kind": "AIServices", "location": region} for region, name in accounts.items()]
            elif args[:4] == ("cognitiveservices", "account", "deployment", "list"):
                region = next(region for region, name in accounts.items() if name == args[args.index("--name") + 1])
                result = live[region]
            else:
                raise AssertionError(f"unapproved test operation: {args}")
            return subprocess.CompletedProcess(args, 0, stdout=json.dumps(result), stderr="")

        offered = [
            {"model": {
                "format": d.model.format, "name": d.model.name, "version": d.model.version,
                "lifecycleStatus": "GenerallyAvailable", "skus": [{"name": d.model.sku}],
            }} for d in policy.scope.catalog.deployments
        ]
        quota = [{"name": {"value": policy.pools[0].assertion["counter"]}, "unit": "Count", "currentValue": 140, "limit": 300}]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "models.json"
            path.write_text(json.dumps(models), encoding="utf-8")
            env = {
                "AI4IA_MODEL_CAPACITY_PROFILE": "production", "AZURE_SUBSCRIPTION_ID": SUBSCRIPTION,
                "AZURE_ENV_NAME": "example", "AI4IA_WORKLOAD": "demo",
            }
            with patch.dict(os.environ, env, clear=True), patch.object(preflight, "MODELS_FILE", path), \
                 patch.object(sys, "argv", ["check-model-availability.py"]), patch.object(preflight, "_az", side_effect=azure), \
                 patch.object(preflight, "offered_models", return_value=offered), \
                 patch.object(preflight, "quota_usage", return_value=quota), \
                 patch.object(preflight, "evaluate_shared_quota", side_effect=AssertionError("heuristic forbidden")):
                for limit, expected in ((300, 0), (190, 0), (189, 1)):
                    quota[0]["limit"] = limit
                    with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
                        self.assertEqual(preflight.main(), expected)
                    if expected == 0:
                        self.assertIn("operator_asserted", out.getvalue())
                        self.assertIn("selected 60", out.getvalue())
                        self.assertIn("reserved 90", out.getvalue())
                    else:
                        self.assertIn("production_pool_reserve_exceeded", out.getvalue())
                quota[0]["limit"] = 300
                live["swedencentral"][0]["properties"]["model"]["version"] = "unreviewed"
                with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(preflight.main(), 1)
                self.assertIn("unsettled_or_unreviewed_pool_deployment", out.getvalue())
            self.assertTrue(any(c[:4] == ("cognitiveservices", "account", "deployment", "list") for c in calls))
            self.assertEqual({c[c.index("--name") + 1] for c in calls if c[:4] == ("cognitiveservices", "account", "deployment", "list")}, set(accounts.values()))
            for change in ({"AZURE_SUBSCRIPTION_ID": "22222222-2222-2222-2222-222222222222"}, {"AZURE_ENV_NAME": "other"}):
                with patch.dict(os.environ, {**env, **change}, clear=True), patch.object(preflight, "MODELS_FILE", path), \
                     patch.object(sys, "argv", ["check-model-availability.py"]), \
                     patch.object(preflight, "_az", side_effect=AssertionError("must refuse before Azure")), \
                     contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(preflight.main(), 1)
            for flags in (["--skip-quota"], ["--region", "eastus2"]):
                with patch.dict(os.environ, env, clear=True), patch.object(preflight, "MODELS_FILE", path), \
                     patch.object(sys, "argv", ["check-model-availability.py", *flags]), \
                     patch.object(preflight, "_az", side_effect=AssertionError("must refuse before Azure")), \
                     contextlib.redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(preflight.main(), 1)
                self.assertIn("production_requires_all_pool_quota_reads", err.getvalue())

    def test_unconfigured_retirement_profile_is_unknown_not_attention(self):
        with patch.dict(os.environ, {"AI4IA_MODEL_CAPACITY_PROFILE": "production"}, clear=True), \
             patch.object(sys, "argv", ["check-model-availability.py", "--retirement-report", "unused"]), \
             patch.object(preflight, "_az", side_effect=AssertionError("Azure forbidden")), \
             contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(preflight.main(), 2)

    def test_production_retirement_dispatch_never_enters_quota_preflight(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "models.json"
            path.write_text(json.dumps(production_document()), encoding="utf-8")
            env = {
                "AI4IA_MODEL_CAPACITY_PROFILE": "production", "AZURE_SUBSCRIPTION_ID": SUBSCRIPTION,
                "AZURE_ENV_NAME": "example", "AI4IA_WORKLOAD": "demo",
            }
            with patch.dict(os.environ, env, clear=True), patch.object(preflight, "MODELS_FILE", path), \
                 patch.object(sys, "argv", ["check-model-availability.py", "--retirement-report", str(Path(directory) / "report")]), \
                 patch.object(preflight, "run_retirement_report", return_value=0) as report, \
                 patch.object(preflight, "_az", side_effect=AssertionError("only report reader may read Azure")), \
                 patch.object(preflight, "quota_usage", side_effect=AssertionError("retirement has no quota grant")):
                self.assertEqual(preflight.main(), 0)
            args, models, _bytes = report.call_args.args
            self.assertEqual(args.capacity_profile, "production")
            selected = preflight.catalog_requirements(models, capacity_profile=args.capacity_profile)
            self.assertEqual([d["capacity"] for rows in selected.values() for d in rows], [40, 20])


if __name__ == "__main__":
    unittest.main()
