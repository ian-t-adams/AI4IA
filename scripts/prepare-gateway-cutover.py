"""Construct offline C1/C2/C3 request bodies; never read Azure or apply a request."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import uuid4

API_VERSION = "2025-01-01"
C3_BLOCKER = (
    "C3 requires the exact offline-classified manifest and its non-activation sidecar"
)
C3_CLASSIFIED_MANIFESTS = {
    "94c2edf581b40a2677f3f90fad76eb2fc957478e5969c5007132d35040e72cb5":
        "nonconfidential-operational",
}
C3_SIDECAR_SHA256 = "f73a55378dbe418e92ca4ea3d0bc8e30ef6ae09778f3aebddc3525e5b571ecc4"
# regenerate-c3-shared-proxy.py output for the pinned originals (the R-pin). Admitted
# only by stage R: R0 (repin-create-pending-api) creates the pending canary from them,
# and R1 (repin-qualify-api) admits them only together with an admitted c2 readiness
# artifact; C3/C4 never accept these digests and R never accepts the originals.
# None until the final shared placement is pinned in c2_shared_readiness.PLACEMENT
# and the regeneration is re-run for that host; R refuses while either is unset.
C3_DERIVED_SHARED_MANIFEST_SHA256: str | None = None
C3_DERIVED_SHARED_SIDECAR_SHA256: str | None = None
C3_DEDICATED_BASE_URL = (
    "https://ca-ai4ia-prod-s7p.calmglacier-4f900afa.eastus2.azurecontainerapps.io"
    "/ai4ia-prod/v1"
)
# The shared base URL is not repeated here: shared_base_url() reads the single
# reviewed PLACEMENT pin in scripts/c2_shared_readiness.py (unset until c2 creates
# the dedicated internal environment; every reader refuses placement-not-pinned).
# sha256 of c2's private ai4ia-c2-shared-host-readiness/v1 artifact. None until a
# reviewed pin commit lands; a stale artifact needs a new collection run and pin.
C3_SHARED_READINESS_SHA256: str | None = None
# The reviewed API image (registry/repository@sha256:digest) staged and recognized
# by R. Legacy requires verified production provenance; thin uses the separately
# pinned canary receipt, not production provenance. Unset until reviewed.
REPIN_API_IMAGE: str | None = None
C3_QUALIFIED_LOADER_SHA256 = "cba0478a09c1aa5546878ad681e13fa82fc985f2"
# A reviewed source change, not a workflow input, selects the canary consumer.
# Thin remains unavailable until its exact issued binding and chat target are pinned.
REPIN_CONSUMER_MODE = "legacy"
REPIN_THIN_MANIFEST_SHA256: str | None = None
REPIN_THIN_MANIFEST_SIZE: int | None = None
REPIN_THIN_SMOKE_NAME: str | None = None
REPIN_THIN_IMAGE_SOURCE_SHA: str | None = None
REPIN_THIN_IMAGE_RECEIPT_SHA256: str | None = None
C3_MANIFEST_SECRET = "shared-gateway-activation-manifest"
C3_SELECTOR = "AI4IA_SHARED_GATEWAY_ENABLED"
C3_DEPLOYMENTS = "AI4IA_SHARED_GATEWAY_DEPLOYMENTS"
C3_MANIFEST = "AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST"
C3_SCOPES = "AI4IA_SHARED_GATEWAY_SCOPES"
C3_CONSUMER_MODE = "AI4IA_SHARED_GATEWAY_CONSUMER_MODE"
RECOVERY_CANDIDATE = "AI4IA_PRIVATE_RECOVERY_CANDIDATE"
# Literal R2 env entries passed to the API's own Settings validators; anything
# else is never read by validate_shared_gateway/validate_shared_gateway_catalog.
C3_RUNTIME_FIELDS = {
    "AI4IA_ENV": "env",
    "AI4IA_AUTH_PROVIDER": "auth_provider",
    "AI4IA_CHAT_PILOT_ISOLATION_ENABLED": "chat_pilot_isolation_enabled",
    C3_SELECTOR: "shared_gateway_enabled",
    "AI4IA_SHARED_GATEWAY_CLAUDE_MESSAGES_ENABLED": "shared_gateway_claude_messages_enabled",
    "AI4IA_SHARED_GATEWAY_VIDEO_JOBS_ENABLED": "shared_gateway_video_jobs_enabled",
    C3_MANIFEST: "shared_gateway_activation_manifest",
    C3_DEPLOYMENTS: "shared_gateway_deployments",
    C3_SCOPES: "shared_gateway_scopes",
    C3_CONSUMER_MODE: "shared_gateway_consumer_mode",
    "AZURE_CLIENT_ID": "AZURE_CLIENT_ID",
    "AI4IA_DATA_RESIDENCY": "data_residency",
    "AI4IA_CLAUDE_ENABLED": "claude_enabled",
    "AI4IA_CLAUDE_EXTERNAL_ENABLED": "claude_external_enabled",
    "AI4IA_CLAUDE_GATEWAY_ENABLED": "claude_gateway_enabled",
}
# The container's catalog path cannot be checked against local bytes.
C3_FORBIDDEN_ENV = frozenset({"AI4IA_MODEL_CATALOG_PATH"})
C3_DEPLOYMENT_NAME = r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,62}[A-Za-z0-9])?"
ROOT = Path(__file__).resolve().parents[1]


def validate_revision_rows(
    evidence: object, app_name: str, r0: str, suffix: str, *, now: datetime | None = None,
) -> None:
    if (
        not isinstance(evidence, dict)
        or set(evidence) != {"observedAt", "rows"}
    ):
        raise ValueError("revision input must contain only an observation time and reader rows")
    observed_at = evidence["observedAt"]
    if not isinstance(observed_at, str):
        raise TypeError("revision observation time must be a string")
    try:
        observed = datetime.fromisoformat(observed_at)
    except ValueError as exc:
        raise ValueError("revision observation time is invalid") from exc
    if observed.tzinfo is None or observed.utcoffset() is None:
        raise ValueError("revision observation time must include a timezone offset")
    age_seconds = ((now or datetime.now(UTC)) - observed.astimezone(UTC)).total_seconds()
    if age_seconds < -30 or age_seconds > 120:
        raise ValueError("revision rows must be observed within the last 120 seconds")
    rows = evidence["rows"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= 639:
        raise ValueError("revision rows must match the private revision reader's bounded shape")
    names: list[str] = []
    for row in rows:
        if (
            not isinstance(row, dict)
            or set(row) != {"name", "active", "health", "state"}
            or type(row["active"]) is not bool
            or row["health"] is not None and not isinstance(row["health"], str)
            or row["state"] is not None and not isinstance(row["state"], str)
            or not isinstance(row["name"], str)
            or len(row["name"]) > 64
            or re.fullmatch(re.escape(app_name) + r"--[a-z0-9-]{1,80}", row["name"]) is None
        ):
            raise ValueError("existing revision rows are incomplete or ambiguous")
        names.append(row["name"])
    if len(set(names)) != len(names) or r0 not in names or not any(
        row["name"] == r0 and row["active"] is True for row in rows
    ):
        raise ValueError("existing revision rows are incomplete or ambiguous")
    if app_name + "--" + suffix in names:
        raise ValueError("candidate revision name already exists")


def writable_template_projection(template: dict[str, Any]) -> dict[str, Any]:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from scripts._private_recovery_packets import activation_template_projection

    return activation_template_projection(template)


TEMPLATE_DIFF_KEYS = frozenset({
    "containers", "initContainers", "volumes", "scale", "serviceBinds",
    "terminationGracePeriodSeconds", "name", "image", "imageType", "command", "args",
    "env", "resources", "cpu", "memory", "probes", "volumeMounts", "minReplicas",
    "maxReplicas", "cooldownPeriod", "pollingInterval", "rules", "http", "tcp",
    "azureQueue", "custom", "auth", "type", "initialDelaySeconds", "periodSeconds",
    "timeoutSeconds", "failureThreshold", "successThreshold", "httpGet", "tcpSocket",
    "port", "path", "scheme", "httpHeaders", "host", "volumeName", "mountPath",
    "subPath", "storageType", "storageName", "secrets", "mountOptions", "value",
    "secretRef", "serviceId", "clientType",
})
SCALE_DEFAULTS = {"cooldownPeriod": 300, "pollingInterval": 30}


def canonical_template(value: Any) -> Any:
    """Comparison only: retain list positions, dropping recursively empty dict entries."""
    if isinstance(value, dict):
        children = {key: canonical_template(child) for key, child in value.items()}
        return {key: child for key, child in children.items() if child not in (None, [], {})}
    if isinstance(value, list):
        return [canonical_template(child) for child in value]
    return value


def compare_r0_templates(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    left = writable_template_projection(left)
    right = writable_template_projection(right)
    entries: list[dict[str, Any]] = []
    truncated = False
    compatible_kinds = True
    normalized_fields: set[str] = set()
    absent = object()

    def type_name(value: Any) -> str:
        if value is absent:
            return "absent"
        return {type(None): "null", bool: "bool", int: "int", float: "float",
                str: "str", list: "list", dict: "dict"}[type(value)]

    def record(path: list[str | int], kind: str, a: Any, b: Any) -> None:
        nonlocal truncated, compatible_kinds
        compatible_kinds = compatible_kinds and kind in (
            "absent_vs_empty", "null_vs_empty", "provider_default", "numeric_repr",
        )
        if len(entries) < 32:
            entry: dict[str, Any] = {"path": path, "kind": kind}
            if kind in ("type", "missing_left", "missing_right", "absent_vs_empty",
                        "provider_default", "numeric_repr"):
                entry.update(left_type=type_name(a), right_type=type_name(b))
            entries.append(entry)
        else:
            truncated = True

    def walk(a: Any, b: Any, path: list[str | int]) -> None:
        nonlocal truncated
        default = SCALE_DEFAULTS.get(path[1]) if len(path) == 2 and path[0] == "scale" else None
        if default is not None and (
                ((a is None or a is absent) and type(b) is int and b == default)
                or ((b is None or b is absent) and type(a) is int and a == default)):
            normalized_fields.add(path[1])
            record(path, "provider_default", a, b)
        elif default is not None and (
                (type(a) is int and type(b) is float and b.is_integer() and a == b)
                or (type(b) is int and type(a) is float and a.is_integer() and a == b)):
            normalized_fields.add(path[1])
            record(path, "numeric_repr", a, b)
        elif a is absent:
            record(path, "absent_vs_empty" if canonical_template(b) in (None, [], {})
                   else "missing_left", a, b)
        elif b is absent:
            record(path, "absent_vs_empty" if canonical_template(a) in (None, [], {})
                   else "missing_right", a, b)
        elif (a is None and canonical_template(b) in ([], {})
                or b is None and canonical_template(a) in ([], {})):
            record(path, "null_vs_empty", a, b)
        elif type(a) is not type(b):
            record(path, "type", a, b)
        elif isinstance(a, (dict, list)):
            if len(path) >= 16 and (a or b):
                record(path, "value", a, b)
                truncated = True
            elif isinstance(a, dict):
                for key in sorted(a.keys() | b.keys()):
                    child_path = [*path, key if key in TEMPLATE_DIFF_KEYS else "?"]
                    walk(a.get(key, absent), b.get(key, absent), child_path)
            else:
                if len(a) != len(b):
                    record(path, "length", a, b)
                for index, (aa, bb) in enumerate(zip(a, b, strict=False)):
                    walk(aa, bb, [*path, index])
        elif a != b:
            record(path, "value", a, b)

    walk(left, right, [])
    canonical_equal = canonical_template(left) == canonical_template(right)

    def comparison_form(template: dict[str, Any]) -> dict[str, Any]:
        value = canonical_template(template)
        scale = value.get("scale")
        if isinstance(scale, dict):
            # Only discard pairs already qualified at their exact schema paths.
            for key in normalized_fields:
                scale.pop(key, None)
        return canonical_template(value)

    return {
        "template_equal": left == right,
        "template_equal_canonical": canonical_equal,
        "compatible": compatible_kinds and comparison_form(left) == comparison_form(right),
        "template_diff": {"entries": entries, "truncated": truncated},
    }


STALE_C3_ENV = frozenset({C3_SELECTOR, C3_DEPLOYMENTS, C3_MANIFEST})
STALE_REPIN_ENV = frozenset({C3_DEPLOYMENTS, C3_MANIFEST, C3_SCOPES, RECOVERY_CANDIDATE})
LANE_CANDIDATE = r"(c[234]|repin)-[0-9a-f]{7}-[0-9]{1,8}"


def stale_candidate_name(app_name: str, name: object) -> bool:
    """Only the release lane's own C2/C3/C4/repin candidate names (candidate_suffix form)."""
    return isinstance(name, str) and re.fullmatch(
        re.escape(app_name) + "--" + LANE_CANDIDATE, name) is not None


def acr_image_pattern(service: str) -> re.Pattern[str]:
    """A digest-pinned image in the azd-managed ACR's ai4ia/<service>-<env> repository."""
    return re.compile(
        rf"(?P<registry>[a-z0-9]+\.azurecr\.io)/ai4ia/"
        rf"(?P<repository>{service}-[a-z0-9]+(?:-[a-z0-9]+)*)"
        r"@sha256:[0-9a-f]{64}"
    )


def canary_api_image_pattern() -> re.Pattern[str]:
    return re.compile(
        r"(?P<registry>[a-z0-9]+\.azurecr\.io)/ai4ia/canary/api@sha256:[0-9a-f]{64}"
    )


def stale_template_diff_ok(
    r0_template: dict[str, Any], stale_template: dict[str, Any], stale_name: str,
) -> bool:
    """A stale lane candidate may differ from R0 only in what its own stage changes.

    C2: image. C3: its three env entries. C4: only the deployment allowlist.
    repin: image plus the allowlist, manifest, scopes and recovery-candidate entries.
    Everything else must be compatible under compare_r0_templates.
    """
    left = writable_template_projection(r0_template)
    right = writable_template_projection(stale_template)
    left_containers, right_containers = left.get("containers"), right.get("containers")
    if (not isinstance(left_containers, list) or not isinstance(right_containers, list)
            or len(left_containers) != 1 or len(right_containers) != 1
            or not isinstance(left_containers[0], dict) or not isinstance(right_containers[0], dict)):
        return False
    stage = re.search("--" + LANE_CANDIDATE + "$", stale_name)
    if stage is None:
        return False
    if stage[1] in ("c2", "repin"):
        if "image" not in left_containers[0] or "image" not in right_containers[0]:
            return False
        right_containers[0]["image"] = left_containers[0]["image"]
    if stage[1] != "c2":
        ignored = {"c4": {C3_DEPLOYMENTS}, "repin": STALE_REPIN_ENV}.get(
            stage[1], STALE_C3_ENV)
        if stage[1] == "repin" and REPIN_CONSUMER_MODE == "thin":
            right_env = right_containers[0].get("env")
            if not isinstance(right_env, list) or any(
                not isinstance(item, dict) or not isinstance(item.get("name"), str)
                for item in right_env
            ):
                return False
            marker = [item for item in right_env if item["name"].upper() == C3_CONSUMER_MODE]
            if marker != [{"name": C3_CONSUMER_MODE, "value": "thin"}]:
                return False
            ignored = STALE_REPIN_ENV | {C3_CONSUMER_MODE}
        for container in (left_containers[0], right_containers[0]):
            env = container.get("env")
            if env is None:
                continue
            if not isinstance(env, list) or any(
                    not isinstance(item, dict) or not isinstance(item.get("name"), str)
                    for item in env):
                return False
            container["env"] = [
                item for item in env if item["name"].upper() not in ignored]
    return bool(compare_r0_templates(left, right)["compatible"])


def git_blob_sha1(content: bytes) -> str:
    header = f"blob {len(content)}\0".encode("ascii")
    return hashlib.sha1(header + content).hexdigest()


def load_c3_contract(
    manifest_bytes: bytes, sidecar_bytes: bytes, api_identity_client_id: str,
) -> tuple[str, Any]:
    """Validate the one offline-classified manifest before parsing or embedding it."""
    raw_manifest, manifest, _ = _load_c3_contract(
        manifest_bytes, sidecar_bytes, api_identity_client_id,
    )
    return raw_manifest, manifest


def _load_c3_contract(
    manifest_bytes: bytes, sidecar_bytes: bytes, api_identity_client_id: str,
    *, rpin: bool = False,
) -> tuple[str, Any, ModuleType]:
    """``rpin`` selects the derived shared-host pins; each pin set refuses the other."""
    manifest_digest = hashlib.sha256(manifest_bytes).hexdigest()
    sidecar_digest = hashlib.sha256(sidecar_bytes).hexdigest()
    if rpin:
        expected_base_url = shared_base_url()
        if C3_DERIVED_SHARED_MANIFEST_SHA256 is None or C3_DERIVED_SHARED_SIDECAR_SHA256 is None:
            raise ValueError("R requires the re-derived shared-host pins for the final placement")
        if manifest_digest != C3_DERIVED_SHARED_MANIFEST_SHA256:
            raise ValueError("R manifest does not match the pinned shared-host derivation")
        if sidecar_digest != C3_DERIVED_SHARED_SIDECAR_SHA256:
            raise ValueError("R evidence sidecar digest does not match the pinned derivation")
    else:
        if C3_CLASSIFIED_MANIFESTS.get(manifest_digest) != "nonconfidential-operational":
            raise ValueError("C3 manifest does not match the exact offline classification")
        if sidecar_digest != C3_SIDECAR_SHA256:
            raise ValueError("C3 evidence sidecar digest does not match the pinned handoff")
        expected_base_url = None

    loader_path = ROOT / "app" / "api" / "src" / "ai4ia_api" / "shared_gateway_contract.py"
    loader_bytes = loader_path.read_bytes()
    if git_blob_sha1(loader_bytes) != C3_QUALIFIED_LOADER_SHA256:
        raise ValueError("C3 requires the qualified shared gateway contract loader")

    try:
        raw_manifest = manifest_bytes.decode("utf-8")
        sidecar = json.loads(sidecar_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError("C3 manifest or evidence sidecar JSON is invalid") from exc
    if (
        not isinstance(sidecar, dict)
        or type(sidecar.get("activationReady")) is not bool
        or sidecar["activationReady"] is not False
        or type(sidecar.get("applicationChanged")) is not bool
        or sidecar["applicationChanged"] is not False
        or type(sidecar.get("modelRequests")) is not int
        or sidecar["modelRequests"] != 0
    ):
        raise ValueError("C3 evidence sidecar does not prove the required non-activation state")

    module_name = f"_ai4ia_qualified_gateway_contract_{uuid4().hex}"
    module = ModuleType(module_name)
    sys.modules[module_name] = module
    try:
        exec(compile(loader_bytes, "<qualified-shared-gateway-contract>", "exec"), module.__dict__)  # noqa: S102 - digest-pinned repository source
        manifest = module.load_shared_gateway_manifest(
            raw_manifest,
            api_identity_client_id=api_identity_client_id,
            require_api_identity=True,
            pilot_mode=False,
        )
    except ValueError as exc:
        raise ValueError(
            "C3 manifest is rejected by the qualified shared gateway contract loader"
        ) from exc
    finally:
        del sys.modules[module_name]
    if (
        manifest.contract_version != "2.2.0"
        or manifest.status != "resolved"
        or any(capability.enabled for capability in manifest.capabilities.values())
        or sidecar.get("callerClientId") != manifest.caller_client_id
        or sidecar.get("baseUrl") != manifest.base_url
        or expected_base_url is not None and manifest.base_url != expected_base_url
    ):
        raise ValueError("C3 manifest or sidecar binding is not qualified for offline construction")
    return raw_manifest, manifest, module


def load_c3_deployments(deployments_bytes: bytes, expected_sha256: str) -> str:
    """Return the separately reviewed opt-in list only when its exact bytes match."""
    if re.fullmatch(r"[0-9a-f]{64}", expected_sha256 or "") is None:
        raise ValueError("C3 deployment opt-in digest must be 64 lowercase hex characters")
    if hashlib.sha256(deployments_bytes).hexdigest() != expected_sha256:
        raise ValueError("C3 deployment opt-in bytes do not match the reviewed digest")
    try:
        value = deployments_bytes.decode("ascii")
    except UnicodeDecodeError as exc:
        raise ValueError("C3 deployment opt-in list must be ASCII") from exc
    if (
        len(value) > 4096
        or re.fullmatch(rf"{C3_DEPLOYMENT_NAME}(?:,{C3_DEPLOYMENT_NAME})*", value) is None
    ):
        raise ValueError(
            "C3 deployment opt-in list must be comma-separated deployment names "
            "without whitespace or a trailing newline"
        )
    names = value.split(",")
    if len({name.casefold() for name in names}) != len(names):
        raise ValueError("C3 deployment opt-in list is ambiguous")
    return value


def regenerate_shared_proxy_inputs(
    manifest_bytes: bytes, sidecar_bytes: bytes,
) -> tuple[bytes, bytes]:
    """Offline derivation only; the generated digests are not release admission pins."""
    from urllib.parse import urlsplit

    # Pin both inputs before parsing even the caller identity.
    if (
        C3_CLASSIFIED_MANIFESTS.get(hashlib.sha256(manifest_bytes).hexdigest())
        != "nonconfidential-operational"
        or hashlib.sha256(sidecar_bytes).hexdigest() != C3_SIDECAR_SHA256
    ):
        raise ValueError("shared proxy regeneration requires the pinned original inputs")
    original = json.loads(manifest_bytes)
    caller = original["auth"]["callerClientId"]
    _, manifest, contract_module = _load_c3_contract(
        manifest_bytes, sidecar_bytes, caller,
    )
    if manifest.base_url != C3_DEDICATED_BASE_URL:
        raise ValueError("shared proxy regeneration requires the dedicated C3 base URL")
    shared = shared_base_url()
    updated = copy.deepcopy(original)
    updated["gateway"]["baseUrl"] = shared
    updated["gateway"]["allowedHosts"] = [urlsplit(shared).hostname]
    sidecar = json.loads(sidecar_bytes)
    if "sharedProxyTransition" in sidecar:
        raise ValueError("shared proxy transition metadata already exists")
    sidecar["baseUrl"] = shared
    sidecar["sharedProxyTransition"] = {
        "sourceManifestSha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "sourceSidecarSha256": hashlib.sha256(sidecar_bytes).hexdigest(),
        "evidenceScope": "historical-input-not-shared-proxy-readiness",
    }

    def encode(value: Any) -> bytes:
        return (json.dumps(value, ensure_ascii=True, sort_keys=True,
                           separators=(",", ":")) + "\n").encode("ascii")

    updated_manifest = encode(updated)
    # Reuse the checked loader bytes; no changed SDK/schema or dynamic import.
    qualified = contract_module.load_shared_gateway_manifest(
        updated_manifest.decode("ascii"), api_identity_client_id=caller,
        require_api_identity=True, pilot_mode=False,
    )
    if (
        qualified.contract_version != "2.2.0" or qualified.status != "resolved"
        or any(capability.enabled for capability in qualified.capabilities.values())
        or qualified.base_url != shared
        or qualified.caller_client_id != manifest.caller_client_id
    ):
        raise ValueError("shared proxy regenerated contract is not qualified")
    return updated_manifest, encode(sidecar)


def readiness_module() -> ModuleType:
    """The single c2 readiness parser (scripts/c2_shared_readiness.py); never a copy."""
    import importlib.util

    name = "_ai4ia_c2_shared_readiness"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / "c2_shared_readiness.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        del sys.modules[name]
        raise
    return module


def shared_base_url() -> str:
    """The shared gateway base URL from the single reviewed PLACEMENT pin."""
    return readiness_module().require_placement().base_url


def require_repin_pins() -> None:
    """The full repin source-pin gate (R1 qualify): readiness, then the create pins.

    Reads only reviewed module constants: the readiness artifact pin, the single
    placement pin, the re-derived R-pin and the image. Raises ``ReadinessError`` with a
    fixed reason code; no secret, file or network input is touched.
    """
    readiness = readiness_module()
    if C3_SHARED_READINESS_SHA256 is None:
        raise readiness.ReadinessError("readiness-not-pinned")
    require_repin_create_pins()


def require_repin_create_pins() -> None:
    """The R0 create-pending gate: every repin pin except c2's readiness artifact.

    The readiness artifact can only be collected from a canary that already exists, so
    R0 cannot require it; R1 (``require_repin_pins``) requires it in full.
    """
    readiness = readiness_module()
    if REPIN_CONSUMER_MODE not in ("legacy", "thin"):
        raise readiness.ReadinessError("repin-consumer-mode")
    if REPIN_CONSUMER_MODE == "thin" and (
        not isinstance(REPIN_THIN_MANIFEST_SHA256, str)
        or re.fullmatch(r"[0-9a-f]{64}", REPIN_THIN_MANIFEST_SHA256) is None
        or type(REPIN_THIN_MANIFEST_SIZE) is not int
        or not 1 <= REPIN_THIN_MANIFEST_SIZE <= 65536
        or not isinstance(REPIN_THIN_SMOKE_NAME, str)
        or len(REPIN_THIN_SMOKE_NAME) > 128
        or re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", REPIN_THIN_SMOKE_NAME) is None
    ):
        raise readiness.ReadinessError("repin-thin-not-pinned")
    readiness.require_placement()
    if not readiness.PINNED_BINDINGS:
        raise readiness.ReadinessError("rpin-not-pinned")
    if C3_DERIVED_SHARED_MANIFEST_SHA256 is None or C3_DERIVED_SHARED_SIDECAR_SHA256 is None:
        raise readiness.ReadinessError("rpin-not-pinned")
    image_pattern = canary_api_image_pattern() if REPIN_CONSUMER_MODE == "thin" else acr_image_pattern("api")
    if not isinstance(REPIN_API_IMAGE, str) or image_pattern.fullmatch(REPIN_API_IMAGE) is None:
        raise readiness.ReadinessError("repin-image-not-pinned")
    if REPIN_CONSUMER_MODE == "thin" and (
        not isinstance(REPIN_THIN_IMAGE_SOURCE_SHA, str)
        or re.fullmatch(r"[0-9a-f]{40}", REPIN_THIN_IMAGE_SOURCE_SHA) is None
        or not isinstance(REPIN_THIN_IMAGE_RECEIPT_SHA256, str)
        or re.fullmatch(r"[0-9a-f]{64}", REPIN_THIN_IMAGE_RECEIPT_SHA256) is None
    ):
        raise readiness.ReadinessError("repin-canary-receipt-not-pinned")


def repin_pins() -> dict[str, str]:
    """The reviewed stage-R input digests, after ``require_repin_pins`` passed."""
    require_repin_pins()
    assert C3_SHARED_READINESS_SHA256 is not None
    assert C3_DERIVED_SHARED_MANIFEST_SHA256 is not None
    assert C3_DERIVED_SHARED_SIDECAR_SHA256 is not None
    assert REPIN_API_IMAGE is not None
    pins = {
        "manifest": C3_DERIVED_SHARED_MANIFEST_SHA256,
        "sidecar": C3_DERIVED_SHARED_SIDECAR_SHA256,
        "readiness": C3_SHARED_READINESS_SHA256,
        "image": REPIN_API_IMAGE,
    }
    if REPIN_CONSUMER_MODE == "thin":
        assert REPIN_THIN_MANIFEST_SHA256 is not None
        assert REPIN_THIN_SMOKE_NAME is not None
        pins.update(thin_manifest=REPIN_THIN_MANIFEST_SHA256, thin_name=REPIN_THIN_SMOKE_NAME)
    return pins


def repin_create_pins() -> dict[str, str]:
    """The reviewed R0 input digests and image, after ``require_repin_create_pins``."""
    require_repin_create_pins()
    assert C3_DERIVED_SHARED_MANIFEST_SHA256 is not None
    assert C3_DERIVED_SHARED_SIDECAR_SHA256 is not None
    assert REPIN_API_IMAGE is not None
    pins = {
        "manifest": C3_DERIVED_SHARED_MANIFEST_SHA256,
        "sidecar": C3_DERIVED_SHARED_SIDECAR_SHA256,
        "image": REPIN_API_IMAGE,
    }
    if REPIN_CONSUMER_MODE == "thin":
        assert REPIN_THIN_MANIFEST_SHA256 is not None
        assert REPIN_THIN_SMOKE_NAME is not None
        pins.update(thin_manifest=REPIN_THIN_MANIFEST_SHA256, thin_name=REPIN_THIN_SMOKE_NAME)
    return pins


def validate_repin_thin_binding(
    thin_bytes: bytes, api_identity_client_id: str, manifest_bytes: bytes, sidecar_bytes: bytes,
) -> Any:
    """Validate the issued input against both the app loader and the reviewed R binding."""
    readiness = readiness_module()
    require_repin_create_pins()
    if REPIN_CONSUMER_MODE != "thin":
        raise readiness.ReadinessError("repin-consumer-mode")
    if (
        not isinstance(thin_bytes, bytes)
        or len(thin_bytes) != REPIN_THIN_MANIFEST_SIZE
        or hashlib.sha256(thin_bytes).hexdigest() != REPIN_THIN_MANIFEST_SHA256
    ):
        raise readiness.ReadinessError("repin-thin-manifest")
    _load_c3_contract(
        manifest_bytes, sidecar_bytes, api_identity_client_id, rpin=True,
    )
    binding = readiness.derive_bindings(manifest_bytes, sidecar_bytes)
    source = str(ROOT / "app" / "api" / "src")
    if source not in sys.path:
        sys.path.insert(0, source)
    from ai4ia_api.thin_gateway_contract import load_thin_gateway_manifest

    try:
        thin = load_thin_gateway_manifest(
            thin_bytes.decode("utf-8"), api_identity_client_id=api_identity_client_id,
        )
    except (UnicodeDecodeError, ValueError):
        raise readiness.ReadinessError("repin-thin-manifest") from None
    if (
        thin.base_url != binding.base_url
        or thin.scope != f"{binding.audience}/.default"
        or thin.caller_client_id != binding.caller_client_id
    ):
        raise readiness.ReadinessError("repin-thin-binding")
    name = REPIN_THIN_SMOKE_NAME
    if name not in thin.models.values():
        raise readiness.ReadinessError("repin-thin-target")

    def contains_name(value: Any) -> bool:
        if isinstance(value, dict):
            return any(key == name or contains_name(child) for key, child in value.items())
        if isinstance(value, list):
            return any(contains_name(child) for child in value)
        return isinstance(value, str) and value == name

    try:
        source_catalog = json.loads((ROOT / "infra" / "models.json").read_bytes())
    except (OSError, ValueError):
        raise readiness.ReadinessError("repin-thin-catalog") from None
    if contains_name(source_catalog):
        raise readiness.ReadinessError("repin-thin-target")
    from ai4ia_api.catalog import load_catalog

    catalog = load_catalog()
    if any(
        entry.id == name or any(option.deploymentName == name for option in entry.options)
        for entry in catalog.models
    ):
        raise readiness.ReadinessError("repin-thin-target")
    model_id = next(key for key, value in thin.models.items() if value == name)
    entry = catalog.get(model_id)
    if (entry is None or not entry.runtimeEnabled or not entry.conversational
            or entry.api not in ("chat", "responses")
            or entry.api == "responses" and not entry.reasoningEffort):
        raise readiness.ReadinessError("repin-thin-target")
    return thin


def validate_repin_canary_receipt(data: bytes, image: str) -> dict[str, str | bool]:
    """Bind the producer's exact receipt to its reviewed source and canary digest."""
    readiness = readiness_module()
    require_repin_create_pins()
    if REPIN_CONSUMER_MODE != "thin":
        raise readiness.ReadinessError("repin-consumer-mode")
    if (
        not isinstance(data, bytes) or not 1 <= len(data) <= 8192
        or hashlib.sha256(data).hexdigest() != REPIN_THIN_IMAGE_RECEIPT_SHA256
    ):
        raise readiness.ReadinessError("repin-canary-receipt")
    try:
        receipt = readiness.strict_loads(data)
    except (readiness.ReadinessError, RecursionError):
        raise readiness.ReadinessError("repin-canary-receipt") from None
    if (
        not isinstance(receipt, dict)
        or set(receipt) != {"image", "sourceSha", "runId", "runAttempt", "productionProof"}
        or receipt["productionProof"] is not False
        or not isinstance(receipt["image"], str)
        or receipt["image"] != image or image != REPIN_API_IMAGE
        or not isinstance(receipt["sourceSha"], str)
        or re.fullmatch(r"[0-9a-f]{40}", receipt["sourceSha"]) is None
        or any(
            not isinstance(receipt[key], str)
            or re.fullmatch(r"[1-9][0-9]{0,19}", receipt[key]) is None
            for key in ("runId", "runAttempt")
        )
    ):
        raise readiness.ReadinessError("repin-canary-receipt")
    if receipt["sourceSha"] != REPIN_THIN_IMAGE_SOURCE_SHA:
        raise readiness.ReadinessError("repin-canary-source")
    return receipt


def require_thin_r1_ready() -> None:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from scripts.thin_r1_readiness import ThinR1Unavailable, require_ready

    try:
        require_ready()
    except ThinR1Unavailable:
        raise readiness_module().ReadinessError("thin-r1-readiness-unavailable") from None


def admit_shared_readiness(
    artifact_bytes: bytes, manifest_bytes: bytes, sidecar_bytes: bytes, t0: datetime,
    pinned_sha256: str | None = None,
) -> dict[str, Any]:
    """Admit c2's readiness artifact for the R-pin; returns digests only, never content.

    ``activationReady`` is derived from checks that actually passed against bindings
    re-derived from the consumed manifest/sidecar bytes; it is never read from a file.
    Raises ``ReadinessError`` with a fixed reason code on any refusal.
    """
    readiness = readiness_module()
    pin = C3_SHARED_READINESS_SHA256 if pinned_sha256 is None else pinned_sha256
    if pin is None:
        raise readiness.ReadinessError("readiness-not-pinned")
    if hashlib.sha256(artifact_bytes).hexdigest() != pin:
        raise readiness.ReadinessError("readiness-pin-mismatch")
    result = readiness.admit(artifact_bytes, manifest_bytes, sidecar_bytes, t0)
    binding = readiness.derive_bindings(manifest_bytes, sidecar_bytes)
    return {
        "readinessSha256": result.sha256,
        "readinessBytes": result.byte_length,
        "manifestSha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "sidecarSha256": hashlib.sha256(sidecar_bytes).hexdigest(),
        "qualifiedScopeSha256": binding.qualified_scope_sha256,
        "activationReady": result.activation_ready,
    }


def validate_c3_runtime(env: list[dict[str, Any]], contract_module: ModuleType) -> None:
    """Run the API's own startup gateway validators against the literal R2 env.

    The digest-checked loader module is bound as ``ai4ia_api.shared_gateway_contract``
    for the duration, so the validators never import a cached or re-read loader.
    """
    kwargs: dict[str, str] = {}
    for item in env:
        key = item["name"].upper()
        if key in C3_FORBIDDEN_ENV:
            raise ValueError(f"C3 cannot validate a revision that sets {key}")
        if key not in C3_RUNTIME_FIELDS:
            continue
        if (
            item["name"] != key or set(item) != {"name", "value"}
            or not isinstance(item["value"], str)
        ):
            raise ValueError(f"C3 runtime validation requires {key} as an exact literal")
        kwargs[C3_RUNTIME_FIELDS[key]] = item["value"]

    source = str(ROOT / "app" / "api" / "src")
    if source not in sys.path:
        sys.path.insert(0, source)
    contract_name = "ai4ia_api.shared_gateway_contract"
    missing = object()
    previous = sys.modules.get(contract_name, missing)
    sys.modules[contract_name] = contract_module
    try:
        from ai4ia_api import catalog as runtime_catalog
        from ai4ia_api.config import Settings

        class C3Settings(Settings):
            @classmethod
            def settings_customise_sources(cls, settings_cls, init_settings, **_sources):
                return (init_settings,)

        runtime_catalog.load_catalog.cache_clear()
        try:
            settings = C3Settings(**kwargs)
            settings.validate_shared_gateway()
            settings.validate_shared_gateway_catalog()
        except (RuntimeError, ValueError, OSError) as exc:
            raise ValueError(
                "C3 revision is rejected by the API shared gateway startup validators"
            ) from exc
        finally:
            runtime_catalog.load_catalog.cache_clear()
    finally:
        if previous is missing:
            sys.modules.pop(contract_name, None)
        else:
            sys.modules[contract_name] = previous


def build_payload(
    app: dict[str, Any],
    revision: dict[str, Any],
    *,
    resource_id: str,
    stage: str,
    service: str = "api",
    suffix: str = "",
    api_image: str = "",
    web_image: str = "",
    existing_revisions: dict[str, Any] | None = None,
    manifest_bytes: bytes | None = None,
    classification_sidecar_bytes: bytes | None = None,
    thin_manifest_bytes: bytes | None = None,
    thin_image_receipt_bytes: bytes | None = None,
    deployments_bytes: bytes | None = None,
    deployments_sha256: str | None = None,
    prior_deployments_bytes: bytes | None = None,
    prior_deployments_sha256: str | None = None,
    stale_latest: str | None = None,
    stale_template: dict[str, Any] | None = None,
    readiness_bytes: bytes | None = None,
    t0: datetime | None = None,
    recovery_candidate: bool | None = None,
    admission_receipt: dict[str, Any] | None = None,
    qualification: str | None = None,
) -> dict[str, Any]:
    """Require a quiescent R0 snapshot, then pin it in the same request.

    ``stale_latest`` (C2/C3/C4/R) names an inactive, untrafficked lane candidate left
    as latestRevisionName by an earlier unpromoted run; ``stale_template`` is its
    revision template. The default None keeps the strict latest == R0 rule.

    Stage R (repin-create-pending-api/repin-qualify-api) builds a shared-host revision from the serving gateway-on C3
    R0: new digest-pinned API image, the R-pin manifest, the C4 Stage A list and the
    qualified surface scopes. ``recovery_candidate`` selects the worker-free 0%
    canary twin (True) or the promotable twin (False); both share image and
    manifest. ``admission_receipt``, when given, receives digests only.
    ``qualification="pending"`` (R0 create-pending) builds only the worker-free canary
    without c2's readiness artifact, which can only be collected from that canary; the
    receipt then records the qualification as pending and activationReady as None.
    """
    if stage not in ("C1", "C2", "C3", "C4", "R"):
        raise ValueError("stage must be C1, C2, C3, C4 or R")
    if qualification not in (None, "pending") or (qualification is not None and stage != "R"):
        raise ValueError("qualification is accepted only as 'pending' for R")
    if stage == "R":
        # Refuse before reading any R0 field: no revision can be built without the
        # final placement, its re-derived R-pin and image, and (outside R0) the
        # reviewed readiness pin.
        if qualification == "pending":
            require_repin_create_pins()
        else:
            require_repin_pins()
    elif (
        readiness_bytes is not None or t0 is not None or recovery_candidate is not None
        or admission_receipt is not None or thin_manifest_bytes is not None
        or thin_image_receipt_bytes is not None
    ):
        raise ValueError("readiness inputs are accepted only for R")
    if (stale_latest is None) != (stale_template is None):
        raise ValueError("stale latest requires both its name and its revision template")
    if stale_latest is not None and stage not in ("C2", "C3", "C4", "R"):
        raise ValueError("stale latest is accepted only for C2/C3/C4/R")
    if (
        service not in ("api", "web")
        or service == "web" and stage == "C3"
        or service == "web" and stage not in ("C1", "C2")
    ):
        raise ValueError("web service supports only C1 and C2 staging")
    if stage not in ("C3", "C4", "R") and (
        manifest_bytes is not None or classification_sidecar_bytes is not None
        or deployments_bytes is not None or deployments_sha256 is not None
    ):
        raise ValueError("manifest inputs are accepted only for C3")
    if stage not in ("C4", "R") and (
            prior_deployments_bytes is not None or prior_deployments_sha256 is not None):
        raise ValueError("prior deployment inputs are accepted only for C4")
    if (
        re.fullmatch(
            r"/subscriptions/[0-9a-fA-F-]{36}/resourceGroups/[^/]+"
            r"/providers/Microsoft\.App/containerApps/[a-z0-9-]+",
            resource_id,
        ) is None
        or not isinstance(app.get("id"), str)
        or app["id"].casefold() != resource_id.casefold()
        or resource_id.rsplit("/", 1)[-1] != app.get("name")
    ):
        raise ValueError("snapshot must match the explicit Container App resource ID")
    if service == "web" and re.fullmatch(
        r"ca-web-[a-z0-9]+(?:-[a-z0-9]+)*", app["name"],
    ) is None:
        raise ValueError("web resource name must identify its exact environment")
    props = app["properties"]
    config = props["configuration"]
    rev = revision["properties"]
    r0 = revision["name"]
    if stale_latest is None:
        def latest_ok() -> bool:
            return (props.get("latestRevisionName") == r0
                    and props.get("latestReadyRevisionName") == r0)

        def app_template_ok() -> bool:
            return compare_r0_templates(props["template"], rev["template"])["compatible"]
    else:
        def latest_ok() -> bool:
            return True

        def app_template_ok() -> bool:
            return compare_r0_templates(props["template"], stale_template)["compatible"]
    # ARM may return provider/segment casing that differs from the explicit ID.
    if (
        not isinstance(revision.get("id"), str)
        or revision["id"].casefold() != (resource_id + "/revisions/" + r0).casefold()
        or props.get("provisioningState") != "Succeeded"
        or not latest_ok()
        or rev.get("active") is not True
        or rev.get("healthState") != "Healthy"
        or rev.get("runningState") not in ("Running", "RunningAtMaxScale")
        or not app_template_ok()
    ):
        raise ValueError("R0 must be healthy, active, latest/ready, with an identical writable template")
    if stale_latest is not None and (
        not stale_candidate_name(app["name"], stale_latest)
        or stale_latest == r0
        or props.get("latestRevisionName") != stale_latest
        or props.get("latestReadyRevisionName") not in (r0, stale_latest)
        or not stale_template_diff_ok(rev["template"], stale_template, stale_latest)
    ):
        raise ValueError("stale latest must be this lane's inactive stage-only revision")
    mode = "Single" if stage == "C1" else "Multiple"
    if config.get("activeRevisionsMode") != mode:
        raise ValueError(f"{stage} requires {mode} mode")
    traffic = config["ingress"]["traffic"]
    if len(traffic) != 1 or traffic[0].get("weight") != 100:
        raise ValueError("require a single 100% serving rule without labels")
    rule = traffic[0]
    named = rule == {"revisionName": r0, "weight": 100}
    latest = rule == {"latestRevision": True, "weight": 100}
    if not named and not (stage == "C1" and latest):
        raise ValueError("traffic must identify R0; C3 forbids latestRevision and labels")
    containers = rev["template"]["containers"]
    if len(containers) != 1 or containers[0].get("name") != service:
        raise ValueError(f"{stage} requires exactly one {service} container")
    if re.fullmatch(r".+@sha256:[0-9a-f]{64}", containers[0]["image"]) is None:
        raise ValueError("R0 image must be digest-pinned")
    payload: dict[str, Any] = {
        "location": app["location"],
        "properties": {
            "configuration": {
                "activeRevisionsMode": "Multiple",
                "ingress": {"traffic": [{"revisionName": r0, "weight": 100}]},
            },
        },
    }
    if stage == "C1":
        if (
            suffix or api_image or web_image or existing_revisions is not None
            or manifest_bytes is not None or classification_sidecar_bytes is not None
        ):
            raise ValueError("C1 accepts no candidate inputs")
        return payload
    if re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", suffix) is None:
        raise ValueError("candidate suffix must be a lowercase revision suffix")
    if len(app["name"] + "--" + suffix) > 64 or r0 == app["name"] + "--" + suffix:
        raise ValueError("candidate revision name must be new and at most 64 characters")
    template = writable_template_projection(rev["template"])
    env = template["containers"][0].get("env", [])
    by_name = {item["name"]: item for item in env}
    if len(by_name) != len(env):
        raise ValueError("duplicate environment variable")

    def require_disabled(name: str) -> None:
        item = by_name.get(name)
        if item is not None and (set(item) != {"name", "value"} or item["value"] != "false"):
            raise ValueError(f"{name} must be absent or a literal false value")

    template["revisionSuffix"] = suffix
    if stage == "R":
        return _build_repin(
            payload, template, containers[0]["image"], app["name"], r0, suffix,
            api_image=api_image, web_image=web_image, existing_revisions=existing_revisions,
            manifest_bytes=manifest_bytes, sidecar_bytes=classification_sidecar_bytes,
            thin_manifest_bytes=thin_manifest_bytes,
            thin_image_receipt_bytes=thin_image_receipt_bytes,
            deployments_bytes=deployments_bytes, deployments_sha256=deployments_sha256,
            prior_deployments_bytes=prior_deployments_bytes,
            prior_deployments_sha256=prior_deployments_sha256,
            readiness_bytes=readiness_bytes, t0=t0, recovery_candidate=recovery_candidate,
            admission_receipt=admission_receipt, qualification=qualification,
        )
    if stage in ("C3", "C4"):
        if (
            api_image or web_image or existing_revisions is None
            or manifest_bytes is None or classification_sidecar_bytes is None
            or deployments_bytes is None or deployments_sha256 is None
        ):
            raise ValueError(
                "C3 requires only its exact manifest, sidecar, reviewed deployment list, "
                "suffix and revision rows"
            )
        validate_revision_rows(existing_revisions, app["name"], r0, suffix)
        env = template["containers"][0].get("env", [])
        if not isinstance(env, list) or any(
            not isinstance(item, dict) or not isinstance(item.get("name"), str)
            for item in env
        ):
            raise ValueError("C3 environment is malformed")
        names = [item["name"] for item in env]
        if len({name.upper() for name in names}) != len(names):
            raise ValueError("duplicate environment variable")
        by_name = {item["name"]: item for item in env}
        identity = by_name.get("AZURE_CLIENT_ID")
        if (
            identity is None or set(identity) != {"name", "value"}
            or not isinstance(identity["value"], str)
        ):
            raise ValueError("C3 requires one literal API managed identity client ID")
        # R1-OFF is C2's unchanged output: selector absent or literal false, and no
        # opt-in list or manifest reference yet.
        if stage == "C3":
            require_disabled(C3_SELECTOR)
        else:
            if prior_deployments_bytes is None or prior_deployments_sha256 is None:
                raise ValueError("C4 requires reviewed prior deployment bytes")
            prior = load_c3_deployments(prior_deployments_bytes, prior_deployments_sha256)
            expected_prior = {
                C3_SELECTOR: "true", C3_DEPLOYMENTS: prior,
                C3_MANIFEST: manifest_bytes.decode("utf-8"),
            }
            if any(by_name.get(key) != {"name": key, "value": value}
                   for key, value in expected_prior.items()):
                raise ValueError("C4 requires the exact gateway-on prior baseline")
            if not set(prior.split(",")) < set(load_c3_deployments(
                    deployments_bytes, deployments_sha256).split(",")):
                raise ValueError("C4 must strictly widen the prior deployment set")
        pilot = by_name.get("AI4IA_CHAT_PILOT_ISOLATION_ENABLED")
        if pilot is not None and (
            set(pilot) != {"name", "value"} or pilot["value"] != "false"
        ):
            raise ValueError("C3 requires chat pilot isolation to remain disabled")
        # The reviewed C3/C4 cutover covers only the ordinary chat router. Any
        # additional surface scope needs its own reviewed rollout contract, so the
        # scope env must be absent or the exact literal empty value.
        scope_items = [item for item in env if item["name"].upper() == C3_SCOPES]
        if scope_items and scope_items[0] != {"name": C3_SCOPES, "value": ""}:
            raise ValueError(
                f"{stage} requires {C3_SCOPES} absent or literally empty; "
                "surface scopes need a separately reviewed rollout"
            )
        if stage == "C3" and (any(
            name.upper() in (C3_DEPLOYMENTS, C3_MANIFEST) for name in names
        ) or any(item.get("secretRef") == C3_MANIFEST_SECRET for item in env)):
            raise ValueError(
                "C3 requires the R1-OFF baseline without a deployment opt-in list "
                "or manifest reference"
            )
        deployments = load_c3_deployments(deployments_bytes, deployments_sha256)
        raw_manifest, _, contract_module = _load_c3_contract(
            manifest_bytes, classification_sidecar_bytes, identity["value"],
        )
        selector = {"name": C3_SELECTOR, "value": "true"}
        if C3_SELECTOR in by_name:
            env[names.index(C3_SELECTOR)] = selector
        else:
            env.append(selector)
        for key, value in ((C3_DEPLOYMENTS, deployments), (C3_MANIFEST, raw_manifest)):
            item = {"name": key, "value": value}
            if key in by_name:
                env[names.index(key)] = item
            else:
                env.append(item)
        validate_c3_runtime(env, contract_module)
        template["containers"][0]["env"] = env
        payload["properties"]["template"] = template
        return payload
    if stage == "C2":
        candidate_image = api_image if service == "api" else web_image
        other_image = web_image if service == "api" else api_image
        if (
            other_image or not candidate_image or existing_revisions is None
        ):
            raise ValueError(
                f"C2 requires a {service} image and revision rows from the private revision reader only"
            )
        if service == "api":
            require_disabled("AI4IA_CHAT_PILOT_ISOLATION_ENABLED")
            require_disabled("AI4IA_SHARED_GATEWAY_ENABLED")
        validate_revision_rows(existing_revisions, app["name"], r0, suffix)
        acr_image = acr_image_pattern(service)
        old_image = containers[0]["image"]
        old_match = acr_image.fullmatch(old_image)
        new_match = acr_image.fullmatch(candidate_image)
        expected_repository = old_match["repository"] if old_match is not None else ""
        if service == "web":
            app_name = re.fullmatch(
                r"ca-web-(?P<environment>[a-z0-9]+(?:-[a-z0-9]+)*)",
                app["name"],
            )
            if app_name is None:
                raise ValueError("web resource name must identify its exact environment")
            expected_repository = "web-" + app_name["environment"]
        if (
            old_match is None
            or new_match is None
            or old_match["repository"] != expected_repository
            or old_match["registry"] != new_match["registry"]
            or old_match["repository"] != new_match["repository"]
            or old_image == candidate_image
        ):
            raise ValueError(
                f"candidate must be a new digest-pinned image in R0's exact {service} repository"
            )
        template["containers"][0]["image"] = candidate_image
        payload["properties"]["template"] = template
        return payload
    raise ValueError("unsupported stage")


def _build_repin(
    payload: dict[str, Any], template: dict[str, Any], r0_image: str, app_name: str,
    r0: str, suffix: str, *, api_image: str, web_image: str, existing_revisions: Any,
    manifest_bytes: bytes | None, sidecar_bytes: bytes | None,
    thin_manifest_bytes: bytes | None,
    thin_image_receipt_bytes: bytes | None,
    deployments_bytes: bytes | None, deployments_sha256: str | None,
    prior_deployments_bytes: bytes | None, prior_deployments_sha256: str | None,
    readiness_bytes: bytes | None, t0: datetime | None, recovery_candidate: bool | None,
    admission_receipt: dict[str, Any] | None,
    qualification: str | None = None,
) -> dict[str, Any]:
    """Stage R: the serving gateway-on C3 R0 moved to the shared host (R-pin).

    The deployment list and surface scopes are never caller inputs: they are the
    frozen set in the reviewed R-pin binding, re-hashed from the consumed manifest
    bytes, and must equal the C4 Stage A list and the four qualified scopes. This is
    the deliberate extension of the C3/C4 empty-scope rule; it applies to R only.

    ``qualification="pending"`` (R0 create-pending) refuses any readiness input and
    builds only the worker-free canary twin; it never reports activation readiness.
    """
    readiness = readiness_module()
    pending = qualification == "pending"
    if (
        web_image or not api_image or existing_revisions is None
        or manifest_bytes is None or sidecar_bytes is None
        or deployments_bytes is not None or deployments_sha256 is not None
        or prior_deployments_bytes is None or prior_deployments_sha256 is None
        or type(recovery_candidate) is not bool
        or (REPIN_CONSUMER_MODE == "legacy" and
            (thin_manifest_bytes is not None or thin_image_receipt_bytes is not None))
        or (pending and (readiness_bytes is not None or t0 is not None
                         or recovery_candidate is not True))
        or (not pending and (readiness_bytes is None or t0 is None))
    ):
        raise ValueError(
            "R requires only an API image, the R-pin manifest and sidecar, R0's reviewed "
            "deployment list, the readiness artifact, t0, the candidate mode, suffix and "
            "revision rows"
        )
    if REPIN_CONSUMER_MODE == "thin":
        if recovery_candidate is not True:
            raise readiness.ReadinessError("repin-canary-promotion")
        if thin_manifest_bytes is None:
            raise readiness.ReadinessError("repin-thin-manifest")
        if thin_image_receipt_bytes is None:
            raise readiness.ReadinessError("repin-canary-receipt")
    if re.fullmatch(r"repin-[0-9a-f]{7}-[0-9]{1,8}", suffix) is None:
        raise ValueError("R candidate suffix must be repin-<sha7>-<n>")
    validate_revision_rows(existing_revisions, app_name, r0, suffix)
    env = template["containers"][0].get("env", [])
    if not isinstance(env, list) or any(
        not isinstance(item, dict) or not isinstance(item.get("name"), str) for item in env
    ):
        raise ValueError("R environment is malformed")
    names = [item["name"] for item in env]
    if len({name.upper() for name in names}) != len(names):
        raise ValueError("duplicate environment variable")
    lane_keys = {C3_SELECTOR, C3_DEPLOYMENTS, C3_MANIFEST, C3_SCOPES, C3_CONSUMER_MODE,
                 RECOVERY_CANDIDATE,
                 "AI4IA_CHAT_PILOT_ISOLATION_ENABLED"}
    if any(name.upper() in lane_keys and name != name.upper() for name in names):
        raise ValueError("R requires exact-case lane environment names")
    by_name = {item["name"]: item for item in env}
    if any("secretRef" in item and item["name"].upper().startswith("AI4IA_SHARED_GATEWAY_")
           for item in env) or any(item.get("secretRef") == C3_MANIFEST_SECRET for item in env):
        raise ValueError("R requires literal shared gateway entries without secret references")
    identity = by_name.get("AZURE_CLIENT_ID")
    if (
        identity is None or set(identity) != {"name", "value"}
        or not isinstance(identity["value"], str)
    ):
        raise ValueError("R requires one literal API managed identity client ID")

    # R0 is the serving gateway-on C3 revision on the dedicated host: the exact
    # reviewed C3 list, the classified original manifest, no scopes, no candidate.
    prior = load_c3_deployments(prior_deployments_bytes, prior_deployments_sha256)
    r0_manifest = by_name.get(C3_MANIFEST)
    if (
        by_name.get(C3_SELECTOR) != {"name": C3_SELECTOR, "value": "true"}
        or by_name.get(C3_DEPLOYMENTS) != {"name": C3_DEPLOYMENTS, "value": prior}
        or r0_manifest is None or set(r0_manifest) != {"name", "value"}
        or not isinstance(r0_manifest["value"], str)
        or C3_CLASSIFIED_MANIFESTS.get(
            hashlib.sha256(r0_manifest["value"].encode("utf-8")).hexdigest()
        ) != "nonconfidential-operational"
    ):
        raise ValueError("R requires the exact gateway-on C3 baseline on the dedicated host")
    for name in (RECOVERY_CANDIDATE, "AI4IA_CHAT_PILOT_ISOLATION_ENABLED"):
        item = by_name.get(name)
        if item is not None and item != {"name": name, "value": "false"}:
            raise ValueError(f"R requires R0 {name} absent or literally false")
    scope_item = by_name.get(C3_SCOPES)
    if scope_item is not None and scope_item != {"name": C3_SCOPES, "value": ""}:
        raise ValueError(f"R requires R0 {C3_SCOPES} absent or literally empty")
    mode_item = by_name.get(C3_CONSUMER_MODE)
    if mode_item is not None and mode_item != {"name": C3_CONSUMER_MODE, "value": "legacy"}:
        raise ValueError("R requires the legacy C3 baseline consumer")

    acr_image = acr_image_pattern("api")
    old_match = acr_image.fullmatch(r0_image)
    new_match = (
        canary_api_image_pattern().fullmatch(api_image)
        if REPIN_CONSUMER_MODE == "thin" else acr_image.fullmatch(api_image)
    )
    if (
        old_match is None or new_match is None
        or old_match["registry"] != new_match["registry"]
        or (REPIN_CONSUMER_MODE == "legacy" and old_match["repository"] != new_match["repository"])
        or r0_image == api_image
    ):
        raise ValueError("R image must be a new digest-pinned image in R0's exact api repository")
    if REPIN_API_IMAGE is None or api_image != REPIN_API_IMAGE:
        raise ValueError("R image must equal the reviewed REPIN_API_IMAGE pin")
    if REPIN_CONSUMER_MODE == "thin":
        assert thin_image_receipt_bytes is not None
        validate_repin_canary_receipt(thin_image_receipt_bytes, api_image)

    try:
        raw_manifest, _, contract_module = _load_c3_contract(
            manifest_bytes, sidecar_bytes, identity["value"], rpin=True,
        )
    except ValueError:
        if REPIN_CONSUMER_MODE == "thin":
            raise readiness.ReadinessError("repin-thin-binding") from None
        raise
    if pending:
        receipt: dict[str, Any] = {
            "qualification": "pending",
            "activationReady": None,
            "manifestSha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "sidecarSha256": hashlib.sha256(sidecar_bytes).hexdigest(),
        }
    else:
        assert readiness_bytes is not None and t0 is not None
        receipt = admit_shared_readiness(readiness_bytes, manifest_bytes, sidecar_bytes, t0)
        if receipt["activationReady"] is not True:
            raise readiness.ReadinessError("not-ready")
    binding = readiness.derive_bindings(manifest_bytes, sidecar_bytes)
    if (
        tuple(binding.deployments) != tuple(readiness.STAGE_A_DEPLOYMENTS)
        or tuple(sorted(binding.scopes)) != tuple(sorted(readiness.QUALIFIABLE_SCOPES))
        or not set(prior.split(",")) <= set(binding.deployments)
    ):
        raise ValueError("R-pin frozen set must be the C4 Stage A list and qualified scopes")
    deployments = ",".join(binding.deployments)
    scopes = ",".join(sorted(binding.scopes))
    scope_sha = readiness.qualified_scope_sha256(
        manifest_bytes, deployments.split(","), scopes.split(","),
    )
    if pending:
        receipt["qualifiedScopeSha256"] = scope_sha
    elif scope_sha != receipt["qualifiedScopeSha256"]:
        raise readiness.ReadinessError("qualified-scope-mismatch")

    if REPIN_CONSUMER_MODE == "thin":
        assert thin_manifest_bytes is not None
        validate_repin_thin_binding(thin_manifest_bytes, identity["value"], manifest_bytes, sidecar_bytes)
        if not pending:
            require_thin_r1_ready()
        env = [item for item in env if item["name"] not in (
            C3_DEPLOYMENTS, C3_MANIFEST, C3_SCOPES, C3_CONSUMER_MODE, RECOVERY_CANDIDATE,
        )]
        env.extend([
            {"name": C3_CONSUMER_MODE, "value": "thin"},
            {"name": C3_MANIFEST, "value": thin_manifest_bytes.decode("utf-8")},
            {"name": RECOVERY_CANDIDATE, "value": "true"},
        ])
        receipt["consumerMode"] = "thin"
        receipt["thinManifestSha256"] = hashlib.sha256(thin_manifest_bytes).hexdigest()
    else:
        for key, value in (
            (C3_DEPLOYMENTS, deployments), (C3_MANIFEST, raw_manifest), (C3_SCOPES, scopes),
            (RECOVERY_CANDIDATE, "true" if recovery_candidate else "false"),
        ):
            item = {"name": key, "value": value}
            if key in by_name:
                env[names.index(key)] = item
            else:
                env.append(item)
    validate_c3_runtime(env, contract_module)
    template["containers"][0]["env"] = env
    template["containers"][0]["image"] = api_image
    payload["properties"]["template"] = template
    if admission_receipt is not None:
        admission_receipt.update(receipt)
        admission_receipt["recoveryCandidate"] = recovery_candidate
    return payload


def qualify_repin(
    manifest_bytes: bytes, sidecar_bytes: bytes, readiness_bytes: bytes, t0: datetime,
) -> dict[str, Any]:
    """R1 (repin-qualify): admit c2's readiness for the existing pending canary.

    Builds nothing and names no revision: it requires every R pin, admits the pinned
    readiness artifact against the same R-pin bytes, and requires activation readiness
    and the frozen Stage A scope digest. Recognizing the exact pending canary and
    refusing template drift are the release lane's job.
    """
    require_repin_pins()
    readiness = readiness_module()
    if (hashlib.sha256(manifest_bytes).hexdigest() != C3_DERIVED_SHARED_MANIFEST_SHA256
            or hashlib.sha256(sidecar_bytes).hexdigest() != C3_DERIVED_SHARED_SIDECAR_SHA256):
        raise ValueError("R1 requires the exact pinned R-pin manifest and sidecar")
    receipt = admit_shared_readiness(readiness_bytes, manifest_bytes, sidecar_bytes, t0)
    if receipt["activationReady"] is not True:
        raise readiness.ReadinessError("not-ready")
    binding = readiness.derive_bindings(manifest_bytes, sidecar_bytes)
    if (
        tuple(binding.deployments) != tuple(readiness.STAGE_A_DEPLOYMENTS)
        or tuple(sorted(binding.scopes)) != tuple(sorted(readiness.QUALIFIABLE_SCOPES))
    ):
        raise ValueError("R-pin frozen set must be the C4 Stage A list and qualified scopes")
    scope_sha = readiness.qualified_scope_sha256(
        manifest_bytes, list(binding.deployments), sorted(binding.scopes),
    )
    if scope_sha != receipt["qualifiedScopeSha256"]:
        raise readiness.ReadinessError("qualified-scope-mismatch")
    # Recorded for audit only: v1 does not name the canary c2 qualified, so the
    # receipt links the admitted evidence to the recognized canary. Not a gate.
    checks = json.loads(readiness_bytes)["checks"]
    receipt["evidenceRefs"] = {name: checks[name]["evidenceRef"] for name in readiness.CHECKS}
    if REPIN_CONSUMER_MODE == "thin":
        require_thin_r1_ready()
    return receipt


def canary_template_sha256(template: dict[str, Any]) -> str:
    """Digest of a revision's writable template projection; R0 records it, R1 compares."""
    return hashlib.sha256(json.dumps(
        writable_template_projection(template), sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path, required=True)
    parser.add_argument("--revision", type=Path, required=True)
    parser.add_argument("--resource-id", required=True)
    parser.add_argument("--stage", choices=("C1", "C2", "C3", "R"), required=True)
    parser.add_argument("--service", choices=("api", "web"), default="api")
    parser.add_argument("--suffix", default="")
    parser.add_argument("--api-image", default="")
    parser.add_argument("--web-image", default="")
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--classification-sidecar", type=Path)
    parser.add_argument("--thin-manifest", type=Path, help="R only: pinned issued thin binding")
    parser.add_argument("--canary-image-receipt", type=Path, help="R only: pinned producer receipt")
    parser.add_argument(
        "--deployments", type=Path,
        help="C3 only: exact reviewed AI4IA_SHARED_GATEWAY_DEPLOYMENTS value bytes",
    )
    parser.add_argument(
        "--deployments-sha256",
        help="C3 only: separately reviewed SHA-256 of the --deployments bytes",
    )
    parser.add_argument(
        "--existing-revisions", type=Path,
        help="JSON rows from private_revision_rows; this offline helper cannot prove pagination completeness",
    )
    parser.add_argument(
        "--prior-deployments", type=Path,
        help="R only: R0's exact reviewed C3 AI4IA_SHARED_GATEWAY_DEPLOYMENTS value bytes",
    )
    parser.add_argument("--prior-deployments-sha256", help="R only: digest of --prior-deployments")
    parser.add_argument(
        "--readiness", type=Path,
        help="R only: c2's private canonical readiness artifact (outside the repository)",
    )
    parser.add_argument("--t0", help="R only: admission time, UTC YYYY-MM-DDTHH:MM:SSZ")
    parser.add_argument(
        "--recovery-candidate", choices=("true", "false"),
        help="R only: true builds the worker-free 0%% canary, false the promotable twin",
    )
    parser.add_argument(
        "--qualification", choices=("pending",),
        help="R only: pending builds the R0 create-pending canary without readiness inputs",
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        r_inputs = (
            args.prior_deployments, args.prior_deployments_sha256, args.readiness,
            args.t0, args.recovery_candidate, args.qualification, args.thin_manifest,
            args.canary_image_receipt,
        )
        if args.stage == "R" and args.qualification == "pending":
            if (
                args.prior_deployments is None or args.prior_deployments_sha256 is None
                or args.recovery_candidate != "true"
                or args.manifest is None or args.classification_sidecar is None
            ):
                raise ValueError(
                    "R pending requires the R-pin manifest and sidecar, R0's reviewed "
                    "deployment list and digest and --recovery-candidate true"
                )
            if args.readiness is not None or args.t0 is not None:
                raise ValueError("R pending refuses the readiness artifact and --t0")
            if args.deployments is not None or args.deployments_sha256 is not None:
                raise ValueError("R derives its deployment list from the reviewed R-pin")
        elif args.stage == "R":
            if any(value is None for value in r_inputs[:5]) or (
                args.manifest is None or args.classification_sidecar is None
            ):
                raise ValueError(
                    "R requires the R-pin manifest and sidecar, R0's reviewed deployment "
                    "list and digest, the readiness artifact, --t0 and --recovery-candidate"
                )
            if args.deployments is not None or args.deployments_sha256 is not None:
                raise ValueError("R derives its deployment list from the reviewed R-pin")
        elif any(value is not None for value in r_inputs):
            raise ValueError("readiness and prior deployment inputs are accepted only for R")
        if args.stage == "C3" and (
            args.manifest is None or args.classification_sidecar is None
        ):
            raise ValueError(C3_BLOCKER)
        if args.stage == "C3" and (
            args.deployments is None or args.deployments_sha256 is None
        ):
            raise ValueError("C3 requires the reviewed deployment list and its digest")
        if args.stage not in ("C3", "R") and (
            args.manifest is not None or args.classification_sidecar is not None
            or args.deployments is not None or args.deployments_sha256 is not None
        ):
            raise ValueError("manifest inputs are accepted only for C3")
        t0 = None
        if args.t0 is not None:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", args.t0) is None:
                raise ValueError("--t0 must be UTC YYYY-MM-DDTHH:MM:SSZ")
            t0 = datetime.strptime(args.t0, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        private_paths = [
            path for path in (
                args.app, args.revision, args.existing_revisions,
                args.manifest, args.classification_sidecar, args.deployments,
                args.prior_deployments, args.readiness, args.thin_manifest,
                args.canary_image_receipt, args.output,
            )
            if path is not None
        ]
        if any(path.resolve().is_relative_to(ROOT.resolve()) for path in private_paths):
            raise ValueError(
                "snapshot, manifest, and payload files must stay outside the repository"
            )
        receipt: dict[str, Any] | None = {} if args.stage == "R" else None
        payload = build_payload(
            json.loads(args.app.read_text(encoding="utf-8-sig")),
            json.loads(args.revision.read_text(encoding="utf-8-sig")),
            resource_id=args.resource_id,
            stage=args.stage,
            service=args.service,
            suffix=args.suffix,
            api_image=args.api_image,
            web_image=args.web_image,
            existing_revisions=(
                json.loads(args.existing_revisions.read_text(encoding="utf-8-sig"))
                if args.existing_revisions else None
            ),
            manifest_bytes=args.manifest.read_bytes() if args.manifest else None,
            classification_sidecar_bytes=(
                args.classification_sidecar.read_bytes()
                if args.classification_sidecar else None
            ),
            thin_manifest_bytes=args.thin_manifest.read_bytes() if args.thin_manifest else None,
            thin_image_receipt_bytes=(
                args.canary_image_receipt.read_bytes() if args.canary_image_receipt else None
            ),
            deployments_bytes=args.deployments.read_bytes() if args.deployments else None,
            deployments_sha256=args.deployments_sha256,
            prior_deployments_bytes=(
                args.prior_deployments.read_bytes() if args.prior_deployments else None),
            prior_deployments_sha256=args.prior_deployments_sha256,
            readiness_bytes=args.readiness.read_bytes() if args.readiness else None,
            t0=t0,
            recovery_candidate=(
                None if args.recovery_candidate is None else args.recovery_candidate == "true"),
            admission_receipt=receipt,
            qualification=args.qualification,
        )
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(payload, output, indent=2)
            output.write("\n")
        if receipt is not None:
            # Digests and sizes only; never manifest, sidecar or artifact content.
            print(json.dumps({key: receipt[key] for key in sorted(receipt)
                              if key in ("readinessSha256", "readinessBytes", "manifestSha256",
                                         "sidecarSha256", "qualifiedScopeSha256",
                                         "activationReady", "recoveryCandidate",
                                         "qualification", "consumerMode", "thinManifestSha256")}))
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(f"Cutover payload refused: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
