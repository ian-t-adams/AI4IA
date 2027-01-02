"""Offline apps image-edit wire contract. No route selection or network dispatch."""
from __future__ import annotations

import base64
import json
import re
import struct
import zlib
from typing import Any

import httpx

from .._vendor.gwtrace import _TRACEPARENT, new_traceparent
from ..images.source import PNG_SIGNATURE, sha256_hex
from ..shared_gateway_contract import _guid, _unique_keys

_BOUNDARY = "ai4ia-image-edit-v1"
_OFFLINE_REQUEST_SHA256 = "075130103c998130caf0c3a5a1387054c4a527ffcb9d6cc747903c6325fccc6f"
_MAX_SOURCE = 1_000_000
_MAX_JSON = 8 * 1024 * 1024
_MAX_PNG = 5 * 1024 * 1024
_MAX_B64 = 4 * ((_MAX_PNG + 2) // 3)
_MAX_IDAT = 128
_REPLY_EVIDENCE = {
    "cache-control": "no-store",
    "x-gw-partition": "ai4ia", "x-gw-operation": "images/edits", "x-gw-attempts": "1",
    "x-gw-qualification": "candidate-not-qualified", "x-gw-feature": "image-edit",
    "x-gw-cost-status": "unpriced", "x-gw-cost-reason": "no-binding",
}
_REPLY_HEADERS = {
    *_REPLY_EVIDENCE, "x-gw-model", "content-length", "content-type",
    "traceparent", "x-gw-trace-id", "x-gw-request-id", "apim-request-id",
}


class ImageEditRequestError(ValueError):
    """Invalid input, before any provider work."""


class ImageEditResponseError(ValueError):
    """The returned image must not be used or the operation replayed."""


def _valid_png(image: bytes, *, source: bool) -> bool:
    """One canonical header, 1..128 IDAT chunks and IEND. Bound inflate before parsing rows."""
    if not image.startswith(PNG_SIGNATURE):
        return False
    pos = len(PNG_SIGNATURE)
    compressed = bytearray()
    stride = 0
    for index in range(_MAX_IDAT + 2):
        if pos + 12 > len(image):
            return False
        length, kind = struct.unpack_from(">I4s", image, pos)
        end = pos + 8 + length
        if end + 4 > len(image) or zlib.crc32(image[pos + 4:end]) != struct.unpack_from(">I", image, end)[0]:
            return False
        data = image[pos + 8:end]
        pos = end + 4
        if index == 0:
            if kind != b"IHDR" or length != 13:
                return False
            width, height, depth, color, compression, filtering, interlace = struct.unpack(">IIBBBBB", data)
            if (width, height, depth, compression, filtering, interlace) != (1024, 1024, 8, 0, 0, 0):
                return False
            if color != 2 and (source or color != 6):
                return False
            stride = 1 + width * (3 if color == 2 else 4)
        elif kind == b"IDAT" and length:
            compressed.extend(data)
        elif kind == b"IEND":
            if length or pos != len(image) or not compressed:
                return False
            break
        else:
            return False
    else:
        return False
    decoder = zlib.decompressobj()
    try:
        rows = decoder.decompress(compressed, 1024 * stride + 1)
    except zlib.error:
        return False
    return (
        decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail and len(rows) == 1024 * stride
        and all(f <= 4 for f in rows[::stride])
    )


def encode_image_edit(*, prompt: str, image: bytes) -> bytes:
    if (
        not 1 <= len(prompt) <= 4000 or _BOUNDARY in prompt
        or not re.fullmatch(r"[A-Za-z][A-Za-z0-9 ,-]*\.?", prompt)
    ):
        raise ImageEditRequestError("Invalid image edit prompt.")
    if len(image) > _MAX_SOURCE or _BOUNDARY.encode() in image or not _valid_png(image, source=True):
        raise ImageEditRequestError("The image must be a 1024x1024 RGB PNG of at most 1,000,000 bytes.")
    fields = (("prompt", prompt), ("n", "1"), ("size", "1024x1024"), ("quality", "low"))
    parts = [
        f'--{_BOUNDARY}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'
        for key, value in fields
    ]
    parts.append(
        f'--{_BOUNDARY}\r\nContent-Disposition: form-data; name="image"; filename="input.png"\r\n'
        "Content-Type: image/png\r\n\r\n"
    )
    return "".join(parts).encode("ascii") + image + f"\r\n--{_BOUNDARY}--\r\n".encode("ascii")


def image_edit_headers(body: bytes) -> dict[str, str]:
    """Only the owner's synthetic black square gets an offline header projection."""
    if len(body) != 3638 or sha256_hex(body) != _OFFLINE_REQUEST_SHA256:
        raise ImageEditRequestError("Not the offline image edit fixture.")
    return {
        "Content-Type": f"multipart/form-data; boundary={_BOUNDARY}",
        "Content-Length": str(len(body)),
        "Accept": "application/json",
        "Accept-Encoding": "identity",
        "x-gw-feature": "image-edit",
        "traceparent": new_traceparent(),
    }


def _safe_integer(value: object) -> bool:
    return type(value) is int and 0 <= value < 2**53


def _valid_usage(usage: object) -> bool:
    counts = {"input_tokens", "output_tokens", "total_tokens"}
    if (
        not isinstance(usage, dict) or usage.keys() - {"input_tokens_details"} != counts
        or not all(_safe_integer(usage[k]) for k in counts)
        or usage["input_tokens"] + usage["output_tokens"] != usage["total_tokens"]
    ):
        return False
    if "input_tokens_details" not in usage:
        return True
    details = usage["input_tokens_details"]
    return (
        isinstance(details, dict) and details.keys() == {"image_tokens", "text_tokens"}
        and all(_safe_integer(v) for v in details.values())
        and details["image_tokens"] + details["text_tokens"] == usage["input_tokens"]
    )


def _check_evidence(headers: httpx.Headers, expected_model: str, traceparent: str) -> None:
    parent = _TRACEPARENT.fullmatch(traceparent)
    if (
        not parent or parent[1] == "0" * 32 or parent[2] == "0" * 16
        or headers.get_list("traceparent") != [traceparent]
        or headers.get_list("x-gw-trace-id") != [parent[1]]
        or not expected_model or headers.get_list("x-gw-model") != [expected_model]
        or any(headers.get_list(k) != [v] for k, v in _REPLY_EVIDENCE.items())
    ):
        raise ImageEditResponseError("Invalid image edit response evidence.")
    for name in ("x-gw-request-id", "apim-request-id"):
        value = headers.get(name)
        if not _guid(value) or value == "00000000-0000-0000-0000-000000000000":
            raise ImageEditResponseError("Invalid image edit request ID.")


async def read_image_edit(
    response: httpx.Response, *, expected_model: str, traceparent: str,
) -> dict[str, Any]:
    """Bind the streaming response to the original request, never select from headers."""
    headers = response.headers
    length = headers.get("Content-Length", "")
    if (
        response.status_code != 200
        or headers.get("Content-Type") not in {"application/json", "application/json; charset=utf-8"}
        or set(headers) != _REPLY_HEADERS
        or not re.fullmatch(r"[1-9][0-9]{0,6}", length) or int(length) > _MAX_JSON
    ):
        raise ImageEditResponseError("Invalid image edit response framing.")
    _check_evidence(headers, expected_model, traceparent)
    expected = int(length)
    body = bytearray()
    async for chunk in response.aiter_raw():
        if len(body) + len(chunk) > expected:
            raise ImageEditResponseError("Image edit response exceeded the size limit.")
        body.extend(chunk)
    if len(body) != expected:
        raise ImageEditResponseError("Invalid image edit response length.")
    try:
        result = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError):
        raise ImageEditResponseError("Invalid image edit JSON.") from None
    data = result.get("data") if isinstance(result, dict) else None
    if (
        not isinstance(result, dict) or result.keys() - {"usage"} != {"created", "data"}
        or not _safe_integer(result["created"])
        or "usage" in result and not _valid_usage(result["usage"])
        or not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict)
        or data[0].keys() != {"b64_json"}
    ):
        raise ImageEditResponseError("Expected a single inline image edit result.")
    payload = data[0].get("b64_json")
    if not isinstance(payload, str) or not 1 <= len(payload) <= _MAX_B64:
        raise ImageEditResponseError("Invalid image edit payload.")
    try:
        image = base64.b64decode(payload, validate=True)
    except ValueError:
        raise ImageEditResponseError("Invalid image edit base64.") from None
    if (
        len(image) > _MAX_PNG or base64.b64encode(image).decode("ascii") != payload
        or not _valid_png(image, source=False)
    ):
        raise ImageEditResponseError("Invalid image edit PNG.")
    return result
