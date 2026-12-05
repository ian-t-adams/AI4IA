"""Versioned projection vectors and no-secret/drift controls."""

import copy
import unittest
from dataclasses import replace

from scripts import thin_production_readiness as common
from scripts import thin_state_projection as state
from scripts.tests.test_thin_production_readiness import APP, PROD, C3


def fixture():
    template = {"containers": [{
        "name": "api", "image": "example.azurecr.io/ai4ia/api-synthetic@sha256:" + "a" * 64,
        "env": [{"name": "AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST", "value": '{"synthetic":true}'},
                {"name": "KEY", "secretRef": "bypass-key"}], "resources": {"cpu": 1.0, "memory": "2Gi"},
    }], "scale": {"minReplicas": 1, "maxReplicas": 1}}
    app = {
        "id": APP, "name": APP.split("/")[-1], "location": "synthetic", "etag": "volatile",
        "identity": {"type": "UserAssigned", "userAssignedIdentities": {}},
        "properties": {
            "environmentId": "/synthetic/environment", "template": copy.deepcopy(template),
            "configuration": {"activeRevisionsMode": "Multiple", "secrets": [{"name": "bypass-key"}],
                              "ingress": {"external": True, "targetPort": 8080, "traffic": [
                                  {"revisionName": C3.split("/")[-1], "weight": 100},
                              ]}},
        },
    }
    revision = {"id": PROD, "etag": "volatile", "properties": {"template": template}}
    # This is synthetic test-only field inventory, never a production discovery policy.
    fields = {}

    def inventory(value, path=""):
        if isinstance(value, dict):
            fields[path] = frozenset(value) | fields.get(path, frozenset())
            for key, child in value.items():
                inventory(child, path + "." + key if path else key)
        elif isinstance(value, list):
            for child in value:
                inventory(child, path + "[]")

    inventory({"app": app, "revision": revision, "auth": {}})
    policy = state.Policy(state.API_VERSION, fields, frozenset({
        "AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST",
    }), {"bypass-key": "b" * 64})
    return app, revision, policy


class ProjectionTests(unittest.TestCase):
    def test_exact_canonical_projection_and_independent_traffic_hash(self):
        app, revision, policy = fixture()
        projected = state.project(app, revision, {}, policy=policy)
        self.assertIn(b'"schema":"ai4ia-effective-template/v1"', projected.template)
        self.assertIn(b'AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST', projected.template)
        self.assertIn(b'"secretRef":"bypass-key"', projected.template)
        self.assertNotIn(b"volatile", projected.app_state)
        self.assertNotEqual(common.digest(projected.app_state), common.digest(projected.traffic))
        app["etag"], revision["etag"] = "another", "another"
        self.assertEqual(state.project(app, revision, {}, policy=policy), projected)
        with self.assertRaisesRegex(common.Refused, "thin-prod-projection-unavailable"):
            state.project(app, revision, {})

    def test_image_manifest_environment_and_traffic_drift_change_hashes(self):
        app, revision, policy = fixture()
        baseline = state.project(app, revision, {}, policy=policy)
        for mutate in (
            lambda t: t["containers"][0].update(image="example.azurecr.io/ai4ia/api-synthetic@sha256:" + "b" * 64),
            lambda t: t["containers"][0]["env"][0].update(value='{"synthetic":false}'),
            lambda t: t["scale"].update(maxReplicas=2),
        ):
            changed, rev = copy.deepcopy(app), copy.deepcopy(revision)
            mutate(rev["properties"]["template"])
            changed["properties"]["template"] = copy.deepcopy(rev["properties"]["template"])
            result = state.project(changed, rev, {}, policy=policy)
            self.assertNotEqual(result.template, baseline.template)
            self.assertNotEqual(result.app_state, baseline.app_state)
        app["properties"]["configuration"]["ingress"]["traffic"][0]["revisionName"] = PROD.split("/")[-1]
        promoted = state.project(app, revision, {}, policy=policy)
        self.assertNotEqual(promoted.app_state, baseline.app_state)
        self.assertNotEqual(promoted.traffic, baseline.traffic)
        restored = state.inverse_traffic_state(
            app, baseline.traffic, C3.split("/")[-1], PROD.split("/")[-1],
        )
        self.assertEqual(state.project(restored, revision, {}, policy=policy), baseline)
        with self.assertRaisesRegex(common.Refused, "thin-prod-rollback"):
            state.inverse_traffic_state(app, baseline.traffic, "wrong", PROD.split("/")[-1])

    def test_unknown_fields_sensitive_values_and_unresolved_secrets_refuse(self):
        app, revision, policy = fixture()
        with self.assertRaisesRegex(common.Refused, "thin-prod-secret-state"):
            state.project(app, revision, {}, policy=replace(policy, excluded_secret_proofs={}))
        with self.assertRaisesRegex(common.Refused, "thin-prod-secret-state"):
            state.project(app, revision, {}, policy=replace(policy, nonsecret_env=frozenset()))
        app["properties"]["configuration"]["secrets"][0]["value"] = "MUST-NOT-BE-HASHED"
        with self.assertRaisesRegex(common.Refused, "thin-prod-secret-state"):
            state.project(app, revision, {}, policy=policy)
        del app["properties"]["configuration"]["secrets"][0]["value"]
        revision["properties"]["unreviewed"] = True
        with self.assertRaisesRegex(common.Refused, "thin-prod-projection-shape"):
            state.project(app, revision, {}, policy=policy)
        del revision["properties"]["unreviewed"]
        app["properties"]["configuration"]["ingress"]["traffic"][0]["weight"] = True
        with self.assertRaisesRegex(common.Refused, "thin-prod-traffic"):
            state.project(app, revision, {}, policy=policy)
