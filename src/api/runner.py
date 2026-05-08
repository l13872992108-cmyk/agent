"""Skill orchestration: provision workspace → run SDK → finalize artifacts.

Two execution modes:
- Sync: ``run_skill`` / ``chat`` — block until LLM returns (used by /start, /chat).
- Async: ``start_async`` / ``continue_async`` — schedule a background task that
  wraps the sync entry points and reports status via ``sessions.set_async_status``
  (used by /execute, /continue).
"""

import asyncio
import platform
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from claude_agent_sdk import ClaudeSDKClient

from config import get_project_root, get_request_timeout
from security import check_prompt_injection

from . import csip
from . import results as results_mod
from . import sessions
from . import storage
from _logging import get_logger, set_session, timed
from .chat import collect_turn, generate_clean_summary

logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Workspace provisioning
# ---------------------------------------------------------------------------

def _workspace_for(session_id: str) -> Path:
    return results_mod.RESULTS_DIR / session_id / "workspace"


def _provision_workspace(session_id: str, project_name: str) -> Path:
    """Copy projects/{project} (deref symlinks) into per-session workspace."""
    workspace = _workspace_for(session_id)
    workspace.mkdir(parents=True, exist_ok=True)
    source = get_project_root() / "projects" / project_name
    deref = "-L" if platform.system() == "Darwin" else "--dereference"
    subprocess.run(
        ["cp", "-R", deref, f"{source}/", str(workspace)],
        check=True,
    )
    return workspace


# ---------------------------------------------------------------------------
# Per-turn execution
# ---------------------------------------------------------------------------

@timed("turn")
async def _run_turn(
    *,
    options,
    prompt: str,
    catalog: csip.StageCatalog,
    project_name: Optional[str],
) -> dict:
    """Connect SDK client, send prompt, collect a CSIP turn, disconnect."""
    timeout = get_request_timeout(project_name)
    client = ClaudeSDKClient(options=options)
    await client.connect()
    try:
        await client.query(prompt)
        return await collect_turn(client, catalog, timeout=timeout)
    finally:
        await client.disconnect()


@timed("finalize_done_turn")
async def _finalize_done_turn(
    session_id: str,
    workspace: str,
    turn: dict,
    *,
    model: Optional[str],
) -> dict:
    """On done=true: register artifacts, generate clean summary, attach resources.

    Resource registration runs whenever the turn signals completion, even when
    the LLM left ``message`` empty (some skills emit a marker-only completion
    after writing the deliverable to disk in earlier turns). The workspace
    scan inside ``save_result`` is what actually picks up the files; ``message``
    is only used to scrub inline paths from the prose.
    """
    if not turn.get("done"):
        return turn

    raw_msg = turn.get("message") or ""
    sanitized_text, _ = storage.save_result(session_id, raw_msg, workspace_dir=workspace)
    resources = storage.list_session_resources(session_id)

    if sanitized_text.strip():
        summary = await generate_clean_summary(sanitized_text, model=model)
    else:
        # Marker-only completion: synthesise a minimal user-visible message from
        # the registered resources so the API response isn't empty.
        if resources:
            filenames = ", ".join(r["filename"] for r in resources)
            summary = f"工作流已完成。产出文件：{filenames}。"
        else:
            summary = "工作流已完成。"

    return {
        **turn,
        "message": summary,
        "resources": resources,
    }


# ---------------------------------------------------------------------------
# Public API — used by main.py (sync) and sessions task wrappers (async)
# ---------------------------------------------------------------------------

@timed("run_skill")
async def run_skill(
    *,
    session_id: str,
    skill_name: str,
    topic: str,
    project_name: str,
) -> dict:
    """Start a fresh skill run bound to ``session_id`` (caller must allocate).

    Steps:
    1. Validate input (prompt injection guard).
    2. Provision per-session workspace from projects/{project}.
    3. Build prompt + label catalog from SKILL.md frontmatter.
    4. Execute one SDK turn.
    5. Persist session metadata + sdk session mapping.
    6. On done=true, finalize artifacts and replace message with clean summary.
    """
    set_session(session_id)
    logger.info("skill=%s project=%s topic_len=%d", skill_name, project_name, len(topic))
    check_prompt_injection(topic)

    workspace = _provision_workspace(session_id, project_name)
    options = csip.build_options(project_name, cwd_override=str(workspace))
    skill_prompt = csip.build_skill_prompt(skill_name, topic, str(workspace))

    turn = await _run_turn(
        options=options,
        prompt=skill_prompt.prompt,
        catalog=skill_prompt.catalog,
        project_name=project_name,
    )

    sdk_session_id = turn.get("sdk_session_id")
    if sdk_session_id:
        await sessions.bind_sdk_session(session_id, sdk_session_id)
    else:
        logger.warning("no sdk_session_id returned — chat() will not be resumable")

    now = datetime.now(timezone.utc)
    await sessions.upsert(session_id, {
        "skill_name": skill_name,
        "project_name": project_name,
        "model": getattr(options, "model", None),
        "created_at": now,
        "last_active_at": now,
        "status": "completed" if turn.get("done") else "active",
        "session_state": turn.get("session_state"),
        "workspace_dir": str(workspace),
    })

    finalized = await _finalize_done_turn(
        session_id, str(workspace), turn, model=getattr(options, "model", None),
    )
    finalized["session_id"] = session_id
    logger.info(
        "done=%s status=%s",
        finalized.get("done"),
        finalized.get("session_state", {}).get("status"),
    )
    return finalized


@timed("chat")
async def chat(*, session_id: str, feedback: str) -> dict:
    """Continue an existing session. Raises ValueError if session unknown."""
    set_session(session_id)
    logger.info("feedback_len=%d", len(feedback))
    check_prompt_injection(feedback)

    meta = sessions.get(session_id)
    if meta is None:
        raise ValueError(f"Session not found: {session_id}")

    sdk_session_id = sessions.get_sdk_session(session_id)
    if not sdk_session_id:
        raise ValueError(f"Session has no SDK resume id (run never produced one): {session_id}")

    workspace = meta.get("workspace_dir") or str(_workspace_for(session_id))
    options = csip.build_options(
        meta.get("project_name"),
        model=meta.get("model"),
        resume=sdk_session_id,
        cwd_override=workspace,
    )
    catalog = csip.load_catalog(meta.get("skill_name") or "", workspace)

    turn = await _run_turn(
        options=options,
        prompt=feedback,
        catalog=catalog,
        project_name=meta.get("project_name"),
    )

    await sessions.update(session_id, {
        "last_active_at": datetime.now(timezone.utc),
        "session_state": turn.get("session_state"),
        "status": "completed" if turn.get("done") else "active",
    })

    finalized = await _finalize_done_turn(
        session_id, workspace, turn, model=meta.get("model"),
    )
    finalized["session_id"] = session_id
    logger.info(
        "done=%s status=%s",
        finalized.get("done"),
        finalized.get("session_state", {}).get("status"),
    )
    return finalized


# ---------------------------------------------------------------------------
# Async task wrappers (used by /execute and /continue endpoints)
# ---------------------------------------------------------------------------

async def _async_run_task(session_id: str, skill_name: str, topic: str, project_name: str) -> None:
    try:
        await sessions.set_async_status(session_id, sessions.AsyncStatus.RUNNING)
        result = await run_skill(
            session_id=session_id,
            skill_name=skill_name,
            topic=topic,
            project_name=project_name,
        )
        await sessions.set_async_status(session_id, sessions.AsyncStatus.DONE, result=result)
    except asyncio.CancelledError:
        await sessions.set_async_status(
            session_id, sessions.AsyncStatus.CANCELLED, error="Task cancelled",
        )
        raise
    except Exception as exc:
        logger.exception("async run task failed")
        await sessions.set_async_status(session_id, sessions.AsyncStatus.ERROR, error=str(exc))


async def _async_chat_task(session_id: str, feedback: str) -> None:
    try:
        await sessions.set_async_status(session_id, sessions.AsyncStatus.RUNNING)
        result = await chat(session_id=session_id, feedback=feedback)
        await sessions.set_async_status(session_id, sessions.AsyncStatus.DONE, result=result)
    except asyncio.CancelledError:
        await sessions.set_async_status(
            session_id, sessions.AsyncStatus.CANCELLED, error="Task cancelled",
        )
        raise
    except Exception as exc:
        logger.exception("async chat task failed")
        await sessions.set_async_status(session_id, sessions.AsyncStatus.ERROR, error=str(exc))


async def start_async(*, skill_name: str, topic: str, project_name: str) -> str:
    """Allocate a session_id, schedule the background run, return immediately."""
    session_id = sessions.new_session_id()
    set_session(session_id)
    await sessions.set_async_status(session_id, sessions.AsyncStatus.QUEUED)
    await sessions.upsert(session_id, {
        "skill_name": skill_name,
        "project_name": project_name,
        "status": "active",
    })
    task = asyncio.create_task(_async_run_task(session_id, skill_name, topic, project_name))
    await sessions.register_task(session_id, task)
    logger.info("queued skill=%s project=%s", skill_name, project_name)
    return session_id


async def continue_async(*, session_id: str, feedback: str) -> None:
    """Schedule a background continuation; raise ValueError if session unknown."""
    set_session(session_id)
    if sessions.get(session_id) is None:
        raise ValueError(f"Session not found: {session_id}")
    await sessions.set_async_status(session_id, sessions.AsyncStatus.QUEUED)
    task = asyncio.create_task(_async_chat_task(session_id, feedback))
    await sessions.register_task(session_id, task)
    logger.info("queued continuation feedback_len=%d", len(feedback))
