#!/usr/bin/env python3
"""Repeatable, read-only idempotency check of the applied Document Blob packet.

Runs ARM what-if of the frozen infra/modules/blob-private-network.bicep packet with
the same parameters the private_step=blob preview builds, at resource-group scope,
and passes only when the four packet resources are unchanged (NoChange, or a Modify
limited to BENIGN_MODIFY). Never applies, never issues a preview binding, never
runs azd. Failures are classified as 'permission', 'drift' or 'incomplete'.
"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


def load_sibling(name: str):
    spec = importlib.util.spec_from_file_location("blob_verify_" + name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


PREVIEW = load_sibling("preview-api-private")
ADMISSION = PREVIEW.ADMISSION

PERMISSION_CODES = ("AuthorizationFailed", "LinkedAuthorizationFailed", "AuthorizationPermissionMismatch", "Forbidden")
SAFE_PATH = re.compile(r"[A-Za-z0-9_.\[\]-]{1,128}")
REPORT_LIMIT = 64 * 1024

# Known response-only or server-defaulted values that ARM what-if (2024 API
# versions, FullResourcePayloads) reports as a property "Delete" because the
# declared template omits them; a PUT of the packet does not change them.
# Evidence: read-only what-if of the applied packet on rg-ai4ia-slurmfactory
# (2026-12-12, after #779 applied it at 15:24Z). Each rule also pins the
# observed live value, so a real change to that property still fails as drift.
#   role -> {path: allowed live "before" values}
BENIGN_MODIFY: dict[str, dict[str, tuple[Any, ...]]] = {
    "virtualNetworkLink": {"properties.resolutionPolicy": ("Default",)},
    "privateEndpoint": {"properties.isIPv6EnabledPrivateEndpoint": (False,)},
}
# privateDnsZoneConfigs[n] carries the child's response-only identity echo.
ZONE_GROUP_ARRAY = "properties.privateDnsZoneConfigs"
ZONE_GROUP_ECHO = frozenset({"etag", "id", "type", "properties.provisioningState"})


class VerifyError(Exception):
    def __init__(self, category: str, reason: str) -> None:
        super().__init__(reason)
        self.category = category
        self.reason = reason


def safe_path(value: Any) -> str:
    return value if isinstance(value, str) and SAFE_PATH.fullmatch(value) else "[omitted]"


def benign_delta(role: str, delta: Any) -> tuple[list[str], list[str]]:
    """Return (allowlisted paths, rejected paths) for one Modify row's delta."""
    allowed: list[str] = []
    rejected: list[str] = []
    if not isinstance(delta, list) or not delta:
        return allowed, ["[delta-missing]"]
    for row in delta:
        if not isinstance(row, dict):
            rejected.append("[omitted]")
            continue
        path, kind = row.get("path"), row.get("propertyChangeType")
        rule = BENIGN_MODIFY.get(role, {})
        if (path in rule and kind == "Delete" and row.get("after") is None and not row.get("children")
                and any(row.get("before") is value or row.get("before") == value and type(row.get("before")) is type(value)
                        for value in rule[path])):
            allowed.append(path)
            continue
        if role == "privateDnsZoneGroup" and path == ZONE_GROUP_ARRAY and kind == "Array" and zone_group_echo(row):
            allowed.append(path)
            continue
        rejected.append(safe_path(path))
    return allowed, rejected


def zone_group_echo(row: dict) -> bool:
    children = row.get("children")
    if not isinstance(children, list) or not children:
        return False
    for item in children:
        if not (isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"].isdigit()
                and item.get("propertyChangeType") == "Modify"):
            return False
        leaves = item.get("children")
        if not isinstance(leaves, list) or not leaves:
            return False
        for leaf in leaves:
            if not (isinstance(leaf, dict) and leaf.get("path") in ZONE_GROUP_ECHO
                    and leaf.get("propertyChangeType") == "Delete" and leaf.get("after") is None
                    and not leaf.get("children") and isinstance(leaf.get("before"), str)):
                return False
    return True


def error_code(error: Any) -> str | None:
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, str) else None


def verdict(raw: Any, binding: dict, params: dict) -> dict:
    """Classify a what-if payload; never echoes provider values or resource identities."""
    resources: dict[str, dict] = {}
    problems: list[tuple[str, str]] = []
    ignored = 0
    if not isinstance(raw, dict):
        return report("incomplete", "ARM what-if payload is not an object.", resources, ignored)
    code = error_code(raw.get("error"))
    if code and (code in PERMISSION_CODES or any(error_code(item) in PERMISSION_CODES
                                                 for item in raw["error"].get("details") or [])):
        return report("permission", "ARM what-if was denied for the deploy identity.", resources, ignored)
    if raw.get("status") != "Succeeded" or raw.get("error") or raw.get("diagnostics") not in (None, []):
        return report("incomplete", "ARM what-if did not succeed cleanly.", resources, ignored)
    changes = raw.get("changes")
    if not isinstance(changes, list) or not 0 < len(changes) <= 2048:
        return report("incomplete", "ARM what-if coverage is missing or oversized.", resources, ignored)
    expected = PREVIEW.blob_expected(binding, params)
    seen: set[str] = set()
    for row in changes:
        rid = row.get("resourceId") if isinstance(row, dict) else None
        kind = row.get("changeType") if isinstance(row, dict) else None
        if not isinstance(rid, str) or rid.casefold() in seen:
            problems.append(("incomplete", "Duplicate or missing resource identity."))
            continue
        rid = rid.casefold()
        seen.add(rid)
        role = expected[rid][0] if rid in expected else None
        if kind == "Ignore":
            if role is not None:
                resources[role] = {"resource": role, "changeType": kind}
                problems.append(("incomplete", f"ARM ignored packet resource {role}."))
            else:
                ignored += 1
            continue
        if role is None:
            problems.append(("drift", "A non-ignored change is outside the four packet resources."))
            continue
        entry: dict[str, Any] = {"resource": role, "changeType": kind if kind in (
            "Create", "Delete", "Deploy", "Modify", "NoChange", "Unsupported") else "unknown"}
        resources[role] = entry
        if row.get("unsupportedReason") or kind in ("Deploy", "Unsupported") or entry["changeType"] == "unknown":
            problems.append(("incomplete", f"{role} has unevaluable what-if coverage ({entry['changeType']})."))
            continue
        if kind in ("Create", "Delete"):
            problems.append(("drift", f"{role} would be {'created' if kind == 'Create' else 'deleted'}."))
            continue
        try:
            PREVIEW.blob_check_after(rid, row.get("after"), binding, expected, empty_zone=True)
        except PREVIEW.PreviewError as exc:
            problems.append(("drift", f"{role}: {exc}"))
            continue
        if kind == "Modify":
            allowed, rejected = benign_delta(role, row.get("delta"))
            entry["allowlistedPaths"] = sorted(set(allowed))
            if rejected:
                entry["rejectedPaths"] = sorted(set(rejected))[:16]
                problems.append(("drift", f"{role} has a non-allowlisted Modify."))
        elif row.get("delta") not in (None, []):
            problems.append(("incomplete", f"{role} reports NoChange with a delta."))
    for rid, (role, _location, _properties) in expected.items():
        if rid not in seen:
            resources.setdefault(role, {"resource": role, "changeType": "missing"})
            problems.append(("incomplete", f"ARM what-if omitted packet resource {role}."))
    if problems:
        category = "incomplete" if any(kind == "incomplete" for kind, _ in problems) else "drift"
        return report(category, "; ".join(reason for _, reason in problems)[:2048], resources, ignored)
    return report("pass", "All four packet resources are unchanged or differ only by allowlisted response-only paths.",
                  resources, ignored)


def report(category: str, reason: str, resources: dict[str, dict], ignored: int) -> dict:
    ordered = [resources[role] for role in PREVIEW.BLOB_ROLES if role in resources]
    return {"status": "pass" if category == "pass" else "fail", "category": category, "reason": reason,
            "resources": ordered, "ignoredOutsidePacket": ignored,
            "allowlist": {role: sorted(rule) for role, rule in BENIGN_MODIFY.items()}
            | {"privateDnsZoneGroup": [f"{ZONE_GROUP_ARRAY}[].{leaf}" for leaf in sorted(ZONE_GROUP_ECHO)]},
            "applied": False, "binding": None, "executionAuthorized": False}


def classify_stderr(stderr: bytes) -> str:
    text = stderr[:16384].decode("utf-8", "replace")
    if any(re.search(rf"\(({code})\)|\"code\"\s*:\s*\"{code}\"|\b{code}\b", text) for code in PERMISSION_CODES):
        return "permission"
    return "incomplete"


def read(args: list[str], *, absent: bool = False, timeout: float = 45) -> Any:
    """Bounded az read that keeps permission denials distinguishable and content-free."""
    result = subprocess.run(["az", *args, "--only-show-errors", "-o", "json"],
                            capture_output=True, timeout=timeout, check=False)
    if result.returncode:
        if absent and any(result.stderr.startswith(f"ERROR: ({code})".encode())
                          for code in ("ResourceNotFound", "ResourceGroupNotFound")):
            return None
        category = classify_stderr(result.stderr)
        raise VerifyError(category, "Read-only Azure metadata read was denied." if category == "permission"
                          else "Read-only Azure metadata read failed.")
    if len(result.stdout) > 8 * 1024 * 1024:
        raise VerifyError("incomplete", "Azure metadata exceeds its bound.")
    return json.loads(result.stdout)


def admitted(env: dict[str, str]) -> None:
    if not (env.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and env.get("GITHUB_REF") == "refs/heads/main"
            and env.get("AI4IA_PRIVATE_STEP") == "blob-verify" and env.get("AI4IA_RELEASE_OPERATION") == "preview"
            and env.get("AI4IA_RELEASE_PROVISION") == "false" and env.get("AI4IA_API_NETWORK_PHASE") == "private"
            and not env.get("AI4IA_PRIVATE_PREVIEW_BINDING")):
        raise VerifyError("incomplete", "Only the main workflow_dispatch blob-verify preview may run this check.")


def what_if(bound: dict, template: dict, params: dict, workdir: Path) -> Any:
    parameters = workdir / "parameters.json"
    descriptor = os.open(parameters, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump({"parameters": params}, stream)
    template_path = workdir / "template.json"
    template_path.write_text(json.dumps(template), encoding="utf-8")
    try:
        result = subprocess.run([
            "az", "deployment", "group", "what-if", "--subscription", bound["subscription"],
            "-g", bound["resourceGroup"], "--name", "ai4ia-blob-verify",
            "--template-file", str(template_path), "--parameters", "@" + str(parameters),
            "--validation-level", "Provider", "--result-format", "FullResourcePayloads",
            "--no-pretty-print", "--no-prompt", "true", "--only-show-errors", "-o", "json",
        ], capture_output=True, timeout=300, check=False)
    finally:
        parameters.unlink(missing_ok=True)
        template_path.unlink(missing_ok=True)
    if result.returncode:
        category = classify_stderr(result.stderr)
        raise VerifyError(category, "ARM what-if was denied for the deploy identity." if category == "permission"
                          else "ARM what-if failed.")
    if len(result.stdout) > 8 * 1024 * 1024:
        raise VerifyError("incomplete", "ARM what-if payload exceeds its bound.")
    return json.loads(result.stdout)


def write_report(env: dict[str, str], body: dict) -> Path:
    output = Path(env["RUNNER_TEMP"]) / "ai4ia-blob-verify"
    output.mkdir(exist_ok=True)
    text = json.dumps(body, indent=2)
    if len(text.encode()) > REPORT_LIMIT:
        body = {**body, "resources": [], "reason": body["reason"][:256]}
        text = json.dumps(body, indent=2)
    path = output / "report.json"
    path.write_text(text, encoding="utf-8")
    summary = env.get("GITHUB_STEP_SUMMARY")
    if summary:
        lines = [f"### Document Blob packet idempotency: {body['status']} ({body['category']})", "",
                 body["reason"], "", "| Resource | changeType | Allowlisted paths |", "| --- | --- | --- |"]
        lines += [f"| {row['resource']} | {row['changeType']} | {', '.join(row.get('allowlistedPaths', [])) or '-'} |"
                  for row in body["resources"]]
        with Path(summary).open("a", encoding="utf-8") as stream:
            stream.write("\n".join(lines) + "\n")
    return path


def run(env: dict[str, str]) -> dict:
    admitted(env)
    values = ADMISSION.admission(env, read=read, preview=True)
    if values.get("AI4IA_PRIVATE_MIGRATION_PENDING") != "false":
        raise VerifyError("incomplete", "The completed private cutover is not observed; nothing to verify.")
    scoped = {**env, **values}
    template, params, bound, _baseline, _expected = PREVIEW.blob_compiled_context(scoped, read)
    with tempfile.TemporaryDirectory(prefix="ai4ia-blob-verify-", dir=env["RUNNER_TEMP"]) as workdir:
        raw = what_if(bound, template, params, Path(workdir))
    result = verdict(raw, bound, params)
    result["context"] = {key: bound[key] for key in ("source", "template", "parameters") if key in bound}
    return result


def main() -> int:
    env = dict(os.environ)
    try:
        body = run(env)
    except VerifyError as exc:
        body = report(exc.category, exc.reason, {}, 0)
    except (PREVIEW.PreviewError, ADMISSION.AdmissionError) as exc:
        body = report("incomplete", str(exc)[:512], {}, 0)
    except (OSError, KeyError, TypeError, ValueError, AttributeError, subprocess.SubprocessError):
        body = report("incomplete", "Blob verification failed with incomplete evidence.", {}, 0)
    try:
        write_report(env, body)
    except (OSError, KeyError):
        print("::error::Could not write the Blob verification report.", file=sys.stderr)
        return 1
    if body["status"] != "pass":
        print(f"::error::Document Blob packet verification failed [{body['category']}]: {body['reason']}",
              file=sys.stderr)
        return 1
    print("Document Blob packet verified idempotent; nothing applied, no preview binding issued.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
