"""Session lifecycle: chat, continue, status, list, delete."""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from slowapi import Limiter

from security import PromptInjectionError

from .. import runner, sessions as sessions_mod
from ..models import (
    AsyncContinueRequest,
    AsyncContinueResponse,
    AsyncStatusResponse,
    ChatRequest,
    ChatResponse,
)
from ._responses import http_error, to_chat_response

from _logging import get_logger, set_session
log = get_logger("api.routes.sessions")


def register(app: FastAPI, limiter: Limiter) -> None:
    @app.post("/api/v1/sessions/{session_id}/chat", response_model=ChatResponse)
    @limiter.limit("60/minute")
    async def chat_endpoint(request: Request, session_id: str, req: ChatRequest):
        request_id = request.state.request_id
        set_session(session_id)
        log.info("chat feedback_len=%d", len(req.feedback))
        try:
            result = await runner.chat(session_id=session_id, feedback=req.feedback)
        except ValueError as exc:
            raise http_error(request_id, 404, str(exc)) from exc
        except PromptInjectionError as exc:
            raise http_error(request_id, 400, str(exc)) from exc
        except Exception as exc:
            log.exception("[REQ %s] unhandled", request_id)
            raise http_error(request_id, 500, str(exc)) from exc
        return to_chat_response(result)

    @app.post(
        "/api/v1/sessions/{session_id}/continue",
        response_model=AsyncContinueResponse,
        status_code=202,
    )
    @limiter.limit("60/minute")
    async def continue_async_endpoint(request: Request, session_id: str, req: AsyncContinueRequest):
        request_id = request.state.request_id
        set_session(session_id)
        log.info("async-continue")
        try:
            await runner.continue_async(session_id=session_id, feedback=req.feedback)
        except ValueError as exc:
            raise http_error(request_id, 404, str(exc)) from exc
        return AsyncContinueResponse(
            session_id=session_id, status=sessions_mod.AsyncStatus.QUEUED.value,
        )

    @app.get("/api/v1/sessions/{session_id}", response_model=AsyncStatusResponse)
    @limiter.limit("300/minute")
    async def session_status(request: Request, session_id: str):
        set_session(session_id)
        meta = sessions_mod.get(session_id)
        if meta is None:
            raise http_error(request.state.request_id, 404, f"Session not found: {session_id}")
        async_status = sessions_mod.get_async_status(session_id) or {}
        return AsyncStatusResponse(
            session_id=session_id,
            skill_name=meta.get("skill_name"),
            project_name=meta.get("project_name"),
            created_at=meta.get("created_at"),
            last_active_at=meta.get("last_active_at"),
            status=meta.get("status", "active"),
            async_status=async_status.get("status"),
            async_result=async_status.get("result"),
            async_error=async_status.get("error"),
        )

    @app.delete("/api/v1/sessions/{session_id}")
    @limiter.limit("100/minute")
    async def delete_session(request: Request, session_id: str):
        set_session(session_id)
        cancelled = await sessions_mod.cancel(session_id)
        closed = await sessions_mod.close(session_id)
        if not (cancelled or closed):
            raise http_error(request.state.request_id, 404, f"Session not found: {session_id}")
        log.info("session deleted")
        return {"message": "Session deleted", "session_id": session_id}

    @app.get("/api/v1/sessions")
    @limiter.limit("100/minute")
    async def list_sessions_endpoint(request: Request):
        return {"sessions": sessions_mod.list_all()}
