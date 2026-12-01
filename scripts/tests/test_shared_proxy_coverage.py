"""Contract tests for the shared-proxy model coverage inventory."""
from __future__ import annotations

import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/gen-shared-proxy-coverage.py"
SPEC = importlib.util.spec_from_file_location("gen_shared_proxy_coverage", SCRIPT)
assert SPEC and SPEC.loader
gen = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gen)

COVERAGE = json.loads((ROOT / "docs/shared-proxy-coverage.json").read_text(encoding="utf-8"))
CATALOG = json.loads((ROOT / "app/api/src/ai4ia_api/data/model_catalog.json").read_text(encoding="utf-8"))


class SharedProxyCoverageTests(unittest.TestCase):
    def test_committed_inventory_is_current(self) -> None:
        self.assertEqual(gen.main(["--check"]), 0)

    def test_check_detects_a_stale_classification(self) -> None:
        stale = json.loads(json.dumps(COVERAGE))
        stale["models"][0]["status"] = "held"
        self.assertNotEqual(gen.strip_lines(stale), gen.strip_lines(gen.build()))
        # Line numbers alone are informational and must not fail the check.
        shifted = json.loads(json.dumps(COVERAGE))
        shifted["callsites"][0]["line"] += 100
        self.assertEqual(gen.strip_lines(shifted), gen.strip_lines(gen.build()))

    def test_every_catalog_model_and_deployment_is_covered_once(self) -> None:
        ids = [m["id"] for m in COVERAGE["models"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(sorted(ids), sorted(m["id"] for m in CATALOG["models"]))
        covered = sorted(d["deploymentName"] for m in COVERAGE["models"] for d in m["deployments"])
        expected = sorted(o["deploymentName"] for m in CATALOG["models"] for o in m["options"])
        self.assertEqual(covered, expected)

    def test_statuses_labels_and_routes_are_closed_sets(self) -> None:
        for model in COVERAGE["models"]:
            self.assertIn(model["status"], gen.STATUSES, model["id"])
            self.assertNotEqual(model["status"], "out-of-scope-non-model", model["id"])
            self.assertIn(model["currentRoute"], gen.ROUTES, model["id"])
            self.assertTrue(model["evidence"], model["id"])
            for item in model["evidence"]:
                self.assertIn(item["label"], gen.EVIDENCE_LABELS, model["id"])
        for entry in (*COVERAGE["transports"], *COVERAGE["nonModelServices"]):
            self.assertIn(entry["route"], gen.ROUTES)

    def test_runtime_disabled_models_are_held_never_candidates(self) -> None:
        disabled = {m["id"] for m in CATALOG["models"] if m.get("runtimeEnabled") is False}
        self.assertTrue(disabled)
        by_id = {m["id"]: m for m in COVERAGE["models"]}
        for model_id in disabled:
            self.assertEqual(by_id[model_id]["status"], "held")
            self.assertEqual(by_id[model_id]["candidateRoute"], "none (held)")
        held = {entry["alias"] for entry in COVERAGE["heldAliases"]}
        self.assertTrue(disabled <= held)
        self.assertIn("sora (video generation)", held)

    def test_websocket_models_are_never_shared_candidates(self) -> None:
        for model in COVERAGE["models"]:
            if model["category"] == "realtime":
                self.assertNotEqual(model["status"], "compatible-existing-proxy", model["id"])
                self.assertNotIn("shared", model["candidateRoute"].split(":")[0])

    def test_option_c_names_follow_sku_convention(self) -> None:
        for model in COVERAGE["models"]:
            for dep in model["deployments"]:
                name = dep["optionCName"]
                if dep["sku"] == "GlobalStandard":
                    self.assertFalse(name.endswith("-dz"), name)
                    self.assertNotIn(".", name)
                elif dep["sku"] == "DataZoneStandard":
                    self.assertTrue(name.endswith("-dz"), name)
                    self.assertNotIn(".", name)
                else:
                    self.assertIsNone(name, dep["deploymentName"])
        self.assertEqual(gen.option_c_name("gpt-5.4-mini-slurmfactory-eastus2-dz", "slurmfactory",
                                           "DataZoneStandard"), "gpt-5-4-mini-dz")

    def test_callsite_anchors_exist_in_source(self) -> None:
        known = {site["id"] for site in COVERAGE["callsites"]}
        for site in COVERAGE["callsites"]:
            text = (ROOT / site["path"]).read_text(encoding="utf-8")
            self.assertIn(site["anchor"], text, site["id"])
        for model in COVERAGE["models"]:
            self.assertTrue(set(model["callsites"]) <= known, model["id"])

    def test_counts_match_entries(self) -> None:
        counts = {status: 0 for status in gen.STATUSES}
        for model in COVERAGE["models"]:
            counts[model["status"]] += 1
        counts["out-of-scope-non-model"] = len(COVERAGE["nonModelServices"])
        self.assertEqual(COVERAGE["counts"], counts)

    def test_status_meanings_cover_closed_set(self) -> None:
        self.assertEqual(set(COVERAGE["statusMeanings"]), set(COVERAGE["statuses"]))

    def test_held_is_runtime_or_policy_only(self) -> None:
        by_id = {model["id"]: model for model in COVERAGE["models"]}
        self.assertEqual(by_id["gpt-audio-1.5"]["status"], "no-app-caller")
        for model in COVERAGE["models"]:
            if model["status"] == "held":
                self.assertFalse(model["runtimeEnabled"], model["id"])

    def test_only_websocket_is_a_proxy_feature_request(self) -> None:
        self.assertEqual([fr["id"] for fr in COVERAGE["featureRequests"]], ["FR-1"])
        for model in COVERAGE["models"]:
            if model["status"] == "proxy-feature-request":
                self.assertEqual(model["currentRoute"], "relay-apim-websocket", model["id"])

    def test_pr716_surfaces_make_no_deployed_or_live_claim(self) -> None:
        labeled = {site["id"] for site in COVERAGE["callsites"] if "pendingChange" in site}
        self.assertEqual(labeled, gen.PR716_SITES)
        for site in COVERAGE["callsites"]:
            if site["id"] in labeled:
                self.assertEqual(
                    site["pendingChange"],
                    "source: #716 (unmerged); offline: #716 tests; deployed/live: none",
                )
                self.assertIn(
                    site["pendingScope"],
                    {"tool_loop", "summarization", "memory_planner", "document_processing", "embeddings"},
                )
            else:
                self.assertNotIn("pendingScope", site)
        pr716 = COVERAGE["sources"]["pr716"]
        self.assertNotIn("reviewedHead", pr716)
        self.assertEqual(pr716["sourceInspectedHead"], gen.PR716_HEAD)
        self.assertEqual(pr716["evidence"]["fullReview"], "not completed")
        self.assertEqual(pr716["evidence"]["liveQualification"], "none")
        self.assertEqual(pr716["evidence"]["deployed"], "none")
        self.assertIn("not full PR approval", pr716["evidence"]["independentReview"])
        self.assertEqual(pr716["previousInspectedHead"], gen.PR716_PREVIOUS_HEAD)
        self.assertNotEqual(gen.PR716_HEAD, gen.PR716_PREVIOUS_HEAD)

    def test_pr718_is_pending_source_without_status_or_deployed_claims(self) -> None:
        label = "source: #718 (unmerged); offline: targeted #718 review; deployed/live: none"
        sites = {site["id"]: site for site in COVERAGE["callsites"]}
        self.assertEqual(
            {sid for sid, site in sites.items() if "pendingChange718" in site}, gen.PR718_SITES,
        )
        for sid in gen.PR718_SITES:
            self.assertEqual(sites[sid]["pendingChange718"], label)
        self.assertEqual(sites["image-generate"]["pendingScope718"], "images")
        self.assertNotIn("pendingScope718", sites["image-edit"])
        self.assertNotIn("pendingScope718", sites["agent-stream"])
        self.assertNotIn("pendingScope718", sites["stt"])
        pending = [m for m in COVERAGE["models"] if "pendingChange718" in m]
        self.assertTrue(pending)
        for model in pending:
            self.assertEqual(model["pendingChange718"], label)
            self.assertNotEqual(model["currentRoute"], "dedicated-c3-proxy", model["id"])
            self.assertNotIn(model["status"], {"compatible-existing-proxy"}, model["id"])
            self.assertFalse(
                [e for e in model["evidence"] if e["label"] in {"deployed", "live"}], model["id"],
            )
        pr718 = COVERAGE["sources"]["pr718"]
        self.assertEqual(pr718["sourceInspectedHead"], gen.PR718_HEAD)
        self.assertEqual(pr718["previousInspectedHead"], gen.PR718_PREVIOUS_HEAD)
        self.assertIn(gen.PR716_HEAD, pr718["contains"])
        self.assertIn("not full PR approval", pr718["evidence"]["independentReview"])
        for field in ("deployed", "live", "providerQualification"):
            self.assertEqual(pr718["evidence"][field], "none")

    def test_pr719_is_pending_multipart_source_without_status_or_deployed_claims(self) -> None:
        label = "source: #719 (unmerged); offline: targeted #719 review; deployed/live: none"
        sites = {site["id"]: site for site in COVERAGE["callsites"]}
        self.assertEqual(
            {sid for sid, site in sites.items() if "pendingChange719" in site}, gen.PR719_SITES,
        )
        self.assertEqual(sites["image-edit"]["pendingScope719"], "image_edits")
        self.assertEqual(sites["stt"]["pendingScope719"], "transcription")
        self.assertNotIn("pendingScope719", sites["image-generate"])
        models = {m["id"]: m for m in COVERAGE["models"]}
        pending = {mid for mid, m in models.items() if "pendingChange719" in m}
        expected = {
            mid for mid, m in models.items()
            if (m["category"], m["api"]) == ("transcription", "chat")
            or (m["category"], m["api"]) == ("image", "chat")
        }
        self.assertEqual(pending, expected)
        self.assertNotIn("pendingChange719", models["MAI-Image-2.6"])
        self.assertEqual(models["whisper"]["pendingScope719"], "transcription")
        self.assertEqual(models["gpt-image-2"]["pendingScope719"], "image_edits")
        self.assertEqual(models["gpt-image-2"]["pendingScope718"], "images")
        for mid in pending:
            model = models[mid]
            self.assertEqual(model["pendingChange719"], label)
            self.assertNotEqual(model["status"], "compatible-existing-proxy", mid)
            self.assertFalse(
                [e for e in model["evidence"] if e["label"] in {"deployed", "live"}], mid,
            )
        pr719 = COVERAGE["sources"]["pr719"]
        self.assertEqual(pr719["sourceInspectedHead"], gen.PR719_HEAD)
        self.assertIn(gen.PR718_HEAD, pr719["contains"])
        self.assertIn("not full PR approval", pr719["evidence"]["independentReview"])
        for field in ("deployed", "live", "providerQualification"):
            self.assertEqual(pr719["evidence"][field], "none")


if __name__ == "__main__":
    unittest.main()
