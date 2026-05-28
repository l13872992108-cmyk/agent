"""Bearer token ASGI middleware.

Wraps the entire app at the ASGI layer (outside FastAPI) so REST routes,
the rate-limit handler, the body-size middleware, and any future MCP
mounts all share one auth gate. Token check uses
``secrets.compare_digest`` for constant-time comparison so the latency
of a wrong-token reply doesn't leak the correct token byte-by-byte.

Wire-up is opt-in: ``api.app.create_app`` only installs this when
``API_AUTH_TOKEN`` is set in env. Local development can leave it unset;
production must require it (the compose file warns when missing).

Reference: ``knowledge-engine/src/auth.py``.
"""

from __future__ import annotations

import json
import secrets

from starlette.types import ASGIApp, Receive, Scope, Send

from _logging import get_logger

logger = get_logger(__name__)


# Paths that bypass auth — health checks must answer the load balancer
# even when the token rotation is mid-flight.
_BYPASS_PATHS: frozenset[str] = frozenset({
    "/health", "/healthz", "/api/v1/health",
})


class BearerTokenMiddleware:
    """ASGI middleware that requires ``Authorization: Bearer <token>``."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        if not token:
            raise ValueError("BearerTokenMiddleware requires a non-empty token")
        self.app = app
        self._token = token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Only HTTP carries Authorization headers. WebSocket / lifespan pass
        # through unchanged so the lifespan startup tasks aren't blocked
        # by a missing header.
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        if scope["path"] in _BYPASS_PATHS:
            await self.app(scope, receive, send)
            return

        # ASGI headers are bytes; case is normalised to lowercase per spec.
        headers = dict(scope.get("headers", []))
        auth_header = headers.get(b"authorization", b"").decode("latin-1")

        if not auth_header.lower().startswith("bearer "):
            # Distinguish ``missing`` (no Authorization header at all) from
            # ``bad_scheme`` (header present but not ``Bearer ...``) so an
            # operator can tell "client forgot the header" from "client sent
            # ``Basic ...`` by mistake" without grepping the raw header.
            reason = "missing" if not auth_header else "bad_scheme"
            logger.warning(
                "[auth-reject] reason=%s path=%s", reason, scope["path"],
            )
            await self._send_error(send, 401, "Authorization header missing or invalid")
            return

        # ``compare_digest`` is the standard constant-time string compare;
        # a normal ``==`` would short-circuit on the first mismatching byte
        # and let a remote attacker recover the secret one byte per request.
        token = auth_header[len("bearer "):].strip()
        if not secrets.compare_digest(token, self._token):
            logger.warning(
                "[auth-reject] reason=invalid_token path=%s", scope["path"],
            )
            await self._send_error(send, 401, "Invalid token")
            return

        await self.app(scope, receive, send)

    async def _send_error(self, send: Send, status_code: int, message: str) -> None:
        body = json.dumps({"error": message}).encode()
        await send({
            "type": "http.response.start",
            "status": status_code,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        })
        await send({"type": "http.response.body", "body": body})
