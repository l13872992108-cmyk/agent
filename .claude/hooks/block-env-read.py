#!/usr/bin/env python3
"""PreToolUse hook: forbid reading `.env` files via Read or Bash.

Exit codes:
  0 — allow (not a .env access)
  2 — block; stderr surfaced to Claude
"""
from __future__ import annotations

import json
import re
import shlex
import sys

# `.env` or `.env.<suffix>`. Template variants below are not secrets.
_ENV_BASE = re.compile(r"(?:^|/)\.env(?:\.([A-Za-z0-9_-]+))?$")
_SAFE_SUFFIXES = {"example", "sample", "template", "dist", "tpl"}


def _is_secret_env(path: str) -> bool:
    m = _ENV_BASE.search(path)
    if not m:
        return False
    suffix = m.group(1)
    return not (suffix and suffix.lower() in _SAFE_SUFFIXES)


def _block(reason: str) -> int:
    print(f"[block-env-read] {reason}", file=sys.stderr)
    return 2


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0

    tool = payload.get("tool_name")
    inp = payload.get("tool_input") or {}

    if tool == "Read":
        path = inp.get("file_path") or ""
        if _is_secret_env(path):
            return _block(f"reading {path} is forbidden (.env contains secrets)")
        return 0

    if tool == "Bash":
        cmd = inp.get("command") or ""
        try:
            tokens = shlex.split(cmd, posix=True)
        except ValueError:
            # Unbalanced quotes — fall back to whitespace split so we still catch literals.
            tokens = re.split(r"\s+", cmd)
        for tok in tokens:
            if _is_secret_env(tok):
                return _block(
                    f"Bash command references {tok!r}; reading .env files is forbidden"
                )
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
