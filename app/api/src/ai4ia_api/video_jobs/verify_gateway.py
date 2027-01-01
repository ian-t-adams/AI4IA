"""Provider-free apps-gateway video proof: ``python -m ai4ia_api.video_jobs.verify_gateway``.

A one-shot operator CLI exec'd directly inside the secured API workload as
exactly ``python -m ai4ia_api.video_jobs.verify_gateway --run-ref <ref>
--confirm``. It has no HTTP route, no setting, no environment gate and nothing
runs at import: it is inert until that command is executed. It refuses before
any egress without the literal ``--confirm``, a valid non-secret ``--run-ref``
(no other argument, abbreviation or duplicate; bad arguments get one fixed
refusal line and nothing on stderr), an empty and valid packaged video-model
issuance, the strict apps lane and the packaged manifest's exact issued
``/ai4ia/v1`` base, and it uses only the API workload's existing apps-lane
configuration and workload identity. The gateway's own proof-only policy is the
remaining gate. This is not paid video: see ``contract.PROOF_SCOPE_NOTE``.

Steps, serial, stopping at the first that does not pass:
1. POST ``{}`` with a fresh UUIDv7 key: 204, no body, ``x-gw-video-state:
   verified`` and an ``x-gw-video-proof-id`` equal to the locally derived ID.
2. POST ``{}`` with the same key (refused locally if it is now over 120 s old):
   409 ``duplicate_submission``.
3. The shared key gate refuses a missing key locally; then POST ``{}`` without
   a key: 400 ``invalid_idempotency_key``.
Key freshness is checked before and again after awaiting the workload token;
a stale key is never sent or replaced. Every response must carry a UUID
``x-gw-request-id``. Only ``{}`` is ever sent:
no model, prompt or media, so nothing billable or paid can be requested and no
model is issued. No redirect is followed and nothing is retried or re-keyed.
A step whose final outcome is ``mismatch`` adds ``gatewayErrorCode`` only when the
reply is an exact gateway error whose (status, code) is one of
``contract.PROOF_REPORTABLE_ERRORS``. Step 1 also requires a valid gateway
request ID before either diagnostic can name an error.
When durable create-only image storage is already configured, the run-ref is
claimed before any request and a used one is refused; otherwise the operator
runs each run-ref once. Output is metadata only: never the key, proof ID,
token, body, environment or a URL.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal, Protocol

import httpx
from azure.core.exceptions import ClientAuthenticationError, HttpResponseError, ServiceRequestError, ServiceResponseError
from opentelemetry.instrumentation.utils import suppress_http_instrumentation

from . import contract
from .idempotency import StaleIdempotencyKey, is_canonical_uuid7, mint_idempotency_key, require_fresh

RUN_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_MAX_RESPONSE_BYTES = 4096
_TIMEOUT = 30.0
_BASE_SUFFIX = "/ai4ia/v1"
DATA_DIR = Path(__file__).resolve().parent.parent / "data"
ISSUED_VIDEO_MODELS_PATH = DATA_DIR / "apps_video_models.json"
_EMPTY_ISSUANCE = {"schemaVersion": 1, "models": []}

Outcome = Literal["pass", "mismatch", "error", "not_sent"]
RefusalCategory = Literal["unsupported_video_headers", "state_proof_body_required", "unknown"]
TokenProvider = Callable[[], Awaitable[str]]


class RunLedger(Protocol):
    async def claim_gateway_proof_run(self, run_ref: str, when: datetime) -> bool: ...
    async def close(self) -> None: ...


def proof_id(key: str) -> str:
    """Lowercase hex of the first 16 bytes of SHA-256(UTF-8 prefix + exact key)."""
    digest = hashlib.sha256(f"{contract.PROOF_ID_PREFIX}{key}".encode("utf-8")).digest()
    return digest[: contract.PROOF_ID_BYTES].hex()


def packaged_base_url() -> str:
    manifest = json.loads((DATA_DIR / "apps_gateway.json").read_text(encoding="utf-8"))
    return str(manifest["baseUrl"])


def _unique_members(pairs: list[tuple[str, object]]) -> dict[str, object]:
    if len({key for key, _ in pairs}) != len(pairs):
        raise ValueError("duplicate member")
    return dict(pairs)


def video_issuance_state() -> Literal["empty", "not_empty", "invalid"]:
    """The packaged video-model issuance must be exactly the empty contract."""
    try:
        value = json.loads(
            ISSUED_VIDEO_MODELS_PATH.read_bytes().decode("utf-8"), object_pairs_hook=_unique_members,
        )
    except (OSError, UnicodeDecodeError, ValueError):
        return "invalid"
    if (
        not isinstance(value, dict) or set(value) != set(_EMPTY_ISSUANCE)
        or type(value["schemaVersion"]) is not int or value["schemaVersion"] != 1
        or not isinstance(value["models"], list)
    ):
        return "invalid"
    return "empty" if value == _EMPTY_ISSUANCE else "not_empty"


@dataclass(frozen=True, slots=True)
class StepResult:
    step: int
    outcome: Outcome
    started_at: datetime
    completed_at: datetime
    http_status: int | None = None
    verified_header: bool | None = None
    proof_id_match: bool | None = None
    request_id_valid: bool | None = None
    gateway_request_id: str | None = None
    local_missing_key_refused: bool | None = None
    refusal_category: RefusalCategory | None = None
    gateway_error_code: str | None = None

    def public(self, run_ref: str) -> dict[str, Any]:
        return {
            "runRef": run_ref,
            "step": self.step,
            "outcome": self.outcome,
            "httpStatus": self.http_status,
            "verifiedHeader": self.verified_header,
            "proofIdMatch": self.proof_id_match,
            "requestIdValid": self.request_id_valid,
            "gatewayRequestId": self.gateway_request_id,
            "localMissingKeyRefused": self.local_missing_key_refused,
            **({"refusalCategory": self.refusal_category} if self.refusal_category else {}),
            **({"gatewayErrorCode": self.gateway_error_code} if self.gateway_error_code else {}),
            "startedAt": self.started_at.isoformat(),
            "completedAt": self.completed_at.isoformat(),
        }


@dataclass(frozen=True, slots=True)
class _Reply:
    status: int
    headers: httpx.Headers
    body: bytes | None  # None when the body exceeded the read bound


def _request_id(headers: httpx.Headers) -> str | None:
    value = headers.get(contract.GATEWAY_REQUEST_ID_HEADER)
    return value if value and contract.GATEWAY_REQUEST_ID_RE.fullmatch(value) else None


def _error_code(reply: _Reply) -> str | None:
    return contract.gateway_error_code(
        reply.headers.get("Content-Type"), reply.body, reply.headers.get(contract.ERROR_HEADER),
    )


def local_missing_key_refused(clock: Callable[[], datetime]) -> bool:
    """The shared key gate every keyed request passes refuses a missing key locally."""
    try:
        require_fresh("", clock())
    except StaleIdempotencyKey:
        return True
    return False


async def _send(client: httpx.AsyncClient, url: str, headers: dict[str, str]) -> _Reply:
    with suppress_http_instrumentation():
        async with client.stream(
            "POST", url, headers=headers, content=contract.PROOF_BODY,
            follow_redirects=False, timeout=_TIMEOUT,
        ) as response:
            data = bytearray()
            async for chunk in response.aiter_bytes():
                data.extend(chunk)
                if len(data) > _MAX_RESPONSE_BYTES:
                    return _Reply(response.status_code, response.headers, None)
            return _Reply(response.status_code, response.headers, bytes(data))


async def run_proof(
    base_url: str, token_provider: TokenProvider, client: httpx.AsyncClient, *,
    mint_key: Callable[[], str] = mint_idempotency_key,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> list[StepResult]:
    """Three serial steps; stops at the first step that does not pass."""
    url = f"{base_url.rstrip('/')}{contract.OPERATION_PATH}"
    key = mint_key()
    expected = proof_id(key)
    results: list[StepResult] = []

    async def step(number: int, *, with_key: bool, check: Callable[[_Reply], StepResult]) -> bool:
        started = clock()
        local_refusal: bool | None = None
        if not with_key:
            local_refusal = local_missing_key_refused(clock)
            if not local_refusal:
                results.append(StepResult(number, "mismatch", started, clock(), local_missing_key_refused=False))
                return False
        if with_key:
            try:
                if not is_canonical_uuid7(key):
                    raise StaleIdempotencyKey("not canonical")
                require_fresh(key, started)
            except (StaleIdempotencyKey, ValueError):
                results.append(StepResult(number, "not_sent", started, clock()))
                return False
        try:
            token = await token_provider()
        except Exception:  # noqa: BLE001 - credential detail is never surfaced
            results.append(StepResult(number, "not_sent", started, clock()))
            return False
        if not token or "\r" in token or "\n" in token:
            results.append(StepResult(number, "not_sent", started, clock()))
            return False
        if with_key:
            # Re-checked at the send boundary: the token await may have outlasted the key.
            try:
                require_fresh(key, clock())
            except StaleIdempotencyKey:
                results.append(StepResult(number, "not_sent", started, clock()))
                return False
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": contract.REQUEST_MEDIA_TYPE,
            "Accept": contract.ACCEPT_MEDIA_TYPE,
        }
        if with_key:
            headers[contract.IDEMPOTENCY_HEADER] = key
        try:
            reply = await _send(client, url, headers)
        except httpx.HTTPError:
            # Never retried: an uncertain send is reported, not repeated.
            results.append(StepResult(number, "error", started, clock()))
            return False
        result = check(reply)
        request_id = _request_id(reply.headers)
        # A missing or non-UUID gateway request ID fails the step.
        outcome: Outcome = result.outcome if request_id is not None else "mismatch"
        code = None
        if outcome == "mismatch" and (number != 1 or request_id is not None):
            code = _error_code(reply)
        category: RefusalCategory | None = None
        if number == 1 and reply.status == 400:
            category = code if code in ("unsupported_video_headers", "state_proof_body_required") else "unknown"
        reportable = code is not None and (reply.status, code) in contract.PROOF_REPORTABLE_ERRORS
        results.append(StepResult(
            number, outcome, started, clock(), http_status=reply.status,
            verified_header=result.verified_header, proof_id_match=result.proof_id_match,
            request_id_valid=request_id is not None, gateway_request_id=request_id,
            local_missing_key_refused=local_refusal, refusal_category=category,
            gateway_error_code=code if reportable else None,
        ))
        return outcome == "pass"

    def placeholder(outcome: Outcome, **values: Any) -> StepResult:
        now = clock()
        return StepResult(0, outcome, now, now, **values)

    def verified(reply: _Reply) -> StepResult:
        state = reply.headers.get(contract.PROOF_STATE_HEADER)
        is_verified = state == contract.PROOF_STATE_VERIFIED
        received = reply.headers.get(contract.PROOF_ID_HEADER) or ""
        matches = hmac.compare_digest(received.encode(), expected.encode())
        passed = reply.status == contract.PROOF_VERIFIED_STATUS and reply.body == b"" and is_verified and matches
        return placeholder("pass" if passed else "mismatch", verified_header=is_verified, proof_id_match=matches)

    def refused(status: int, code: str) -> Callable[[_Reply], StepResult]:
        def check(reply: _Reply) -> StepResult:
            passed = reply.status == status and _error_code(reply) == code
            return placeholder("pass" if passed else "mismatch")
        return check

    if await step(1, with_key=True, check=verified) and await step(
        2, with_key=True, check=refused(contract.PROOF_DUPLICATE_STATUS, contract.PROOF_DUPLICATE_ERROR),
    ):
        await step(3, with_key=False, check=refused(
            contract.PROOF_MISSING_KEY_STATUS, contract.PROOF_MISSING_KEY_ERROR,
        ))
    return results


def _emit(line: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(line, separators=(",", ":")) + "\n")


def _refuse(reason: str, run_ref: str | None = None) -> int:
    _emit({"runRef": run_ref, "result": "refused", "reason": reason})
    return 2


async def _execute(
    settings: Any, run_ref: str, *,
    binding: tuple[str, TokenProvider] | None, http_client: httpx.AsyncClient | None,
    ledger: RunLedger | None, mint_key: Callable[[], str], clock: Callable[[], datetime],
) -> int:
    gateway = None
    if binding is None:
        from ..gateway.client import ModelGatewayClient

        gateway = ModelGatewayClient(settings)
        try:
            binding = gateway.apps_video_jobs_binding()
        except RuntimeError:
            await gateway.close()
            return _refuse("apps_lane_unavailable", run_ref)
    try:
        base_url, token_provider = binding
        if base_url != packaged_base_url() or not base_url.endswith(_BASE_SUFFIX):
            return _refuse("base_not_issued", run_ref)
        ledger_state = "none"
        if ledger is not None:
            # Claimed before any egress, so a crash later still consumes the run-ref.
            try:
                claimed = await ledger.claim_gateway_proof_run(run_ref, clock())
            except HttpResponseError as exc:
                if exc.status_code == 403:
                    return _refuse("run_ref_ledger_denied", run_ref)
                if isinstance(exc, ClientAuthenticationError) or exc.status_code == 401:
                    return _refuse("run_ref_ledger_authentication", run_ref)
                return _refuse("run_ref_ledger_unavailable", run_ref)
            except (ServiceRequestError, ServiceResponseError, TimeoutError):
                return _refuse("run_ref_ledger_transport", run_ref)
            except Exception:  # noqa: BLE001 - storage detail is never printed
                return _refuse("run_ref_ledger_unavailable", run_ref)
            if not claimed:
                return _refuse("run_ref_used", run_ref)
            ledger_state = "claimed"
        client = http_client or httpx.AsyncClient(timeout=_TIMEOUT, follow_redirects=False, trust_env=False)
        try:
            results = await run_proof(base_url, token_provider, client, mint_key=mint_key, clock=clock)
        finally:
            if client is not http_client:
                await client.aclose()
    finally:
        if gateway is not None:
            await gateway.close()
    for result in results:
        _emit(result.public(run_ref))
    passed = len(results) == 3 and all(result.outcome == "pass" for result in results)
    _emit({
        "runRef": run_ref, "result": "pass" if passed else "fail", "steps": len(results),
        "runRefLedger": ledger_state,
    })
    return 0 if passed else 1


def _default_ledger(settings: Any) -> RunLedger | None:
    """The existing durable image Blob store when configured; nothing new is added."""
    if not getattr(settings, "image_blob_account_url", None):
        return None
    from ..images.artifacts import build_image_blob_store
    from .proof_ledger import GatewayProofRunLedger

    return GatewayProofRunLedger(build_image_blob_store(settings))


def parse_arguments(argv: list[str]) -> tuple[str | None, bool] | None:
    """Exactly ``--run-ref <ref>`` (or ``--run-ref=<ref>``) and the literal ``--confirm``.

    No abbreviation, help, duplicate or other argument; None means refuse with a
    fixed message, so no raw value is ever echoed to stdout or stderr.
    """
    run_ref: str | None = None
    confirm = False
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--confirm" and not confirm:
            confirm = True
        elif token == "--run-ref" and run_ref is None and index + 1 < len(argv):
            index += 1
            run_ref = argv[index]
        elif token.startswith("--run-ref=") and run_ref is None:
            run_ref = token[len("--run-ref="):]
        else:
            return None
        index += 1
    return run_ref, confirm


def main(
    argv: list[str] | None = None, *,
    settings_factory: Callable[[], Any] | None = None,
    binding: tuple[str, TokenProvider] | None = None,
    http_client: httpx.AsyncClient | None = None,
    ledger_factory: Callable[[Any], RunLedger | None] = _default_ledger,
    mint_key: Callable[[], str] = mint_idempotency_key,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> int:
    parsed = parse_arguments(sys.argv[1:] if argv is None else argv)
    if parsed is None:
        return _refuse("invalid_arguments")
    run_ref, confirm = parsed
    if run_ref is None or not RUN_REF_RE.fullmatch(run_ref):
        return _refuse("invalid_run_ref")
    if not confirm:
        return _refuse("confirm_required", run_ref)
    issuance = video_issuance_state()
    if issuance != "empty":
        return _refuse("video_issuance_not_empty" if issuance == "not_empty" else "video_issuance_invalid", run_ref)
    try:
        if settings_factory is None:
            from ..config import Settings

            settings_factory = Settings
        settings = settings_factory()
    except Exception:  # noqa: BLE001 - configuration detail is never printed
        return _refuse("configuration_invalid", run_ref)
    if not (settings.apps_gateway_enabled and settings.shared_gateway_strict):
        return _refuse("apps_lane_unavailable", run_ref)
    try:
        ledger = ledger_factory(settings)
    except Exception:  # noqa: BLE001 - storage detail is never printed
        return _refuse("run_ref_ledger_unavailable", run_ref)
    _emit({"runRef": run_ref, "result": "started"})

    async def run() -> int:
        try:
            return await _execute(
                settings, run_ref, binding=binding, http_client=http_client, ledger=ledger,
                mint_key=mint_key, clock=clock,
            )
        finally:
            if ledger is not None:
                await ledger.close()

    return asyncio.run(run())


if __name__ == "__main__":
    # Only the standalone process: SDK logging can contain identity and storage details.
    logging.disable(logging.CRITICAL)
    raise SystemExit(main())
