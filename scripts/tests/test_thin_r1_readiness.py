"""Synthetic raw-R1 controls; authentic receipt verifiers remain unavailable."""

import copy
import unittest
from datetime import timedelta
from unittest.mock import patch

from scripts import thin_r1_readiness as r1
from scripts import thin_production_readiness as common
from scripts.tests.test_thin_production_readiness import APP, R1, NOW, STAMP, SOURCE_HASH, Fixture


class ThinR1Tests(unittest.TestCase):
    def setUp(self):
        self.fixture = Fixture()
        self.receipts = {
            key: common.encode({"synthetic": key}) for key in r1.EVIDENCE
        }
        self.doc = {
            "schema": r1.SCHEMA_ID, "generatedAt": STAMP,
            "producer": {"repository": "example/synthetic", "workflow": ".github/workflows/evidence.yml",
                         "workflowCommit": "1" * 40, "runId": "123", "runAttempt": 1},
            "canary": {
                "appResourceId": APP, "revisionId": R1, "imageDigest": "sha256:" + "c" * 64,
                "templateSha256": "1" * 64, "appStateSha256": "2" * 64, "trafficWeight": 0,
            },
            "manifest": self.fixture.doc["manifest"],
            "evidence": {key: "sha256:" + common.digest(value) for key, value in self.receipts.items()},
        }
        case = self

        class FakeVerifier:
            source_sha256 = SOURCE_HASH

            def verify(self, name, reference, readiness, now):
                case.assertEqual(reference, case.doc["evidence"][name])
                case.assertEqual(readiness, common.encode(case.doc))
                return case.receipts[name]

        self.verifier = FakeVerifier()

    def pins(self):
        return r1.Pins(
            common.encode({key: self.doc[key] for key in ("producer", "canary", "manifest")}),
            common.digest(common.encode(self.doc)), SOURCE_HASH,
        )

    def ready(self, **kwargs):
        args = dict(data=common.encode(self.doc), manifest=self.fixture.manifest,
                    now=NOW, pins=self.pins(), verifier=self.verifier)
        args.update(kwargs)
        return r1.require_ready(**args)

    def test_synthetic_exact_r1_and_all_three_authenticated_receipts(self):
        self.assertEqual(self.ready(), self.doc)
        with self.assertRaisesRegex(r1.ThinR1Unavailable, "thin-r1-readiness-unavailable"):
            self.ready(pins=None)
        with self.assertRaisesRegex(r1.ThinR1Unavailable, "thin-r1-readiness-unavailable"):
            self.ready(verifier=None)

    def test_schema_binding_evidence_and_freshness_refuse(self):
        for field in self.doc:
            bad = copy.deepcopy(self.doc)
            del bad[field]
            with self.subTest(missing=field), self.assertRaises(common.Refused):
                r1.parse(common.encode(bad), NOW)
        bad = dict(self.doc, schema="ai4ia-c2-shared-host-readiness/v1")
        with self.assertRaisesRegex(common.Refused, "thin-r1-schema"):
            r1.parse(common.encode(bad), NOW)
        for change in (
            lambda d: d["canary"].update(trafficWeight=1),
            lambda d: d["canary"].update(trafficWeight=False),
            lambda d: d["canary"].update(appStateSha256="bad"),
            lambda d: d["manifest"].update(audience={}),
            lambda d: d["manifest"].update(model=1),
            lambda d: d["manifest"].update(baseUrl="http://not-https"),
            lambda d: d["evidence"].update(smokeEvidenceRef="not-a-content-address"),
        ):
            bad = copy.deepcopy(self.doc)
            change(bad)
            with self.assertRaisesRegex(common.Refused, "thin-r1-binding"):
                r1.parse(common.encode(bad), NOW)
        for change in (
            lambda: self.ready(manifest=self.fixture.manifest + b"\n"),
            lambda: self.ready(data=common.encode(dict(self.doc, generatedAt="2026-12-04T22:59:59Z"))),
        ):
            with self.assertRaisesRegex(common.Refused, "thin-r1-binding"):
                change()
        with patch.object(self.verifier, "verify", return_value=b"{}\n"):
            with self.assertRaisesRegex(common.Refused, "thin-r1-evidence"):
                self.ready()
        with self.assertRaisesRegex(common.Refused, "thin-prod-freshness"):
            r1.parse(common.encode(self.doc), NOW + timedelta(days=2))
        with self.assertRaisesRegex(common.Refused, "thin-prod-encoding"):
            r1.parse(common.encode(self.doc)[:-1], NOW)

    def test_pinned_manifest_and_application_state_cannot_drift(self):
        original_pins = self.pins()
        for section, key, value in (
            ("canary", "revisionId", APP + "/revisions/another"),
            ("canary", "appStateSha256", "0" * 64),
            ("canary", "templateSha256", "0" * 64),
            ("manifest", "sha256", "0" * 64),
            ("producer", "workflowCommit", "0" * 40),
        ):
            original = self.doc[section][key]
            self.doc[section][key] = value
            with self.subTest(section=section, key=key), self.assertRaisesRegex(
                common.Refused, "thin-r1-binding",
            ):
                self.ready(pins=original_pins)
            self.doc[section][key] = original
