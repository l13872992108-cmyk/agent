"""Liveness probe."""

from __future__ import annotations

from fastapi import FastAPI


def register(app: FastAPI) -> None:
    @app.get("/health")
    async def health():
        return {"status": "ok"}
