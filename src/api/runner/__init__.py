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
import time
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

    Logs emitted (grep ``[interrupt-`` to reconstruct the full timeline):

    - ``[interrupt-state]`` — snapshot at entry: pool / inflight / stream
      / subscriber count + how old the in-flight turn is. This is the one
      line that answers "was there even anything to interrupt?".
    - ``[interrupt-sdk]`` — ``client.interrupt()`` outcome + duration.
    - ``[interrupt-task]`` — ``task.cancel()`` issued (no time data — the
      cancel itself is sync).
    - ``[interrupt-unwind]`` — outcome of the ≤5 s wait: ``unwound`` /
      ``timeout`` / ``raised`` + duration.
    - ``[interrupt-done]`` — final summary with total wall-clock so the
      backend's ``[interrupt-call]`` round-trip can be compared.
    """
    t_start = time.monotonic()
    interrupted_client = False
    cancelled_task = False
    sdk_ms: Optional[int] = None
    unwind_ms: Optional[int] = None
    unwind_outcome: Optional[str] = None  # unwound / timeout / raised / not_applicable
    unwind_raised_exc: str = ""

    pooled = _pool_mod.get_cached(session_id)
    entry = inflight.get(session_id)
    stream_entry = inflight.get_stream(session_id)
    sub_count = (
        getattr(stream_entry.channel, "subscriber_count", None)
        if stream_entry is not None else None
    )
    task_age_ms = (
        # monotonic matches the clock used at registration in inflight.py;
        # mixing time.time + monotonic deltas would mis-report on NTP jumps.
        int((time.monotonic() - entry.started_at) * 1000)
        if entry is not None else None
    )
    logger.info(
        "[interrupt-state] session=%s pool=%s inflight=%s task_age_ms=%s "
        "task_done=%s stream=%s subs=%s",
        session_id,
        pooled is not None,
        entry is not None,
        task_age_ms,
        (entry.task.done() if entry is not None else None),
        stream_entry is not None,
        sub_count,
    )

    if pooled is not None:
        sdk_t0 = time.monotonic()
        try:
            await pooled.interrupt()
            interrupted_client = True
            sdk_ms = int((time.monotonic() - sdk_t0) * 1000)
            logger.info(
                "[interrupt-sdk] session=%s outcome=sent duration_ms=%d",
                session_id, sdk_ms,
            )
        except Exception as exc:
            sdk_ms = int((time.monotonic() - sdk_t0) * 1000)
            # Surfaces if the client's stream has already closed or the
            # subprocess died. We still try the task-level cancel below.
            logger.warning(
                "[interrupt-sdk] session=%s outcome=failed duration_ms=%d exc=%r",
                session_id, sdk_ms, exc,
            )

    if entry is not None and not entry.task.done():
        entry.task.cancel()
        cancelled_task = True
        logger.info("[interrupt-task] session=%s outcome=cancel_issued", session_id)
        # Synchronous semantics: wait for the task to actually unwind so
        # ``async_status=cancelled`` is persisted before we return. Cap the
        # wait so a hung SDK subprocess can't block this endpoint
        # indefinitely; if the timeout fires the task is still cancelled,
        # the caller just won't get the post-cancel state in the response.
        unwind_t0 = time.monotonic()
        try:
            await asyncio.wait_for(entry.task, timeout=5.0)
            unwind_outcome = "unwound"
        except asyncio.CancelledError:
            unwind_outcome = "unwound"  # expected — that's what we just asked for
        except asyncio.TimeoutError:
            unwind_outcome = "timeout"
        except Exception as exc:
            unwind_outcome = "raised"
            unwind_raised_exc = repr(exc)
        unwind_ms = int((time.monotonic() - unwind_t0) * 1000)
        if unwind_outcome == "timeout":
            logger.warning(
                "[interrupt-unwind] session=%s outcome=timeout duration_ms=%d",
                session_id, unwind_ms,
            )
        elif unwind_outcome == "raised":
            logger.warning(
                "[interrupt-unwind] session=%s outcome=raised duration_ms=%d exc=%s",
                session_id, unwind_ms, unwind_raised_exc,
            )
        else:
            logger.info(
                "[interrupt-unwind] session=%s outcome=%s duration_ms=%d",
                session_id, unwind_outcome, unwind_ms,
            )
    elif entry is not None:
        # task.done() — racy: it finished naturally between the snapshot and
        # this branch. Don't log a warning, just note that no cancel was needed.
        unwind_outcome = "not_applicable"
        logger.info(
            "[interrupt-task] session=%s outcome=already_done", session_id,
        )

    total_ms = int((time.monotonic() - t_start) * 1000)
    logger.info(
        "[interrupt-done] session=%s client_interrupted=%s task_cancelled=%s "
        "sdk_ms=%s unwind_ms=%s unwind_outcome=%s total_ms=%d",
        session_id, interrupted_client, cancelled_task,
        sdk_ms, unwind_ms, unwind_outcome, total_ms,
    )
    return {"client_interrupted": interrupted_client, "task_cancelled": cancelled_task}


# ---------------------------------------------------------------------------
# Async task wrappers (used by /execute and /continue endpoints)
# ---------------------------------------------------------------------------

async def _async_run_task(session_id: str, skill_name: str, topic: str, project_name: str, upstream: Optional[str] = None) -> None:
    try:
        await sessions.set_async_status(session_id, sessions.AsyncStatus.RUNNING)
        result = await run_skill(
            session_id=session_id,
            skill_name=skill_name,
            topic=topic,
            project_name=project_name,
            upstream=upstream,
        )
        await sessions.set_async_status(session_id, sessions.AsyncStatus.DONE, result=result)
    except asyncio.CancelledError:
        await sessions.set_async_status(
            session_id, sessions.AsyncStatus.CANCELLED, error="Task cancelled",
        )
        raise
    except Exception as exc:
        logger.exception("[async-task-failed] kind=run")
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
        logger.exception("[async-task-failed] kind=chat")
        await sessions.set_async_status(session_id, sessions.AsyncStatus.ERROR, error=str(exc))


async def start_async(*, skill_name: str, topic: str, project_name: str, upstream: Optional[str] = None) -> str:
    """Allocate a session_id, schedule the background run, return immediately."""
    session_id = sessions.new_session_id()
    set_session(session_id)
    await sessions.set_async_status(session_id, sessions.AsyncStatus.QUEUED)
    await sessions.upsert(session_id, {
        "skill_name": skill_name,
        "project_name": project_name,
        "status": "active",
    })
    task = asyncio.create_task(_async_run_task(session_id, skill_name, topic, project_name, upstream))
    await sessions.register_task(session_id, task)
    logger.info("[async-skill-queued] skill=%s project=%s", skill_name, project_name)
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
    logger.info("[async-chat-queued] feedback_len=%d", len(feedback))
    return task


# Silence the "imported but not directly used" warning for ``Optional``;
# kept around because re-exporting symbols may evolve to need it.
_ = Optional
