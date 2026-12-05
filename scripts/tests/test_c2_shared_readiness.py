"""Controls for scripts/c2_shared_readiness.py (the single c2 readiness parser)."""

from __future__ import annotations

import base64
import contextlib
import copy
import dataclasses
import gzip
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import c2_shared_readiness as r  # noqa: E402

HOST = "gw.example.invalid"
CALLER = "1111abcd-2222-3333-4444-555555555555"
# The real shared-identity pins are unset (None); positive controls run against a
# synthetic candidate-exclusive identity, distinct from the permanently rejected
# old shared UAMI below.
CLIENT = "2222bbbb-3333-4444-5555-666666666666"
PRINCIPAL = "3333cccc-4444-5555-6666-777777777777"
OTHER_GUID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
# Captured at import time, before setUpModule patches SHARED_S7P_CLIENT_ID /
# SHARED_S7P_PRINCIPAL_ID to the synthetic CLIENT/PRINCIPAL pair above for the
# rest of this module's tests. Used only by the dedicated tests below that must
# exercise whatever is actually pinned in source, not the synthetic fixture.
_SOURCE_SHARED_S7P_CLIENT_ID = r.SHARED_S7P_CLIENT_ID
_SOURCE_SHARED_S7P_PRINCIPAL_ID = r.SHARED_S7P_PRINCIPAL_ID
SUB = "/subscriptions/99999999-8888-7777-6666-555555555555/resourceGroups/rg-x/providers/"
VNET = r.AI4IA_CALLER_VNET_ID
ZONE = SUB + "Microsoft.Network/privateDnsZones/example.invalid"
T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
DEPLOYMENTS = ("dep-a", "dep-b")
TEST_PLACEMENT = r.GatewayPlacement(host=HOST, private_dns_zone="example.invalid", path_prefix="/p/v1",
                                    gateway_subnet="10.40.2.0/24", private_address="10.40.2.9")
REDGROUND_HOST = "ca-pegw-eus2-s7p.redground-a483b716.eastus2.azurecontainerapps.io"
REDGROUND_ZONE = "redground-a483b716.eastus2.azurecontainerapps.io"
_placement = mock.patch.object(r, "PLACEMENT", TEST_PLACEMENT)
_shared_client = mock.patch.object(r, "SHARED_S7P_CLIENT_ID", CLIENT)
_shared_principal = mock.patch.object(r, "SHARED_S7P_PRINCIPAL_ID", PRINCIPAL)


def setUpModule():
    # The real pins are unset; positive controls run against a synthetic placement
    # and a synthetic candidate-exclusive shared identity.
    _placement.start()
    _shared_client.start()
    _shared_principal.start()


def tearDownModule():
    _placement.stop()
    _shared_client.stop()
    _shared_principal.stop()


def unpinned():
    return mock.patch.object(r, "PLACEMENT", None)


def unpinned_shared_identity():
    return mock.patch.multiple(r, SHARED_S7P_CLIENT_ID=None, SHARED_S7P_PRINCIPAL_ID=None)


def _ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def manifest_bytes(**overrides) -> bytes:
    doc = {
        "auth": {"audience": "api://example", "callerClientId": CALLER},
        "gateway": {"allowedHosts": [HOST], "baseUrl": f"https://{HOST}/p/v1", "pathPrefix": "/p/v1"},
        "models": {
            "dep-a": {"kind": "deployment-name", "operations": ["/chat/completions"],
                      "targets": [{"deployment": "dep-a", "sku": "GlobalStandard"}]},
            "dep-b": {"kind": "deployment-name", "operations": ["/chat/completions"],
                      "targets": [{"deployment": "dep-b", "sku": "DataZoneStandard"}]},
            "other": {"kind": "deployment-name", "operations": ["/responses"],
                      "targets": [{"deployment": "other", "sku": "GlobalStandard"}]},
        },
        "operations": [
            {"method": "POST", "path": "/chat/completions", "stream": "allowed"},
            {"method": "POST", "path": "/responses", "stream": "allowed"},
        ],
    }
    doc.update(overrides)
    return r.canonical_json(doc)


SIDECAR = b'{"sidecar":true}\n'


def binding_for(data: bytes = b"", zone: str = "example.invalid") -> r.SharedHostBinding:
    data = data or manifest_bytes()
    return r.SharedHostBinding(
        manifest_sha256=hashlib.sha256(data).hexdigest(),
        manifest_bytes=len(data),
        sidecar_sha256=hashlib.sha256(SIDECAR).hexdigest(),
        gateway_host=HOST,
        private_dns_zone=zone,
        base_url=f"https://{HOST}/p/v1",
        path_prefix="/p/v1",
        caller_client_id=CALLER,
        audience="api://example",
        deployments=DEPLOYMENTS,
        scopes=r.QUALIFIABLE_SCOPES,
        qualified_scope_sha256=r.qualified_scope_sha256(data, DEPLOYMENTS, r.QUALIFIABLE_SCOPES),
    )


def artifact(binding: r.SharedHostBinding) -> dict:
    seen = _ts(T0 - timedelta(hours=1))

    def check(source="arm-get", **fields):
        return {"evidenceRef": "run:1#step", "evidenceSource": source, "observedAt": seen,
                "passed": True, **fields}

    return {
        "schema": r.SCHEMA_ID,
        "generatedAt": _ts(T0 - timedelta(minutes=30)),
        "producer": {"owner": "c2", "reviewedCommit": "a" * 40, "runId": "123"},
        "bindings": binding.as_bindings(),
        "checks": {
            "routeForwarding": check(apimApiName="ai4ia-prod-openai", apimApiPath="ai4ia-prod",
                                     pathPrefix=binding.path_prefix,
                                     s7pRouteConfigSha256="b" * 64, stripPrefix=False),
            "callerBinding": check(bound=True, callerClientId=CALLER,
                                   comparedAgainst="shared-s7p-caller-allowlist"),
            "apimPolicy": check(apimApiName="ai4ia-prod-openai", apimApiPath="ai4ia-prod",
                                policySha256="c" * 64, sharedS7pClientId=CLIENT,
                                sharedS7pClientIdComparedAgainst="apim-policy-token-appid-azp",
                                sharedS7pPrincipalId=PRINCIPAL,
                                sharedS7pPrincipalIdComparedAgainst="managed-identity-principal-id"),
            "sharedIdentityAdmission": check("c2-test-run", apimApiName="ai4ia-prod-openai",
                                             gatewayHost=binding.gateway_host, positiveCalls=4,
                                             positiveCallsSucceeded=4, sharedS7pClientId=CLIENT),
            "crossAppIsolation": check("c2-test-run", negativeCases=6, negativeCasesRefused=6),
            "peerings": check(items=[{
                "id": SUB + "Microsoft.Network/virtualNetworks/vnet-hub/virtualNetworkPeerings/to-caller",
                "peeringState": "Connected", "peeringSyncLevel": "FullyInSync",
                "remoteVirtualNetworkId": VNET}]),
            "callerDnsLink": check(linkId=ZONE + "/virtualNetworkLinks/caller",
                                   privateDnsZoneId=ZONE, provisioningState="Succeeded",
                                   virtualNetworkId=VNET, virtualNetworkLinkState="Completed"),
        },
    }


class ReadinessValidationTests(unittest.TestCase):
    def setUp(self):
        self.binding = binding_for()
        self.doc = artifact(self.binding)

    def run_doc(self, doc=None, t0=T0, raw: bytes | None = None):
        data = raw if raw is not None else r.canonical_json(doc if doc is not None else self.doc)
        return r.validate_artifact(data, self.binding, t0)

    def assert_refused(self, mutate, check: str, code: str):
        doc = copy.deepcopy(self.doc)
        mutate(doc)
        result = self.run_doc(doc)
        self.assertFalse(result.activation_ready)
        self.assertEqual(result.checks.get(check), code, result.checks)

    def test_valid_artifact_is_ready(self):
        result = self.run_doc()
        self.assertTrue(result.activation_ready, result.checks)
        self.assertIsNone(result.first_failure())

    def test_encoding_refusals(self):
        canonical = r.canonical_json(self.doc)
        cases = {
            "not-canonical": json.dumps(self.doc, indent=1).encode(),
            "invalid-json": b"{",
            "not-an-object": b"[]\n",
            "duplicate-key": b'{"a":1,"a":2}\n',
            "non-finite-number": b'{"a":NaN}\n',
            "artifact-too-large": canonical[:-1] + b" " * r.MAX_ARTIFACT_BYTES + b"\n",
        }
        for code, raw in cases.items():
            with self.subTest(code=code):
                result = self.run_doc(raw=raw)
                self.assertEqual(result.checks["encoding"], code)
                self.assertFalse(result.activation_ready)
        self.assertTrue(self.run_doc(raw=canonical).activation_ready)

    def test_schema_and_producer_refusals(self):
        self.assert_refused(lambda d: d.update(schema="other/v1"), "schema", "schema-id")
        self.assert_refused(lambda d: d.update(extra=1), "schema", "top-level-keys")
        self.assert_refused(lambda d: d["producer"].update(owner="c3"), "producer", "producer-owner")
        self.assert_refused(lambda d: d["producer"].update(reviewedCommit="a" * 39), "producer",
                            "producer-commit")
        self.assert_refused(lambda d: d["producer"].pop("runId"), "producer", "producer-keys")

    def test_every_binding_is_compared_exactly(self):
        for key, value in self.binding.as_bindings().items():
            wrong = value + 1 if isinstance(value, int) else value[:-1] + ("0" if value[-1] != "0" else "1")
            with self.subTest(key=key):
                self.assert_refused(lambda d, k=key, w=wrong: d["bindings"].__setitem__(k, w),
                                    "bindings", f"binding-{r._kebab(key)}")
        self.assert_refused(lambda d: d["bindings"].__setitem__("manifestBytes", str(self.binding.manifest_bytes)),
                            "bindings", "binding-manifest-bytes")
        # 15774.0 == 15774 in Python; only the exact type comparison refuses it.
        self.assert_refused(lambda d: d["bindings"].__setitem__("manifestBytes", float(self.binding.manifest_bytes)),
                            "bindings", "binding-manifest-bytes")
        self.assert_refused(lambda d: d["bindings"].__setitem__("callerClientId", CALLER[:8]),
                            "bindings", "binding-caller-client-id")

    def test_check_shape_refusals(self):
        self.assert_refused(lambda d: d["checks"]["peerings"].update(passed="true"), "peerings",
                            "check-passed-type")
        self.assert_refused(lambda d: d["checks"]["callerDnsLink"].update(evidenceSource="c2-test-run"),
                            "callerDnsLink", "check-evidence-source")
        self.assert_refused(lambda d: d["checks"]["apimPolicy"].update(evidenceRef="has space"),
                            "apimPolicy", "check-evidence-ref")
        self.assert_refused(lambda d: d["checks"]["apimPolicy"].update(extra=1), "apimPolicy", "check-keys")
        self.assert_refused(lambda d: d["checks"]["apimPolicy"].update(observedAt="2026-12-01"),
                            "apimPolicy", "timestamp-format")

        def drop(d):
            del d["checks"]["peerings"]
        self.assert_refused(drop, "routeForwarding", "check-set")

    def test_passed_false_refuses_even_with_good_fields(self):
        for name in r.CHECKS:
            with self.subTest(check=name):
                self.assert_refused(lambda d, n=name: d["checks"][n].update(passed=False), name,
                                    "check-not-passed")

    def test_passed_true_contradicting_fields_refuses(self):
        c = "checks"
        cases = [
            ("routeForwarding", {"pathPrefix": "/other"}, "route-path-prefix"),
            ("routeForwarding", {"stripPrefix": True}, "route-strips-prefix"),
            ("routeForwarding", {"stripPrefix": 0}, "route-strips-prefix"),
            ("routeForwarding", {"apimApiPath": "ai4ia"}, "route-apim-path"),
            ("routeForwarding", {"apimApiName": "ai4ia-prod"}, "route-apim-name"),
            ("routeForwarding", {"s7pRouteConfigSha256": "B" * 64}, "route-config-digest"),
            ("callerBinding", {"callerClientId": CALLER[:8]}, "caller-guid"),
            ("callerBinding", {"callerClientId": CALLER.upper()}, "caller-guid"),
            ("callerBinding", {"callerClientId": CLIENT}, "caller-mismatch"),
            ("callerBinding", {"comparedAgainst": "metadata"}, "caller-comparison-source"),
            ("callerBinding", {"bound": 1}, "caller-not-bound"),
            ("apimPolicy", {"sharedS7pClientId": CLIENT[:8]}, "apim-client-guid"),
            ("apimPolicy", {"sharedS7pPrincipalId": "x"}, "apim-principal-guid"),
            ("apimPolicy", {"sharedS7pClientId": OTHER_GUID}, "apim-client-mismatch"),
            ("apimPolicy", {"sharedS7pPrincipalId": OTHER_GUID}, "apim-principal-mismatch"),
            ("apimPolicy", {"sharedS7pPrincipalId": CLIENT}, "apim-principal-mismatch"),
            ("apimPolicy", {"sharedS7pClientId": PRINCIPAL}, "apim-client-mismatch"),
            ("apimPolicy", {"sharedS7pClientId": r.APIM_SYSTEM_PRINCIPAL_ID}, "apim-client-is-apim-principal"),
            ("apimPolicy", {"sharedS7pPrincipalId": r.APIM_SYSTEM_PRINCIPAL_ID},
             "apim-principal-is-apim-principal"),
            ("apimPolicy", {"sharedS7pClientId": r.REJECTED_SHARED_S7P_CLIENT_ID},
             "apim-client-is-rejected-shared-identity"),
            ("apimPolicy", {"sharedS7pPrincipalId": r.REJECTED_SHARED_S7P_PRINCIPAL_ID},
             "apim-principal-is-rejected-shared-identity"),
            ("apimPolicy", {"sharedS7pClientIdComparedAgainst": "managed-identity-principal-id"},
             "apim-client-comparison-source"),
            ("apimPolicy", {"sharedS7pPrincipalIdComparedAgainst": "apim-policy-token-appid-azp"},
             "apim-principal-comparison-source"),
            ("apimPolicy", {"apimApiPath": "x"}, "apim-api-path"),
            ("apimPolicy", {"apimApiName": "ai4ia-prod"}, "apim-api-name"),
            ("apimPolicy", {"policySha256": "c" * 63}, "apim-policy-digest"),
            ("sharedIdentityAdmission", {"sharedS7pClientId": r.APIM_SYSTEM_PRINCIPAL_ID},
             "admission-client-is-apim-principal"),
            ("sharedIdentityAdmission", {"sharedS7pClientId": r.REJECTED_SHARED_S7P_CLIENT_ID},
             "admission-client-is-rejected-shared-identity"),
            ("sharedIdentityAdmission", {"sharedS7pClientId": CALLER}, "admission-client-mismatch"),
            ("sharedIdentityAdmission", {"apimApiName": "other"}, "admission-api-name"),
            ("sharedIdentityAdmission", {"gatewayHost": "other.invalid"}, "admission-gateway-host"),
            ("sharedIdentityAdmission", {"positiveCalls": 0, "positiveCallsSucceeded": 0},
             "admission-count"),
            ("sharedIdentityAdmission", {"positiveCalls": True, "positiveCallsSucceeded": True},
             "admission-count"),
            ("sharedIdentityAdmission", {"positiveCallsSucceeded": 3}, "admission-not-succeeded"),
            ("crossAppIsolation", {"negativeCases": 0, "negativeCasesRefused": 0}, "isolation-count"),
            ("crossAppIsolation", {"negativeCases": True, "negativeCasesRefused": True}, "isolation-count"),
            ("crossAppIsolation", {"negativeCasesRefused": 5}, "isolation-not-refused"),
            ("peerings", {"items": []}, "peering-count"),
            ("callerDnsLink", {"virtualNetworkLinkState": "InProgress"}, "dns-link-state"),
            ("callerDnsLink", {"provisioningState": "Failed"}, "dns-link-state"),
            ("callerDnsLink", {"linkId": SUB + "Microsoft.Network/privateDnsZones/other.invalid"
                                         "/virtualNetworkLinks/caller"}, "dns-link-zone"),
            ("callerDnsLink", {"privateDnsZoneId": "zone"}, "dns-link-id"),
            ("callerDnsLink", {"privateDnsZoneId": SUB + "Microsoft.Network/privateDnsZones/other.invalid",
                               "linkId": SUB + "Microsoft.Network/privateDnsZones/other.invalid"
                                               "/virtualNetworkLinks/caller"},
             "dns-zone-not-gateway-domain"),
        ]
        for name, fields, code in cases:
            with self.subTest(check=name, code=code):
                self.assert_refused(lambda d, n=name, f=fields: d[c][n].update(f), name, code)

    def test_peering_item_refusals(self):
        def item(d):
            return d["checks"]["peerings"]["items"][0]
        self.assert_refused(lambda d: item(d).update(peeringState="Disconnected"), "peerings",
                            "peering-not-connected")
        self.assert_refused(lambda d: item(d).update(peeringSyncLevel="LocalNotInSync"), "peerings",
                            "peering-not-connected")
        self.assert_refused(lambda d: item(d).update(id="peering"), "peerings", "peering-id")
        self.assert_refused(lambda d: item(d).update(extra=1), "peerings", "peering-keys")
        self.assert_refused(lambda d: d["checks"]["peerings"]["items"].append(dict(item(d))), "peerings",
                            "peering-duplicate")
        self.assert_refused(lambda d: d["checks"]["peerings"].update(items=[item(d)] * 9), "peerings",
                            "peering-count")

    def test_dns_link_must_bind_the_pinned_zone_to_the_ai4ia_caller_vnet(self):
        self.assertTrue(self.run_doc().activation_ready)
        for other in (SUB + "Microsoft.Network/virtualNetworks/vnet-gateway",
                      VNET.replace("vnet-ai4ia-slurmfactory-api-private", "vnet-ai4ia-slurmfactory")):
            with self.subTest(vnet=other):
                self.assert_refused(lambda d, v=other: d["checks"]["callerDnsLink"].update(
                    virtualNetworkId=v), "callerDnsLink", "dns-link-not-caller-vnet")
        # ARM IDs compare case-insensitively; the identity itself is exact.
        doc = copy.deepcopy(self.doc)
        doc["checks"]["callerDnsLink"]["virtualNetworkId"] = VNET.upper()
        self.assertTrue(self.run_doc(doc).activation_ready)

    def test_dns_zone_must_be_the_placement_zone_even_when_the_binding_agrees(self):
        # The dedicated (calmglacier) zone is AI4IA's own and never the shared placement.
        other = "calmglacier-4f900afa.eastus2.azurecontainerapps.io"
        binding = dataclasses.replace(self.binding, gateway_host="gw." + other, private_dns_zone=other,
                                      base_url=f"https://gw.{other}/p/v1")
        doc = artifact(binding)
        zone_id = SUB + f"Microsoft.Network/privateDnsZones/{other}"
        doc["checks"]["callerDnsLink"].update(privateDnsZoneId=zone_id,
                                              linkId=zone_id + "/virtualNetworkLinks/caller")
        result = r.validate_artifact(r.canonical_json(doc), binding, T0)
        self.assertEqual(result.checks["callerDnsLink"], "dns-zone-not-gateway-domain")
        self.assertFalse(result.activation_ready)

    def test_unset_placement_refuses_the_dns_link(self):
        with unpinned():
            result = self.run_doc()
        self.assertEqual(result.checks["callerDnsLink"], "placement-not-pinned")
        self.assertFalse(result.activation_ready)

    def test_unset_shared_identity_refuses_closed(self):
        # Until c2 hands back the real candidate-exclusive identity, SHARED_S7P_CLIENT_ID
        # and SHARED_S7P_PRINCIPAL_ID stay None in source, so every check that needs one
        # must refuse -- a passing artifact is impossible, regardless of its own values.
        with unpinned_shared_identity():
            result = self.run_doc()
        self.assertEqual(result.checks["apimPolicy"], "shared-identity-not-pinned")
        self.assertEqual(result.checks["sharedIdentityAdmission"], "shared-identity-not-pinned")
        self.assertFalse(result.activation_ready)

    def test_rejected_old_shared_identity_is_never_accepted(self):
        # The old shared UAMI (rejected because the serving proxy holds it with no
        # per-route caller binding) must fail validation even naming it exactly,
        # both while a real identity is pinned and while unset.
        for identity_ctx in (contextlib.nullcontext(), unpinned_shared_identity()):
            with self.subTest(context=identity_ctx):
                doc = copy.deepcopy(self.doc)
                doc["checks"]["apimPolicy"]["sharedS7pClientId"] = r.REJECTED_SHARED_S7P_CLIENT_ID
                doc["checks"]["sharedIdentityAdmission"]["sharedS7pClientId"] = r.REJECTED_SHARED_S7P_CLIENT_ID
                with identity_ctx:
                    result = self.run_doc(doc)
                self.assertEqual(result.checks["apimPolicy"], "apim-client-is-rejected-shared-identity")
                self.assertEqual(result.checks["sharedIdentityAdmission"],
                                 "admission-client-is-rejected-shared-identity")
                self.assertFalse(result.activation_ready)

        doc = copy.deepcopy(self.doc)
        doc["checks"]["apimPolicy"]["sharedS7pPrincipalId"] = r.REJECTED_SHARED_S7P_PRINCIPAL_ID
        result = self.run_doc(doc)
        self.assertEqual(result.checks["apimPolicy"], "apim-principal-is-rejected-shared-identity")
        self.assertFalse(result.activation_ready)

    def test_either_rejected_id_refused_in_every_shared_identity_field(self):
        # Both retired GUIDs are forbidden everywhere a shared proxy identity is
        # read -- not just in the field each was originally issued for. Confirm
        # the cross combinations: the old principal ID named as a client, and the
        # old client ID named as a principal, in every one of apimPolicy's two
        # fields and sharedIdentityAdmission's one field.
        locations = [
            ("apimPolicy", "sharedS7pClientId", "apim-client-is-rejected-shared-identity"),
            ("apimPolicy", "sharedS7pPrincipalId", "apim-principal-is-rejected-shared-identity"),
            ("sharedIdentityAdmission", "sharedS7pClientId", "admission-client-is-rejected-shared-identity"),
        ]
        for check_name, field, code in locations:
            for rejected_id in (r.REJECTED_SHARED_S7P_CLIENT_ID, r.REJECTED_SHARED_S7P_PRINCIPAL_ID):
                with self.subTest(check=check_name, field=field, rejected_id=rejected_id):
                    doc = copy.deepcopy(self.doc)
                    doc["checks"][check_name][field] = rejected_id
                    result = self.run_doc(doc)
                    self.assertEqual(result.checks[check_name], code)
                    self.assertFalse(result.activation_ready)

    def test_source_pinned_identity_guard_invariants(self):
        # Sanity-checks whatever SHARED_S7P_CLIENT_ID/SHARED_S7P_PRINCIPAL_ID are
        # actually pinned in source (captured before setUpModule overrides them
        # with the synthetic CLIENT/PRINCIPAL fixture): neither may be a retired
        # ID, neither may be the APIM system principal, and the two must differ
        # from each other. Skips while unset or still a staged placeholder, since
        # there is nothing real to check yet.
        if _SOURCE_SHARED_S7P_CLIENT_ID is None or _SOURCE_SHARED_S7P_PRINCIPAL_ID is None:
            self.skipTest("SHARED_S7P_CLIENT_ID/PRINCIPAL_ID are unpinned in source")
        if (r.GUID.fullmatch(_SOURCE_SHARED_S7P_CLIENT_ID) is None
                or r.GUID.fullmatch(_SOURCE_SHARED_S7P_PRINCIPAL_ID) is None):
            self.skipTest("SHARED_S7P_CLIENT_ID/PRINCIPAL_ID are still staged placeholders, not real GUIDs")
        self.assertNotIn(_SOURCE_SHARED_S7P_CLIENT_ID, r.REJECTED_SHARED_S7P_IDENTITIES)
        self.assertNotIn(_SOURCE_SHARED_S7P_PRINCIPAL_ID, r.REJECTED_SHARED_S7P_IDENTITIES)
        self.assertNotEqual(_SOURCE_SHARED_S7P_CLIENT_ID, r.APIM_SYSTEM_PRINCIPAL_ID)
        self.assertNotEqual(_SOURCE_SHARED_S7P_PRINCIPAL_ID, r.APIM_SYSTEM_PRINCIPAL_ID)
        self.assertNotEqual(_SOURCE_SHARED_S7P_CLIENT_ID, _SOURCE_SHARED_S7P_PRINCIPAL_ID)

    def test_source_pinned_identity_is_accepted_end_to_end(self):
        # Exercises whatever is actually pinned in source for both fields in both
        # checks end-to-end, bypassing the module-level CLIENT/PRINCIPAL fixture
        # every other test in this module runs against. This is the control that
        # proves a real pin is accepted once c2 hands it back; it would fail
        # (rather than vacuously pass) if the real pin were wired incorrectly.
        # Skips while unset or still a staged placeholder.
        if _SOURCE_SHARED_S7P_CLIENT_ID is None or _SOURCE_SHARED_S7P_PRINCIPAL_ID is None:
            self.skipTest("SHARED_S7P_CLIENT_ID/PRINCIPAL_ID are unpinned in source")
        if (r.GUID.fullmatch(_SOURCE_SHARED_S7P_CLIENT_ID) is None
                or r.GUID.fullmatch(_SOURCE_SHARED_S7P_PRINCIPAL_ID) is None):
            self.skipTest("SHARED_S7P_CLIENT_ID/PRINCIPAL_ID are still staged placeholders, not real GUIDs")
        doc = copy.deepcopy(self.doc)
        doc["checks"]["apimPolicy"]["sharedS7pClientId"] = _SOURCE_SHARED_S7P_CLIENT_ID
        doc["checks"]["apimPolicy"]["sharedS7pPrincipalId"] = _SOURCE_SHARED_S7P_PRINCIPAL_ID
        doc["checks"]["sharedIdentityAdmission"]["sharedS7pClientId"] = _SOURCE_SHARED_S7P_CLIENT_ID
        with mock.patch.object(r, "SHARED_S7P_CLIENT_ID", _SOURCE_SHARED_S7P_CLIENT_ID), \
                mock.patch.object(r, "SHARED_S7P_PRINCIPAL_ID", _SOURCE_SHARED_S7P_PRINCIPAL_ID):
            result = self.run_doc(doc)
        self.assertTrue(result.activation_ready, result.checks)
        self.assertIsNone(result.first_failure())

    def test_dns_link_refuses_the_abandoned_redground_zone(self):
        zone_id = SUB + f"Microsoft.Network/privateDnsZones/{REDGROUND_ZONE}"
        doc = artifact(self.binding)
        doc["checks"]["callerDnsLink"].update(privateDnsZoneId=zone_id,
                                              linkId=zone_id + "/virtualNetworkLinks/caller")
        result = r.validate_artifact(r.canonical_json(doc), self.binding, T0)
        self.assertEqual(result.checks["callerDnsLink"], "dns-zone-not-gateway-domain")
        self.assertFalse(result.activation_ready)
        # Even a binding that names redground refuses under the reviewed placement.
        binding = dataclasses.replace(self.binding, gateway_host=REDGROUND_HOST,
                                      private_dns_zone=REDGROUND_ZONE,
                                      base_url=f"https://{REDGROUND_HOST}/p/v1")
        doc = artifact(binding)
        doc["checks"]["callerDnsLink"].update(privateDnsZoneId=zone_id,
                                              linkId=zone_id + "/virtualNetworkLinks/caller")
        result = r.validate_artifact(r.canonical_json(doc), binding, T0)
        self.assertEqual(result.checks["callerDnsLink"], "dns-zone-not-gateway-domain")

    def test_dns_zone_is_exactly_the_pinned_zone_not_any_enclosing_domain(self):
        def with_zone(domain):
            doc = artifact(self.binding)
            zone_id = SUB + f"Microsoft.Network/privateDnsZones/{domain}"
            doc["checks"]["callerDnsLink"].update(privateDnsZoneId=zone_id,
                                                  linkId=zone_id + "/virtualNetworkLinks/caller")
            return r.validate_artifact(r.canonical_json(doc), self.binding, T0)

        self.assertIsNone(with_zone("example.invalid").checks["callerDnsLink"])
        self.assertTrue(with_zone("example.invalid").activation_ready)
        # "invalid" also encloses the host, but it is not the reviewed pinned zone.
        for other in ("invalid", "gw.example.invalid", "other.invalid"):
            result = with_zone(other)
            self.assertEqual(result.checks["callerDnsLink"], "dns-zone-not-gateway-domain")
            self.assertFalse(result.activation_ready)

    def test_dns_link_alone_never_makes_readiness(self):
        doc = artifact(self.binding)
        for name in r.CHECKS:
            if name != "callerDnsLink":
                doc["checks"][name]["passed"] = False
                break
        result = self.run_doc(doc)
        self.assertIsNone(result.checks["callerDnsLink"])
        self.assertFalse(result.activation_ready)

    def test_artifact_has_seven_checks_and_rejects_an_origin_check(self):
        self.assertEqual(len(r.CHECKS), 7)
        self.assertNotIn("callerOriginResolution", r.CHECKS)
        doc = copy.deepcopy(self.doc)
        doc["checks"]["callerOriginResolution"] = dict(doc["checks"]["crossAppIsolation"])
        result = self.run_doc(doc)
        self.assertFalse(result.activation_ready)
        self.assertEqual(result.checks["callerDnsLink"], "check-set")
        self.assertTrue(self.run_doc(self.doc).activation_ready)

    def test_origin_probe_requires_private_resolution_of_the_exact_host(self):
        good = {"phase": "complete", "fqdn": HOST, "addresses": ["10.40.2.9", "10.40.2.9"]}
        out = r.verify_origin_probe(good)
        self.assertEqual(out, {"resolvedPrivate": True, "addressCount": 1,
                               "fqdnSha256": hashlib.sha256(HOST.encode()).hexdigest()})
        self.assertNotIn("10.40.2.9", json.dumps(out))
        cases = [
            ({"addresses": ["20.1.2.3"]}, "origin-not-private"),
            ({"addresses": ["10.40.2.9", "52.1.2.3"]}, "origin-not-private"),
            ({"addresses": ["127.0.0.1"]}, "origin-not-private"),
            ({"addresses": ["169.254.1.1"]}, "origin-not-private"),
            ({"addresses": ["0.0.0.0"]}, "origin-not-private"),
            ({"addresses": []}, "origin-probe-addresses"),
            ({"addresses": ["host"]}, "origin-probe-addresses"),
            ({"addresses": ["10.0.0.1"] * 17}, "origin-probe-addresses"),
            ({"fqdn": "ca-ai4ia-prod-s7p.calmglacier-4f900afa.eastus2.azurecontainerapps.io"},
             "origin-probe-fqdn"),
            ({"phase": "resolve"}, "origin-probe-incomplete"),
            ({"phase": "overflow", "addresses": []}, "origin-probe-overflow"),
            ({"addresses": ["10.40.2.9", "fd00::1"]}, "origin-address-mismatch"),
            ({"addresses": ["10.40.2.9", "2606:4700::1111"]}, "origin-not-private"),
            ({"extra": 1}, "origin-probe-shape"),
        ]
        for change, code in cases:
            with self.subTest(code=code, change=change):
                with self.assertRaises(r.ReadinessError) as caught:
                    r.verify_origin_probe({**good, **change})
                self.assertEqual(caught.exception.code, code)
        with self.assertRaises(r.ReadinessError):
            r.verify_origin_probe(None)
        # The host is the pinned placement's, never a caller-supplied expectation.
        with unpinned(), self.assertRaises(r.ReadinessError) as caught:
            r.verify_origin_probe(good)
        self.assertEqual(caught.exception.code, "placement-not-pinned")
        moved = dataclasses.replace(TEST_PLACEMENT, host="gw2.example.invalid")
        with mock.patch.object(r, "PLACEMENT", moved), self.assertRaises(r.ReadinessError) as caught:
            r.verify_origin_probe(good)
        self.assertEqual(caught.exception.code, "origin-probe-fqdn")
        # A private answer that is not the pinned environment address refuses, and the
        # identical answer passes once the pin names it (non-vacuity control).
        for other in (["10.40.2.10"], ["10.40.2.9", "10.40.2.10"], ["10.241.0.5"]):
            with self.subTest(other=other), self.assertRaises(r.ReadinessError) as caught:
                r.verify_origin_probe({**good, "addresses": other})
            self.assertEqual(caught.exception.code, "origin-address-mismatch")
        repinned = dataclasses.replace(TEST_PLACEMENT, private_address="10.40.2.10")
        with mock.patch.object(r, "PLACEMENT", repinned):
            self.assertTrue(r.verify_origin_probe({**good, "addresses": ["10.40.2.10"]})["resolvedPrivate"])
            with self.assertRaises(r.ReadinessError) as caught:
                r.verify_origin_probe(good)
            self.assertEqual(caught.exception.code, "origin-address-mismatch")

    def test_origin_probe_refuses_the_abandoned_redground_host(self):
        with self.assertRaises(r.ReadinessError) as caught:
            r.verify_origin_probe({"phase": "complete", "fqdn": REDGROUND_HOST, "addresses": ["10.40.2.9"]})
        self.assertEqual(caught.exception.code, "origin-probe-fqdn")

    def test_freshness_window_is_symmetric_and_bounded(self):
        lower = T0 - r.FRESHNESS_WINDOW

        def at(check, value):
            return lambda d: d["checks"][check].update(observedAt=_ts(value))

        # Boundaries are inclusive and admitted.
        doc = copy.deepcopy(self.doc)
        doc["generatedAt"] = _ts(T0 + r.CLOCK_SKEW)
        doc["checks"]["peerings"]["observedAt"] = _ts(lower)
        self.assertTrue(self.run_doc(doc).activation_ready)

        self.assert_refused(lambda d: d.update(generatedAt=_ts(T0 + r.CLOCK_SKEW + timedelta(seconds=1))),
                            "freshness", "generated-future")
        self.assert_refused(lambda d: d.update(generatedAt=_ts(lower - timedelta(seconds=1))),
                            "freshness", "generated-stale")
        self.assert_refused(at("peerings", lower - timedelta(seconds=1)), "freshness", "observed-stale")
        self.assert_refused(at("apimPolicy", T0 - timedelta(minutes=29)), "freshness",
                            "observed-after-generated")
        self.assert_refused(lambda d: d.update(generatedAt="2026-12-01T12:00:00.5Z"), "freshness",
                            "timestamp-format")
        self.assert_refused(lambda d: d["checks"]["peerings"].update(observedAt=None), "freshness",
                            "observations-unavailable")

    def test_activation_ready_is_never_read_from_the_file(self):
        doc = copy.deepcopy(self.doc)
        doc["activationReady"] = True
        doc["checks"]["crossAppIsolation"]["negativeCasesRefused"] = 1
        result = self.run_doc(doc)
        self.assertFalse(result.activation_ready)
        self.assertEqual(result.checks["schema"], "top-level-keys")


class ScopeSetTests(unittest.TestCase):
    def test_hash_is_deterministic_and_order_independent(self):
        data = manifest_bytes()
        a = r.qualified_scope_sha256(data, ("dep-b", "dep-a"), ("tool_loop", "summarization"))
        b = r.qualified_scope_sha256(data, ("dep-a", "dep-b"), ("summarization", "tool_loop"))
        self.assertEqual(a, b)
        scope = r.qualified_scope_set(data, DEPLOYMENTS, ("tool_loop",))
        self.assertEqual(scope["operations"], [{"method": "POST", "path": "/chat/completions",
                                                "stream": "allowed"}])
        self.assertEqual([m["deployment"] for m in scope["models"]], ["dep-a", "dep-b"])
        self.assertEqual(hashlib.sha256(r.qualified_scope_bytes(scope)).hexdigest(),
                         r.qualified_scope_sha256(data, DEPLOYMENTS, ("tool_loop",)))
        self.assertFalse(r.qualified_scope_bytes(scope).endswith(b"\n"))

    def test_hash_changes_with_scope_models_operations_or_manifest(self):
        data = manifest_bytes()
        base = r.qualified_scope_sha256(data, DEPLOYMENTS, r.QUALIFIABLE_SCOPES)
        self.assertNotEqual(base, r.qualified_scope_sha256(data, DEPLOYMENTS, ("tool_loop",)))
        self.assertNotEqual(base, r.qualified_scope_sha256(data, ("dep-a",), r.QUALIFIABLE_SCOPES))
        other = json.loads(data)
        other["models"]["dep-a"]["targets"][0]["sku"] = "DataZoneStandard"
        self.assertNotEqual(base, r.qualified_scope_sha256(r.canonical_json(other), DEPLOYMENTS,
                                                           r.QUALIFIABLE_SCOPES))
        other = json.loads(data)
        other["gateway"]["pathPrefix"] = "/q/v1"
        self.assertNotEqual(base, r.qualified_scope_sha256(r.canonical_json(other), DEPLOYMENTS,
                                                           r.QUALIFIABLE_SCOPES))

    def test_scope_refusals(self):
        data = manifest_bytes()
        cases = [
            (data, DEPLOYMENTS, ("unknown",), "scope-unsupported"),
            (data, DEPLOYMENTS, ("tool_loop", "tool_loop"), "scope-unsupported"),
            (data, DEPLOYMENTS, ("embeddings",), "scope-embeddings-unavailable"),
            (data, ("dep-a", "missing"), ("tool_loop",), "scope-deployment-not-unique"),
            (data, (), ("tool_loop",), "scope-deployments"),
            (data, ("dep-a", "dep-a"), ("tool_loop",), "scope-deployments"),
        ]
        undeclared = json.loads(data)
        undeclared["models"]["dep-a"]["operations"] = ["/embeddings"]
        cases.append((r.canonical_json(undeclared), DEPLOYMENTS, ("tool_loop",), "scope-model-shape"))
        twice = json.loads(data)
        twice["models"]["other"]["targets"].append({"deployment": "dep-a", "sku": "GlobalStandard"})
        cases.append((r.canonical_json(twice), DEPLOYMENTS, ("tool_loop",), "scope-deployment-not-unique"))
        multi = json.loads(data)
        multi["models"]["dep-a"]["targets"].append({"deployment": "dep-x", "sku": "GlobalStandard"})
        cases.append((r.canonical_json(multi), DEPLOYMENTS, ("tool_loop",), "scope-model-shape"))
        for raw, deployments, scopes, code in cases:
            with self.subTest(code=code, scopes=scopes):
                with self.assertRaises(r.ReadinessError) as caught:
                    r.qualified_scope_set(raw, deployments, scopes)
                self.assertEqual(caught.exception.code, code)

    def test_embeddings_scope_requires_declared_operation(self):
        doc = json.loads(manifest_bytes())
        doc["operations"].append({"method": "POST", "path": "/embeddings", "stream": "forbidden"})
        r.qualified_scope_set(r.canonical_json(doc), DEPLOYMENTS, ("embeddings",))

    def test_confirmed_placement_gates_origin_and_dns_link_strictly(self):
        with _placement_restored():
            placement = r.require_placement()
            host, zone = placement.host, placement.private_dns_zone
            good = {"phase": "complete", "fqdn": host, "addresses": ["10.250.3.113"]}
            self.assertTrue(r.verify_origin_probe(good)["resolvedPrivate"])
            for addresses, code in ((["10.250.3.114"], "origin-address-mismatch"),
                                    (["10.241.0.5"], "origin-address-mismatch"),
                                    (["10.250.3.113", "10.250.3.112"], "origin-address-mismatch"),
                                    (["20.88.1.2"], "origin-not-private")):
                with self.subTest(addresses=addresses), self.assertRaises(r.ReadinessError) as caught:
                    r.verify_origin_probe({**good, "addresses": addresses})
                self.assertEqual(caught.exception.code, code)

            binding = dataclasses.replace(binding_for(), gateway_host=host, private_dns_zone=zone,
                                          base_url=placement.base_url)
            zone_id = SUB + f"Microsoft.Network/privateDnsZones/{zone}"

            def dns_link(vnet=VNET, zid=zone_id):
                doc = artifact(binding)
                doc["checks"]["callerDnsLink"].update(privateDnsZoneId=zid, virtualNetworkId=vnet,
                                                      linkId=zid + "/virtualNetworkLinks/caller")
                return r.validate_artifact(r.canonical_json(doc), binding, T0).checks["callerDnsLink"]

            self.assertIsNone(dns_link())
            self.assertEqual(dns_link(vnet=SUB + "Microsoft.Network/virtualNetworks/vnet-pegw-eus2"),
                             "dns-link-not-caller-vnet")
            calm = SUB + "Microsoft.Network/privateDnsZones/calmglacier-4f900afa.eastus2.azurecontainerapps.io"
            self.assertEqual(dns_link(zid=calm), "dns-zone-not-gateway-domain")

    def test_placement_is_confirmed_and_rpin_unset_until_reviewed(self):
        with _placement_restored():
            placement = r.PLACEMENT
        assert placement is not None
        self.assertEqual(placement.host,
                         "ca-pegw-eus2-s7p-candidate.thankfulbay-dd5d4573.eastus2.azurecontainerapps.io")
        self.assertEqual(placement.private_dns_zone, "thankfulbay-dd5d4573.eastus2.azurecontainerapps.io")
        self.assertEqual((placement.gateway_subnet, placement.private_address),
                         ("10.250.3.64/26", "10.250.3.113"))
        self.assertEqual(placement.base_url,
                         f"https://{placement.host}/ai4ia-prod/v1")
        # Confirmed, but no R-pin, so no binding can be admitted for it yet.
        self.assertIsNone(r.RPIN)
        self.assertEqual(r.PINNED_BINDINGS, {})
        with _placement_restored(), self.assertRaises(r.ReadinessError) as caught:
            r.pinned_binding("0" * 64, "0" * 64)
        self.assertEqual(caught.exception.code, "manifest-not-pinned")
        self.assertEqual(len(r.STAGE_A_DEPLOYMENTS), 22)
        self.assertEqual(r.QUALIFIABLE_SCOPES,
                         ("document_processing", "memory_planner", "summarization", "tool_loop"))
        self.assertNotIn(r.EMBEDDINGS_SCOPE, r.QUALIFIABLE_SCOPES)
        source = Path(r.__file__).read_text(encoding="utf-8")
        self.assertNotIn("redground", source)
        self.assertNotIn("8dac7be40ac245d3", source)

    def test_placement_must_be_a_consistent_host_and_zone(self):
        self.assertEqual(TEST_PLACEMENT.base_url, f"https://{HOST}/p/v1")
        for bad in ({"host": "gw.example.invalid", "private_dns_zone": "other.invalid"},
                    {"host": "a.gw.example.invalid", "private_dns_zone": "example.invalid"},
                    {"host": "GW.example.invalid", "private_dns_zone": "example.invalid"},
                    {"host": "example.invalid", "private_dns_zone": "example.invalid"}):
            with self.subTest(**bad), self.assertRaises(ValueError):
                r.GatewayPlacement(**bad, gateway_subnet="10.40.2.0/24", private_address="10.40.2.9")
        # The pinned address must be a usable host inside a canonical private subnet.
        for subnet, address in (("10.40.2.0/24", "10.40.3.9"), ("10.40.2.1/24", "10.40.2.9"),
                                ("20.40.2.0/24", "20.40.2.9"), ("10.40.2.0/24", "10.40.2.0"),
                                ("10.40.2.0/24", "10.40.2.255"), ("10.40.2.0/24", "010.40.2.9"),
                                ("10.40.2.0/24", "host")):
            with self.subTest(subnet=subnet, address=address), self.assertRaises(ValueError):
                r.GatewayPlacement(host=HOST, private_dns_zone="example.invalid",
                                   gateway_subnet=subnet, private_address=address)
        self.assertNotIn("10.40.2.9", json.dumps(dataclasses.asdict(binding_for()), default=str))

    def test_scope_cli_refuses_while_unpinned(self):
        out = io.StringIO()
        with unpinned(), contextlib.redirect_stdout(out):
            self.assertEqual(r.main(["scope"]), 2)
        self.assertEqual(json.loads(out.getvalue()), {"refused": "placement-not-pinned"})
        # The held placement alone is not enough: no R-pin, no scope.
        out = io.StringIO()
        with _placement_restored(), contextlib.redirect_stdout(out):
            self.assertEqual(r.main(["scope"]), 2)
        self.assertEqual(json.loads(out.getvalue()), {"refused": "rpin-not-pinned"})


@contextlib.contextmanager
def _placement_restored():
    """Temporarily expose the real (module source) placement pin."""
    _placement.stop()
    try:
        yield
    finally:
        _placement.start()


class BindingDerivationTests(unittest.TestCase):
    def setUp(self):
        self.data = manifest_bytes()
        self.binding = binding_for(self.data)
        patcher = mock.patch.dict(r.PINNED_BINDINGS, {self.binding.manifest_sha256: self.binding}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_bindings_are_derived_from_the_manifest_bytes(self):
        self.assertEqual(r.derive_bindings(self.data, SIDECAR), self.binding)

    def test_derivation_refusals(self):
        def code(manifest, sidecar=SIDECAR):
            with self.assertRaises(r.ReadinessError) as caught:
                r.derive_bindings(manifest, sidecar)
            return caught.exception.code

        self.assertEqual(code(self.data + b" "), "manifest-not-pinned")
        self.assertEqual(code(self.data, b"other"), "sidecar-not-pinned")
        # A pinned record that disagrees with the bytes (e.g. a hand-typed audience) refuses.
        wrong = dataclasses.replace(self.binding, audience="api://constant")
        with mock.patch.dict(r.PINNED_BINDINGS, {self.binding.manifest_sha256: wrong}):
            self.assertEqual(code(self.data), "manifest-binding-mismatch")
        wrong = dataclasses.replace(self.binding, qualified_scope_sha256="0" * 64)
        with mock.patch.dict(r.PINNED_BINDINGS, {self.binding.manifest_sha256: wrong}):
            self.assertEqual(code(self.data), "manifest-binding-mismatch")

    def test_admit_requires_every_check(self):
        doc = artifact(self.binding)
        raw = r.canonical_json(doc)
        self.assertTrue(r.admit(raw, self.data, SIDECAR, T0).activation_ready)
        for target in (lambda: r.derive_bindings(self.data, SIDECAR),
                       lambda: r.admit(raw, self.data, SIDECAR, T0)):
            with unpinned(), self.assertRaises(r.ReadinessError) as caught:
                target()
            self.assertEqual(caught.exception.code, "placement-not-pinned")
        other_zone = r.GatewayPlacement(host="gw.other.invalid", private_dns_zone="other.invalid",
                                        path_prefix="/p/v1", gateway_subnet="10.40.2.0/24",
                                        private_address="10.40.2.9")
        with mock.patch.object(r, "PLACEMENT", other_zone), self.assertRaises(r.ReadinessError) as caught:
            r.derive_bindings(self.data, SIDECAR)
        self.assertEqual(caught.exception.code, "placement-binding-mismatch")
        doc["checks"]["crossAppIsolation"]["negativeCasesRefused"] = 5
        with self.assertRaises(r.ReadinessError) as caught:
            r.admit(r.canonical_json(doc), self.data, SIDECAR, T0)
        self.assertEqual(caught.exception.code, "not-ready:crossAppIsolation:isolation-not-refused")

    def test_secret_decode(self):
        raw = r.canonical_json(artifact(self.binding))
        packed = base64.b64encode(gzip.compress(raw)).decode()
        self.assertEqual(r.decode_secret(packed), raw)
        for value, code in (("", "secret-shape"), ("é", "secret-shape"), ("@@@", "secret-decode"),
                            (base64.b64encode(b"plain").decode(), "secret-decode"),
                            (base64.b64encode(gzip.compress(b"x" * (r.MAX_ARTIFACT_BYTES + 1))).decode(),
                             "artifact-too-large")):
            with self.subTest(code=code):
                with self.assertRaises(r.ReadinessError) as caught:
                    r.decode_secret(value)
                self.assertEqual(caught.exception.code, code)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.data = manifest_bytes()
        self.binding = binding_for(self.data)
        patcher = mock.patch.dict(r.PINNED_BINDINGS, {self.binding.manifest_sha256: self.binding}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def run_cli(self, doc, *extra):
        path = os.path.join(self.dir.name, "artifact.json")
        Path(path).write_bytes(r.canonical_json(doc))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = r.main(["validate", "--artifact", path,
                             "--manifest-sha256", self.binding.manifest_sha256,
                             "--sidecar-sha256", self.binding.sidecar_sha256,
                             "--t0", _ts(T0), *extra])
        return status, out.getvalue()

    def test_cli_reports_only_digests_and_codes(self):
        doc = artifact(self.binding)
        status, text = self.run_cli(doc)
        self.assertEqual(status, 0)
        report = json.loads(text)
        self.assertEqual(set(report), {"activationReady", "bytes", "checks", "schema", "sha256"})
        self.assertTrue(report["activationReady"])
        self.assertEqual(report["sha256"], hashlib.sha256(r.canonical_json(doc)).hexdigest())

        doc["checks"]["callerBinding"]["callerClientId"] = CLIENT
        status, text = self.run_cli(doc)
        self.assertEqual(status, 1)
        self.assertEqual(json.loads(text)["checks"]["callerBinding"], "fail:caller-mismatch")
        for secret in (CALLER, CLIENT, PRINCIPAL, HOST, VNET, ZONE, "run:1#step", "a" * 40, "api://example"):
            self.assertNotIn(secret, text)

    def test_cli_refuses_unpinned_digests(self):
        path = os.path.join(self.dir.name, "artifact.json")
        Path(path).write_bytes(b"{}\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = r.main(["validate", "--artifact", path, "--manifest-sha256", "0" * 64,
                             "--sidecar-sha256", self.binding.sidecar_sha256])
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(out.getvalue()), {"activationReady": False, "refused": "manifest-not-pinned"})

    def test_cli_refuses_while_placement_is_unpinned(self):
        with unpinned():
            status, text = self.run_cli(artifact(self.binding))
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(text), {"activationReady": False, "refused": "placement-not-pinned"})
        # Same fixture, pin present: admitted.
        self.assertEqual(self.run_cli(artifact(self.binding))[0], 0)

    def test_artifact_cannot_supply_its_own_placement(self):
        # A pinned binding whose host/zone differ from the reviewed placement refuses.
        moved = dataclasses.replace(TEST_PLACEMENT, host="gw2.example.invalid")
        with mock.patch.object(r, "PLACEMENT", moved):
            status, text = self.run_cli(artifact(self.binding))
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(text)["refused"], "placement-binding-mismatch")

    def test_cli_default_t0_is_now(self):
        doc = artifact(self.binding)
        status, text = self.run_cli(doc)
        self.assertEqual(status, 0)
        path = os.path.join(self.dir.name, "artifact.json")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = r.main(["validate", "--artifact", path,
                             "--manifest-sha256", self.binding.manifest_sha256,
                             "--sidecar-sha256", self.binding.sidecar_sha256])
        # The fixture is dated 2026-12-01; "now" differs, so freshness decides, not a default pass.
        expected = 0 if abs(datetime.now(timezone.utc) - T0) < timedelta(hours=23) else 1
        self.assertEqual(status, expected)


if __name__ == "__main__":
    unittest.main()
