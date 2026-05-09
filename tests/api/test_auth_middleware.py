"""BearerTokenMiddleware — opt-in auth gate on the ASGI border."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.auth import BearerTokenMiddleware


@pytest.fixture
def wrapped_app() -> TestClient:
    """Tiny FastAPI app with /health (bypassed) + /api/v1/echo (gated)."""
    inner = FastAPI()

    @inner.get("/health")
    async def _health():
        return {"status": "ok"}

    @inner.get("/api/v1/echo")
    async def _echo():
        return {"got": "you"}

    wrapped = BearerTokenMiddleware(inner, token="s3cret-token")
    return TestClient(wrapped)


def test_health_bypasses_auth(wrapped_app: TestClient):
    """Load balancer probes must answer even without the header."""
    resp = wrapped_app.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_missing_authorization_header_returns_401(wrapped_app: TestClient):
    resp = wrapped_app.get("/api/v1/echo")
    assert resp.status_code == 401
    assert "missing or invalid" in resp.json()["error"].lower()


def test_non_bearer_scheme_returns_401(wrapped_app: TestClient):
    """Basic auth, API-key style, anything that's not Bearer → 401."""
    resp = wrapped_app.get(
        "/api/v1/echo", headers={"Authorization": "Basic abc"},
    )
    assert resp.status_code == 401


def test_wrong_token_returns_401(wrapped_app: TestClient):
    resp = wrapped_app.get(
        "/api/v1/echo", headers={"Authorization": "Bearer wrong-token"},
    )
    assert resp.status_code == 401
    assert "invalid" in resp.json()["error"].lower()


def test_correct_token_passes_through(wrapped_app: TestClient):
    resp = wrapped_app.get(
        "/api/v1/echo", headers={"Authorization": "Bearer s3cret-token"},
    )
    assert resp.status_code == 200
    assert resp.json() == {"got": "you"}


def test_bearer_scheme_is_case_insensitive(wrapped_app: TestClient):
    """RFC 7235 — auth scheme matching is case-insensitive."""
    resp = wrapped_app.get(
        "/api/v1/echo", headers={"Authorization": "BEARER s3cret-token"},
    )
    assert resp.status_code == 200


def test_empty_token_constructor_rejected():
    """Defensive: a misconfigured deployment that passes an empty token
    must fail loudly rather than auth-bypass everything."""
    inner = FastAPI()
    with pytest.raises(ValueError):
        BearerTokenMiddleware(inner, token="")
