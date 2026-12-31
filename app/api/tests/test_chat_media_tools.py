"""Exercise real chat selection, dispatch and persistence without a provider."""
from __future__ import annotations

import asyncio
import json

import pytest

from ai4ia_api.auth.dependencies import get_current_user
from ai4ia_api.images.artifacts import ImageArtifactStore
from ai4ia_api.library.blob_store import InMemoryBlobStore
from ai4ia_api.video_jobs.issuance import load_video_prices
from tests.conftest import stream_like_gateway
from tests.test_apps_video_jobs import CONSENT, PLACED, PRICES, PROMPT, _env
from tests.test_image_api import FakeImageGateway


class MediaGateway(FakeImageGateway):
    def __init__(self):
        super().__init__()
        self.offered = []
        self.results = []
        self.tool = ""
        self.args = {}
        self.during_call = None

    async def complete(self, *, messages, params=None, **kwargs):
        names = [t["function"]["name"] for t in (params or {}).get("tools", [])]
        self.offered.extend(names)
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
    {"durationSeconds": 100}, {"negativePrompt": "not supported"}, {"audio": "false"},
])
def test_invalid_video_draft_has_no_effect(media, extra):
    sid = _select(media, "draft_video")
    media.chat.args = {"prompt": PROMPT, "model": PLACED[0], **extra}
    assert not _turn(media, sid)
    assert "error" in media.chat.results[0]
    assert not media.gateway.requests and asyncio.run(media.service.allowance.claimed_total()) == 0


@pytest.mark.parametrize("seconds", [8, "auto"])
def test_profile_settings_and_packaged_price_survive_the_draft(media, seconds):
    sid = _select(media, "draft_video")
    media.service.prices = load_video_prices()
    media.clock.now = next(iter(media.service.prices.values())).valid_from
    media.chat.args = {
        "model": PLACED[1], "prompt": PROMPT, "optionId": "1080p-24",
        "durationSeconds": seconds, "cameraMotion": "dolly_in", "audio": True,
    }
    [card] = _turn(media, sid)
    draft = card["videoDraft"]
    row = next(p for p in media.get("/capability").json()["profiles"] if p["id"] == PLACED[1])
    rate = next(o["rate"]["usd"] for o in row["options"] if o["id"] == "1080p-24")
    assert rate > 0 and draft["estimatedUsd"] == (None if seconds == "auto" else seconds * rate)
    assert draft["settings"]["durationSeconds"] == seconds
    assert draft["settings"]["fps"] == 24 and draft["settings"]["resolution"] == "1080p"
    assert draft["settings"]["cameraMotion"] == "dolly_in" and draft["settings"]["audio"]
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
