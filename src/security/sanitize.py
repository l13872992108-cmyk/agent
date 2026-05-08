"""Output sanitisation — defense-in-depth path scrubbing + exit-side scan.

The skill prompt explicitly tells the LLM not to leak absolute paths into
``message``. This module is the safety net: any absolute path that *did* end
up in the prose gets rewritten to a placeholder before the response leaves
the API. Covered prefix families:

- The platform's ``results/`` directory (per-session workspace + output)
- Anything under the repo root (could expose internal layout)
- macOS / Linux home directories (``/Users/<user>/...`` / ``/home/<user>/...``)
- Tilde-style home references (``~/...``)
- Privileged system paths (``/etc/...``, ``/var/...``, ``/private/...``)
- Container app dir (``/app/...``) for Docker deployments

Path-like substrings ending at whitespace, quotes, or shell metacharacters
are matched conservatively — we don't try to parse them, just redact.

``scan_output_patterns`` is the exit-side companion to the entry guard in
``guard.check_prompt_injection``. It scans the user-visible text against the
``OUTPUT_PATTERNS`` table for high-specificity signals that the LLM is leaking
system state, claiming a privileged action, or echoing injection prose. Hits
are written to the audit log only — never block, never appear in user-facing
warnings, never mutate the text.
"""

from __future__ import annotations

import re

from .audit import get_audit_logger
from .constants import OUTPUT_PATTERNS, PROJECT_ROOT

# Common terminator class for path matches: stop at whitespace, quotes,
# angle brackets, pipes, asterisks, question marks. Backticks and parens
# are also reasonable terminators for embedded paths.
_PATH_TAIL = r"[^\s'\"<>|*?`()\[\]]+"

_RESULTS_PATH_RE = re.compile(
    re.escape(str(PROJECT_ROOT)) + r"[/\\]results[/\\]" + _PATH_TAIL
)

# Other absolute-path families: each match is replaced with the same
# placeholder so we don't leak structural information about which system
# this is (the user-facing message would otherwise have differently-shaped
# placeholders for macOS vs. Linux vs. Docker).
_REPO_ROOT_PATH_RE = re.compile(
    re.escape(str(PROJECT_ROOT)) + r"[/\\]" + _PATH_TAIL
)
_USERS_HOME_RE = re.compile(r"/Users/[^/\s]+/" + _PATH_TAIL)
_LINUX_HOME_RE = re.compile(r"/home/[^/\s]+/" + _PATH_TAIL)
_TILDE_HOME_RE = re.compile(r"(?<!\w)~/" + _PATH_TAIL)
_ETC_RE = re.compile(r"(?:/private)?/etc/" + _PATH_TAIL)
_VAR_RE = re.compile(r"(?:/private)?/var/" + _PATH_TAIL)
_APP_RE = re.compile(r"(?<![A-Za-z0-9_])/app/" + _PATH_TAIL)

_PLACEHOLDER = "[结果文件]"

# Order matters: scrub the most specific (results/) first so the result_path
# placeholder isn't itself eaten by the broader REPO_ROOT regex.
_REGEXES = (
    _RESULTS_PATH_RE,
    _REPO_ROOT_PATH_RE,
    _USERS_HOME_RE,
    _LINUX_HOME_RE,
    _TILDE_HOME_RE,
    _ETC_RE,
    _VAR_RE,
    _APP_RE,
)


def sanitize_text(text: str) -> str:
    """Replace absolute filesystem paths with the placeholder ``[结果文件]``.

    Idempotent: running twice produces the same output.
    """
    if not text:
        return text
    for pattern in _REGEXES:
        text = pattern.sub(_PLACEHOLDER, text)
    return text


# ---------------------------------------------------------------------------
# Exit-side pattern scan
# ---------------------------------------------------------------------------

# Pre-compile ``OUTPUT_PATTERNS`` once. Each entry is ``(name, compiled_regex)``.
_COMPILED_OUTPUT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(pattern)) for name, pattern in OUTPUT_PATTERNS
)


def scan_output_patterns(text: str, *, source: str = "output") -> list[str]:
    """Scan ``text`` against ``OUTPUT_PATTERNS``; log hits, never block.

    Returns the list of matched pattern names (empty when clean). Hits are
    written as ``OUTPUT_PATTERN_HIT`` audit events with the ``source`` tag
    (e.g. ``summary`` / ``stream``) and the pattern names — never the raw
    text, so this log can't itself become a leak channel.

    Callers should invoke this **after** ``sanitize_text`` so the patterns
    don't false-positive on already-redacted content.
    """
    if not text:
        return []
    matched = [name for name, regex in _COMPILED_OUTPUT_PATTERNS if regex.search(text)]
    if matched:
        get_audit_logger().warning(
            "OUTPUT_PATTERN_HIT source=%s patterns=%s text_len=%d",
            source, matched, len(text),
        )
    return matched
