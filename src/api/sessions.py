"""Unified session store backed by SQLite.

Persistence layer for everything the platform needs to remember across uvicorn
restarts:

- Session metadata (skill_name / project_name / model / workspace_dir / status /
  CSIP session_state / timestamps)
- platform_session_id ↔ sdk_session_id mapping (so ``/chat`` can resume after a
  restart)
- Async task lifecycle (``turn_status`` / ``turn_error`` / ``turn_error_code`` columns) so a poll
  after a restart still returns a definitive terminal state.

In-memory state and what happens to it across a restart:

- ``_turn_status``: the live, *full* async snapshot incl. the result dict
  (``message`` / ``resources`` / ``session_state``). The durable subset
  (status enum + error) is mirrored to the ``sessions`` row on every write, so
  ``get_turn_status`` falls back to SQLite when the in-memory entry is gone.
  The rich result dict is not persisted (its parts already live on the session
  row + ``resources`` table); after a restart callers reconstruct deliverables
  via ``GET /sessions/{id}/resources``.
- ``_tasks``: ``asyncio.Task`` references used to cancel running tasks — purely
  ephemeral (a restart kills the tasks). On boot, ``reconcile_orphaned_turns``
  flips any persisted ``queued`` / ``running`` (whose task is now dead) to
  ``error`` so a poll never hangs on a ghost task.

All DB writes hop to a worker thread via ``asyncio.to_thread`` so the event
loop never blocks on disk I/O. SQLite uses WAL mode for concurrent reads.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import sqlite3
from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import Any

import _load_metrics
from _logging import get_logger, session_context

from . import _db
from .storage import cleanup as results_mod

logger = get_logger(__name__)


SESSION_TTL_HOURS = int(os.getenv("SESSION_TTL_HOURS", "24"))
# In-memory ``_turn_status`` entries hold the full result dict (message +
# resources + session_state) for as long as a caller might poll. The durable
# subset (status + error) is mirrored to the ``sessions`` SQLite row, so
# dropping the in-memory entry after this TTL is non-destructive — a late
# poller still gets the lifecycle enum from SQLite, and rebuilds deliverables
# via ``GET /sessions/{id}/resources``. Keep this much shorter than
# ``SESSION_TTL_HOURS`` so completed async results don't pile up in RAM for
# the whole session TTL window (24h default → thousands of stale dicts).
ASYNC_RESULT_TTL_HOURS = int(os.getenv("ASYNC_RESULT_TTL_HOURS", "1"))


class TurnStatus(str, Enum):  # noqa: UP042 — 保持 str+Enum，不改 StrEnum 以免影响序列化
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    ERROR = "error"
    CANCELLED = "cancelled"
    # Phase 2: set by the graceful-shutdown drain on every in-flight turn
    # BEFORE clients are disconnected. Distinguishes "platform interrupted me
    # for a restart, resume me" from a user ``cancelled`` (don't resume) and
    # from a bare ``running`` left by a hard crash. Treated exactly like
    # ``running`` by ``reconcile_orphaned_turns`` (resume if sdk_session_id).
    INTERRUPTED_RESUMABLE = "interrupted_resumable"


def _connect() -> sqlite3.Connection:
    """Thin wrapper retained for tests that monkeypatch this name."""
    return _db.connect()


def _migrate_legacy_session_map_sync() -> None:
    """One-time import of the old ``_session_map.json`` into SQLite.

    The original mapping only carried ``platform_session_id → sdk_session_id``;
    we ingest those rows with ``status='active'`` and fresh timestamps so the
    sessions can still be polled / continued. After import the legacy file is
    renamed to ``.json.migrated`` so this runs at most once.
    """
    legacy = results_mod.RESULTS_DIR / "_session_map.json"
    if not legacy.exists():
        return
    try:
        data = json.loads(legacy.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("[migrate] cannot read legacy %s: %s", legacy, exc)
        return
    if not isinstance(data, dict):
        return
    now = datetime.now(UTC).isoformat()
    imported = 0
    with _connect() as conn:
        for plat, sdk in data.items():
            if not isinstance(plat, str) or not isinstance(sdk, str):
                continue
            cur = conn.execute(
                "INSERT OR IGNORE INTO sessions "
                "(session_id, sdk_session_id, status, created_at, last_active_at) "
                "VALUES (?, ?, 'active', ?, ?)",
                (plat, sdk, now, now),
            )
            imported += cur.rowcount or 0
    legacy.rename(legacy.with_suffix(".json.migrated"))
    logger.info("[migrate] imported %d sessions from legacy session map", imported)


def init() -> None:
    """Create the DB schema and run any one-time migrations.

    Safe to call multiple times; idempotent. Lifespan invokes this on startup.
    """
    # A fresh init means we're starting (or re-starting in tests), not shutting
    # down — clear the Phase 2 latch so the shutdown guard doesn't leak across
    # test cases that exercised the real lifespan teardown.
    global _shutting_down
    _shutting_down = False
    _db.init()
    _migrate_legacy_session_map_sync()


# ---------------------------------------------------------------------------
# In-memory async-task state (intentionally non-persistent)
# ---------------------------------------------------------------------------

_turn_status: dict[str, dict] = {}
_tasks: dict[str, asyncio.Task] = {}
_turn_lock = asyncio.Lock()

# Phase 2 graceful-shutdown latch. Set by ``begin_shutdown()`` from the lifespan
# teardown right before the drain. While true, ``set_turn_status`` suppresses
# ERROR / CANCELLED writes so a turn that the drain already marked
# ``interrupted_resumable`` isn't downgraded by its own task tearing down (the
# task gets CancelledError / a disconnect exception as ``shutdown_pool`` closes
# its client). DONE is still allowed through — a turn that genuinely finished
# in the drain window should commit. Module-level (single-process) flag; never
# reset in production (the process is exiting), reset only in tests.
_shutting_down: bool = False


def begin_shutdown() -> None:
    """Latch shutdown mode so in-flight turns can't downgrade themselves out of
    ``interrupted_resumable`` as they tear down. Called once from lifespan."""
    global _shutting_down
    _shutting_down = True


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def new_session_id() -> str:
    """Short opaque ID (8 hex chars). Matches workspace dir name conventions."""
    return secrets.token_hex(4)


def _row_to_meta(row: sqlite3.Row) -> dict:
    state = row["session_state"]
    last_total_tokens = row["last_total_tokens"]
    return {
        "session_id": row["session_id"],
        "sdk_session_id": row["sdk_session_id"],
        "skill_name": row["skill_name"],
        "project_name": row["project_name"],
        "model": row["model"],
        "upstream_label": row["upstream_label"],
        "workspace_dir": row["workspace_dir"],
        "status": row["status"],
        "session_state": json.loads(state) if state else None,
        "last_message": row["last_message"],
        "last_total_tokens": json.loads(last_total_tokens)
        if last_total_tokens
        else None,
        "turn_seq": row["turn_seq"],
        "created_at": _parse_ts(row["created_at"]),
        "last_active_at": _parse_ts(row["last_active_at"]),
    }


def _parse_ts(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _serialize_value(key: str, value: Any) -> Any:
    """Coerce one update field into a SQLite-compatible scalar."""
    if isinstance(value, datetime):
        return value.isoformat()
    if key == "session_state":
        return json.dumps(value, ensure_ascii=False) if value is not None else None
    return value


_ALLOWED_COLUMNS = {
    "sdk_session_id",
    "skill_name",
    "project_name",
    "model",
    "upstream_label",
    "workspace_dir",
    "status",
    "session_state",
    "created_at",
    "last_active_at",
}


# ---------------------------------------------------------------------------
# Synchronous DB ops (called inline for reads; via to_thread for writes)
# ---------------------------------------------------------------------------


def _upsert_sync(session_id: str, updates: dict) -> None:
    fields: dict[str, Any] = {}
    for k, v in updates.items():
        if k not in _ALLOWED_COLUMNS:
            logger.warning("[sessions-upsert] dropping unknown column %r", k)
            continue
        fields[k] = _serialize_value(k, v)

    now = datetime.now(UTC).isoformat()
    with _connect() as conn:
        cur = conn.execute("SELECT 1 FROM sessions WHERE session_id=?", (session_id,))
        existing = cur.fetchone() is not None
        if existing:
            if not fields:
                return
            assignments = ", ".join(f"{k}=?" for k in fields)
            params = (*fields.values(), session_id)
            conn.execute(
                f"UPDATE sessions SET {assignments} WHERE session_id=?",  # noqa: S608 — 列名来自 _ALLOWED_COLUMNS 白名单，值参数化
                params,
            )
        else:
            row = {
                "session_id": session_id,
                "created_at": now,
                "last_active_at": now,
                "status": "active",
                **fields,
            }
            cols = ", ".join(row.keys())
            placeholders = ", ".join("?" for _ in row)
            conn.execute(
                f"INSERT INTO sessions ({cols}) VALUES ({placeholders})",  # noqa: S608 — 列名来自白名单键，值参数化
                tuple(row.values()),
            )


def _update_sync(session_id: str, updates: dict) -> bool:
    fields: dict[str, Any] = {}
    for k, v in updates.items():
        if k not in _ALLOWED_COLUMNS:
            logger.warning("[sessions-update] dropping unknown column %r", k)
            continue
        fields[k] = _serialize_value(k, v)
    if not fields:
        return False
    with _connect() as conn:
        cur = conn.execute("SELECT 1 FROM sessions WHERE session_id=?", (session_id,))
        if cur.fetchone() is None:
            return False
        assignments = ", ".join(f"{k}=?" for k in fields)
        params = (*fields.values(), session_id)
        conn.execute(
            f"UPDATE sessions SET {assignments} WHERE session_id=?",  # noqa: S608 — 列名来自 _ALLOWED_COLUMNS 白名单，值参数化
            params,
        )
        return True


def _bind_sdk_sync(session_id: str, sdk_session_id: str) -> None:
    """Insert if missing (so the legacy 'mapping table' use case works), else update."""
    now = datetime.now(UTC).isoformat()
    with _connect() as conn:
        conn.execute(
            "INSERT INTO sessions (session_id, sdk_session_id, status, created_at, last_active_at) "
            "VALUES (?, ?, 'active', ?, ?) "
            "ON CONFLICT(session_id) DO UPDATE SET sdk_session_id=excluded.sdk_session_id",
            (session_id, sdk_session_id, now, now),
        )


def _delete_sync(session_id: str) -> bool:
    with _connect() as conn:
        cur = conn.execute("DELETE FROM sessions WHERE session_id=?", (session_id,))
        return (cur.rowcount or 0) > 0


def _cleanup_expired_sync(cutoff_iso: str) -> list[str]:
    """Delete TTL-expired sessions and return the IDs that were evicted.

    Uses ``DELETE ... RETURNING`` (SQLite 3.35+, available in Debian
    bookworm's 3.40 and macOS 11+) so the delete + id capture is one
    atomic statement — no SELECT-then-DELETE race where a session
    transitions to ``active`` between the two.
    """
    with _connect() as conn:
        cur = conn.execute(
            # Only 'completed' — the legacy 'closed' value is never written
            # (``close()`` DELETEs the row), so it was dead weight in the
            # predicate. axis-1 状态只有 active / completed,见 docs/05 §"状态模型".
            "DELETE FROM sessions "
            "WHERE status = 'completed' AND last_active_at < ? "
            "RETURNING session_id",
            (cutoff_iso,),
        )
        return [row[0] for row in cur.fetchall()]


# ---------------------------------------------------------------------------
# Public sync read API
# ---------------------------------------------------------------------------


def get(session_id: str) -> dict | None:
    """Look up a session's metadata by id; returns None if absent."""
    with _connect() as conn:
        cur = conn.execute("SELECT * FROM sessions WHERE session_id=?", (session_id,))
        row = cur.fetchone()
    return _row_to_meta(row) if row else None


def list_all() -> list[dict]:
    """All sessions, most-recently-active first."""
    with _connect() as conn:
        cur = conn.execute("SELECT * FROM sessions ORDER BY last_active_at DESC")
        rows = cur.fetchall()
    return [_row_to_meta(r) for r in rows]


def get_sdk_session(session_id: str) -> str | None:
    with _connect() as conn:
        cur = conn.execute(
            "SELECT sdk_session_id FROM sessions WHERE session_id=?",
            (session_id,),
        )
        row = cur.fetchone()
    return row["sdk_session_id"] if row else None


def get_turn_status(session_id: str) -> dict | None:
    # Live in-memory entry wins — it carries the full result dict. After a
    # restart it's gone, so fall back to the persisted lifecycle (status +
    # error) on the session row; the result dict is None and callers fetch
    # deliverables via the resources endpoint.
    entry = _turn_status.get(session_id)
    if entry is not None:
        return dict(entry)
    row = _select_async_sync(session_id)
    if row and row["turn_status"]:
        return {
            "status": row["turn_status"],
            "result": None,
            "error": row["turn_error"],
            "error_code": row["turn_error_code"],
            "updated_at": None,
        }
    return None


def _select_async_sync(session_id: str) -> sqlite3.Row | None:
    with _connect() as conn:
        cur = conn.execute(
            "SELECT turn_status, turn_error, turn_error_code FROM sessions WHERE session_id=?",
            (session_id,),
        )
        return cur.fetchone()


def _persist_async_sync(
    session_id: str, status: str, error: str | None, error_code: int | None
) -> None:
    """Mirror the durable async lifecycle subset onto the session row.

    No-op when the row doesn't exist yet (e.g. ``queued`` set before the
    ``upsert`` in ``start_async``) — the next write (``running``) lands once
    the row is created, which is the state that actually matters.
    """
    with _connect() as conn:
        conn.execute(
            "UPDATE sessions SET turn_status=?, turn_error=?, turn_error_code=? WHERE session_id=?",
            (status, error, error_code, session_id),
        )


async def reconcile_orphaned_turns(
    max_resume_attempts: int,
    max_total: int = 0,
) -> list[str]:
    """Boot-time triage of async sessions left mid-flight (``queued`` /
    ``running``) — no live task survives a restart, so every such row is an
    orphan. Split into two fates:

    - **Resumable** — has a bound ``sdk_session_id`` (≥1 turn committed, so the
      CLI transcript jsonl can be cold-replayed) AND hasn't exhausted the
      retry cap. **Left as-is** (still ``running``: it's about to be
      re-enqueued by ``runner.resume_orphaned_turns``) and **returned** so the
      caller can resume it.
    - **Unresumable** — no ``sdk_session_id`` (died in its very first turn,
      nothing to resume) OR ``turn_resume_attempts`` already hit the cap
      (crash-loop guard). Flipped to ``error`` (``interrupted_by_restart``) so
      a poll gets a definitive terminal state instead of a ghost.

    ``max_total`` (>0) is a per-boot ceiling on how many sessions auto-resume.
    The ``RESUME_CONCURRENCY`` semaphore already *queues* the cohort (bounded
    fan-out), but a mass crash with hundreds of orphans would still re-bill
    that many LLM turns over the boot. When the resumable set exceeds the cap,
    the most-recently-active ``max_total`` are kept (those clients are likeliest
    still polling) and the overflow is flipped to ``error``
    (``interrupted_by_restart``) — same terminal state as an unresumable orphan,
    so a poll resolves and the client can re-send rather than hang on a ghost.
    ``0`` (default) disables the ceiling.

    Returns the resumable ``session_id`` list (possibly empty)."""
    return await asyncio.to_thread(
        _reconcile_orphaned_turns_sync,
        max_resume_attempts,
        max_total,
    )


def _reconcile_orphaned_turns_sync(
    max_resume_attempts: int,
    max_total: int,
) -> list[str]:
    with _connect() as conn:
        # Most-recently-active first: under a ``max_total`` cap these are the
        # clients likeliest still waiting, so they win the resume budget.
        resumable = [
            row["session_id"]
            for row in conn.execute(
                "SELECT session_id FROM sessions "
                "WHERE turn_status IN ('queued', 'running', 'interrupted_resumable') "
                "AND sdk_session_id IS NOT NULL AND sdk_session_id != '' "
                "AND COALESCE(turn_resume_attempts, 0) < ? "
                "ORDER BY last_active_at DESC",
                (max_resume_attempts,),
            ).fetchall()
        ]
        # Everything orphaned that ISN'T resumable → terminal error. The
        # complementary predicate (no sdk_session_id, or attempts exhausted)
        # must mirror the SELECT above exactly so no row is both resumed and
        # errored.
        conn.execute(
            "UPDATE sessions SET turn_status='error', turn_error=? "
            "WHERE turn_status IN ('queued', 'running', 'interrupted_resumable') "
            "AND (sdk_session_id IS NULL OR sdk_session_id = '' "
            "     OR COALESCE(turn_resume_attempts, 0) >= ?)",
            ("interrupted_by_restart", max_resume_attempts),
        )
        # Per-boot resume ceiling: terminally-error the overflow so a poll
        # resolves (no ghost). Capped sessions get the same ``turn_error`` as
        # any other restart-interrupt — clients switch on the terminal ``error``
        # status, not the reason string.
        if max_total > 0 and len(resumable) > max_total:
            overflow = resumable[max_total:]
            resumable = resumable[:max_total]
            conn.executemany(
                "UPDATE sessions SET turn_status='error', turn_error=? "
                "WHERE session_id = ?",
                [("interrupted_by_restart", sid) for sid in overflow],
            )
        return resumable


async def mark_inflight_interrupted_resumable() -> int:
    """Graceful-shutdown drain: reclassify every in-flight (``queued`` /
    ``running``) turn to ``interrupted_resumable`` in one atomic UPDATE, BEFORE
    ``shutdown_pool`` disconnects clients. Returns the row count.

    Why a single SQL UPDATE instead of enumerating tasks: both async and
    streaming turns now write ``running`` to the row, so the predicate catches
    every live turn regardless of how it was started — no need to reach the
    (differently-registered) task objects. Pairs with the ``_shutting_down``
    guard in ``set_turn_status`` which stops the dying tasks from overwriting
    this. ``reconcile_orphaned_turns`` on next boot treats the marked rows like
    ``running`` (resume if there's an sdk_session_id)."""
    return await asyncio.to_thread(_mark_inflight_interrupted_resumable_sync)


def _mark_inflight_interrupted_resumable_sync() -> int:
    with _connect() as conn:
        cur = conn.execute(
            "UPDATE sessions SET turn_status='interrupted_resumable' "
            "WHERE turn_status IN ('queued', 'running')"
        )
        return cur.rowcount or 0


async def bump_resume_attempt(session_id: str) -> None:
    """Increment the auto-resume counter (crash-loop cap; see reconcile)."""
    await asyncio.to_thread(_bump_resume_attempt_sync, session_id)


def _bump_resume_attempt_sync(session_id: str) -> None:
    with _connect() as conn:
        conn.execute(
            "UPDATE sessions SET turn_resume_attempts = "
            "COALESCE(turn_resume_attempts, 0) + 1 WHERE session_id = ?",
            (session_id,),
        )


# ---------------------------------------------------------------------------
# Public async write API (run blocking SQLite I/O on a worker thread)
# ---------------------------------------------------------------------------


async def upsert(session_id: str, updates: dict) -> None:
    await asyncio.to_thread(_upsert_sync, session_id, updates)


async def update(session_id: str, updates: dict) -> bool:
    return await asyncio.to_thread(_update_sync, session_id, updates)


async def bind_sdk_session(session_id: str, sdk_session_id: str) -> None:
    await asyncio.to_thread(_bind_sdk_sync, session_id, sdk_session_id)


async def close(session_id: str) -> bool:
    """Delete session metadata; clear in-memory async-task state too."""
    deleted = await asyncio.to_thread(_delete_sync, session_id)
    async with _turn_lock:
        _turn_status.pop(session_id, None)
        _tasks.pop(session_id, None)
    # ``_load_metrics._session_skill`` binding is paired with the request
    # entry's ``bind_session(session_id, skill_name)`` call. Without this
    # unbind, sessions that close without ever entering the pool (e.g. the
    # pool was at cap + all in_use so ``cache_client`` declined) leave a
    # session→skill row in RAM until process exit. The leak is small
    # (~100 B per row) but the asymmetry is real and the fix is one line.
    # Lock-free pop matches ``_load_metrics``' single-threaded-asyncio
    # contract; see the module's top docstring.
    _load_metrics.unbind_session(session_id)
    return deleted


async def cleanup_expired() -> int:
    """Evict completed/closed sessions whose last_active_at is older than TTL.

    Two-step sweep — both run on the same hourly schedule from
    ``app.lifespan._periodic_cleanup``:

    1. SQLite rows for completed/closed sessions past ``SESSION_TTL_HOURS``
       are deleted; the matching ``_turn_status`` and ``_tasks`` in-memory
       entries are dropped in lockstep so the dicts can't outlive their
       persisted rows.
    2. Any ``_turn_status`` entry whose ``updated_at`` is older than
       ``ASYNC_RESULT_TTL_HOURS`` **and whose status is terminal**
       (DONE / ERROR / CANCELLED) is dropped independently, along with
       its paired ``_tasks`` entry. This catches the case where the
       SQLite row is still active (e.g. session is in a long pause
       between turns) but the result dict from a finished async turn
       has been sitting in RAM unread. The terminal-status guard is
       critical — without it, a long-running task whose ``updated_at``
       reflects the QUEUED → RUNNING transition (datavibe / pptx single
       turns legitimately run > 1 h with no further state writes) would
       be falsely classified as stale and its cancel handle dropped
       mid-flight.

    Emits a `[session-close] reason=ttl` line for EACH SQLite-evicted
    session (under that session's adapter prefix) before the aggregated
    `[session-cleanup]` summary line. The per-session lines let an
    operator grep `[session-close] sid=<id>` and trace why session X
    disappeared — without them the cleanup path was the only
    session-end channel that didn't say which sessions ended. The
    in-memory-only sweep gets its own ``[async-status-cleanup]`` summary
    line for greppability without per-sid noise.
    """
    cutoff = (datetime.now(UTC) - timedelta(hours=SESSION_TTL_HOURS)).isoformat()
    evicted_ids = await asyncio.to_thread(_cleanup_expired_sync, cutoff)
    async with _turn_lock:
        # Mirror the SQLite delete on both in-memory dicts so neither
        # the result dict nor the asyncio.Task reference outlives the
        # persisted row. ``_tasks`` is paired with ``_turn_status``
        # at the lifecycle level (same data path: register at start,
        # update on every status transition, drop at session close).
        for sid in evicted_ids:
            _turn_status.pop(sid, None)
            _tasks.pop(sid, None)
        # Sweep stale async result entries whose SQLite row is still
        # live. Terminal-status requirement guards against dropping
        # the cancel handle for a long-running task (see docstring).
        async_cutoff = datetime.now(UTC) - timedelta(hours=ASYNC_RESULT_TTL_HOURS)
        stale_async = [
            sid
            for sid, entry in _turn_status.items()
            if _turn_entry_is_stale(entry, async_cutoff)
        ]
        for sid in stale_async:
            _turn_status.pop(sid, None)
            _tasks.pop(sid, None)
    # Unbind the session→skill row from ``_load_metrics._session_skill`` for
    # everything we just dropped. The binding is set at request entry by
    # ``bind_session``; without this it leaks for any session that closes
    # without ever entering the pool (pool eviction is the only other
    # unbind site). Outside ``_turn_lock`` because ``_load_metrics``
    # owns its own single-threaded-asyncio atomicity contract — no shared
    # critical section with the dicts above.
    for sid in (*evicted_ids, *stale_async):
        _load_metrics.unbind_session(sid)
    for sid in evicted_ids:
        # session_context binds the sid for the duration of the log call so
        # the adapter's [sid=...] prefix points at the session that actually
        # ended, not at whatever the periodic cleanup task happens to inherit.
        with session_context(sid):
            log_close(logger, reason="ttl")
    if evicted_ids:
        logger.info("[session-cleanup] evicted %d expired sessions", len(evicted_ids))
    if stale_async:
        logger.info(
            "[async-status-cleanup] dropped %d stale in-memory result(s) "
            "older than %dh",
            len(stale_async),
            ASYNC_RESULT_TTL_HOURS,
        )
    return len(evicted_ids)


# Entries in these terminal states are eligible for the stale sweep.
# Non-terminal states (QUEUED / RUNNING) MUST NOT be swept — a stale
# ``updated_at`` on a RUNNING entry just means the task is mid-flight
# without status transitions (e.g. a 1+ h pptx generation turn). Dropping
# the entry would orphan its ``_tasks`` cancel handle while the task
# keeps running and eventually re-creates ``_turn_status[sid]`` via its
# DONE write — leaving us with a fresh status entry but no task handle.
_TERMINAL_TURN_STATUSES = frozenset(
    {
        TurnStatus.DONE.value,
        TurnStatus.ERROR.value,
        TurnStatus.CANCELLED.value,
    }
)


def _turn_entry_is_stale(entry: dict, cutoff: datetime) -> bool:
    """True when ``entry`` is in a terminal status AND ``updated_at`` is
    older than ``cutoff``.

    Missing / unparseable ``updated_at`` returns False — we keep the
    entry rather than risk dropping a freshly-written one whose timestamp
    field is malformed. ``set_turn_status`` always writes a valid ISO
    timestamp, so this guard only fires on synthetic test data.

    Non-terminal status (QUEUED / RUNNING) returns False unconditionally
    — see ``_TERMINAL_TURN_STATUSES`` comment.
    """
    if entry.get("status") not in _TERMINAL_TURN_STATUSES:
        return False
    raw = entry.get("updated_at")
    if not isinstance(raw, str):
        return False
    try:
        return datetime.fromisoformat(raw) < cutoff
    except ValueError:
        return False


def log_close(caller_logger, reason: str = "completed") -> None:
    """Emit the terminal-lifecycle `[session-close]` marker + SESSION_SUMMARY audit.

    Pairs with the TTL-eviction `[session-cleanup]` above — both forms of
    "this session is no longer active". Centralised here so the literal
    stays consistent across batch.py / stream.py call sites (3 sites
    today; trivial drift hazard but easy to remove). Takes the CALLER's
    logger so the `[sid=... req=...]` adapter prefix reflects the request
    that ended, not this module.

    SESSION_SUMMARY drains the per-session aggregator (turns / source_*
    counts / retries / boundary_violations / prose_also) into ONE audit
    row so production scans don't need to fold per-turn STATE_SOURCE rows
    by session. Emitted on EVERY close (success / error / cancelled /
    ttl) so failure analysis isn't blind. Skill + project come from the
    bind_session map; the SQLite row is intentionally NOT consulted here
    so a deleted row mid-flight doesn't blank the summary.
    """
    caller_logger.info("[session-close] reason=%s", reason)
    # Lazy imports — keep sessions.py importable from very early bootstrap.
    # Use the unaliased ``get_audit_logger`` name so the AST-based logging
    # spec test (tests/unit/test_logging_spec.py) recognises this as an
    # audit-sink call and exempts it from the kebab-tag rule.
    from _logging import current_session
    from security import get_audit_logger

    sid = current_session() or "-"
    agg = _load_metrics.drain_session_aggregator(sid)
    get_audit_logger().info(
        "SESSION_SUMMARY session=%s skill=%s project=%s reason=%s "
        "total_turns=%d source_tool_use=%d source_prose=%d source_none=%d "
        "retry_count=%d boundary_violations=%d prose_also=%d",
        sid,
        _load_metrics.skill_for(sid),
        _load_metrics.project_for(sid),
        reason,
        agg["turns"],
        agg["source_tool_use"],
        agg["source_prose"],
        agg["source_none"],
        agg["retries"],
        agg["bvio"],
        agg["prose_also"],
    )


# ---------------------------------------------------------------------------
# Async task registry — all in-memory
# ---------------------------------------------------------------------------


async def set_turn_status(
    session_id: str,
    status: TurnStatus,
    *,
    result: Any = None,
    error: str | None = None,
    error_code: int | None = None,
) -> None:
    # Phase 2 shutdown guard: once the drain has marked in-flight turns
    # ``interrupted_resumable``, the same turns' tasks tear down (CancelledError
    # / client-disconnect exception) and would otherwise overwrite that with
    # ERROR / CANCELLED — making them non-resumable on next boot. Suppress those
    # two during shutdown; DONE still commits (a turn that actually finished).
    if _shutting_down and status in (TurnStatus.ERROR, TurnStatus.CANCELLED):
        logger.info(
            "[turn-status-suppressed] status=%s during shutdown (kept resumable)",
            status.value,
        )
        return
    async with _turn_lock:
        _turn_status[session_id] = {
            "status": status.value,
            "result": result,
            "error": error,
            "error_code": error_code,
            "updated_at": datetime.now(UTC).isoformat(),
        }
    # Mirror the durable subset (status enum + error) onto the session row so a
    # poll after a restart still resolves. Outside the lock — disk I/O must not
    # serialize concurrent status writers.
    await asyncio.to_thread(
        _persist_async_sync, session_id, status.value, error, error_code
    )


async def record_turn_result(
    session_id: str,
    message: str,
    total_tokens: dict | None = None,
) -> int:
    """Persist a completed turn's clean ``message`` and bump the monotonic
    ``turn_seq``, returning the new seq.

    Called once per successfully-completed turn (batch + streaming-final). Two
    purposes:

    - **No-loss**: ``message`` was in-memory-only (the rich result dict); now a
      poll after restart / in-memory eviction still returns it via the session
      row. ``GET /sessions/{id}`` surfaces ``last_message`` + ``turn_seq``.
    - **Idempotency**: ``turn_seq`` is the key consumers dedupe on. A turn that
      was interrupted by a restart never reaches here (it didn't complete), so
      the resumed re-run commits exactly ONE new seq — consumers won't double-
      record across a restart-resume. ``COALESCE`` guards legacy NULL rows.
    """
    return await asyncio.to_thread(
        _record_turn_result_sync, session_id, message, total_tokens
    )


def _record_turn_result_sync(
    session_id: str,
    message: str,
    total_tokens: dict | None = None,
) -> int:
    total_tokens_json = json.dumps(total_tokens) if total_tokens is not None else None
    with _connect() as conn:
        cur = conn.execute(
            "UPDATE sessions SET turn_seq = COALESCE(turn_seq, 0) + 1, "
            "last_message = ?, last_total_tokens = ? WHERE session_id = ? RETURNING turn_seq",
            (message, total_tokens_json, session_id),
        )
        row = cur.fetchone()
        return int(row[0]) if row else 0


async def register_task(session_id: str, task: asyncio.Task) -> None:
    async with _turn_lock:
        _tasks[session_id] = task


async def cancel(session_id: str) -> bool:
    """Cancel a registered task; flip turn_status to cancelled. False if no task."""
    async with _turn_lock:
        task = _tasks.get(session_id)
        if task is None:
            return False
        task.cancel()
        _turn_status[session_id] = {
            "status": TurnStatus.CANCELLED.value,
            "result": None,
            "error": "Cancelled by user",
            "updated_at": datetime.now(UTC).isoformat(),
        }
        return True
