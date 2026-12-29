"""The one module that knows the undocumented photo avatar creation contract.

The creation surface is the Foundry portal's own endpoint (``/CustomAvatar/...``,
``2023-12-01-preview``); it is not in the public REST reference and can change
without notice. Everything provider-shaped that FastAPI needs lives here:

* the exact, separate legacy and apps gateway front paths;
* provider avatar id generation and validation;
* the create body, response parsing, bounded error codes and the state machine
  (an unrecognized state is pending, never success);
* the transport: one admitted, single-attempt create; legacy-only GET retries;
  a single-attempt delete.

Observed contract (read-only, 2026-09-26): ``GET .../photoavatars/{id}`` returns
``{id, projectId, state, createdAt, lastUpdatedAt, supportedModels,
promptImageUri, properties{prompt, gender, age, ethnicity, style}, description}``;
``state`` reached ``Succeeded``; an unknown id is ``404 {"error":{"code":"NotFound"}}``;
the features read returns a JSON array of strings. Avatar ids are scoped to the
account, not the avatar project, which is why APIM accepts only AI4IA-issued ids.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

import httpx
from opentelemetry.instrumentation.utils import suppress_http_instrumentation

from ..config import GatewayAuthMode, Settings, SpeechTransport
from ..gateway.client import ModelGatewayError
from ..gateway.media_attribution import media_headers, media_request_id, observe_media_response
from ..gateway.priority import PRIORITY_HEADER, get_request_priority
from ..hard_quota.dispatch import admitted_dispatch
from ..http_retry import request_with_retry
from ..policy.dispatch import require_apps_avatar_owner
from .catalog import ATTRIBUTE_NAMES, load_photo_avatar_catalog

logger = logging.getLogger(__name__)

API_PATH = "ai4ia-photo-avatars-v1"
APPS_PATH = "/photo-avatars"
PROVIDER_ID_PREFIX = "ai4ia-"
# AI4IA-issued ids: 26 characters, under the receipt redactor's 32-character
# threshold, and inside the provider's own rule below. APIM enforces the same
# stricter pattern (see scripts/gen-voice-provider-catalog.py).
PROVIDER_ID_PATTERN = re.compile(r"^ai4ia-[0-9a-f]{20}$")
PROVIDER_ID_RULE = re.compile(r"^[A-Za-z][\w.-]{1,62}[\dA-Za-z]$")
_ERROR_CODE = re.compile(r"^[A-Za-z0-9._-]{1,80}$")
_STATE_TEXT = re.compile(r"^[A-Za-z]{1,40}$")

# A create answered with one of these was not accepted, so nothing was billed.
# 408, 412 (the proxy's attempt/TTL refusal), every 5xx and any transport
# failure after the request may have left leave acceptance unknown.
DEFINITE_REJECTIONS = frozenset({400, 401, 403, 404, 409, 413, 415, 422, 429})

CREATE_TIMEOUT_SECONDS = 50.0
# SimpleL7Proxy never sends a queued create after this many seconds, which
# bounds how late an unknown create can still be accepted.
CREATE_PROXY_TTL_SECONDS = 45
READ_TIMEOUT_SECONDS = 15.0
FEATURES_TIMEOUT_SECONDS = 5.0

ProviderState = Literal["pending", "succeeded", "failed"]


def new_provider_avatar_id() -> str:
    return PROVIDER_ID_PREFIX + secrets.token_hex(10)


def valid_provider_avatar_id(value: str) -> bool:
    return bool(PROVIDER_ID_PATTERN.fullmatch(value)) and bool(PROVIDER_ID_RULE.fullmatch(value))


def classify_state(raw: Any) -> ProviderState:
    """Map a provider ``state`` to AI4IA's view. Only an exact success is success."""
    text = raw.strip().lower() if isinstance(raw, str) else ""
    if text == "succeeded":
        return "succeeded"
    if text == "failed":
        return "failed"
    # NotStarted, Running and anything unrecognized: keep reconciling.
    return "pending"


class PreviewLink:
    """The provider-issued preview SAS link. It never prints, logs or serializes."""

    __slots__ = ("_url",)

    def __init__(self, url: str) -> None:
        self._url = url

    def reveal(self) -> str:
        """For the bounded preview fetch only."""
        return self._url

    def __repr__(self) -> str:
        return "PreviewLink(<redacted>)"

    __str__ = __repr__

    def __reduce__(self) -> Any:
        raise TypeError("A preview link is not serializable.")


@dataclass(frozen=True)
class ProviderAvatar:
    state: ProviderState
    raw_state: str | None
    preview: PreviewLink | None
    error_code: str | None


def bounded_error_code(body: Any) -> str | None:
    """The provider-owned error code only; messages can echo the prompt."""
    if not isinstance(body, dict):
        return None
    error = body.get("error")
    code = error.get("code") if isinstance(error, dict) else body.get("code")
    return code if isinstance(code, str) and _ERROR_CODE.fullmatch(code) else None


def parse_avatar(body: Any) -> ProviderAvatar:
    if not isinstance(body, dict):
        return ProviderAvatar("pending", None, None, None)
    raw_state = body.get("state")
    uri = body.get("promptImageUri")
    return ProviderAvatar(
        state=classify_state(raw_state),
        raw_state=raw_state if isinstance(raw_state, str) and _STATE_TEXT.fullmatch(raw_state) else None,
        preview=PreviewLink(uri) if isinstance(uri, str) and uri else None,
        error_code=bounded_error_code(body),
    )


def parse_features(body: Any) -> frozenset[str] | None:
    """The account's custom avatar features, or None for any unexpected shape."""
    if not isinstance(body, list) or not all(isinstance(item, str) for item in body):
        return None
    return frozenset(body)


def build_create_body(prompt: str, attributes: dict[str, str | None]) -> dict[str, Any]:
    properties: dict[str, str] = {"prompt": prompt}
    for name in ATTRIBUTE_NAMES:
        value = attributes.get(name)
        if value is not None:
            properties[name] = value
    # No ``description``: the display name stays in AI4IA and APIM refuses any
    # other key, including the fields of the photo-upload creation path.
    return {"properties": properties}


def _json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except (ValueError, RecursionError):
        # An unreadable or pathologically nested body is no body at all.
        return None


PROVIDER_NOT_FOUND = "NotFound"


def provider_not_found(response: httpx.Response) -> bool:
    """A 404 proves absence only in the provider's own error shape.

    APIM answers 404 for a missing or rolled-back API as
    ``{"statusCode":404,...}``, and the generated policy's own refusals use
    distinct codes, so neither can pass for the provider's
    ``{"error":{"code":"NotFound"}}``. Such a 404 says nothing about the
    avatar and stays unknown.
    """
    if response.status_code != 404:
        return False
    body = _json(response)
    error = body.get("error") if isinstance(body, dict) else None
    return isinstance(error, dict) and error.get("code") == PROVIDER_NOT_FOUND


def _classify_create(response: httpx.Response) -> CreateOutcome:
    status = response.status_code
    body_json = _json(response)
    if 200 <= status < 300:
        # The status proves acceptance; the body only adds state and a preview.
        return CreateOutcome("accepted", status, parse_avatar(body_json))
    if status in DEFINITE_REJECTIONS:
        return CreateOutcome("rejected", status, error_code=bounded_error_code(body_json))
    return CreateOutcome("unknown", status, error_code=bounded_error_code(body_json))


CreateKind = Literal["accepted", "rejected", "not_sent", "unknown"]


@dataclass(frozen=True)
class CreateOutcome:
    kind: CreateKind
    status: int | None = None
    avatar: ProviderAvatar | None = None
    error_code: str | None = None


ReadKind = Literal["found", "absent", "unknown"]


@dataclass(frozen=True)
class ReadOutcome:
    kind: ReadKind
    avatar: ProviderAvatar | None = None
    status: int | None = None


DeleteKind = Literal["deleted", "absent", "rejected", "failed"]
ProjectState = Literal["present", "absent", "unknown"]


async def eligibility_get(
    client: httpx.AsyncClient, root: str, operation: Literal["features", "project"],
    token_provider: Callable[[], Awaitable[str]],
) -> httpx.Response:
    """The two account reads shared by the runtime and the signed, user-free check."""
    timeout = FEATURES_TIMEOUT_SECONDS if operation == "features" else READ_TIMEOUT_SECONDS
    async with asyncio.timeout(timeout):
        token = await token_provider()
        request = httpx.Request(
            "GET", f"{root}/{operation}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json", "Accept-Encoding": "identity"},
            extensions={"timeout": httpx.Timeout(timeout).as_dict()},
        )
        with suppress_http_instrumentation():
            response = await client.send(request, stream=True, follow_redirects=False)
            try:
                data = bytearray()
                if (
                    response.status_code in (200, 404)
                    and response.headers.get("content-type", "").split(";")[0].strip().lower() == "application/json"
                    and response.headers.get("content-encoding", "identity").lower() == "identity"
                ):
                    async for chunk in response.aiter_bytes():
                        if len(data) + len(chunk) > 65536:
                            data.clear()
                            break
                        data.extend(chunk)
                return httpx.Response(response.status_code, content=bytes(data), headers={
                    "x-gw-request-id": media_request_id(response.headers) or "",
                })
            finally:
                await response.aclose()


def project_state(response: httpx.Response) -> ProjectState:
    if response.status_code == 200:
        project = _json(response)
        if isinstance(project, dict) and project.get("kind") == "PhotoAvatar":
            return "present"
    return "absent" if provider_not_found(response) else "unknown"


class PhotoAvatarGateway:
    """Fixed legacy or apps gateway transport for photo avatars."""

    def __init__(
        self, settings: Settings, *, http_client: httpx.AsyncClient | None = None,
        apps_token_provider: Callable[[], Awaitable[str]] | None = None,
    ) -> None:
        settings.validate_speech_transport()
        self._settings = settings
        apps = settings.speech_transport == SpeechTransport.apps_gateway
        if settings.shared_gateway_strict and not apps:
            raise RuntimeError("Photo avatars are unavailable in strict shared gateway mode.")
        if settings.speech_transport == SpeechTransport.off:
            raise RuntimeError("Photo avatar transport is disabled.")
        if apps:
            if not settings.apps_speech_base or apps_token_provider is None:
                raise RuntimeError("The apps gateway route and bearer are required for photo avatars.")
            self._root = f"{settings.apps_speech_base}{APPS_PATH}"
        else:
            base = httpx.URL(settings.model_gateway_url)
            self._root = str(base.copy_with(path=f"/{API_PATH}", query=None, fragment=None))
        self._apps_token_provider = apps_token_provider if apps else None
        self._catalog = load_photo_avatar_catalog() if apps else None
        self._auth_mode = settings.model_gateway_auth_mode
        self._api_key = settings.model_gateway_api_key
        self._api_key_header = settings.model_gateway_api_key_header
        self._retry_policy = settings.outbound_retry_policy()
        self._hard_quota_enabled = settings.hard_quota_enabled
        self._group_policy_enabled = settings.group_policy_enabled
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(retries=0, trust_env=False),
            follow_redirects=False,
            trust_env=False,
            timeout=READ_TIMEOUT_SECONDS,
        )

    @property
    def root(self) -> str:
        return self._root

    @property
    def requires_existing_project(self) -> bool:
        return self._apps_token_provider is not None

    def url(self, route: str) -> str:
        if not self.requires_existing_project or route in {"/features", "/project"}:
            return f"{self._root}{route}"
        raise ValueError("Unsupported apps photo avatar operation.")

    def avatar_url(self, provider_id: str) -> str:
        if not valid_provider_avatar_id(provider_id):
            raise ValueError("Not an AI4IA-issued provider avatar id.")
        if self.requires_existing_project:
            return f"{self._root}/{provider_id}"
        return self.url(f"/photoavatars/{provider_id}")

    async def _headers(
        self, correlation_id: str | None, *, json_body: bool = False, ttl: int | None = None,
        timeout: float = READ_TIMEOUT_SECONDS,
    ) -> dict[str, str]:
        headers: dict[str, str] = {}
        if json_body:
            headers["Content-Type"] = "application/json"
        if self._apps_token_provider is not None:
            try:
                async with asyncio.timeout(timeout):
                    headers["Authorization"] = f"Bearer {await self._apps_token_provider()}"
            except (ModelGatewayError, TimeoutError) as exc:
                raise httpx.TransportError("Apps gateway Speech authentication is unavailable.") from exc
            return headers
        if correlation_id:
            headers["x-correlation-id"] = correlation_id
        if self._auth_mode == GatewayAuthMode.api_key and self._api_key:
            headers[self._api_key_header] = self._api_key
        elif self._auth_mode == GatewayAuthMode.bearer and self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        band = get_request_priority()
        if band is not None:
            headers[PRIORITY_HEADER] = str(band)
        if ttl is not None:
            headers["S7PTTL"] = str(ttl)
        return headers

    async def _get(
        self, url: str, correlation_id: str | None, timeout: float, *, owner: str = "", record_id: str = "",
    ) -> httpx.Response:
        headers = await self._headers(correlation_id, timeout=timeout)
        if self.requires_existing_project:
            await require_apps_avatar_owner(self._settings, owner)
            headers.update(media_headers(self._settings, "avatar-read", owner, record_id))
            with suppress_http_instrumentation():
                response = await self._client.get(url, headers=headers, timeout=timeout, follow_redirects=False)
            observe_media_response("avatar-read", response.status_code, response.headers)
            return response
        return await request_with_retry(
            lambda: self._client.get(
                url, headers=headers, timeout=timeout, follow_redirects=False,
            ),
            method="GET",
            policy=self._retry_policy,
        )

    async def features(self, *, correlation_id: str | None = None) -> frozenset[str] | None:
        """The account's features, or None when the read failed or looked wrong."""
        try:
            if self._apps_token_provider is not None:
                response = await eligibility_get(self._client, self._root, "features", self._apps_token_provider)
            else:
                response = await self._get(self.url("/features"), correlation_id, FEATURES_TIMEOUT_SECONDS)
        except (httpx.HTTPError, OSError, ModelGatewayError):
            return None
        if response.status_code != 200:
            return None
        return parse_features(_json(response))

    async def get_project(self, *, correlation_id: str | None = None) -> ProjectState:
        try:
            if self._apps_token_provider is not None:
                return project_state(await eligibility_get(self._client, self._root, "project", self._apps_token_provider))
            response = await self._get(self.url("/project"), correlation_id, READ_TIMEOUT_SECONDS)
        except (httpx.HTTPError, OSError, ModelGatewayError):
            return "unknown"
        if response.status_code == 200:
            return "present"
        if provider_not_found(response):
            return "absent"
        return "unknown"

    async def create_project(self, *, correlation_id: str | None = None) -> bool:
        """Create the avatar project. On the legacy path APIM owns the body.

        The only unmetered provider write: it creates a free container for
        avatars, never an avatar. Callers run it only after ``get_project``
        reported the project absent, so an existing project is never replaced.
        """
        if self.requires_existing_project:
            raise RuntimeError("The apps gateway never creates or replaces the avatar project.")
        try:
            response = await self._client.put(
                self.url("/project"), headers=await self._headers(correlation_id),
                content=b"", timeout=READ_TIMEOUT_SECONDS, follow_redirects=False,
            )
        except (httpx.HTTPError, OSError):
            return False
        return response.status_code in {200, 201, 409}

    async def create_avatar(
        self, provider_id: str, body: dict[str, Any], *, correlation_id: str | None = None,
        owner: str = "", record_id: str = "",
    ) -> CreateOutcome:
        """Send one create through owner admission. Never retried.

        Refusals raised before the request leaves (hard-quota or policy
        admission) propagate so the caller can release its reservation. Once the
        request may have been sent, every outcome is classified instead: an
        accepted create is billable, and an unknown one is reconciled with a
        status read, never repeated.
        """
        url = self.avatar_url(provider_id)
        if self.requires_existing_project:
            if not self._settings.apps_avatar_text_create_enabled:
                return CreateOutcome("not_sent")
            await require_apps_avatar_owner(self._settings, owner)
        if self._catalog is not None and not self._valid_apps_create(body):
            return CreateOutcome("rejected", 400, error_code="invalid_photo_avatar_request")
        try:
            headers = await self._headers(correlation_id, json_body=True, ttl=CREATE_PROXY_TTL_SECONDS)
        except httpx.TransportError:
            logger.warning("photo avatar create could not authenticate to the apps gateway")
            return CreateOutcome("not_sent")
        payload = {
            "operation": "photo_avatar.create",
            "avatar": provider_id[:12],
            "bodyDigest": hashlib.sha256(repr(sorted(body["properties"].items())).encode()).hexdigest(),
        }
        state: dict[str, Any] = {"sent": False, "response": None}
        try:
            async with admitted_dispatch(
                "avatar", payload, target=url,
                required=self._hard_quota_enabled, policy_required=self._group_policy_enabled,
            ) as admission:
                if self.requires_existing_project:
                    if not self._settings.apps_avatar_text_create_enabled:
                        return CreateOutcome("not_sent")
                    headers.update(media_headers(self._settings, "avatar-create", owner, record_id))
                state["sent"] = True
                with suppress_http_instrumentation():
                    response = await self._client.put(
                        url, headers=headers, json=body, timeout=CREATE_TIMEOUT_SECONDS, follow_redirects=False,
                    )
                state["response"] = response
                if self.requires_existing_project:
                    observe_media_response("avatar-create", response.status_code, response.headers)
                if response.is_success:
                    admission.report()
        except (httpx.ConnectError, httpx.ConnectTimeout):
            # The proxy was never reached, so nothing was sent anywhere.
            return CreateOutcome("not_sent")
        except (httpx.HTTPError, OSError, TimeoutError):
            return CreateOutcome("unknown")
        except Exception:
            if not state["sent"]:
                raise
            if state["response"] is None:
                return CreateOutcome("unknown")
            # The provider answered but admission settlement failed afterwards;
            # classify the answer rather than losing billable work.
            logger.warning("photo avatar create settlement failed after the provider answered")
        response = state["response"]
        if response is None:
            return CreateOutcome("unknown")
        try:
            return _classify_create(response)
        except Exception:  # noqa: BLE001 - a sent create is never lost to a classification fault
            logger.warning(
                "photo avatar create response could not be classified status=%s", response.status_code,
            )
            return CreateOutcome("unknown", response.status_code)

    async def get_avatar(
        self, provider_id: str, *, correlation_id: str | None = None, owner: str = "", record_id: str = "",
    ) -> ReadOutcome:
        url = self.avatar_url(provider_id)
        try:
            response = await self._get(url, correlation_id, READ_TIMEOUT_SECONDS, owner=owner, record_id=record_id)
        except (httpx.HTTPError, OSError):
            return ReadOutcome("unknown")
        if response.status_code == 200:
            return ReadOutcome("found", parse_avatar(_json(response)), 200)
        if provider_not_found(response):
            return ReadOutcome("absent", status=404)
        return ReadOutcome("unknown", status=response.status_code)

    async def delete_avatar(
        self, provider_id: str, *, correlation_id: str | None = None, owner: str = "", record_id: str = "",
    ) -> DeleteKind:
        url = self.avatar_url(provider_id)
        if self.requires_existing_project and not self._settings.apps_avatar_delete_enabled:
            return "rejected"
        try:
            headers = await self._headers(correlation_id)
            if self.requires_existing_project:
                await require_apps_avatar_owner(self._settings, owner)
                if not self._settings.apps_avatar_delete_enabled:
                    return "rejected"
                headers.update(media_headers(self._settings, "avatar-delete", owner, record_id))
            with suppress_http_instrumentation():
                response = await self._client.delete(
                    url, headers=headers, timeout=READ_TIMEOUT_SECONDS, follow_redirects=False,
                )
            if self.requires_existing_project:
                observe_media_response("avatar-delete", response.status_code, response.headers)
        except (httpx.HTTPError, OSError):
            return "failed"
        if response.status_code in {200, 202, 204}:
            return "deleted"
        if provider_not_found(response):
            return "absent"
        if response.status_code in {400, 409}:
            return "rejected"
        return "failed"

    def _valid_apps_create(self, body: dict[str, Any]) -> bool:
        catalog = self._catalog
        properties = body.get("properties")
        if catalog is None or set(body) != {"properties"} or not isinstance(properties, dict):
            return False
        prompt = properties.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            return False
        if set(properties) - {"prompt", *ATTRIBUTE_NAMES}:
            return False
        if any(name in properties and properties[name] not in catalog.attributes.options(name)
               for name in ATTRIBUTE_NAMES):
            return False
        try:
            return (
                len(prompt.encode("utf-16-le")) <= 2 * catalog.promptMaxChars
                and len(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()) <= 16384
            )
        except UnicodeEncodeError:
            return False

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
