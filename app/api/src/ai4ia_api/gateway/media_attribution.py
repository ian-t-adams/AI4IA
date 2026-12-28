"""Server-owned correlation for explicitly supported apps media operations."""
from __future__ import annotations

import re
import time
from collections.abc import Mapping
from typing import Literal, get_args
from uuid import UUID

from .._vendor.gwtrace import new_traceparent
from ..auth.userid import internal_user_id
from ..config import Settings
from ..logging_setup import emit_custom_event
from ..policy.context import current_binding
from ..usage.service import telemetry_identifier

MediaFeature = Literal[
    "video-create", "video-status", "video-content", "avatar-create", "avatar-read", "avatar-delete", "avatar-live",
]


def media_request_id(headers: Mapping[str, str]) -> str | None:
    value = headers.get("x-gw-request-id")
    if not value or len(value) != 36:
        return None
    try:
        return value if str(UUID(value)) == value.lower() else None
    except ValueError:
        return None


def observe_media_response(feature: MediaFeature, status: int, headers: Mapping[str, str]) -> None:
    request_id = media_request_id(headers)
    if request_id:
        emit_custom_event("media_gateway_response", {
            "feature": feature, "httpStatus": status, "gatewayRequestId": request_id,
        })


def selected_features(settings: Settings) -> frozenset[str]:
    raw = settings.apps_media_attribution_features
    if not raw:
        return frozenset()
    names = [value.strip() for value in raw.split(",")]
    features = frozenset(names)
    if (
        len(features) != len(names) or not features.issubset(get_args(MediaFeature))
        or not settings.apps_gateway_enabled or not settings.shared_gateway_strict
        or settings.chat_pilot_isolation_enabled
    ):
        raise RuntimeError("AI4IA_APPS_MEDIA_ATTRIBUTION_FEATURES requires exact, unique apps media operations.")
    return features


def media_headers(settings: Settings, feature: MediaFeature, owner: str, item_id: str) -> dict[str, str]:
    """Never substitute the workload, a browser assertion or a synthetic actor for a user."""
    if feature not in settings.media_attribution_features:
        return {}
    binding = current_binding()
    if not binding or binding.restricted_profile or binding.owner_id != owner or not binding.user:
        return {}
    user = binding.user
    if (
        user.provider != "entra" or not user.tid or user.tenant_id != user.tid
        or user.tid not in settings.allowed_tenants or not user.oid or user.subject != user.oid
        or user.internal_user_id != owner or not user.policy_claims
        or (user.policy_claims.expires_at or 0) <= time.time()
        or internal_user_id(provider=user.provider, issuer=user.issuer, subject=user.subject, tenant_id=user.tid) != owner
        or not re.fullmatch(r"[0-9a-f]{32}", item_id)
    ):
        return {}
    prefix = "av" if feature.startswith("avatar-") else "vid"
    return {
        "x-gw-end-user": telemetry_identifier("user", owner),
        "x-gw-session": f"{prefix}.{item_id}",
        "x-gw-feature": feature,
        "traceparent": new_traceparent(),
    }
