"""Application policy at the existing common pre-egress seam, independent of quota."""
from __future__ import annotations

from typing import Any, TYPE_CHECKING

from .context import current_binding, current_tool, require_policy
from .models import PolicyDecision, PolicyError, PolicyRequest

if TYPE_CHECKING:
    from ..config import Settings
    from ..hard_quota.models import Surface
    from .models import EffectivePolicy
    from .service import PolicyService


async def require_apps_avatar_owner(settings: Settings, owner: str) -> None:
    """No unbound, unattended or paused-policy access to the apps gallery."""
    binding = current_binding()
    if (
        not settings.apps_avatars_enabled or not settings.group_policy_enabled
        or binding is None or binding.service.settings is not settings or binding.user is None
    ):
        raise PolicyError(PolicyDecision("unavailable", "reauthentication_required"))
    await require_policy(PolicyRequest("avatar.use"), owner_id=owner)


def avatar_creation_zone_scoped(actor: EffectivePolicy) -> bool:
    """A zones restriction cannot be applied to photo avatar creation.

    A zones restriction describes model processing scope; photo avatar residency
    is enforced app-wide by the catalog home instead. The dispatch seam refuses
    such an actor, and the photo avatar availability predicate reports it
    unavailable by this same rule, so the API never advertises a creation that
    dispatch would refuse.
    """
    return "zones" in actor.domains


async def authorize_dispatch(
    surface: Surface, *, deployment: str | None, required: bool = False,
    expected_owner: str | None = None, service: PolicyService | None = None,
    payload: dict[str, Any] | None = None, final: bool = False,
) -> None:
    binding = current_binding()
    if (required or (service is not None and service.enabled)) and (
        binding is None or (service is not None and binding.service is not service)
    ):
        raise PolicyError(PolicyDecision("unavailable", "reauthentication_required"))
    if binding is None:
        return
    if expected_owner is not None and binding.owner_id != expected_owner:
        raise PolicyError(PolicyDecision("deny", "owner_mismatch"))
    if not binding.service.enabled:
        if binding.service.settings.apps_avatars_enabled and surface in {"avatar", "avatar_live"}:
            raise PolicyError(PolicyDecision("unavailable", "policy_unavailable"))
        if binding.restricted_profile is not None:
            raise PolicyError(PolicyDecision("unavailable", "canary_policy_unconfigured"))
        # An active publication still has its own version/access check.
        await require_policy(PolicyRequest("tool.invoke", tool_name=current_tool()))
        return
    actor = await binding.resolve()
    profile = binding.restricted_profile or binding.service.restricted_profile(actor.owner_id)
    if profile is not None:
        expected_surface = "realtime" if profile == "realtime-setup-canary" else "chat"
        if surface != expected_surface:
            raise PolicyError(PolicyDecision("deny", "canary_policy_incompatible"))
    if surface == "video":
        entry = binding.service.video_catalog.get(deployment or "")
        if entry is None or not payload or payload.get("model") != entry.id:
            raise PolicyError(PolicyDecision("deny", "model_unavailable"))
        await require_policy(PolicyRequest("model.invoke", model_id=entry.id, deployment=entry.options[0]))
        return
    if deployment is not None:
        matches = [
            (entry, option) for entry in binding.service.catalog.models
            for option in entry.options if option.deploymentName == deployment
        ]
        if len(matches) != 1:
            raise PolicyError(PolicyDecision("deny", "model_unavailable"))
        entry, option = matches[0]
        await require_policy(PolicyRequest("model.invoke", model_id=entry.id, deployment=option))
        if profile is not None and final:
            await binding.service.guard_canary_dispatch(
                await binding.resolve(), surface=surface, deployment=deployment, payload=payload or {},
                bound_required=True, profile=profile,
            )
        return
    if surface in {"document", "compute"}:
        await require_policy(PolicyRequest(
            "document.process" if surface == "document" else "document.compute",
        ))
        if "zones" in actor.domains or (surface == "document" and "models" in actor.domains):
            raise PolicyError(PolicyDecision("unavailable", "policy_surface_unsupported"))
        return
    if surface == "avatar":
        await require_policy(PolicyRequest("avatar.create"))
        if avatar_creation_zone_scoped(actor):
            raise PolicyError(PolicyDecision("unavailable", "policy_surface_unsupported"))
        return
    if surface == "avatar_live":
        # Live avatar time on the Speech Voice Live relay: using an owned avatar,
        # never creating one. Its companion "realtime" admission still carries the
        # voice session's own model/consumption policy. A zones restriction can't
        # cover the avatar home here either, so creation's rule applies.
        await require_policy(PolicyRequest("avatar.use"))
        if avatar_creation_zone_scoped(actor):
            raise PolicyError(PolicyDecision("unavailable", "policy_surface_unsupported"))
        return
    if surface in {"mcp", "external_tool", "web_search"}:
        name = current_tool()
        if name is None:
            if "tools" in actor.domains:
                raise PolicyError(PolicyDecision("unavailable", "policy_surface_unsupported"))
            name = "unscoped_service"
        await require_policy(PolicyRequest("tool.invoke", tool_name=name))
        return
    if surface == "realtime" and binding.service.settings.apps_speech_base:
        if not payload or payload.get("operation") != "session_open":
            raise PolicyError(PolicyDecision("deny", "model_unavailable"))
        await require_policy(PolicyRequest("speech.invoke", model_id=payload.get("speechModel")))
        return
    # Some legacy Speech Voice Live targets are service agents, not catalog deployments.
    if surface == "realtime" and "models" not in actor.domains and "zones" not in actor.domains:
        await require_policy(PolicyRequest("tool.invoke", tool_name="unscoped_service"))
        return
    raise PolicyError(PolicyDecision("unavailable", "policy_surface_unsupported"))
