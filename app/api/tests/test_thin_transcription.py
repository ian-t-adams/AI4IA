"""Offline contract and manifest-selected activation of transcription."""
from __future__ import annotations

import copy
import json
import hashlib
from email.parser import BytesParser
from email.policy import default
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from ai4ia_api import gateway_discovery
from ai4ia_api.catalog import load_catalog
from ai4ia_api.gateway.client import (
    ModelGatewayClient, ModelGatewayError, TranscriptionGatewayError, _thin_transcription_body,
)
from ai4ia_api.gateway.response_metadata import capture_gateway_response_metadata
from ai4ia_api.routers.voice import _sanitize_upstream
from ai4ia_api.shared_gateway_contract import SharedGatewayManifestError
from ai4ia_api.thin_gateway_contract import (
    TRANSCRIPTION_MAX_BODY_BYTES, TRANSCRIPTION_MAX_FILE_BYTES,
    TRANSCRIPTION_OPERATION_PATH, load_thin_gateway_manifest,
)
from tests.test_apps_gateway import _apps_settings, _packaged_settings
from tests.test_thin_gateway_consumer import BASE, CALLER, _manifest, _settings, _token

WHISPER_TRANSCRIPTION_PATH = TRANSCRIPTION_OPERATION_PATH.format(deployment="whisper")
_SUCCESSOR_ALIAS = "issued-stt-us"


async def _packaged_token(scope):
    assert scope == "api://1fbab12a-6526-44b5-ac43-b8dd54a25256/.default"
    return "synthetic-app-identity"


def _settings_for_transcription(tmp_path, *, mapped=True, **changes):
    return _apps_settings(
        tmp_path, apps_gateway_transcription_enabled=True,
        manifest_changes=(
            {"models": {"whisper": "whisper"},
             "modelOperations": {"whisper": [TRANSCRIPTION_OPERATION_PATH]}}
            if mapped else None
        ),
        **changes,
    )


@pytest.fixture
def synthetic_issuance(monkeypatch):
    snapshot = copy.deepcopy(gateway_discovery.load_gateway_consumer_catalog())
    grant = next(model["ai4ia"] for model in snapshot["models"] if model["name"] == "whisper")
    grant.update({
        "modelNameGranted": True, "enabledOperations": [TRANSCRIPTION_OPERATION_PATH.lstrip("/")],
        "availability": "enabled",
    })
    monkeypatch.setattr(gateway_discovery, "load_gateway_consumer_catalog", lambda: snapshot)
    monkeypatch.delitem(gateway_discovery.RELEASE_HOLDS, "whisper", raising=False)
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


async def test_unmapped_default_refuses_without_token_or_dispatch(tmp_path):
    settings = _apps_settings(tmp_path)
    requests = []
    assert settings.apps_gateway_transcription_enabled is False
    with pytest.raises(ModelGatewayError, match="strict mode forbids legacy routing"):
        await _call(settings, requests)
    assert requests == []


def test_packaged_manifest_selects_transcription_without_environment_changes(monkeypatch):
    monkeypatch.delenv("AI4IA_APPS_GATEWAY_TRANSCRIPTION_ENABLED", raising=False)
    packaged_path = Path(__file__).parents[1] / "src/ai4ia_api/data/apps_gateway.json"
    raw = packaged_path.read_text(encoding="utf-8")
    packaged = json.loads(raw)
    settings = _settings(
        apps_gateway_enabled=True,
        AZURE_CLIENT_ID=packaged["callerClientId"],
    )
    assert settings.shared_gateway_activation_manifest == raw
    assert settings.apps_gateway_transcription_enabled is True
    projected = settings.gateway_consumer_catalog(load_catalog())
    for model in ("gpt-transcribe", "whisper"):
        assert packaged["models"][model] == model
        assert packaged["modelOperations"][model] == [TRANSCRIPTION_OPERATION_PATH]
        assert projected.resolve_deployment(model).deploymentName == model
        discovery = next(item for item in projected.gatewayDiscovery if item.id == model)
        assert discovery.callable and not discovery.releaseHolds
        assert discovery.runtimeQualified is False
        assert "candidate-not-qualified" in discovery.runtimeNote


async def test_explicit_false_disables_packaged_transcription_without_fallback():
    settings = _packaged_settings(apps_gateway_transcription_enabled=False)
    projected = settings.gateway_consumer_catalog(load_catalog())
    for model in ("gpt-transcribe", "whisper"):
        assert projected.get(model) is None
        requests = []
        with pytest.raises(ModelGatewayError):
            await _call(settings, requests, deployment=model)
        assert requests == []


def test_authorized_gpt_transcribe_delta_changes_no_other_snapshot_models():
    snapshot = gateway_discovery.load_gateway_consumer_catalog()
    # The later GPT-6 delta rows are covered by test_apps_gateway's preservation digest.
    later = {"gpt-6-1-terra", "gpt-6-2-sol-dz", "gpt-6-2-astra-dz", "gpt-6-3-astra"}
    retained = [
        model for model in snapshot["models"] if model["name"] != "gpt-transcribe" and model["name"] not in later
    ]
    assert hashlib.sha256(
        json.dumps(retained, sort_keys=True, separators=(",", ":")).encode(),
    ).hexdigest() == "f06c5acd67697a2b5740f821dc7d603f193ef9d18820b83f66bc66eaa7305f3b"
    successor = next(model for model in snapshot["models"] if model["name"] == "gpt-transcribe")
    assert successor["runtimeQualification"] == "candidate-not-qualified"
    assert successor["ai4ia"]["availability"] == "enabled"
    assert successor["ai4ia"]["enabledOperations"] == [TRANSCRIPTION_OPERATION_PATH.lstrip("/")]
    assert successor["operationSource"] == {
        "gatewaySourceCommit": "2e02c5e85dc459cbb5be950e1ce91daccb1d78c4",
        "path": "infra/generated/ai4ia-transcription-v2/manifest.json",
        "sha256": "2a6c4d5c5ce0625099e4639604ffa49830b5efe339045caeef3eeadcbda62b94",
        "contractPath": "docs/ai4ia-transcription-operation.md",
        "sourceStatus": "source-only-not-applied",
        "publicationDecision": (
            "gateway workstream C live notice 2026-12-15T12:47Z "
            "(gateway PR #174, lease apim-transcription-v2-20261215)"
        ),
    }


@pytest.mark.parametrize("missing", ["manifest", "gateway-operation", "release"])
async def test_each_gate_refuses_before_token(tmp_path, monkeypatch, synthetic_issuance, missing):
    if missing == "gateway-operation":
        grant = next(m["ai4ia"] for m in synthetic_issuance["models"] if m["name"] == "whisper")
        grant["enabledOperations"] = []
    if missing == "release":
        monkeypatch.setitem(gateway_discovery.RELEASE_HOLDS, "whisper", ("#future-review",))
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
    ({"gpt-5.4": "whisper"}, {"gpt-5.4": [TRANSCRIPTION_OPERATION_PATH]}),
    ({"whisper": "whisper"}, {"whisper": [TRANSCRIPTION_OPERATION_PATH, "/chat/completions"]}),
])
def test_transcription_operation_is_exclusive_and_requires_a_catalog_profile(tmp_path, models, operations):
    with pytest.raises((SharedGatewayManifestError, RuntimeError), match="exclusive|catalog model's operation"):
        settings = _apps_settings(
            tmp_path, manifest_changes={"models": models, "modelOperations": operations},
        )
        settings.gateway_consumer_catalog(load_catalog())


@pytest.mark.parametrize("package,expected", [
    ("both", "gpt-transcribe"),
    ("successor-only", "gpt-transcribe"),
    ("whisper-only", "whisper"),
    ("successor-manifest-only", "whisper"),
    ("successor-snapshot-only", "whisper"),
    ("neither", None),
])
async def test_default_transcription_uses_only_issued_models(
    tmp_path, monkeypatch, synthetic_issuance, package, expected,
):
    from ai4ia_api.auth.base import AuthenticatedUser
    from ai4ia_api.auth.dependencies import get_current_user
    from ai4ia_api.main import create_app

    models = {}
    if package in {"both", "whisper-only", "successor-manifest-only", "successor-snapshot-only"}:
        models["whisper"] = "whisper"
    if package in {"both", "successor-only", "successor-manifest-only"}:
        models["gpt-transcribe"] = _SUCCESSOR_ALIAS
    successor = next(m for m in synthetic_issuance["models"] if m["name"] == "gpt-transcribe")
    successor["name"] = _SUCCESSOR_ALIAS
    successor["ai4ia"].update(enabledOperations=[], availability="operation-not-enabled")
    if package in {"both", "successor-only", "successor-snapshot-only"}:
        successor["ai4ia"].update(
            enabledOperations=[TRANSCRIPTION_OPERATION_PATH.lstrip("/")], availability="enabled",
        )
    settings = _apps_settings(
        tmp_path, manifest_changes={
            "models": models or {"gpt-5.4": "gpt-5-4"},
            "modelOperations": {key: [TRANSCRIPTION_OPERATION_PATH] for key in models}
            if models else {"gpt-5.4": ["/chat/completions"]},
        },
    )
    app = create_app(settings)
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        internal_user_id="synthetic-owner", subject="synthetic-subject",
        issuer="synthetic-issuer", provider="entra",
    )
    requests = []
    upstream = {"text": "synthetic", "usage": {"type": "tokens"}}

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json=upstream)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with TestClient(app) as client:
            app.state.gateway = ModelGatewayClient(settings, http, shared_gateway_token_provider=_token)
            usage = app.state.usage
            meter = AsyncMock(wraps=usage.record_completion)
            monkeypatch.setattr(usage, "record_completion", meter)
            result = client.post(
                "/api/voice/transcriptions",
                files={"file": ("clip.wav", b"RIFFsynthetic", "audio/wav")},
                data={"language": "en"},
            )
            if expected is None:
                assert result.status_code == 400
                assert requests == []
                meter.assert_not_awaited()
                return

            assert result.status_code == 200, result.text
            assert result.json() == {"text": "synthetic", "model": expected, "deployment": models[expected]}
            assert len(requests) == 1
            assert str(requests[0].url) == BASE + TRANSCRIPTION_OPERATION_PATH.format(
                deployment=models[expected],
            )
            parts = _parts(requests[0])
            assert set(parts) == {"file", "response_format", "language"}
            assert parts["response_format"].get_payload(decode=True) == b"json"
            assert parts["language"].get_payload(decode=True) == b"en"
            if expected == "gpt-transcribe":
                listing = client.get("/api/models")
                assert listing.status_code == 200
                entry = next(m for m in listing.json()["models"] if m["id"] == expected)
                assert entry["options"] == [{
                    "deploymentName": _SUCCESSOR_ALIAS, "region": "eastus2", "sku": "DataZoneStandard",
                    "dataZone": "US", "residency": "us", "modelVersion": "2026-07-28",
                }]
                meter.assert_awaited_once()
                record = usage.build_record(agent=None, **meter.await_args.kwargs)
                assert (record.model, record.region, record.dataZone) == (expected, "eastus2", "US")
                assert not record.costKnown
                for policy in ("us", "zonal", "eu"):
                    projected = settings.gateway_consumer_catalog(load_catalog(residency=policy))
                    assert (projected.resolve_deployment(expected) is not None) == (policy != "eu")

                requests.clear()
                meter.reset_mock()
                rejected = client.post(
                    "/api/voice/transcriptions",
                    files={"file": ("clip.wav", b"RIFFsynthetic", "audio/wav")},
                    data={"dataZone": "EU"},
                )
                assert rejected.status_code == 400
                assert requests == []
                meter.assert_not_awaited()
                if package == "both":
                    upstream.pop("text")
                    malformed = client.post(
                        "/api/voice/transcriptions",
                        files={"file": ("clip.wav", b"RIFFsynthetic", "audio/wav")},
                    )
                    assert malformed.status_code == 502
                    assert len(requests) == 1
                    assert requests[0].url.path.endswith(
                        TRANSCRIPTION_OPERATION_PATH.format(deployment=_SUCCESSOR_ALIAS)
                    )
                    meter.assert_not_awaited()


def test_loader_refuses_transcription_by_default():
    with pytest.raises(SharedGatewayManifestError):
        load_thin_gateway_manifest(
            json.dumps(_manifest(
                models={"whisper": "whisper"},
                modelOperations={"whisper": [TRANSCRIPTION_OPERATION_PATH]},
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
    assert request.extensions["timeout"]["read"] == 240
    assert request.extensions["timeout"]["connect"] == 41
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


@pytest.mark.parametrize("model,language,expected", [
    (None, "en", "gpt-transcribe"),
    (None, None, "gpt-transcribe"),
    ("whisper", None, "whisper"),
])
async def test_packaged_voice_endpoint_uses_real_adapter_with_mocked_transport(
    model, language, expected, monkeypatch,
):
    from ai4ia_api.auth.base import AuthenticatedUser
    from ai4ia_api.auth.dependencies import get_current_user
    from ai4ia_api.main import create_app

    requests = []
    settings = _settings(
        apps_gateway_enabled=True, AZURE_CLIENT_ID="39f0bdd7-4df0-4862-858c-fd96208d87cc",
    )
    app = create_app(settings)
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        internal_user_id="synthetic-owner", subject="synthetic-subject",
        issuer="synthetic-issuer", provider="entra",
    )

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={
            "text": "synthetic transcript",
            **({"usage": {"seconds": 12.5}} if expected == "gpt-transcribe" else {}),
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with TestClient(app) as client:
            app.state.gateway = ModelGatewayClient(settings, http, shared_gateway_token_provider=_packaged_token)
            usage = app.state.usage
            meter = AsyncMock(wraps=usage.record_completion)
            monkeypatch.setattr(usage, "record_completion", meter)
            result = client.post(
                "/api/voice/transcriptions",
                files={"file": ("clip.wav", b"RIFFsynthetic", "audio/wav")},
                data={key: value for key, value in {"model": model, "language": language}.items()
                      if value is not None},
            )
            if expected == "gpt-transcribe":
                listing = client.get("/api/models")
                assert listing.status_code == 200
                entry = next(m for m in listing.json()["models"] if m["id"] == expected)
                assert entry["options"] == [{
                    "deploymentName": expected, "region": "eastus2", "sku": "DataZoneStandard",
                    "dataZone": "US", "residency": "us", "modelVersion": "2026-07-28",
                }]
    assert result.status_code == 200, result.text
    assert result.json() == {"text": "synthetic transcript", "model": expected, "deployment": expected}
    assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == (
        "https://ca-pegw-eus2-s7p-apps.thankfulbay-dd5d4573.eastus2.azurecontainerapps.io"
        f"/ai4ia/v1{TRANSCRIPTION_OPERATION_PATH.format(deployment=expected)}"
    )
    parts = _parts(request)
    assert parts.pop("response_format").get_payload(decode=True) == b"json"
    if language:
        assert parts.pop("language").get_payload(decode=True) == language.encode()
    assert set(parts) == {"file"}
    assert int(request.headers["content-length"]) == len(request.content)
    assert "transfer-encoding" not in request.headers and "content-encoding" not in request.headers
    assert request.extensions["timeout"]["read"] >= 240
    meter.assert_awaited_once()
    record = usage.build_record(agent=None, **meter.await_args.kwargs)
    assert (record.billableUnits, record.billingUnit) == (
        (12.5, "second") if expected == "gpt-transcribe" else (None, None)
    )
    assert not record.costKnown


@pytest.mark.parametrize("seconds,padding_bytes,expected", [
    (0, 0, 0),
    (True, 0, None),
    (86401, 0, None),
    (12.5, 1024 * 1024, None),
])
async def test_packaged_transcription_only_retains_bounded_audio_seconds(seconds, padding_bytes, expected):
    result = await _call(
        _packaged_settings(), [], deployment="gpt-transcribe", token=_packaged_token,
        response=httpx.Response(200, json={
            "text": "synthetic", "usage": {"seconds": seconds}, "pad": "x" * padding_bytes,
        }),
    )
    assert result["text"] == "synthetic"
    assert result.get("audio_seconds") == expected


async def test_packaged_transcription_refuses_physical_deployment_name():
    async def no_token(scope):
        pytest.fail("The physical deployment name must not acquire credentials")

    requests = []
    with pytest.raises(ModelGatewayError):
        await _call(_packaged_settings(), requests, deployment="gpt-transcribe-dz", token=no_token)
    assert requests == []


@pytest.mark.parametrize("status", [429, 503])
async def test_packaged_successor_failure_does_not_dispatch_whisper(status):
    requests = []
    with pytest.raises(TranscriptionGatewayError) as caught:
        await _call(
            _packaged_settings(), requests, deployment="gpt-transcribe", token=_packaged_token,
            response=httpx.Response(status),
        )
    assert caught.value.status_code == status
    assert [request.url.path for request in requests] == [
        "/ai4ia/v1/deployments/gpt-transcribe/audio/transcriptions",
    ]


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
