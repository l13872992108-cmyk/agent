"""Audit log + non-blocking PostToolUse / Stop hooks.

The audit logger rotates daily at midnight (one file per day, kept forever).
Hook callbacks here are observation-only; blocking decisions live in ``guard``.
"""

from __future__ import annotations

import logging
import logging.handlers

from .constants import PROJECT_ROOT

# ---------------------------------------------------------------------------
# Logger
# ---------------------------------------------------------------------------

_AUDIT_LOG_DIR = PROJECT_ROOT / "logs"
_AUDIT_LOG_DIR.mkdir(parents=True, exist_ok=True)

_audit = logging.getLogger("audit")


def init_audit_logging() -> None:
    """Configure audit logging with per-day rotation. Idempotent.

    The audit logger is intentionally **isolated** from application logging
    (``propagate=False``) so security events stay in a tamper-evident sink
    that is reviewed separately. Format is minimal and stable so log
    aggregation / forensic tooling can rely on it.
    """
    if _audit.handlers:
        return
    handler = logging.handlers.TimedRotatingFileHandler(
        _AUDIT_LOG_DIR / "agent_audit.log",
        when="midnight",
        interval=1,
        backupCount=0,
        encoding="utf-8",
    )
    handler.suffix = "%Y-%m-%d"
    handler.setFormatter(
        logging.Formatter(
            fmt="%(asctime)s %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S",
        )
    )
    _audit.addHandler(handler)
    _audit.setLevel(logging.INFO)
    _audit.propagate = False  # do not bleed audit events into application logs


def get_audit_logger() -> logging.Logger:
    """Return the audit logger (used by ``guard`` to share one sink)."""
    return _audit


# ---------------------------------------------------------------------------
# PostToolUse / Stop hooks — observation only
# ---------------------------------------------------------------------------

async def hook_audit_pre_tool(input_data, tool_use_id, context):
    try:
        tool_name = input_data.get("tool_name", "unknown")
        summary = {k: str(v)[:120] for k, v in input_data.get("tool_input", {}).items()}
        _audit.info("PRE  tool=%s input=%s", tool_name, summary)
    except Exception as exc:
        # Audit failure must never block a tool call — fail soft.
        _audit.error("HOOK_OBS_FAILED hook=hook_audit_pre_tool error=%s", exc)
    return {"async_": True}


async def hook_audit_post_tool(input_data, tool_use_id, context):
    try:
        _audit.info("POST tool=%s id=%s", input_data.get("tool_name", "unknown"), tool_use_id)
    except Exception as exc:
        _audit.error("HOOK_OBS_FAILED hook=hook_audit_post_tool error=%s", exc)
    return {"async_": True}


async def hook_log_tool_failure(input_data, tool_use_id, context):
    try:
        _audit.error(
            "FAIL tool=%s id=%s error=%s",
            input_data.get("tool_name", "unknown"),
            tool_use_id,
            str(input_data.get("error", ""))[:200],
        )
    except Exception as exc:
        _audit.error("HOOK_OBS_FAILED hook=hook_log_tool_failure error=%s", exc)
    return {}


async def hook_session_stop(input_data, tool_use_id, context):
    try:
        _audit.info("STOP reason=%s", input_data.get("stop_reason", "unknown"))
    except Exception as exc:
        _audit.error("HOOK_OBS_FAILED hook=hook_session_stop error=%s", exc)
    return {}
