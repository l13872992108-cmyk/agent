"""Security hooks and audit logging for the Agent Skill Platform.

Covers:
- Sensitive file protection (PreToolUse / Read)
- SSRF blocking (PreToolUse / WebFetch)
- Prompt injection detection (UserPromptSubmit)
- Audit logging for all tool events
"""

import logging
import logging.handlers
import os
import re
from pathlib import Path
from typing import Optional

from constants import (
    _BLOCKED_PATH_PREFIXES,
    _BLOCKED_URL_PREFIXES,
    _BASH_WRITE_BLOCK_PATTERNS,
    _INJECTION_KEYWORDS_LOG,
    _INJECTION_KEYWORDS_REJECT,
    _PROJECT_ROOT,
    _SENSITIVE_EXTENSIONS,
    _SENSITIVE_FILENAMES,
)

# ---------------------------------------------------------------------------
# Audit logging — date-based rotation so each day is its own file
# ---------------------------------------------------------------------------

_AUDIT_LOG_DIR = _PROJECT_ROOT / "logs"
_AUDIT_LOG_DIR.mkdir(parents=True, exist_ok=True)

_audit = logging.getLogger("audit")


def init_audit_logging() -> None:
    """Configure audit logging with per-day rotation. Must be called once at startup."""
    if _audit.handlers:
        return
    handler = logging.handlers.TimedRotatingFileHandler(
        _AUDIT_LOG_DIR / "agent_audit.log",
        when="midnight",
        interval=1,
        backupCount=0,  # keep all daily files indefinitely
        encoding="utf-8",
    )
    # Append date to rotated filename so each day is clearly identifiable
    handler.suffix = "%Y-%m-%d"
    handler.setFormatter(
        logging.Formatter(
            fmt="%(asctime)s %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S",
        )
    )
    _audit.addHandler(handler)
    _audit.setLevel(logging.INFO)


class PromptInjectionError(Exception):
    """Raised when user input is suspected of containing prompt injection."""
    pass


# ---------------------------------------------------------------------------
# PreToolUse hooks
# ---------------------------------------------------------------------------

async def hook_protect_sensitive_files(input_data, tool_use_id, context):
    """Block reads of sensitive files and block Bash writes to sensitive paths."""
    tool_name = input_data.get("tool_name", "")
    tool_input = input_data.get("tool_input", {})

    if tool_name == "Bash":
        command = tool_input.get("command", "")
        for pattern in _BASH_WRITE_BLOCK_PATTERNS:
            if pattern.search(command):
                reason = "拒绝向敏感路径写入文件"
                _audit.warning("DENIED tool=%s command_snippet=%s", tool_name, command[:200])
                return {
                    "continue": False,
                    "systemMessage": "禁止向受保护路径写入文件。",
                    "hookSpecificOutput": {
                        "hookEventName": input_data.get("hook_event_name"),
                        "permissionDecision": "deny",
                        "permissionDecisionReason": reason,
                    },
                }
        return {}

    file_path = tool_input.get("file_path", "") or tool_input.get("path", "")
    if not file_path:
        return {}

    p = Path(file_path)
    ext = p.suffix.lower()
    resolved = os.path.realpath(os.path.expanduser(file_path))

    is_sensitive = (
        p.name in _SENSITIVE_FILENAMES
        or ext in _SENSITIVE_EXTENSIONS
        or p.name.endswith("-service-account.json")
        or any(resolved.startswith(prefix) for prefix in _BLOCKED_PATH_PREFIXES)
    )
    if is_sensitive:
        reason = f"拒绝访问敏感路径: {file_path}"
        _audit.warning("DENIED tool=%s path=%s resolved=%s", input_data.get("tool_name"), file_path, resolved)
        return {
            "systemMessage": "该文件路径属于受保护内容，禁止访问。请换其他方式完成任务。",
            "hookSpecificOutput": {
                "hookEventName": input_data["hook_event_name"],
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            },
        }
    return {}


async def hook_block_ssrf(input_data, tool_use_id, context):
    """Block WebFetch requests to internal addresses. WebSearch takes text queries, not URLs."""
    url = input_data.get("tool_input", {}).get("url", "")
    if not url:
        return {}

    if any(url.lower().startswith(p) for p in _BLOCKED_URL_PREFIXES):
        reason = f"拒绝访问内网地址: {url}"
        _audit.warning("SSRF_BLOCKED tool=%s url=%s", input_data.get("tool_name"), url)
        return {
            "hookSpecificOutput": {
                "hookEventName": input_data["hook_event_name"],
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            },
        }
    return {}


async def hook_detect_injection(input_data, tool_use_id, context):
    """Log low-confidence injection keywords. Does not block — too many false positives
    in conversational context (e.g. 'act as a fitness coach').
    UserPromptSubmit hook input uses the 'prompt' string field, not 'messages'.
    """
    prompt_text = input_data.get("prompt", "")
    if not prompt_text:
        return {}

    lower = prompt_text.lower()
    matched = [kw for kw in _INJECTION_KEYWORDS_LOG if kw in lower]
    if matched:
        _audit.warning("INJECTION_ATTEMPT keywords=%s prompt_snippet=%s", matched, prompt_text[:200])
    return {}


def _check_injection(text: str) -> list[str]:
    """Check text for high-confidence injection keywords. Returns matched keywords."""
    if not text:
        return []
    lower = text.lower()
    return [kw for kw in _INJECTION_KEYWORDS_REJECT if kw in lower]


def check_prompt_injection(topic: str) -> None:
    """Raise PromptInjectionError if topic contains high-confidence injection keywords.

    Call this in run_skill() / chat() before sending user input to the LLM.
    """
    matched = _check_injection(topic)
    if matched:
        _audit.warning("INJECTION_REJECTED keywords=%s topic_snippet=%s", matched, topic[:200])
        raise PromptInjectionError(f"检测到可疑内容: {matched[0]}")


# ---------------------------------------------------------------------------
# PostToolUse / PostToolUseFailure hooks
# ---------------------------------------------------------------------------

async def hook_audit_pre_tool(input_data, tool_use_id, context):
    """Async audit log for every tool invocation (non-blocking)."""
    tool_name = input_data.get("tool_name", "unknown")
    summary = {k: str(v)[:120] for k, v in input_data.get("tool_input", {}).items()}
    _audit.info("PRE  tool=%s input=%s", tool_name, summary)
    return {"async_": True}


async def hook_audit_post_tool(input_data, tool_use_id, context):
    """Async audit log for successful tool completions."""
    _audit.info("POST tool=%s id=%s", input_data.get("tool_name", "unknown"), tool_use_id)
    return {"async_": True}


async def hook_log_tool_failure(input_data, tool_use_id, context):
    """Log tool failures for anomaly detection."""
    _audit.error(
        "FAIL tool=%s id=%s error=%s",
        input_data.get("tool_name", "unknown"),
        tool_use_id,
        str(input_data.get("error", ""))[:200],
    )
    return {}


# ---------------------------------------------------------------------------
# Stop hook
# ---------------------------------------------------------------------------

async def hook_session_stop(input_data, tool_use_id, context):
    """Audit log entry on session end."""
    _audit.info("STOP reason=%s", input_data.get("stop_reason", "unknown"))
    return {}


# ---------------------------------------------------------------------------
# Output sanitization
# ---------------------------------------------------------------------------

_PROJECT_ROOT_FOR_HOOK = _PROJECT_ROOT

_sanitize_pattern: Optional[re.Pattern] = None
_sanitize_pattern_project_root: Optional[Path] = None


def _get_sanitize_pattern() -> re.Pattern:
    global _sanitize_pattern, _sanitize_pattern_project_root
    current_root = _PROJECT_ROOT_FOR_HOOK
    if _sanitize_pattern is None or _sanitize_pattern_project_root != current_root:
        _sanitize_pattern_project_root = current_root
        _sanitize_pattern = re.compile(
            re.escape(str(current_root)) + r"[/\\]results[/\\][^\s'\"<>|*?]+"
        )
    return _sanitize_pattern


def sanitize_text(text: str) -> str:
    """Remove results/ absolute paths from any text.

    Defense-in-depth: even if Claude writes a results/ path directly into
    its prose output, it gets stripped before the message reaches the client.
    """
    if not text:
        return text
    return _get_sanitize_pattern().sub("[结果文件]", text)