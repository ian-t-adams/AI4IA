"""Offline preview contract: synthetic grants never authorize production."""
from __future__ import annotations

import copy
import json
from email.parser import BytesParser
from email.policy import default
from pathlib import Path

import httpx
import pytest

from ai4ia_api import gateway_discovery
from ai4ia_api.catalog import load_catalog
from ai4ia_api.gateway.client import (
    ModelGatewayClient, ModelGatewayError, TranscriptionGatewayError, _thin_transcription_body,
)
from ai4ia_api.gateway.response_metadata import capture_gateway_response_metadata
from ai4ia_api.routers.voice import _sanitize_upstream
from ai4ia_api.shared_gateway_contract import SharedGatewayManifestError
from ai4ia_api.thin_gateway_contract import (
    TRANSCRIPTION_MAX_BODY_BYTES, TRANSCRIPTION_MAX_FILE_BYTES, WHISPER_TRANSCRIPTION_PATH,
    load_thin_gateway_manifest,
)
from tests.test_apps_gateway import _apps_settings
from tests.test_thin_gateway_consumer import BASE, CALLER, _manifest, _settings, _token


def _settings_for_transcription(tmp_path, *, mapped=True, **changes):
    return _apps_settings(
        tmp_path, apps_gateway_transcription_enabled=True,
        manifest_changes=(
            {"models": {"whisper": "whisper"},
             "modelOperations": {"whisper": [WHISPER_TRANSCRIPTION_PATH]}}
            if mapped else None
        ),
        **changes,
    )


@pytest.fixture
def synthetic_issuance(monkeypatch):
    snapshot = copy.deepcopy(gateway_discovery.load_gateway_consumer_catalog())
    grant = next(model["ai4ia"] for model in snapshot["models"] if model["name"] == "whisper")
    grant.update({
        "modelNameGranted": True, "enabledOperations": [WHISPER_TRANSCRIPTION_PATH.lstrip("/")],
        "availability": "enabled",
    })
    monkeypatch.setattr(gateway_discovery, "load_gateway_consumer_catalog", lambda: snapshot)
    monkeypatch.delitem(gateway_discovery.RELEASE_HOLDS, "whisper")
    return snapshot


async def _call(settings, requests, *, response=None, token=_token, **changes):
    def handler(request):
        requests.append(request)
        if isinstance(response, Exception):
            raise response
        return response if response is not None else httpx.Response(200, json={"text": "synthetic"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), follow_redirects=True,
    ) as http:
        gateway = ModelGatewayClient(settings, http, shared_gateway_token_provider=token)
        return await gateway.transcribe(**{
            "deployment": "whisper", "audio": b"RIFFsynthetic",
            "filename": "clip.wav", "content_type": "audio/wav", **changes,
        })


def _parts(request):
    message = BytesParser(policy=default).parsebytes(
        f"Content-Type: {request.headers['content-type']}\r\n\r\n".encode() + request.content
    )
    return {part.get_param("name", header="content-disposition"): part
            for part in message.iter_parts()}


async def test_default_off_refuses_without_token_or_dispatch(tmp_path):
    settings = _apps_settings(tmp_path)
    requests = []
    assert settings.apps_gateway_transcription_enabled is False
    with pytest.raises(ModelGatewayError, match="strict mode forbids legacy routing"):
        await _call(settings, requests)
    assert requests == []


def test_flag_does_not_change_packaged_manifest_or_lift_hold():
    packaged_path = Path(__file__).parents[1] / "src/ai4ia_api/data/apps_gateway.json"
    raw = packaged_path.read_text(encoding="utf-8")
    packaged = json.loads(raw)
    settings = _settings(
        apps_gateway_enabled=True, apps_gateway_transcription_enabled=True,
        AZURE_CLIENT_ID=packaged["callerClientId"],
    )
    assert settings.shared_gateway_activation_manifest == raw
    assert "whisper" not in packaged["models"]
    assert gateway_discovery.RELEASE_HOLDS["whisper"] == ("#767",)
    assert settings.gateway_consumer_catalog(load_catalog()).get("whisper") is None


@pytest.mark.parametrize("missing", ["manifest", "gateway-operation", "release"])
async def test_each_gate_refuses_before_token(tmp_path, monkeypatch, synthetic_issuance, missing):
    if missing == "gateway-operation":
        grant = next(m["ai4ia"] for m in synthetic_issuance["models"] if m["name"] == "whisper")
        grant["enabledOperations"] = []
    if missing == "release":
        monkeypatch.setitem(gateway_discovery.RELEASE_HOLDS, "whisper", ("#767",))
    settings = _settings_for_transcription(tmp_path, mapped=missing != "manifest")

    async def no_token(scope):
        pytest.fail("A held or unissued operation must not acquire credentials")

    requests = []
    with pytest.raises(ModelGatewayError):
        await _call(settings, requests, token=no_token)
    assert requests == []


def test_flag_requires_apps_lane():
    with pytest.raises(RuntimeError, match="requires AI4IA_APPS_GATEWAY_ENABLED"):
        _settings(apps_gateway_transcription_enabled=True)


@pytest.mark.parametrize("models,operations", [
    ({"whisper": "whisper-2"}, {"whisper": [WHISPER_TRANSCRIPTION_PATH]}),
    ({"gpt-5.4": "whisper"}, {"gpt-5.4": [WHISPER_TRANSCRIPTION_PATH]}),
    ({"whisper": "whisper"}, {"whisper": [WHISPER_TRANSCRIPTION_PATH, "/chat/completions"]}),
])
def test_only_exact_whisper_operation_is_supported(models, operations):
    with pytest.raises(SharedGatewayManifestError):
        load_thin_gateway_manifest(
            json.dumps(_manifest(models=models, modelOperations=operations)),
            api_identity_client_id=CALLER, allow_transcription=True,
        )


def test_loader_refuses_transcription_by_default():
    with pytest.raises(SharedGatewayManifestError):
        load_thin_gateway_manifest(
            json.dumps(_manifest(
                models={"whisper": "whisper"},
                modelOperations={"whisper": [WHISPER_TRANSCRIPTION_PATH]},
            )), api_identity_client_id=CALLER,
        )


async def test_exact_multipart_wire_contract(tmp_path, synthetic_issuance):
    requests = []
    settings = _settings_for_transcription(tmp_path, gateway_audio_timeout_seconds=41)
    with capture_gateway_response_metadata() as metadata:
        result = await _call(
            settings, requests, language="en", prompt="synthetic prompt", temperature=0.2,
            filename='a"b\\c\r\n.wav',
            response=httpx.Response(200, json={"text": "synthetic"}, headers={
                "x-gw-request-id": "synthetic-request",
            }),
        )
    assert result == {"text": "synthetic"}
    assert len(requests) == 1
    request = requests[0]
    assert request.method == "POST"
    assert str(request.url) == f"{BASE}{WHISPER_TRANSCRIPTION_PATH}"
    assert not request.url.query
    assert request.headers["authorization"] == "Bearer synthetic-bearer"
    assert request.headers["content-type"].startswith("multipart/form-data; boundary=")
    assert int(request.headers["content-length"]) == len(request.content)
    assert "transfer-encoding" not in request.headers
    assert "content-encoding" not in request.headers
    assert "S7P-KEY" not in request.headers
    assert request.extensions["timeout"]["read"] == 41
    parts = _parts(request)
    assert set(parts) == {"file", "response_format", "language", "prompt", "temperature"}
    assert parts["file"].get_payload(decode=True) == b"RIFFsynthetic"
    assert parts["file"].get_filename() == "a_b_c__.wav"
    assert parts["response_format"].get_payload(decode=True) == b"json"
    assert parts["language"].get_payload(decode=True) == b"en"
    assert parts["prompt"].get_payload(decode=True) == b"synthetic prompt"
    assert parts["temperature"].get_payload(decode=True) == b"0.2"
    assert metadata.headers["x-gw-request-id"] == "synthetic-request"


async def test_optional_fields_omitted(tmp_path, synthetic_issuance):
    requests = []
    await _call(_settings_for_transcription(tmp_path), requests)
    assert set(_parts(requests[0])) == {"file", "response_format"}


async def test_actual_inclusive_body_limit_with_multipart_overhead(tmp_path, synthetic_issuance):
    data = {"response_format": "json", "prompt": ""}
    options = dict(audio=b"RIFF", filename="clip.wav", content_type="audio/wav")
    overhead, _ = _thin_transcription_body(**options, data=data)
    data["prompt"] = "x" * (TRANSCRIPTION_MAX_BODY_BYTES - len(overhead))
    body, headers = _thin_transcription_body(**options, data=data)
    assert len(body) == 26_214_400
    assert headers["Content-Length"] == "26214400"
    requests = []
    await _call(
        _settings_for_transcription(tmp_path), requests, **options, prompt=data["prompt"],
    )
    assert len(requests[0].content) == TRANSCRIPTION_MAX_BODY_BYTES
    data["prompt"] += "x"
    with pytest.raises(ModelGatewayError) as exc:
        _thin_transcription_body(**options, data=data)
    assert exc.value.status_code == 413


async def test_existing_file_cap_is_accepted(tmp_path, synthetic_issuance):
    requests = []
    await _call(
        _settings_for_transcription(tmp_path), requests, audio=b"\0" * TRANSCRIPTION_MAX_FILE_BYTES,
    )
    assert len(requests) == 1
    assert TRANSCRIPTION_MAX_FILE_BYTES < len(requests[0].content) < TRANSCRIPTION_MAX_BODY_BYTES


@pytest.mark.parametrize("changes,status", [
    ({"audio": b"\0" * (TRANSCRIPTION_MAX_FILE_BYTES + 1)}, 413),
    ({"prompt": "x" * TRANSCRIPTION_MAX_BODY_BYTES}, 413),
    ({"response_format": "text"}, 400),
    ({"audio": b""}, 400),
    ({"content_type": "audio/wav\r\nX-Injected: yes"}, 400),
    ({"language": "e\nn"}, 400),
    ({"temperature": float("nan")}, 400),
])
async def test_invalid_uploads_fail_before_credentials(tmp_path, synthetic_issuance, changes, status):
    requests = []

    async def no_token(scope):
        pytest.fail("Invalid uploads must fail before credentials")

    with pytest.raises(ModelGatewayError) as exc:
        await _call(_settings_for_transcription(tmp_path), requests, token=no_token, **changes)
    assert exc.value.status_code == status
    assert requests == []


@pytest.mark.parametrize("status,reason,detail", [
    (404, "model_operation_not_enabled", "not available"),
    (411, "content_length_required", "fixed-length"),
    (413, "request_too_large", "exceeds"),
    (415, "multipart_required", "multipart"),
    (415, "unsupported_content_encoding", "Compressed"),
    (503, "transcription_disabled", "currently disabled"),
    (429, "rate_limit", "not retried"),
    (500, "unknown", "not retried"),
])
async def test_user_safe_errors_and_retry_after(
    tmp_path, synthetic_issuance, status, reason, detail,
):
    requests = []
    with capture_gateway_response_metadata() as metadata:
        with pytest.raises(TranscriptionGatewayError) as caught:
            await _call(
                _settings_for_transcription(tmp_path), requests,
                response=httpx.Response(status, text="SECRET UPSTREAM DETAILS", headers={
                    "x-gw-error": reason, "x-gw-request-id": "synthetic-failure", "Retry-After": "17",
                }),
            )
    exc = caught.value
    assert exc.status_code == status
    assert detail in exc.detail and "SECRET" not in str(exc)
    assert exc.retry_after_seconds == 17
    safe = _sanitize_upstream(exc, model_id="whisper", correlation_id="synthetic", what="Transcription")
    assert safe.status_code == status
    assert safe.detail == exc.detail
    assert safe.headers == {"Retry-After": "17"}
    assert metadata.headers["x-gw-request-id"] == "synthetic-failure"
    assert len(requests) == 1


@pytest.mark.parametrize("response", [
    httpx.Response(307, headers={"Location": "https://legacy.example.invalid/openai"}),
    httpx.ConnectError("synthetic transport failure"),
])
async def test_no_retry_redirect_or_fallback(tmp_path, synthetic_issuance, response):
    requests = []
    with pytest.raises(ModelGatewayError) as exc:
        await _call(_settings_for_transcription(tmp_path), requests, response=response)
    assert exc.value.status_code == 502
    assert len(requests) == 1
    assert str(requests[0].url) == f"{BASE}{WHISPER_TRANSCRIPTION_PATH}"


@pytest.mark.parametrize("response", [
    httpx.Response(200, text="synthetic text"),
    httpx.Response(200, json=["synthetic"]),
    httpx.Response(200, json={"text": 1}),
])
async def test_only_json_text_is_accepted(tmp_path, synthetic_issuance, response):
    with pytest.raises(ModelGatewayError) as exc:
        await _call(_settings_for_transcription(tmp_path), [], response=response)
    assert exc.value.status_code == 502
