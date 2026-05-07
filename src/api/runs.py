"""Run management for the Agent Skill Platform.

Maps run_id → SDK session_id internally, manages background asyncio tasks,
and provides async status polling.

This module is stateless from the perspective of the caller — it does not
store conversation history or workflow context (that is the caller's concern).
"""

import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Optional

from . import runner_adapter
from . import results as results_mod

logger = logging.getLogger(__name__)


class RunStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    ERROR = "error"
    CANCELLED = "cancelled"


# ---------------------------------------------------------------------------
# run_id → SDK session_id mapping (persisted to disk so uvicorn --reload
# does not orphan in-flight sessions; in-memory state suffices for the
# task registry below — restart canceling running tasks is acceptable).
# ---------------------------------------------------------------------------

_RUN_MAP_FILE: Path = results_mod.RESULTS_DIR / "_run_map.json"


def _load_run_map() -> dict[str, str]:
    try:
        if _RUN_MAP_FILE.exists():
            with _RUN_MAP_FILE.open() as f:
                data = json.load(f)
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items() if isinstance(v, str)}
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("[RUN_MAP load] failed, starting empty: %s", exc)
    return {}


def _persist_run_map(snapshot: dict[str, str]) -> None:
    try:
        _RUN_MAP_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = _RUN_MAP_FILE.with_suffix(".tmp")
        with tmp.open("w") as f:
            json.dump(snapshot, f, indent=2)
        tmp.replace(_RUN_MAP_FILE)
    except OSError as exc:
        logger.warning("[RUN_MAP persist] failed: %s", exc)


_run_to_sdk_session: dict[str, str] = _load_run_map()
_run_lock = asyncio.Lock()


async def map_run_to_sdk_session(run_id: str, sdk_session_id: str) -> None:
    async with _run_lock:
        _run_to_sdk_session[run_id] = sdk_session_id
        snapshot = dict(_run_to_sdk_session)
    _persist_run_map(snapshot)


def get_sdk_session_id(run_id: str) -> Optional[str]:
    return _run_to_sdk_session.get(run_id)


# ---------------------------------------------------------------------------
# Background task registry
# ---------------------------------------------------------------------------

_tasks: dict[str, asyncio.Task] = {}
_status: dict[str, dict] = {}
_status_lock = asyncio.Lock()


async def _set_status(run_id: str, status: RunStatus, result: Any = None, error: Optional[str] = None) -> None:
    async with _status_lock:
        _status[run_id] = {
            "status": status.value,
            "result": result,
            "error": error,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }


async def get_run_status(run_id: str) -> Optional[dict]:
    async with _status_lock:
        return dict(_status.get(run_id, {}))


async def _cancel_run(run_id: str) -> bool:
    """Cancel a running task. Returns True if cancelled, False if not found."""
    async with _status_lock:
        if run_id not in _tasks:
            return False
        task = _tasks[run_id]
        task.cancel()
        _status[run_id] = {
            "status": RunStatus.CANCELLED.value,
            "result": None,
            "error": "Cancelled by user",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        return True


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

async def start_run(
    skill_name: str,
    topic: str,
    project_name: str,
) -> dict:
    """
    Kick off a skill run in the background.
    Returns immediately with {run_id, status: "queued"}.
    """
    run_id = str(uuid.uuid4())

    await _set_status(run_id, RunStatus.QUEUED)

    task = asyncio.create_task(
        _run_skill_task(run_id, skill_name, topic, project_name)
    )

    async with _status_lock:
        _tasks[run_id] = task

    logger.info("[RUN start] run_id=%s skill=%s project=%s", run_id, skill_name, project_name)
    return {"run_id": run_id, "status": RunStatus.QUEUED.value}


async def continue_run(
    run_id: str,
    feedback: str,
) -> dict:
    """
    Continue an existing run with user feedback.
    Returns immediately with {run_id, status: "queued"}.
    """
    sdk_session_id = get_sdk_session_id(run_id)
    if not sdk_session_id:
        raise ValueError(f"Run not found: {run_id}")

    await _set_status(run_id, RunStatus.QUEUED)

    task = asyncio.create_task(
        _chat_task(run_id, sdk_session_id, feedback)
    )

    async with _status_lock:
        _tasks[run_id] = task

    logger.info("[RUN continue] run_id=%s sdk_session=%s", run_id, sdk_session_id)
    return {"run_id": run_id, "status": RunStatus.QUEUED.value}


async def cancel_run(run_id: str) -> bool:
    """Cancel a running or queued run."""
    return await _cancel_run(run_id)


# ---------------------------------------------------------------------------
# Background task handlers
# ---------------------------------------------------------------------------

async def _run_skill_task(run_id: str, skill_name: str, topic: str, project_name: str) -> None:
    """Background task: run skill from scratch."""
    try:
        await _set_status(run_id, RunStatus.RUNNING)
        result = await runner_adapter.run_skill(skill_name, topic, project_name)

        sdk_session_id = result.get("session_id", "")
        if sdk_session_id:
            await map_run_to_sdk_session(run_id, sdk_session_id)

        await _set_status(run_id, RunStatus.DONE, result=result)
        logger.info("[RUN done] run_id=%s done=%s", run_id, result.get("done"))
    except asyncio.CancelledError:
        await _set_status(run_id, RunStatus.CANCELLED, error="Task cancelled")
        logger.info("[RUN cancelled] run_id=%s", run_id)
    except Exception as exc:
        logger.exception("[RUN error] run_id=%s", run_id)
        await _set_status(run_id, RunStatus.ERROR, error=str(exc))


async def _chat_task(run_id: str, sdk_session_id: str, feedback: str) -> None:
    """Background task: continue an existing session."""
    try:
        await _set_status(run_id, RunStatus.RUNNING)
        result = await runner_adapter.chat(sdk_session_id, feedback)
        await _set_status(run_id, RunStatus.DONE, result=result)
        logger.info("[RUN done] run_id=%s done=%s", run_id, result.get("done"))
    except asyncio.CancelledError:
        await _set_status(run_id, RunStatus.CANCELLED, error="Task cancelled")
        logger.info("[RUN cancelled] run_id=%s", run_id)
    except Exception as exc:
        logger.exception("[RUN error] run_id=%s", run_id)
        await _set_status(run_id, RunStatus.ERROR, error=str(exc))
