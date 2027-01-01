"""Apps-lane video contract pieces used by the proof CLI: offline fixtures only."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from ai4ia_api.gateway.client import ModelGatewayClient
from ai4ia_api.library.blob_store import AzureBlobStore, InMemoryBlobStore
from ai4ia_api.video_jobs import contract
from ai4ia_api.video_jobs.idempotency import (
    StaleIdempotencyKey,
    is_canonical_uuid7,
    key_timestamp,
    mint_idempotency_key,
    require_fresh,
)
from ai4ia_api.video_jobs.verify_gateway import packaged_base_url
from tests.conftest import make_settings
from tests.test_video_gateway_proof import _apps_settings

def _uuid7_at(when: datetime) -> str:
    millis = f"{int(when.timestamp() * 1000):012x}"
    return f"{millis[:8]}-{millis[8:]}-7abc-8def-0123456789ab"


# --- Processing notice -----------------------------------------------------

# The exact wording the excluded paid-video route carried; any future paid
# submission must show it and record explicit per-user opt-in first.
_NOTICE = (
    "Video generation is processed by Fal, a third-party provider outside Microsoft, "
    "under its own commercial terms. Your text prompt is sent to Fal through the AI4IA "
    "gateway; do not include personal or confidential information. Text only: no "
    "images, files, audio, video or links are accepted."
)


def test_paid_video_processing_notice_is_preserved_verbatim():
    assert contract.PAID_VIDEO_PROCESSING_NOTICE == _NOTICE


def test_proof_is_distinguished_from_paid_video():
    note = contract.PROOF_SCOPE_NOTE
    assert "({})" in note and "no prompt" in note and "nothing is sent to Fal" in note
    assert contract.PROOF_BODY == b"{}"


# --- Idempotency key -------------------------------------------------------


def test_minted_keys_are_fresh_unique_canonical_lowercase_uuid7():
    keys = [mint_idempotency_key() for _ in range(50)]
    assert len(set(keys)) == 50
    for key in keys:
        assert key == key.lower() and is_canonical_uuid7(key)
        assert key[14] == "7" and key[19] in "89ab"  # version nibble and RFC variant bits 10
        assert abs((datetime.now(timezone.utc) - key_timestamp(key)).total_seconds()) < 60


@pytest.mark.parametrize("value", [
    "", "01890000-0000-4000-8000-000000000000", "01890000-0000-7000-c000-000000000000",
    "01890000-0000-7000-8000-00000000000A", "0189000000007000800000000000000a",
])
def test_non_canonical_or_wrong_version_variant_keys_are_refused(value):
    assert not is_canonical_uuid7(value)
    with pytest.raises(StaleIdempotencyKey):
        require_fresh(value, datetime(2026, 12, 22, tzinfo=timezone.utc))


@pytest.mark.parametrize(("offset", "fresh"), [
    (timedelta(seconds=-120), True), (timedelta(seconds=-121), False),
    (timedelta(seconds=30), True), (timedelta(seconds=31), False),
])
def test_key_age_window(offset, fresh):
    now = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
    key = _uuid7_at(now + offset)
    if fresh:
        require_fresh(key, now)
    else:
        with pytest.raises(StaleIdempotencyKey):
            require_fresh(key, now)


# --- Gateway error shape ---------------------------------------------------

_CODE = b'{"error":{"code":"duplicate_submission"}}'


@pytest.mark.parametrize("content_type", ["application/json", "application/json; charset=utf-8",
                                          "Application/JSON;Charset=UTF-8"])
def test_exact_gateway_error_is_recognized(content_type):
    assert contract.gateway_error_code(content_type, _CODE, "duplicate_submission") == "duplicate_submission"


@pytest.mark.parametrize(("content_type", "body", "header"), [
    ("application/json", _CODE, None),
    ("application/json", _CODE, "other"),
    ("application/problem+json", _CODE, "duplicate_submission"),
    ("application/json; charset=latin-1", _CODE, "duplicate_submission"),
    ("application/json; charset=utf-8; x=y", _CODE, "duplicate_submission"),
    (None, _CODE, "duplicate_submission"),
    ("application/json", b'{"error":"duplicate_submission"}', "duplicate_submission"),
    ("application/json", b'{"error":{"code":"duplicate_submission"},"x":1}', "duplicate_submission"),
    ("application/json", b'{"error":{"code":"duplicate_submission","message":"x"}}', "duplicate_submission"),
    ("application/json", b'{"error":{"code":"x","code":"duplicate_submission"}}', "duplicate_submission"),
    ("application/json", b"\xff", "duplicate_submission"),
    ("application/json", None, "duplicate_submission"),
    ("application/json", b" " * (contract.MAX_ERROR_JSON_BYTES + 1), "duplicate_submission"),
])
def test_any_other_error_shape_is_not_a_gateway_error(content_type, body, header):
    assert contract.gateway_error_code(content_type, body, header) is None


# --- Create-only blob write (run-ref ledger) --------------------------------


def test_in_memory_create_is_create_only():
    blob = InMemoryBlobStore()

    async def run():
        assert await blob.create("a.json", b"1") is True
        assert await blob.create("a.json", b"2") is False
        assert await blob.get("a.json") == b"1"

    asyncio.run(run())


def test_azure_create_is_single_attempt_if_none_match_and_false_when_present():
    from azure.core.exceptions import ResourceExistsError

    calls: list[dict] = []

    class Blob:
        async def upload_blob(self, data, **kwargs):
            calls.append(kwargs)
            if len(calls) > 1:
                raise ResourceExistsError("synthetic")

    class Service:
        def get_blob_client(self, container, blob):
            return Blob()

    store = AzureBlobStore("https://synthetic.blob.core.windows.net", "c", service_client=Service(), credential=object())

    async def run():
        assert await store.create("a.json", b"1", "application/json") is True
        assert await store.create("a.json", b"1", "application/json") is False

    asyncio.run(run())
    assert all(call["overwrite"] is False and call["retry_total"] == 0 for call in calls)


# --- Workload binding ------------------------------------------------------


def test_binding_is_the_packaged_issued_base_and_the_existing_lane_token():
    async def token():
        return "synthetic"

    async def run():
        gateway = ModelGatewayClient(_apps_settings(), shared_gateway_token_provider=token)
        try:
            base, provider = gateway.apps_video_jobs_binding()
            assert base == packaged_base_url() and base.endswith("/ai4ia/v1")
            assert callable(provider)
        finally:
            await gateway.close()

    asyncio.run(run())


@pytest.mark.parametrize("flag", ["_apps_gateway", "_strict"])
def test_binding_refuses_when_a_lane_flag_is_off_even_with_a_manifest(flag):
    async def token():
        return "synthetic"

    async def run():
        gateway = ModelGatewayClient(_apps_settings(), shared_gateway_token_provider=token)
        try:
            assert gateway.apps_video_jobs_binding()[0] == packaged_base_url()
            setattr(gateway, flag, False)
            with pytest.raises(RuntimeError, match="unavailable"):
                gateway.apps_video_jobs_binding()
        finally:
            await gateway.close()

    asyncio.run(run())


def test_binding_refuses_off_the_strict_apps_lane():
    async def run():
        gateway = ModelGatewayClient(make_settings())
        try:
            with pytest.raises(RuntimeError, match="unavailable"):
                gateway.apps_video_jobs_binding()
        finally:
            await gateway.close()

    asyncio.run(run())
