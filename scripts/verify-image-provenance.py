#!/usr/bin/env python3
"""Bind this release's SPDX and signed provenance to every image before deployment.

Cryptography is performed by the checksum-pinned GitHub CLI, never by accepting
caller-supplied "verified" JSON. Its certificate fields establish identity; its
signed statement must additionally describe exactly one expected image and the
expected predicate. No Azure writes, model calls, fallback or skip mode exists.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path

from _image_refs import SERVICES, ImageInputError, parse_expected_images

GH_VERSION = "2.100.0"
TRIVY_VERSION = "0.71.2"
PROJECT = "ai4ia"
REF = "refs/heads/main"
WORKFLOW = ".github/workflows/deploy.yml"
ISSUER = "https://token.actions.githubusercontent.com"
PREDICATES = {
    "provenance": "https://slsa.dev/provenance/v1",
    "sbom": "https://spdx.dev/Document/v2.3",
}
MAX_SBOM_BYTES = 16 * 1024 * 1024
MAX_BUNDLE_BYTES = 24 * 1024 * 1024
MAX_VERIFY_BYTES = 64 * 1024 * 1024
MAX_METADATA_BYTES = 64 * 1024
VERIFY_TIMEOUT = 120
HEX256 = re.compile(r"[0-9a-f]{64}\Z")
ROOT = Path(__file__).resolve().parents[1]


class ProvenanceError(ValueError):
    """A fixed reason with optional caller-sanitized diagnostic fields."""

    def __init__(self, message: str, *, diagnostic: dict[str, str | None] | None = None):
        super().__init__(message)
        self.diagnostic = diagnostic


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise ProvenanceError(reason)


def strict_json(data: bytes) -> object:
    def unique(pairs: list[tuple[str, object]]) -> dict:
        result: dict = {}
        for key, value in pairs:
            require(key not in result, "duplicate JSON field")
            result[key] = value
        return result

    def constant(_value: str) -> None:
        raise ProvenanceError("non-JSON constant")

    try:
        value = json.loads(data, object_pairs_hook=unique, parse_constant=constant)
    except (ValueError, RecursionError) as exc:
        raise ProvenanceError("invalid JSON evidence") from exc
    pending = [(value, 0)]
    nodes = 0
    while pending:
        node, depth = pending.pop()
        nodes += 1
        require(depth <= 48 and nodes <= 1_000_000, "JSON structure exceeds bounds")
        if isinstance(node, dict):
            pending.extend((child, depth + 1) for child in node.values())
        elif isinstance(node, list):
            pending.extend((child, depth + 1) for child in node)
        elif isinstance(node, float):
            require(math.isfinite(node), "non-finite JSON number")
    return value


def read_bytes(path: Path, limit: int) -> bytes:
    require(path.is_file() and not path.is_symlink(), "missing or non-regular evidence file")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    require(0 < len(data) <= limit, "evidence file exceeds bounds or is empty")
    return data


def read_object(path: Path, limit: int) -> dict:
    value = strict_json(read_bytes(path, limit))
    require(isinstance(value, dict), "JSON object required")
    return value


def encode(value: object) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def write_new(path: Path, data: bytes) -> None:
    with path.open("xb") as stream:
        stream.write(data)


def identity(env: Mapping[str, str]) -> dict[str, str]:
    repository = env.get("GITHUB_REPOSITORY", "")
    sha = env.get("GITHUB_SHA", "")
    run = env.get("GITHUB_RUN_ID", "")
    attempt = env.get("GITHUB_RUN_ATTEMPT", "")
    event = env.get("GITHUB_EVENT_NAME", "")
    require(
        bool(re.fullmatch(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9_.-]{1,100}", repository))
        and bool(re.fullmatch(r"[0-9a-f]{40}", sha))
        and bool(re.fullmatch(r"[1-9][0-9]{0,19}", run))
        and bool(re.fullmatch(r"[1-9][0-9]{0,5}", attempt)),
        "invalid GitHub release identity",
    )
    workflow_ref = f"{repository}/{WORKFLOW}@{REF}"
    require(
        env.get("GITHUB_SERVER_URL") == "https://github.com"
        and env.get("GITHUB_REF") == REF
        and env.get("GITHUB_WORKFLOW_REF") == workflow_ref
        and env.get("GITHUB_WORKFLOW_SHA") == sha
        and event in {"push", "workflow_dispatch"},
        "only the current main deployment workflow may attest release images",
    )
    return {
        "repository": repository,
        "sourceCommit": sha,
        "sourceRef": REF,
        "workflowIdentity": f"https://github.com/{workflow_ref}",
        "runInvocation": f"https://github.com/{repository}/actions/runs/{run}/attempts/{attempt}",
        "event": event,
    }


def release_images(
    values: Sequence[str], environment: str, *,
    private_api: bool = False, private_api_web: bool = False,
) -> dict[str, str]:
    try:
        images = parse_expected_images(values)
    except ImageInputError as exc:
        raise ProvenanceError("invalid image arguments") from exc
    require(not (private_api and private_api_web), "private image scopes are mutually exclusive")
    expected_services = (
        {"api"} if private_api else {"api", "web"} if private_api_web else set(SERVICES)
    )
    require(
        len(values) == len(expected_services)
        and set(images) == expected_services
        and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,60}", environment)),
        "exactly one image per admitted release service and a valid environment are required",
    )
    registries = set()
    for service, reference in images.items():
        require(f"{service}={reference}" in values, "image arguments must not be normalized")
        name, separator, digest = reference.partition("@sha256:")
        registry, slash, repository = name.partition("/")
        labels = registry.split(".")
        require(
            bool(separator) and bool(HEX256.fullmatch(digest)) and bool(slash)
            and len(labels) == 3 and labels[1:] == ["azurecr", "io"]
            and bool(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,61}[a-z0-9]", labels[0]))
            and repository == f"{PROJECT}/{service}-{environment.lower()}",
            "expected an exact ACR service repository and SHA-256 digest",
        )
        registries.add(registry)
    require(len(registries) == 1, "release images must share the discovered registry")
    return images


def subjects(args: argparse.Namespace, env: Mapping[str, str]) -> dict:
    private_api = getattr(args, "private_api", False)
    private_api_web = getattr(args, "private_api_web", False)
    require(not (private_api and private_api_web), "private image scopes are mutually exclusive")
    if private_api_web:
        source = env.get("AI4IA_RELEASE_SOURCE_SHA", "")
        require(
            env.get("AI4IA_RELEASE_KIND") == "private-pair"
            and env.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
            and env.get("AI4IA_API_NETWORK_PHASE") == "private"
            and env.get("AI4IA_API_WEB_IMAGE_PRODUCER_ENABLED") == "true"
            and env.get("AI4IA_RELEASE_PROVISION") == "false"
            and bool(re.fullmatch(r"[0-9a-f]{40}", source))
            and source == env.get("GITHUB_SHA"),
            "API/web image production requires its exact-source private-pair operation",
        )
    elif private_api:
        kind = env.get("AI4IA_RELEASE_KIND")
        candidate_image = (
            kind == "image"
            and env.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
            and env.get("AI4IA_API_NETWORK_PHASE") == "candidate"
        )
        private_image = (
            kind == "private-image"
            and env.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
            and env.get("AI4IA_API_NETWORK_PHASE") == "private"
            and env.get("AI4IA_API_IMAGE_PRODUCER_ENABLED") == "true"
            and env.get("AI4IA_RELEASE_PROVISION") == "false"
            and bool(re.fullmatch(r"[0-9a-f]{40}", env.get("AI4IA_RELEASE_SOURCE_SHA", "")))
            and env.get("AI4IA_RELEASE_SOURCE_SHA") == env.get("GITHUB_SHA")
        )
        require(candidate_image or private_image,
                "API-only image preparation requires its exact candidate or private-image operation")
    result = {
        "schemaVersion": 1,
        "identity": identity(env),
        "images": release_images(
            args.expect_image, env.get("AZURE_ENV_NAME", ""),
            private_api=private_api, private_api_web=private_api_web,
        ),
    }
    if private_api:
        result["privateApiImage"] = True
    if private_api_web:
        result["privateApiWebImages"] = True
    return result


def bound_subjects(args: argparse.Namespace, env: Mapping[str, str]) -> dict:
    expected = subjects(args, env)
    require(
        encode(read_object(args.evidence_dir / "subjects.json", MAX_METADATA_BYTES)) == encode(expected),
        "release identity or original image outputs changed",
    )
    return expected


def validate_sbom(document: dict, image: str) -> None:
    require(
        document.get("spdxVersion") == "SPDX-2.3"
        and document.get("SPDXID") == "SPDXRef-DOCUMENT"
        and document.get("dataLicense") == "CC0-1.0"
        and document.get("name") == image,
        "SPDX document must describe the exact image",
    )
    creation = document.get("creationInfo")
    require(
        isinstance(creation, dict)
        and isinstance(creation.get("creators"), list)
        and f"Tool: trivy-{TRIVY_VERSION}" in creation["creators"],
        "SPDX must identify the pinned scanner",
    )
    packages = document.get("packages")
    relationships = document.get("relationships")
    require(
        isinstance(packages, list) and 2 <= len(packages) <= 50_000
        and isinstance(relationships, list) and 1 <= len(relationships) <= 100_000,
        "SPDX package inventory or relationships are missing",
    )
    by_id: dict[str, dict] = {}
    for package in packages:
        require(
            isinstance(package, dict) and isinstance(package.get("SPDXID"), str)
            and isinstance(package.get("name"), str) and bool(package["name"]),
            "invalid SPDX package",
        )
        key = package["SPDXID"]
        require(key.startswith("SPDXRef-") and key not in by_id, "invalid or duplicate SPDX package ID")
        by_id[key] = package
    roots = [key for key, package in by_id.items()
             if package["name"] == image and package.get("primaryPackagePurpose") == "CONTAINER"]
    require(len(roots) == 1, "SPDX must identify one image root")
    children: dict[str, set[str]] = {}
    described = []
    for relation in relationships:
        require(
            isinstance(relation, dict)
            and all(isinstance(relation.get(key), str) for key in (
                "spdxElementId", "relatedSpdxElement", "relationshipType"
            )),
            "invalid SPDX relationship",
        )
        source, target = relation["spdxElementId"], relation["relatedSpdxElement"]
        if source == "SPDXRef-DOCUMENT" and relation["relationshipType"] == "DESCRIBES":
            described.append(target)
        if relation["relationshipType"] in {"CONTAINS", "DEPENDS_ON"}:
            children.setdefault(source, set()).add(target)
    require(described == roots, "SPDX document must describe only its image root")
    pending, reachable = [roots[0]], set()
    while pending:
        key = pending.pop()
        if key not in reachable:
            reachable.add(key)
            pending.extend(children.get(key, ()))
    require(
        any(package.get("primaryPackagePurpose") == "LIBRARY"
            and isinstance(package.get("versionInfo"), str) and package["versionInfo"]
            for key, package in by_id.items() if key in reachable),
        "SPDX has no reachable versioned dependency",
    )


def sboms(directory: Path, images: dict[str, str]) -> dict[str, dict]:
    result = {}
    for service, image in images.items():
        document = read_object(directory / f"{service}.spdx.json", MAX_SBOM_BYTES)
        validate_sbom(document, image)
        result[service] = document
    return result


def run_bounded(
    command: list[str], *, limit: int, timeout: float,
    diagnostic: Callable[[str, bytes | None], dict[str, str | None]] | None = None,
) -> bytes:
    """Bound streams; stderr remains discarded unless a caller supplies sanitization."""
    data = bytearray()
    errors: list[OSError] = []
    error_data = bytearray()
    error_overflow = False
    error_reads: list[OSError | ValueError] = []
    with subprocess.Popen(command, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE if diagnostic else subprocess.DEVNULL) as process:
        assert process.stdout is not None

        def drain() -> None:
            try:
                while len(data) <= limit:
                    chunk = process.stdout.read(min(65536, limit + 1 - len(data)))
                    if not chunk:
                        return
                    data.extend(chunk)
                process.kill()
            except OSError as exc:
                errors.append(exc)

        reader = threading.Thread(target=drain, daemon=True)
        reader.start()

        def drain_error() -> None:
            nonlocal error_overflow
            assert process.stderr is not None
            try:
                while chunk := process.stderr.read(4096):
                    remaining = 16384 - len(error_data)
                    error_data.extend(chunk[:remaining])
                    error_overflow = error_overflow or len(chunk) > remaining
            except (OSError, ValueError) as exc:
                error_reads.append(exc)

        error_reader = threading.Thread(target=drain_error, daemon=True) if diagnostic else None
        if error_reader is not None:
            error_reader.start()

        def failure(message: str, kind: str) -> ProvenanceError:
            raw = (bytes(error_data) if error_reader is not None and not error_reader.is_alive()
                   and not error_overflow and not error_reads else None)
            safe = diagnostic(kind, raw) if diagnostic else None
            error_data.clear()
            return ProvenanceError(message, diagnostic=safe)

        try:
            code = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            process.kill()
            process.wait()
            reader.join(timeout=5)
            if error_reader is not None:
                error_reader.join(timeout=5)
            raise failure("attestation verifier timed out", "timeout") from exc
        reader.join(timeout=5)
        if error_reader is not None:
            error_reader.join(timeout=5)
        if len(data) > limit:
            raise failure("attestation verifier output exceeds bounds", "stdout_limit")
        if reader.is_alive() or errors or error_reader is not None and (error_reader.is_alive() or error_reads):
            raise failure("attestation verifier output unavailable", "stream_unavailable")
        if code != 0:
            raise failure("attestation verifier failed; no image is authorized", "command_failed")
    return bytes(data)


def verify_command(executable: str, image: str, bundle: Path | None, kind: str, expected: dict) -> list[str]:
    return [
        executable, "attestation", "verify", f"oci://{image}",
        *(["--bundle", str(bundle)] if bundle is not None else ["--bundle-from-oci"]), "--repo", expected["repository"],
        "--cert-identity", expected["workflowIdentity"],
        "--cert-oidc-issuer", ISSUER, "--deny-self-hosted-runners",
        "--source-ref", REF, "--source-digest", expected["sourceCommit"],
        "--signer-digest", expected["sourceCommit"],
        "--predicate-type", PREDICATES[kind], "--hostname", "github.com", "--format", "json",
    ]


def validate_verification(value: object, image: str, kind: str, expected: dict, sbom: dict) -> None:
    require(isinstance(value, list) and len(value) == 1, "exactly one verified attestation is required")
    entry = value[0]
    require(isinstance(entry, dict), "invalid attestation verification entry")
    result = entry.get("verificationResult")
    require(isinstance(result, dict), "missing cryptographic verification result")
    signature = result.get("signature")
    require(isinstance(signature, dict), "missing verified signature")
    certificate = signature.get("certificate")
    require(isinstance(certificate, dict), "missing verified certificate")
    require(certificate.get("subjectAlternativeName") == expected["workflowIdentity"],
            "wrong verified workflow identity")
    # gh 2.100.0's sigstore-go v1.3.0 Summary embeds Extensions, so its verified
    # claims serialize directly on certificate, not in a nested extensions map.
    claims = {
        "issuer": ISSUER,
        "sourceRepositoryURI": f"https://github.com/{expected['repository']}",
        "sourceRepositoryDigest": expected["sourceCommit"],
        "sourceRepositoryRef": REF,
        "buildSignerURI": expected["workflowIdentity"],
        "buildSignerDigest": expected["sourceCommit"],
        "buildConfigURI": expected["workflowIdentity"],
        "buildConfigDigest": expected["sourceCommit"],
        "runnerEnvironment": "github-hosted",
        "runInvocationURI": expected["runInvocation"],
        "buildTrigger": expected["event"],
    }
    require(all(certificate.get(key) == value for key, value in claims.items()),
            "verified certificate does not belong to this release")
    timestamps = result.get("verifiedTimestamps")
    require(isinstance(timestamps, list) and 1 <= len(timestamps) <= 16,
            "missing verified signing timestamp")
    for timestamp in timestamps:
        require(isinstance(timestamp, dict) and isinstance(timestamp.get("timestamp"), str),
                "invalid verified signing timestamp")
        try:
            parsed = datetime.fromisoformat(timestamp["timestamp"].replace("Z", "+00:00"))
        except ValueError as exc:
            raise ProvenanceError("invalid verified signing timestamp") from exc
        require(parsed.tzinfo is not None, "verified signing timestamp must have an offset")
    statement = result.get("statement")
    require(isinstance(statement, dict), "missing verified statement")
    name, digest = image.split("@sha256:")
    require(
        statement.get("_type") == "https://in-toto.io/Statement/v1"
        and statement.get("subject") == [{"name": name, "digest": {"sha256": digest}}]
        and statement.get("predicateType") == PREDICATES[kind],
        "wrong attestation subject or predicate type",
    )
    predicate = statement.get("predicate")
    require(isinstance(predicate, dict), "missing attestation predicate")
    if kind == "sbom":
        require(predicate == sbom, "signed SPDX differs from the generated image SBOM")
        return
    definition, details = predicate.get("buildDefinition"), predicate.get("runDetails")
    require(isinstance(definition, dict) and isinstance(details, dict),
            "incomplete SLSA provenance")
    require(
        definition.get("buildType") == "https://actions.github.io/buildtypes/workflow/v1"
        and definition.get("externalParameters") == {"workflow": {
            "ref": REF, "repository": f"https://github.com/{expected['repository']}", "path": WORKFLOW,
        }}
        and definition.get("resolvedDependencies") == [{
            "uri": f"git+https://github.com/{expected['repository']}@{REF}",
            "digest": {"gitCommit": expected["sourceCommit"]},
        }]
        and details.get("builder") == {"id": expected["workflowIdentity"]}
        and details.get("metadata") == {"invocationId": expected["runInvocation"]},
        "SLSA provenance does not describe this workflow, commit and run",
    )


def evidence_names(services: Sequence[str] = SERVICES) -> list[str]:
    return ["subjects.json", *[
        name for service in services for name in (
            f"{service}.spdx.json",
            *[f"{service}.{kind}.{suffix}.json" for kind in PREDICATES for suffix in ("sigstore", "verification")],
        )
    ]]


def file_hashes(directory: Path, services: Sequence[str] = SERVICES) -> dict[str, str]:
    return {name: hashlib.sha256(read_bytes(directory / name, MAX_VERIFY_BYTES)).hexdigest()
            for name in evidence_names(services)}


def unchanged_api_image_inputs(source: str, current: str) -> list[str] | None:
    if source == current:
        return None
    require(re.fullmatch(r"[0-9a-f]{40}", source) is not None and re.fullmatch(r"[0-9a-f]{40}", current) is not None,
            "invalid image source commits")

    def git(*args: str, limit: int = 4096) -> bytes:
        return run_bounded(["git", "--no-pager", "-C", str(ROOT), *args], limit=limit, timeout=30)

    require(git("rev-parse", "HEAD").decode("ascii").strip() == current, "image reuse checkout differs from main")
    git("cat-file", "-e", source + "^{commit}")
    git("merge-base", "--is-ancestor", source, current)
    git("diff", "--quiet", "HEAD", "--")
    raw = git("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-only", "-z",
              source, current, "--", limit=32768)
    require(not raw or raw.endswith(b"\0"), "image input diff is incomplete")
    try:
        paths = [] if not raw else [value.decode("utf-8") for value in raw[:-1].split(b"\0")]
    except UnicodeError as exc:
        raise ProvenanceError("image input path encoding is unknown") from exc
    require(len(paths) <= 256 and len(paths) == len(set(paths))
            and all(path and len(path) <= 256 and not path.startswith("/") and "\\" not in path and ".." not in path.split("/")
                    and all(32 <= ord(char) < 127 for char in path) for path in paths),
            "image input diff exceeds its scope or bounds")
    protected = {".github/workflows/deploy.yml", ".github/workflows/docker-build.yml",
                 ".github/workflows/deploy.yaml", ".github/workflows/docker-build.yaml",
                 ".gitattributes", ".gitmodules", "azure.yaml"}
    lock_names = {"package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "bun.lockb",
                  "go.sum", "packages.lock.json"}
    for path in paths:
        lowered = path.casefold()
        name = lowered.rsplit("/", 1)[-1]
        require(not (lowered == "app/api" or lowered.startswith("app/api/") or lowered in protected
                     or name.startswith("dockerfile") or name.endswith(".dockerfile")
                     or name == ".dockerignore" or name.endswith(".lock") or name in lock_names),
                "image inputs changed; rebuild and a fresh candidate are required")
    return sorted(paths)


def consume_private_api(receipt: dict, env: Mapping[str, str]) -> dict:
    """Verify published evidence against an explicitly reviewed producer receipt."""
    current = identity(env)
    require(env.get("AI4IA_RELEASE_KIND") in ("preview", "deploy")
            and env.get("GITHUB_EVENT_NAME") == "workflow_dispatch",
            "cross-run API consumption requires an explicit private preview/deploy")
    require(set(receipt) == {"schemaVersion", "operation", "repository", "sourceCommit",
                            "runId", "runAttempt", "image", "sbomCanonicalSha256"}
            and type(receipt["schemaVersion"]) is int and receipt["schemaVersion"] == 1
            and receipt["operation"] == "private-api-image"
            and receipt["repository"] == current["repository"]
            and isinstance(receipt["sourceCommit"], str) and re.fullmatch(r"[0-9a-f]{40}", receipt["sourceCommit"]) is not None
            and isinstance(receipt["runId"], str) and re.fullmatch(r"[1-9][0-9]{0,19}", receipt["runId"]) is not None
            and receipt["runId"] != env["GITHUB_RUN_ID"]
            and isinstance(receipt["runAttempt"], str) and re.fullmatch(r"[1-9][0-9]{0,5}", receipt["runAttempt"]) is not None
            and isinstance(receipt["sbomCanonicalSha256"], str) and HEX256.fullmatch(receipt["sbomCanonicalSha256"]) is not None,
            "invalid or changed API image producer receipt")
    changed_paths = unchanged_api_image_inputs(receipt["sourceCommit"], current["sourceCommit"])
    image = release_images([f"api={receipt['image']}"], env.get("AZURE_ENV_NAME", ""), private_api=True)["api"]
    statements = _published_statements(image, receipt["sbomCanonicalSha256"], receipt, current, env)
    result = {"receipt": receipt, "statements": statements}
    if changed_paths is not None:
        result.update(imageReuse="ancestor, no image inputs changed", changedPaths=changed_paths)
    return result


def private_pair_images(receipt: dict, env: Mapping[str, str]) -> dict[str, str]:
    """Validate the exact producer shape before selecting a registry for login."""
    current = identity(env)
    require(env.get("AI4IA_RELEASE_OPERATION") in ("web-preview", "web-rollout")
            and current["event"] == "workflow_dispatch"
            and env.get("AI4IA_API_NETWORK_PHASE") == "private"
            and env.get("AI4IA_WEB_RELEASE_ENABLED") == "true"
            and env.get("AI4IA_RELEASE_PROVISION") == "false"
            and env.get("AI4IA_RELEASE_SOURCE_SHA") == current["sourceCommit"],
            "pair consumption requires an exact-source web preview/rollout")
    require(isinstance(receipt, dict)
            and set(receipt) == {"schemaVersion", "operation", "repository", "sourceCommit",
                                 "runId", "runAttempt", "images", "sbomCanonicalSha256"}
            and type(receipt["schemaVersion"]) is int and receipt["schemaVersion"] == 1
            and receipt["operation"] == "private-api-web-images"
            and receipt["repository"] == current["repository"]
            and receipt["sourceCommit"] == current["sourceCommit"]
            and isinstance(receipt["runId"], str) and re.fullmatch(r"[1-9][0-9]{0,19}", receipt["runId"]) is not None
            and receipt["runId"] != env["GITHUB_RUN_ID"]
            and isinstance(receipt["runAttempt"], str) and re.fullmatch(r"[1-9][0-9]{0,5}", receipt["runAttempt"]) is not None,
            "invalid or changed pair producer receipt")
    images, fingerprints = receipt["images"], receipt["sbomCanonicalSha256"]
    require(isinstance(images, dict) and isinstance(fingerprints, dict)
            and set(images) == set(fingerprints) == {"web", "api"}
            and all(isinstance(v, str) and HEX256.fullmatch(v) for v in fingerprints.values())
            and all(isinstance(v, str) for v in images.values()),
            "invalid pair image inventory")
    return release_images([f"{k}={v}" for k, v in images.items()], env.get("AZURE_ENV_NAME", ""),
                          private_api_web=True)


def consume_private_pair(receipt: dict, env: Mapping[str, str]) -> dict:
    images = private_pair_images(receipt, env)
    current = identity(env)
    statements = {
        service: _published_statements(images[service], receipt["sbomCanonicalSha256"][service],
                                       receipt, current, env)
        for service in ("web", "api")
    }
    return {"receipt": receipt, "statements": statements}


def _published_statements(image: str, fingerprint: str, receipt: dict, current: dict,
                          env: Mapping[str, str]) -> dict[str, str]:
    expected = {
        **current, "sourceCommit": receipt["sourceCommit"], "event": "workflow_dispatch",
        "runInvocation": f"https://github.com/{current['repository']}/actions/runs/"
                         f"{receipt['runId']}/attempts/{receipt['runAttempt']}",
    }
    require(bool(env.get("GH_TOKEN")), "authenticated attestation verification is required")
    executable = shutil.which("gh")
    if executable is None:
        raise ProvenanceError("pinned GitHub CLI is unavailable")
    version = run_bounded([executable, "--version"], limit=4096, timeout=10)
    require(version.startswith(f"gh version {GH_VERSION} ".encode()), "unexpected GitHub CLI version")
    selected = {}
    for kind in PREDICATES:
        raw = run_bounded(verify_command(executable, image, None, kind, expected),
                          limit=MAX_VERIFY_BYTES, timeout=VERIFY_TIMEOUT)
        rows = strict_json(raw)
        if not isinstance(rows, list) or not 0 < len(rows) <= 32:
            raise ProvenanceError("published proof inventory is unavailable")
        matches = []
        for row in rows:
            require(isinstance(row, dict) and isinstance(row.get("verificationResult"), dict),
                    "invalid published verification result")
            signature = row["verificationResult"].get("signature")
            require(isinstance(signature, dict) and isinstance(signature.get("certificate"), dict),
                    "missing published verified certificate")
            if signature["certificate"].get("runInvocationURI") == expected["runInvocation"]:
                matches.append(row)
        require(len(matches) == 1, "exact producer attestation is missing or ambiguous")
        selected[kind] = matches
    sbom = selected["sbom"][0]["verificationResult"].get("statement", {}).get("predicate")
    require(isinstance(sbom, dict), "published SPDX is missing")
    validate_sbom(sbom, image)
    # This expected fingerprint is emitted from the producer's generated file
    # AFTER its existing local-file/signature parity check. Never infer it from
    # the consumer response, or the inventory comparison would be tautological.
    require(hashlib.sha256(encode(sbom)).hexdigest() == fingerprint,
            "published SPDX differs from the reviewed producer inventory")
    for kind, value in selected.items():
        validate_verification(value, image, kind, expected, sbom)
    return {
        kind: hashlib.sha256(encode(value[0]["verificationResult"]["statement"])).hexdigest()
        for kind, value in selected.items()
    }


def github_output(env: Mapping[str, str], values: dict[str, str]) -> None:
    require(bool(env.get("GITHUB_OUTPUT")), "missing GitHub step output file")
    with Path(env["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        stream.write("".join(f"{key}={value}\n" for key, value in values.items()))


def execute(args: argparse.Namespace, env: Mapping[str, str]) -> None:
    directory = args.evidence_dir
    if args.command == "prepare":
        manifest = subjects(args, env)
        directory.mkdir()
        write_new(directory / "subjects.json", encode(manifest))
        outputs = {}
        for service, image in manifest["images"].items():
            name, digest = image.split("@")
            outputs[f"{service}_name"] = name
            outputs[f"{service}_digest"] = digest
        github_output(env, outputs)
        return
    manifest = bound_subjects(args, env)
    private_api = manifest.get("privateApiImage") is True
    private_api_web = manifest.get("privateApiWebImages") is True
    require(not (private_api and private_api_web), "private image scopes are mutually exclusive")
    services = ("api",) if private_api else ("web", "api") if private_api_web else SERVICES
    if args.command == "authorize":
        data = read_bytes(directory / "verified-images.json", MAX_METADATA_BYTES)
        require(bool(HEX256.fullmatch(args.proof_sha256 or ""))
                and hashlib.sha256(data).hexdigest() == args.proof_sha256,
                "missing or changed verification proof")
        require(strict_json(data) == {**manifest, "status": "verified", "files": file_hashes(directory, services)},
                "image outputs or retained evidence changed after verification")
        return
    documents = sboms(directory, manifest["images"])
    if args.command == "sboms":
        return
    require(bool(env.get("GH_TOKEN")), "authenticated attestation verification is required")
    executable = shutil.which("gh")
    require(executable is not None, "pinned GitHub CLI is unavailable")
    version = run_bounded([executable, "--version"], limit=4096, timeout=10)
    require(version.startswith(f"gh version {GH_VERSION} ".encode()), "unexpected GitHub CLI version")
    for service in services:
        for kind in PREDICATES:
            bundle_source = env.get(f"{service.upper()}_{kind.upper()}_BUNDLE", "")
            require(bool(bundle_source), "missing current-run attestation bundle")
            source = Path(bundle_source)
            runner_temp = Path(env["RUNNER_TEMP"]).resolve()
            require(source.is_absolute() and source.resolve().is_relative_to(runner_temp),
                    "attestation bundle is not a current runner artifact")
            data = read_bytes(source, MAX_BUNDLE_BYTES)
            require(isinstance(strict_json(data), dict), "invalid attestation bundle")
            bundle = directory / f"{service}.{kind}.sigstore.json"
            write_new(bundle, data)
            try:
                output = run_bounded(
                    verify_command(executable, manifest["images"][service], bundle, kind, manifest["identity"]),
                    limit=MAX_VERIFY_BYTES, timeout=VERIFY_TIMEOUT,
                )
                validate_verification(strict_json(output), manifest["images"][service], kind,
                                      manifest["identity"], documents[service])
            except ProvenanceError as exc:
                raise ProvenanceError(f"{service}/{kind}: {exc}") from exc
            write_new(directory / f"{service}.{kind}.verification.json", output)
    proof = encode({**manifest, "status": "verified", "files": file_hashes(directory, services)})
    require(len(proof) <= MAX_METADATA_BYTES, "verification proof exceeds bounds")
    write_new(directory / "verified-images.json", proof)
    if private_api:
        receipt = {
            "schemaVersion": 1, "operation": "private-api-image",
            "repository": manifest["identity"]["repository"],
            "sourceCommit": manifest["identity"]["sourceCommit"],
            "runId": env["GITHUB_RUN_ID"], "runAttempt": env["GITHUB_RUN_ATTEMPT"],
            "image": manifest["images"]["api"],
            "sbomCanonicalSha256": hashlib.sha256(encode(documents["api"])).hexdigest(),
        }
        write_new(directory / "private-api-image.json", encode(receipt))
        github_output(env, {"private_api_receipt": encode(receipt).decode().strip()})
    elif private_api_web:
        receipt = {
            "schemaVersion": 1, "operation": "private-api-web-images",
            "repository": manifest["identity"]["repository"],
            "sourceCommit": manifest["identity"]["sourceCommit"],
            "runId": env["GITHUB_RUN_ID"], "runAttempt": env["GITHUB_RUN_ATTEMPT"],
            "images": manifest["images"],
            "sbomCanonicalSha256": {
                service: hashlib.sha256(encode(documents[service])).hexdigest()
                for service in services
            },
        }
        write_new(directory / "private-api-web-images.json", encode(receipt))
        github_output(env, {"private_api_web_receipt": encode(receipt).decode().strip()})
    require(bool(env.get("GITHUB_STEP_SUMMARY")), "missing GitHub step summary file")
    with Path(env["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
        stream.write(
            "\n### Verified production image proofs\n\n"
            f"Source: `{manifest['identity']['sourceCommit']}`. "
            f"Signing run: {manifest['identity']['runInvocation']}.\n\n"
            "| Service | Exact image | Verified predicates |\n| --- | --- | --- |\n"
            + "".join(f"| {service} | `{image}` | SLSA v1 + SPDX 2.3 |\n"
                      for service, image in manifest["images"].items())
            + "\nThe deployment step rechecks the proof hash and original image outputs before dispatch.\n"
        )
    github_output(env, {"proof_sha256": hashlib.sha256(proof).hexdigest()})
    print("Verified current-run provenance and SPDX for every release image.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "sboms", "verify", "authorize"))
    parser.add_argument("--expect-image", action="append", required=True)
    parser.add_argument("--evidence-dir", type=Path, required=True)
    parser.add_argument("--proof-sha256")
    parser.add_argument("--private-api", action="store_true")
    parser.add_argument("--private-api-web", action="store_true")
    args = parser.parse_args()
    try:
        execute(args, os.environ)
    except ProvenanceError as exc:
        print(f"::error::Production image provenance: {exc}", file=sys.stderr)
        return 1
    except (OSError, KeyError):
        # Do not retain tool stderr, arbitrary paths or environment contents.
        print("::error::Production image provenance: required evidence or tool is unavailable", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
