"""The five text-to-video wire profiles confirmed by the gateway owner.

Each profile sends exactly ``{"model": id, "prompt": prompt, **option.fields}``,
with the JSON types shown (Kling's duration is a decimal string). A profile is
only ever eligible once the gateway issues it (``issuance``); a profile without
a confirmed placement stays held even when issued. Names and data boundaries
are as confirmed by the gateway.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from decimal import Decimal
from types import MappingProxyType
from typing import Any, Literal, Mapping

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..catalog import DeploymentOption, ModelCatalog, ModelEntry
from .contract import MAX_PROMPT_UNITS

FAMILIES = frozenset({"minimax", "ltx", "kling"})

GLOBAL_STANDARD = "Global Standard"
US_DATA_ZONE = "US Data Zone"
VideoDuration = int | float | Literal["auto"]
WireFields = Mapping[str, str | int | float | bool]
MAX_SEED = 2_147_483_647


class VideoOverrides(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)

    durationSeconds: VideoDuration | None = None
    aspectRatio: str | None = None
    audio: bool | None = None
    promptExpansion: str | None = None
    seed: int | None = Field(default=None, ge=0, le=MAX_SEED)
    cameraMotion: str | None = None
    cfgScale: float | None = Field(default=None, ge=0, le=1)
    negativePrompt: str | None = Field(default=None, max_length=MAX_PROMPT_UNITS, repr=False)

    @field_validator("*", mode="before")
    @classmethod
    def omit_unset_values(cls, value: Any) -> Any:
        if value is None:
            raise ValueError("Omit unset video settings.")
        return value


_WIRE_FIELDS = {
    "aspectRatio": "aspect_ratio", "audio": "generate_audio", "promptExpansion": "prompt_expansion_mode",
    "seed": "seed", "cameraMotion": "camera_motion", "cfgScale": "cfg_scale", "negativePrompt": "negative_prompt",
}


@dataclass(frozen=True, slots=True)
class DurationRange:
    min: float
    max: float
    step: float


class VideoSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)

    durationSeconds: VideoDuration
    resolution: str | None
    fps: int | None = None
    aspectRatio: str | None
    audio: bool | None
    promptExpansion: str | None
    seed: int | None = None
    cameraMotion: str | None = None
    cfgScale: float | None = None
    negativePromptProvided: bool = False


@dataclass(frozen=True, slots=True)
class VideoOption:
    id: str
    fields: WireFields
    durations: DurationRange | tuple[int | Literal["auto"], ...] | None = None
    implicit: WireFields = field(default_factory=dict)

    def price_key(self, model: str) -> str:
        return model if self.id == "default" else f"{model}:{self.id}"

    def with_duration(self, value: VideoDuration | None) -> VideoOption:
        if value is None:
            return self
        choices = self.durations
        if isinstance(choices, DurationRange):
            if (isinstance(value, (str, bool)) or not choices.min <= value <= choices.max
                    or Decimal(str(value)) % Decimal(str(choices.step)) != 0):
                raise ValueError("Duration outside the supported numeric range.")
        elif choices is None or type(value) not in (int, str) or value not in choices:
            raise ValueError("Duration not offered at these settings.")
        # Kling's duration is a decimal string, unlike the numeric LTX and MiniMax wire types.
        wire = str(value) if isinstance(self.fields["duration"], str) else value
        return replace(self, fields=MappingProxyType({**self.fields, "duration": wire}))

    def body(self, model: str, prompt: str) -> dict[str, Any]:
        return {"model": model, "prompt": prompt, **self.fields}

    def settings(self) -> VideoSettings:
        # Report effective settings without adding fields to the original five wire defaults.
        effective = {**self.implicit, **self.fields}
        duration = effective["duration"]
        return VideoSettings.model_validate({
            "durationSeconds": int(duration) if isinstance(duration, str) and duration != "auto" else duration,
            "resolution": effective.get("resolution"),
            "fps": effective.get("fps"),
            "aspectRatio": effective.get("aspect_ratio"),
            "audio": effective.get("generate_audio"),
            "promptExpansion": effective.get("prompt_expansion_mode"),
            "seed": effective.get("seed"),
            "cameraMotion": effective.get("camera_motion"),
            "cfgScale": effective.get("cfg_scale"),
            "negativePromptProvided": "negative_prompt" in self.fields,
        })


@dataclass(frozen=True, slots=True)
class VideoProfile:
    id: str
    family: str
    full_name: str
    # None until the gateway confirms the offering; such a profile stays held.
    data_boundary: str | None
    options: tuple[VideoOption, ...]
    controls: Mapping[str, tuple[str, ...] | tuple[bool, ...] | dict[str, int]]

    def option(self, option_id: str) -> VideoOption:
        for option in self.options:
            if option.id == option_id:
                return option
        raise ValueError("Unknown video settings for this model.")

    def body(self, prompt: str, option_id: str = "default") -> dict[str, Any]:
        return self.option(option_id).body(self.id, prompt)

    def select(self, option_id: str, overrides: VideoOverrides) -> VideoOption:
        option = self.option(option_id).with_duration(overrides.durationSeconds)
        fields = dict(option.fields)
        for key, name in _WIRE_FIELDS.items():
            value = getattr(overrides, key)
            if value is None:
                continue
            allowed = self.controls.get(key)
            if allowed is None or (isinstance(allowed, tuple) and value not in allowed):
                raise ValueError("Unsupported video setting for this model.")
            fields[name] = value
        return replace(option, fields=MappingProxyType(fields))

    @property
    def rate_by(self) -> str:
        return "generate_audio" if self.family == "kling" else "resolution"


_MINIMAX = tuple(
    VideoOption(
        "default" if resolution == "480P" else resolution.lower(),
        MappingProxyType({"duration": 5, "resolution": resolution, "prompt_expansion_mode": "disabled"}),
        DurationRange(0.92, 15, 0.01), MappingProxyType({"aspect_ratio": "16:9", "generate_audio": True}),
    )
    for resolution in ("480P", "768P", "1080P")
)
_MINIMAX_CONTROLS = MappingProxyType({
    "aspectRatio": ("21:9", "16:9", "4:3", "1:1", "3:4", "9:16"),
    "audio": (False, True),
    "promptExpansion": ("disabled", "balanced", "quality"),
    "seed": {"min": 0, "max": MAX_SEED},
})


def _ltx_options(*, fast: bool) -> tuple[VideoOption, ...]:
    result = []
    for resolution in (("720p", "1080p", "1440p", "2160p") if fast else ("720p", "1080p")):
        for fps in ((24, 25, 48, 50) if fast else (24, 25, 50)):
            default = resolution == "720p" and fps == 25
            extended = fast and resolution in ("720p", "1080p") and fps in (24, 25)
            fields: dict[str, str | int | bool] = {
                "duration": 6, "resolution": resolution, "aspect_ratio": "16:9", "generate_audio": False,
            }
            if not default:
                fields["fps"] = fps
            result.append(VideoOption(
                "default" if default else f"{resolution}-{fps}", MappingProxyType(fields),
                (6, 8, 10, 12, 14, 16, 18, 20, "auto") if extended else (6, 8, 10, "auto"),
                MappingProxyType({"fps": 25}),
            ))
    return tuple(result)


_LTX_CONTROLS = MappingProxyType({
    "aspectRatio": ("16:9", "9:16"),
    "audio": (False, True),
    "cameraMotion": (
        "dolly_in", "dolly_out", "dolly_left", "dolly_right", "jib_up", "jib_down", "static", "focus_shift",
    ),
})

PROFILES: tuple[VideoProfile, ...] = (
    VideoProfile("fal-minimax-h3-max", "minimax", "MiniMax H3 Max", GLOBAL_STANDARD, _MINIMAX, _MINIMAX_CONTROLS),
    VideoProfile("fal-minimax-h3-max-turbo", "minimax", "MiniMax H3 Max Turbo", GLOBAL_STANDARD,
                 _MINIMAX, _MINIMAX_CONTROLS),
    VideoProfile("fal-ltx-2-5-fast", "ltx", "LTX 2.5 Fast", GLOBAL_STANDARD, _ltx_options(fast=True), _LTX_CONTROLS),
    VideoProfile("fal-ltx-2-5-pro", "ltx", "LTX 2.5 Pro", GLOBAL_STANDARD, _ltx_options(fast=False), _LTX_CONTROLS),
    VideoProfile(
        "fal-kling-v3-pro-dz", "kling", "Kling v3 Pro (US Data Zone)", US_DATA_ZONE,
        tuple(VideoOption(
            "audio-on" if audio else "default",
            MappingProxyType({"duration": "3", "aspect_ratio": "16:9", "generate_audio": audio}),
            tuple(range(3, 16)), MappingProxyType({"cfg_scale": 0.5}),
        ) for audio in (False, True)),
        MappingProxyType({
            "aspectRatio": ("16:9", "9:16", "1:1"),
            "cfgScale": {"min": 0, "max": 1},
            "negativePrompt": {"maxLength": MAX_PROMPT_UNITS},
        }),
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
