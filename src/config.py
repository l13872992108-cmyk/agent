"""Shared configuration builder for ClaudeSDKClient.

Centralises ClaudeAgentOptions construction and project-path resolution
so that CLI runner and API adapter share the same security policy.
"""

import os
import tomllib
from pathlib import Path
from typing import Any, Optional

from claude_agent_sdk import ClaudeAgentOptions, HookMatcher


class ProjectNotFoundError(ValueError):
    """Raised when a project directory does not exist."""

_DEFAULT_REQUEST_TIMEOUT_SECONDS = int(os.getenv("REQUEST_TIMEOUT_SECONDS", "300"))
_DATAVIBE_REQUEST_TIMEOUT_SECONDS = int(
    os.getenv("DATAVIBE_REQUEST_TIMEOUT_SECONDS", "1200")
)

from mcp_servers.qwen_search import build_qwen_search_server
from security import (
    hook_protect_sensitive_files,
    hook_block_ssrf,
    hook_detect_injection,
    hook_audit_pre_tool,
    hook_audit_post_tool,
    hook_log_tool_failure,
    hook_session_stop,
)

# ---------------------------------------------------------------------------
# Runtime workspace — canonical root for all path resolution.
# Defined here so that config.py, security.py, and constants.py all
# reference the same value without duplication.
# NOTE: src/api/__init__.py is responsible for ensuring _REPO_ROOT is on
# sys.path before this package is loaded.
# ---------------------------------------------------------------------------
_REPO_ROOT = Path(__file__).parent.parent.resolve()

_QWEN_SEARCH_TOOL_NAME = os.environ.get("QWEN_SEARCH_TOOL_NAME", "mcp__qwen_search__web_search")

# Cached at module level — invalidated by calling refresh_metadata_cache()
_metadata_cache: dict[str, Optional[str]] = {}


def get_request_timeout(project_name: Optional[str] = None) -> int:
    if project_name == "datavibe":
        return _DATAVIBE_REQUEST_TIMEOUT_SECONDS
    return _DEFAULT_REQUEST_TIMEOUT_SECONDS


def get_project_root() -> Path:
    """Return the repository root (the directory that contains src/, project_meta/, etc.)."""
    return _REPO_ROOT


def get_anthropic_auth_token() -> str:
    return os.environ.get("ANTHROPIC_AUTH_TOKEN", "")


def get_anthropic_base_url() -> str:
    return os.environ.get("ANTHROPIC_BASE_URL", "")


def get_summary_model() -> str:
    return os.environ.get("SUMMARY_MODEL", "claude-sonnet-4-6")


def refresh_metadata_cache() -> None:
    """Reload metadata.toml into the process cache. Call after project regeneration."""
    global _metadata_cache
    metadata_file = _REPO_ROOT / "project_meta" / "metadata.toml"
    if not metadata_file.exists():
        _metadata_cache = {}
        return
    try:
        metadata = tomllib.loads(metadata_file.read_text(encoding="utf-8"))
        _metadata_cache = {
            key.removeprefix("project."): data.get("model")
            for key, data in metadata.items()
            if key.startswith("project.")
        }
    except Exception:
        _metadata_cache = {}


def _read_project_model(project_name: Optional[str] = None) -> Optional[str]:
    """Read model from metadata.toml for the given project (cached)."""
    if not project_name:
        return None
    if not _metadata_cache:
        refresh_metadata_cache()
    return _metadata_cache.get(project_name)


def resolve_project_cwd(project_name: Optional[str] = None) -> Path:
    """Resolve the working directory for a skill run.

    Raises:
        ProjectNotFoundError: If the requested project directory does not exist.
    """
    if project_name:
        runner_cwd = _REPO_ROOT / "projects" / project_name
        if not runner_cwd.exists():
            raise ProjectNotFoundError(f"项目目录不存在: {runner_cwd}")
        return runner_cwd
    return _REPO_ROOT


def build_agent_options(
    project_name: Optional[str] = None,
    model: Optional[str] = None,
    resume: Optional[str] = None,
    extra_mcp_servers: Optional[dict[str, Any]] = None,
    extra_allowed_tools: Optional[list[str]] = None,
    cwd_override: Optional[str] = None,
) -> ClaudeAgentOptions:
    """Build ClaudeAgentOptions with the standard security policy.

    Model resolution order:
    1. Explicit ``model`` argument (CLI --model override)
    2. Project's ``model`` field in metadata.toml
    3. None (SDK default)

    `extra_mcp_servers` and `extra_allowed_tools` let callers register additional
    in-process MCP servers (e.g. the CSIP `report_session_state` tool).

    Web search provider:
    - When DASHSCOPE_API_KEY is set, native WebSearch/WebFetch are disabled and
      a qwen-search in-process SDK MCP server is mounted instead.
    - When unset, native WebSearch/WebFetch remain available (subject to API
      provider support).
    """
    runner_cwd = cwd_override if cwd_override else str(resolve_project_cwd(project_name))
    resolved_model = model or _read_project_model(project_name)

    qwen_server = build_qwen_search_server()
    qwen_enabled = qwen_server is not None

    allowed_tools = ["Skill", "Read", "Bash"]
    disallowed_tools = ["Write", "Edit"]

    if qwen_enabled:
        # Native WebSearch/WebFetch disabled when qwen is available
        disallowed_tools.extend(["WebSearch", "WebFetch"])
        allowed_tools.append(_QWEN_SEARCH_TOOL_NAME)
    else:
        allowed_tools.extend(["WebSearch", "WebFetch"])
    if extra_allowed_tools:
        allowed_tools.extend(extra_allowed_tools)

    mcp_servers: dict[str, Any] = {}
    if qwen_server:
        mcp_servers["qwen_search"] = qwen_server
    if extra_mcp_servers:
        mcp_servers.update(extra_mcp_servers)

    return ClaudeAgentOptions(
        cwd=str(runner_cwd),
        setting_sources=["project"],
        allowed_tools=allowed_tools,
        permission_mode="dontAsk",
        disallowed_tools=disallowed_tools,
        max_turns=50,
        mcp_servers=mcp_servers,
        hooks={
            "PreToolUse": [
                HookMatcher(matcher="Read", hooks=[hook_protect_sensitive_files]),
                HookMatcher(matcher="WebFetch", hooks=[hook_block_ssrf]),
                HookMatcher(hooks=[hook_audit_pre_tool]),
            ],
            "PostToolUse": [
                HookMatcher(hooks=[hook_audit_post_tool]),
            ],
            "PostToolUseFailure": [
                HookMatcher(hooks=[hook_log_tool_failure]),
            ],
            "UserPromptSubmit": [
                HookMatcher(hooks=[hook_detect_injection]),
            ],
            "Stop": [
                HookMatcher(hooks=[hook_session_stop]),
            ],
        },
        model=resolved_model,
        resume=resume,
    )
