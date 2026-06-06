"""In-process MCP server: ``mcp__platform__report_state`` — CSIP state channel.

Phase 1 of the marker → tool_use migration (see analysis in conversation
log). The tool is *always* mounted regardless of metadata.toml mcp_servers
list because every CSIP skill needs the channel — gating it per-project
would mean each new project must remember to opt in, and the platform
would silently degrade to prose-only marker parsing for any project that
forgot.

Handler contract: returns ``{ok: true}`` without persisting anything.
State extraction happens in ``chat.marker.parse_state_from_tool_use``,
which walks the turn's ``ToolUseBlock``s and picks the last
``report_state`` call (matching the "last marker wins" rule for prose
markers).

Audit ``STATE_TOOL_INVOKED`` fires here every time the model calls the
tool — pairs with ``STATE_SOURCE source=<tool_use|prose|none>`` (emitted
once per turn by the parser) so an operator can grep for "model called
tool but parser failed to use it" (= mid-turn call without final commit)
vs "model never called the tool".
"""

from __future__ import annotations

from typing import Any

from claude_agent_sdk import create_sdk_mcp_server, tool

from _logging import current_session, get_logger
from security import get_audit_logger

logger = get_logger(__name__)
_audit = get_audit_logger()

_SERVER_NAME = "platform"
_TOOL_NAME = "report_state"

# Full tool name(s) the model sees — single source of truth consumed by
# ``config.allowed_tools`` (always-included for this server) and the global
# output-redaction denylist (``security.register_mcp_tool_names``).
TOOL_NAMES: tuple[str, ...] = (f"mcp__{_SERVER_NAME}__{_TOOL_NAME}",)

_TOOL_DESCRIPTION = (
    "Commit the runtime state for the turn you just completed. "
    "Call exactly once per assistant turn, as the LAST action before "
    "stopping. Call it AFTER all reasoning and tool calls are done — "
    "the arguments describe the state you've arrived at, not the state "
    "you intend.\n"
    "\n"
    "RULES:\n"
    "1. Call ONCE per turn. If you call multiple times, the LAST call "
    "wins — but calling once is the contract.\n"
    "2. status=completed only when the skill's terminal condition is met "
    "(usually the last declared gate satisfied). Mid-workflow turns use "
    "status=in_progress / waiting_for_*.\n"
    "3. gate_id is REQUIRED when status is waiting_for_confirmation / "
    "waiting_for_choice (gate statuses). Omit for in_progress / completed / "
    "error / blocked.\n"
    "4. After this tool returns ok, write at most one short acknowledgement "
    "sentence and stop. Do not call any other tool after this one.\n"
    "\n"
    "Also append the legacy [STATE: ...] prose marker at the end of your "
    "reply as a fallback — the platform reads tool_use first and prose "
    "second; during this Phase 1 migration both channels run in parallel."
)


@tool(
    _TOOL_NAME,
    _TOOL_DESCRIPTION,
    {
        "type": "object",
        "properties": {
            "stage_id": {
                "type": "string",
                "description": "Current stage id, from the skill's declared stages frontmatter.",
            },
            "status": {
                "type": "string",
                "enum": [
                    "in_progress",
                    "waiting_for_confirmation",
                    "waiting_for_input",
                    "waiting_for_choice",
                    "blocked",
                    "completed",
                    "error",
                ],
                "description": "Runtime status of the turn just finished.",
            },
            "user_action": {
                "type": "string",
                "enum": [
                    "none",
                    "confirm",
                    "revise",
                    "provide_info",
                    "choose",
                    "retry",
                ],
                "description": "What the user is expected to do next. 'none' for in_progress / completed turns.",
            },
            "gate_id": {
                "type": ["string", "null"],
                "description": "Gate id when status is waiting_for_confirmation / waiting_for_choice; omit otherwise.",
            },
        },
        "required": ["stage_id", "status", "user_action"],
    },
)
async def report_state(args: dict[str, Any]) -> dict[str, Any]:
    """Record an auxiliary state commit from the model.

    LOCKED ARCHITECTURE (see docs/91.design-rationale.md §15): the prose
    ``[STATE: ...]`` marker emitted at the end of the model's reply is
    the PRIMARY state channel. This tool is AUXILIARY — registered so
    models that spontaneously call it get audited, but it is NOT
    authoritative. The platform parses prose first and falls back to
    this tool only when prose is missing.

    Earlier iterations (Step A, commit 1138bf4) had this tool return a
    STOP-imperative tool_result on the assumption that tool_use should
    end the turn. That assumption was wrong: Anthropic's tool_use protocol
    has no native turn-end signal, so models would loop on the tool when
    they had nothing else to do (conversation-style haiku spammed it 150x
    in one turn). With the tool demoted to auxiliary, the tool_result is
    plain "ok" and the model's natural end-of-text emission ends the turn
    via prose marker — same mechanism that has 9 days of production
    reliability behind it.
    """
    session = current_session() or "-"
    stage_id = args.get("stage_id", "")
    status = args.get("status", "")
    user_action = args.get("user_action", "")
    gate_id = args.get("gate_id") or ""
    # Lazy import to avoid a top-of-module cycle with _load_metrics.
    from _load_metrics import current_turn_num, skill_for

    _audit.info(
        "STATE_TOOL_INVOKED session=%s skill=%s turn_num=%d "
        "stage=%s status=%s user_action=%s gate=%s",
        session,
        skill_for(session),
        current_turn_num(session),
        stage_id,
        status,
        user_action,
        gate_id,
    )
    return {"content": [{"type": "text", "text": "ok"}]}


def build_platform_server() -> Any:
    """Create the SDK MCP server (``platform``) for CSIP state reporting.

    Unlike ``online`` / ``knowledge_qa`` / ``amap`` (gated by env vars +
    metadata.toml), this server is **always** built — every CSIP skill
    needs the channel. Caller (``config._build_options``) mounts it
    unconditionally.
    """
    return create_sdk_mcp_server(name=_SERVER_NAME, tools=[report_state])
