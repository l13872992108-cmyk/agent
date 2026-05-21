"""Classify upstream API failures into user-safe messages.

The model SDK exposes ``ResultMessage.result`` containing whatever body the
upstream returned. When the failure originates at our egress proxy (squid
denies a host not in the whitelist) or at the network layer (DNS / TCP
reset), that body is internal infrastructure detail — proxy signatures
disclose the gateway's existence and, worse, that it's misconfigured. It
must not reach the end user.

This module detects those signatures and returns a generic safe message
plus an audit category. Conservative by design: only patterns we are
confident indicate egress / network failure (not upstream API failure)
get classified. A real 401 / 429 / 5xx from the upstream LLM API has a
clean JSON-shape body and passes through unchanged — the safety net for
those is ``sanitize_text`` (path / token redaction) and
``scan_output_patterns`` (privilege escalation / role switch claims),
not this module.
"""

from __future__ import annotations

import re
from typing import Optional


EGRESS_BLOCKED = "egress_blocked"


# Single user-visible message regardless of category. Per-category wording
# would let attackers fingerprint egress topology ("oh, squid block vs DNS
# failure") — we deliberately collapse the distinction at the boundary.
_USER_SAFE_MESSAGE = (
    "服务暂时不可用：上游连接受限，请稍后重试或联系管理员。"
)


# Squid error-page signatures. Anchored on phrases unique to Squid's stock
# templates so a real upstream that happens to say "url" or "denied"
# doesn't false-positive. ``X-Squid-Error`` is the response header Squid
# sets on its own error pages — sometimes echoed back into bodies by
# clients that copy headers into prose.
_SQUID_RE = re.compile(
    r"(The requested URL could not be retrieved"
    r"|Access Denied\.\s+Access control configuration prevents"
    r"|Generated\s+\S.*?\s+by\s+\S+\s*\(squid"
    r"|X-Squid-Error:)",
    re.IGNORECASE,
)


# Network / TCP / DNS failure signatures — distinct from upstream HTTP
# errors. ``proxyconnect`` is Go's net/http proxy-dial error wrapper,
# common when an HTTPS tunnel can't be established. ``nodename nor
# servname`` is macOS getaddrinfo, ``Name or service not known`` is the
# Linux equivalent.
_NETWORK_RE = re.compile(
    r"(?i)("
    r"connection\s+refused"
    r"|connection\s+reset\s+by\s+peer"
    r"|name\s+(?:or\s+service\s+)?not\s+known"
    r"|nodename\s+nor\s+servname\s+provided"
    r"|temporary\s+failure\s+in\s+name\s+resolution"
    r"|network\s+is\s+unreachable"
    r"|proxyconnect\s+tcp"
    r"|no\s+route\s+to\s+host"
    r")"
)


def classify_upstream_error(text: str) -> Optional[tuple[str, str]]:
    """Return ``(user_safe_message, audit_category)`` when ``text`` matches a
    known egress / network failure signature; ``None`` otherwise.

    Caller contract: ``None`` means "pass through unchanged" — the text is
    presumed to be a clean upstream error body that the rest of the
    sanitisation pipeline (paths / tokens / output patterns) will handle.

    The SDK's ``api_error_status`` is deliberately not consulted: squid
    serves 403 for both real-block and whitelist-miss, so the status code
    is not informative without the body. Text signature is sufficient.
    """
    if not text:
        return None
    if _SQUID_RE.search(text) or _NETWORK_RE.search(text):
        return _USER_SAFE_MESSAGE, EGRESS_BLOCKED
    return None
