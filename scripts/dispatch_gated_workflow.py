"""Dispatch ONE default-off hosted workflow and hold its repository gate for exactly that run.

The hosted release/read workflows re-read their repository gate variable in every job, so
the gate must stay set until the dispatched run is terminal and must never outlive it.
This wrapper:

1. refuses if the gate is already set (someone else holds it) or a run of the workflow is
   queued/in progress;
2. snapshots existing run IDs, sets the gate to ``true`` and dispatches with ``admit=true``;
3. binds to the exact new run ID (workflow_dispatch, reviewed head SHA, not seen before;
   anything ambiguous fails closed) and polls only that ID until it is completed;
4. in ``finally`` deletes the gate and verifies it is ABSENT before returning, failing loudly
   if it is not.

Every ``gh`` call is bounded (``GH_TIMEOUT_SECONDS``); a timeout or OS error maps to a fixed
``DispatchError``. Calls and cleanup can overrun the bind/run deadlines, and failed cleanup
can leave the gate set; absence is claimed only after a successful reread. Deleting the
gate after a timeout, error or interrupt does NOT prove the dispatched run stopped: the bound run
ID is logged and reported so the operator can inspect it. There are no added retries beyond the
bounded cleanup, no auto-cancel and no new credentials.

C4 and both repin stages share the budgeted release job: a separate 24-hour queue/approval
bound, then an execution timer that starts only when the exact release job starts,
defaults to 180 minutes and refuses shorter values. Other stages retain their
3600-second timeout from run binding. Both repin stages (R0 repin-create-pending-api and
R1 repin-qualify-api) additionally require the exact C3 rollback revision and one
digest-pinned API image; the reviewed REPIN_API_IMAGE source pin, not this wrapper,
decides whether that image is admitted. R1 also requires the exact pending canary R0
created and R0's canary template digest; neither input is accepted on any other stage.

It never touches AI4IA_DEPLOYMENT_ENABLED or any other variable, secret or setting. Uses the
caller's existing ``gh`` login; no tokens are read or printed.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Sequence

REPOSITORY = "ian-t-adams/AI4IA"
WORKFLOWS = {
    "hosted-gateway-release.yml": "AI4IA_GATEWAY_RELEASE_ENABLED",
    "hosted-web-one-read.yml": "AI4IA_HOSTED_WEB_READ_ENABLED",
    "hosted-gateway-permissions-read.yml": "AI4IA_GATEWAY_PERMISSIONS_READ_ENABLED",
}
STAGES = ("c1-web", "c2-web", "c1-api", "c2-api", "c3-api", "c4-api",
          "rollback-api", "rollback-c4-api", "deactivate-api", "stream-probe-api",
          "repin-create-pending-api", "repin-qualify-api")
REPIN_STAGES = ("repin-create-pending-api", "repin-qualify-api")
ROLLBACK_STAGES = ("rollback-api", "rollback-c4-api", "deactivate-api", "c4-api", "stream-probe-api",
                   *REPIN_STAGES)
# Stages whose release job runs inside the C4 work+cleanup budget.
BUDGETED_STAGES = ("c4-api", *REPIN_STAGES)
C3_REVISION = "ca-api-private-slurmfactory--c3-d6f03ff-82642864"
R1_REVISION = "ca-api-private-slurmfactory--c2-019c61c-53282221"
REPIN_CANARY = re.compile(r"ca-api-private-slurmfactory--repin-[0-9a-f]{7}-[0-9]{1,8}")
REPIN_IMAGE = re.compile(
    r"acrai4iavypvgrncoed2o\.azurecr\.io/ai4ia/api-slurmfactory@sha256:[0-9a-f]{64}")
READ_KINDS = ("shared-permissions", "web-state")
REVISION = re.compile(r"[a-z0-9][a-z0-9-]{0,62}--[a-z0-9-]{1,80}")


GH_TIMEOUT_SECONDS = 60.0
C4_JOB_MINUTES = 150
C4_TIMEOUT_SECONDS = 180 * 60
C4_QUEUE_SECONDS = 24 * 60 * 60


class DispatchError(RuntimeError):
    run_id: int | None = None


Gh = Callable[[Sequence[str]], str]


def default_gh(args: Sequence[str], *, timeout: float = GH_TIMEOUT_SECONDS) -> str:
    executable = shutil.which("gh")
    if executable is None:
        raise DispatchError("gh CLI is not installed")
    command = f"gh {args[0]} {args[1] if len(args) > 1 else ''}".strip()
    try:
        result = subprocess.run([executable, *args], capture_output=True, text=True, check=False,
                                timeout=timeout)
    except subprocess.TimeoutExpired:
        raise DispatchError(f"{command} timed out") from None
    except OSError:
        raise DispatchError(f"{command} could not be started") from None
    if result.returncode != 0:
        raise DispatchError(f"{command} failed")
    return result.stdout


def dispatch_inputs(workflow: str, reviewed_sha: str, stage: str | None,
                    rollback_revision: str | None, read_kind: str | None = None,
                    probe_revision: str | None = None, c4_exclude_deployments: str | None = None,
                    repin_api_image: str | None = None, repin_candidate_revision: str | None = None,
                    repin_canary_template_sha256: str | None = None) -> list[str]:
    if workflow not in WORKFLOWS:
        raise DispatchError("workflow is not an allowlisted gated workflow")
    if not re.fullmatch(r"[0-9a-f]{40}", reviewed_sha):
        raise DispatchError("reviewed SHA must be 40 lowercase hex characters")
    fields = ["-f", "admit=true", "-f", f"reviewed_sha={reviewed_sha}"]
    if c4_exclude_deployments:
        rows = c4_exclude_deployments.split(",")
        if (workflow != "hosted-gateway-release.yml" or stage != "c4-api"
                or rows != sorted(set(rows)) or len(c4_exclude_deployments) > 4096
                or any(not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,127}", row) for row in rows)):
            raise DispatchError("C4 exclusions require a sorted unique deployment CSV on c4-api")
        fields += ["-f", f"c4_exclude_deployments={c4_exclude_deployments}"]
    if read_kind is not None:
        if workflow != "hosted-gateway-permissions-read.yml" or read_kind not in READ_KINDS:
            raise DispatchError("read kind requires the fixed gateway inspection workflow")
        fields += ["-f", f"read_kind={read_kind}"]
    if workflow == "hosted-gateway-release.yml":
        if stage not in STAGES:
            raise DispatchError("gateway release requires exactly one known stage")
        fields += ["-f", f"stage={stage}"]
        if stage in ROLLBACK_STAGES:
            if not rollback_revision or not REVISION.fullmatch(rollback_revision):
                raise DispatchError(f"{stage} requires one named rollback revision")
            fields += ["-f", f"rollback_revision={rollback_revision}"]
        elif rollback_revision:
            raise DispatchError("rollback revision is not accepted for this stage")
        if stage == "stream-probe-api":
            if (not probe_revision or not REVISION.fullmatch(probe_revision)
                    or probe_revision == rollback_revision):
                raise DispatchError("stream-probe-api requires one named probe revision distinct from R1")
            fields += ["-f", f"probe_revision={probe_revision}"]
        elif probe_revision:
            raise DispatchError("probe revision is accepted only for stream-probe-api")
        if stage in REPIN_STAGES:
            if rollback_revision != C3_REVISION:
                raise DispatchError(f"{stage} requires the exact C3 rollback revision")
            if not repin_api_image or not REPIN_IMAGE.fullmatch(repin_api_image):
                raise DispatchError(f"{stage} requires one digest-pinned API image")
            fields += ["-f", f"repin_api_image={repin_api_image}"]
        elif repin_api_image:
            raise DispatchError("repin API image is accepted only for the repin stages")
        if stage == "repin-qualify-api":
            if (not repin_candidate_revision or not REPIN_CANARY.fullmatch(repin_candidate_revision)
                    or repin_candidate_revision in (C3_REVISION, R1_REVISION)):
                raise DispatchError("repin-qualify-api requires the exact pending repin canary")
            if (not repin_canary_template_sha256
                    or not re.fullmatch(r"[0-9a-f]{64}", repin_canary_template_sha256)):
                raise DispatchError("repin-qualify-api requires R0's canary template SHA-256")
            fields += ["-f", f"repin_candidate_revision={repin_candidate_revision}",
                       "-f", f"repin_canary_template_sha256={repin_canary_template_sha256}"]
        elif repin_candidate_revision or repin_canary_template_sha256:
            raise DispatchError("repin canary inputs are accepted only for repin-qualify-api")
    elif (stage or rollback_revision or probe_revision or repin_api_image
          or repin_candidate_revision or repin_canary_template_sha256):
        raise DispatchError("the one-read workflow accepts no stage inputs")
    return fields


def present_gates(gh: Gh, repo: str) -> set[str]:
    names = {item.get("name") for item in json.loads(
        gh(["variable", "list", "-R", repo, "--json", "name"]) or "[]")}
    return names & set(WORKFLOWS.values())


def release_gate(gh: Gh, repo: str, gate: str, log: Callable[[str], None]) -> None:
    """Delete our gate (retrying, even across interrupts) and verify EVERY gate is absent by reread."""
    interrupted: BaseException | None = None
    verified = False
    for _attempt in range(3):
        try:
            gh(["variable", "delete", gate, "-R", repo])
        except DispatchError:
            pass  # an already-absent gate is fine; the reread below decides.
        except BaseException as error:  # noqa: BLE001 - finish cleanup, then re-raise the interrupt.
            interrupted = interrupted or error
        try:
            remaining = present_gates(gh, repo)
        except DispatchError:
            continue  # unverified (e.g. timed out); retry the bounded delete + reread.
        except BaseException as error:  # noqa: BLE001
            interrupted = interrupted or error
            continue
        verified = True
        if not remaining:
            log("all gate variables verified ABSENT")
            if interrupted is not None:
                raise interrupted
            return
        if gate not in remaining:
            raise DispatchError(f"gate(s) {sorted(remaining)} are set by another holder; clear manually")
    if not verified:
        raise DispatchError(f"could not verify {gate} is absent (gh failed); check and delete it manually now")
    raise DispatchError(f"{gate} is STILL SET after the run; delete it manually now")


def runs(gh: Gh, repo: str, workflow: str) -> list[dict]:
    return json.loads(gh([
        "run", "list", "-R", repo, "-w", workflow, "--limit", "50",
        "--json", "databaseId,headSha,event,status,createdAt",
    ]) or "[]")


def dispatch(workflow: str, reviewed_sha: str, stage: str | None = None,
             rollback_revision: str | None = None, *, read_kind: str | None = None,
             probe_revision: str | None = None, c4_exclude_deployments: str | None = None,
             repin_api_image: str | None = None, repin_candidate_revision: str | None = None,
             repin_canary_template_sha256: str | None = None, repo: str = REPOSITORY, gh: Gh = default_gh,
             sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
             bind_seconds: float = 120, timeout_seconds: float | None = None, poll_seconds: float = 15,
             log: Callable[[str], None] = lambda message: print(message, file=sys.stderr)) -> dict:
    fields = dispatch_inputs(workflow, reviewed_sha, stage, rollback_revision, read_kind,
                             probe_revision, c4_exclude_deployments, repin_api_image,
                             repin_candidate_revision, repin_canary_template_sha256)
    c4 = workflow == "hosted-gateway-release.yml" and stage in BUDGETED_STAGES
    if timeout_seconds is None:
        timeout_seconds = C4_TIMEOUT_SECONDS if c4 else 3600
    if (not math.isfinite(timeout_seconds) or timeout_seconds <= 0
            or c4 and timeout_seconds < C4_TIMEOUT_SECONDS):
        raise DispatchError("C4/repin require at least 10800 seconds; other timeouts must be positive and finite")
    gate = WORKFLOWS[workflow]
    held = present_gates(gh, repo)
    if held:
        raise DispatchError(f"{sorted(held)} already set; refusing to share or clear another holder's gate")
    existing = runs(gh, repo, workflow)
    if any(run.get("status") != "completed" for run in existing):
        raise DispatchError("a run of this workflow is still queued or in progress")
    seen = {run["databaseId"] for run in existing}
    result: dict = {"workflow": workflow, "run_id": None, "status": None, "conclusion": None}
    try:
        _hold_gate_for_one_run(gh, repo, workflow, gate, fields, reviewed_sha, seen, result,
                               sleep, clock, bind_seconds, timeout_seconds, poll_seconds, log, c4)
    except BaseException as error:
        if result["run_id"] is not None:
            log(f"stopped holding bound run {result['run_id']}; gate deletion does not stop it - "
                "inspect that run")
            if isinstance(error, DispatchError):
                error.run_id = result["run_id"]
        raise
    finally:
        release_gate(gh, repo, gate, log)
        result["gate_absent"] = True
    return result


def _hold_gate_for_one_run(gh: Gh, repo: str, workflow: str, gate: str, fields: list[str],
                           reviewed_sha: str, seen: set, result: dict, sleep, clock,
                           bind_seconds: float, timeout_seconds: float, poll_seconds: float,
                           log: Callable[[str], None], c4: bool = False) -> None:
    gh(["variable", "set", gate, "-R", repo, "--body", "true"])
    log(f"{gate} set for one dispatch")
    gh(["workflow", "run", workflow, "-R", repo, "--ref", "main", *fields])
    deadline = clock() + bind_seconds
    while True:
        new = [run for run in runs(gh, repo, workflow)
               if run["databaseId"] not in seen and run.get("event") == "workflow_dispatch"]
        if len(new) > 1:
            raise DispatchError("more than one new run appeared; refusing to guess which to hold")
        if new:
            if new[0].get("headSha") != reviewed_sha:
                raise DispatchError("the new run is not at the reviewed SHA")
            run_id = new[0]["databaseId"]
            break
        if clock() >= deadline:
            raise DispatchError("no new run appeared within the bind window")
        sleep(5)
    result["run_id"] = run_id
    log(f"bound to run {run_id}")
    deadline = clock() + (C4_QUEUE_SECONDS if c4 else timeout_seconds)
    release_started = False
    while True:
        view = json.loads(gh(["run", "view", str(run_id), "-R", repo,
                              "--json", "databaseId,status,conclusion,headSha" + (",jobs" if c4 else "")]))
        if view.get("databaseId") != run_id or view.get("headSha") != reviewed_sha:
            raise DispatchError("run view did not return the bound run")
        result["status"] = view.get("status")
        if view.get("status") == "completed":
            result["conclusion"] = view.get("conclusion")
            break
        if c4:
            jobs = view.get("jobs")
            if not isinstance(jobs, list) or any(not isinstance(job, dict) for job in jobs):
                raise DispatchError("C4 release job status is unavailable")
            release = [job for job in jobs if job.get("name") == "release"]
            if len(release) > 1 or release_started and not release:
                raise DispatchError("C4 release job status is ambiguous")
            if release:
                status = release[0].get("status")
                if status not in ("queued", "waiting", "pending", "in_progress", "completed"):
                    raise DispatchError("C4 release job status is unavailable")
                if not release_started and status in ("in_progress", "completed"):
                    release_started = True
                    deadline = clock() + timeout_seconds
                    log("C4 release job started; execution budget begins after queue/approval")
        if clock() >= deadline:
            raise DispatchError("bound run did not complete before the timeout")
        sleep(poll_seconds)


def _sigterm(_signum, _frame):
    raise KeyboardInterrupt("SIGTERM")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--workflow", required=True, choices=sorted(WORKFLOWS))
    parser.add_argument("--reviewed-sha", required=True)
    parser.add_argument("--stage", choices=STAGES)
    parser.add_argument("--rollback-revision")
    parser.add_argument("--probe-revision")
    parser.add_argument("--c4-exclude-deployments")
    parser.add_argument("--repin-api-image")
    parser.add_argument("--repin-candidate-revision")
    parser.add_argument("--repin-canary-template-sha256")
    parser.add_argument("--read-kind", choices=READ_KINDS)
    parser.add_argument("--repo", default=REPOSITORY)
    parser.add_argument("--timeout", type=float, default=None,
                        help="C4/repin: >=10800s from release job start; others: 3600s from binding")
    parser.add_argument("--gh-timeout", type=float, default=GH_TIMEOUT_SECONDS)
    args = parser.parse_args(argv)
    if not 0 < args.gh_timeout <= 300:
        parser.error("--gh-timeout must be in (0, 300] seconds")
    signal.signal(signal.SIGTERM, _sigterm)
    try:
        result = dispatch(args.workflow, args.reviewed_sha, args.stage, args.rollback_revision,
                          c4_exclude_deployments=args.c4_exclude_deployments,
                          repin_api_image=args.repin_api_image,
                          repin_candidate_revision=args.repin_candidate_revision,
                          repin_canary_template_sha256=args.repin_canary_template_sha256,
                          read_kind=args.read_kind, probe_revision=args.probe_revision, repo=args.repo, timeout_seconds=args.timeout,
                          gh=lambda gh_args: default_gh(gh_args, timeout=args.gh_timeout))
    except DispatchError as error:
        bound = f" (bound run {error.run_id} may still be running)" if error.run_id else ""
        print(f"refused: {error}{bound}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0 if result["conclusion"] == "success" else 2


if __name__ == "__main__":
    raise SystemExit(main())
