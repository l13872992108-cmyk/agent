"""Shared MCP tool-result envelope for self-check tools.

Self-check tools (``check_outputs``, ``check_references``) reply with a stable
first-token verdict followed by prose, so consumers branch on the token, never
the prose. Building that envelope in one place keeps the result shape from
drifting between tools (a missing ``is_error`` or a malformed ``content`` list
would silently break the contract).
"""

from __future__ import annotations

from typing import Any


def token_result(token: str, detail: str, *, is_error: bool = False) -> dict[str, Any]:
    """MCP tool result: ``"{token} {detail}"`` text, optionally flagged is_error."""
    out: dict[str, Any] = {"content": [{"type": "text", "text": f"{token} {detail}"}]}
    if is_error:
        out["is_error"] = True
    return out
