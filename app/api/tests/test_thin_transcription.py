"""Default-off thin apps-gateway Whisper transcription source contract."""
from __future__ import annotations

import json

import httpx
import pytest

from ai4ia_api import gateway_discovery
from ai4ia_api.catalog import load_catalog
from ai4ia_api.gateway.client import ModelGatewayClient, ModelGatewayError
from ai4ia_api.thin_gateway_contract import (
    TRANSCRIPTION_MAX_BODY_BYTES, TRANSCRIPTION_MAX_FILE_BYTES, WHISPER_TRANSCRIPTION_PATH,
)
from ai4ia_api.shared_gateway_contract import SharedGatewayManifestError
from tests.test_apps_gateway import _apps_settings
from tests.test_thin_gateway_consumer import _manifest, _settings, _token


@pytest.fixture(autouse=True)
def gateway_issues_whisper(monkeypatch):
    """Simulate gateway issuance and the #767 release; the packaged snapshot keeps Whisper held."""
    snapshot = json.loads(json.dumps(gateway_discovery.load_gateway_consumer_catalog()))
    for model in snapshot["models"]:
        if model["name"] == "whisper":
            model["ai4ia"]["enabledOperations"] = [WHISPER_TRANSCRIPTION_PATH.lstrip("/")]
            model["ai4ia"]["availability"] = "enabled"
    monkeypatch.delitem(gateway_discovery.RELEASE_HOLDS, "whisper", raising=False)
    monkeypatch.setattr(gateway_discovery, "load_gateway_consumer_catalog", lambda: snapshot)


def _transport(requests, response=None):
    def handler(request):
        requests.append(request)
        return response or httpx.Response(200, json={"text": "synthetic transcript"})

    return httpx.MockTransport(handler)


class _CountingToken:
    def __init__(self):
        self.calls = 0

    async def __call__(self, scope):
        self.calls += 1
        return await _token(scope)


async def _transcribe(settings, requests, *, token=_token, response=None, **changes):
    request = {
        "deployment": "whisper", "audio": b"RIFFsynthetic", "filename": "clip.wav",
        "content_type": "audio/wav", "language": "en", **changes,
    }
    async with httpx.AsyncClient(transport=_transport(requests, response)) as http:
        gateway = ModelGatewayClient(settings, http, shared_gateway_token_provider=token)
        return await gateway.transcribe(**request)


def _parts(request):
    content_type = request.headers["content-type"]
    prefix = "multipart/form-data; boundary="
    assert content_type.startswith(prefix)
    boundary = content_type[len(prefix):].encode()
    body = request.content
    assert body.startswith(b"--" + boundary + b"\r\n")
    assert body.endswith(b"\r\n--" + boundary + b"--\r\n")
    chunks = body[: -len(b"--" + boundary + b"--\r\n")].split(b"--" + boundary + b"\r\n")[1:]
    parsed = []
    for chunk in chunks:
        head, value = chunk.split(b"\r\n\r\n", 1)
        parsed.append((head.decode().split("\r\n"), value[:-2]))
    return parsed


async def test_default_off_keeps_today_strict_refusal_without_dispatch(tmp_path):
    requests = []
    settings = _apps_settings(tmp_path)
    assert settings.apps_gateway_transcription_enabled is False
    assert "whisper" not in json.loads(settings.shared_gateway_activation_manifest)["models"]
    assert "whisper" not in {m.id for m in settings.gateway_consumer_catalog(load_catalog()).models}
    with pytest.raises(ModelGatewayError) as exc:
        await _transcribe(settings, requests)
    assert exc.value.status_code == 400
    assert "strict mode forbids legacy routing" in str(exc.value)
    assert requests == []

    # Control: the identical call dispatches once the flag admits the operation.
    assert (await _transcribe(_apps_settings(tmp_path, apps_gateway_transcription_enabled=True), requests))[
        "text"
    ] == "synthetic transcript"
    assert len(requests) == 1


def test_loader_refuses_whisper_path_unless_the_flag_admits_it(tmp_path):
    manifest = _manifest(
        models={"whisper": "whisper"}, modelOperations={"whisper": [WHISPER_TRANSCRIPTION_PATH]},
    )
    path = tmp_path / "apps.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    from ai4ia_api.thin_gateway_contract import load_thin_gateway_manifest

    raw = json.dumps(manifest)
    caller = manifest["callerClientId"]
    with pytest.raises(SharedGatewayManifestError):
        load_thin_gateway_manifest(raw, api_identity_client_id=caller)
    loaded = load_thin_gateway_manifest(raw, api_identity_client_id=caller, allow_transcription=True)
    assert loaded.model_operations == {"whisper": frozenset({WHISPER_TRANSCRIPTION_PATH})}


@pytest.mark.parametrize("models, operations", [
    ({"whisper": "whisper-2"}, {"whisper": [WHISPER_TRANSCRIPTION_PATH]}),
    ({"gpt-5.4": "whisper"}, {"gpt-5.4": [WHISPER_TRANSCRIPTION_PATH]}),
    ({"whisper": "whisper"}, {"whisper": [WHISPER_TRANSCRIPTION_PATH, "/audio/speech"]}),
])
def test_transcription_path_is_fixed_to_the_exact_whisper_binding(models, operations):
    from ai4ia_api.thin_gateway_contract import load_thin_gateway_manifest

    manifest = _manifest(models=models, modelOperations=operations)
    with pytest.raises(SharedGatewayManifestError):
        load_thin_gateway_manifest(
            json.dumps(manifest), api_identity_client_id=manifest["callerClientId"], allow_transcription=True,
        )


def test_flag_requires_apps_lane_and_refuses_a_duplicate_whisper_binding(tmp_path):
    with pytest.raises(Exception, match="AI4IA_APPS_GATEWAY_TRANSCRIPTION_ENABLED requires"):
        _settings(apps_gateway_transcription_enabled=True)
    path = tmp_path / "apps.json"
    path.write_text(json.dumps(_manifest(
        models={"whisper": "whisper"}, modelOperations={"whisper": [WHISPER_TRANSCRIPTION_PATH]},
    )), encoding="utf-8")
    with pytest.raises(Exception, match="already declares a whisper binding"):
        _settings(apps_gateway_enabled=True, apps_gateway_config_path=str(path),
                  apps_gateway_transcription_enabled=True)


def test_packaged_manifest_gains_whisper_only_with_the_flag():
    from ai4ia_api.config import Settings
    from pathlib import Path

    packaged = json.loads(
        (Path(__file__).resolve().parents[1] / "src" / "ai4ia_api" / "data" / "apps_gateway.json").read_text()
    )
    identity = {"apps_gateway_enabled": True, "AZURE_CLIENT_ID": packaged["callerClientId"]}
    off = _settings(**identity)
    on = _settings(**identity, apps_gateway_transcription_enabled=True)
    assert isinstance(on, Settings)
    off_manifest = json.loads(off.shared_gateway_activation_manifest)
    on_manifest = json.loads(on.shared_gateway_activation_manifest)
    assert "whisper" not in off_manifest["models"]
    assert on_manifest["models"]["whisper"] == "whisper"
    assert on_manifest["modelOperations"]["whisper"] == [WHISPER_TRANSCRIPTION_PATH]
    del on_manifest["models"]["whisper"], on_manifest["modelOperations"]["whisper"]
    assert on_manifest == off_manifest
    assert "whisper" in {m.id for m in on.gateway_consumer_catalog(load_catalog()).models}


async def test_enabled_sends_exact_thin_multipart_contract(tmp_path):
    requests = []
    settings = _apps_settings(tmp_path, apps_gateway_transcription_enabled=True, gateway_audio_timeout_seconds=41)
    result = await _transcribe(settings, requests, filename='a"b\\c\r\n.wav')
    assert result == {"text": "synthetic transcript"}
    assert len(requests) == 1
    request = requests[0]
    assert request.method == "POST"
    assert str(request.url) == f"{settings_base(settings)}{WHISPER_TRANSCRIPTION_PATH}"
    assert not request.url.query
    assert request.headers["authorization"] == "Bearer synthetic-bearer"
    assert int(request.headers["content-length"]) == len(request.content)
    assert "content-encoding" not in request.headers
    assert request.extensions["timeout"]["read"] == 41
    assert _parts(request) == [
        (['Content-Disposition: form-data; name="response_format"'], b"json"),
        (['Content-Disposition: form-data; name="language"'], b"en"),
        (['Content-Disposition: form-data; name="file"; filename="a_b_c__.wav"', "Content-Type: audio/wav"],
         b"RIFFsynthetic"),
    ]
    assert b'name="model"' not in request.content

    # Deterministic bytes: the same input produces the same body and boundary.
    await _transcribe(settings, requests, filename='a"b\\c\r\n.wav')
    assert requests[1].content == request.content


def settings_base(settings) -> str:
    return json.loads(settings.shared_gateway_activation_manifest)["baseUrl"]


async def test_language_is_omitted_when_absent(tmp_path):
    requests = []
    settings = _apps_settings(tmp_path, apps_gateway_transcription_enabled=True)
    await _transcribe(settings, requests, language=None, content_type="video/webm")
    names = [head[0] for head, _ in _parts(requests[0])]
    assert names == [
        'Content-Disposition: form-data; name="response_format"',
        'Content-Disposition: form-data; name="file"; filename="clip.wav"',
    ]


async def test_exact_file_cap_is_accepted_when_body_fits(tmp_path):
    requests = []
    settings = _apps_settings(tmp_path, apps_gateway_transcription_enabled=True)
    await _transcribe(settings, requests, audio=b"\0" * TRANSCRIPTION_MAX_FILE_BYTES)
    assert len(requests) == 1
    assert TRANSCRIPTION_MAX_FILE_BYTES < len(requests[0].content) <= TRANSCRIPTION_MAX_BODY_BYTES


async def test_file_over_cap_refuses_413_before_token_or_dispatch(tmp_path):
    requests = []
    token = _CountingToken()
    settings = _apps_settings(tmp_path, apps_gateway_transcription_enabled=True)
    with pytest.raises(ModelGatewayError) as exc:
        await _transcribe(settings, requests, token=token, audio=b"\0" * (TRANSCRIPTION_MAX_FILE_BYTES + 1))
    assert exc.value.status_code == 413
    assert requests == [] and token.calls == 0


async def test_body_limit_refuses_413_while_the_same_file_with_a_short_name_dispatches(tmp_path, monkeypatch):
    import ai4ia_api.gateway.client as client_module

    requests = []
    token = _CountingToken()
    settings = _apps_settings(tmp_path, apps_gateway_transcription_enabled=True)
    audio = b"\0" * 1000
    short_body, _ = client_module._thin_transcription_body(
        audio=audio, filename="a.wav", content_type="audio/wav", language="en", response_format="json",
    )
    # Reduce the body limit to the short-name body; a long name's framing crosses it.
    monkeypatch.setattr(client_module, "TRANSCRIPTION_MAX_BODY_BYTES", len(short_body))
    with pytest.raises(ModelGatewayError) as exc:
        await _transcribe(settings, requests, token=token, audio=audio, filename="x" * 255)
    assert exc.value.status_code == 413
    assert requests == [] and token.calls == 0
    await _transcribe(settings, requests, token=token, audio=audio, filename="a.wav")
    assert len(requests) == 1 and requests[0].content == short_body and token.calls == 1


@pytest.mark.parametrize("changes", [
    {"response_format": "srt"},
    {"language": "123456789"},
    {"language": "e\nn"},
    {"content_type": "text/plain"},
    {"content_type": "video/ogg"},
    {"audio": b""},
])
async def test_unsupported_shapes_refuse_before_token_or_dispatch(tmp_path, changes):
    requests = []
    token = _CountingToken()
    settings = _apps_settings(tmp_path, apps_gateway_transcription_enabled=True)
    with pytest.raises(ModelGatewayError) as exc:
        await _transcribe(settings, requests, token=token, **changes)
    assert exc.value.status_code == 400
    assert requests == [] and token.calls == 0


@pytest.mark.parametrize("failure", ["transport", "redirect", "server"])
async def test_one_attempt_without_retry_or_fallback(tmp_path, failure):
    requests = []

    def handler(request):
        requests.append(request)
        if failure == "transport":
            raise httpx.ConnectError("synthetic", request=request)
        if failure == "redirect":
            return httpx.Response(307, headers={"Location": "https://legacy.example.invalid/openai"})
        return httpx.Response(503, json={"error": {"code": "audio_candidate_disabled"}})

    settings = _apps_settings(tmp_path, apps_gateway_transcription_enabled=True)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(settings, http, shared_gateway_token_provider=_token)
        with pytest.raises(ModelGatewayError) as exc:
            await gateway.transcribe(
                deployment="whisper", audio=b"RIFF", filename="a.wav", content_type="audio/wav",
            )
    assert len(requests) == 1
    assert requests[0].url.path.endswith(WHISPER_TRANSCRIPTION_PATH)
    if failure == "transport":
        assert exc.value.status_code == 502


async def test_flag_does_not_admit_other_audio_routes(tmp_path):
    requests = []
    settings = _apps_settings(tmp_path, apps_gateway_transcription_enabled=True)
    async with httpx.AsyncClient(transport=_transport(requests)) as http:
        gateway = ModelGatewayClient(settings, http, shared_gateway_token_provider=_token)
        with pytest.raises(ModelGatewayError) as exc:
            await gateway.transcribe(
                deployment="gpt-4o-mini-tts", audio=b"RIFF", filename="a.wav", content_type="audio/wav",
            )
    assert exc.value.status_code == 400
    assert requests == []
