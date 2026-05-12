"""Shared helpers: HTTP errors + dict→Pydantic response builders."""

from __future__ import annotations

from typing import Optional

from fastapi import HTTPException

from _logging import get_logger
from ..models import (
    ArtifactInfo,
    ChatResponse,
    ResourceInfo,
    SessionState,
    SkillRunResponse,
)

log = get_logger("api.routes")


def http_error(request_id: str, status_code: int, detail: str) -> HTTPException:
    # 4xx is a client-side condition (bad request, not found, conflict,
    # auth failure) — emitting at ERROR level treats them as server
    # incidents and floods the audit log with expected noise (sidecar
    # 404 between turns, /chat 409 on concurrent sends, etc.). 5xx is
    # the only band where the server itself is at fault.
    if status_code >= 500:
        log.error("[REQ %s] %d: %s", request_id, status_code, detail)
    else:
        log.warning("[REQ %s] %d: %s", request_id, status_code, detail)
    return HTTPException(status_code=status_code, detail=detail)


def build_resources(items: Optional[list]) -> list[ResourceInfo]:
    return [ResourceInfo(**r) for r in (items or []) if isinstance(r, dict)]


def build_artifacts(items: Optional[list]) -> list[ArtifactInfo]:
    return [
        ArtifactInfo(**a)
        for a in (items or [])
        if isinstance(a, dict) and a.get("type")
    ]


def build_session_state(state: Optional[dict]) -> SessionState:
    return SessionState() if not state else SessionState(**state)


def to_skill_response(result: dict) -> SkillRunResponse:
    return SkillRunResponse(
        session_id=result.get("session_id", ""),
        message=result.get("message", ""),
        skill_loaded=bool(result.get("skill_loaded")),
        done=bool(result.get("done")),
        session_state=build_session_state(result.get("session_state")),
        artifacts=build_artifacts(result.get("artifacts")),
        resources=build_resources(result.get("resources")),
        warnings=list(result.get("warnings") or []),
        duration_ms=result.get("duration_ms"),
        total_tokens=result.get("total_tokens"),
    )


def to_chat_response(result: dict) -> ChatResponse:
    return ChatResponse(
        session_id=result.get("session_id", ""),
        message=result.get("message", ""),
        done=bool(result.get("done")),
        session_state=build_session_state(result.get("session_state")),
        artifacts=build_artifacts(result.get("artifacts")),
        resources=build_resources(result.get("resources")),
        warnings=list(result.get("warnings") or []),
        duration_ms=result.get("duration_ms"),
        total_tokens=result.get("total_tokens"),
    )
