"""CSIP protocol implementation: capture, validation, and MCP server."""

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml

from claude_agent_sdk import create_sdk_mcp_server, tool

from config import build_agent_options


# ---------------------------------------------------------------------------
# Stage manifest parser (Option B)
# ---------------------------------------------------------------------------


def parse_skills_stages(frontmatter: dict) -> list[dict]:
    """Extract csip.stages[] from SKILL.md frontmatter. Returns [] if not Option B."""
    csip = frontmatter.get("csip", {})
    stages = csip.get("stages", [])
    return [
        {
            "id": s["id"],
            "label": s.get("label", s["id"]),
            "gate": s.get("gate"),
        }
        for s in stages
    ]


def is_option_b(frontmatter: dict) -> bool:
    """Check if skill uses Option B (has csip.stages[])."""
    return "stages" in frontmatter.get("csip", {})


STAGE_MANIFEST_TEMPLATE = """You are executing the {skill_name} skill.
Stages (in order):
{stage_list}

IMPORTANT: After every assistant turn, include a state marker in your output:
[STATE: stage=<current_stage_id> status=<status> user_action=<action> gate=<gate_id>]

The Runtime reads the marker and reports state to the client directly.
"""


def build_stage_manifest_prompt(skill_name: str, stages: list[dict]) -> str:
    """Build stage manifest prompt from skill name and stages list."""
    stage_lines = []
    for i, stage in enumerate(stages, 1):
        gate_part = f" [gate: {stage['gate']}]" if stage["gate"] else ""
        stage_lines.append(f"{i}. {stage['id']} — {stage['label']}{gate_part}")
    stage_list = "\n".join(stage_lines)
    return STAGE_MANIFEST_TEMPLATE.format(skill_name=skill_name, stage_list=stage_list)

def _parse_frontmatter(skill_content: str) -> dict:
    """Parse YAML frontmatter from SKILL.md content."""
    match = re.match(r'^---\n(.*?)\n---', skill_content, re.DOTALL)
    if not match:
        return {}
    return yaml.safe_load(match.group(1)) or {}


def _extract_body(skill_content: str) -> str:
    """Extract content after frontmatter."""
    match = re.match(r'^---\n.*?\n---\n', skill_content, re.DOTALL)
    if match:
        return skill_content[match.end():]
    return skill_content


def _build_skill_prompt(
    skill_name: str,
    topic: str,
    workspace_dir: str,
) -> str:
    """Build the full skill prompt with stage manifest (Option B) or raw SKILL.md.

    Reads SKILL.md from workspace_dir/.claude/skills/{skill_name}/SKILL.md.
    If Option B (csip.stages[] present), prepends stage manifest + SKILL.md body.
    Otherwise returns simple query prompt.
    """
    skill_path = Path(workspace_dir) / ".claude" / "skills" / skill_name / "SKILL.md"
    if not skill_path.exists():
        return f"Use the {skill_name} skill to: {topic}"

    content = skill_path.read_text()
    frontmatter = _parse_frontmatter(content)
    stages = parse_skills_stages(frontmatter)

    if is_option_b(frontmatter):
        manifest = build_stage_manifest_prompt(skill_name, stages)
        body = _extract_body(content)
        return f"{manifest}\n\n{body}\n\nUse the {skill_name} skill to: {topic}"
    else:
        return f"Use the {skill_name} skill to: {topic}"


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
            "type": ["string", "null"],
            "description": "Optional human display label (e.g. 'Stage 2: 研究大纲').",
        },
        "gate_id": {
            "type": ["string", "null"],
            "description": "Opaque skill-defined gate identifier; omit (or pass null) when not at a gate.",
        },
        "gate_label": {
            "type": ["string", "null"],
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
            "type": ["string", "null"],
            "description": "Short machine code when status is 'blocked' (e.g. 'knowledge_base_no_results').",
        },
        "summary": {
            "type": ["string", "null"],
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