"""Skill orchestration façade.

Public API split across sibling modules in this package for clarity:

- ``runner.pool`` — SDK client cache + idle eviction + shutdown
- ``runner.workspace`` — per-session workspace provisioning
- ``runner.batch`` — ``run_skill`` / ``chat`` / ``_run_turn`` / outputs retry
- ``runner.stream`` — ``_stream_producer`` / ``_run_skill_stream_producer``
  + heartbeat + no-subscriber watchdog

This package init hosts the cross-cutting glue that doesn't fit cleanly
into any one of those: the async-task wrappers used by ``/execute`` /
``/continue``, and ``interrupt_turn`` (which spans pool + inflight).

Tests and other modules should import from ``api.runner`` for the
historical public surface; the underlying split is an implementation
detail of this package.
"""

from __future__ import annotations

import asyncio
from typing import Optional

from .. import inflight
from .. import sessions
from . import batch as _batch
from . import pool as _pool_mod
from . import stream as _stream
from . import workspace as _ws
from _logging import get_logger, set_session

logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Re-exports — historical public surface, used by routes + tests.
# ---------------------------------------------------------------------------

# Public functions
run_skill = _batch.run_skill
chat = _batch.chat
evict_idle_clients = _pool_mod.evict_idle_clients
shutdown_pool = _pool_mod.shutdown_pool
_pool_stats = _pool_mod.pool_stats

# Streaming entry points (underscore-prefixed = "internal" by convention,
# but routes need them to spawn producers — keep the underscore for
# back-compat with existing route + test imports).
_stream_producer = _stream._stream_producer
_run_skill_stream_producer = _stream._run_skill_stream_producer

# Pool state — tests directly mutate these (e.g. ``runner._pool.clear()``)
# in their setup/teardown fixtures. Re-exporting the same dict object
# means a clear on either name affects both.
_pool = _pool_mod._pool
_pool_last_use = _pool_mod._pool_last_use
_in_use = _pool_mod._in_use

# Workspace helpers used by route layer + tests.
_workspace_for = _ws.workspace_for
_provision_workspace = _ws.provision_workspace


# ---------------------------------------------------------------------------
# interrupt_turn — spans pool (active client) + inflight (active task)
# ---------------------------------------------------------------------------

async def interrupt_turn(session_id: str) -> dict:
    """Interrupt the in-flight turn for ``session_id`` without closing the session.

    Two-step recovery:

    1. ``client.interrupt()`` on the pooled SDK client — graceful, lets the
       SDK stop streaming and unwinds tool calls cleanly. No-op if the cold
       path is running (no pooled client) or the session is idle.
    2. ``Task.cancel()`` on the registered inflight task — backstop, raises
       ``CancelledError`` into ``_run_turn`` so ``_async_chat_task``'s
       handler writes ``async_status=cancelled``.

    The session itself stays alive (sdk_session_id, session_state, workspace
    all preserved). Callers can immediately ``/chat`` or ``/continue`` with
    a new message; the SDK ``resume=`` will pick up the conversation from
    the last persisted turn (the cancelled turn is dropped, not committed).
    """
    interrupted_client = False
    cancelled_task = False

    pooled = _pool_mod.get_cached(session_id)
    if pooled is not None:
        try:
            await pooled.interrupt()
            interrupted_client = True
            logger.info("[interrupt] sent SDK interrupt for session=%s", session_id)
        except Exception as exc:
            # Surfaces if the client's stream has already closed or the
            # subprocess died. We still try the task-level cancel below.
            logger.warning(
                "[interrupt] client.interrupt() failed for session=%s: %r",
                session_id, exc,
            )

    entry = inflight.get(session_id)
    if entry is not None and not entry.task.done():
        entry.task.cancel()
        cancelled_task = True
        logger.info("[interrupt] cancelled inflight task for session=%s", session_id)
        # Synchronous semantics: wait for the task to actually unwind so
        # ``async_status=cancelled`` is persisted before we return. Cap the
        # wait so a hung SDK subprocess can't block this endpoint
        # indefinitely; if the timeout fires the task is still cancelled,
        # the caller just won't get the post-cancel state in the response.
        try:
            await asyncio.wait_for(entry.task, timeout=5.0)
        except asyncio.CancelledError:
            pass  # expected — that's what we just asked for
        except asyncio.TimeoutError:
            logger.warning("[interrupt] task did not unwind within 5s for session=%s", session_id)
        except Exception as exc:
            logger.warning("[interrupt] task raised during unwind for session=%s: %r", session_id, exc)

    return {"client_interrupted": interrupted_client, "task_cancelled": cancelled_task}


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


async def continue_async(*, session_id: str, feedback: str) -> asyncio.Task:
    """Schedule a background continuation; raise ValueError if session unknown.

    Returns the scheduled ``asyncio.Task`` so the caller can hand it to the
    in-flight registry for concurrency dedup. The task itself runs the chat
    turn and writes its result via ``sessions.set_async_status``.
    """
    set_session(session_id)
    if sessions.get(session_id) is None:
        raise ValueError(f"Session not found: {session_id}")
    await sessions.set_async_status(session_id, sessions.AsyncStatus.QUEUED)
    task = asyncio.create_task(_async_chat_task(session_id, feedback))
    await sessions.register_task(session_id, task)
    logger.info("queued continuation feedback_len=%d", len(feedback))
    return task


# Silence the "imported but not directly used" warning for ``Optional``;
# kept around because re-exporting symbols may evolve to need it.
_ = Optional
