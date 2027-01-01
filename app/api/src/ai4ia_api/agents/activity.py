"""Turn an agent-runtime :class:`AgentStep` into a redacted, user-facing view.

The runtime emits a step trace (which tool ran, and how it turned out). This maps
each step to an :class:`~ai4ia_api.sessions.models.ActivityStep` for two surfaces:

* the **live** SSE activity stream during a turn (includes the pre-execution
  ``tool_start`` marker so the UI can say "Searching the web..." while it runs),
* the **persisted** trace stored on the assistant message (finalized steps only).

Redaction is deliberate: only a coarse ``kind``, the tool name, a human ``label``,
and a short single-line ``detail`` are surfaced — never raw tool results or
arguments. ``detail`` is sourced *only* from ``AgentStep.detail``, a fixed,
bounded reason/category string the runtime itself sets for denial/error/final
steps (e.g. ``"budget_exceeded"``, ``"missing_scope"``); it is never derived from
tool arguments, since those can carry arbitrary user content (prompts, URLs,
file paths) that must not be persisted or logged. The tool name itself is
re-validated against the same bounded, canonical charset the runtime enforces
(belt-and-suspenders: this is the actual persistence/SSE boundary, so it must
not blindly trust an already-sanitized value from its one current caller).
"""
from __future__ import annotations

from typing import Any

from ..sessions.models import ActivityStep
from .runtime import AgentRunResult, AgentStep
from .tools import is_safe_tool_name, safe_operation_id

# tool name -> (present-progressive label for live, past-tense label for the trace)
_TOOL_VERBS: dict[str, tuple[str, str]] = {
    "web_search": ("Searching the web", "Searched the web"),
    "news_search": ("Searching the news", "Searched the news"),
    "video_search": ("Searching for videos", "Searched for videos"),
    "image_search": ("Searching for images", "Searched for images"),
    "classic_search": ("Searching structured web answers", "Searched structured web answers"),
    "finance_search": ("Looking up financial data", "Looked up financial data"),
    "places_search": ("Looking up places", "Looked up places"),
    "sports_search": ("Looking up sports", "Looked up sports"),
    "sonic_search": ("Searching with Sonic", "Searched with Sonic"),
    "web_autosuggest": ("Finding query suggestions", "Found query suggestions"),
    "browse_url": ("Reading a web page", "Read a web page"),
    "run_code": ("Running code", "Ran code"),
    "export_document": ("Exporting a document", "Exported a document"),
    "fetch_document": ("Reading a document", "Read a document"),
    "process_document": ("Processing a document", "Processed a document"),
    "analyze_attachment": ("Analyzing an attachment", "Analyzed an attachment"),
    "generate_image": ("Generating an image", "Generated an image"),
    "draft_video": ("Preparing a video draft", "Prepared a video draft"),
    "edit_image": ("Editing an image", "Edited an image"),
    "generate_video": ("Generating a video", "Generated a video"),
    "recall_memory": ("Recalling earlier context", "Recalled earlier context"),
    "delegate_to_agent": ("Delegating to an agent", "Delegated to an agent"),
    "calculator": ("Calculating", "Calculated"),
    "get_current_time": ("Checking the time", "Checked the time"),
}

# Bound on the fixed reason/category string surfaced as ``detail`` (defense in
# depth: every current value is far shorter than this, but never trust a future
# call site not to hand us something long or multi-line).
_DETAIL_MAX = 80


def _humanize(tool: str | None) -> str:
    return (tool or "the tool").replace("_", " ")


def _verbs(tool: str | None) -> tuple[str, str]:
    human = _humanize(tool)
    return _TOOL_VERBS.get(tool or "", (f"Running {human}", f"Ran {human}"))


def _safe_detail(detail: str | None) -> str | None:
    """Single-lined, length-capped view of the step's fixed reason/category.

    ``detail`` must already be a bounded, non-content-bearing string (e.g. an
    error category or denial reason) set directly by the runtime -- never text
    derived from tool arguments or results.
    """
    if not isinstance(detail, str):
        return None
    collapsed = " ".join(detail.split())
    return collapsed[:_DETAIL_MAX] if collapsed else None


def serialize_step(step: AgentStep) -> ActivityStep | None:
    """Compact, redacted view of one step, or ``None`` when it isn't surfaced.

    The bare ``final`` marker (the model's natural-language answer) carries no
    activity and is dropped; everything else maps to a labeled entry.
    """
    kind = step.kind
    if kind == "final":
        return None
    tool = step.tool
    if tool is not None and not is_safe_tool_name(tool):
        # Defense in depth: the runtime already sentinels any tool name that
        # isn't both registered and well-formed, but this is the actual
        # persistence/SSE boundary, so it never trusts that unconditionally.
        tool = "unknown_tool"
    present, past = _verbs(tool)
    if kind == "tool_start":
        label = present
    elif kind in ("tool_result", "delegate"):
        label = past
    elif kind == "tool_denied":
        label = f"Blocked {_humanize(tool)}"
    elif kind == "tool_waiting":
        label = f"Waiting for approval: {_humanize(tool)}"
    elif kind == "tool_error":
        label = f"{_humanize(tool).capitalize()} didn't complete"
    else:
        label = present
    out: dict[str, Any] = {"kind": kind, "label": label}
    if tool:
        out["tool"] = tool
    detail = _safe_detail(step.detail)
    if detail:
        out["detail"] = detail
    operation_id = safe_operation_id(step.operation_id)
    if operation_id is not None:
        out["operationId"] = operation_id
    return ActivityStep(**out)


def persisted_trace(steps: list[AgentStep]) -> list[ActivityStep]:
    """Serialize a finalized step list into the trace stored on the message."""
    out: list[ActivityStep] = []
    for step in steps:
        view = serialize_step(step)
        if view is not None:
            out.append(view)
    return out


def persisted_run_trace(run: AgentRunResult) -> list[ActivityStep]:
    """Project child activity without moving its calls into the parent's receipt."""
    steps: list[AgentStep] = []
    placed: set[int] = set()
    for step in run.steps:
        steps.append(step)
        for index, child in enumerate(run.delegations):
            if (
                index not in placed and step.operation_id is not None
                and child.parent_operation_id == step.operation_id
            ):
                steps.extend(child.steps)
                placed.add(index)
    for index, child in enumerate(run.delegations):
        if index not in placed:
            steps.extend(child.steps)
    return persisted_trace(steps)
