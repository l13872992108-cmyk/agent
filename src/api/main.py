"""FastAPI entrypoint for the Agent Skill Platform.

Provides HTTP endpoints to run and manage AI agent skills remotely.
"""

import asyncio
import logging
import os
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

_src = Path(__file__).resolve().parent.parent
if str(_src) not in sys.path:
    sys.path.insert(0, str(_src))

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from starlette.middleware.base import BaseHTTPMiddleware

load_dotenv(_src.parent / ".env")

from config import ProjectNotFoundError
from api.models import (
    ArtifactInfo,
    ChatRequest,
    ChatResponse,
    ResourceInfo,
    RunStartRequest,
    RunStartResponse,
    RunStatusResponse,
    RunContinueRequest,
    RunContinueResponse,
    SessionInfo,
    SessionState,
    SkillRunRequest,
    SkillRunResponse,
)
from api.runner_adapter import run_skill, chat
from api.session import close_session, get_session, list_sessions
from api.runs import (
    start_run,
    continue_run,
    cancel_run,
    get_run_status,
    get_sdk_session_id,
    RunStatus,
)
from api.resource import (
    get_resource_entry,
    get_resource_path,
    list_session_resources,
    _media_type,
)

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(name)-25s %(levelname)-8s %(message)s",
    stream=sys.stdout,
)

app_logger = logging.getLogger("api.main")


# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup: regenerate projects/, run initial cleanup, start background tasks."""
    from generate_projects import regenerate_all, LambdaConfirmator
    from api.results import cleanup_expired_results
    from api.session import cleanup_expired_sessions

    try:
        await asyncio.to_thread(regenerate_all, clean=True, confirmator=LambdaConfirmator(True))
    except Exception as exc:
        print(f"[projects] regeneration warning: {exc}", file=sys.stderr)

    # Run initial cleanup on startup (evict stale results/sessions from previous runs)
    try:
        cleanup_expired_results()
        await cleanup_expired_sessions()
    except Exception as exc:
        print(f"[cleanup] startup cleanup warning: {exc}", file=sys.stderr)

    # Background cleanup task: runs every hour
    cleanup_task = asyncio.create_task(_background_cleanup())

    yield
    cleanup_task.cancel()
    try:
        await cleanup_task
    except asyncio.CancelledError:
        pass
    from api.pool import _close_pool
    await _close_pool()


async def _background_cleanup() -> None:
    """Periodically evict expired results and sessions."""
    from api.results import cleanup_expired_results
    from api.session import cleanup_expired_sessions

    while True:
        await asyncio.sleep(3600)  # 1 hour
        try:
            cleanup_expired_results()
            await cleanup_expired_sessions()
        except Exception as exc:
            app_logger.warning("[cleanup] background cleanup error: %s", exc)


# ---------------------------------------------------------------------------
# Rate limiter
# ---------------------------------------------------------------------------
# Per-IP by default. Set RATE_LIMIT_STORAGE_URL to a Redis URI for distributed
# deployments (e.g. redis://localhost:6379).
_rate_limit_storage = os.getenv("RATE_LIMIT_STORAGE_URL", "")  # e.g. redis://localhost:6379

limiter = Limiter(
    key_func=get_remote_address,
    storage_uri=_rate_limit_storage or None,
    default_limits=["1000/minute"],
)

# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

app = FastAPI(
    title="Agent Skill Platform",
    description="AI Agent Skill 服务端运行时平台",
    version="0.1.0",
    lifespan=lifespan,
)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)


# ---------------------------------------------------------------------------
# Request ID middleware — injects X-Request-ID into every response
# ---------------------------------------------------------------------------

class RequestIDMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        request_id = request.headers.get("x-request-id") or str(uuid.uuid4())
        request.state.request_id = request_id
        response: Response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response

app.add_middleware(RequestIDMiddleware)


# ---------------------------------------------------------------------------
# CORS — origins MUST be explicitly set via CORS_ALLOWED_ORIGINS env var.
# No wildcard. Empty value disables CORS entirely.
# ---------------------------------------------------------------------------

_cors_raw = os.getenv("CORS_ALLOWED_ORIGINS", "").strip()
_cors_origins = [o.strip() for o in _cors_raw.split(",") if o.strip()] if _cors_raw else []

if "*" in _cors_origins:
    raise ValueError("CORS_ALLOWED_ORIGINS must not contain '*' — list specific origins")

if _cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

# ---------------------------------------------------------------------------
# Response compression (gzip, min 1 KB)
# ---------------------------------------------------------------------------

app.add_middleware(GZipMiddleware, minimum_size=1024)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _http_error(status_code: int, detail: str, request_id: str) -> HTTPException:
    app_logger.error("[REQ %s] %d: %s", request_id, status_code, detail)
    return HTTPException(status_code=status_code, detail=detail)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@app.get("/health")
async def health_check():
    """Liveness probe — does not count against rate limits."""
    return {"status": "ok"}


def _build_session_state(state: Optional[dict]) -> SessionState:
    """Coerce a session_state dict (or None) into a SessionState model.

    Pydantic ignores unknown keys by default, so future-additive fields
    in the runner are tolerated here without schema changes.
    """
    if not state:
        return SessionState()
    return SessionState(**state)


def _build_artifacts(artifacts: Optional[list]) -> list[ArtifactInfo]:
    return [ArtifactInfo(**a) for a in (artifacts or []) if isinstance(a, dict) and a.get("type")]


def _build_resources(resources: Optional[list]) -> list[ResourceInfo]:
    return [ResourceInfo(**r) for r in (resources or []) if isinstance(r, dict)]


async def _run_handler(
    request: Request,
    skill_name: str,
    project_name: str,
    req: SkillRunRequest,
) -> SkillRunResponse:
    request_id = request.state.request_id
    app_logger.info("[REQ %s] skill=%s project=%s topic_len=%d", request_id, skill_name, project_name, len(req.topic))
    try:
        result = await run_skill(
            skill_name=skill_name,
            topic=req.topic,
            project_name=project_name,
        )
    except ProjectNotFoundError as e:
        raise _http_error(404, str(e), request_id)
    except ValueError as e:
        raise _http_error(400, str(e), request_id)
    except Exception as e:
        app_logger.exception("[REQ %s] unhandled error", request_id)
        raise _http_error(500, str(e), request_id)

    app_logger.info(
        "[REQ %s] done=%s compliance=%s duration_ms=%s",
        request_id, result.get("done"), result.get("protocol_compliance"), result.get("duration_ms"),
    )
    message = result.get("message", "")
    return SkillRunResponse(
        session_id=result.get("session_id") or "",
        message=message,
        response=message,
        skill_loaded=result.get("skill_loaded", False),
        done=result.get("done", False),
        protocol_compliance=result.get("protocol_compliance", "unstructured"),
        session_state=_build_session_state(result.get("session_state")),
        artifacts=_build_artifacts(result.get("artifacts")),
        resources=_build_resources(result.get("resources")),
        duration_ms=result.get("duration_ms"),
        cost_usd=result.get("cost_usd"),
    )


@app.post("/api/v1/projects/{project_name}/conversations/{skill_name}/start", response_model=SkillRunResponse)
@limiter.limit("20/minute")
async def start_conversation(request: Request, project_name: str, skill_name: str, req: SkillRunRequest):
    """Start a multi-turn conversation. Use /sessions/{id}/chat to continue."""
    return await _run_handler(request, skill_name, project_name, req)


@app.post("/api/v1/projects/{project_name}/tasks/{skill_name}/run", response_model=SkillRunResponse)
@limiter.limit("20/minute")
async def run_task(request: Request, project_name: str, skill_name: str, req: SkillRunRequest):
    """Run a one-shot task. The skill should complete in a single turn."""
    return await _run_handler(request, skill_name, project_name, req)


@app.post("/api/v1/sessions/{session_id}/chat", response_model=ChatResponse)
@limiter.limit("60/minute")
async def chat_endpoint(request: Request, session_id: str, req: ChatRequest):
    """Continue an existing session with user feedback."""
    request_id = request.state.request_id
    app_logger.info("[REQ %s] chat session=%s feedback_len=%d", request_id, session_id, len(req.feedback))
    try:
        result = await chat(session_id=session_id, feedback=req.feedback)
    except ValueError as e:
        raise _http_error(404, str(e), request_id)
    except Exception as e:
        app_logger.exception("[REQ %s] unhandled error", request_id)
        raise _http_error(500, str(e), request_id)

    app_logger.info("[REQ %s] done=%s duration_ms=%s", request_id, result.get("done"), result.get("duration_ms"))
    message = result.get("message", "")
    return ChatResponse(
        session_id=session_id,
        message=message,
        response=message,
        done=result.get("done", False),
        protocol_compliance=result.get("protocol_compliance", "unstructured"),
        session_state=_build_session_state(result.get("session_state")),
        artifacts=_build_artifacts(result.get("artifacts")),
        resources=_build_resources(result.get("resources")),
        duration_ms=result.get("duration_ms"),
        cost_usd=result.get("cost_usd"),
    )


def _resources_payload(session_id: str) -> dict:
    return {
        "session_id": session_id,
        "resources": list_session_resources(session_id),
    }


def _run_resources_payload(run_id: str) -> Optional[dict]:
    sdk_session_id = get_sdk_session_id(run_id)
    if not sdk_session_id:
        return None
    return _resources_payload(sdk_session_id)


@app.get("/api/v1/sessions/{session_id}/resources")
@limiter.limit("100/minute")
async def list_resources_endpoint(request: Request, session_id: str):
    """List all downloadable resources for a session."""
    return _resources_payload(session_id)


@app.get("/api/v1/sessions/{session_id}/result")
@limiter.limit("100/minute")
async def get_result_endpoint(request: Request, session_id: str):
    """Alias for /resources — list session resources."""
    return _resources_payload(session_id)


@app.get("/api/v1/runs/{run_id}/resources")
@limiter.limit("100/minute")
async def get_run_resources_endpoint(request: Request, run_id: str):
    """Resolve a run_id to its SDK session and list downloadable resources."""
    request_id = request.state.request_id
    payload = _run_resources_payload(run_id)
    if not payload:
        raise _http_error(404, f"Run not found: {run_id}", request_id)
    return payload


@app.get("/api/v1/resources/{resource_id}")
@limiter.limit("100/minute")
async def download_resource(request: Request, resource_id: str):
    """Download a registered resource by its opaque ID."""
    request_id = request.state.request_id
    entry = get_resource_entry(resource_id)
    if entry is not None and entry.path.exists():
        return FileResponse(
            path=entry.path,
            media_type=entry.media_type,
            filename=entry.filename,
            content_disposition_type="inline" if entry.media_type == "text/html" else "attachment",
        )
    # Fallback paths (post-restart, path-style, reverse-lookup)
    path = get_resource_path(resource_id)
    if not path or not path.exists():
        raise _http_error(404, f"Resource not found: {resource_id}", request_id)
    mt = _media_type(path.name)
    return FileResponse(
        path=path,
        media_type=mt,
        filename=path.name,
        content_disposition_type="inline" if mt == "text/html" else "attachment",
    )


@app.get("/api/v1/sessions/{session_id}", response_model=SessionInfo)
@limiter.limit("100/minute")
async def get_session_endpoint(request: Request, session_id: str):
    """Get session metadata."""
    request_id = request.state.request_id
    meta = get_session(session_id)
    if not meta:
        raise _http_error(404, f"Session not found: {session_id}", request_id)
    return SessionInfo(
        session_id=session_id,
        skill_name=meta["skill_name"],
        project_name=meta.get("project_name"),
        model=meta.get("model"),
        created_at=meta["created_at"],
        last_active_at=meta["last_active_at"],
        status=meta.get("status", "active"),
    )


@app.delete("/api/v1/sessions/{session_id}")
@limiter.limit("100/minute")
async def delete_session_endpoint(request: Request, session_id: str):
    """Close and remove a session."""
    request_id = request.state.request_id
    closed = await close_session(session_id)
    if not closed:
        raise _http_error(404, f"Session not found: {session_id}", request_id)
    app_logger.info("[REQ %s] session closed: %s", request_id, session_id)
    return {"message": "Session closed", "session_id": session_id}


@app.get("/api/v1/sessions")
@limiter.limit("100/minute")
async def list_sessions_endpoint(request: Request):
    """List all active sessions."""
    return {"sessions": list_sessions()}


# ---------------------------------------------------------------------------
# Runs API (async, stateless — caller manages conversation context)
# ---------------------------------------------------------------------------

@app.post("/api/v1/runs/{skill_name}/execute", response_model=RunStartResponse, status_code=202)
@limiter.limit("20/minute")
async def run_execute(request: Request, skill_name: str, req: RunStartRequest):
    """Start a skill run in the background. Returns immediately with run_id."""
    request_id = request.state.request_id
    app_logger.info("[REQ %s] run_execute skill=%s project=%s", request_id, skill_name, req.project_name)
    try:
        result = await start_run(skill_name=skill_name, topic=req.topic, project_name=req.project_name)
    except Exception as e:
        app_logger.exception("[REQ %s] unhandled error", request_id)
        raise _http_error(500, str(e), request_id)
    return RunStartResponse(run_id=result["run_id"], status=result["status"])


@app.get("/api/v1/runs/{run_id}", response_model=RunStatusResponse)
@limiter.limit("300/minute")
async def get_run(request: Request, run_id: str):
    """Poll the status/result of a run."""
    status = await get_run_status(run_id)
    if not status:
        raise _http_error(404, f"Run not found: {run_id}", request.state.request_id)
    return RunStatusResponse(run_id=run_id, **status)


@app.post("/api/v1/runs/{run_id}/continue", response_model=RunContinueResponse, status_code=202)
@limiter.limit("60/minute")
async def run_continue(request: Request, run_id: str, req: RunContinueRequest):
    """Continue an existing run with user feedback."""
    request_id = request.state.request_id
    app_logger.info("[REQ %s] run_continue run_id=%s feedback_len=%d", request_id, run_id, len(req.feedback))
    sdk_session = get_sdk_session_id(run_id)
    if not sdk_session:
        raise _http_error(404, f"Run not found: {run_id}", request_id)
    try:
        result = await continue_run(run_id=run_id, feedback=req.feedback)
    except ValueError as e:
        raise _http_error(404, str(e), request_id)
    except Exception as e:
        app_logger.exception("[REQ %s] unhandled error", request_id)
        raise _http_error(500, str(e), request_id)
    return RunContinueResponse(run_id=run_id, status=result["status"])


@app.delete("/api/v1/runs/{run_id}")
@limiter.limit("100/minute")
async def delete_run(request: Request, run_id: str):
    """Cancel a running or queued run."""
    request_id = request.state.request_id
    cancelled = await cancel_run(run_id)
    if not cancelled:
        raise _http_error(404, f"Run not found: {run_id}", request_id)
    app_logger.info("[REQ %s] run cancelled: %s", request_id, run_id)
    return {"message": "Run cancelled", "run_id": run_id}


if __name__ == "__main__":
    import uvicorn
    reload = os.getenv("UVICORN_RELOAD", "false").lower() in ("true", "1", "yes")
    uvicorn.run("api.main:app", host="0.0.0.0", port=8000, reload=reload)
