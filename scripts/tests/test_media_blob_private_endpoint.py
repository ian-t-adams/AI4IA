"""Offline controls for the standalone media Blob private endpoint module.

The module must stay an isolated two-resource Create: it reuses the document Blob
repair's zone/link/subnet and the generated-media account as `existing` references
and can only be selected by the media-blob packet, never by the root or another writer.
"""
from __future__ import annotations

import json
import re
import subprocess
import unittest
from pathlib import Path

from scripts._private_recovery_packets import MODULES
from scripts.tests.test_bicep_compilation import _compile

ROOT = Path(__file__).resolve().parents[2]
MODULE = ROOT / "infra" / "modules" / "media-blob-private-endpoint.bicep"
DOCUMENT_MODULE = ROOT / "infra" / "modules" / "blob-private-network.bicep"
DATA = ROOT / "infra" / "modules" / "data.bicep"

ENDPOINT = "Microsoft.Network/privateEndpoints"
ZONE_GROUP = "Microsoft.Network/privateEndpoints/privateDnsZoneGroups"
ZONE = "Microsoft.Network/privateDnsZones"


def compiled(path: Path) -> tuple[dict, str]:
    build = _compile(path)
    if build.returncode != 0:
        raise AssertionError(f"Bicep compilation failed ({build.returncode}):\n{build.stderr}")
    return json.loads(build.stdout), build.stderr


def rows(template: dict) -> list[dict]:
    resources = template["resources"]
    return list(resources.values()) if isinstance(resources, dict) else list(resources)


def variable(source: str, name: str) -> str:
    match = re.search(rf"^var {name} = (.+)$", source, re.MULTILINE)
    assert match, name
    return match.group(1).strip()


class MediaBlobPrivateEndpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.template, cls.diagnostics = compiled(MODULE)
        cls.document, _ = compiled(DOCUMENT_MODULE)
        cls.rows = {row["type"]: row for row in rows(cls.template)}

    def test_compiles_without_diagnostics(self) -> None:
        self.assertEqual(re.findall(r"(?im)^.*\(\d+,\d+\)\s*:\s*(?:warning|error)\s+\S+.*$", self.diagnostics), [])

    def test_declares_exactly_the_endpoint_and_its_zone_group(self) -> None:
        # Existing references (VNet, subnet, account, DNS zone) compile to no resource row,
        # so anything else here would be a new write: storage, zone, link, role, NSG, app.
        self.assertEqual([row["type"] for row in rows(self.template)], [ENDPOINT, ZONE_GROUP])
        self.assertNotIn("outputs", self.template)

    def test_endpoint_targets_only_the_generated_media_blob_in_the_existing_endpoint_subnet(self) -> None:
        endpoint = self.rows[ENDPOINT]["properties"]
        (connection,) = endpoint["privateLinkServiceConnections"]
        self.assertEqual(connection["properties"]["groupIds"], ["blob"])
        self.assertEqual(connection["properties"]["privateLinkServiceId"],
                         "[resourceId('Microsoft.Storage/storageAccounts', variables('mediaStorageName'))]")
        self.assertNotIn("manualPrivateLinkServiceConnections", endpoint)
        self.assertEqual(endpoint["subnet"]["id"],
                         "[resourceId('Microsoft.Network/virtualNetworks/subnets', "
                         "format('vnet-{0}', variables('name')), 'cosmos')]")

    def test_media_account_name_is_pinned_to_data_template_and_not_the_document_account(self) -> None:
        media = variable(MODULE.read_text(encoding="utf-8"), "mediaStorageName")
        data = DATA.read_text(encoding="utf-8")
        self.assertEqual(media, variable(data, "imageStorageName"))
        self.assertNotEqual(media, variable(data, "documentStorageName"))
        self.assertEqual(self.template["variables"]["mediaStorageName"], "[format('sti{0}', uniqueString(resourceGroup().id))]")

    def test_reuses_the_document_zone_and_never_touches_the_document_endpoint(self) -> None:
        document = {row["type"]: row for row in rows(self.document)}
        (config,) = self.rows[ZONE_GROUP]["properties"]["privateDnsZoneConfigs"]
        zone = ("[resourceId('Microsoft.Network/privateDnsZones', "
                f"{document[ZONE]['name'][len('[') : -len(']')]})]")
        self.assertEqual(config["properties"]["privateDnsZoneId"], zone)
        self.assertEqual(self.rows[ZONE_GROUP]["name"],
                         "[format('{0}/{1}', format('pe-{0}-media-blob', variables('name')), 'default')]")
        self.assertEqual(document[ENDPOINT]["name"], "[format('pe-{0}-blob', variables('name'))]")
        self.assertNotEqual(self.rows[ENDPOINT]["name"], document[ENDPOINT]["name"])
        self.assertEqual(self.template["variables"]["name"], self.document["variables"]["name"])

    def test_parameters_cannot_redirect_it_or_carry_secrets(self) -> None:
        self.assertEqual(sorted(self.template["parameters"]), ["environmentName", "location", "tags", "workload"])
        for parameter in self.template["parameters"].values():
            self.assertNotIn(parameter["type"], ("secureString", "secureObject"))
        self.assertNotIn("SecurityControl", MODULE.read_text(encoding="utf-8"))

    def test_only_the_media_packet_can_select_the_module(self) -> None:
        self.assertTrue(self.referenced_by("blob-private-network.bicep"))
        self.assertEqual(self.referenced_by("media-blob-private-endpoint"), ["scripts/_private_recovery_packets.py"])
        self.assertEqual([key for key, value in MODULES.items() if value == MODULE.name], ["media-blob"])

    @staticmethod
    def referenced_by(needle: str) -> list[str]:
        paths = subprocess.run(["git", "ls-files", "infra", "scripts", ".github", "azure.yaml"], cwd=ROOT,
                               check=True, capture_output=True, text=True).stdout.splitlines()
        return [
            path for path in paths
            if "tests" not in Path(path).parts and not path.endswith(("media-blob-private-endpoint.bicep", "resource-ownership.json"))
            and needle in (ROOT / path).read_text(encoding="utf-8", errors="ignore")
        ]


if __name__ == "__main__":
    unittest.main()
