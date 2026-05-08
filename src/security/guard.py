"""Blocking hooks + prompt injection guard.

PreToolUse hooks deny access to sensitive paths and SSRF targets;
``check_prompt_injection`` is called by the runner before any LLM dispatch.
"""

from __future__ import annotations

import os
from pathlib import Path

from .audit import get_audit_logger
from .constants import (
    BASH_WRITE_BLOCK_PATTERNS,
    BLOCKED_PATH_PREFIXES,
    BLOCKED_URL_PREFIXES,
    INJECTION_KEYWORDS_LOG,
    INJECTION_KEYWORDS_REJECT,
    SENSITIVE_EXTENSIONS,
    SENSITIVE_FILENAMES,
)

_audit = get_audit_logger()


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class PromptInjectionError(Exception):
    """Raised when user input contains a high-confidence injection signal."""


# ---------------------------------------------------------------------------
# PreToolUse hooks
# ---------------------------------------------------------------------------

async def hook_protect_sensitive_files(input_data, tool_use_id, context):
    """Deny reads of sensitive files and Bash writes to sensitive paths."""
    tool_name = input_data.get("tool_name", "")
    tool_input = input_data.get("tool_input", {})

    if tool_name == "Bash":
        command = tool_input.get("command", "")
        for pattern in BASH_WRITE_BLOCK_PATTERNS:
            if pattern.search(command):
                _audit.warning("DENIED tool=%s command_snippet=%s", tool_name, command[:200])
                return _deny(input_data, "禁止向受保护路径写入文件。", "拒绝向敏感路径写入文件")
        return {}

    file_path = tool_input.get("file_path", "") or tool_input.get("path", "")
    if not file_path:
        return {}

    p = Path(file_path)
    ext = p.suffix.lower()
    resolved = os.path.realpath(os.path.expanduser(file_path))

    is_sensitive = (
        p.name in SENSITIVE_FILENAMES
        or ext in SENSITIVE_EXTENSIONS
        or p.name.endswith("-service-account.json")
        or any(resolved.startswith(prefix) for prefix in BLOCKED_PATH_PREFIXES)
    )
    if is_sensitive:
        _audit.warning("DENIED tool=%s path=%s resolved=%s", tool_name, file_path, resolved)
        return _deny(
            input_data,
            "该文件路径属于受保护内容，禁止访问。请换其他方式完成任务。",
            f"拒绝访问敏感路径: {file_path}",
        )
    return {}


async def hook_block_ssrf(input_data, tool_use_id, context):
    """Deny WebFetch URLs that target loopback / link-local / private ranges."""
    url = input_data.get("tool_input", {}).get("url", "")
    if not url:
        return {}
    if any(url.lower().startswith(p) for p in BLOCKED_URL_PREFIXES):
        _audit.warning("SSRF_BLOCKED tool=%s url=%s", input_data.get("tool_name"), url)
        return _deny(input_data, None, f"拒绝访问内网地址: {url}")
    return {}


async def hook_detect_injection(input_data, tool_use_id, context):
    """Log low-confidence injection keywords (does not block)."""
    prompt_text = input_data.get("prompt", "")
    if not prompt_text:
        return {}
    lower = prompt_text.lower()
    matched = [kw for kw in INJECTION_KEYWORDS_LOG if kw in lower]
    if matched:
        _audit.warning("INJECTION_ATTEMPT keywords=%s prompt_snippet=%s", matched, prompt_text[:200])
    return {}


# ---------------------------------------------------------------------------
# Prompt injection guard (called by the runner before LLM dispatch)
# ---------------------------------------------------------------------------

def check_prompt_injection(text: str) -> None:
    """Raise PromptInjectionError if text contains a high-confidence keyword."""
    if not text:
        return
    lower = text.lower()
    for kw in INJECTION_KEYWORDS_REJECT:
        if kw in lower:
            _audit.warning("INJECTION_REJECTED keyword=%s text_snippet=%s", kw, text[:200])
            raise PromptInjectionError(f"检测到可疑内容: {kw}")


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def _deny(input_data: dict, system_message: str | None, reason: str) -> dict:
    out: dict = {
        "hookSpecificOutput": {
            "hookEventName": input_data.get("hook_event_name"),
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        },
    }
    if system_message:
        out["systemMessage"] = system_message
    if "tool_name" in input_data and input_data.get("tool_name") == "Bash":
        out["continue"] = False
    return out
