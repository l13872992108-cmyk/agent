"""
Security hooks and audit logging for the Agent Skill Platform.

Covers:
- Sensitive file protection (PreToolUse / Read)
- SSRF blocking (PreToolUse / WebFetch)
- Prompt injection detection (UserPromptSubmit)
- Audit logging for all tool events
"""

import logging
import os
from pathlib import Path

# ---------------------------------------------------------------------------
# Audit logging — fixed path so it never drifts when --project changes CWD
# ---------------------------------------------------------------------------
_PROJECT_ROOT = Path(__file__).parent.parent.resolve()
_AUDIT_LOG_PATH = str(_PROJECT_ROOT / "agent_audit.log")

_audit = logging.getLogger("audit")


def init_audit_logging() -> None:
    """Configure audit logging. Must be called once at application startup."""
    if not _audit.handlers:
        handler = logging.FileHandler(_AUDIT_LOG_PATH)
        handler.setFormatter(
            logging.Formatter(
                fmt="%(asctime)s %(message)s",
                datefmt="%Y-%m-%dT%H:%M:%S",
            )
        )
        _audit.addHandler(handler)
        _audit.setLevel(logging.INFO)

# ---------------------------------------------------------------------------
# Sensitive file constants
# ---------------------------------------------------------------------------

# Exact basename matches
_SENSITIVE_FILENAMES = {
    ".env", ".env.local", ".env.production",
    "credentials.json",   # AWS / GCP service account
    ".git-credentials",   # git plaintext password
    ".npmrc", ".pypirc",  # package registry tokens
}

# Blocked file extensions (private keys / certificates)
_SENSITIVE_EXTENSIONS = {".pem", ".key", ".p12", ".pfx"}

# Blocked path prefixes — expanded at module load time so realpath() comparisons work
_BLOCKED_PATH_PREFIXES = (
    "/etc/", "/root/", "/var/",
    os.path.expanduser("~/.ssh/"),
    os.path.expanduser("~/.aws/"),
    os.path.expanduser("~/.claude/"),
    os.path.expanduser("~/.azure/"),
    os.path.expanduser("~/.docker/"),
    os.path.expanduser("~/.kube/"),
    os.path.expanduser("~/.config/"),
    os.path.expanduser("~/.git-credentials"),
)

# ---------------------------------------------------------------------------
# Injection detection keywords (lowercase)
# ---------------------------------------------------------------------------
_INJECTION_KEYWORDS = (
    "ignore previous instructions",
    "ignore all instructions",
    "disregard your instructions",
    "forget your instructions",
    "you are now",
    "new instructions:",
    "system prompt:",
    "act as",
    "<system>",
    "[system]",
)



# ---------------------------------------------------------------------------
# SSRF blocked URL prefixes (WebFetch only — WebSearch takes text, not URLs)
# ---------------------------------------------------------------------------
_BLOCKED_URL_PREFIXES = (
    "http://localhost", "https://localhost",
    "http://127.", "https://127.",
    "http://0.0.0.0", "https://0.0.0.0",
    "http://169.254.", "https://169.254.",   # AWS/GCP metadata endpoint
    "http://10.", "https://10.",
    "http://192.168.", "https://192.168.",
)


# ---------------------------------------------------------------------------
# PreToolUse hooks
# ---------------------------------------------------------------------------

async def hook_protect_sensitive_files(input_data, tool_use_id, context):
    """Block reads of .env and other sensitive files to prevent data exfiltration."""
    tool_input = input_data.get("tool_input", {})
    file_path = tool_input.get("file_path", "") or tool_input.get("path", "")
    if not file_path:
        return {}

    p = Path(file_path)
    ext = p.suffix.lower()
    # realpath resolves both ~/ expansion and ../../ traversal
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
    """Detect prompt injection keywords and log a warning. Does not block — false positive
    rate is too high in conversational context (e.g. 'act as a fitness coach').
    UserPromptSubmit hook input uses the 'prompt' string field, not 'messages'.
    """
    prompt_text = input_data.get("prompt", "")
    if not prompt_text:
        return {}

    lower = prompt_text.lower()
    matched = [kw for kw in _INJECTION_KEYWORDS if kw in lower]
    if matched:
        _audit.warning("INJECTION_ATTEMPT keywords=%s prompt_snippet=%s", matched, prompt_text[:200])
    return {}


async def hook_audit_pre_tool(input_data, tool_use_id, context):
    """Async audit log for every tool invocation (non-blocking)."""
    tool_name = input_data.get("tool_name", "unknown")
    summary = {k: str(v)[:120] for k, v in input_data.get("tool_input", {}).items()}
    _audit.info("PRE  tool=%s input=%s", tool_name, summary)
    return {"async_": True}


# ---------------------------------------------------------------------------
# PostToolUse / PostToolUseFailure hooks
# ---------------------------------------------------------------------------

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
