"""Startup production-config sanity check (``_verify_production_config``).

The check is opt-in via ``STRICT_PRODUCTION_CHECK=1``. When set, missing
``API_AUTH_TOKEN`` or empty ``CORS_ALLOWED_ORIGINS`` becomes a startup
crash instead of the existing lenient warning — so a prod deploy with
mis-set env vars dies before binding the listening socket rather than
coming up unauthenticated.
"""

from __future__ import annotations

import pytest

from api.app import _verify_production_config


_VARS = ("STRICT_PRODUCTION_CHECK", "API_AUTH_TOKEN", "CORS_ALLOWED_ORIGINS")


@pytest.fixture(autouse=True)
def clear_env(monkeypatch):
    """Wipe the three vars before every test so prior shell state can't leak
    in — tests that need a value setenv it explicitly."""
    for name in _VARS:
        monkeypatch.delenv(name, raising=False)


def test_strict_check_disabled_by_default():
    """Without ``STRICT_PRODUCTION_CHECK`` set, the function is a no-op
    regardless of missing auth / CORS — preserves dev workflow."""
    _verify_production_config()  # no raise


def test_strict_check_passes_with_full_config(monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION_CHECK", "1")
    monkeypatch.setenv("API_AUTH_TOKEN", "real-token-value")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://app.example.com")
    _verify_production_config()  # no raise


def test_strict_check_rejects_missing_auth_token(monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION_CHECK", "1")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://app.example.com")
    with pytest.raises(RuntimeError, match="API_AUTH_TOKEN"):
        _verify_production_config()


def test_strict_check_rejects_missing_cors(monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION_CHECK", "1")
    monkeypatch.setenv("API_AUTH_TOKEN", "real-token-value")
    with pytest.raises(RuntimeError, match="CORS_ALLOWED_ORIGINS"):
        _verify_production_config()


def test_strict_check_reports_all_problems_at_once(monkeypatch):
    """When both auth and CORS are missing, the error message lists both —
    avoids the "fix one, redeploy, fix the next" loop during deploy setup."""
    monkeypatch.setenv("STRICT_PRODUCTION_CHECK", "1")
    with pytest.raises(RuntimeError) as exc_info:
        _verify_production_config()
    message = str(exc_info.value)
    assert "API_AUTH_TOKEN" in message
    assert "CORS_ALLOWED_ORIGINS" in message


@pytest.mark.parametrize("truthy", ["1", "true", "yes"])
def test_strict_check_accepts_common_truthy_flags(monkeypatch, truthy):
    """Documented accepted values for the env var."""
    monkeypatch.setenv("STRICT_PRODUCTION_CHECK", truthy)
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://app.example.com")
    with pytest.raises(RuntimeError):
        _verify_production_config()


def test_strict_check_blank_token_is_treated_as_missing(monkeypatch):
    """Whitespace-only token doesn't count as set — matches the existing
    ``.strip()`` check in ``BearerTokenMiddleware`` setup."""
    monkeypatch.setenv("STRICT_PRODUCTION_CHECK", "1")
    monkeypatch.setenv("API_AUTH_TOKEN", "   ")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://app.example.com")
    with pytest.raises(RuntimeError, match="API_AUTH_TOKEN"):
        _verify_production_config()
