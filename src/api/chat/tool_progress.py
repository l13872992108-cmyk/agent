"""Whitelist-based detector for long-running tool invocations.

Some tools the LLM calls (KB queries, deep web fetches) block for minutes.
The default streaming model hides ToolUseBlock from the wire — operators
inspect the audit log — which leaves end users staring at a generic
"调用工具" placeholder with no idea what's actually happening.

This module surfaces a structured ``tool_progress`` event for the
**specific** known-slow tools we want to give live feedback for, with the
input scrubbed through the platform sanitizer so file paths / tokens don't
leak. Unknown / fast tools return ``None`` and stay hidden as before.

Event shape (forwarded by datavibe-backend / consumed by the SPA):

    {
      "kind": "kb_query" | "web_fetch",
      "label": "<short, sanitized, ≤80 chars>",
      "tool_use_id": "<ToolUseBlock.id, used to pair with done event>",
    }

The corresponding ``tool_progress_done`` event carries just
``{"tool_use_id": ..., "ok": bool}`` so the frontend can stop the timer.
"""

from __future__ import annotations

import re
import shlex
from typing import Any
from urllib.parse import urlsplit

from security import sanitize_text

# ---------------------------------------------------------------------------
# Hard cap on label length — protects the wire from accidentally shipping
# multi-KB tool inputs (LLMs sometimes paste long context into ``--question``).
# ---------------------------------------------------------------------------
_LABEL_MAX_CHARS = 80


def _truncate(text: str, limit: int = _LABEL_MAX_CHARS) -> str:
    text = text.strip().replace("\n", " ")
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _extract_kb_question(command: str) -> str | None:
    """Pull ``--question "..."`` out of a knowledge_qa.py invocation.

    The script accepts ``--question`` or ``-q``; LLMs use both forms and
    sometimes wrap the value in heredocs. Use shlex to handle quotes
    correctly. Returns ``None`` if no question can be parsed (in which
    case the caller falls back to a generic label).
    """
    try:
        tokens = shlex.split(command, posix=True)
    except ValueError:
        # Unclosed quotes etc. — degrade gracefully.
        return None
    for i, tok in enumerate(tokens):
        if tok in ("--question", "-q") and i + 1 < len(tokens):
            return tokens[i + 1]
        if tok.startswith("--question="):
            return tok[len("--question="):]
    # Heredoc fallback: ``--question "$(cat <<'EOF' ... EOF)"`` ends up as
    # one token after shell expansion in the model's invocation. The
    # script also supports inline multi-line; capture between leading
    # ``Regarding`` / ``有哪些`` patterns. If none match, give up.
    match = re.search(r'--question\s+"([^"]+)"', command)
    if match:
        return match.group(1)
    return None


def _safe_url_summary(url: str) -> str:
    """Render a URL as ``host/path`` (no query, no fragment, no userinfo)."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "网页"
    host = parts.hostname or "网页"
    path = parts.path or ""
    if path == "/":
        path = ""
    return f"{host}{path}"


def summarize_tool(name: str, tool_input: Any) -> dict[str, str] | None:
    """Return a sanitized progress summary for known long-running tools.

    Returns ``None`` for tools we don't want surfaced (Read, TodoWrite,
    quick Bash commands like ``ls``). The returned dict is the
    ``data`` payload of a ``tool_progress`` event minus ``tool_use_id``
    (the caller fills that in from ``ToolUseBlock.id``).
    """
    if not isinstance(tool_input, dict):
        return None

    # --- KB queries via knowledge_qa.py --------------------------------
    if name == "Bash":
        command = str(tool_input.get("command", ""))
        if "knowledge_qa.py" in command:
            question = _extract_kb_question(command)
            if question:
                label = _truncate(sanitize_text(question))
                return {"kind": "kb_query", "label": f"知识库查询：{label}"}
            # Unknown invocation but still a KB script — generic label.
            return {"kind": "kb_query", "label": "知识库查询"}
        return None

    # --- WebFetch on arbitrary URLs ------------------------------------
    if name == "WebFetch":
        url = str(tool_input.get("url", ""))
        if not url:
            return None
        label = _truncate(sanitize_text(_safe_url_summary(url)))
        return {"kind": "web_fetch", "label": f"网页抓取：{label}"}

    # --- Skill load (fast but useful to surface name) ------------------
    if name == "Skill":
        skill_name = str(tool_input.get("skill", ""))
        if not skill_name:
            return None
        return {"kind": "skill_load", "label": f"加载技能：{skill_name}"}

    return None
