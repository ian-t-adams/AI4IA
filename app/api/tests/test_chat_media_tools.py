"""Exercise real chat selection, dispatch and persistence without a provider."""
from __future__ import annotations

import asyncio
import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from ai4ia_api.auth.dependencies import get_current_user
from ai4ia_api.gateway.client import ModelGatewayClient
from ai4ia_api.images.artifacts import ImageArtifactStore
from ai4ia_api.library.blob_store import InMemoryBlobStore
from ai4ia_api.video_jobs.issuance import load_video_prices
from tests.conftest import stream_like_gateway
from tests.test_apps_video_jobs import ALL_IDS, CONSENT, PLACED, PRICES, PROMPT, _env
from tests.test_image_api import TINY_PNG_B64, FakeImageGateway
from tests.test_publication_execution_api import publish, published_api as published_api
from tests.test_video_member_access import member_env


class MediaGateway(FakeImageGateway):
    def __init__(self):
        super().__init__()
        self.offered = []
        self.parameters = {}
        self.results = []
        self.tool = ""
        self.args = {}
        self.during_call = None

    async def complete(self, *, messages, params=None, **kwargs):
        names = [t["function"]["name"] for t in (params or {}).get("tools", [])]
        self.offered.extend(names)
        self.parameters.update({
            t["function"]["name"]: t["function"]["parameters"] for t in (params or {}).get("tools", [])
        })
        if messages[-1]["role"] == "tool":
            self.results.append(json.loads(messages[-1]["content"]))
            answer = {"role": "assistant", "content": "Finished."}
        elif self.tool in names:
            if self.during_call:
                self.during_call()
            answer = {"role": "assistant", "content": "", "tool_calls": [{
                "id": "same-call-id", "type": "function",
                "function": {"name": self.tool, "arguments": json.dumps(self.args)},
            }]}
        else:
            answer = {"role": "assistant", "content": "Not available."}
        return {"choices": [{"message": answer}]}

    async def stream(self, **kwargs):
        async for chunk in stream_like_gateway(await self.complete(**kwargs)):
            yield chunk


@pytest.fixture
def media():
    env = _env(image_generation_enabled=True)
    env.app.state.gateway = env.chat = MediaGateway()
    env.app.state.image_artifacts = ImageArtifactStore(InMemoryBlobStore())
    try:
        yield env
    finally:
        env.close()


def _select(env, tool, *, agent=False):
    env.chat.tool = tool
    body = {"model": "gpt-5.2"}
    if agent:
        result = env.client.post("/api/agents", json={
            "name": "artist", "systemPrompt": "Use the requested tool.", "tools": [tool],
        })
        assert result.is_success, result.text
        body["agentName"] = "artist"
    else:
        body["toolOverrides"] = {"added": [tool]}
    session = env.client.post("/api/sessions", json=body)
    assert session.is_success, session.text
    return session.json()["id"]


def _turn(env, sid):
    response = env.client.post("/api/chat", json={
        "sessionId": sid, "stream": False, "content": "Prepare the requested media. Private unrelated context.",
    })
    assert response.status_code == 200, response.text
    return response.json()["message"].get("attachments", [])


def _tools(env, owner="owner-a"):
    response = env.client.get("/api/tools", headers={"x-test-user": owner})
    return {t["name"] for t in response.json()["tools"] if t["available"] and t["selectable"]}


async def test_each_advertised_image_reaches_the_issued_route_once_per_surface(media, monkeypatch, caplog):
    """Exercise the real image adapter even inside a multi-call chat turn."""
    calls = []

    async def token(scope):
        return "synthetic-bearer"

    def handler(request):
        request_id = str(uuid4())
        calls.append((request, request_id))
        return httpx.Response(
            200, json={"data": [{"b64_json": TINY_PNG_B64}]}, headers={"x-gw-request-id": request_id},
        )

    caplog.set_level("INFO", logger="ai4ia_api.gateway.response_metadata")
    settings = media.app.state.settings
    manifest = settings.validate_shared_gateway()
    models = media.client.get("/api/images/options").json()["models"]
    assert models
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(settings, http, shared_gateway_token_provider=token)
        monkeypatch.setattr(media.chat, "generate_image", gateway.generate_image)
        for option in models:
            model = option["id"]
            body = {"model": model, "prompt": PROMPT, "size": "1024x1024", "quality": "auto"}
            standalone = media.client.post("/api/images/generations", json=body)
            assert standalone.status_code == 200 and standalone.json()["images"] == [{"b64": TINY_PNG_B64}]
            sid = _select(media, "generate_image")
            direct = media.client.post("/api/images/session-generations", json={
                **body, "sessionId": sid, "intentId": str(uuid4()),
            })
            assert direct.status_code == 200, direct.text
            media.chat.args = body
            [tool_image] = _turn(media, sid)
            [session_image] = direct.json()["messages"][-1]["attachments"]
            assert session_image["id"] != tool_image["id"]
            for image in (session_image, tool_image):
                assert image["kind"] == "image" and image["model"] == model
                path = f"/api/images/artifacts/{image['id']}"
                assert media.client.get(path).content == base64.b64decode(TINY_PNG_B64)
                assert media.client.get(path, headers={"x-test-user": "owner-b"}).status_code == 404
            assert len(calls) == 3
            for request, request_id in calls:
                assert json.loads(request.content)["model"] == manifest.models[model]
                assert str(request.url) in {
                    manifest.base_url + path for path in manifest.model_operations[model]
                    if path.endswith("/images/generations")
                }
                assert f"gatewayRequestId={request_id}" in caplog.text
            calls.clear()


@pytest.mark.parametrize("agent", [False, True])
@pytest.mark.parametrize(("tool", "model", "kind"), [
    ("generate_image", "gpt-image-2", "image"), ("draft_video", PLACED[0], "video_draft"),
])
def test_structured_media_precedes_final_prose_and_survives_reload(media, agent, tool, model, kind):
    sid = _select(media, tool, agent=agent)
    media.chat.args = {"prompt": PROMPT, "model": model}
    response = media.client.post("/api/chat", json={"sessionId": sid, "stream": True, "content": "Create."})
    assert response.status_code == 200 and response.text.rstrip().endswith("data: [DONE]")
    events = [json.loads(line[6:]) for line in response.text.splitlines()
              if line.startswith("data: ") and line != "data: [DONE]"]
    [index] = [i for i, event in enumerate(events) if "mediaAttachment" in event]
    assert index < next(i for i, event in enumerate(events) if "choices" in event)
    attachment = events[index]["mediaAttachment"]
    assert attachment["kind"] == kind
    path = f"/api/sessions/{sid}/messages"
    reply = next(m for m in media.client.get(path).json() if m["id"] == events[0]["metadata"]["assistantMessageId"])
    assert reply["content"] == "Finished." and reply["attachments"] == [attachment]
    assert media.client.get(path, headers={"x-test-user": "owner-b"}).status_code == 404
    if kind == "image":
        assert media.client.get(f"/api/images/artifacts/{attachment['id']}").status_code == 200
    else:
        assert attachment["videoDraft"]["prompt"] == PROMPT
    assert not media.gateway.requests


@pytest.mark.parametrize("agent", [False, True])
def test_image_call_is_private_and_claimed_once_even_across_turn_rebuilds(media, agent):
    assert "generate_image" in _tools(media)
    sid = _select(media, "generate_image", agent=agent)
    media.chat.args = {"prompt": PROMPT, "model": "gpt-image-2"}
    [image] = _turn(media, sid)
    assert image["kind"] == "image" and media.chat.results[0]["artifact_id"] == image["id"]
    assert "draft_video" not in media.chat.offered
    path = f"/api/images/artifacts/{image['id']}"
    assert media.client.get(path).status_code == 200
    assert media.client.get(path, headers={"x-test-user": "owner-b"}).status_code == 404
    assert not _turn(media, sid)
    assert "already claimed" in media.chat.results[-1]["error"]
    assert [c["prompt"] for c in media.chat.calls] == [PROMPT]
    usage = media.client.get("/api/usage").json()
    assert usage["userId"] == "owner-a"
    assert [m["requests"] for m in usage["byModel"] if m["model"] == "gpt-image-2"] == [1]


def test_uncertain_image_outcome_still_consumes_the_call(media):
    sid = _select(media, "generate_image")
    media.chat.args = {"prompt": PROMPT, "model": "gpt-image-2"}
    media.chat.empty = True
    [failure] = _turn(media, sid)
    assert failure["kind"] == "image_error"
    media.chat.empty = False
    assert not _turn(media, sid) and len(media.chat.calls) == 1
    assert "already claimed" in media.chat.results[-1]["error"]
    [image] = _turn(media, _select(media, "generate_image"))
    assert image["kind"] == "image" and len(media.chat.calls) == 2


@pytest.mark.parametrize("agent", [False, True])
def test_video_call_only_drafts_then_requires_separate_human_consent(media, agent):
    assert "draft_video" in _tools(media)
    assert "draft_video" not in _tools(media, "outsider")
    sid = _select(media, "draft_video", agent=agent)
    media.chat.args = {"prompt": PROMPT, "model": PLACED[0]}
    [card] = _turn(media, sid)
    assert card["kind"] == "video_draft"
    assert "generate_image" not in media.chat.offered
    assert media.chat.results[0]["submitted"] is False
    draft = card["videoDraft"]
    assert draft["prompt"] == PROMPT and draft["estimatedUsd"] == PRICES[PLACED[0]]
    path = f"/api/sessions/{sid}/messages"
    assert any(m.get("attachments") == [card] for m in media.client.get(path).json())
    assert media.client.get(path, headers={"x-test-user": "owner-b"}).status_code == 404
    assert media.submit(consent={**CONSENT, "externalProcessing": False}).status_code == 400
    assert not media.gateway.requests and not media.chat.calls
    assert asyncio.run(media.service.allowance.claimed_total()) == 0
    assert asyncio.run(media.service.store.handles("owner-a")) == []
    assert media.submit().status_code == 202
    assert media.gateway.calls("POST") == 1
    assert "draft_video" in _tools(media)  # other issued profiles still available


@pytest.mark.parametrize("extra", [
    {"consent": CONSENT}, {"prompt": "https://example.invalid"}, {"optionId": "invented"},
    {"prompt": "A 2.5 meter waterfall"},
    {"optionId": "default"}, {"optionId": "1080p"}, {"durationSeconds": 6}, {"audio": False},
    {"aspectRatio": "9:16"}, {"resolution": "480P"}, {"fps": 25}, {"seed": 42}, {"cfgScale": 0.5},
    {"cameraMotion": "static"}, {"promptExpansion": "balanced"}, {"negativePrompt": "sky"},
    {"unknown": None},
])
def test_invalid_video_draft_has_no_effect(media, extra):
    sid = _select(media, "draft_video")
    media.chat.args = {"prompt": PROMPT, "model": PLACED[0], **extra}
    assert not _turn(media, sid)
    assert "error" in media.chat.results[0]
    assert not media.gateway.requests and asyncio.run(media.service.allowance.claimed_total()) == 0


def test_member_drafts_follow_submit_prompt_rules_without_submitting():
    env = member_env()
    try:
        env.app.state.gateway = env.chat = MediaGateway()
        sid = _select(env, "draft_video")
        args = {"model": PLACED[-1], "prompt": "A 2.5 meter waterfall"}
        env.chat.args = args
        [card] = _turn(env, sid)
        assert card["videoDraft"]["prompt"] == "A 2.5 meter waterfall"
        for change in ({"prompt": "192.168.0.1"}, {"prompt": "https://example.com"}, {"negativePrompt": "sky"}):
            env.chat.args = {**args, **change}
            assert not _turn(env, sid) and "error" in env.chat.results[-1]
        assert not env.gateway.requests and asyncio.run(env.service.allowance.claimed_total()) == 0
    finally:
        env.close()


@pytest.mark.parametrize(("tool", "model", "kind"), [
    ("generate_image", "gpt-image-2", "image"), ("draft_video", PLACED[0], "video_draft"),
])
def test_published_media_agent_writes_for_consumer_not_author(published_api, media, tool, model, kind):
    client, chat_model, headers, _ = published_api
    state = client.app.state
    state.settings.image_generation_enabled = True
    state.image_artifacts = media.app.state.image_artifacts
    state.gateway = media.chat
    state.video_jobs = SimpleNamespace(
        mode="paid", member_access=False, capability=AsyncMock(return_value=media.get("/capability").json()),
    )
    media.chat.tool, media.chat.args = tool, {"prompt": PROMPT, "model": model}
    head, source = publish(client, chat_model, headers, "agent", "artist", modes=["chat"], tool=tool)
    response = client.post("/api/sessions", headers=headers("Consumer"), json={
        "model": chat_model, "agentName": head["handle"], "libraryDocumentIds": [],
    })
    assert response.status_code == 201, response.text
    session = response.json()
    assert session["userId"] != source["ownerId"]
    result = client.post("/api/chat", headers=headers("Consumer"), json={
        "sessionId": session["id"], "stream": False, "content": "Create.",
    })
    assert result.status_code == 200, result.text
    [attachment] = result.json()["message"]["attachments"]
    assert attachment["kind"] == kind
    path = f"/api/sessions/{session['id']}/messages"
    assert any(m.get("attachments") == [attachment] for m in client.get(path, headers=headers("Consumer")).json())
    assert client.get(path, headers=headers("Author")).status_code == 404
    if kind == "image":
        path = f"/api/images/artifacts/{attachment['id']}"
        assert client.get(path, headers=headers("Consumer")).status_code == 200
        assert client.get(path, headers=headers("Author")).status_code == 404
    else:
        assert state.video_jobs.capability.await_args.args[0].internal_user_id == session["userId"]


@pytest.mark.parametrize(("model", "seconds", "resolution", "fps", "audio", "expansion", "cfg"), [
    ("fal-minimax-h3-max", 5, "480P", None, True, "disabled", None),
    ("fal-minimax-h3-max-turbo", 5, "480P", None, True, "disabled", None),
    ("fal-ltx-2-5-fast", 6, "720p", 25, False, None, None),
    ("fal-ltx-2-5-pro", 6, "720p", 25, False, None, None),
    ("fal-kling-v3-pro-dz", 3, None, None, False, None, 0.5),
])
def test_fixed_profile_settings_and_packaged_price(media, model, seconds, resolution, fps, audio, expansion, cfg):
    sid = _select(media, "draft_video")
    media.service.prices = load_video_prices()
    media.clock.now = next(iter(media.service.prices.values())).valid_from
    media.chat.args = {"model": model, "prompt": PROMPT}
    [card] = _turn(media, sid)
    schema = media.chat.parameters["draft_video"]
    assert set(schema["required"]) == set(schema["properties"]) == {"prompt", "model"}
    assert schema["additionalProperties"] is False
    assert set(schema["properties"]["model"]["enum"]) == set(ALL_IDS)
    draft = card["videoDraft"]
    row = next(p for p in media.get("/capability").json()["profiles"] if p["id"] == model)
    assert draft["model"] == model and draft["estimatedUsd"] == row["estimate"]["usd"] > 0
    assert draft["settings"] == {
        "durationSeconds": seconds, "resolution": resolution, "fps": fps, "aspectRatio": "16:9",
        "audio": audio, "promptExpansion": expansion, "seed": None, "cameraMotion": None,
        "cfgScale": cfg, "negativePromptProvided": False,
    }
    assert not media.gateway.requests


def test_draft_preserves_unknown_profile_price(media):
    sid = _select(media, "draft_video")
    media.service.prices = {}
    media.chat.args = {"model": PLACED[0], "prompt": PROMPT}
    [card] = _turn(media, sid)
    assert card["videoDraft"]["estimatedUsd"] is None
    assert media.chat.results[0]["estimate"]["known"] is False
    assert not media.gateway.requests


def test_availability_is_rechecked_between_offer_and_dispatch(media):
    sid = _select(media, "draft_video")
    media.chat.args = {"prompt": PROMPT, "model": PLACED[0]}
    media.chat.during_call = lambda: setattr(media.service, "allowance", None)
    assert not _turn(media, sid)
    assert media.chat.results == [{"error": "Video generation is unavailable."}]
    assert "draft_video" not in _tools(media)
    media.chat.offered.clear()
    assert not _turn(media, sid)
    assert "draft_video" not in media.chat.offered
    assert not media.gateway.requests


def test_no_image_models_means_no_offer(media):
    sid = _select(media, "generate_image")
    catalog = media.app.state.catalog.model_copy(deep=True)
    catalog.models[:] = [m for m in catalog.models if m.category != "image"]
    media.app.state.catalog = catalog
    assert "generate_image" not in _tools(media)
    assert not _turn(media, sid)
    assert "generate_image" not in media.chat.offered and not media.chat.calls


def test_authenticated_tool_catalog_excludes_media_in_isolation(media):
    names = {"generate_image", "draft_video"}
    assert names <= _tools(media)
    state = media.app.state
    state.settings = state.settings.model_copy(update={"chat_pilot_isolation_enabled": True})
    assert names.isdisjoint(_tools(media))
    media.app.dependency_overrides.pop(get_current_user)
    assert media.client.get("/api/tools").status_code in (401, 403)
