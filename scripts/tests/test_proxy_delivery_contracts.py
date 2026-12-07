"""Contracts for the vendored proxy source, its tests, and scanner scope.

The proxy is no longer deployed: its Container App, Bicep module and image build
were removed when AI4IA moved to the shared apps gateway.
"""

from __future__ import annotations

import json
import re
import unittest
from datetime import date
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DOCKER_BUILD = ROOT / ".github" / "workflows" / "docker-build.yml"
CODEQL = ROOT / ".github" / "workflows" / "codeql.yml"
SECURITY_SCAN = ROOT / ".github" / "workflows" / "security-scan.yml"
GITLEAKS = ROOT / ".gitleaks.toml"
TRIVY_EXCEPTIONS = ROOT / "proxy" / ".trivyignore"
TRIVY_MISCONFIG_EXCEPTIONS = ROOT / ".trivyignore.yaml"
GITLEAKS_IGNORE = ROOT / ".gitleaksignore"
UPSTREAM_PROVENANCE = ROOT / "proxy" / "upstream-provenance.json"
PROXY_DOCKERIGNORE = ROOT / "proxy" / ".dockerignore"
CONFIG_FACTORY = (
    ROOT / "proxy" / "SimpleL7Proxy" / "Config" / "ConfigFactory.cs"
)
APP_CONFIG_SERVICE = (
    ROOT / "proxy" / "SimpleL7Proxy" / "Config" / "AppConfigService.cs"
)
APP_CONFIG_KEY_POLICY = (
    ROOT / "proxy" / "SimpleL7Proxy" / "Config" / "AppConfigKeyPolicy.cs"
)
PROXY_CONFIG = ROOT / "proxy" / "SimpleL7Proxy" / "Config" / "ProxyConfig.cs"
API_CONFIG = ROOT / "app" / "api" / "src" / "ai4ia_api" / "config.py"


class ProxyRuntimeContracts(unittest.TestCase):
    def test_bounded_metadata_is_bound_before_configurable_stripping(self) -> None:
        source = (ROOT / "proxy" / "SimpleL7Proxy" / "server.cs").read_text(encoding="utf-8")
        authenticated = source.index("authenticatedKey = isValid;")
        bound = source.index("NoReplayAttempt.BindAuthenticated(rd, authenticatedKey, _options)")
        strip = source.index("foreach (var header in _disallowedHeaders)")
        recheck = source.index("NoReplayAttempt.ValidateState(rd)")
        self.assertLess(authenticated, bound)
        self.assertLess(bound, strip)
        self.assertLess(strip, recheck)

    def test_proxy_ci_requires_actual_test_discovery(self) -> None:
        workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "quality.yml").read_text())
        commands = "\n".join(step.get("run", "") for step in workflow["jobs"]["proxy-dotnet"]["steps"])
        self.assertIn("dotnet restore", commands)
        self.assertIn("--locked-mode", commands)
        self.assertIn("--no-build --no-restore", commands)
        self.assertIn("-- --minimum-expected-tests 40", commands)

    def test_secret_adjacent_warm_reload_debug_output_cannot_be_reenabled(self) -> None:
        source = CONFIG_FACTORY.read_text(encoding="utf-8")
        self.assertNotIn("[WARM]", source)
        self.assertNotIn("TODO: remove debug", source)

    def test_failed_app_config_download_is_checked_before_result_value(self) -> None:
        source = APP_CONFIG_SERVICE.read_text(encoding="utf-8")
        start = source.index("private async Task ProcessRefreshAsync")
        end = source.index("private async Task<string?> ReadSentinelAsync", start)
        refresh = source[start:end]
        self.assertEqual(
            refresh.count("if (result == null)"),
            1,
            "ProcessRefreshAsync must have one explicit failed-download guard",
        )
        null_guard = refresh.index("if (result == null)")
        dereference = refresh.index("var (warm, cold) = result.Value")
        self.assertLess(
            null_guard,
            dereference,
            "a transient App Configuration failure must return before result.Value",
        )


class AppConfigurationKeyPolicyContracts(unittest.TestCase):
    """The proxy's behavior under the policy is tested in AI4IA.Proxy.Tests. This binds
    the request-timeout floor to the API's own per-call waits.
    """

    @staticmethod
    def _policy_constant(name: str) -> int:
        match = re.search(
            rf"internal const int {name} = ([\d_]+);",
            APP_CONFIG_KEY_POLICY.read_text(encoding="utf-8"),
        )
        if match is None:
            raise AssertionError(f"AppConfigKeyPolicy.cs declares no {name}")
        return int(match[1].replace("_", ""))

    def test_request_timeout_floor_covers_every_proxied_api_wait(self) -> None:
        # The proxy gives each backend attempt at most this long to return response headers.
        # The API waits for each proxied call with one of these per-call timeouts.
        waits = {
            name: float(value)
            for name, value in re.findall(
                r"^\s+(gateway_(?:\w+_)?timeout_seconds): float = ([\d.]+)\s*$",
                API_CONFIG.read_text(encoding="utf-8"),
                re.MULTILINE,
            )
        }
        self.assertLessEqual(
            {
                "gateway_timeout_seconds",
                "gateway_image_timeout_seconds",
                "gateway_audio_timeout_seconds",
            },
            set(waits),
            f"the API's gateway timeouts were not found: {sorted(waits)}",
        )
        self.assertGreaterEqual(
            self._policy_constant("MinTimeoutMs"),
            1000 * max(waits.values()),
            "App Configuration could make the proxy abandon a call the API still waits for",
        )
        # Those defaults are the deployed values: no infra file sets one. The control shows the
        # scan reads the API's authored environment, where such a name would appear.
        authored = "\n".join(
            path.read_text(encoding="utf-8") for path in sorted((ROOT / "infra").rglob("*.bicep"))
        )
        self.assertIn("'AI4IA_DURABLE_WORKFLOW_TIMEOUT_SECONDS'", authored)
        self.assertNotRegex(authored, r"(?i)AI4IA_GATEWAY_\w*TIMEOUT")


class ProxySupplyChainContracts(unittest.TestCase):
    def test_proxy_build_context_excludes_inert_upstream_delivery_files(self) -> None:
        patterns = {
            line.strip()
            for line in PROXY_DOCKERIGNORE.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        }
        self.assertTrue(
            {
                "SimpleL7Proxy/build.sh",
                "SimpleL7Proxy/appconfig-start.sh",
                "SimpleL7Proxy/update-packages.sh",
                "SimpleL7Proxy/Dockerfile",
                "SimpleL7Proxy/sample-deployment.yaml",
                "SimpleL7Proxy/scratch",
            }.issubset(patterns)
        )

    def test_csharp_and_patched_proxy_files_are_not_blanket_excluded(self) -> None:
        codeql = yaml.safe_load(CODEQL.read_text(encoding="utf-8"))
        matrix = codeql["jobs"]["analyze"]["strategy"]["matrix"]["include"]
        self.assertIn({"language": "csharp", "build-mode": "manual"}, matrix)
        self.assertIn(
            "dotnet restore proxy/AI4IA.Proxy.Tests/AI4IA.Proxy.Tests.csproj "
            "--locked-mode",
            CODEQL.read_text(encoding="utf-8"),
        )
        self.assertNotIn("skip-dirs: proxy/SimpleL7Proxy", SECURITY_SCAN.read_text())
        self.assertNotRegex(
            GITLEAKS.read_text(encoding="utf-8"),
            r"paths\s*=\s*\[[^\]]*proxy/SimpleL7Proxy",
        )
        fingerprints = [
            line.strip()
            for line in GITLEAKS_IGNORE.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(
            fingerprints,
            [
                "f80974f2aaeab53a3b329a7b518aea43a5248cb6:"
                "proxy/SimpleL7Proxy/Config/ProxyConfig.cs:generic-api-key:80",
                "acb259e92fba446d697e020db76c6b43d9df5689:"
                "app/api/tests/test_auth_entra.py:generic-api-key:36",
            ],
        )

    def test_vulnerability_exceptions_are_exact_cves(self) -> None:
        lines = TRIVY_EXCEPTIONS.read_text(encoding="utf-8").splitlines()
        exceptions = []
        for index, line in enumerate(lines):
            exception = line.strip()
            if not exception or exception.startswith("#"):
                continue
            exceptions.append(exception)
            self.assertRegex(exception, r"^CVE-\d{4}-\d{4,}$")
            metadata: dict[str, str] = {}
            cursor = index - 1
            while cursor >= 0 and lines[cursor].lstrip().startswith("#"):
                comment = lines[cursor].lstrip()[1:].strip()
                if ":" in comment:
                    key, value = comment.split(":", 1)
                    metadata[key.strip()] = value.strip()
                cursor -= 1
            self.assertRegex(metadata.get("owner", ""), r"^@[A-Za-z0-9-]+$")
            self.assertRegex(metadata.get("tracking", ""), r"^https://")
            self.assertGreater(len(metadata.get("rationale", "")), 20)
            expiry = date.fromisoformat(metadata.get("expires", "0001-01-01"))
            self.assertGreaterEqual(expiry, date.today())
        self.assertNotIn("*", exceptions)

    def test_vendored_misconfig_exceptions_cover_only_unpatched_blobs(self) -> None:
        policy = yaml.safe_load(
            TRIVY_MISCONFIG_EXCEPTIONS.read_text(encoding="utf-8")
        )
        provenance = json.loads(UPSTREAM_PROVENANCE.read_text(encoding="utf-8"))
        vendored_paths = {
            path
            for exception in policy["misconfigurations"]
            for path in exception.get("paths", [])
            if path.startswith("proxy/SimpleL7Proxy/")
        }
        self.assertEqual(
            vendored_paths,
            {
                "proxy/SimpleL7Proxy/Dockerfile",
                "proxy/SimpleL7Proxy/sample-deployment.yaml",
            },
        )
        for path in vendored_paths:
            relative = path.removeprefix("proxy/")
            self.assertEqual(
                provenance["files"][relative]["disposition"],
                "upstream-equivalent",
            )

    def test_proxy_docker_restore_is_locked_and_publish_does_not_reresolve(self) -> None:
        dockerfile = (ROOT / "proxy" / "Dockerfile").read_text(encoding="utf-8")
        for lockfile in (
            "Shared/packages.lock.json",
            "Shared-parser/packages.lock.json",
            "SimpleL7Proxy/packages.lock.json",
        ):
            self.assertIn(f"COPY {lockfile}", dockerfile)
        self.assertIn("RUN dotnet restore --locked-mode", dockerfile)
        self.assertIn("RUN dotnet publish -c Release -o /app/out --no-restore", dockerfile)


if __name__ == "__main__":
    unittest.main()
