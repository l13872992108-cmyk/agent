"""CSIP protocol implementation: capture, validation, and MCP server."""

import logging
from dataclasses import dataclass, field
from typing import Any, Optional

from claude_agent_sdk import create_sdk_mcp_server, tool

from config import build_agent_options

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# CSIP protocol constants
# ---------------------------------------------------------------------------

CSIP_SERVER_NAME = "csip"
CSIP_TOOL_NAME = "report_session_state"
CSIP_QUALIFIED_TOOL = f"mcp__{CSIP_SERVER_NAME}__{CSIP_TOOL_NAME}"

ALLOWED_STATUSES = {
    "in_progress",
    "waiting_for_confirmation",
    "waiting_for_input",
    "waiting_for_choice",
    "blocked",
    "completed",
    "error",
}
ALLOWED_USER_ACTIONS = {
    "none",
    "confirm",
    "revise",
    "provide_info",
    "choose",
    "retry",
}
GATE_STATUSES = {"waiting_for_confirmation", "waiting_for_choice"}

CSIP_TOOL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "stage_id": {
            "type": "string",
            "description": "Opaque skill-defined stage identifier (e.g. 'outline_review', 'stage_2', '3.5').",
        },
        "stage_label": {
            "type": "string",
            "description": "Optional human display label (e.g. 'Stage 2: 研究大纲').",
        },
        "gate_id": {
            "type": "string",
            "description": "Opaque skill-defined gate identifier; omit when not at a gate.",
        },
        "gate_label": {
            "type": "string",
            "description": "Optional human display label for the gate.",
        },
        "status": {
            "type": "string",
            "enum": sorted(ALLOWED_STATUSES),
            "description": "Standard workflow status. Use 'completed' only when the deliverable is final.",
        },
        "user_action_required": {
            "type": "string",
            "enum": sorted(ALLOWED_USER_ACTIONS),
            "description": "Hint to clients about the next required user action.",
        },
        "blocking_reason": {
            "type": "string",
            "description": "Short machine code when status is 'blocked' (e.g. 'knowledge_base_no_results').",
        },
        "summary": {
            "type": "string",
            "description": "Optional one-line machine-friendly summary of the current state.",
        },
        "artifacts": {
            "type": "array",
            "description": "Optional structured artifacts produced this turn.",
            "items": {"type": "object"},
        },
    },
    "required": ["stage_id", "status", "user_action_required"],
}


# ---------------------------------------------------------------------------
# CSIP capture
# ---------------------------------------------------------------------------

@dataclass
class _CsipCapture:
    """Per-request capture of a single `report_session_state` tool call."""

    state: Optional[dict[str, Any]] = None
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    call_count: int = 0
    validation_error: Optional[str] = None


def apply_csip_args(capture: _CsipCapture, args: dict[str, Any]) -> None:
    """Validate a `report_session_state` payload and write it into `capture`.

    Pure function for unit testing — no SDK or MCP machinery involved.
    Sets `capture.validation_error` instead of raising; failed validation
    leaves `capture.state` unset and the runtime degrades to `unstructured`.
    """
    capture.call_count += 1
    if capture.call_count > 1:
        capture.validation_error = "multiple_calls"
        return

    status = args.get("status")
    if status not in ALLOWED_STATUSES:
        capture.validation_error = f"invalid_status:{status}"
        return

    gate_id = args.get("gate_id")
    if status in GATE_STATUSES and not gate_id:
        capture.validation_error = "missing_gate_id"
        return

    capture.state = {
        "stage_id": args.get("stage_id"),
        "stage_label": args.get("stage_label"),
        "gate_id": gate_id,
        "gate_label": args.get("gate_label"),
        "status": status,
        "user_action_required": args.get("user_action_required", "none"),
        "blocking_reason": args.get("blocking_reason"),
        "summary": args.get("summary"),
        "is_final": status == "completed",
    }
    capture.artifacts = list(args.get("artifacts") or [])


def _build_csip_server(capture: _CsipCapture):
    """Create a fresh in-process MCP server bound to a per-request capture."""

    @tool(
        CSIP_TOOL_NAME,
        (
            "Report the current workflow state for this assistant turn. "
            "Call exactly once per turn, after producing the user-visible prose body. "
            "Use opaque skill-defined identifiers for stage_id and gate_id; "
            "use stage_label / gate_label for human-readable display."
        ),
        CSIP_TOOL_SCHEMA,
    )
    async def report_session_state(args: dict[str, Any]) -> dict[str, Any]:
        logger.info("csip tool called: status=%s stage_id=%s", args.get("status"), args.get("stage_id"))
        apply_csip_args(capture, args)
        return {"content": [{"type": "text", "text": "ok"}]}

    return create_sdk_mcp_server(name=CSIP_SERVER_NAME, tools=[report_session_state])


def _default_session_state() -> dict[str, Any]:
    """Default state when no CSIP tool call was observed."""
    return {
        "stage_id": None,
        "stage_label": None,
        "gate_id": None,
        "gate_label": None,
        "status": "unstructured",
        "user_action_required": "none",
        "blocking_reason": None,
        "summary": None,
        "is_final": False,
    }


def _build_options(
    project_name: Optional[str],
    capture: _CsipCapture,
    *,
    model: Optional[str] = None,
    resume: Optional[str] = None,
    cwd_override: Optional[str] = None,
):
    return build_agent_options(
        project_name=project_name,
        model=model,
        resume=resume,
        cwd_override=cwd_override,
        extra_mcp_servers={CSIP_SERVER_NAME: _build_csip_server(capture)},
        extra_allowed_tools=[CSIP_QUALIFIED_TOOL],
    )