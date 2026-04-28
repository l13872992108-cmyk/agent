"""FastAPI entrypoint for the Agent Skill Platform.

Provides HTTP endpoints to run and manage AI agent skills remotely.
"""

import asyncio
import sys
from contextlib import asynccontextmanager
from pathlib import Path

_src = Path(__file__).resolve().parent.parent
if str(_src) not in sys.path:
    sys.path.insert(0, str(_src))

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

load_dotenv(_src.parent / ".env")

from api.models import (
    SkillRunRequest,
    SkillRunResponse,
    ChatRequest,
    ChatResponse,
    SessionInfo,
)
from api.runner_adapter import (
    run_skill,
    chat,
    close_session,
    get_session,
    list_sessions,
    get_result,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup: regenerate projects/ directory so symlinks are always fresh."""
    from generate_projects import regenerate_all

    try:
        await asyncio.to_thread(regenerate_all, clean=True)
    except Exception as exc:
        # Log but don't block startup — projects may already exist
        print(f"[projects] regeneration warning: {exc}", file=sys.stderr)
    yield


app = FastAPI(
    title="Agent Skill Platform",
    description="AI Agent Skill 服务端运行时平台",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health_check():
    return {"status": "ok"}


async def _run_handler(skill_name: str, project_name: str, req: SkillRunRequest) -> SkillRunResponse:
    """Shared handler for conversation start and task run."""
    try:
        result = await run_skill(
            skill_name=skill_name,
            topic=req.topic,
            project_name=project_name,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

    return SkillRunResponse(
        session_id=result.get("session_id") or "",
        response=result.get("text", ""),
        skill_loaded=result.get("skill_loaded", False),
        done=result.get("done", False),
        duration_ms=result.get("duration_ms"),
        cost_usd=result.get("cost_usd"),
    )


@app.post("/api/v1/projects/{project_name}/conversations/{skill_name}/start", response_model=SkillRunResponse)
async def start_conversation(project_name: str, skill_name: str, req: SkillRunRequest):
    """Start a multi-turn conversation. Use /sessions/{id}/chat to continue."""
    return await _run_handler(skill_name, project_name, req)


@app.post("/api/v1/projects/{project_name}/tasks/{skill_name}/run", response_model=SkillRunResponse)
async def run_task(project_name: str, skill_name: str, req: SkillRunRequest):
    """Run a one-shot task. The skill should complete in a single turn."""
    return await _run_handler(skill_name, project_name, req)


@app.post("/api/v1/sessions/{session_id}/chat", response_model=ChatResponse)
async def chat_endpoint(session_id: str, req: ChatRequest):
    """Continue an existing session with user feedback."""
    try:
        result = await chat(session_id=session_id, feedback=req.feedback)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

    return ChatResponse(
        response=result.get("text", ""),
        done=result.get("done", False),
        duration_ms=result.get("duration_ms"),
        cost_usd=result.get("cost_usd"),
    )


@app.get("/api/v1/sessions/{session_id}/result")
async def get_result_endpoint(session_id: str):
    """Get the persisted result output for a completed session."""
    result = get_result(session_id)
    if result is None:
        raise HTTPException(status_code=404, detail=f"Result not found for session: {session_id}")
    return {"session_id": session_id, "result": result}


@app.get("/api/v1/sessions/{session_id}", response_model=SessionInfo)
async def get_session_endpoint(session_id: str):
    """Get session metadata."""
    meta = get_session(session_id)
    if not meta:
        raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")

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
async def delete_session_endpoint(session_id: str):
    """Close and remove a session."""
    closed = await close_session(session_id)
    if not closed:
        raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")
    return {"message": "Session closed", "session_id": session_id}


@app.get("/api/v1/sessions")
async def list_sessions_endpoint():
    """List all active sessions."""
    return {"sessions": list_sessions()}


if __name__ == "__main__":
    import os
    import uvicorn

    reload = os.getenv("UVICORN_RELOAD", "false").lower() in ("true", "1", "yes")
    uvicorn.run("api.main:app", host="0.0.0.0", port=8000, reload=reload)
