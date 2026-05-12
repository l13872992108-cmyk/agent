"""Skill execution: synchronous /start /run + async /execute."""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from slowapi import Limiter

from config import ProjectNotFoundError
from security import PromptInjectionError

from .. import runner, sessions
from ..models import (
    AsyncStartRequest,
    AsyncStartResponse,
    SkillRunRequest,
    SkillRunResponse,
)
from ._responses import http_error, to_skill_response

from _logging import get_logger
log = get_logger("api.routes.skills")


async def _execute_sync(request: Request, project: str, skill: str, req: SkillRunRequest) -> SkillRunResponse:
    from _logging import set_session
    request_id = request.state.request_id
    session_id = sessions.new_session_id()
    set_session(session_id)
    log.info("sync project=%s skill=%s topic_len=%d", project, skill, len(req.topic))
    try:
        result = await runner.run_skill(
            session_id=session_id,
            skill_name=skill,
            topic=req.topic,
            project_name=project,
        )
    except ProjectNotFoundError as exc:
        raise http_error(request_id, 404, str(exc)) from exc
    except (PromptInjectionError, ValueError) as exc:
        raise http_error(request_id, 400, str(exc)) from exc
    except Exception as exc:
        log.exception("[unhandled-exception] sync skill run")
        raise http_error(request_id, 500, str(exc)) from exc
    return to_skill_response(result)


async def _execute_async(request: Request, project: str, skill: str, req: AsyncStartRequest) -> AsyncStartResponse:
    log.info("async-execute project=%s skill=%s", project, skill)
    session_id = await runner.start_async(
        skill_name=skill,
        topic=req.topic,
        project_name=project,
    )
    return AsyncStartResponse(session_id=session_id, status=sessions.AsyncStatus.QUEUED.value)


def register(app: FastAPI, limiter: Limiter) -> None:
    @app.post("/api/v1/projects/{project}/conversations/{skill}/start", response_model=SkillRunResponse)
    @limiter.limit("20/minute")
    async def start_conversation(request: Request, project: str, skill: str, req: SkillRunRequest):
        return await _execute_sync(request, project, skill, req)

    @app.post("/api/v1/projects/{project}/tasks/{skill}/run", response_model=SkillRunResponse)
    @limiter.limit("20/minute")
    async def run_task(request: Request, project: str, skill: str, req: SkillRunRequest):
        return await _execute_sync(request, project, skill, req)

    @app.post(
        "/api/v1/projects/{project}/conversations/{skill}/execute",
        response_model=AsyncStartResponse,
        status_code=202,
    )
    @limiter.limit("20/minute")
    async def execute_conversation(request: Request, project: str, skill: str, req: AsyncStartRequest):
        return await _execute_async(request, project, skill, req)

    @app.post(
        "/api/v1/projects/{project}/tasks/{skill}/execute",
        response_model=AsyncStartResponse,
        status_code=202,
    )
    @limiter.limit("20/minute")
    async def execute_task(request: Request, project: str, skill: str, req: AsyncStartRequest):
        return await _execute_async(request, project, skill, req)
