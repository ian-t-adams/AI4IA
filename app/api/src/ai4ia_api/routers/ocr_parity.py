"""Default-off, admin-only GR-1 OCR parity receipts (planetexpress-gateway#48).

``POST /api/admin/ocr-parity/receipt`` runs one fixed, server-allowlisted case
synchronously through the real ``ModelGatewayClient`` thin apps-lane OCR route
(or a fixed no-model gateway probe) and returns metadata-only receipts: digests
and lengths of the exact request/response bytes, gateway correlation IDs and
in-container monotonic timings. It never returns or logs document content,
markdown, base64, prompts, tokens or headers.

Registered only when ``AI4IA_OCR_PARITY_RECEIPT_ENABLED`` is true (startup also
requires the apps gateway, non-spoofable auth and the configured UAMI client
ID). There is no library/blob/search write, no retry, no fallback, and no
caller-selected URL, deployment, credential, identity or header. Every case may
run at most once per process, and model dispatches are capped at eight.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from ..auth.admin import require_admin
from ..auth.base import AuthenticatedUser
from ..gateway.client import (
    OCR_PARITY_UNKNOWN_DEPLOYMENT,
    ModelGatewayClient,
    ModelGatewayError,
)
from ..gateway.response_metadata import capture_gateway_response_metadata
from ..gateway.transport_recorder import TransportRecorder
from ..library.mistral_document import (
    MAX_MISTRAL_DOCUMENT_BYTES,
    MAX_MISTRAL_DOCUMENT_PAGES,
    pdf_page_count,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/admin", tags=["admin-ocr-parity"])

SCHEMA_VERSION = "ai4ia.ocr_parity.receipt/v1"
GA = "mistral-document-ai-2512"
OCR4 = "mistral-ocr-4-0"
MIB = 1024 * 1024
MAX_MODEL_DISPATCHES = 8
_MULTIPART_OVERHEAD = MIB
_FIXTURE_ID = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_PDF_MAGIC = b"%PDF-"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


@dataclass(frozen=True)
class _Fixture:
    media_type: str
    pages: int
    exact_bytes: int | None = None
    max_bytes: int | None = None


# Mirrors GR-1's fixture recipe; the documents themselves come only from the
# owner-approved private upload and are never generated or fetched here.
FIXTURES: dict[str, _Fixture] = {
    "pdf-small": _Fixture("application/pdf", 1, exact_bytes=4096),
    "pdf-10m": _Fixture("application/pdf", 10, exact_bytes=10 * MIB),
    "pdf-30m": _Fixture("application/pdf", 30, exact_bytes=30 * MIB),
    "image": _Fixture("image/png", 1, max_bytes=4096),
}
# Request label -> (fixture, receipt case labels and models dispatched together).
MODEL_CASES: dict[str, tuple[str, tuple[tuple[str, str], ...]]] = {
    "small": ("pdf-small", (("small", GA),)),
    "medium": ("pdf-10m", (("medium", GA),)),
    "near-limit": ("pdf-30m", (("near-limit", GA),)),
    "image": ("image", (("image", OCR4),)),
    "four": ("pdf-30m", (("four-1", GA), ("four-2", GA), ("four-3", OCR4), ("four-4", OCR4))),
}
# Probe label -> (fixed fixture id, whether a fixed OCR model is required, expected status).
PROBE_CASES: dict[str, tuple[str, bool, int | None]] = {
    "unknown_model_404": ("synthetic", False, 404),
    "valid_model_413": ("synthetic", True, 413),
    "slow_upload": ("synthetic", False, None),
    "client_abort": ("synthetic", False, None),
    "g4_metered": ("response-metered", True, 200),
    "g4_skipped": ("response-skipped", True, 200),
}
_PROBE_MODELS = frozenset({GA, OCR4})


class _Guard:
    """Per-process run-once claims and the model-dispatch cap (single replica)."""

    def __init__(self) -> None:
        self.claimed: set[str] = set()
        self.model_dispatches = 0


def _guard(request: Request) -> _Guard:
    guard = getattr(request.app.state, "ocr_parity_guard", None)
    if not isinstance(guard, _Guard):
        guard = _Guard()
        request.app.state.ocr_parity_guard = guard
    return guard


def _utc(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _ms(start: float | None, end: float | None) -> int | None:
    if start is None or end is None:
        return None
    return max(0, round((end - start) * 1000))


def _base(request: Request, case: str, fixture_id: str) -> dict[str, Any]:
    settings = request.app.state.settings
    safe_fixture = fixture_id if _FIXTURE_ID.fullmatch(fixture_id) else "invalid"
    revision = os.environ.get("CONTAINER_APP_REVISION") or None
    return {
        "schema_version": SCHEMA_VERSION,
        "case": case,
        "fixture_id": safe_fixture,
        "correlation_id": f"ocrparity-{safe_fixture}-{uuid.uuid4()}",
        "revision": revision if revision and _FIXTURE_ID.fullmatch(revision) else None,
        "caller_app_id": settings.api_identity_client_id,
    }


def _emit(receipts: list[dict[str, Any]], status: int) -> JSONResponse:
    for receipt in receipts:
        logger.info(
            "ocr_parity_receipt %s", json.dumps(receipt, sort_keys=True),
            extra={"ai4ia_ocr_parity_receipt": receipt},
        )
    return JSONResponse({"receipts": receipts}, status_code=status)


def _refuse(request: Request, case: str, fixture_id: str, status: int, reason: str) -> JSONResponse:
    now = time.time()
    receipt = {
        **_base(request, case, fixture_id),
        "outcome": "refused_predispatch",
        "refusal": reason,
        "attempts": 0,
        "utc_start": _utc(now),
        "utc_end": _utc(now),
        "e2e_ms_monotonic": 0,
    }
    return _emit([receipt], status)


def _transport(recorder: TransportRecorder, metadata: Any) -> dict[str, Any]:
    headers = metadata.headers if metadata.dispatches == 1 else {}
    multiple = metadata.dispatches > 1 or recorder.sends > 1
    return {
        "canonical_model": headers.get("x-gw-model"),
        "request_sha256": recorder.request_sha256,
        "request_bytes": recorder.request_bytes,
        "response_status": recorder.response_status,
        "response_sha256": recorder.response_sha256,
        "response_bytes": recorder.response_bytes,
        "response_content_encoding": recorder.response_content_encoding,
        "gateway_request_id": headers.get("x-gw-request-id"),
        "apim_request_id": headers.get("apim-request-id"),
        "gateway_partition": headers.get("x-gw-partition"),
        "attempts": "multiple" if multiple else (1 if recorder.sends else 0),
    }


def _markdown_counts(parsed: dict[str, Any]) -> tuple[int, int, int] | None:
    pages = parsed.get("pages")
    if not isinstance(pages, list):
        return None
    present = sum(1 for page in pages if isinstance(page, dict) and isinstance(page.get("markdown"), str))
    nonempty = sum(
        1 for page in pages
        if isinstance(page, dict) and isinstance(page.get("markdown"), str) and page["markdown"]
    )
    return len(pages), present, nonempty


def _classify(exc: BaseException, recorder: TransportRecorder) -> str:
    if recorder.sends == 0:
        return "refused_predispatch"
    if recorder.response_status is None or recorder.response_sha256 is None:
        return "unknown_outcome"
    if isinstance(exc, ModelGatewayError) and "malformed" in exc.detail:
        return "malformed"
    if recorder.response_status >= 400:
        return "gateway_error"
    return "unknown_outcome"


async def _model_dispatch(
    request: Request, gateway: ModelGatewayClient, *, case: str, fixture_id: str, model: str,
    deployment: str, data: bytes, fixture: _Fixture, input_sha256: str, group_start: float | None,
) -> dict[str, Any]:
    receipt = {
        **_base(request, case, fixture_id),
        "model_requested": model,
        "deployment": deployment,
        "input_sha256": input_sha256,
        "input_bytes": len(data),
        "input_media_type": fixture.media_type,
        "input_pages": fixture.pages,
        "method": "POST",
    }
    recorder = TransportRecorder()
    outcome = "ok"
    counts: tuple[int, int, int] | None = None
    with capture_gateway_response_metadata() as metadata:
        t0, wall0 = time.monotonic(), time.time()
        try:
            parsed = await gateway.analyze_document(
                deployment=deployment, data=data, content_type=fixture.media_type,
                correlation_id=receipt["correlation_id"], recorder=recorder,
            )
            counts = _markdown_counts(parsed)
            if counts is None:
                outcome = "malformed"
        except Exception as exc:  # noqa: BLE001 - classified into a metadata-only outcome
            outcome = _classify(exc, recorder)
        t_end = recorder.body_end_at if recorder.body_end_at is not None else time.monotonic()
        wall_end = wall0 + (t_end - t0)
        receipt.update(_transport(recorder, metadata))
    receipt.update({
        "pages_count": counts[0] if counts else None,
        "pages_markdown_present": counts[1] if counts else None,
        "pages_markdown_nonempty": counts[2] if counts else None,
        "outcome": outcome,
        "utc_start": _utc(wall0),
        "utc_end": _utc(wall_end),
        "e2e_ms_monotonic": _ms(t0, t_end),
        "build_ms": _ms(t0, recorder.dispatched_at),
        "dispatch_to_headers_ms": _ms(recorder.dispatched_at, recorder.headers_at),
        "body_read_ms": _ms(recorder.headers_at, recorder.body_end_at),
    })
    if group_start is not None:
        receipt["start_offset_ms"] = _ms(group_start, t0)
    return receipt


async def _probe(
    request: Request, gateway: ModelGatewayClient, *, case: str, fixture_id: str,
    model: str | None, expected: int | None,
) -> dict[str, Any]:
    kind_target = model if model is not None else OCR_PARITY_UNKNOWN_DEPLOYMENT
    receipt = {
        **_base(request, case, fixture_id),
        "model_requested": kind_target,
        "deployment": kind_target,
        "method": "GET" if case.startswith("g4_") else "POST",
    }
    recorder = TransportRecorder()
    outcome = "ok"
    abandoned = False
    with capture_gateway_response_metadata() as metadata:
        t0, wall0 = time.monotonic(), time.time()
        try:
            response = await gateway.ocr_parity_probe(kind=case, canonical=model, recorder=recorder)
            abandoned = response is None
            if abandoned:
                outcome = "unknown_outcome"
            elif response is not None and response.status_code >= 400:
                outcome = "gateway_error"
        except Exception as exc:  # noqa: BLE001 - classified into a metadata-only outcome
            outcome = _classify(exc, recorder)
            # An early gateway rejection whose status line was read but whose body
            # then broke (e.g. a close during a 42 MiB upload) is still that status;
            # the missing response hash stays null. No status line stays unknown.
            if outcome == "unknown_outcome" and (recorder.response_status or 0) >= 400:
                outcome = "gateway_error"
        t_end = recorder.body_end_at if recorder.body_end_at is not None else time.monotonic()
        receipt.update(_transport(recorder, metadata))
    if expected is None:
        recovered = gateway.ocr_parity_route_ready(GA)
        receipt["recovered"] = recovered
        expectation_met = recovered and outcome != "refused_predispatch"
    else:
        expectation_met = recorder.response_status == expected
    receipt.update({
        "outcome": outcome,
        "abandoned": abandoned,
        "expectation_met": expectation_met,
        "utc_start": _utc(wall0),
        "utc_end": _utc(wall0 + (t_end - t0)),
        "e2e_ms_monotonic": _ms(t0, t_end),
        "build_ms": _ms(t0, recorder.dispatched_at),
        "dispatch_to_headers_ms": _ms(recorder.dispatched_at, recorder.headers_at),
        "body_read_ms": _ms(recorder.headers_at, recorder.body_end_at),
    })
    return receipt


@router.post("/ocr-parity/receipt")
async def ocr_parity_receipt(
    request: Request, _admin: AuthenticatedUser = Depends(require_admin),
) -> JSONResponse:
    gateway: ModelGatewayClient = request.app.state.gateway
    guard = _guard(request)
    declared = request.headers.get("content-length")
    if declared is None or not declared.isdigit():
        return _refuse(request, "unknown", "invalid", 411, "content_length_required")
    if int(declared) > MAX_MISTRAL_DOCUMENT_BYTES + _MULTIPART_OVERHEAD:
        return _refuse(request, "unknown", "invalid", 413, "too_large")
    async with request.form(max_files=1, max_fields=4) as form:
        fields = {key: value for key, value in form.items() if isinstance(value, str)}
        upload = form.get("file")
        upload = None if isinstance(upload, str) else upload
        case = fields.get("case", "")
        fixture_id = fields.get("fixture_id", "")
        if case in PROBE_CASES:
            return await _run_probe(request, gateway, guard, case, fixture_id, fields, upload is not None)
        if case not in MODEL_CASES:
            return _refuse(request, "unknown", fixture_id, 422, "unknown_case")
        fixture_name, dispatches = MODEL_CASES[case]
        fixture = FIXTURES[fixture_name]
        if fixture_id != fixture_name:
            return _refuse(request, case, fixture_id, 422, "fixture_mismatch")
        if "model" in fields:
            return _refuse(request, case, fixture_id, 422, "model_is_fixed")
        expected = fields.get("expected_sha256", "")
        if not _SHA256.fullmatch(expected):
            return _refuse(request, case, fixture_id, 422, "expected_sha256_invalid")
        if upload is None:
            return _refuse(request, case, fixture_id, 422, "file_required")
        data = await upload.read(MAX_MISTRAL_DOCUMENT_BYTES + 1)
    if len(data) > MAX_MISTRAL_DOCUMENT_BYTES:
        return _refuse(request, case, fixture_id, 413, "too_large")
    input_sha256 = hashlib.sha256(data).hexdigest()
    if input_sha256 != expected:
        return _refuse(request, case, fixture_id, 422, "sha256_mismatch")
    size_ok = (
        len(data) == fixture.exact_bytes if fixture.exact_bytes is not None
        else 0 < len(data) <= (fixture.max_bytes or 0)
    )
    if not size_ok:
        return _refuse(request, case, fixture_id, 422, "size_mismatch")
    if fixture.media_type == "application/pdf":
        if not data.startswith(_PDF_MAGIC):
            return _refuse(request, case, fixture_id, 422, "media_type_mismatch")
        try:
            pages = await asyncio.to_thread(pdf_page_count, data)
        except ValueError:
            return _refuse(request, case, fixture_id, 422, "pdf_unreadable")
        if pages > MAX_MISTRAL_DOCUMENT_PAGES or pages != fixture.pages:
            return _refuse(request, case, fixture_id, 422, "page_mismatch")
    elif not data.startswith(_PNG_MAGIC):
        return _refuse(request, case, fixture_id, 422, "media_type_mismatch")
    catalog = request.app.state.catalog
    targets: list[tuple[str, str, str]] = []
    for label, model in dispatches:
        if not gateway.ocr_parity_route_ready(model):
            return _refuse(request, case, fixture_id, 409, "shared_route_unavailable")
        try:
            deployment = catalog.resolve_deployment(model).deploymentName
        except Exception:  # noqa: BLE001 - any resolution failure refuses before dispatch
            return _refuse(request, case, fixture_id, 409, "shared_route_unavailable")
        if deployment != model:
            return _refuse(request, case, fixture_id, 409, "shared_route_unavailable")
        targets.append((label, model, deployment))
    if case in guard.claimed:
        return _refuse(request, case, fixture_id, 409, "case_already_run")
    if guard.model_dispatches + len(targets) > MAX_MODEL_DISPATCHES:
        return _refuse(request, case, fixture_id, 409, "model_dispatch_cap")
    guard.claimed.add(case)
    guard.model_dispatches += len(targets)
    group_start = time.monotonic() if len(targets) > 1 else None
    receipts = await asyncio.gather(*(
        _model_dispatch(
            request, gateway, case=label, fixture_id=fixture_id, model=model,
            deployment=deployment, data=data, fixture=fixture, input_sha256=input_sha256,
            group_start=group_start,
        )
        for label, model, deployment in targets
    ))
    return _emit(list(receipts), 200)


async def _run_probe(
    request: Request, gateway: ModelGatewayClient, guard: _Guard, case: str, fixture_id: str,
    fields: dict[str, str], has_file: bool,
) -> JSONResponse:
    fixed_fixture, needs_model, expected = PROBE_CASES[case]
    if fixture_id != fixed_fixture:
        return _refuse(request, case, fixture_id, 422, "fixture_mismatch")
    if has_file or "expected_sha256" in fields:
        return _refuse(request, case, fixture_id, 422, "probe_takes_no_input")
    model = fields.get("model")
    if needs_model:
        if model not in _PROBE_MODELS:
            return _refuse(request, case, fixture_id, 422, "model_not_allowlisted")
        assert model is not None
        if not gateway.ocr_parity_route_ready(model):
            return _refuse(request, case, fixture_id, 409, "shared_route_unavailable")
    elif model is not None:
        return _refuse(request, case, fixture_id, 422, "probe_takes_no_model")
    elif not gateway.ocr_parity_route_ready(GA):
        return _refuse(request, case, fixture_id, 409, "shared_route_unavailable")
    if case in guard.claimed:
        return _refuse(request, case, fixture_id, 409, "case_already_run")
    guard.claimed.add(case)
    receipt = await _probe(
        request, gateway, case=case, fixture_id=fixture_id, model=model, expected=expected,
    )
    return _emit([receipt], 200)
