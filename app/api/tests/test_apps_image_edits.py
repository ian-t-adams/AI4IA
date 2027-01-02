"""Offline apps image-edit interoperability. No operation is issued by these tests."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import zlib

import httpx
import pytest

from ai4ia_api.catalog import load_catalog
from ai4ia_api.gateway.client import ModelGatewayClient, ModelGatewayError
from ai4ia_api.gateway.image_edits import (
    ImageEditRequestError,
    ImageEditResponseError,
    encode_image_edit,
    image_edit_headers,
    read_image_edit,
)
from ai4ia_api.images.source import build_region_mask
from tests.image_edit_fixtures import _chunk, png_bytes
from tests.test_apps_gateway import _packaged_ocr_token, _packaged_settings

# Owner's exact black-square vector, independent of local zlib compression versions.
SOURCE = (
    bytes.fromhex("89504e470d0a1a0a0000000d4948445200000400000004000802000000f07fbcd4"
                  "00000c004944415478daedc1010d000000c2a0f74f6d0e37a0")
    + bytes(3049) + bytes.fromhex("3e0d06d00001e2ad8e2a0000000049454e44ae426082")
)
PROMPT = "Add one small white circle in the center of the black square."
RESULT = base64.b64encode(png_bytes(1024, 1024, seed=0x22)).decode("ascii")
ENVELOPE = {"created": 1800000000, "data": [{"b64_json": RESULT}]}
BODY = json.dumps(ENVELOPE).encode()
USAGE = {
    "input_tokens": 10, "output_tokens": 20, "total_tokens": 30,
    "input_tokens_details": {"image_tokens": 6, "text_tokens": 4},
}
MODEL = "gpt-image-1-5"
PARENT = "00-dcba77b8e66443a18b1f24a67c9f4708-1484a0cb0da84dfc-01"
EVIDENCE = {
    "cache-control": "no-store", "traceparent": PARENT, "x-gw-trace-id": PARENT.split("-")[1],
    "x-gw-request-id": "dcba77b8-e664-43a1-8b1f-24a67c9f4708",
    "apim-request-id": "1484a0cb-0da8-4dfc-a6c4-a85a1817a914",
    "x-gw-partition": "ai4ia", "x-gw-model": MODEL, "x-gw-operation": "images/edits",
    "x-gw-attempts": "1", "x-gw-qualification": "candidate-not-qualified",
    "x-gw-feature": "image-edit", "x-gw-cost-status": "unpriced", "x-gw-cost-reason": "no-binding",
}


async def test_generation_grant_does_not_dispatch_candidate_edits():
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json=ENVELOPE)

    settings = _packaged_settings(image_editing_enabled=True, image_generation_enabled=True)
    catalog = settings.gateway_consumer_catalog(load_catalog())
    assert not settings.image_editing_enabled
    assert not catalog.for_deployment(MODEL).imageEditing
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        client = ModelGatewayClient(settings, http, shared_gateway_token_provider=_packaged_ocr_token)
        with pytest.raises(ModelGatewayError):
            await client.edit_image(
                deployment=MODEL, prompt="Blue", image=SOURCE, image_content_type="image/png",
                size="1024x1024", quality="low",
            )
        assert not requests
        await client.generate_image(deployment=MODEL, prompt="Blue", size="1024x1024")
    (request,) = requests
    assert request.url.path.endswith("/images/generations") and not request.url.query
    assert json.loads(request.content)["model"] == MODEL


def test_edit_wire_matches_independent_owner_vector():
    body = encode_image_edit(prompt=PROMPT, image=SOURCE)
    assert len(body) == 3638
    assert hashlib.sha256(body).hexdigest() == "075130103c998130caf0c3a5a1387054c4a527ffcb9d6cc747903c6325fccc6f"
    headers = image_edit_headers(body)
    trace = headers.pop("traceparent")
    assert re.fullmatch(r"00-[0-9a-f]{32}-[0-9a-f]{16}-01", trace)
    assert image_edit_headers(body)["traceparent"] != trace
    assert headers == {
        "Content-Type": "multipart/form-data; boundary=ai4ia-image-edit-v1",
        "Accept": "application/json", "Accept-Encoding": "identity",
        "Content-Length": "3638", "x-gw-feature": "image-edit",
    }
    # A grammar-valid alternate body, even one of the same size, is not the approved vector.
    for other in (
        encode_image_edit(prompt=PROMPT.replace("white", "green"), image=SOURCE),
        encode_image_edit(prompt="Blue", image=png_bytes(1024, 1024)),
    ):
        with pytest.raises(ImageEditRequestError):
            image_edit_headers(other)


def test_exact_prompt_grammar_no_trimming_or_echo():
    for prompt in (
        "", " ", "a" * 4001, "x\n", "\tcat", "x\x7f", "\u00e9", "HTTPS://example.org",
        "test.org", "xy:z", "a/b", " a", "1 circle", "x..", "ai4ia-image-edit-v1",
    ):
        with pytest.raises(ImageEditRequestError) as caught:
            encode_image_edit(prompt=prompt, image=SOURCE)
        if len(prompt) > 4:
            assert prompt not in str(caught.value)
    assert b"\r\nX, 1-3.\r\n" in encode_image_edit(prompt="X, 1-3.", image=SOURCE)
    assert encode_image_edit(prompt="x" * 4000, image=SOURCE)


def _with_data(*parts: bytes) -> bytes:
    return SOURCE[:33] + b"".join(_chunk(b"IDAT", part) for part in parts) + SOURCE[-12:]


def _sized_png(size: int) -> bytes:
    # Empty stored blocks add 5 bytes, splitting IDAT adds 12; neither changes pixels.
    padding = size - len(SOURCE)
    splits = next(n for n in range(5) if (padding - 12 * n) % 5 == 0)
    blocks = (padding - 12 * splits) // 5
    stream = SOURCE[41:43] + b"\x00\x00\x00\xff\xff" * blocks + SOURCE[43:-16]
    result = _with_data(*(stream[i:i + 1] for i in range(splits)), stream[splits:])
    assert len(result) == size
    return result


async def test_compressed_byte_limits_independent_of_pixel_dimensions():
    assert encode_image_edit(prompt="Blue", image=_sized_png(1_000_000))
    with pytest.raises(ImageEditRequestError):
        encode_image_edit(prompt="Blue", image=_sized_png(1_000_001))
    limit = 5 * 1024 * 1024
    for size in (limit, limit + 1):
        encoded = base64.b64encode(_sized_png(size)).decode("ascii")
        body = json.dumps({**ENVELOPE, "data": [{"b64_json": encoded}]}).encode()
        if size == limit:
            assert await _read(_response(Reply(body)))
        else:
            with pytest.raises(ImageEditResponseError):
                await _read(_response(Reply(body)))


def test_chunk_and_inflate_bounds_with_valid_crcs():
    compressed = SOURCE[41:-16]
    raw = bytes(3_146_752)
    pieces = [compressed[i:i + 1] for i in range(127)]
    assert encode_image_edit(prompt="X", image=_with_data(*pieces, compressed[127:]))
    for image in (
        _with_data(*pieces, compressed[127:128], compressed[128:]),
        _with_data(b"", compressed), _with_data(compressed + zlib.compress(b"")),
        _with_data(compressed[:-1]), _with_data(zlib.compress(raw + b"x")),
        _with_data(zlib.compress(raw[:-1])), _with_data(zlib.compress(b"\x05" + raw[1:])),
        SOURCE[:33] + _chunk(b"tEXt", b"a\x00b") + SOURCE[33:],
    ):
        with pytest.raises(ImageEditRequestError):
            encode_image_edit(prompt="X", image=image)


@pytest.mark.parametrize("image", [
    b"\xff\xd8\xff", png_bytes(1024, 1023), SOURCE[:-1], SOURCE + b"x",
    SOURCE[:50] + bytes([SOURCE[50] ^ 1]) + SOURCE[51:],
])
def test_refuse_nonconforming_sources(image):
    with pytest.raises(ImageEditRequestError):
        encode_image_edit(prompt="Blue", image=image)
    assert encode_image_edit(prompt="Blue", image=SOURCE)


class Reply(httpx.AsyncByteStream):
    def __init__(self, *chunks: bytes):
        self.chunks = chunks
        self.reads = 0

    async def __aiter__(self):
        for chunk in self.chunks:
            self.reads += 1
            yield chunk


def _response(stream: Reply, **headers: str) -> httpx.Response:
    return httpx.Response(200, headers={
        "Content-Type": "application/json", "Content-Length": str(sum(map(len, stream.chunks))),
        **EVIDENCE, **headers,
    }, stream=stream)


async def _read(response: httpx.Response, *, parent: str = PARENT):
    return await read_image_edit(response, expected_model=MODEL, traceparent=parent)


async def test_reply_requires_singleton_evidence_before_body_or_pixel_inspection():
    for name, value in EVIDENCE.items():
        for change in ("omit", "duplicate", "mismatch"):
            stream = Reply(BODY)
            response = _response(stream)
            if change == "omit":
                del response.headers[name]
            elif change == "duplicate":
                response.headers = httpx.Headers([*response.headers.multi_items(), (name, value)])
            else:
                response.headers[name] = "unexpected"
            with pytest.raises(ImageEditResponseError):
                await _read(response)
            assert stream.reads == 0
    with pytest.raises(ImageEditResponseError):
        await read_image_edit(_response(Reply(BODY)), expected_model="another-model", traceparent=PARENT)
    assert await _read(_response(Reply(BODY))) == ENVELOPE


async def test_reply_ids_are_canonical_and_trace_echo_is_bound_to_the_original_request():
    for name in ("x-gw-request-id", "apim-request-id"):
        for value in (EVIDENCE[name].upper(), "00000000-0000-0000-0000-000000000000"):
            with pytest.raises(ImageEditResponseError):
                await _read(_response(Reply(BODY), **{name: value}))
    other = image_edit_headers(encode_image_edit(prompt=PROMPT, image=SOURCE))["traceparent"]
    echo = {"traceparent": other, "x-gw-trace-id": other.split("-")[1]}
    assert await _read(_response(Reply(BODY), **echo), parent=other) == ENVELOPE
    with pytest.raises(ImageEditResponseError):
        await _read(_response(Reply(BODY), **echo))
    for parent in (
        "01" + PARENT[2:], PARENT.upper(), "00-" + "0" * 32 + PARENT[35:],
        PARENT[:36] + "0" * 16 + "-01",
    ):
        echo = {"traceparent": parent, "x-gw-trace-id": parent.split("-")[1]}
        with pytest.raises(ImageEditResponseError):
            await _read(_response(Reply(BODY), **echo), parent=parent)


async def test_rgba_allowed_only_in_reply_and_noncanonical_base64_refused():
    rgba = build_region_mask(1024, 1024, (0, 0, 100, 100))
    with pytest.raises(ImageEditRequestError):
        encode_image_edit(prompt="X", image=rgba)
    # Insert an empty stored DEFLATE block to get a padded, otherwise valid PNG.
    padded = _with_data(SOURCE[41:43] + b"\x00\x00\x00\xff\xff" + SOURCE[43:-16])
    for data in (rgba, padded):
        payload = base64.b64encode(data).decode("ascii")
        body = json.dumps({**ENVELOPE, "data": [{"b64_json": payload}]}).encode()
        assert await _read(_response(Reply(body)))
    noncanonical = payload[:-2] + "J="
    assert noncanonical != payload and base64.b64decode(noncanonical, validate=True) == padded
    body = json.dumps({**ENVELOPE, "data": [{"b64_json": noncanonical}]}).encode()
    with pytest.raises(ImageEditResponseError):
        await _read(_response(Reply(body)))


async def test_response_accepts_only_one_decodable_square_inline_png():
    stream = Reply(BODY[:10], BODY[10:])
    result = await _read(_response(stream))
    assert result == ENVELOPE
    assert stream.reads == 2
    for items in (
        [], [{"url": "https://example.org/"}], [{"b64_json": RESULT, "url": "https://example.org/"}],
        [{"b64_json": RESULT}] * 2, [{"b64_json": RESULT + "%"}],
        [{"b64_json": RESULT, "extra": 1}],
        [{"b64_json": base64.b64encode(png_bytes(1, 1)).decode()}],
    ):
        body = json.dumps({**ENVELOPE, "data": items}).encode()
        with pytest.raises(ImageEditResponseError):
            await _read(_response(Reply(body)))


async def test_optional_usage_is_exact_and_consistent():
    for usage in (USAGE, {k: v for k, v in USAGE.items() if k != "input_tokens_details"}):
        body = json.dumps({**ENVELOPE, "usage": usage}).encode()
        assert (await _read(_response(Reply(body))))["usage"] == usage
    for changes in (
        {"created": True}, {"created": -1}, {"unknown": True}, {"usage": None},
        {"usage": {**USAGE, "total_tokens": 31}}, {"usage": {**USAGE, "other": 0}},
        {"usage": {**USAGE, "output_tokens": 20.0}}, {"usage": {**USAGE, "input_tokens_details": None}},
        {"usage": {**USAGE, "input_tokens_details": {"image_tokens": 4, "text_tokens": 5}}},
    ):
        body = json.dumps({**ENVELOPE, **changes}).encode()
        with pytest.raises(ImageEditResponseError):
            await _read(_response(Reply(body)))


async def test_timestamp_and_usage_limits_apply_even_when_totals_match():
    for value in (0, 2**53 - 1, 2**53):
        usage = {
            "input_tokens": value, "output_tokens": 0, "total_tokens": value,
            "input_tokens_details": {"image_tokens": value, "text_tokens": 0},
        }
        for changes in ({"usage": usage}, {"created": value}):
            body = json.dumps({**ENVELOPE, **changes}).encode()
            if value < 2**53:
                assert await _read(_response(Reply(body))) == {**ENVELOPE, **changes}
            else:
                with pytest.raises(ImageEditResponseError):
                    await _read(_response(Reply(body)))


async def test_response_refuses_ambiguous_json_and_framing():
    missing_created = json.dumps({"data": ENVELOPE["data"]}).encode()
    for body in (b"{", b'{"data":[],' + BODY[1:], b'{"error":{},' + BODY[1:], missing_created):
        with pytest.raises(ImageEditResponseError):
            await _read(_response(Reply(body)))
    response = _response(Reply(BODY))
    response.headers["CONTENT-type"] = "application/json; charset=utf-8"
    assert await _read(response) == ENVELOPE
    for key, value in (
        ("Content-Length", str(len(BODY) - 1)), ("Content-Length", None),
        ("Content-Length", f"0{len(BODY)}"), ("Content-Encoding", "identity"),
        ("Transfer-Encoding", "chunked"), ("Set-Cookie", "a=b"), ("Content-Type", "text/html"),
        ("x-gw-end-user", "extra"), ("Server-Timing", "extra"), ("Date", "extra"),
        ("Content-Type", "Application/json"), ("Content-Type", "application/json;charset=utf-8"),
        ("Content-Type", "application/json; charset=latin1"), ("Location", "https://example.org/"),
    ):
        response = _response(Reply(BODY))
        if value is None:
            del response.headers[key]
        else:
            response.headers[key] = value
        with pytest.raises(ImageEditResponseError):
            await _read(response)


async def test_stream_limit_stops_reading_on_first_excess_byte():
    body = BODY.ljust(8 * 1024 * 1024)
    assert await _read(_response(Reply(body)))
    oversized = Reply(body + b" ")
    with pytest.raises(ImageEditResponseError):
        await _read(_response(oversized))
    assert oversized.reads == 0
    stream = Reply(body, b" ", b"not read")
    with pytest.raises(ImageEditResponseError):
        await _read(_response(stream, **{"Content-Length": str(len(body))}))
    assert stream.reads == 2
