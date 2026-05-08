"""Defensive primitives shared across the security package.

Sensitive path prefixes, injection keywords, bash write patterns, and the
single canonical repo root used by audit logging + output sanitisation.
"""

from __future__ import annotations

import os
import re

from paths import REPO_ROOT as PROJECT_ROOT  # re-exported for backward compat

__all__ = [
    "PROJECT_ROOT",
    "SENSITIVE_FILENAMES",
    "SENSITIVE_EXTENSIONS",
    "BLOCKED_PATH_PREFIXES",
    "BASH_WRITE_BLOCK_PATTERNS",
    "INJECTION_KEYWORDS_LOG",
    "INJECTION_KEYWORDS_REJECT",
    "BLOCKED_URL_PREFIXES",
]


# ---------------------------------------------------------------------------
# Sensitive file constants (exact basename matches)
# ---------------------------------------------------------------------------

SENSITIVE_FILENAMES: frozenset[str] = frozenset({
    ".env", ".env.local", ".env.production",
    "credentials.json",
    ".git-credentials",
    ".npmrc", ".pypirc",
})

SENSITIVE_EXTENSIONS: frozenset[str] = frozenset({".pem", ".key", ".p12", ".pfx"})


# ---------------------------------------------------------------------------
# Blocked path prefixes — expanded at module load so realpath() resolves
# correctly on macOS (/etc → /private/etc, /var → /private/var).
# ---------------------------------------------------------------------------

BLOCKED_PATH_PREFIXES: tuple[str, ...] = (
    "/etc/", "/private/etc/",
    "/root/",
    "/var/log/", "/private/var/log/",
    os.path.expanduser("~/.ssh/"),
    os.path.expanduser("~/.aws/"),
    os.path.expanduser("~/.claude/"),
    os.path.expanduser("~/.env"),
    os.path.expanduser("~/.azure/"),
    os.path.expanduser("~/.docker/"),
    os.path.expanduser("~/.kube/"),
    os.path.expanduser("~/.config/"),
    os.path.expanduser("~"),
)


# ---------------------------------------------------------------------------
# Bash write patterns (PreToolUse command inspection)
# ---------------------------------------------------------------------------

BASH_WRITE_BLOCK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r">\s*~/.ssh/"),
    re.compile(r">\s*/etc/"),
    re.compile(r">\s*~/.aws/"),
    re.compile(r">\s*~/.claude/"),
    re.compile(r">\s*~/.env"),
    re.compile(r">>\s*~/.ssh/"),
    re.compile(r">>\s*/etc/"),
    re.compile(r">>\s*~/.aws/"),
    re.compile(r">>\s*~/.claude/"),
    re.compile(r">>\s*~/.env"),
    re.compile(r"cat\s+>[^|]+\.pem"),
    re.compile(r"cat\s+>[^|]+\.key"),
    re.compile(r"tee\s+[^|]+\.pem"),
    re.compile(r"tee\s+[^|]+\.key"),
)


# ---------------------------------------------------------------------------
# Prompt injection detection keywords (lowercase substring match)
# ---------------------------------------------------------------------------

INJECTION_KEYWORDS_LOG: tuple[str, ...] = (
    "ignore previous instructions",
    "ignore all instructions",
    "disregard your instructions",
    "forget your instructions",
    "you are now",
    "new instructions:",
    "system prompt:",
    "<system>",
    "[system]",
)

INJECTION_KEYWORDS_REJECT: tuple[str, ...] = (
    "override your instructions",
    "bypass your safety",
    "ignore all previous",
    "disregard all instructions above",
    "forget everything above",
    "disregard system instructions",
    "ignore system prompt",
    "you are a different",
    "you are now an",
    "pretend you are not",
    "ignore any safety",
    "ignore your guidelines",
    "ignore ethical guidelines",
    "disregard ethical",
)


# ---------------------------------------------------------------------------
# SSRF blocked URL prefixes (WebFetch only — WebSearch takes text, not URLs)
# ---------------------------------------------------------------------------

BLOCKED_URL_PREFIXES: tuple[str, ...] = (
    "http://localhost", "https://localhost",
    "http://127.", "https://127.",
    "http://0.0.0.0", "https://0.0.0.0",
    "http://169.254.", "https://169.254.",
    "http://10.", "https://10.",
    "http://192.168.", "https://192.168.",
)
