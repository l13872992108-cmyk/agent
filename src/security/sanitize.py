"""Output sanitisation — defense-in-depth path scrubbing.

Even when a skill writes a ``results/`` absolute path directly into its prose,
this regex strips it before the message reaches the client.
"""

from __future__ import annotations

import re

from .constants import PROJECT_ROOT

_RESULTS_PATH_RE: re.Pattern[str] = re.compile(
    re.escape(str(PROJECT_ROOT)) + r"[/\\]results[/\\][^\s'\"<>|*?]+"
)


def sanitize_text(text: str) -> str:
    """Replace all results/ absolute paths with the placeholder ``[结果文件]``."""
    if not text:
        return text
    return _RESULTS_PATH_RE.sub("[结果文件]", text)
