"""WorkflowService: owns user-workflow CRUD + validation.

Validation mirrors the user-agents service: a strict name grammar (so a step can
always be resolved by the same ``@``-mention rules), bounded field lengths, a
per-user cap, and a bounded, non-empty step list. A step's ``agent`` is validated
only for *shape* (the same grammar) — existence is resolved at **run time** from
the caller's composed catalog (the catalog is per-user and dynamic, so a step may
reference an agent that is created later, or a curated one), exactly like agent
``links``.

To guarantee the user's run input always reaches the pipeline, the **first**
step's instruction must contain the ``{input}`` placeholder.

Unlike :class:`~ai4ia_api.agents.service.AgentService`, this service is not on the
chat hot path, so reads do **not** fail open — a store error surfaces to the
caller. The per-user cap count on create therefore fails *closed* (a store error
aborts the create rather than letting the cap be bypassed). Only an unrestricted
admin's own workflows skip that cap; the caller decides it with
``auth.identity.admin_is_unrestricted``.
"""
from __future__ import annotations

from uuid import uuid4
from typing import TYPE_CHECKING

from ..agents.agent_catalog import AgentCatalog, AgentSpec
from ..agents.tool_exec import INTERACTIVE_MEDIA_TOOLS, RETIRED_VIDEO_TOOL
from ..policy.context import current_binding
from ..policy.models import PolicyDecision, PolicyError, PolicyRequest
from ..publishing.store import RecordStore

from .models import (
    INPUT_TOKEN,
    MAX_DESCRIPTION_LEN,
    MAX_DISPLAY_NAME_LEN,
    MAX_INSTRUCTION_LEN,
    MAX_STEP_TOOLS,
    MAX_STEPS,
    MAX_WORKFLOWS_PER_USER,
    NAME_RE,
    RUN_WORKFLOW_TOOL_NAME,
    Workflow,
    WorkflowConflictError,
    WorkflowCreate,
    WorkflowNotFoundError,
    WorkflowStep,
    WorkflowUpdate,
    WorkflowValidationError,
    _now,
)
from .store import WorkflowStore

if TYPE_CHECKING:
    from ..publishing.service import PublicationService


class InteractiveToolError(WorkflowValidationError):
    """An interactive result sink is required for this tool."""


def validate_workflow_step_execution_tools(
    step: WorkflowStep, target: AgentSpec | None, index: int,
) -> None:
    """Refuse retired or interactive generation without rewriting saved definitions."""
    names = (*step.extraTools, *(target.tools if target is not None else ()))
    if RETIRED_VIDEO_TOOL in names:
        raise WorkflowValidationError(
            f"Step {index + 1}: generate_video is retired. Remove it from the "
            "step's extra tools or its selected agent, save, and start a new run."
        )
    if INTERACTIVE_MEDIA_TOOLS.intersection(names):
        raise InteractiveToolError(
            f"Step {index + 1}: media generation requires interactive chat. "
            "Remove it from the step or select an agent without media generation."
        )


def validate_workflow_execution_tools(workflow: Workflow, composed: AgentCatalog) -> None:
    """Check every step before admission, not after earlier steps have run."""
    for index, step in enumerate(workflow.steps):
        validate_workflow_step_execution_tools(step, composed.get(step.agent), index)

class WorkflowService:
    def __init__(
        self, store: WorkflowStore, *, attachable_tools: frozenset[str] = frozenset()
    ) -> None:
        self._store = store
        self._attachable = attachable_tools - INTERACTIVE_MEDIA_TOOLS
        self.publications: PublicationService | None = None

    @property
    def record_store(self) -> RecordStore:
        return self._store.records

    @property
    def attachable_tools(self) -> frozenset[str]:
        """Server-approved tools a step may add on top of its agent's own.

        The agent allowlist minus interactive media generation —
        computed once from the seeded tools by
        :func:`~ai4ia_api.agents.tool_exec.attachable_tool_names`, so a step can
        never reach a tool a user could not attach to an agent they authored.
        """
        return self._attachable

    async def close(self) -> None:
        await self._store.close()

    async def list_for(self, user_id: str) -> list[Workflow]:
        return await self._store.list(user_id)

    async def get(self, user_id: str, name: str) -> Workflow | None:
        return await self._store.get(user_id, (name or "").strip().lower())

    async def available_for(self, user_id: str) -> list[Workflow]:
        owned = await self.list_for(user_id)
        binding = current_binding()
        if self.publications is None or not self.publications.enabled or binding is None or binding.user is None:
            return owned
        if binding.owner_id != user_id:
            raise PolicyError(PolicyDecision("deny", "owner_mismatch"))
        actor = await binding.resolve()
        decision = await binding.service.authorize(actor, PolicyRequest("publication.consume"))
        if decision.outcome == "unavailable":
            raise PolicyError(decision)
        if not decision.allowed:
            return owned
        names = {item.name for item in owned}
        for head in (await self.publications.catalog(actor, "workflow"))[:100]:
            if head.handle in names:
                raise WorkflowConflictError("A published workflow handle conflicts with an owned name.")
            ref = await self.publications.head_reference(head)
            _, version = await self.publications._version(ref)
            if not isinstance(version.source, Workflow):
                raise PolicyError(PolicyDecision("unavailable", "policy_unavailable"))
            owned.append(version.source.model_copy(update={
                "id": head.handle, "name": head.handle, "sourceVersion": ref,
            }))
        return owned

    async def resolve_for(self, user_id: str, name: str) -> Workflow | None:
        key = (name or "").strip().lower()
        if not key.startswith("pub."):
            return await self.get(user_id, key)
        return next((item for item in await self.available_for(user_id) if item.name == key), None)

    async def create(
        self, user_id: str, req: WorkflowCreate, *, unrestricted: bool = False,
    ) -> Workflow:
        name = (req.name or "").strip().lower()
        self._validate_name(name)
        # Fail closed: an existence/count read that errors aborts the create (the
        # error propagates) rather than letting the uniqueness or per-user cap be
        # silently bypassed. ``unrestricted`` skips only the per-user cap: the
        # router sets it from ``admin_is_unrestricted`` for the authenticated
        # caller's own workflows, and other callers stay capped.
        if await self._store.get(user_id, name) is not None:
            raise WorkflowConflictError(f"You already have a workflow named '{name}'.")
        if not unrestricted:
            existing = await self._store.list(user_id)
            if len(existing) >= MAX_WORKFLOWS_PER_USER:
                raise WorkflowConflictError(
                    f"You have reached the maximum of {MAX_WORKFLOWS_PER_USER} workflows."
                )
        workflow = self._build(
            user_id=user_id,
            name=name,
            display_name=req.displayName,
            description=req.description,
            steps=req.steps,
            enabled=req.enabled,
        )
        workflow = workflow.model_copy(update={"revision": 1, "incarnation": uuid4().hex})
        if not await self._store.create_if_absent(workflow):
            raise WorkflowConflictError(f"You already have a workflow named '{name}'.")
        return workflow

    async def update(self, user_id: str, name: str, req: WorkflowUpdate) -> Workflow:
        key = (name or "").strip().lower()
        current = await self._store.get(user_id, key)
        if current is None:
            raise WorkflowNotFoundError(key)
        if req.expectedRevision is not None and req.expectedRevision != current.revision:
            raise WorkflowConflictError("Workflow changed; refresh before saving.")
        workflow = self._build(
            user_id=user_id,
            name=current.name,
            display_name=req.displayName,
            description=req.description,
            steps=req.steps,
            enabled=req.enabled,
            created_at=current.createdAt,
        )
        workflow = workflow.model_copy(update={
            "revision": current.revision + 1, "incarnation": current.incarnation,
        })
        if not await self._store.replace_if_revision(workflow, current.revision):
            raise WorkflowConflictError("Workflow changed; refresh before saving.")
        return workflow

    async def delete(self, user_id: str, name: str) -> None:
        await self._store.delete(user_id, (name or "").strip().lower())

    # --- Validation -----------------------------------------------------------

    @staticmethod
    def _validate_name(name: str) -> None:
        if not name:
            raise WorkflowValidationError("Workflow name is required.")
        if not NAME_RE.match(name):
            raise WorkflowValidationError(
                "Workflow name must be 1-32 chars, start with a letter, end "
                "alphanumeric, and contain only lowercase letters, digits, '_', "
                "'.', or '-'."
            )

    def _build(
        self,
        *,
        user_id: str,
        name: str,
        display_name: str | None,
        description: str,
        steps: list[WorkflowStep],
        enabled: bool,
        created_at=None,
    ) -> Workflow:
        display = (display_name or name).strip() or name
        if len(display) > MAX_DISPLAY_NAME_LEN:
            raise WorkflowValidationError(
                f"Display name must be at most {MAX_DISPLAY_NAME_LEN} characters."
            )
        desc = (description or "").strip()
        if len(desc) > MAX_DESCRIPTION_LEN:
            raise WorkflowValidationError(
                f"Description must be at most {MAX_DESCRIPTION_LEN} characters."
            )
        clean_steps = self._validate_steps(steps)

        now = _now()
        return Workflow(
            id=name,
            userId=user_id,
            name=name,
            displayName=display,
            description=desc,
            steps=clean_steps,
            enabled=bool(enabled),
            createdAt=created_at or now,
            updatedAt=now,
        )

    def _validate_steps(self, steps: list[WorkflowStep]) -> list[WorkflowStep]:
        if not steps:
            raise WorkflowValidationError("A workflow must have at least one step.")
        if len(steps) > MAX_STEPS:
            raise WorkflowValidationError(
                f"A workflow may have at most {MAX_STEPS} steps."
            )
        clean: list[WorkflowStep] = []
        for i, step in enumerate(steps):
            agent = (step.agent or "").strip().lower()
            if not agent:
                raise WorkflowValidationError(f"Step {i + 1}: agent is required.")
            if not NAME_RE.match(agent):
                raise WorkflowValidationError(
                    f"Step {i + 1}: '{agent}' is not a valid @mentionable agent name."
                )
            instruction = (step.instruction or "").strip()
            if not instruction:
                raise WorkflowValidationError(
                    f"Step {i + 1}: instruction is required."
                )
            if len(instruction) > MAX_INSTRUCTION_LEN:
                raise WorkflowValidationError(
                    f"Step {i + 1}: instruction must be at most "
                    f"{MAX_INSTRUCTION_LEN} characters."
                )
            # Guarantee the run input is never silently dropped: the first step
            # must consume {input}. Later steps thread {previous} automatically and
            # may legitimately ignore the original input.
            if i == 0 and INPUT_TOKEN not in instruction:
                raise WorkflowValidationError(
                    f"The first step's instruction must include the {INPUT_TOKEN} "
                    "placeholder so the run input reaches the workflow."
                )
            clean.append(
                WorkflowStep(
                    agent=agent,
                    instruction=instruction,
                    extraTools=self._validate_step_tools(i, step.extraTools),
                )
            )
        return clean

    def _validate_step_tools(self, index: int, tools: list[str]) -> list[str]:
        """Normalize and allowlist a step's extra tools.

        Rejects anything outside the server-approved attachable set, including
        ``mcp:`` names: those are per-user and dynamic, and this service has no
        way to resolve them. That costs nothing, because ``extraTools`` is
        *additive* — an agent's own ``mcp:`` tools already reach the step.
        """
        if not tools:
            return []
        if len(tools) > MAX_STEP_TOOLS:
            raise WorkflowValidationError(
                f"Step {index + 1}: at most {MAX_STEP_TOOLS} extra tools."
            )
        seen: set[str] = set()
        clean: list[str] = []
        for raw in tools:
            tool = (raw or "").strip()
            if not tool:
                raise WorkflowValidationError(
                    f"Step {index + 1}: an extra tool name cannot be empty."
                )
            if tool in seen:
                raise WorkflowValidationError(
                    f"Step {index + 1}: duplicate tool '{tool}'."
                )
            if tool not in self._attachable:
                allowed = ", ".join(sorted(self._attachable)) or "(none)"
                raise WorkflowValidationError(
                    f"Step {index + 1}: tool '{tool}' cannot be added to a "
                    f"workflow step. Allowed: {allowed}."
                )
            if tool == RUN_WORKFLOW_TOOL_NAME:
                raise WorkflowValidationError(
                    f"Step {index + 1}: tool '{tool}' cannot be nested inside a workflow."
                )
            seen.add(tool)
            clean.append(tool)
        return clean
