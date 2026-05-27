"""Session metadata store (SQLite-backed), sdk mapping, async status, cleanup."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from api import sessions as sessions_mod


# ---------------------------------------------------------------------------
# Metadata API
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_upsert_creates_then_merges():
    sid = sessions_mod.new_session_id()
    await sessions_mod.upsert(sid, {"skill_name": "demo"})
    snapshot = sessions_mod.get(sid)
    assert snapshot is not None
    assert snapshot["skill_name"] == "demo"
    assert snapshot["created_at"] is not None

    await sessions_mod.upsert(sid, {"status": "completed"})
    merged = sessions_mod.get(sid)
    assert merged is not None
    assert merged["skill_name"] == "demo"
    assert merged["status"] == "completed"


@pytest.mark.asyncio
async def test_update_only_when_session_exists():
    sid = sessions_mod.new_session_id()
    assert await sessions_mod.update(sid, {"skill_name": "ghost"}) is False
    await sessions_mod.upsert(sid, {"skill_name": "demo"})
    assert await sessions_mod.update(sid, {"status": "completed"}) is True


@pytest.mark.asyncio
async def test_close_removes_state():
    sid = sessions_mod.new_session_id()
    await sessions_mod.upsert(sid, {"skill_name": "demo"})
    await sessions_mod.bind_sdk_session(sid, "sdk-xyz")
    assert sessions_mod.get_sdk_session(sid) == "sdk-xyz"

    assert await sessions_mod.close(sid) is True
    assert sessions_mod.get(sid) is None
    assert sessions_mod.get_sdk_session(sid) is None
    # Closing a missing session returns False.
    assert await sessions_mod.close(sid) is False


def test_new_session_id_is_8_hex():
    sid = sessions_mod.new_session_id()
    assert len(sid) == 8
    int(sid, 16)  # parse must succeed


@pytest.mark.asyncio
async def test_session_state_round_trips_through_db():
    """JSON-encoded session_state must come back identical."""
    sid = sessions_mod.new_session_id()
    state = {"stage_id": "s1", "status": "in_progress", "blocking_reason": None}
    await sessions_mod.upsert(sid, {"skill_name": "demo", "session_state": state})
    snapshot = sessions_mod.get(sid)
    assert snapshot is not None
    assert snapshot["session_state"] == state


@pytest.mark.asyncio
async def test_list_all_orders_by_last_active_desc():
    older = sessions_mod.new_session_id()
    newer = sessions_mod.new_session_id()
    base = datetime.now(timezone.utc)
    await sessions_mod.upsert(older, {"skill_name": "old", "last_active_at": base - timedelta(minutes=5)})
    await sessions_mod.upsert(newer, {"skill_name": "new", "last_active_at": base})

    listed = sessions_mod.list_all()
    assert [r["session_id"] for r in listed][:2] == [newer, older]


# ---------------------------------------------------------------------------
# Async status registry (in-memory by design)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_set_async_status_round_trip():
    sid = sessions_mod.new_session_id()
    await sessions_mod.set_async_status(sid, sessions_mod.AsyncStatus.QUEUED)
    snapshot = sessions_mod.get_async_status(sid)
    assert snapshot is not None
    assert snapshot["status"] == "queued"
    assert snapshot["error"] is None


@pytest.mark.asyncio
async def test_set_async_status_records_result_and_error():
    sid = sessions_mod.new_session_id()
    await sessions_mod.set_async_status(
        sid, sessions_mod.AsyncStatus.DONE, result={"ok": True},
    )
    assert sessions_mod.get_async_status(sid)["result"] == {"ok": True}  # type: ignore[index]

    await sessions_mod.set_async_status(
        sid, sessions_mod.AsyncStatus.ERROR, error="boom",
    )
    assert sessions_mod.get_async_status(sid)["error"] == "boom"  # type: ignore[index]


@pytest.mark.asyncio
async def test_cancel_marks_status_and_returns_true():
    sid = sessions_mod.new_session_id()

    async def _idle():
        await asyncio.sleep(60)

    task = asyncio.create_task(_idle())
    await sessions_mod.register_task(sid, task)
    assert await sessions_mod.cancel(sid) is True
    snapshot = sessions_mod.get_async_status(sid)
    assert snapshot is not None
    assert snapshot["status"] == "cancelled"
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_cancel_returns_false_for_unknown_session():
    assert await sessions_mod.cancel("missing-id") is False


# ---------------------------------------------------------------------------
# TTL cleanup
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_cleanup_evicts_old_completed_sessions(monkeypatch):
    monkeypatch.setattr(sessions_mod, "SESSION_TTL_HOURS", 1)

    sid = sessions_mod.new_session_id()
    old = datetime.now(timezone.utc) - timedelta(hours=2)
    await sessions_mod.upsert(sid, {
        "skill_name": "demo",
        "status": "completed",
        "last_active_at": old,
        "created_at": old,
    })

    evicted = await sessions_mod.cleanup_expired()
    assert evicted == 1
    assert sessions_mod.get(sid) is None


@pytest.mark.asyncio
async def test_cleanup_keeps_active_sessions(monkeypatch):
    monkeypatch.setattr(sessions_mod, "SESSION_TTL_HOURS", 1)

    sid = sessions_mod.new_session_id()
    old = datetime.now(timezone.utc) - timedelta(hours=2)
    await sessions_mod.upsert(sid, {
        "skill_name": "demo",
        "status": "active",
        "last_active_at": old,
    })
    assert await sessions_mod.cleanup_expired() == 0
    assert sessions_mod.get(sid) is not None


# ---------------------------------------------------------------------------
# Persistence — survives module reload (simulates uvicorn restart)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_metadata_persists_across_simulated_restart(monkeypatch, tmp_path):
    """TD-008 regression: re-init against the same DB file, metadata must reload."""
    db_path = tmp_path / "persist.db"
    from api import _db
    monkeypatch.setattr(_db, "DB_FILE", db_path)
    sessions_mod.init()

    sid = sessions_mod.new_session_id()
    await sessions_mod.upsert(sid, {
        "skill_name": "demo",
        "project_name": "datavibe",
        "model": "claude-sonnet-4-6",
        "workspace_dir": "/tmp/ws",
    })
    await sessions_mod.bind_sdk_session(sid, "sdk-restart-test")

    # Simulate restart: re-init the DB module against the same file. (No
    # process restart needed — re-running ``init`` is idempotent and the
    # subsequent reads go through the same SQLite file.)
    sessions_mod._async_status.clear()
    sessions_mod._tasks.clear()
    sessions_mod.init()

    survived = sessions_mod.get(sid)
    assert survived is not None
    assert survived["skill_name"] == "demo"
    assert survived["project_name"] == "datavibe"
    assert survived["model"] == "claude-sonnet-4-6"
    assert survived["workspace_dir"] == "/tmp/ws"
    assert sessions_mod.get_sdk_session(sid) == "sdk-restart-test"


@pytest.mark.asyncio
async def test_legacy_session_map_migrated_to_sqlite(monkeypatch, tmp_path):
    """TD-008/TD-018: existing _session_map.json is imported once and renamed."""
    import json

    from api.storage import cleanup as results_mod

    monkeypatch.setattr(results_mod, "RESULTS_DIR", tmp_path)
    legacy = tmp_path / "_session_map.json"
    legacy.write_text(json.dumps({"abcd1234": "sdk-legacy-1", "ef567890": "sdk-legacy-2"}))

    from api import _db
    monkeypatch.setattr(_db, "DB_FILE", tmp_path / "_sessions.db")
    sessions_mod.init()

    assert sessions_mod.get_sdk_session("abcd1234") == "sdk-legacy-1"
    assert sessions_mod.get_sdk_session("ef567890") == "sdk-legacy-2"
    # Legacy file is renamed so we don't re-import on next startup.
    assert not legacy.exists()
    assert (tmp_path / "_session_map.json.migrated").exists()


@pytest.mark.asyncio
async def test_bind_sdk_session_creates_row_when_absent():
    """The mapping endpoint should still work for sessions that were never upserted."""
    sid = sessions_mod.new_session_id()
    await sessions_mod.bind_sdk_session(sid, "sdk-fresh")
    assert sessions_mod.get_sdk_session(sid) == "sdk-fresh"
    # Inserted row should have default status.
    meta = sessions_mod.get(sid)
    assert meta is not None
    assert meta["status"] == "active"


# ---------------------------------------------------------------------------
# Async task lifecycle: SQLite persistence + restart reconciliation
# (each test uses an isolated DB file — reconcile is a global UPDATE)
# ---------------------------------------------------------------------------

def _isolate_db(monkeypatch, tmp_path):
    from api import _db
    monkeypatch.setattr(_db, "DB_FILE", tmp_path / "async.db")
    sessions_mod.init()


@pytest.mark.asyncio
async def test_async_status_persists_across_restart(monkeypatch, tmp_path):
    _isolate_db(monkeypatch, tmp_path)
    sid = sessions_mod.new_session_id()
    await sessions_mod.upsert(sid, {"skill_name": "pptx-generator", "project_name": "pptx"})
    await sessions_mod.set_async_status(sid, sessions_mod.AsyncStatus.DONE)

    # Simulate restart: in-memory snapshot gone.
    sessions_mod._async_status.clear()
    sessions_mod._tasks.clear()

    st = sessions_mod.get_async_status(sid)
    assert st is not None
    assert st["status"] == "done"
    # Rich result dict isn't persisted; callers fetch deliverables via /resources.
    assert st["result"] is None


@pytest.mark.asyncio
async def test_async_error_persists_across_restart(monkeypatch, tmp_path):
    _isolate_db(monkeypatch, tmp_path)
    sid = sessions_mod.new_session_id()
    await sessions_mod.upsert(sid, {"skill_name": "x", "project_name": "pptx"})
    await sessions_mod.set_async_status(sid, sessions_mod.AsyncStatus.ERROR, error="boom")

    sessions_mod._async_status.clear()

    st = sessions_mod.get_async_status(sid)
    assert st is not None
    assert st["status"] == "error"
    assert st["error"] == "boom"


@pytest.mark.asyncio
async def test_in_memory_full_result_wins_over_sqlite(monkeypatch, tmp_path):
    _isolate_db(monkeypatch, tmp_path)
    sid = sessions_mod.new_session_id()
    await sessions_mod.upsert(sid, {"skill_name": "x", "project_name": "pptx"})
    await sessions_mod.set_async_status(
        sid, sessions_mod.AsyncStatus.DONE, result={"resources": [1, 2]},
    )
    # Live entry carries the full result dict (not just the persisted subset).
    st = sessions_mod.get_async_status(sid)
    assert st is not None
    assert st["result"] == {"resources": [1, 2]}


@pytest.mark.asyncio
async def test_reconcile_orphaned_async_marks_running_as_error(monkeypatch, tmp_path):
    _isolate_db(monkeypatch, tmp_path)
    running = sessions_mod.new_session_id()
    done = sessions_mod.new_session_id()
    await sessions_mod.upsert(running, {"skill_name": "x", "project_name": "pptx"})
    await sessions_mod.set_async_status(running, sessions_mod.AsyncStatus.RUNNING)
    await sessions_mod.upsert(done, {"skill_name": "x", "project_name": "pptx"})
    await sessions_mod.set_async_status(done, sessions_mod.AsyncStatus.DONE)

    # Restart: in-memory gone, then reconcile orphans.
    sessions_mod._async_status.clear()
    sessions_mod._tasks.clear()
    n = await sessions_mod.reconcile_orphaned_async()
    assert n == 1  # only the running one

    st_running = sessions_mod.get_async_status(running)
    assert st_running is not None
    assert st_running["status"] == "error"
    assert st_running["error"] == "interrupted_by_restart"
    # A terminal status is left untouched.
    st_done = sessions_mod.get_async_status(done)
    assert st_done is not None
    assert st_done["status"] == "done"
