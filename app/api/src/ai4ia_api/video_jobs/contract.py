"""The ONE place holding the apps-gateway video-job binding.

Confirmed by the gateway owner for this default-off source only; no model,
name or price is issued here. Paths are relative to the existing issued apps
base (``AppsGatewayManifest.base_url``, ending in ``/ai4ia/v1``); no host is
hardcoded.
"""
from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..gateway.media_attribution import MediaFeature

# Required processing notice for paid video, preserved verbatim. The server
# requires explicit consent for each paid submission, including member jobs.
# The provider-free proof below sends no prompt and is not paid video.
PAID_VIDEO_PROCESSING_NOTICE = (
    "Video generation is processed by Fal, a third-party provider outside Microsoft, "
    "under its own commercial terms. Your text prompt is sent to Fal through the AI4IA "
    "gateway; do not include personal or confidential information. Text only: no "
    "images, files, audio, video or links are accepted."
)
PROOF_SCOPE_NOTE = (
    "The provider-free gateway proof sends only an empty JSON object ({}): no prompt, "
    "model, media or user data, and nothing is sent to Fal."
)

# Operations (relative to the apps base).
OPERATION_PATH = "/video/jobs"


def status_path(job_id: str) -> str:
    return f"{OPERATION_PATH}/{job_id}"

# Request.
IDEMPOTENCY_HEADER = "Idempotency-Key"
IDEMPOTENCY_MAX_AGE_SECONDS = 120
IDEMPOTENCY_MAX_FUTURE_SKEW_SECONDS = 30
REQUEST_MEDIA_TYPE = "application/json"
ACCEPT_MEDIA_TYPE = "application/json"
MAX_ERROR_JSON_BYTES = 4096
# UTF-8 JSON submit body, sent with a positive Content-Length no larger than this.
MAX_REQUEST_BYTES = 8192
MAX_PROMPT_UNITS = 1000  # UTF-16 code units

# Job responses: exactly {id, model, status} as JSON, with Retry-After.
SUBMIT_ACCEPTED = 202
# Only a signed qualification POST can report these exact HTTP 400 refusals.
QUALIFICATION_SUBMIT_ERRORS = frozenset({
    "unexpected_query_parameter", "unsupported_framing", "length_required", "length_mismatch",
    "invalid_idempotency_key", "invalid_json_body", "invalid_video_profile", "unsupported_video_headers",
})
STATUS_OK = 200
JOB_FIELDS = frozenset({"id", "model", "status"})
JOB_MEDIA_TYPE = "application/json"
# Gateway job handles (never provider IDs): exactly 32 lowercase hex characters.
JOB_ID_RE = re.compile(r"^[0-9a-f]{32}$")
GATEWAY_STATUSES = frozenset({"queued", "in_progress", "succeeded", "failed", "expired"})
MIN_POLL_SECONDS = 5
MAX_WAIT_SECONDS = 10 * 60
JOB_LIFETIME_SECONDS = 15 * 60
MAX_JOB_JSON_BYTES = 4096
# Status codes with a defined meaning on GET status.
NOT_FOUND, NOT_READY, GONE = 404, 409, 410
# A private qualification attempt never changes this reviewed per-model permit.
QUALIFIED_MODELS: frozenset[str] = frozenset()
MAX_CONTENT_BYTES = 33_554_432
CONTENT_TIMEOUT_SECONDS = 45
CONTENT_MEDIA_TYPE = "video/mp4"
DUPLICATE_SUBMISSION_ERROR = "duplicate_submission"

# Approved paid pilot: at most one submission per model id and three in total
# across the release, even across all five. With no operator allowance, zero.
PAID_MAX_PER_MODEL = 1
PAID_MAX_TOTAL = 3

# Default-off member access never uses the release ledger above; every member
# send carries all three v2.1 labels and the gateway enforces its own rate.
MEMBER_FEATURES: frozenset[MediaFeature] = frozenset({"video-create", "video-status", "video-content"})

# Provider-free gateway proof (verify_gateway CLI only; never a user route).
PROOF_BODY = b"{}"
PROOF_ID_PREFIX = "ai4ia:video:v1:"
PROOF_ID_BYTES = 16
PROOF_VERIFIED_STATUS = 204
PROOF_STATE_HEADER = "x-gw-video-state"
PROOF_STATE_VERIFIED = "verified"
PROOF_ID_HEADER = "x-gw-video-proof-id"
PROOF_DUPLICATE_STATUS = 409
PROOF_DUPLICATE_ERROR = "duplicate_submission"
PROOF_MISSING_KEY_STATUS = 400
PROOF_MISSING_KEY_ERROR = "invalid_idempotency_key"
# Exact (status, code) pairs for gatewayErrorCode, separate from step 1's refusalCategory.
PROOF_REPORTABLE_ERRORS = frozenset({
    (400, "unsupported_video_headers"),
    (PROOF_MISSING_KEY_STATUS, PROOF_MISSING_KEY_ERROR),
    (PROOF_DUPLICATE_STATUS, PROOF_DUPLICATE_ERROR),
})
# The gateway's request correlation (the APIM RequestId), required to be a UUID.
GATEWAY_REQUEST_ID_HEADER = "x-gw-request-id"
GATEWAY_REQUEST_ID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

# Gateway errors: Content-Type exactly application/json (optionally
# "; charset=utf-8"), body exactly {"error":{"code":"<code>"}} and an
# x-gw-error header equal to that code. Every other shape is not a gateway error.
ERROR_HEADER = "x-gw-error"
_ERROR_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_CHARSET_RE = re.compile(r"charset=utf-8", re.IGNORECASE)


def is_error_media_type(value: str | None) -> bool:
    if value is None:
        return False
    parts = [part.strip() for part in value.split(";")]
    if parts[0].lower() != "application/json":
        return False
    return len(parts) == 1 or (len(parts) == 2 and bool(_CHARSET_RE.fullmatch(parts[1])))


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate member")
    return dict(pairs)


def gateway_error_code(content_type: str | None, body: bytes | None, error_header: str | None) -> str | None:
    """The code of an exact gateway error response, else None."""
    if body is None or len(body) > MAX_ERROR_JSON_BYTES or not is_error_media_type(content_type):
        return None
    try:
        payload = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(payload, dict) or set(payload) != {"error"}:
        return None
    error = payload["error"]
    if not isinstance(error, dict) or set(error) != {"code"}:
        return None
    code = error["code"]
    if not isinstance(code, str) or not _ERROR_CODE_RE.fullmatch(code) or error_header != code:
        return None
    return code
