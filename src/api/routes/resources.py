"""Resource listing + download (session-scoped)."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from slowapi import Limiter

from .. import sessions, storage
from ._responses import http_error


def register(app: FastAPI, limiter: Limiter) -> None:
    @app.get("/api/v1/sessions/{session_id}/resources")
    @limiter.limit("100/minute")
    async def list_resources(request: Request, session_id: str):
        if sessions.get(session_id) is None and not sessions.get_sdk_session(session_id):
            raise http_error(request.state.request_id, 404, f"Session not found: {session_id}")
        return {
            "session_id": session_id,
            "resources": storage.list_session_resources(session_id),
        }

    @app.get("/api/v1/sessions/{session_id}/resources/{resource_id}")
    @limiter.limit("100/minute")
    async def download_resource(request: Request, session_id: str, resource_id: str):
        entry = storage.get_resource_entry(resource_id)
        if entry is None:
            path = storage.get_resource_path(resource_id)
            if path is None:
                raise http_error(request.state.request_id, 404, f"Resource not found: {resource_id}")
            return FileResponse(
                path=path,
                media_type=storage.media_type(path.name),
                filename=path.name,
            )
        if entry.session_id != session_id:
            raise http_error(
                request.state.request_id, 404,
                f"Resource {resource_id} does not belong to session {session_id}",
            )
        if not entry.path.exists():
            raise http_error(request.state.request_id, 404, f"File missing: {resource_id}")
        return FileResponse(
            path=entry.path,
            media_type=entry.media_type,
            filename=entry.filename,
            content_disposition_type="inline" if entry.media_type == "text/html" else "attachment",
        )
