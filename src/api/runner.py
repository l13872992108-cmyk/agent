"""Skill orchestration: provision workspace → run SDK → finalize artifacts.

Two execution modes:
- Sync: ``run_skill`` / ``chat`` — block until LLM returns (used by /start, /chat).
- Async: ``start_async`` / ``continue_async`` — schedule a background task that
  wraps the sync entry points and reports status via ``sessions.set_async_status``
  (used by /execute, /continue).
"""

import asyncio
import os
import platform
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from claude_agent_sdk import ClaudeSDKClient

from config import get_project_root, get_request_timeout
from security import check_prompt_injection, get_audit_logger

from . import csip
from . import results as results_mod
from . import sessions
from . import storage
from _logging import get_logger, set_session, timed
from .chat import collect_turn, generate_clean_summary

logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Best-effort SDK client pool
#
# Cache the connected ``ClaudeSDKClient`` for ``_POOL_TTL_SECONDS`` after the
# last successful turn. On the next turn for the same ``session_id``:
#
# - cache hit → reuse the live subprocess (skips ``connect`` + jsonl replay)
# - cache miss / cached client errors out → fall through to the cold path
#   (build new client from ``options`` with ``resume=sdk_session_id``)
#
# This is "best-effort": any failure on the cached client just evicts it and
# the cold path runs. Concurrency on the same session_id is *not* protected
# here — that's a separate concern (per-session lock at the API entry point).
# Without protection, two concurrent turns on the same session will race the
# subprocess's stdin/stdout (with cache) or the jsonl file (without cache);
# the cache makes the failure mode noisier but not fundamentally different.
#
# Eviction:
# - Periodic (every minute, started by ``app.lifespan``) — drops idle entries
#   past TTL.
# - On lifespan shutdown — disconnects all clients cleanly.
# ---------------------------------------------------------------------------

_pool: dict[str, ClaudeSDKClient] = {}
_pool_last_use: dict[str, float] = {}
# session_ids whose client is mid-turn — eviction must skip these even if
# ``last_use`` looks stale, otherwise a turn longer than TTL (datavibe single
# turn can be 9–19 min) gets its subprocess killed mid-flight by the
# 60-second sweep. Discovered in the first PR-D integration run.
_in_use: set[str] = set()
_POOL_TTL_SECONDS = int(os.getenv("CLIENT_POOL_TTL_SECONDS", "300"))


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

# ---------------------------------------------------------------------------
# Conversational outputs retry
#
# When a turn lands ``done=true`` but the declared ``csip.outputs`` aren't
# correctly produced (missing file, empty, or non-UTF-8 for text types),
# the platform nudges the LLM **on the same SDK conversation** — same
# pattern as ``chat.collect_turn``'s marker retry. This means the LLM
# sees a fresh ``[平台校验]`` user message in its existing context and
# can issue Write / Edit calls against the very state it just produced,
# rather than starting a new turn from outside.
#
# Bounded to one retry. After the retry, ``_finalize_done_turn`` re-runs
# the manifest validator via ``save_result``; surviving misses propagate
# as ``warnings=['missing_required_output:<name>']`` on the API response.
# ---------------------------------------------------------------------------

# Cap retry collect at 10 min — same as ``chat._RETRY_TIMEOUT_CAP``. We
# mirror it here instead of importing because that constant is a private
# of the marker module and the cap should be specific to *this* retry.
_OUTPUTS_RETRY_TIMEOUT_CAP = 600


def _build_outputs_retry_prompt(issues: list[tuple[str, str]]) -> str:
    """Compose the corrective ``[平台校验]`` user message for the retry.

    Listing each issue with its specific reason (missing / empty /
    invalid_utf8) lets the LLM choose the right corrective action — write
    a fresh file, replace an empty one, or re-encode a binary blob —
    without us having to spell out a generic "please fix it" instruction.
    """
    bullets = []
    for name, reason in issues:
        if reason == "missing":
            bullets.append(
                f"- `{name}`：在 output/ 目录下找不到。"
                f"用 Write 工具，**file_path 直接写 `output/{name}`**"
                "（你的工作目录已经是 session workspace，不要加 `workspace/` 前缀，"
                "否则会写到 `workspace/output/` 这种错位置）。"
            )
        elif reason == "empty":
            bullets.append(
                f"- `{name}`：文件存在但为空（0 字节）。"
                f"用 Write 工具 file_path=`output/{name}` 重新写入完整内容。"
            )
        elif reason == "invalid_utf8":
            bullets.append(
                f"- `{name}`：声明为文本类型但内容不是有效 UTF-8。"
                f"用 Write 工具 file_path=`output/{name}` 写入纯文本内容（不要写入二进制）。"
            )
        else:
            bullets.append(f"- `{name}`：{reason}")
    return (
        "[平台校验] 你声明的 csip.outputs 必填产物有以下问题：\n"
        + "\n".join(bullets)
        + "\n\n请修正后回应一句简短确认（不需要重写 [STATE: ...] marker，"
        "也不需要解释原因，专注修正即可）。"
    )


def _sum_opt(a, b):
    if a is None and b is None:
        return None
    return (a or 0) + (b or 0)


async def _collect_with_outputs_retry(
    client: ClaudeSDKClient,
    catalog: csip.StageCatalog,
    workspace: Optional[Path],
    *,
    timeout: int,
) -> dict:
    """Wrap ``collect_turn`` with conversational outputs retry.

    On ``done=true`` with declared outputs and a real workspace path,
    walk the manifest, identify required failures (missing / empty /
    non-UTF-8 text), nudge the LLM on the same SDK conversation, and
    merge the retry frame's metadata back into the original turn.

    ``allow_retry=False`` on the retry's own ``collect_turn`` keeps the
    marker re-injection logic from compounding — if the retry response
    has no marker, fall back to the current state rather than triggering
    yet another nudge.
    """
    turn = await collect_turn(client, catalog, timeout=timeout)
    if not turn.get("done") or not catalog.outputs or workspace is None:
        return turn

    from .storage.scanner import collect_declared_outputs, required_issues

    issues = required_issues(collect_declared_outputs(workspace, list(catalog.outputs)))
    if not issues:
        return turn

    _audit.warning(
        "MANIFEST_RETRY workspace=%s issues=%s",
        workspace, [(n, r) for n, r in issues],
    )
    await client.query(_build_outputs_retry_prompt(issues))
    retry = await collect_turn(
        client, catalog,
        timeout=min(timeout, _OUTPUTS_RETRY_TIMEOUT_CAP),
        allow_retry=False,
    )

    merged = dict(turn)
    # Use the retry's prose when present (the LLM's "wrote it" ack);
    # otherwise keep the original status=completed message so downstream
    # summary generation has something to work with.
    if retry.get("message"):
        merged["message"] = retry["message"]
    merged["duration_ms"] = _sum_opt(turn.get("duration_ms"), retry.get("duration_ms"))
    merged["cost_usd"] = _sum_opt(turn.get("cost_usd"), retry.get("cost_usd"))
    # Prefer the retry's session_state only if it's still terminal — a
    # mid-state marker would falsely re-open the workflow on the client.
    retry_state = retry.get("session_state") or {}
    if retry_state.get("status") == "completed":
        merged["session_state"] = retry_state
        merged["done"] = True

    issues_after = required_issues(
        collect_declared_outputs(workspace, list(catalog.outputs))
    )
    if issues_after:
        _audit.warning(
            "MANIFEST_DEGRADED workspace=%s issues=%s",
            workspace, [(n, r) for n, r in issues_after],
        )
    return merged


# ---------------------------------------------------------------------------
# Per-turn execution
# ---------------------------------------------------------------------------

def _workspace_from_options(options) -> Optional[Path]:
    cwd = getattr(options, "cwd", None)
    return Path(cwd) if cwd else None


async def _try_pooled_turn(
    session_id: str,
    prompt: str,
    catalog: csip.StageCatalog,
    workspace: Optional[Path],
    timeout: int,
) -> Optional[dict]:
    """Best-effort cache hit. Returns the turn dict on success, ``None`` on
    miss / cached-client failure (caller falls through to the cold path)."""
    cached = _pool.get(session_id)
    if cached is None:
        return None
    _in_use.add(session_id)
    try:
        try:
            await cached.query(prompt)
            result = await _collect_with_outputs_retry(
                cached, catalog, workspace, timeout=timeout,
            )
        except Exception as exc:
            logger.warning(
                "[pool] cached client failed for session=%s: %r — evicting",
                session_id, exc,
            )
            _pool.pop(session_id, None)
            _pool_last_use.pop(session_id, None)
            try:
                await cached.disconnect()
            except Exception:
                pass
            return None
        _pool_last_use[session_id] = time.monotonic()
        return result
    finally:
        _in_use.discard(session_id)


@timed("turn")
async def _run_turn(
    *,
    options,
    prompt: str,
    catalog: csip.StageCatalog,
    project_name: Optional[str],
    session_id: Optional[str] = None,
) -> dict:
    """Run one CSIP turn against the SDK.

    Hot path: if ``session_id`` is in the pool and the cached client succeeds,
    skip ``connect`` entirely. On any cached-client error we evict and fall
    through to the cold path (fresh ``ClaudeSDKClient(options)``).

    Cold path: build a new client from ``options`` (which include ``resume``
    when chatting), connect, query, collect. On success, cache it for next
    turn. On failure, disconnect and re-raise without caching.

    Both paths run ``_collect_with_outputs_retry`` so any
    ``csip.outputs`` failures get one corrective nudge **inside the same
    SDK conversation** before the turn dict propagates upward.
    """
    timeout = get_request_timeout(project_name)
    workspace = _workspace_from_options(options)

    if session_id is not None:
        cached = await _try_pooled_turn(session_id, prompt, catalog, workspace, timeout)
        if cached is not None:
            return cached

    if session_id is not None:
        _in_use.add(session_id)
    try:
        client = ClaudeSDKClient(options=options)
        await client.connect()
        try:
            await client.query(prompt)
            result = await _collect_with_outputs_retry(
                client, catalog, workspace, timeout=timeout,
            )
        except Exception:
            try:
                await client.disconnect()
            except Exception:
                pass
            raise

        if session_id is not None:
            _pool[session_id] = client
            _pool_last_use[session_id] = time.monotonic()
        else:
            # Caller didn't opt into pooling — disconnect now to keep the old
            # "ephemeral client" semantics for any future code path that wants it.
            try:
                await client.disconnect()
            except Exception:
                pass
        return result
    finally:
        if session_id is not None:
            _in_use.discard(session_id)


# ---------------------------------------------------------------------------
# Pool lifecycle (called from ``app.lifespan``)
# ---------------------------------------------------------------------------

async def evict_idle_clients() -> int:
    """Disconnect cached clients idle for more than ``_POOL_TTL_SECONDS``.

    Called on a 60s timer from ``app.lifespan._periodic_pool_evict``. Returns
    the number of clients evicted (for logging / metrics).

    Skips clients currently mid-turn (``_in_use``) — without this guard, a
    long datavibe turn (>5 min) would have its subprocess killed by the
    sweep while still actively running, forcing every continuation onto the
    cold path.
    """
    cutoff = time.monotonic() - _POOL_TTL_SECONDS
    stale = [
        sid for sid, t in _pool_last_use.items()
        if t < cutoff and sid not in _in_use
    ]
    for sid in stale:
        client = _pool.pop(sid, None)
        _pool_last_use.pop(sid, None)
        if client is None:
            continue
        try:
            await client.disconnect()
        except Exception as exc:
            logger.warning("[pool] disconnect failed for session=%s: %s", sid, exc)
    if stale:
        logger.info("[pool] evicted %d idle client(s)", len(stale))
    return len(stale)


async def shutdown_pool() -> None:
    """Disconnect every cached client. Called from lifespan teardown.

    On shutdown we don't honour ``_in_use`` — the lifespan is already past
    yield, so any in-flight turn has been cancelled by FastAPI's request
    teardown. Disconnecting unconditionally avoids leaking subprocesses.
    """
    sessions_to_close = list(_pool.keys())
    for sid in sessions_to_close:
        client = _pool.pop(sid, None)
        _pool_last_use.pop(sid, None)
        _in_use.discard(sid)
        if client is None:
            continue
        try:
            await client.disconnect()
        except Exception as exc:
            logger.warning("[pool] shutdown disconnect failed for session=%s: %s", sid, exc)
    if sessions_to_close:
        logger.info("[pool] shutdown: closed %d client(s)", len(sessions_to_close))


def _pool_stats() -> dict:
    """Inspection helper for tests / future health endpoint."""
    return {
        "size": len(_pool),
        "in_use": len(_in_use),
        "ttl_seconds": _POOL_TTL_SECONDS,
        "session_ids": list(_pool.keys()),
    }


_audit = get_audit_logger()


@timed("finalize_done_turn")
async def _finalize_done_turn(
    session_id: str,
    workspace: str,
    turn: dict,
    *,
    model: Optional[str],
    outputs: tuple = (),
) -> dict:
    """On done=true: register manifest-declared artifacts and shape the
    user-visible summary.

    The conversational outputs retry already ran inside ``_run_turn``
    (see ``_collect_with_outputs_retry``); by the time we get here the
    workspace is in its final state. This function just snapshots it
    via ``save_result`` (manifest-driven) and surfaces any required
    misses that survived the retry as response warnings.
    """
    if not turn.get("done"):
        return turn

    raw_msg = turn.get("message") or ""
    sanitized_text, save_summary = storage.save_result(
        session_id, raw_msg, workspace_dir=workspace, outputs=list(outputs),
    )

    warnings: list[str] = [
        f"missing_required_output:{name}" for name in save_summary.missing_required
    ]
    resources = storage.list_session_resources(session_id)

    if sanitized_text.strip():
        summary = await generate_clean_summary(sanitized_text, model=model)
    else:
        if resources:
            filenames = ", ".join(r["filename"] for r in resources)
            summary = f"工作流已完成。产出文件：{filenames}。"
        else:
            summary = "工作流已完成。"

    return {
        **turn,
        "message": summary,
        "resources": resources,
        "warnings": warnings,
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
    catalog = skill_prompt.catalog

    turn = await _run_turn(
        options=options,
        prompt=skill_prompt.prompt,
        catalog=catalog,
        project_name=project_name,
        session_id=session_id,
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
        session_id, str(workspace), turn,
        model=getattr(options, "model", None),
        outputs=catalog.outputs,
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
    project_name = meta.get("project_name")
    options = csip.build_options(
        project_name,
        model=meta.get("model"),
        resume=sdk_session_id,
        cwd_override=workspace,
    )
    catalog = csip.load_catalog(meta.get("skill_name") or "", workspace)

    turn = await _run_turn(
        options=options,
        prompt=feedback,
        catalog=catalog,
        project_name=project_name,
        session_id=session_id,
    )

    await sessions.update(session_id, {
        "last_active_at": datetime.now(timezone.utc),
        "session_state": turn.get("session_state"),
        "status": "completed" if turn.get("done") else "active",
    })

    finalized = await _finalize_done_turn(
        session_id, workspace, turn,
        model=meta.get("model"),
        outputs=catalog.outputs,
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
