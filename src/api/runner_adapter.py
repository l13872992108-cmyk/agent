"""Runner adapter for API — wraps ClaudeSDKClient for server-side execution.

Reuses the same ClaudeAgentOptions and security hooks as the CLI runner,
but collects output as structured data instead of printing to terminal.
"""

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from claude_agent_sdk import (
    ClaudeSDKClient,
    AssistantMessage,
    ResultMessage,
    TextBlock,
    ToolUseBlock,
)

from config import build_agent_options
from constants import SKILL_DONE_MARKER

# ---------------------------------------------------------------------------
# In-memory session store (MVP — replace with persistent storage later)
# ---------------------------------------------------------------------------
_sessions: dict[str, dict] = {}
_sessions_lock = asyncio.Lock()

RESULTS_DIR = Path("results")


def _ensure_results_dir() -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)


def _result_path(session_id: str) -> Path:
    return RESULTS_DIR / session_id / "output.md"


def save_result(session_id: str, text: str) -> None:
    """Persist final output to results/{session_id}/output.md."""
    _ensure_results_dir()
    result_file = _result_path(session_id)
    result_file.parent.mkdir(parents=True, exist_ok=True)
    result_file.write_text(text, encoding="utf-8")


def get_result(session_id: str) -> str | None:
    """Read persisted result for the given session."""
    result_file = _result_path(session_id)
    if not result_file.exists():
        return None
    return result_file.read_text(encoding="utf-8")


async def _collect_response(client: ClaudeSDKClient) -> dict:
    """Stream response from client and collect into structured output."""
    chunks: list[str] = []
    skill_loaded = False
    done = False
    session_id: Optional[str] = None
    duration_ms: Optional[int] = None
    cost_usd: Optional[float] = None

    async for msg in client.receive_response():
        if isinstance(msg, AssistantMessage):
            for block in msg.content:
                if isinstance(block, TextBlock):
                    text = block.text.replace(SKILL_DONE_MARKER, "").rstrip()
                    if text:
                        chunks.append(text)
                    if SKILL_DONE_MARKER in block.text:
                        done = True
                elif isinstance(block, ToolUseBlock):
                    if block.name == "Skill":
                        skill_loaded = True
        elif isinstance(msg, ResultMessage):
            result = msg.result.replace(SKILL_DONE_MARKER, "").rstrip()
            if result:
                chunks.append(result)
            if SKILL_DONE_MARKER in msg.result:
                done = True
            session_id = msg.session_id
            duration_ms = msg.duration_ms
            cost_usd = msg.total_cost_usd

    return {
        "text": "\n".join(chunks),
        "session_id": session_id,
        "skill_loaded": skill_loaded,
        "done": done,
        "duration_ms": duration_ms,
        "cost_usd": cost_usd,
    }


async def run_skill(
    skill_name: str,
    topic: str,
    project_name: str,
) -> dict:
    """Start a new skill session. Returns structured response with session_id."""
    options = build_agent_options(project_name=project_name)

    async with ClaudeSDKClient(options=options) as client:
        await client.query(f"Use the {skill_name} skill to: {topic}")
        result = await _collect_response(client)

    session_id = result.get("session_id")
    if session_id:
        now = datetime.now(timezone.utc)
        async with _sessions_lock:
            _sessions[session_id] = {
                "skill_name": skill_name,
                "project_name": project_name,
                "model": options.model,
                "created_at": now,
                "last_active_at": now,
                "status": "active",
            }
        if result.get("done"):
            save_result(session_id, result.get("text", ""))
            async with _sessions_lock:
                if session_id in _sessions:
                    _sessions[session_id]["status"] = "completed"

    return result


async def chat(session_id: str, feedback: str) -> dict:
    """Continue an existing session with user feedback."""
    async with _sessions_lock:
        if session_id not in _sessions:
            raise ValueError(f"Session not found: {session_id}")
        session = _sessions[session_id]

    options = build_agent_options(
        project_name=session.get("project_name"),
        model=session.get("model"),
        resume=session_id,
    )

    async with ClaudeSDKClient(options=options) as client:
        await client.query(feedback)
        result = await _collect_response(client)

    async with _sessions_lock:
        if session_id in _sessions:
            _sessions[session_id]["last_active_at"] = datetime.now(timezone.utc)
            if result.get("done"):
                _sessions[session_id]["status"] = "completed"
                save_result(session_id, result.get("text", ""))

    return result


async def close_session(session_id: str) -> bool:
    """Close a session and remove it from memory."""
    async with _sessions_lock:
        if session_id not in _sessions:
            return False
        _sessions[session_id]["status"] = "closed"
        del _sessions[session_id]
        return True


def get_session(session_id: str) -> Optional[dict]:
    """Get session metadata."""
    return _sessions.get(session_id)


def list_sessions() -> list[dict]:
    """List all active sessions."""
    return [
        {
            "session_id": sid,
            **meta,
            "created_at": meta["created_at"].isoformat(),
            "last_active_at": meta["last_active_at"].isoformat(),
        }
        for sid, meta in _sessions.items()
    ]
