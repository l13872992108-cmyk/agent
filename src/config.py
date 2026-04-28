"""Shared configuration builder for ClaudeSDKClient.

Centralises ClaudeAgentOptions construction and project-path resolution
so that CLI runner and API adapter share the same security policy.
"""

import tomllib
from pathlib import Path
from typing import Optional

from claude_agent_sdk import ClaudeAgentOptions, HookMatcher

from security import (
    hook_protect_sensitive_files,
    hook_block_ssrf,
    hook_detect_injection,
    hook_audit_pre_tool,
    hook_audit_post_tool,
    hook_log_tool_failure,
    hook_session_stop,
)

_PROJECT_ROOT = Path(__file__).parent.parent.resolve()


def get_project_root() -> Path:
    """Return the repository root (the directory that contains src/, skills_lib/, etc.)."""
    return _PROJECT_ROOT


def _read_project_model(project_name: Optional[str] = None) -> Optional[str]:
    """Read model from metadata.toml for the given project."""
    if not project_name:
        return None
    metadata_file = _PROJECT_ROOT / "skills_lib" / "metadata.toml"
    if not metadata_file.exists():
        return None
    try:
        metadata = tomllib.loads(metadata_file.read_text(encoding="utf-8"))
        project_key = f"project.{project_name}"
        return metadata.get(project_key, {}).get("model")
    except Exception:
        return None


def resolve_project_cwd(project_name: Optional[str] = None) -> Path:
    """Resolve the working directory for a skill run.

    Raises:
        ValueError: If the requested project directory does not exist.
    """
    if project_name:
        runner_cwd = _PROJECT_ROOT / "projects" / project_name
        if not runner_cwd.exists():
            raise ValueError(f"项目目录不存在: {runner_cwd}")
        return runner_cwd
    return _PROJECT_ROOT


def build_agent_options(
    project_name: Optional[str] = None,
    model: Optional[str] = None,
    resume: Optional[str] = None,
) -> ClaudeAgentOptions:
    """Build ClaudeAgentOptions with the standard security policy.

    Model resolution order:
    1. Explicit ``model`` argument (CLI --model override)
    2. Project's ``model`` field in metadata.toml
    3. None (SDK default)
    """
    runner_cwd = resolve_project_cwd(project_name)
    resolved_model = model or _read_project_model(project_name)

    return ClaudeAgentOptions(
        cwd=str(runner_cwd),
        setting_sources=["project"],
        allowed_tools=["Skill", "Read", "WebSearch", "WebFetch", "Bash"],
        permission_mode="dontAsk",
        disallowed_tools=["Write", "Edit"],
        max_turns=50,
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
