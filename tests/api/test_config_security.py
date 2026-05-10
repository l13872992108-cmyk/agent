"""Snapshot tests pinning the security-critical fields of ``build_agent_options``.

These tests do NOT verify SDK behavior — they verify our *configuration*. The
SDK is responsible for actually rejecting non-allowed tools when
``permission_mode="dontAsk"`` is set; here we only catch drift in the policy
we hand the SDK (someone accidentally adding ``MultiEdit`` to the allowlist,
flipping permission_mode, removing the SSRF hook from the matcher list, etc.).

Pair this with the per-hook behavior tests in ``test_security_*.py`` to cover
both layers.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import config
from config import build_agent_options


# ---------------------------------------------------------------------------
# allowed_tools / disallowed_tools / permission_mode
# ---------------------------------------------------------------------------

# Tools the platform never grants. If this list shrinks (e.g. someone adds
# MultiEdit because "it's just a Write variant"), we want the test to fail
# loudly — those tools either bypass our hooks (NotebookEdit writes anywhere)
# or expand the agent's blast radius (Task can spawn subagents that don't
# inherit the parent's allowlist semantics in earlier SDK versions).
_FORBIDDEN_TOOLS = frozenset({
    "MultiEdit",       # bypasses Write/Edit per-call hook fanout in old SDKs
    "NotebookEdit",    # Jupyter cell edits → workspace escape via cell magic
    "Task",            # spawns subagents, allowlist propagation not guaranteed
    "TodoWrite",       # writes to ~/.claude/, escapes workspace prefix rule
    "Agent",           # alias for Task in some SDK versions
})


@pytest.fixture
def force_offline(monkeypatch):
    """Force offline-mode (no DASHSCOPE_API_KEY) so the online search MCP
    server is not mounted. Two test paths exist (online/offline) — pin both."""
    monkeypatch.setattr(config, "build_online_search_server", lambda: None)


@pytest.fixture
def force_online(monkeypatch):
    """Force online-mode by stubbing the MCP server factory to a sentinel."""
    sentinel = {"_test": "online"}
    monkeypatch.setattr(config, "build_online_search_server", lambda: sentinel)


def test_allowed_tools_offline_snapshot(force_offline):
    opts = build_agent_options()
    assert opts.allowed_tools == [
        "Skill", "Read", "Bash", "Write", "Edit", "WebSearch", "WebFetch",
    ], (
        "allowed_tools drifted — every change to this list is a security "
        "decision; update the snapshot intentionally and audit the new tool's "
        "hook coverage."
    )
    assert opts.disallowed_tools == []


def test_allowed_tools_online_snapshot(force_online):
    """When DASHSCOPE_API_KEY is set, native web tools are disabled and the
    platform's MCP search is mounted in their place. The LLM should see exactly
    one search facility (no native WebSearch/WebFetch + the MCP tool)."""
    opts = build_agent_options()
    assert opts.allowed_tools == [
        "Skill", "Read", "Bash", "Write", "Edit",
        config._ONLINE_SEARCH_TOOL_NAME,
    ]
    # Native web tools must be on the deny list so they don't leak through if
    # the SDK ever defaults them back on.
    assert "WebSearch" in opts.disallowed_tools
    assert "WebFetch" in opts.disallowed_tools


@pytest.mark.parametrize("tool", sorted(_FORBIDDEN_TOOLS))
def test_forbidden_tools_never_in_allowlist(force_offline, tool):
    """Each forbidden tool gets its own parametrized case so a regression
    flags the specific tool that was wrongly added."""
    opts = build_agent_options()
    assert tool not in opts.allowed_tools, (
        f"{tool} must not appear in allowed_tools — see the comment on "
        "_FORBIDDEN_TOOLS in this file for why."
    )


def test_permission_mode_is_dont_ask(force_offline):
    """``dontAsk`` means: tools outside ``allowed_tools`` are *silently
    denied* rather than escalated to the user. This is the keystone that
    makes the allowlist enforceable; if it flips to ``acceptEdits`` /
    ``bypassPermissions``, the allowlist becomes advisory."""
    opts = build_agent_options()
    assert opts.permission_mode == "dontAsk"


def test_max_turns_set(force_offline):
    """A finite ``max_turns`` is the only thing standing between an indirect-
    injection loop (model fetches poisoned page → poisoned page tells model
    to fetch again → ...) and unbounded API spend. The exact number can be
    tuned but it must be set."""
    opts = build_agent_options()
    assert opts.max_turns is not None
    assert opts.max_turns > 0


# ---------------------------------------------------------------------------
# Hooks registration — pin the matcher table so a refactor can't silently
# drop a security hook.
# ---------------------------------------------------------------------------

def _hook_names_for(opts, event: str, matcher: str | None) -> list[str]:
    """Return ``__name__`` (or its qualname for closures) of every hook
    registered under (event, matcher)."""
    names: list[str] = []
    for entry in opts.hooks.get(event, []):
        if entry.matcher == matcher:
            for fn in entry.hooks:
                names.append(getattr(fn, "__name__", repr(fn)))
    return names


def test_pre_tool_use_hooks_registered(force_offline):
    opts = build_agent_options()

    # Read sensitive-path hook is bound per-session via the factory, so the
    # registered callable's __name__ is the closure name.
    read_hooks = _hook_names_for(opts, "PreToolUse", "Read")
    assert "hook_protect_sensitive_files_for_workspace" in read_hooks

    bash_hooks = _hook_names_for(opts, "PreToolUse", "Bash")
    assert "hook_bash_policy" in bash_hooks

    for matcher in ("Write", "Edit"):
        hooks = _hook_names_for(opts, "PreToolUse", matcher)
        assert "hook_protect_writes" in hooks, matcher
        assert "hook_protect_sensitive_files_for_workspace" in hooks, matcher

    # SSRF hook moved to the universal matcher (None) so MCP tools are
    # also gated. If someone re-narrows it back to ``WebFetch``, this test
    # fails — that regression silently exposed any URL-accepting MCP tool.
    universal_hooks = _hook_names_for(opts, "PreToolUse", None)
    assert "hook_block_ssrf" in universal_hooks
    assert "hook_audit_pre_tool" in universal_hooks


def test_post_tool_use_hooks_registered(force_offline):
    opts = build_agent_options()
    universal = _hook_names_for(opts, "PostToolUse", None)
    assert "hook_scan_tool_response" in universal
    assert "hook_audit_post_tool" in universal


def test_user_prompt_submit_hook_registered(force_offline):
    opts = build_agent_options()
    universal = _hook_names_for(opts, "UserPromptSubmit", None)
    assert "hook_detect_injection" in universal


def test_stop_hook_registered(force_offline):
    opts = build_agent_options()
    universal = _hook_names_for(opts, "Stop", None)
    assert "hook_session_stop" in universal


# ---------------------------------------------------------------------------
# system_prompt anchor — the untrusted-data contract must be appended to the
# claude_code preset (not replacing it). Pin both the preset name and that
# the contract text is present.
# ---------------------------------------------------------------------------

def test_system_prompt_appends_untrusted_data_anchor(force_offline):
    opts = build_agent_options()
    sp = opts.system_prompt
    # SystemPromptPreset is a TypedDict at runtime — use .get() to sidestep
    # pyright's not-required-key warnings on the SDK union type.
    assert isinstance(sp, dict), f"expected SystemPromptPreset, got {type(sp)}"
    assert sp.get("type") == "preset"
    assert sp.get("preset") == "claude_code"
    # Spot-check the contract — full text in config._UNTRUSTED_DATA_ANCHOR.
    appended = sp.get("append", "")
    assert "安全契约" in appended
    assert "ignore previous instructions" in appended
    assert "boundary" in appended


# ---------------------------------------------------------------------------
# extra_allowed_tools merge behavior — callers (deployment-specific MCP
# tools) can extend but must not override security baselines.
# ---------------------------------------------------------------------------

def test_extra_allowed_tools_extends_not_replaces(force_offline):
    opts = build_agent_options(extra_allowed_tools=["mcp__custom__tool"])
    assert "Skill" in opts.allowed_tools  # baseline preserved
    assert "Read" in opts.allowed_tools
    assert "mcp__custom__tool" in opts.allowed_tools


def test_cwd_override_respected(force_offline, tmp_path: Path):
    opts = build_agent_options(cwd_override=str(tmp_path))
    assert opts.cwd == str(tmp_path)
