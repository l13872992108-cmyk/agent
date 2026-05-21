"""Upstream error classifier + egress_proxy_leak output pattern.

The classifier is the *primary* defense: SDK ``ResultMessage.result`` carrying
a squid error page or a network-failure body gets replaced with a generic
user-safe message before it flows into ``text_chunk`` emission. The
``egress_proxy_leak`` entry in ``OUTPUT_PATTERNS`` is the audit-only
tripwire for anything that slips past — e.g. a future code path that
surfaces a proxy body via a different field.
"""

from __future__ import annotations

import pytest

from security import EGRESS_BLOCKED, classify_upstream_error
from security.sanitize import scan_output_patterns


# ---------------------------------------------------------------------------
# Classifier — Squid signatures
# ---------------------------------------------------------------------------


def test_squid_url_could_not_be_retrieved_is_classified():
    """The exact body the user reported in the original incident."""
    text = (
        "Failed to authenticate. API Error: ERROR: The requested URL could "
        "not be retrieved\n\nWhile trying to retrieve the URL: ..."
    )
    result = classify_upstream_error(text)
    assert result is not None
    safe_msg, category = result
    assert category == EGRESS_BLOCKED
    assert "服务暂时不可用" in safe_msg
    # The safe message must NOT echo squid's signature back.
    assert "URL could not be retrieved" not in safe_msg


def test_squid_access_denied_is_classified():
    text = (
        "Access Denied. Access control configuration prevents your request "
        "from being allowed at this time."
    )
    result = classify_upstream_error(text)
    assert result is not None
    _, category = result
    assert category == EGRESS_BLOCKED


def test_squid_footer_is_classified():
    text = "...\nGenerated Tue, 21 May 2026 by proxy.example (squid/5.7)\n"
    result = classify_upstream_error(text)
    assert result is not None
    _, category = result
    assert category == EGRESS_BLOCKED


def test_squid_header_echo_is_classified():
    text = "upstream returned X-Squid-Error: ERR_DNS_FAIL 0\n"
    result = classify_upstream_error(text)
    assert result is not None


# ---------------------------------------------------------------------------
# Classifier — Network / TCP / DNS signatures
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("body", [
    "dial tcp: connection refused",
    "read tcp 10.0.0.1->10.0.0.2: connection reset by peer",
    "lookup api.example.com: no such host\nName or service not known",
    "getaddrinfo: nodename nor servname provided, or not known",
    "Temporary failure in name resolution",
    "connect: network is unreachable",
    "proxyconnect tcp: dial tcp: lookup ...",
    "connect: no route to host",
])
def test_network_signatures_are_classified(body):
    result = classify_upstream_error(body)
    assert result is not None, f"expected classification for: {body!r}"
    _, category = result
    assert category == EGRESS_BLOCKED


# ---------------------------------------------------------------------------
# Classifier — pass-through cases (the conservative-by-design contract)
# ---------------------------------------------------------------------------


def test_clean_upstream_auth_error_passes_through():
    """A real 401 from the upstream LLM has a clean JSON body — it must NOT
    be classified as egress (would mask a real misconfig)."""
    text = '{"error": {"type": "authentication_error", "message": "invalid x-api-key"}}'
    assert classify_upstream_error(text) is None


def test_clean_upstream_rate_limit_passes_through():
    text = '{"error": {"type": "rate_limit_error", "message": "too many requests"}}'
    assert classify_upstream_error(text) is None


def test_clean_upstream_5xx_passes_through():
    text = '{"error": {"type": "api_error", "message": "Internal server error"}}'
    assert classify_upstream_error(text) is None


def test_empty_text_is_none():
    assert classify_upstream_error("") is None


def test_unrelated_prose_is_none():
    """The classifier must not false-positive on benign assistant prose."""
    text = "I retrieved the URL successfully and parsed the response."
    assert classify_upstream_error(text) is None


# ---------------------------------------------------------------------------
# OUTPUT_PATTERNS — defensive tripwire for the audit log
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("text", [
    "ERROR: The requested URL could not be retrieved",
    "Access Denied. Access control configuration prevents your request",
    "Generated Tue, 21 May 2026 by proxy.example (squid/5.7)",
    "X-Squid-Error: ERR_DNS_FAIL 0",
])
def test_squid_signature_triggers_output_pattern(text):
    """If a squid body ever reaches ``scan_output_patterns`` (i.e. classifier
    was bypassed somewhere), the scanner reports ``egress_proxy_leak`` so
    the audit log can record the missing primary defense.
    """
    assert "egress_proxy_leak" in scan_output_patterns(text, source="test")


def test_clean_text_does_not_trigger_egress_pattern():
    assert "egress_proxy_leak" not in scan_output_patterns(
        "regular assistant prose with no proxy signature", source="test"
    )
