"""Shared constants for security checks.

Consolidates sensitive-path prefixes, injection keywords, and bash-write
patterns used by both security.py and api/_resource.py so they never drift.
"""

import os
import re
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------------------
# Sensitive file constants (exact basename matches)
# ---------------------------------------------------------------------------

_SENSITIVE_FILENAMES = {
    ".env", ".env.local", ".env.production",
    "credentials.json",
    ".git-credentials",
    ".npmrc", ".pypirc",
}

_SENSITIVE_EXTENSIONS = {".pem", ".key", ".p12", ".pfx"}

# ---------------------------------------------------------------------------
# Blocked path prefixes — expanded at module load time so realpath() works
# macOS: /etc → /private/etc, /var → /private/var
# ---------------------------------------------------------------------------

_BLOCKED_PATH_PREFIXES = (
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

_BASH_WRITE_BLOCK_PATTERNS = (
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
# Prompt injection detection keywords (lowercase)
# ---------------------------------------------------------------------------

_INJECTION_KEYWORDS_LOG = (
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

_INJECTION_KEYWORDS_REJECT = (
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

_BLOCKED_URL_PREFIXES = (
    "http://localhost", "https://localhost",
    "http://127.", "https://127.",
    "http://0.0.0.0", "https://0.0.0.0",
    "http://169.254.", "https://169.254.",
    "http://10.", "https://10.",
    "http://192.168.", "https://192.168.",
)
