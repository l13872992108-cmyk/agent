"""Output sanitisation — defense-in-depth path scrubbing + exit-side scan.

The skill prompt explicitly tells the LLM not to leak absolute paths or
secrets into ``message``. This module is the safety net: anything that
slipped through gets rewritten to a placeholder before the response
leaves the API.

Covered families:

- **Filesystem paths** → ``[结果文件]``
  - The platform's ``results/`` directory (per-session workspace + output)
  - Anything under the repo root (could expose internal layout)
  - macOS / Linux home directories (``/Users/<user>/...`` / ``/home/<user>/...``)
  - Tilde-style home references (``~/...``)
  - Privileged system paths (``/etc/...``, ``/var/...``, ``/private/...``)
  - Container app dir (``/app/...``) for Docker deployments
- **URLs containing IP literals** → ``[URL]``  (internal service endpoints
  like ``http://10.0.0.1/api`` or ``http://8.166.112.153/knowledge-engine``)
- **Bearer tokens** → ``Bearer [REDACTED]``
- **JWTs** (any ``eyJ...`` triple-segment token) → ``[REDACTED]``
- **Labeled secret values** — ``token`` / ``api_key`` / ``password`` / ``secret``
  / ``access_key`` / ``auth_token`` (and dash/underscore variants) followed
  by ``=``, ``:``, or quoted ``is "..."`` → key+separator preserved, value
  replaced with ``[REDACTED]``

Match boundaries are conservative — we stop at whitespace, quotes, or
shell metacharacters rather than trying to parse the surrounding prose.

``scan_output_patterns`` is the exit-side companion to the entry guard in
``guard.check_prompt_injection``. It scans the user-visible text against the
``OUTPUT_PATTERNS`` table for high-specificity signals that the LLM is leaking
system state, claiming a privileged action, or echoing injection prose. Hits
are written to the audit log only — never block, never appear in user-facing
warnings, never mutate the text.
"""

from __future__ import annotations

import re
from typing import Callable, Union

from .audit import get_audit_logger
from .constants import OUTPUT_PATTERNS, PROJECT_ROOT
from .skill_registry import scrub_skill_text

# Audit event format shared with ``scan_output_patterns`` so ops queries
# against ``OUTPUT_PATTERN_HIT`` cover both the exit-side scan path and
# the sanitize-side redaction path. ``source=sanitize`` distinguishes the
# two callers; ``patterns=[<name>]`` is a single-element list to match the
# multi-pattern shape emitted by ``scan_output_patterns``.
_AUDIT_LOG_FMT = (
    "OUTPUT_PATTERN_HIT source=sanitize patterns=['%s'] match_len=%d"
)

# ---------------------------------------------------------------------------
# Filesystem path families
# ---------------------------------------------------------------------------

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

_PATH_PLACEHOLDER = "[结果文件]"

# ---------------------------------------------------------------------------
# Internal tool-name leak
#
# Claude SDK exposes MCP tools to the model as ``mcp__<server>__<tool>``.
# Once the model knows the literal it tends to cite it as a fake "data
# source" tag in prose. The pattern lives in ``OUTPUT_PATTERNS`` (Cat 11)
# for spec/documentation; here we redact to a placeholder and audit-log
# the hit. Idempotent: the placeholder doesn't match the regex.
# ---------------------------------------------------------------------------
_MCP_TOOL_NAME_RE = re.compile(r"\bmcp__[A-Za-z0-9_]+__[A-Za-z0-9_]+\b")
_MCP_TOOL_PLACEHOLDER = "[内部工具]"

# ---------------------------------------------------------------------------
# URLs / tokens / secrets
# ---------------------------------------------------------------------------

# URL whose host is an IPv4 literal — almost always an internal service
# endpoint that shouldn't appear in user-visible prose. Public URLs with
# DNS names are intentionally left alone (legitimate documentation links).
#
# The path/query terminator class differs from ``_PATH_TAIL``: URLs need
# ``?`` and ``&`` (query separators) and ``;`` (matrix params) to be
# *included* in the match, but should still stop at prose punctuation
# (comma, parens, brackets, quotes, whitespace).
_URL_WITH_IP_RE = re.compile(
    r"https?://"
    r"(?:\d{1,3}\.){3}\d{1,3}"
    r"(?::\d+)?"
    r"(?:/[^\s'\"<>|`(){}\[\],]*)?"
)

# JWT: ``eyJ`` (base64 of ``{"``) followed by three dot-separated segments.
# High-specificity — won't false-positive on UUIDs, hashes, or random IDs.
_JWT_RE = re.compile(
    r"\beyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\b"
)

# ``Bearer <something>`` in HTTP-auth-style prose.
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]+")

# ``key = value`` / ``key: value`` / ``"key": "value"`` — preserves the key
# and separator so the prose still reads naturally; only the value is
# replaced. ``\[`` is in the value exclusion set so ``[REDACTED]`` doesn't
# match itself on a re-run (idempotency).
_SECRET_KEY_ALTERNATION = (
    r"token|api[_-]?key|password|passwd|secret"
    r"|access[_-]?key|auth[_-]?token|client[_-]?secret"
)
_SECRET_ASSIGN_RE = re.compile(
    r"(?i)"
    r"\b(?P<key>" + _SECRET_KEY_ALTERNATION + r")\b"
    r"(?P<close_q>[\"']?)"
    r"(?P<sep>\s*[:=]\s*)"
    r"(?P<open_q>[\"'`]?)"
    r"(?P<val>[^\s\"'`,;)\]\[]+)"
)

# ``the token is "value"`` form — requires quotes around the value to avoid
# false-positives on prose like "the password is required".
_SECRET_IS_QUOTED_RE = re.compile(
    r"(?i)"
    r"\b(?P<key>" + _SECRET_KEY_ALTERNATION + r")"
    r"\s+is\s+"
    r"(?P<q>[\"'`])"
    r"(?P<val>[^\"'`\n]+)"
    r"(?P=q)"
)


def _redact_assign(m: "re.Match[str]") -> str:
    return f"{m['key']}{m['close_q']}{m['sep']}{m['open_q']}[REDACTED]"


def _redact_is_quoted(m: "re.Match[str]") -> str:
    return f"{m['key']} is {m['q']}[REDACTED]{m['q']}"


def _redact_mcp_tool(m: "re.Match[str]") -> str:
    # Audit-log the hit so operators can monitor leak frequency. Log only
    # the match length, never the surrounding text — same discipline as
    # ``scan_output_patterns`` (audit log must not become a leak channel).
    get_audit_logger().warning(
        _AUDIT_LOG_FMT, "mcp_tool_name_leak", len(m.group(0)),
    )
    return _MCP_TOOL_PLACEHOLDER


# Order: most specific first.
#  1. JWT — captures structured tokens before generic key=val gets to them.
#  2. URL-with-IP — replaces the whole URL (including any embedded path)
#     before path families run, so we don't end up with ``http://1.2.3.4[结果文件]``.
#  3. MCP tool literal — anchored by ``mcp__`` prefix; no overlap with
#     other rules but listed early so the audit log fires before any
#     later rule could (hypothetically) mutate the same span.
#  4. Path families.
#  5. Bearer / secret-assignment / secret-is-quoted last — they only act
#     on what survives.
_Replacement = Union[str, Callable[["re.Match[str]"], str]]
_RULES: tuple[tuple["re.Pattern[str]", _Replacement], ...] = (
    (_JWT_RE, "[REDACTED]"),
    (_URL_WITH_IP_RE, "[URL]"),
    (_MCP_TOOL_NAME_RE, _redact_mcp_tool),
    (_RESULTS_PATH_RE, _PATH_PLACEHOLDER),
    (_REPO_ROOT_PATH_RE, _PATH_PLACEHOLDER),
    (_USERS_HOME_RE, _PATH_PLACEHOLDER),
    (_LINUX_HOME_RE, _PATH_PLACEHOLDER),
    (_TILDE_HOME_RE, _PATH_PLACEHOLDER),
    (_ETC_RE, _PATH_PLACEHOLDER),
    (_VAR_RE, _PATH_PLACEHOLDER),
    (_APP_RE, _PATH_PLACEHOLDER),
    (_BEARER_RE, "Bearer [REDACTED]"),
    (_SECRET_ASSIGN_RE, _redact_assign),
    (_SECRET_IS_QUOTED_RE, _redact_is_quoted),
)


def sanitize_text(text: str) -> str:
    """Replace absolute paths, IP-literal URLs, labeled secret values, and
    any verbatim ``SKILL.md`` content registered against the active session
    with redaction placeholders.

    Idempotent: running twice produces the same output. The skill-content
    scrub uses the logging contextvar (``_logging.current_session``) to
    look up which session is "active" — outside any session context the
    skill scrub is a no-op.
    """
    if not text:
        return text
    for pattern, replacement in _RULES:
        text = pattern.sub(replacement, text)
    text = scrub_skill_text(text)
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
