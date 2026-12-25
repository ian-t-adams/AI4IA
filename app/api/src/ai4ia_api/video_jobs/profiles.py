"""The five text-to-video wire profiles confirmed by the gateway owner.

Each profile sends exactly ``{"model": id, "prompt": prompt, **fixed_fields}``,
with the JSON types shown (Kling's duration is the string ``"3"``). A profile is
only ever eligible once the gateway issues it (``issuance``); a profile without
a confirmed placement stays held even when issued. Names and data boundaries
are as confirmed by the gateway.
"""
from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Mapping

from ..catalog import DeploymentOption, ModelCatalog, ModelEntry

FAMILIES = frozenset({"minimax", "ltx", "kling"})

GLOBAL_STANDARD = "Global Standard"
US_DATA_ZONE = "US Data Zone"


@dataclass(frozen=True, slots=True)
class VideoProfile:
    id: str
    family: str
    full_name: str
    # None until the gateway confirms the offering; such a profile stays held.
    data_boundary: str | None
    fixed_fields: Mapping[str, str | int | bool]

    def body(self, prompt: str) -> dict[str, Any]:
        return {"model": self.id, "prompt": prompt, **self.fixed_fields}

    def display_settings(self) -> dict[str, Any]:
        """Read-only description for the browser; never sent back."""
        fields = self.fixed_fields
        return {
            "durationSeconds": int(fields["duration"]),
            "resolution": fields.get("resolution"),
            "aspectRatio": fields.get("aspect_ratio"),
            "audio": False if fields.get("generate_audio") is False else None,
            "promptExpansion": fields.get("prompt_expansion_mode"),
        }


def _fixed(**fields: str | int | bool) -> Mapping[str, str | int | bool]:
    return MappingProxyType(dict(fields))


_MINIMAX = _fixed(duration=5, resolution="480P", prompt_expansion_mode="disabled")
_LTX = _fixed(duration=6, resolution="720p", aspect_ratio="16:9", generate_audio=False)

PROFILES: tuple[VideoProfile, ...] = (
    VideoProfile("fal-minimax-h3-max", "minimax", "MiniMax H3 Max", GLOBAL_STANDARD, _MINIMAX),
    VideoProfile("fal-minimax-h3-max-turbo", "minimax", "MiniMax H3 Max Turbo", GLOBAL_STANDARD, _MINIMAX),
    VideoProfile("fal-ltx-2-5-fast", "ltx", "LTX 2.5 Fast", GLOBAL_STANDARD, _LTX),
    VideoProfile("fal-ltx-2-5-pro", "ltx", "LTX 2.5 Pro", GLOBAL_STANDARD, _LTX),
    VideoProfile(
        "fal-kling-v3-pro-dz", "kling", "Kling v3 Pro (US Data Zone)", US_DATA_ZONE,
        _fixed(duration="3", aspect_ratio="16:9", generate_audio=False),
    ),
)
_BY_ID = {profile.id: profile for profile in PROFILES}


def profile(profile_id: str) -> VideoProfile | None:
    return _BY_ID.get(profile_id)


def video_catalog(residency: str, issued: tuple[VideoProfile, ...]) -> ModelCatalog:
    """Policy metadata only. Never merge these logical choices into the routing catalog."""
    rows: list[ModelEntry] = []
    for item in PROFILES:
        zonal = item.data_boundary == US_DATA_ZONE
        rows.append(ModelEntry(
            id=item.id, displayName=item.full_name, category="video", api="video_jobs",
            format="fal", toolCalling=False,
            runtimeEnabled=item in issued and (zonal or item.data_boundary == GLOBAL_STANDARD),
            options=[DeploymentOption(
                deploymentName=item.id, region="gateway", dataZone="US" if zonal else None,
                sku="DataZoneStandard" if zonal else "GlobalStandard",
            )],
        ))
    return ModelCatalog(models=rows, residencyPolicy=residency)
