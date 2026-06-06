"""Liveness probe + on-demand LLM reachability subcheck."""

from __future__ import annotations

import os

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse


def register(app: FastAPI) -> None:
    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.get("/health/llm")
    async def health_llm():
        """On-demand LLM upstream reachability check.

        Same detection as ``api.app._probe_llm_endpoint`` but on-demand —
        useful post-deploy to verify ``ANTHROPIC_BASE_URL`` + squid
        whitelist alignment without restarting. Returns 200 + reachable
        status when the endpoint responds with a non-proxy body
        (regardless of HTTP status), 503 + reason when egress is
        intercepted or the host is unreachable.

        Auth: same as ``/health`` (bypasses ``BearerTokenMiddleware``).
        """
        from security import classify_upstream_error

        base_url = (
            os.environ.get("ANTHROPIC_BASE_URL", "").strip()
            or "https://api.anthropic.com"
        )

        try:
            async with httpx.AsyncClient(timeout=10.0) as http:
                resp = await http.post(
                    f"{base_url.rstrip('/')}/v1/messages",
                    headers={"anthropic-version": "2023-06-01"},
                    json={"model": "probe", "max_tokens": 1, "messages": []},
                )
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            return JSONResponse(
                status_code=503,
                content={
                    "status": "unreachable",
                    "base_url": base_url,
                    "error": f"{exc.__class__.__name__}: {exc}",
                },
            )

        if classify_upstream_error(resp.text) is not None:
            return JSONResponse(
                status_code=503,
                content={
                    "status": "egress_blocked",
                    "base_url": base_url,
                    "upstream_http_status": resp.status_code,
                    "hint": "Egress proxy intercepted the call — check deploy/squid.conf",
                },
            )

        return {
            "status": "reachable",
            "base_url": base_url,
            "upstream_http_status": resp.status_code,
        }
