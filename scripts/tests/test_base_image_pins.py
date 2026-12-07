"""Base images CI builds must be pinned to an immutable digest (finding P1-7).

A tag is a mutable pointer. `docker-build.yml` resolves `node:22-alpine` when a
PR runs; `deploy.yml` resolves it again later. Nothing guarantees the two see
the same bytes, and nothing in the repository records which bytes were used --
so "CI is green" never proved anything about what production runs. This is not
theoretical: when these pins were taken, `python:3.12-slim` had moved the
previous day.

Pinning `tag@sha256:<digest>` fixes that for every image CI actually builds.
The digest is the enforcement; the tag is kept because Dependabot's docker
ecosystem parses and rewrites the pair, and because a bare digest tells a human
reader nothing about the major version.

Three properties are worth a gate, and each maps to a way the pin quietly rots:

1. **Coverage.** A pin is only trustworthy where something resolves it. The
   required-to-pin set is therefore *derived from* `docker-build.yml`, not
   hand-listed -- adding a build job automatically makes that Dockerfile's pin
   mandatory, and a Dockerfile CI never builds must be recorded as a conscious
   exemption instead of silently passing.

2. **Consistency inside a file.** `app/web/Dockerfile` is multi-stage and names
   its base three times. A partial edit leaves two stages on one digest and one
   on another -- a legal, buildable Dockerfile that silently mixes two Node
   builds.

3. **The pinned major vs the CI toolchain.** AGENTS.md has always said the image
   major must track `app-ci.yml`'s `setup-node` / `setup-python` version, and
   the repo has drifted twice anyway (node 22 -> 26, python 3.12 -> 3.14), both
   caught only at audit. Prose is not a gate; this is.

Static and offline on purpose. Whether a digest *resolves* is proved by
`docker-build.yml` actually building both images on every PR -- a wrong digest
fails there, loudly, on the PR that introduces it.
"""

from __future__ import annotations

import re
import tempfile
import unittest
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

# A hard import, deliberately not guarded by `unittest.skipIf`: a gate that
# skips silently reports success while checking nothing. The workflow step
# installs it.
import yaml

from scripts._base_image_refs import (
    PINNED_REF,
    VENDORED_PREFIXES,
    external_references,
    tracked_dockerfiles,
)

ROOT = Path(__file__).resolve().parents[2]
DOCKER_BUILD = ROOT / ".github/workflows/docker-build.yml"
APP_CI = ROOT / ".github/workflows/app-ci.yml"

# Vendored upstream trees. `proxy/SimpleL7Proxy/` is microsoft/SimpleL7Proxy at a
# pinned commit and carries its own upstream Dockerfile, which AI4IA does not
# build (the AI4IA image is `proxy/Dockerfile`, one level up) and must not edit.
# `.yamllint` excludes the same path for the same reason.
UNPINNED_DOCKERFILES: dict[str, str] = {
    "proxy/Dockerfile": (
        "The vendored proxy is no longer deployed (its Container App and image "
        "build were removed with the shared apps gateway cutover), so docker-build "
        "does not build it. Its two digest pins are still checked as multi-platform "
        "indexes by docker-build and reported by check-base-image-drift."
    ),
}

# Expected (image name, tag prefix) per CI toolchain version key.
CI_TOOLCHAIN = {
    "app/web/Dockerfile": ("node", "node-version"),
    "app/api/Dockerfile": ("python", "python-version"),
}


def _tracked_dockerfiles() -> list[str]:
    """Every Dockerfile this repo owns, vendored upstream trees excluded."""

    return tracked_dockerfiles(ROOT)


def _parse_froms(path: str) -> list[str]:
    """External base-image references in ``path``, skipping intra-file stages."""

    return [reference for _, reference in external_references(ROOT / path)]


def _dockerfiles_built_by_ci() -> set[str]:
    document = yaml.safe_load(DOCKER_BUILD.read_text(encoding="utf-8"))
    built: set[str] = set()
    for job in (document.get("jobs") or {}).values():
        for step in (job or {}).get("steps") or []:
            uses = str(step.get("uses") or "")
            if uses.startswith("docker/build-push-action"):
                target = ((step.get("with") or {}).get("file")) or ""
                if target:
                    built.add(str(target))
            # A hand-rolled `docker buildx build --file X` counts too.
            for match in re.finditer(r"--file[=\s]+(\S+)", str(step.get("run") or "")):
                built.add(match.group(1))
    return built


def _setup_versions() -> dict[str, str]:
    """Unambiguous toolchain declarations from the protected shipping jobs."""

    document = yaml.safe_load(APP_CI.read_text(encoding="utf-8"))
    jobs = document.get("jobs") or {}
    versions: dict[str, str] = {}
    for job_id, action, key in (
        ("web", "actions/setup-node", "node-version"),
        ("api", "actions/setup-python", "python-version"),
    ):
        job = jobs.get(job_id)
        if not isinstance(job, dict) or not isinstance(job.get("steps"), list):
            raise AssertionError(f"{job_id}: missing shipping job steps")
        declared = set()
        for step in job["steps"]:
            if not isinstance(step, dict) or not str(step.get("uses", "")).startswith(f"{action}@"):
                continue
            with_block = step.get("with")
            value = with_block.get(key) if isinstance(with_block, dict) else None
            if (
                not isinstance(value, (str, int, float)) or isinstance(value, bool)
                or not str(value).strip()
            ):
                raise AssertionError(f"{job_id}: missing shipping {key} declaration")
            declared.add(str(value))
        if len(declared) != 1:
            raise AssertionError(f"{job_id}: missing or conflicting shipping {key} declarations")
        versions[key] = declared.pop()
    return versions


class ShippingToolchainSelectionTests(unittest.TestCase):
    def workflow(self) -> dict:
        return {"jobs": {
            "web": {"steps": [{"uses": "actions/setup-node@reviewed", "with": {"node-version": "22"}}]},
            "api": {"steps": [{"uses": "actions/setup-python@reviewed", "with": {"python-version": "3.12"}}]},
            "later-diagnostic": {"steps": [
                {"uses": "actions/setup-node@reviewed", "with": {"node-version": "22.23.2"}},
                {"uses": "actions/setup-python@reviewed", "with": {"python-version": "3.14"}},
            ]},
        }}

    @contextmanager
    def using_workflow(self, document):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "app-ci.yml"
            path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
            with patch(f"{__name__}.APP_CI", path):
                yield

    def test_shipping_versions_are_not_shadowed_by_later_diagnostics(self):
        with self.using_workflow(self.workflow()):
            self.assertEqual(_setup_versions(), {"node-version": "22", "python-version": "3.12"})
            BaseImagePinTests().test_pinned_major_matches_the_ci_toolchain()

    def test_wrong_shipping_versions_cannot_be_hidden_by_later_diagnostics(self):
        for diagnostic_node in ("22.23.2", "22"):
            document = self.workflow()
            document["jobs"]["web"]["steps"][0]["with"]["node-version"] = "26"
            document["jobs"]["later-diagnostic"]["steps"][0]["with"]["node-version"] = diagnostic_node
            with self.using_workflow(document):
                self.assertEqual(_setup_versions()["node-version"], "26")
                with self.assertRaisesRegex(AssertionError, "node-version: '26'"):
                    BaseImagePinTests().test_pinned_major_matches_the_ci_toolchain()
        document = self.workflow()
        document["jobs"]["api"]["steps"][0]["with"]["python-version"] = "3.14"
        document["jobs"]["later-diagnostic"]["steps"][1]["with"]["python-version"] = "3.12"
        with self.using_workflow(document):
            self.assertEqual(_setup_versions()["python-version"], "3.14")
            with self.assertRaisesRegex(AssertionError, "python-version: '3.14'"):
                BaseImagePinTests().test_pinned_major_matches_the_ci_toolchain()

    def test_missing_primary_jobs_actions_and_versions_are_rejected(self):
        for job_id, key in (("web", "node-version"), ("api", "python-version")):
            for missing in ("job", "steps", "action", "version", "empty-version"):
                document = self.workflow()
                job = document["jobs"][job_id]
                if missing == "job":
                    del document["jobs"][job_id]
                elif missing == "steps":
                    job["steps"] = []
                elif missing == "action":
                    job["steps"][0]["uses"] = "actions/not-the-shipping-setup@reviewed"
                elif missing == "version":
                    del job["steps"][0]["with"][key]
                else:
                    job["steps"][0]["with"][key] = ""
                with self.subTest(job=job_id, missing=missing), self.using_workflow(document):
                    with self.assertRaisesRegex(AssertionError, f"{job_id}: missing"):
                        _setup_versions()

    def test_conflicting_primary_versions_fail_but_equal_declarations_are_unambiguous(self):
        for job_id, key, other in (("web", "node-version", "26"), ("api", "python-version", "3.14")):
            document = self.workflow()
            steps = document["jobs"][job_id]["steps"]
            steps.append(deepcopy(steps[0]))
            with self.using_workflow(document):
                self.assertEqual(_setup_versions(), {"node-version": "22", "python-version": "3.12"})
            steps[-1]["with"][key] = other
            with self.using_workflow(document):
                with self.assertRaisesRegex(AssertionError, f"{job_id}: missing or conflicting"):
                    _setup_versions()

    def test_declared_precision_is_not_reduced_to_match_a_base_major(self):
        for job_id, key, value in (
            ("web", "node-version", "22.23.2"), ("api", "python-version", "3.12.10"),
        ):
            document = self.workflow()
            document["jobs"][job_id]["steps"][0]["with"][key] = value
            with self.using_workflow(document):
                self.assertEqual(_setup_versions()[key], value)
                with self.assertRaisesRegex(AssertionError, f"{key}: '{re.escape(value)}'"):
                    BaseImagePinTests().test_pinned_major_matches_the_ci_toolchain()


class BaseImagePinTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dockerfiles = _tracked_dockerfiles()
        self.built = _dockerfiles_built_by_ci()

    def test_discovery_is_not_vacuous(self) -> None:
        """A regex that matches nothing would pass every assertion below."""

        self.assertIn("app/web/Dockerfile", self.dockerfiles)
        self.assertIn("app/api/Dockerfile", self.dockerfiles)
        self.assertIn("proxy/Dockerfile", self.dockerfiles)
        # web has three stages on the same base, api has one.
        self.assertEqual(len(_parse_froms("app/web/Dockerfile")), 3)
        self.assertEqual(len(_parse_froms("app/api/Dockerfile")), 1)
        # proxy's two FROMs are external; the `--from=build-env` COPY is not one.
        self.assertEqual(len(_parse_froms("proxy/Dockerfile")), 2)

    def test_the_vendored_exclusion_is_narrow(self) -> None:
        """The vendored filter must hide upstream's file and nothing of ours."""

        self.assertTrue(
            (ROOT / "proxy/SimpleL7Proxy/Dockerfile").is_file(),
            "the vendored upstream Dockerfile this filter exists for is gone; "
            "drop VENDORED_PREFIXES rather than leaving a blanket exclusion",
        )
        self.assertNotIn("proxy/SimpleL7Proxy/Dockerfile", self.dockerfiles)
        for path in self.dockerfiles:
            self.assertFalse(path.startswith(VENDORED_PREFIXES), path)

    def test_docker_build_workflow_builds_all_service_images(self) -> None:
        """The claim 'a wrong digest fails on the PR' depends on this."""

        self.assertEqual(
            self.built,
            {
                "app/web/Dockerfile",
                "app/api/Dockerfile",
            },
        )

    def test_proxy_pins_are_verified_as_multi_platform_indexes(self) -> None:
        workflow = DOCKER_BUILD.read_text(encoding="utf-8")
        self.assertIn("Verify proxy bases are multi-platform index digests", workflow)
        self.assertIn("docker buildx imagetools inspect", workflow)
        self.assertIn("application/vnd.oci.image.index.v1+json", workflow)
        self.assertIn(
            "application/vnd.docker.distribution.manifest.list.v2+json",
            workflow,
        )

    def test_every_tracked_dockerfile_is_classified(self) -> None:
        classified = self.built | set(UNPINNED_DOCKERFILES)
        self.assertEqual(
            set(self.dockerfiles),
            classified,
            "a tracked Dockerfile is neither built by docker-build.yml nor "
            "recorded in UNPINNED_DOCKERFILES. Adding an image should be a "
            "deliberate choice between 'CI builds it, so pin it' and 'CI does "
            "not, and here is why that is acceptable'.",
        )

    def test_ci_built_images_are_pinned_by_digest(self) -> None:
        for path in sorted(self.built):
            refs = _parse_froms(path)
            self.assertTrue(refs, f"{path}: no FROM lines were parsed")
            for ref in refs:
                self.assertRegex(
                    ref,
                    PINNED_REF,
                    f"{path}: base image {ref!r} is not pinned as "
                    "`name:tag@sha256:<64 hex>`. A moving tag lets the image CI "
                    "tested and the image production runs diverge with no diff "
                    "to show for it.",
                )

    def test_one_digest_per_repository_tag_in_a_file(self) -> None:
        for path in sorted(self.built):
            seen: dict[str, str] = {}
            for ref in _parse_froms(path):
                match = PINNED_REF.match(ref)
                if not match:
                    continue
                key = f"{match.group('name')}:{match.group('tag')}"
                digest = match.group("digest")
                self.assertEqual(
                    seen.setdefault(key, digest),
                    digest,
                    f"{path}: {key} is pinned to two different digests. A "
                    "multi-stage build would then mix two different base images.",
                )

    def test_pinned_major_matches_the_ci_toolchain(self) -> None:
        """AGENTS.md's oldest base-image invariant, finally enforced."""

        versions = _setup_versions()
        self.assertEqual(
            set(versions),
            {"node-version", "python-version"},
            "app-ci.yml no longer declares both toolchain versions",
        )
        for path, (image, version_key) in CI_TOOLCHAIN.items():
            declared = versions[version_key]
            refs = _parse_froms(path)
            self.assertTrue(refs, f"{path}: no FROM lines were parsed")
            for ref in refs:
                match = PINNED_REF.match(ref)
                self.assertIsNotNone(match, f"{path}: {ref!r} is not a pinned ref")
                assert match is not None  # narrowing for the type checker
                self.assertEqual(
                    match.group("name"),
                    image,
                    f"{path}: expected a {image} base image, found {ref!r}",
                )
                tag = match.group("tag")
                self.assertTrue(
                    tag == declared or tag.startswith(f"{declared}-"),
                    f"{path}: base image tag {tag!r} does not track app-ci.yml's "
                    f"{version_key}: {declared!r}. Bumping one without the other "
                    "ships a runtime no CI job has exercised -- which is exactly "
                    "how node:26-alpine and python:3.14-slim both reached main.",
                )

    def test_exemptions_are_genuinely_unbuilt_and_still_exist(self) -> None:
        """Keeps the exemption list from outliving its own justification."""

        for path, reason in UNPINNED_DOCKERFILES.items():
            self.assertTrue((ROOT / path).is_file(), f"{path} no longer exists")
            self.assertNotIn(
                path,
                self.built,
                f"{path} is now built by docker-build.yml, so CI can verify a "
                "digest pin for it. Pin it and drop the exemption.",
            )
            self.assertGreater(len(reason), 80, f"{path}: record a real reason")

    def test_web_runtime_stage_drops_the_unused_global_npm(self) -> None:
        """The base image's bundled npm fails the production image scan."""

        text = (ROOT / "app/web/Dockerfile").read_text(encoding="utf-8")
        runner = text.split(" AS runner", 1)[1]
        removal = re.search(r"^RUN rm -rf ([^\\\n]+)", runner, re.M)
        self.assertIsNotNone(removal, "runner stage must remove the global npm")
        removed = set(removal.group(1).split())
        self.assertLessEqual(
            {"/usr/local/lib/node_modules/npm", "/usr/local/bin/npm", "/usr/local/bin/npx"}, removed,
        )
        self.assertIn('CMD ["node", "server.js"]', runner)
        self.assertNotRegex(runner.split(removal.group(0), 1)[1], r"(?m)^\s*(RUN|CMD|ENTRYPOINT)\b.*\bnp[mx]\b")


if __name__ == "__main__":
    unittest.main()
