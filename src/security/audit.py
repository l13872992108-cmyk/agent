"""Audit log + non-blocking PostToolUse / Stop hooks.

The audit logger rotates daily at midnight; retention is configurable via
``AUDIT_LOG_BACKUP_DAYS`` (default 365 days). A size cap
(``AUDIT_LOG_MAX_BYTES``, default 0 = disabled) acts as a fallback for
single-day blowouts (red-team / load spikes). Hook callbacks here are
observation-only; blocking decisions live in ``guard``.
"""

from __future__ import annotations

import logging
import logging.handlers
import os

from _logging import TimedSizeRotatingFileHandler

from .constants import PROJECT_ROOT

# How many rotated audit files to keep. 365 days by default — long enough for
# typical compliance review windows (annual audits, incident retro), short
# enough that the directory doesn't grow unbounded on long-running deployments.
# Set ``AUDIT_LOG_BACKUP_DAYS=0`` to keep forever (legacy behaviour).
_AUDIT_BACKUP_DAYS = int(os.getenv("AUDIT_LOG_BACKUP_DAYS", "365"))

# Intraday size cap (bytes). Default 0 = disabled. Recommended production
# value: 500 MiB or so — a normal day is well under 100 MiB; the cap
# protects against a runaway INJECTION_REJECTED loop or a misbehaving
# hook filling the disk before midnight rotation arrives. Set via env to
# avoid a code change for each deploy-specific value.
_AUDIT_MAX_BYTES = max(0, int(os.getenv("AUDIT_LOG_MAX_BYTES", "0")))

# ---------------------------------------------------------------------------
# Logger
# ---------------------------------------------------------------------------

_AUDIT_LOG_DIR = PROJECT_ROOT / "logs"
_AUDIT_LOG_DIR.mkdir(parents=True, exist_ok=True)

_audit = logging.getLogger("audit")


def init_audit_logging() -> None:
    """Configure audit logging with per-day rotation + optional size cap.
    Idempotent.

    The audit logger is intentionally **isolated** from application logging
    (``propagate=False``) so security events stay in a tamper-evident sink
    that is reviewed separately. Format is minimal and stable so log
    aggregation / forensic tooling can rely on it. ``AUDIT_LOG_MAX_BYTES``
    (default 0 = disabled) bounds the live-day file size for runaway
    protection; when 0 the handler is a no-op extension of
    :class:`TimedRotatingFileHandler`.
    """
    if _audit.handlers:
        return
    handler = TimedSizeRotatingFileHandler(
        _AUDIT_LOG_DIR / "agent_audit.log",
        when="midnight",
        interval=1,
        backupCount=_AUDIT_BACKUP_DAYS,
        encoding="utf-8",
        max_bytes=_AUDIT_MAX_BYTES,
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

# ``_safe_observation`` converts unhandled exceptions inside each hook into a
# ``HOOK_OBS_FAILED hook=<name>`` audit row + empty return, matching the
# fail-soft contract (audit failure must never block a tool call). The
# wrappers live in ``_hook_wrappers`` rather than ``guard`` so this module
# can decorate without creating a guard ↔ audit import cycle.
from ._hook_wrappers import _safe_observation  # noqa: E402


@_safe_observation("hook_audit_pre_tool")
async def hook_audit_pre_tool(input_data, tool_use_id, context):
    tool_name = input_data.get("tool_name", "unknown")
    # Lazy import: ``sanitize`` already imports this module's
    # ``get_audit_logger``, so importing at module top would create a
    # circular dependency. Hook fires per tool call (low frequency
    # vs file IO) so the import overhead is negligible after first call.
    from .sanitize import sanitize_text
    summary = {
        k: sanitize_text(str(v))[:120]
        for k, v in input_data.get("tool_input", {}).items()
    }
    _audit.info("PRE  tool=%s input=%s", tool_name, summary)
    return {"async_": True}


@_safe_observation("hook_audit_post_tool")
async def hook_audit_post_tool(input_data, tool_use_id, context):
    _audit.info("POST tool=%s id=%s", input_data.get("tool_name", "unknown"), tool_use_id)
    return {"async_": True}


@_safe_observation("hook_log_tool_failure")
async def hook_log_tool_failure(input_data, tool_use_id, context):
    _audit.error(
        "FAIL tool=%s id=%s error=%s",
        input_data.get("tool_name", "unknown"),
        tool_use_id,
        str(input_data.get("error", ""))[:200],
    )
    return {}


@_safe_observation("hook_session_stop")
async def hook_session_stop(input_data, tool_use_id, context):
    _audit.info("STOP reason=%s", input_data.get("stop_reason", "unknown"))
    # Flush any pending per-stage execution counters so a session that
    # ends mid-stage still emits its final STAGE_EXECUTION_PATTERN row.
    # Lazy import: ``execution_pattern`` imports ``get_audit_logger``
    # from this module, so a top-level import would loop.
    from _logging import current_session
    from .execution_pattern import finalize_session_execution
    finalize_session_execution(current_session())
    return {}
