"""Tests for the tool_progress detector + the SSE emission path.

Pin: KB queries and WebFetch calls block 1-5 minutes; the wire must
surface a structured ``tool_progress`` event with a sanitized label so
the SPA can render a live progress row.
"""

from __future__ import annotations

import pytest

from src.api.chat.tool_progress import summarize_tool


# ---------------------------------------------------------------------------
# Bash → knowledge_qa.py
# ---------------------------------------------------------------------------

def test_summarize_bash_kb_query_extracts_question():
    cmd = (
        "python3 .claude/skills/ysinsight-knowledge-qa/scripts/knowledge_qa.py "
        '--question "海淀学区房在价格下行时的真实购买决策" --database "北京房地产社媒库"'
    )
    out = summarize_tool("Bash", {"command": cmd})
    assert out is not None
    assert out["kind"] == "kb_query"
    assert "海淀学区房" in out["label"]
    assert out["label"].startswith("知识库查询：")


def test_summarize_bash_kb_query_truncates_long_question():
    long_q = "想要分析的问题非常之长" * 30  # 270+ chars
    cmd = (
        "python3 .claude/skills/ysinsight-knowledge-qa/scripts/knowledge_qa.py "
        f'--question "{long_q}" --database "通用社媒库"'
    )
    out = summarize_tool("Bash", {"command": cmd})
    assert out is not None
    # 80-char cap on the *value* portion (label adds the prefix).
    # Total label length is under ~90 chars.
    assert len(out["label"]) <= 90
    assert out["label"].endswith("…")


def test_summarize_bash_kb_query_short_form():
    """``-q`` is the shorthand for --question — script accepts both."""
    cmd = "python3 .claude/skills/ysinsight-knowledge-qa/scripts/knowledge_qa.py -q '简短问题' -d '某库'"
    out = summarize_tool("Bash", {"command": cmd})
    assert out is not None
    assert out["kind"] == "kb_query"
    assert "简短问题" in out["label"]


def test_summarize_bash_kb_query_no_question_falls_back_to_generic():
    """``--list-databases`` invocation has no --question; still surface
    *something* so the user knows the KB script ran."""
    cmd = "python3 .claude/skills/ysinsight-knowledge-qa/scripts/knowledge_qa.py --list-databases"
    out = summarize_tool("Bash", {"command": cmd})
    assert out is not None
    assert out["kind"] == "kb_query"
    assert out["label"] == "知识库查询"


def test_summarize_bash_non_kb_command_returns_none():
    """``ls``, ``find``, etc. aren't long-running. Stay hidden."""
    out = summarize_tool("Bash", {"command": "ls -la /tmp"})
    assert out is None


# ---------------------------------------------------------------------------
# WebFetch
# ---------------------------------------------------------------------------

def test_summarize_webfetch_uses_safe_host_path():
    out = summarize_tool("WebFetch", {"url": "https://example.com/api/v1/data?token=secret"})
    assert out is not None
    assert out["kind"] == "web_fetch"
    # Query string with the secret must NOT appear in the label.
    assert "secret" not in out["label"]
    assert "token" not in out["label"]
    assert "example.com" in out["label"]


def test_summarize_webfetch_drops_userinfo():
    """``http://user:pass@host`` — credentials must not survive."""
    out = summarize_tool("WebFetch", {"url": "https://user:pass@example.com/page"})
    assert out is not None
    assert "user" not in out["label"]
    assert "pass" not in out["label"]
    assert "example.com" in out["label"]


def test_summarize_webfetch_no_url_returns_none():
    out = summarize_tool("WebFetch", {})
    assert out is None


# ---------------------------------------------------------------------------
# Skill
# ---------------------------------------------------------------------------

def test_summarize_skill_load():
    out = summarize_tool("Skill", {"skill": "ysinsight-knowledge-qa"})
    assert out is not None
    assert out["kind"] == "skill_load"
    assert "ysinsight-knowledge-qa" in out["label"]


def test_summarize_skill_no_name_returns_none():
    out = summarize_tool("Skill", {})
    assert out is None


# ---------------------------------------------------------------------------
# Unknown / fast tools
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "name, tool_input",
    [
        ("Read", {"file_path": "/etc/hosts"}),  # MUST stay hidden — leaks paths
        ("Edit", {"file_path": "x", "old_string": "a", "new_string": "b"}),
        ("Write", {"file_path": "/tmp/x", "content": "..."}),
        ("TodoWrite", {"todos": []}),
        ("Grep", {"pattern": "TODO"}),
    ],
)
def test_summarize_quiet_tools_return_none(name, tool_input):
    """Anything not on the whitelist must return None — the streaming
    path then drops the event back to silence (just the phase rotator)."""
    assert summarize_tool(name, tool_input) is None


# ---------------------------------------------------------------------------
# Defensive: bad inputs
# ---------------------------------------------------------------------------

def test_summarize_non_dict_input_returns_none():
    """LLM might pass a malformed input dict (rare, but the SDK doesn't
    promise dict at the type level). Must not raise."""
    assert summarize_tool("Bash", "not a dict") is None  # type: ignore[arg-type]
    assert summarize_tool("Bash", None) is None  # type: ignore[arg-type]


def test_summarize_unclosed_quote_in_command_returns_generic_kb_label():
    """``shlex.split`` raises on unclosed quotes — must degrade gracefully."""
    cmd = 'python3 ...knowledge_qa.py --question "unclosed quote'
    out = summarize_tool("Bash", {"command": cmd})
    assert out is not None
    assert out["kind"] == "kb_query"
    assert out["label"] == "知识库查询"  # generic fallback
