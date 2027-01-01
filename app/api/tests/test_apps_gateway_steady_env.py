"""The steady apps-lane rollout drops dead legacy env rows; the API must still start.

The fixture mirrors the live serving revision's env *names* with synthetic values,
then removes the release script's ``LEGACY_ENV`` set exactly as ``apps-rollout`` does.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

RELEASE_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "apps_gateway_release.py"
VAULT = "https://synthetic.vault.azure.net/"
BLOB = "https://synthetic.blob.core.windows.net/"
APIM = "https://synthetic-apim.azure-api.net"
ARM = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/x/y"

LIVE_ENV = {
    "PORT": "8080",
    "AI4IA_ENV": "prod",
    "AI4IA_AUTH_PROVIDER": "entra",
    "AI4IA_ALLOW_DEV_AUTH": "False",
    "AI4IA_MODEL_GATEWAY_URL": "https://ca-proxy-synthetic.example.azurecontainerapps.io",
    "AI4IA_MODEL_GATEWAY_ALLOWED_HOSTS": "ca-proxy-synthetic.example.azurecontainerapps.io",
    "AI4IA_MODEL_GATEWAY_AUTH_MODE": "api_key",
    "AI4IA_GATEWAY_ATTEMPTS_V1_STAGED": "False",
    "AI4IA_SESSION_STORE": "cosmos",
    "AI4IA_COSMOS_ENDPOINT": "https://synthetic.documents.azure.com:443/",
    "AI4IA_COSMOS_DATABASE": "ai4ia",
    "AZURE_CLIENT_ID": "39f0bdd7-4df0-4862-858c-fd96208d87cc",
    "APPLICATIONINSIGHTS_CONNECTION_STRING": "InstrumentationKey=00000000-0000-0000-0000-000000000000",
    "AI4IA_OPENAPI_ENABLED": "False",
    "AI4IA_CLAUDE_ENABLED": "true",
    "AI4IA_CLAUDE_EXTERNAL_ENABLED": "False",
    "AI4IA_CLAUDE_GATEWAY_ENABLED": "True",
    "AI4IA_TOOL_AUTO_APPROVE_ENABLED": "True",
    "AI4IA_GROUP_POLICY_ENABLED": "True",
    "AI4IA_GROUP_POLICY_JSON": '{"version": 1}',
    "AI4IA_ASSET_PUBLISHING_ENABLED": "False",
    "AI4IA_HARD_QUOTA_ENABLED": "False",
    "AI4IA_HARD_QUOTA_ROLLOUT_ID": "",
    "AI4IA_SESSION_DELETION_ENABLED": "True",
    "AI4IA_SESSION_DELETION_ROLLOUT_ID": "deletion-v1-synthetic",
    "AI4IA_MODEL_GATEWAY_API_KEY": "synthetic-proxy-key",
    "AI4IA_MODEL_GATEWAY_API_KEY_HEADER": "S7P-KEY",
    "AI4IA_REALTIME_GATEWAY_API_KEY": "synthetic-realtime-key",
    "AI4IA_REALTIME_GA_ENABLED": "true",
    "AI4IA_REALTIME_PROTOCOL": "ga",
    "AI4IA_REALTIME_GA_BASE_URL": APIM + "/openai/v1",
    "AI4IA_REALTIME_GA_GATEWAY_API_KEY": "synthetic-realtime-ga-key",
    "AI4IA_SPEECH_VOICE_LIVE_GATEWAY_API_KEY": "synthetic-voice-key",
    "AI4IA_ENTRA_TENANT_ID": "00000000-0000-0000-0000-000000000001",
    "AI4IA_ENTRA_AUDIENCE": "00000000-0000-0000-0000-000000000002",
    "AI4IA_MEMORY_STORE": "cosmos",
    "AI4IA_AUTO_SUMMARIZATION_ENABLED": "true",
    "AI4IA_ADMIN_SUBJECTS": "00000000-0000-0000-0000-000000000003",
    "AI4IA_PROXY_PRIORITIES_ENABLED": "true",
    "AI4IA_REALTIME_ENABLED": "true",
    "AI4IA_REALTIME_API_VERSION": "2025-04-01-preview",
    "AI4IA_REALTIME_BASE_URL": APIM + "/openai",
    "AI4IA_REALTIME_ALLOWED_ORIGINS": "https://ca-web-synthetic.example.azurecontainerapps.io",
    "AI4IA_REALTIME_TOOLS_ENABLED": "true",
    "AI4IA_VOICE_PROVIDER_ALLOWLIST": "azure_openai,speech_voice_live",
    "AI4IA_VOICE_DEFAULT_PROVIDER": "azure_openai",
    "AI4IA_SPEECH_VOICE_LIVE_ENABLED": "true",
    "AI4IA_SPEECH_VOICE_LIVE_BASE_URL": APIM + "/speech",
    "AI4IA_DOCUMENT_UNDERSTANDING_ENABLED": "true",
    "AI4IA_DOCUMENT_BLOB_CONTAINER": "documents",
    "AI4IA_CU_BASE_URL": "https://synthetic.cognitiveservices.azure.com",
    "AI4IA_CU_API_VERSION": "2025-11-01",
    "AI4IA_CU_COMPLETION_MODEL": "gpt-5.2",
    "AI4IA_CU_COMPLETION_DEPLOYMENT": "gpt-5.2-synthetic-eastus2-glbl",
    "AI4IA_CU_EMBEDDING_MODEL": "text-embedding-3-large",
    "AI4IA_CU_EMBEDDING_DEPLOYMENT": "text-embedding-3-large-synthetic-eastus2-glbl",
    "AI4IA_CU_PREVIEW_ENABLED": "true",
    "AI4IA_DOCUMENT_BLOB_ACCOUNT_URL": BLOB,
    "AI4IA_DOCUMENT_COMPUTE_ENABLED": "true",
    "AI4IA_CODE_INTERPRETER_BASE_URL": APIM + "/code-interpreter",
    "AI4IA_CODE_INTERPRETER_MODEL": "gpt-5.4-mini-synthetic-eastus2-glbl",
    "AI4IA_CODE_INTERPRETER_AUTH_MODE": "api_key",
    "AI4IA_CODE_INTERPRETER_API_KEY": "synthetic-ci-key",
    "AI4IA_CODE_INTERPRETER_RAW_FILES_ENABLED": "true",
    "AI4IA_DURABLE_WORKFLOWS_ENABLED": "true",
    "AI4IA_DURABLE_TASK_ENDPOINT": "https://synthetic.eastus2.durabletask.io",
    "AI4IA_DURABLE_TASK_HUB_NAME": "ai4ia",
    "AI4IA_DURABLE_WORKFLOW_TIMEOUT_SECONDS": "1800",
    "AI4IA_WORKFLOW_APPROVALS_ENABLED": "False",
    "AI4IA_WORKFLOW_SCHEDULING_ENABLED": "False",
    "AI4IA_INLINE_DOCUMENT_COMPUTE_ENABLED": "true",
    "AI4IA_INLINE_ATTACHMENT_BLOB_CONTAINER": "ephemeral-attachments",
    "AI4IA_IMAGE_GENERATION_ENABLED": "True",
    "AI4IA_IMAGE_EDITING_ENABLED": "True",
    "AI4IA_VIDEO_GENERATION_ENABLED": "True",
    "AI4IA_IMAGE_BLOB_ACCOUNT_URL": BLOB,
    "AI4IA_IMAGE_BLOB_CONTAINER": "images",
    "AI4IA_VIDEO_BLOB_ACCOUNT_URL": BLOB,
    "AI4IA_VIDEO_BLOB_CONTAINER": "videos",
    "AI4IA_PHOTO_AVATARS_ENABLED": "True",
    "AI4IA_PHOTO_AVATAR_BLOB_ACCOUNT_URL": BLOB,
    "AI4IA_PHOTO_AVATAR_BLOB_CONTAINER": "avatars",
    "AI4IA_PHOTO_AVATAR_MAX_PER_USER": "5",
    "AI4IA_PHOTO_AVATAR_MAX_CREATIONS_PER_DAY": "5",
    "AI4IA_PHOTO_AVATAR_LIVE_MAX_MINUTES_PER_SESSION": "10",
    "AI4IA_PHOTO_AVATAR_LIVE_IDLE_TIMEOUT_SECONDS": "120",
    "AI4IA_SEARCH_ENDPOINT": "https://synthetic.search.windows.net",
    "AI4IA_SEARCH_INDEX_PER_USER": "True",
    "AI4IA_CUSTOM_TOOLS_ENABLED": "true",
    "AI4IA_CUSTOM_TOOLS_SECRET_VAULT_URI": VAULT,
    "AI4IA_OFFICIAL_MCP_ENABLED": "true",
    "AI4IA_OFFICIAL_MCP_GATEWAY_URL": APIM,
    "AI4IA_OFFICIAL_MCP_SUBSCRIPTION_KEY": "synthetic-mcp-key",
    "AI4IA_WEB_SEARCH_ENABLED": "true",
    "AI4IA_WEB_SEARCH_MAX_RESULTS": "5",
    "AI4IA_WEB_SEARCH_MAX_CONTENT_CHARS": "6000",
    "AI4IA_WEBIQ_API_KEY": "synthetic-webiq-key",
    "AI4IA_METRICS_ENDPOINT": "https://eastus2.metrics.monitor.azure.com",
    "AI4IA_METRICS_CONTAINER_APP_RESOURCE_ID": ARM,
    "AI4IA_METRICS_COSMOS_RESOURCE_ID": ARM,
    "AI4IA_METRICS_SEARCH_RESOURCE_ID": ARM,
    "AI4IA_METRICS_SEARCH_ENDPOINT": "https://eastus.metrics.monitor.azure.com",
    "AI4IA_LOG_ANALYTICS_WORKSPACE_ID": "00000000-0000-0000-0000-000000000004",
    "AI4IA_LOG_ANALYTICS_WORKSPACE_RESOURCE_ID": ARM,
    "AI4IA_PRIVATE_RECOVERY_CANDIDATE": "false",
    "AI4IA_PRIVATE_COSMOS_REQUIRED": "true",
    "AI4IA_SHARED_GATEWAY_ENABLED": "true",
    "AI4IA_SHARED_GATEWAY_DEPLOYMENTS": "gpt-5.4-mini-synthetic-eastus2-dz",
    "AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST": '{"contractVersion": "2.2.0"}',
    "AI4IA_APPS_GATEWAY_ENABLED": "true",
}


def _legacy_env() -> frozenset[str]:
    tree = ast.parse(RELEASE_SCRIPT.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and [getattr(t, "id", None) for t in node.targets] == ["LEGACY_ENV"]:
            call = node.value
            assert isinstance(call, ast.Call) and getattr(call.func, "id", None) == "frozenset"
            return frozenset(ast.literal_eval(call.args[0]))
    raise AssertionError("LEGACY_ENV not found in the release script")


def _settings(monkeypatch, env):
    import os

    from ai4ia_api.config import Settings

    for name in list(os.environ):
        if name.startswith("AI4IA_") or name in LIVE_ENV:
            monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return Settings(_env_file=None)  # type: ignore[call-arg]


def test_legacy_env_names_are_all_present_in_the_live_fixture():
    legacy = _legacy_env()
    assert legacy <= set(LIVE_ENV)
    assert "AI4IA_APPS_GATEWAY_ENABLED" not in legacy
    assert not {"AI4IA_OFFICIAL_MCP_GATEWAY_URL", "AI4IA_CU_BASE_URL", "AI4IA_WEBIQ_API_KEY"} & legacy


@pytest.mark.parametrize("keep_legacy_mcp", [False, True])
def test_live_env_minus_legacy_rows_starts_with_the_apps_flag_on(monkeypatch, keep_legacy_mcp):
    legacy = _legacy_env()
    if not keep_legacy_mcp:
        legacy |= {"AI4IA_OFFICIAL_MCP_GATEWAY_URL", "AI4IA_OFFICIAL_MCP_SUBSCRIPTION_KEY"}
    settings = _settings(monkeypatch, {k: v for k, v in LIVE_ENV.items() if k not in legacy})

    settings.validate_runtime()

    assert settings.apps_gateway_enabled and settings.shared_gateway_strict
    assert settings.official_mcp_enabled
    assert settings.apps_toolbox_mcp_endpoint == (
        "https://ca-pegw-eus2-s7p-apps.thankfulbay-dd5d4573.eastus2.azurecontainerapps.io"
        "/ai4ia/v1/foundry/toolboxes/ai4ia-toolbox/mcp"
    )
    assert settings.official_mcp_gateway_url is None
    assert settings.official_mcp_subscription_key is None
    # The retained direct CU URL is ignored; Content Understanding rides the apps route.
    assert settings.apps_content_understanding_enabled
    assert settings.cu_base_url == (
        "https://ca-pegw-eus2-s7p-apps.thankfulbay-dd5d4573.eastus2.azurecontainerapps.io/ai4ia/v1"
    )
    assert settings.cu_api_key is None
    assert settings.document_upload_limit_bytes == 44_040_192
    assert "model_gateway_url" not in settings.model_fields_set
    assert not (settings.realtime_enabled or settings.speech_voice_live_enabled
                or settings.photo_avatars_enabled)
    assert settings.voice_provider_allowlist_list == ["azure_openai"]


@pytest.fixture
def release(monkeypatch):
    import importlib
    import logging

    monkeypatch.syspath_prepend(str(RELEASE_SCRIPT.parent))
    # The hosted ARM transport suppresses logs for its standalone process.
    previous = logging.root.manager.disable
    try:
        return importlib.import_module("apps_gateway_release")
    finally:
        logging.disable(previous)


@pytest.mark.parametrize("create", [False, True])
def test_signed_avatar_profile_starts_on_the_apps_lane_without_legacy_voice(monkeypatch, release, create):
    initial = {key: value for key, value in LIVE_ENV.items() if key not in _legacy_env()}
    rows = [{"name": key, "value": value} for key, value in initial.items()]
    approval = {
        "profile": "avatar-text-v1" if create else "avatar-use-v1", "receiptSha256": release.digest({}),
        "claim": "groups", "value": "11111111-2222-4333-8444-555555555555",
        "voiceOrigin": "wss://synthetic-private.azure-api.net", "model": "gpt-realtime",
        "liveMaxSeconds": 123, "previewCopy": create,
    }
    release.avatar_profile({}, {"containers": [{"env": rows}]}, approval, "web.example.test")
    result = {row["name"]: row["value"] for row in rows}
    settings = _settings(monkeypatch, result)
    settings.validate_runtime()
    assert settings.shared_gateway_strict and settings.apps_speech_base
    assert settings.apps_avatars_enabled and settings.apps_speech_avatar_only
    assert settings.apps_avatar_text_create_enabled is create and not settings.apps_avatar_delete_enabled
    assert settings.apps_avatar_live_max_seconds == 123
    assert settings.speech_voice_live_enabled and settings.voice_provider_allowlist_list == ["speech_voice_live"]
    assert settings.realtime_allowed_origin_list == ["https://web.example.test"]
    assert not settings.realtime_enabled and not settings.realtime_tools_enabled
    assert not settings.speech_voice_live_gateway_api_key and not settings.speech_voice_live_base_url
    assert settings.apps_video_jobs_mode == "off"
    for key in initial.keys() - {"AI4IA_GROUP_POLICY_JSON", "AI4IA_VOICE_PROVIDER_ALLOWLIST", "AI4IA_VOICE_DEFAULT_PROVIDER"}:
        assert result[key] == initial[key]


def test_admin_text_target_is_non_video_and_starts(monkeypatch, release):
    """The reviewed avatar-text-v1 target over the existing admin subjects, 60-second limit."""
    import asyncio
    import os
    from unittest.mock import patch

    from ai4ia_api.policy.models import parse_policy_config
    from ai4ia_api.video_jobs import observe_headers, verify_cleanup
    from ai4ia_api.video_jobs.transport import VideoGatewayError
    from tests.test_video_header_observation import AVATAR_ROWS

    initial = {key: value for key, value in LIVE_ENV.items() if key not in _legacy_env()}
    approval = {
        "profile": "avatar-text-v1", "receiptSha256": release.digest({}), "claim": "admins",
        "value": "AI4IA_ADMIN_SUBJECTS", "voiceOrigin": "wss://synthetic-private.azure-api.net",
        "model": "gpt-realtime", "liveMaxSeconds": 60, "previewCopy": True,
    }

    def project(extra):
        rows = [{"name": key, "value": value} for key, value in {**initial, **extra}.items()]
        media = release.avatar_profile({}, {"containers": [{"env": rows}]}, approval, "web.example.test")
        return media, {row["name"]: row["value"] for row in rows}

    media, projected = project({})
    assert release.video_isolated(projected)
    # The observation's avatar fixture holds every row this exact release adds or changes.
    assert set(media["addedEnv"]) | set(media["changedEnv"]) <= AVATAR_ROWS.keys()
    # Both standalone one-shot checks (the observation and the cleanup verification) admit it.
    for check in (observe_headers, verify_cleanup):
        with patch.dict(os.environ, projected, clear=True):
            asyncio.run(check._require_isolation())
    for name in ("AI4IA_APPS_VIDEO_JOBS_MODE", "AI4IA_APPS_MEDIA_ATTRIBUTION_FEATURES",
                 "AI4IA_APPS_GATEWAY_CONFIG_PATH"):
        for check in (observe_headers, verify_cleanup):
            with patch.dict(os.environ, {**projected, name: ""}, clear=True), pytest.raises(VideoGatewayError):
                asyncio.run(check._require_isolation())
        for value in ("", "synthetic"):
            with pytest.raises(release.Refused):
                project({name: value})
    settings = _settings(monkeypatch, projected)
    settings.validate_runtime()
    assert settings.apps_avatars_enabled and settings.apps_speech_avatar_only
    assert settings.apps_avatar_text_create_enabled and not settings.apps_avatar_delete_enabled
    assert settings.apps_avatar_live_max_seconds == 60 and settings.apps_video_jobs_mode == "off"
    policy = parse_policy_config(settings.group_policy_json or "")
    assert policy.uses_admin_subjects and policy.domains["avatars"].mappings[0].claim == "admins"


@pytest.mark.parametrize("claim", ["groups", "subject"])
def test_signed_video_projection_starts_without_modifying_the_ordinary_policy(monkeypatch, release, claim):
    import hashlib
    from datetime import datetime

    from ai4ia_api.video_jobs import issuance

    initial = {key: value for key, value in LIVE_ENV.items() if key not in _legacy_env()}
    rows = [{"name": key, "value": value} for key, value in initial.items()]
    template = {"containers": [{"env": rows}]}
    data = issuance.PACKAGED_PATH.read_bytes()
    tenant, subject = initial["AI4IA_ENTRA_TENANT_ID"], initial["AI4IA_ADMIN_SUBJECTS"]
    approval = {
        "profile": "video-qualification-v1", "receiptSha256": release.digest({}),
        "authorizationId": "00000000-0000-4000-8000-000000000010",
        "grantSha256": hashlib.sha256(data).hexdigest(),
        "pilotSha256": hashlib.sha256(f"ai4ia.video-pilot/v1\n{tenant}\n{subject}".encode()).hexdigest(),
        "claim": claim,
        "startsAt": "2026-12-29T01:00:00.123Z", "expiresAt": "2026-12-29T01:30:00.123Z",
    }
    approval["value"] = hashlib.sha256(
        f"ai4ia.video-subject/v1\n{release.digest(approval)}\n{tenant}\n{subject}".encode()
    ).hexdigest() if claim == "subject" else "11111111-2222-4333-8444-555555555555"
    with monkeypatch.context() as scoped:
        scoped.setattr(release.time, "time", lambda: datetime.fromisoformat(approval["startsAt"]).timestamp())
        projection = release.video_profile({}, template, approval)
    settings = _settings(monkeypatch, {row["name"]: row["value"] for row in rows})
    settings.validate_runtime()
    assert settings.video_qualification.release == projection["release"]
    assert settings.video_qualification.start.microsecond == settings.video_qualification.end.microsecond == 123000
    assert settings.group_policy_json == initial["AI4IA_GROUP_POLICY_JSON"]
    assert settings.apps_video_jobs_pilot_principals == f"{tenant}/{subject}"
    assert not settings.media_attribution_features


def test_video_window_over_the_admin_text_avatar_starts_scoped_and_unobservable(monkeypatch, release):
    """The signed window over the unchanged admin avatar-text-v1 60-second profile; no diagnostic runs."""
    import asyncio
    import hashlib
    import os
    from copy import deepcopy
    from datetime import datetime
    from unittest.mock import patch

    from ai4ia_api.policy.models import parse_policy_config
    from ai4ia_api.video_jobs import issuance, observe_headers, qualification
    from ai4ia_api.video_jobs.transport import VideoGatewayError

    initial = {key: value for key, value in LIVE_ENV.items() if key not in _legacy_env()}
    tenant, subject = initial["AI4IA_ENTRA_TENANT_ID"], initial["AI4IA_ADMIN_SUBJECTS"]
    initial["AI4IA_ADMIN_SUBJECTS"] = f"{subject},00000000-0000-0000-0000-000000000005"
    rows = [{"name": key, "value": value} for key, value in initial.items()]
    template = {"containers": [{"env": rows}]}
    release.avatar_profile({}, template, {
        "profile": "avatar-text-v1", "receiptSha256": release.digest({}), "claim": "admins",
        "value": "AI4IA_ADMIN_SUBJECTS", "voiceOrigin": "wss://synthetic-private.azure-api.net",
        "model": "gpt-realtime", "liveMaxSeconds": 60, "previewCopy": True,
    }, "web.example.test")
    serving = deepcopy(template)
    avatar = {row["name"]: row["value"] for row in rows}
    approval = {
        "profile": "video-qualification-v1", "receiptSha256": release.digest({}),
        "authorizationId": "00000000-0000-4000-8000-000000000011",
        "grantSha256": hashlib.sha256(issuance.PACKAGED_PATH.read_bytes()).hexdigest(),
        "pilotSha256": hashlib.sha256(f"ai4ia.video-pilot/v1\n{tenant}\n{subject}".encode()).hexdigest(),
        "claim": "groups", "value": "11111111-2222-4333-8444-555555555555",
        "startsAt": "2026-12-29T01:00:00Z", "expiresAt": "2026-12-29T01:30:00Z",
    }
    with monkeypatch.context() as scoped:
        scoped.setattr(release.time, "time", lambda: datetime.fromisoformat(approval["startsAt"]).timestamp())
        projection = release.video_profile({}, template, approval, serving=serving, domain="web.example.test")
    combined = {row["name"]: row["value"] for row in rows}
    assert {key: value for key, value in combined.items() if key not in projection["addedEnv"]} == avatar
    settings = _settings(monkeypatch, combined)
    settings.validate_runtime()
    assert settings.video_qualification.release == projection["release"]
    assert settings.video_qualification.authorization == hashlib.sha256(
        f"ai4ia.video-authorization/v2\n{approval['authorizationId']}".encode()
    ).hexdigest()
    assert settings.video_qualification.video_grant.allow == (qualification.FIRST_MODEL,)
    assert settings.apps_video_jobs_paid_models == qualification.FIRST_MODEL
    expanded = json.loads(combined["AI4IA_APPS_VIDEO_QUALIFICATION_WINDOW"])
    expanded["domains"]["videoModels"]["mappings"][0]["allow"] = list(qualification.PILOT_ORDER)
    with pytest.raises(RuntimeError, match="Video qualification"):
        _settings(monkeypatch, {
            **combined, "AI4IA_APPS_VIDEO_QUALIFICATION_WINDOW": json.dumps(expanded),
            "AI4IA_APPS_VIDEO_JOBS_PAID_MODELS": ",".join(qualification.PILOT_ORDER),
        }).validate_runtime()
    assert settings.apps_video_jobs_pilot_principals == f"{tenant}/{subject}"
    assert len(settings.admin_subject_set) == 2 and settings.group_policy_json == avatar["AI4IA_GROUP_POLICY_JSON"]
    assert settings.apps_avatars_enabled and settings.apps_speech_avatar_only
    assert settings.apps_avatar_text_create_enabled and not settings.apps_avatar_delete_enabled
    assert settings.apps_avatar_live_max_seconds == 60 and settings.voice_provider_allowlist_list == ["speech_voice_live"]
    assert parse_policy_config(settings.group_policy_json or "").domains["avatars"].mappings[0].claim == "admins"
    assert not settings.media_attribution_features
    # The standalone observation refuses this revision before any send; the avatar-only revision passes.
    with patch.dict(os.environ, combined, clear=True), pytest.raises(VideoGatewayError):
        asyncio.run(observe_headers._require_isolation())
    with patch.dict(os.environ, avatar, clear=True):
        asyncio.run(observe_headers._require_isolation())


def test_missing_apps_toolbox_grant_cannot_fall_back_to_retained_apim(monkeypatch, tmp_path):
    env = {k: v for k, v in LIVE_ENV.items() if k not in _legacy_env()}
    current = _settings(monkeypatch, env)
    manifest = json.loads(current.shared_gateway_activation_manifest)
    del manifest["foundryToolboxMcpPath"]
    path = tmp_path / "apps.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    settings = _settings(monkeypatch, {**env, "AI4IA_APPS_GATEWAY_CONFIG_PATH": str(path)})
    with pytest.raises(RuntimeError, match="Official MCP requires a Foundry toolbox MCP path"):
        settings.validate_runtime()
    settings.official_mcp_enabled = False
    settings.validate_runtime()


def test_missing_apps_cu_grant_cannot_fall_back_to_the_direct_cu_url(monkeypatch, tmp_path):
    env = {k: v for k, v in LIVE_ENV.items() if k not in _legacy_env()}
    current = _settings(monkeypatch, env)
    manifest = json.loads(current.shared_gateway_activation_manifest)
    del manifest["contentUnderstandingPath"]
    path = tmp_path / "apps.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    settings = _settings(monkeypatch, {**env, "AI4IA_APPS_GATEWAY_CONFIG_PATH": str(path)})
    assert settings.cu_base_url is None and not settings.apps_content_understanding_enabled
    with pytest.raises(RuntimeError, match="manifest's Content Understanding path"):
        settings.validate_runtime()
    settings.document_understanding_enabled = False
    settings.cu_preview_enabled = False
    settings.validate_runtime()


def test_same_fixture_without_the_flag_row_refuses_startup(monkeypatch):
    legacy = _legacy_env()
    env = {k: v for k, v in LIVE_ENV.items() if k not in legacy and k != "AI4IA_APPS_GATEWAY_ENABLED"}
    # The kept Claude row alone already refuses once the apps lane stops neutralising it.
    with pytest.raises(RuntimeError, match="AI4IA_CLAUDE_ENABLED"):
        _settings(monkeypatch, env).validate_runtime()

    # Without the rows the apps lane neutralises, the refusal is the retired proxy itself.
    neutralised = {"AI4IA_CLAUDE_ENABLED", "AI4IA_CLAUDE_EXTERNAL_ENABLED", "AI4IA_DOCUMENT_COMPUTE_ENABLED",
                   "AI4IA_INLINE_DOCUMENT_COMPUTE_ENABLED"}
    bare = {k: v for k, v in env.items() if k not in neutralised}
    with pytest.raises(RuntimeError, match="app-local model proxy is retired"):
        _settings(monkeypatch, bare).validate_runtime()
