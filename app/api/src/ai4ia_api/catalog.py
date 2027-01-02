"""Loads the curated model catalog and resolves model -> deployment routing.

Precedence: explicit path (settings/env) -> packaged ``data/model_catalog.json``
-> repo ``infra/models.json`` fallback (dev only, transformed on the fly).
"""
from __future__ import annotations

import json
import re
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Literal

from pydantic import (
    BaseModel, ConfigDict, Field, SerializerFunctionWrapHandler, StrictBool, computed_field,
    model_serializer, model_validator,
)

from .gateway_discovery import GatewayDiscoveryEntry
from .model_traits import reasoning_effort_options, supports_sampling

_PACKAGED = Path(__file__).resolve().parent / "data" / "model_catalog.json"

# Categories whose models are driven through a normal text chat turn and so
# belong in the chat / agent model pickers. Everything else — image, video, tts,
# transcription, audio, realtime, embedding, rerank — is a capability model
# invoked through its own surface or tool, not selected as a raw chat target.
# This is an allowlist on purpose: a new capability category added to the
# catalog stays out of the chat picker until it's explicitly opted in here.
CONVERSATIONAL_CATEGORIES = frozenset(
    {"chat", "chat-fast", "reasoning", "reasoning-oss", "router", "research"}
)

# Data-residency policy tokens, weakest constraint first:
#
#   global  no constraint (default; any deployment may serve)
#   zonal   processing must stay inside SOME data zone, caller does not mind
#           which -- rejects GlobalStandard, accepts any DataZone/regional
#           deployment. Maximises model choice while still excluding
#           "may process anywhere on earth".
#   us/eu   processing must stay inside that specific zone.
#
# `zonal` exists because Azure's DataZoneStandard availability is uneven: four
# models offer it in eastus2 but not swedencentral. Forcing a choice between
# "global" and a specific zone would either deny those models to everyone or
# make `us` and `eu` silently unequal with no way to express "regional, either
# one". A caller on `zonal` still gets a real boundary, and the per-option
# `residency` field (and the usage ledger's region/dataZone) says which zone
# actually served -- so a user can apply their own sovereignty judgement rather
# than being told a guarantee that does not fit.
#
# Lowercase so they compare directly against both the settings value and
# ``DeploymentOption.residency``.
GLOBAL_RESIDENCY = "global"
ZONAL_RESIDENCY = "zonal"
RESIDENCY_POLICIES = frozenset({GLOBAL_RESIDENCY, ZONAL_RESIDENCY, "us", "eu"})


class DeploymentOption(BaseModel):
    region: str
    dataZone: str | None = None
    sku: str
    deploymentName: str
    modelVersion: str | None = None
    # Gateway choice awaiting live proof: admin-only until promoted. Omitted
    # from serialization when false so existing payloads and digests are unchanged.
    adminPending: StrictBool = False

    @model_serializer(mode="wrap")
    def _sparse_pending(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data = handler(self)
        if not self.adminPending:
            data.pop("adminPending", None)
        return data

    @computed_field
    @property
    def residency(self) -> str:
        """Where this deployment's processing may actually occur.

        This is deliberately NOT ``dataZone``. ``dataZone`` describes the
        *endpoint's geography*; residency describes the *processing scope*, and
        the two diverge for the SKU that serves almost every model here:

        * ``GlobalStandard`` -- Azure may process the request in any region
          worldwide, whatever the endpoint's geography. A GlobalStandard
          deployment in Sweden Central is therefore ``global``, not ``eu``.
          Labelling it ``eu`` (as ``dataZone`` alone does) is the exact claim a
          sovereignty control must not make.
        * ``DataZoneStandard`` -- bounded to the endpoint's data zone.
        * ``Standard`` -- regional; processing stays in that region, which is
          strictly stronger than its data zone, so reporting the data zone is
          correct and conservative.

        Values are lowercase (``global`` / ``us`` / ``eu``) so they compare
        directly against :class:`~ai4ia_api.config.Settings.data_residency`.
        """
        if self.sku == "GlobalStandard":
            return GLOBAL_RESIDENCY
        if not self.dataZone:
            # No recorded zone: fail OPEN on the label, not on the guarantee --
            # "global" is the weakest claim, so an unknown zone can never be
            # mistaken for a residency promise.
            return GLOBAL_RESIDENCY
        return self.dataZone.strip().lower()

    def satisfies(self, policy: str) -> bool:
        """Whether this deployment is usable under a residency ``policy``.

        ``global`` accepts everything. ``zonal`` accepts any deployment whose
        processing is bounded to a data zone, without caring which. A specific
        zone accepts only deployments bounded to that zone -- a ``global``
        deployment does NOT satisfy ``zonal``, ``us`` or ``eu``, because "may
        process anywhere" cannot satisfy "must stay inside a boundary".
        """
        if policy == GLOBAL_RESIDENCY:
            return True
        if policy == ZONAL_RESIDENCY:
            return self.residency != GLOBAL_RESIDENCY
        return self.residency == policy


class TranscriptionGatewayPlacement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    region: str
    dataZone: Literal["US", "EU"]
    sku: Literal["DataZoneStandard"]
    modelVersion: str


class ChatGatewayPlacement(BaseModel):
    """Gateway-issued chat/Responses target with no app-owned deployment.

    The issued name is the route; this records only the processing scope and
    baseline version. A data-zone placement is a single target, never an alias
    of a Global name.
    """

    model_config = ConfigDict(extra="forbid")

    sku: Literal["GlobalStandard", "DataZoneStandard"]
    dataZone: Literal["US", "EU"] | None = None
    modelVersion: str = Field(min_length=1)

    @model_validator(mode="after")
    def zone_matches_sku(self) -> ChatGatewayPlacement:
        if (self.sku == "DataZoneStandard") is (self.dataZone is None):
            raise ValueError("A DataZoneStandard placement requires exactly one data zone.")
        return self


class RoutingModel(BaseModel):
    format: str
    name: str = Field(min_length=1, max_length=128)
    version: str = Field(min_length=1, max_length=64)


class ModelRouting(BaseModel):
    mode: Literal["balanced", "cost", "quality"]
    models: list[RoutingModel] = Field(min_length=1, max_length=16)


class ImageRetirement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    modelVersion: str = Field(min_length=1, max_length=64)
    retirementDate: date
    noReplacementListed: StrictBool = False


class ModelEntry(BaseModel):
    id: str
    displayName: str
    category: str
    format: str
    # ``infra/models.json`` ``runtimeEnabled``: false keeps the row in desired
    # inventory (its deployments still exist) but leaves it with no eligible
    # options, so nothing selects, advertises or routes to it at runtime.
    runtimeEnabled: StrictBool = True
    # Which provider surface serves this model: "chat" (Chat Completions, the
    # default), "responses" (gpt-6-astra/gpt-5.4-pro/gpt-5.3-codex),
    # "anthropic" (Claude Messages), "mai" (MAI image surface on /mai/v1),
    # or "bfl" (Black Forest Labs image generation).
    # The gateway routes by this flag; the field is informational to the UI.
    api: str = "chat"
    transcriptionGatewayPlacement: TranscriptionGatewayPlacement | None = None
    chatGatewayPlacement: ChatGatewayPlacement | None = None
    routing: ModelRouting | None = None
    deploymentTarget: Literal["source", "external-claude"] = "source"
    samplingSupported: bool | None = None
    samplingRequiresNoReasoning: StrictBool = False
    maxTokensParameter: Literal["max_tokens", "max_completion_tokens"] | None = None
    # External Claude profile: "disabled" is text plus the governed tool loop;
    # "adaptive" is text-only because signed thinking blocks are not replayed.
    anthropicThinking: Literal["disabled", "adaptive"] | None = None
    defaultReasoningEffort: Literal["low", "medium", "high"] | None = None
    requiredRealtimeProtocol: Literal["ga"] | None = None
    # Per-model context window (total prompt+completion tokens the deployment
    # accepts) and the maximum tokens it will emit in one completion. Both are
    # OPTIONAL: when absent (``None``) the backend falls back to its fixed
    # constants, so a model lacking metadata behaves exactly as before. Populated
    # for conversational models from ``infra/models.json``; serialized so the web
    # app can show the cap and clamp the max-tokens input from one source of truth.
    contextWindow: int | None = None
    maxOutputTokens: int | None = None
    # Some providers share the entire context between input and output. Using
    # their output ceiling as the default would leave no room for the prompt.
    defaultMaxOutputTokens: int | None = Field(default=None, gt=0, strict=True)
    toolCalling: bool | None = None
    inputModalities: list[str] = Field(default_factory=lambda: ["text"])
    # Optional provider-specific image controls. Absent means the shared image
    # defaults; a recorded list is authoritative for validation and tooling.
    imageSizes: list[str] | None = None
    imageQualities: list[str] | None = None
    # Only image options expose the notice after matching the serving catalog version.
    imageRetirement: ImageRetirement | None = Field(default=None, exclude=True)
    # ``infra/models.json`` ``imageEditing``: this Azure OpenAI image row serves
    # the deployment-scoped ``images/edits`` operation. ``imageEditingDefault``
    # marks the single preferred editing model. Both default false and are
    # omitted from serialization when false, so other rows are unchanged.
    imageEditing: StrictBool = False
    imageEditingDefault: StrictBool = False
    # ``reasoning_effort`` values this model accepts, from ``infra/models.json``.
    # ``None`` means "not recorded" and falls back to the family heuristic;
    # an empty list means "recorded, and this model takes no effort value".
    # The distinction matters: a reasoning model with no recorded data should
    # still get the safe low/medium/high floor rather than losing the control.
    reasoningEffort: list[str] | None = None
    options: list[DeploymentOption]

    @model_serializer(mode="wrap")
    def compatible_profile(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        result = handler(self)
        for key, default in (
            ("transcriptionGatewayPlacement", None), ("chatGatewayPlacement", None),
            ("deploymentTarget", "source"), ("samplingSupported", None), ("anthropicThinking", None),
            ("runtimeEnabled", True), ("imageEditing", False), ("imageEditingDefault", False),
            ("routing", None),
            ("samplingRequiresNoReasoning", False), ("maxTokensParameter", None),
            ("defaultMaxOutputTokens", None),
            ("defaultReasoningEffort", None),
        ):
            if result.get(key) == default:
                result.pop(key, None)
        return result

    @model_validator(mode="after")
    def external_profile(self) -> ModelEntry:
        self.require_external_profile()
        if self.transcriptionGatewayPlacement is not None and (
            self.category != "transcription" or self.api != "chat" or self.format != "OpenAI"
        ):
            raise ValueError("Gateway transcription placement requires an OpenAI transcription profile.")
        if self.chatGatewayPlacement is not None and (
            not self.conversational or self.api not in {"chat", "responses"}
            or self.deploymentTarget != "source" or self.routing is not None
            or self.transcriptionGatewayPlacement is not None
        ):
            raise ValueError("Gateway chat placement requires a conversational chat/Responses profile.")
        if (self.api == "decision" or self.category == "decision") and (
            self.api != "decision" or self.category != "decision" or self.format != "Microsoft"
            or self.toolCalling is not False or self.samplingSupported is not False
            or self.inputModalities != ["text", "json"]
        ):
            raise ValueError("Decision requires a nonchat Microsoft text/JSON profile.")
        if self.defaultReasoningEffort is not None and (
            self.deploymentTarget != "external-claude"
            or self.defaultReasoningEffort not in self.reasoningEffortOptions
        ):
            raise ValueError("defaultReasoningEffort requires an offered external Claude effort.")
        if self.samplingRequiresNoReasoning and (
            self.api != "responses" or self.samplingSupported is not True
            or "none" not in self.reasoningEffortOptions
        ):
            raise ValueError("Conditional sampling requires a Responses profile with explicit none effort.")
        if self.maxTokensParameter is not None and self.api != "chat":
            raise ValueError("maxTokensParameter applies only to Chat Completions.")
        if self.defaultMaxOutputTokens is not None and (
            self.maxOutputTokens is None or self.defaultMaxOutputTokens > self.maxOutputTokens
            or (self.contextWindow is not None and self.defaultMaxOutputTokens >= self.contextWindow)
        ):
            raise ValueError("The default output must fit the model limit and leave room for input.")
        if self.imageEditing and (
            self.category != "image" or self.api != "chat" or self.format != "OpenAI"
        ):
            raise ValueError("imageEditing requires an Azure OpenAI image model.")
        if self.imageEditingDefault and not self.imageEditing:
            raise ValueError("imageEditingDefault requires imageEditing.")
        return self

    def require_external_profile(self, *, source_only: bool = False) -> None:
        if self.deploymentTarget == "external-claude" and (
            self.api != "anthropic" or self.format != "Anthropic"
            or (self.anthropicThinking, self.toolCalling) not in {("disabled", True), ("adaptive", False)}
            or self.samplingSupported is not False
            or not self.reasoningEffort or set(self.reasoningEffort) - {"low", "medium", "high"}
            or self.inputModalities != ["text"]
            or not self.contextWindow or not self.maxOutputTokens
            or not self.options or not (
                all(
                    o.region == "eastus2" and o.sku in {"GlobalStandard", "DataZoneStandard"}
                    and o.modelVersion for o in self.options
                )
                or not source_only and all(
                    o.region == o.sku == "gateway" and o.modelVersion is None
                    and (o.dataZone, o.deploymentName) in {
                        (None, f"{self.id}--global"), ("US", f"{self.id}--us-data-zone"),
                    }
                    for o in self.options
                )
            )
        ):
            raise ValueError(
                "External Claude requires a complete thinking-disabled text/tool "
                "or adaptive text-only profile."
            )

    @model_validator(mode="after")
    def validate_realtime_protocol(self) -> ModelEntry:
        if self.requiredRealtimeProtocol is not None and self.category != "realtime":
            raise ValueError("Only realtime models may require a realtime protocol.")
        return self

    def supports_realtime_protocol(self, protocol: str) -> bool:
        return self.requiredRealtimeProtocol is None or self.requiredRealtimeProtocol == protocol

    @computed_field
    @property
    def conversational(self) -> bool:
        """Whether this model belongs in the chat/agent category.

        True for text-chat categories (chat, reasoning, router, …); False for
        capability models (image, video, tts, transcription, embedding, rerank)
        and voice models (realtime, audio), which are reached through their own
        surfaces/tools rather than selected as a raw chat target. Serialized so
        the web app can filter the dropdowns from the same source of truth.
        Runtime availability is separate, so disabled metadata retains its traits.
        """
        return self.category in CONVERSATIONAL_CATEGORIES


    @computed_field
    @property
    def supportsSampling(self) -> bool:
        """Whether this profile supports sampling in at least one mode.

        ``samplingRequiresNoReasoning`` narrows it to explicit none effort.
        The gateway and UI must apply that condition, not infer a provider default.
        """
        return self.samplingSupported if self.samplingSupported is not None else supports_sampling(self.id)

    def allows_sampling(self, params: dict[str, Any] | None) -> bool:
        return self.supportsSampling and (
            not self.samplingRequiresNoReasoning
            or (params or {}).get("reasoning_effort") == "none"
        )

    @computed_field
    @property
    def supportsTools(self) -> bool:
        """Whether this conversational model can drive the app's tool loop."""

        return self.conversational and self.toolCalling is not False

    @computed_field
    @property
    def reasoningEffortOptions(self) -> list[str]:
        """Allowed ``reasoning_effort`` values, empty when unsupported.

        The one knob reasoning models *do* honour, and the UI offered no way to
        set it. The values must come from the server: they vary per model in ways
        no naming convention predicts (``gpt-5.6`` rejects ``minimal`` that
        ``gpt-5.4`` accepts; ``gpt-5.4-pro`` rejects ``low``), so a hardcoded
        list in the web app would offer values that 400.

        Precedence is catalog first, heuristic second. ``infra/models.json``
        carries per-model values established by probing the live deployment;
        ``model_traits`` supplies only the conservative floor every reasoning
        model honours, so a newly added model degrades to fewer options rather
        than to options that fail.
        """
        if self.reasoningEffort is not None:
            return list(self.reasoningEffort)
        return reasoning_effort_options(self.id)


class ModelCatalog(BaseModel):
    models: list[ModelEntry]
    # App-wide data-residency policy, set once at startup from
    # ``Settings.data_residency``. It lives on the catalog rather than being
    # passed per call because EVERY consumer reaches routing through the single
    # ``app.state.catalog`` instance -- so the policy cannot be forgotten at a
    # call site, which is what "server-authoritative" has to mean for a
    # sovereignty control.
    residencyPolicy: str = GLOBAL_RESIDENCY
    # Apps-lane discovery annotations for every gateway-issued and unissued
    # model. Informational only: ``models`` remains the sole callable set.
    gatewayDiscovery: list[GatewayDiscoveryEntry] | None = None

    def with_gateway_models(
        self, models: dict[str, str], *, strict: bool = False,
        pending: frozenset[str] = frozenset(),
    ) -> ModelCatalog:
        """Replace selected physical options with logical, non-geographic targets."""
        # Transitional: app capabilities, authorization and quota seams still
        # consume catalog metadata; these options carry no Azure SKU/location.
        entries = []
        for model_id in models:
            entry = self.get(model_id)
            if (
                entry is None or not entry.runtimeEnabled
                or not (entry.conversational and entry.api in {"chat", "responses"}
                        or entry.category == "embedding"
                        or entry.category == "document-ocr" and entry.api == "mistral_ocr"
                        or entry.category == "transcription" and entry.format == "OpenAI"
                        and entry.api == "chat"
                        or entry.category == "tts" and entry.api == "chat"
                        or entry.category == "decision" and entry.api == "decision"
                        and entry.format == "Microsoft"
                        or entry.category == "image" and entry.api in {"chat", "mai", "bfl"})
            ):
                raise RuntimeError("Thin gateway model is unavailable or uses an unsupported operation.")
        if not pending <= models.keys():
            raise RuntimeError("Admin-pending gateway models must be issued and mapped.")
        for entry in self.models:
            if strict and entry.id not in models:
                continue
            if entry.id in models:
                # The collapsed option carries no real SKU/region, so residency
                # would otherwise fail open to "global" for every model (see
                # DeploymentOption.residency). When the model declares an
                # explicit transcriptionGatewayPlacement (e.g. apps
                # transcription), that placement's sku/region/dataZone is
                # authoritative -- the gateway only exposes that operation at a
                # specific zonal placement. Otherwise derive the residency this
                # model's own first eligible physical option would have
                # reported -- data-driven from infra/models.json's option
                # ordering, exactly like the dev/non-thin resolve_deployment()
                # default -- and carry it forward as dataZone, mirroring the
                # external-Claude us-data-zone sentinel in
                # thin_gateway_contract.py. A model whose preferred option is
                # GlobalStandard keeps reporting "global"; one whose preferred
                # option is zonal (e.g. a DataZoneStandard OCR deployment) now
                # reports its real zone instead of silently claiming "global"
                # once routed through the gateway.
                placement = entry.transcriptionGatewayPlacement
                chat_placement = entry.chatGatewayPlacement
                if placement is not None:
                    option = DeploymentOption(
                        deploymentName=models[entry.id], region=placement.region,
                        dataZone=placement.dataZone, sku=placement.sku,
                        modelVersion=placement.modelVersion,
                    )
                elif chat_placement is not None:
                    option = DeploymentOption(
                        deploymentName=models[entry.id], region="gateway",
                        dataZone=chat_placement.dataZone, sku=chat_placement.sku,
                        modelVersion=chat_placement.modelVersion,
                    )
                else:
                    physical = self.eligible_options(entry)
                    preferred_residency = physical[0].residency if physical else GLOBAL_RESIDENCY
                    option = DeploymentOption(
                        deploymentName=models[entry.id], sku="gateway", region="gateway",
                        dataZone=None if preferred_residency == GLOBAL_RESIDENCY else preferred_residency,
                    )
                entry = entry.model_copy(update={
                    "imageEditing": False, "imageEditingDefault": False,
                    "options": [option.model_copy(update={"adminPending": entry.id in pending})],
                })
            entries.append(entry)
        return self.model_copy(update={"models": entries})

    def get(self, model_id: str) -> ModelEntry | None:
        """Look up metadata, including disabled rows; eligibility governs serving."""
        return next((m for m in self.models if m.id == model_id), None)

    def for_deployment(self, deployment: str) -> ModelEntry | None:
        """Retain disabled profiles so adaptation cannot fall back to provider defaults."""
        return next(
            (m for m in self.models if any(o.deploymentName == deployment for o in m.options)),
            None,
        )

    def eligible_options(
        self, entry: ModelEntry, *, policy_filter: bool = True,
    ) -> list[DeploymentOption]:
        """This model's deployments that are usable under the active policy.

        A runtime-disabled model has none, whatever the policy: that single
        answer is what keeps ``available``, ``resolve_deployment``, the model
        listing and every capability predicate in agreement. An admin-pending
        gateway option is eligible only in a request admitted for a verified
        admin, independent of ``policy_filter``.
        """
        from .admin_pending import admin_pending_admitted
        from .policy.context import current_binding, model_allowed

        if not entry.runtimeEnabled:
            return []
        if entry.category == "decision" and any(o.adminPending for o in entry.options):
            # The preview needs an authenticated policy even for admin-only lookups.
            binding = current_binding()
            if binding is None or binding.user is None or not binding.service.enabled:
                return []
            policy_filter = True
        admitted = admin_pending_admitted()
        return [
            o for o in entry.options
            if (admitted or not o.adminPending)
            and o.satisfies(self.residencyPolicy)
            and (not policy_filter or model_allowed(entry.category, o))
        ]

    def available(self, entry: ModelEntry) -> bool:
        """Whether runtime enablement and policy leave this model reachable at all."""
        return bool(self.eligible_options(entry))

    def conversational_models(self) -> list[ModelEntry]:
        """Models the chat/agent pickers should offer.

        Excludes capability models, and -- under a restrictive residency policy
        -- any model with no compliant deployment. Offering a model the policy
        forbids would produce a confusing failure at send time instead of an
        honest absence at selection time.
        """
        return [m for m in self.models if m.conversational and self.available(m)]

    def resolve_deployment(
        self, model_id: str, *, region: str | None = None, data_zone: str | None = None,
        policy_filter: bool = True,
        option_filter: Callable[[DeploymentOption], bool] | None = None,
    ) -> DeploymentOption | None:
        """Pick a deployment for a model, honoring an explicit region/data zone.

        An explicit constraint is treated as a REQUIREMENT, not a hint. This
        previously fell through to ``entry.options[0]`` when the requested region
        or data zone had no deployment, so a caller asking for EU processing
        silently got a US one and nothing in the response, the usage record or
        the logs said the request had been relocated. For a residency constraint
        that failure mode is worse than an error, so an unsatisfiable constraint
        now returns ``None``; every caller already maps that to a 400-class
        "unknown or unavailable model" response.

        Constraints combine with AND when both are supplied: asking for a region
        *and* a data zone that disagree is contradictory, and answering from
        whichever one happened to match first is exactly the silent relocation
        this avoids.

        The app-wide ``residencyPolicy`` is applied FIRST and cannot be widened
        by a caller: a request may narrow routing further, never escape the
        deployment's configured sovereignty envelope.

        NOTE: a caller-supplied ``data_zone`` filters on the endpoint's
        geography (``DeploymentOption.dataZone``), which is a weaker statement
        than ``residency``. Use the policy for an actual guarantee.
        """
        entry = self.get(model_id)
        if entry is None or not entry.options:
            return None
        options = self.eligible_options(entry, policy_filter=policy_filter)
        if option_filter is not None:
            options = [option for option in options if option_filter(option)]
        if region:
            options = [o for o in options if o.region == region]
        if data_zone:
            options = [o for o in options if o.dataZone == data_zone]
        return options[0] if options else None


def _transform_infra_models(raw: dict[str, Any]) -> dict[str, Any]:
    naming = raw["naming"]
    sku_short = naming["skuShort"]
    regions = raw.get("regions", {})
    # Single source of truth in infra/models.json `naming` (matches main.bicep + the catalog
    # generator). This dev fallback only runs from a source checkout without the packaged catalog.
    token = naming["subscriptionToken"]
    models = []
    for model in raw["catalog"]:
        name_base = model.get("deploymentNameBase", model["name"])
        if "deploymentNameBase" in model or model.get("category") == "decision":
            if (
                "deploymentNameBase" not in model or model.get("category") != "decision"
                or model.get("api") != "decision" or model.get("format") != "Microsoft"
                or not isinstance(name_base, str)
                or re.fullmatch(r"[a-z][a-z0-9-]{0,31}", name_base) is None
                or "microsoft" in name_base
            ):
                raise ValueError("deploymentNameBase requires an Azure-safe, lowercase Decision resource token.")
        options = []
        for dep in model["deployments"]:
            region = dep["region"]
            sku = dep["sku"]
            override = dep.get("deploymentNameOverride")
            if override is not None:
                if not isinstance(override, str) or re.fullmatch(r"[a-z][a-z0-9-]{0,63}", override) is None:
                    raise ValueError("deploymentNameOverride requires an Azure-safe, lowercase resource name")
                deployment_name = override
            else:
                deployment_name = f"{name_base}-{token}-{region}-{sku_short[sku]}"
            options.append(
                {
                    "region": region,
                    "dataZone": regions.get(region, {}).get("dataZone"),
                    "sku": sku,
                    "deploymentName": deployment_name,
                    "modelVersion": dep.get("version"),
                }
            )
        models.append(
            {
                "id": model["name"],
                "displayName": model.get("displayName", model["name"]),
                "category": model.get("category", "chat"),
                "runtimeEnabled": model.get("runtimeEnabled", True),
                "format": model["format"],
                "api": model.get("api", "chat"),
                **({"transcriptionGatewayPlacement": {
                    "region": placement["region"],
                    "sku": placement["sku"],
                    "modelVersion": placement["version"],
                    "dataZone": regions[placement["region"]]["dataZone"],
                }} if (placement := model.get("transcriptionGatewayPlacement")) else {}),
                **({"chatGatewayPlacement": {
                    "sku": chat_placement["sku"],
                    "modelVersion": chat_placement["version"],
                    **({"dataZone": chat_placement["dataZone"]} if "dataZone" in chat_placement else {}),
                }} if (chat_placement := model.get("chatGatewayPlacement")) else {}),
                **({"routing": model["routing"]} if "routing" in model else {}),
                "requiredRealtimeProtocol": model.get("requiredRealtimeProtocol"),
                "contextWindow": model.get("contextWindow"),
                "maxOutputTokens": model.get("maxOutputTokens"),
                "reasoningEffort": model.get("reasoningEffort"),
                "deploymentTarget": model.get("deploymentTarget", "source"),
                "samplingSupported": model.get("samplingSupported"),
                "samplingRequiresNoReasoning": model.get("samplingRequiresNoReasoning", False),
                "maxTokensParameter": model.get("maxTokensParameter"),
                "defaultMaxOutputTokens": model.get("defaultMaxOutputTokens"),
                "anthropicThinking": model.get("anthropicThinking"),
                "defaultReasoningEffort": model.get("defaultReasoningEffort"),
                "toolCalling": model.get("toolCalling"),
                "inputModalities": model.get("inputModalities", ["text"]),
                "imageEditing": model.get("imageEditing", False),
                "imageRetirement": model.get("imageRetirement"),
                "imageEditingDefault": model.get("imageEditingDefault", False),
                "options": options,
            }
        )
    return {"models": models}


def _load_raw(explicit_path: str | None) -> dict[str, Any]:
    if explicit_path:
        return json.loads(Path(explicit_path).read_text(encoding="utf-8"))
    if _PACKAGED.exists():
        return json.loads(_PACKAGED.read_text(encoding="utf-8"))
    # Dev fallback: transform infra/models.json if running from a source checkout.
    infra = Path(__file__).resolve().parents[4] / "infra" / "models.json"
    if infra.exists():
        return _transform_infra_models(json.loads(infra.read_text(encoding="utf-8")))
    raise FileNotFoundError("No model catalog found (packaged or infra).")


@lru_cache
def load_catalog(
    explicit_path: str | None = None,
    residency: str = GLOBAL_RESIDENCY,
    claude_enabled: bool = True,
) -> ModelCatalog:
    """Load the catalog under a data-residency and provider entitlement policy.

    An unrecognised policy falls back to ``global``, the most permissive value.
    ``Settings`` rejects invalid policies before calling this loader.

    ``claude_enabled`` defaults to true for tooling and tests. The API passes
    ``Settings.claude_runtime_enabled``. On the apps lane, Messages defaults
    on if the manifest has a qualified Claude binding. Legacy mode requires
    Claude enabled and exactly one of the external or gateway transports.
    """
    raw = _load_raw(explicit_path)
    if any(
        model.get("api") == "anthropic" and model.get("deploymentTarget") != "external-claude"
        for model in raw["models"]
    ):
        raise ValueError("Anthropic catalog rows require an explicit external deployment target.")
    policy = residency if residency in RESIDENCY_POLICIES else GLOBAL_RESIDENCY
    models = [
        model
        for model in raw["models"]
        if claude_enabled or model.get("api") != "anthropic"
    ]
    catalog = ModelCatalog(models=models, residencyPolicy=policy)
    for model in catalog.models:
        model.require_external_profile(source_only=True)
        if model.transcriptionGatewayPlacement is not None and model.options:
            raise ValueError("Gateway transcription placement cannot declare a legacy deployment.")
        if model.chatGatewayPlacement is not None and model.options:
            raise ValueError("Gateway chat placement cannot declare a legacy deployment.")
    return catalog
