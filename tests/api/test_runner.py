"""End-to-end runner orchestration with the SDK client mocked."""

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest

from api import csip, runner, sessions


# ---------------------------------------------------------------------------
# Fake SDK client — connect/disconnect counted, query recorded.
# ---------------------------------------------------------------------------

class _FakeClient:
    instances: list["_FakeClient"] = []

    def __init__(self, options: Any = None):
        self.options = options
        self.connected = False
        self.disconnected = False
        self.queries: list[str] = []
        _FakeClient.instances.append(self)

    async def connect(self): self.connected = True
    async def disconnect(self): self.disconnected = True
    async def query(self, prompt: str): self.queries.append(prompt)

    def receive_response(self): raise NotImplementedError


@pytest.fixture(autouse=True)
def _reset_fake_clients():
    _FakeClient.instances.clear()
    runner._pool.clear()
    runner._pool_last_use.clear()
    runner._in_use.clear()
    yield
    _FakeClient.instances.clear()
    runner._pool.clear()
    runner._pool_last_use.clear()
    runner._in_use.clear()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _patch_run_dependencies(monkeypatch, *, collect_result: dict, project_root):
    """Patch the SDK client + collect_turn so runner.run_skill is hermetic."""
    monkeypatch.setattr(runner, "ClaudeSDKClient", _FakeClient)

    async def _fake_collect(client, catalog, *, timeout, allow_retry=True):
        return collect_result

    monkeypatch.setattr(runner, "collect_turn", _fake_collect)
    monkeypatch.setattr(runner, "_provision_workspace", lambda sid, project: project_root / sid)


# ---------------------------------------------------------------------------
# run_skill
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_run_skill_persists_session_and_sdk_mapping(monkeypatch, tmp_path):
    collect_result = {
        "message": "ok",
        "skill_loaded": True,
        "sdk_session_id": "sdk-abc",
        "session_state": {"status": "in_progress", "stage_id": "s1"},
        "done": False,
        "duration_ms": 12,
        "cost_usd": 0.001,
    }
    _patch_run_dependencies(monkeypatch, collect_result=collect_result, project_root=tmp_path)

    sid = sessions.new_session_id()
    result = await runner.run_skill(
        session_id=sid,
        skill_name="demo",
        topic="research X",
        project_name="datavibe",
    )

    assert result["session_id"] == sid
    assert sessions.get_sdk_session(sid) == "sdk-abc"
    meta = sessions.get(sid)
    assert meta is not None
    assert meta["skill_name"] == "demo"
    assert meta["project_name"] == "datavibe"
    assert meta["status"] == "active"


@pytest.mark.asyncio
async def test_run_skill_marks_completed_status_when_done(monkeypatch, tmp_path, tmp_results_dir):
    collect_result = {
        "message": "report.md is ready.",
        "skill_loaded": True,
        "sdk_session_id": "sdk-abc",
        "session_state": {"status": "completed", "stage_id": "final"},
        "done": True,
        "duration_ms": 30,
        "cost_usd": 0.002,
    }
    _patch_run_dependencies(monkeypatch, collect_result=collect_result, project_root=tmp_path)

    # Disable LLM summary call so the test stays hermetic.
    monkeypatch.setattr(runner, "generate_clean_summary", AsyncMock(return_value="summary text"))

    sid = sessions.new_session_id()
    result = await runner.run_skill(
        session_id=sid, skill_name="demo", topic="x", project_name="datavibe",
    )

    assert result["done"] is True
    assert result["message"] == "summary text"
    assert sessions.get(sid)["status"] == "completed"  # type: ignore[index]


@pytest.mark.asyncio
async def test_run_skill_finalizes_resources_even_when_message_empty(monkeypatch, tmp_path, tmp_results_dir):
    """Regression: marker-only completion (empty message) must still register
    files dropped to workspace.

    Trigger: datavibe Stage 6 — Claude writes ``final_report.md`` + ``output/
    report.html`` via Bash, then on the next turn emits a ``status=completed``
    marker with a near-empty prose body. Pre-fix, ``_finalize_done_turn``
    skipped ``save_result`` because ``message`` was falsy, leaving the registry
    empty and the API returning ``resources: []`` despite the workspace
    containing the deliverable.
    """
    collect_result = {
        "message": "",                       # ← empty body, marker-only turn
        "skill_loaded": True,
        "sdk_session_id": "sdk-empty",
        "session_state": {"status": "completed", "stage_id": "final_report"},
        "done": True,
        "duration_ms": 5,
        "cost_usd": 0.001,
    }

    sid = sessions.new_session_id()
    workspace = tmp_path / sid / "workspace"
    workspace.mkdir(parents=True)
    (workspace / "final_report.md").write_text("# 最终报告\n详细内容。", encoding="utf-8")
    (workspace / "output").mkdir()
    (workspace / "output" / "report.html").write_text("<html></html>", encoding="utf-8")

    monkeypatch.setattr(runner, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner, "_provision_workspace", lambda sid, project: workspace)

    async def _fake_collect(client, catalog, *, timeout, allow_retry=True):
        return collect_result

    monkeypatch.setattr(runner, "collect_turn", _fake_collect)
    # Don't actually call the summary LLM.
    monkeypatch.setattr(runner, "generate_clean_summary", AsyncMock(return_value="ignored"))

    result = await runner.run_skill(
        session_id=sid, skill_name="demo", topic="x", project_name="datavibe",
    )

    # Resources should be registered from workspace scan even with empty message.
    resources = result.get("resources") or []
    filenames = sorted(r["filename"] for r in resources)
    assert "final_report.md" in filenames, (
        f"final_report.md not registered despite living in workspace. "
        f"resources: {resources}"
    )
    assert "report.html" in filenames, (
        f"output/report.html not registered. resources: {resources}"
    )
    # Synthesised fallback message must be non-empty (so API doesn't return "").
    assert result.get("message"), "fallback message should be non-empty"
    assert "完成" in result["message"]


@pytest.mark.asyncio
async def test_run_skill_disconnects_client_even_on_collect_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(runner, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner, "_provision_workspace", lambda sid, project: tmp_path / sid)

    async def _boom(*args, **kwargs):
        raise RuntimeError("collect failed")

    monkeypatch.setattr(runner, "collect_turn", _boom)
    sid = sessions.new_session_id()
    with pytest.raises(RuntimeError, match="collect failed"):
        await runner.run_skill(
            session_id=sid, skill_name="demo", topic="x", project_name="datavibe",
        )

    assert _FakeClient.instances, "SDK client was never instantiated"
    assert _FakeClient.instances[-1].disconnected is True


@pytest.mark.asyncio
async def test_run_skill_warns_when_sdk_session_id_missing(monkeypatch, tmp_path):
    collect_result = {
        "message": "ok",
        "skill_loaded": False,
        "sdk_session_id": None,  # SDK never produced one
        "session_state": {"status": "in_progress"},
        "done": False,
        "duration_ms": 10,
        "cost_usd": 0.0,
    }
    _patch_run_dependencies(monkeypatch, collect_result=collect_result, project_root=tmp_path)
    sid = sessions.new_session_id()
    await runner.run_skill(session_id=sid, skill_name="demo", topic="x", project_name="datavibe")
    # Mapping must NOT be written when SDK didn't return a session id.
    assert sessions.get_sdk_session(sid) is None


# ---------------------------------------------------------------------------
# chat
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_chat_raises_when_session_unknown():
    with pytest.raises(ValueError, match="Session not found"):
        await runner.chat(session_id="missing", feedback="hi")


@pytest.mark.asyncio
async def test_chat_raises_when_sdk_session_unbound(monkeypatch, tmp_path):
    """A session that started but never produced an SDK session_id can't be resumed."""
    sid = sessions.new_session_id()
    await sessions.upsert(sid, {
        "skill_name": "demo",
        "project_name": "datavibe",
        "model": None,
        "workspace_dir": str(tmp_path / sid),
    })
    with pytest.raises(ValueError, match="no SDK resume id"):
        await runner.chat(session_id=sid, feedback="hi")


@pytest.mark.asyncio
async def test_chat_uses_stored_workspace(monkeypatch, tmp_path):
    sid = sessions.new_session_id()
    workspace = tmp_path / sid
    workspace.mkdir(parents=True)
    await sessions.upsert(sid, {
        "skill_name": "demo",
        "project_name": "datavibe",
        "model": None,
        "workspace_dir": str(workspace),
    })
    await sessions.bind_sdk_session(sid, "sdk-xyz")

    monkeypatch.setattr(runner, "ClaudeSDKClient", _FakeClient)

    captured: dict = {}

    async def _capture(client, catalog, *, timeout, allow_retry=True):
        captured["client_options"] = client.options
        return {
            "message": "ok",
            "skill_loaded": False,
            "sdk_session_id": "sdk-xyz",
            "session_state": {"status": "in_progress"},
            "done": False,
            "duration_ms": 10,
            "cost_usd": 0.0,
        }

    monkeypatch.setattr(runner, "collect_turn", _capture)
    await runner.chat(session_id=sid, feedback="continue")

    options = captured["client_options"]
    assert options.cwd == str(workspace)
    assert options.resume == "sdk-xyz"


# ---------------------------------------------------------------------------
# Async wrappers
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_start_async_lifecycle_completes(monkeypatch, tmp_path):
    monkeypatch.setattr(
        runner, "run_skill",
        AsyncMock(return_value={
            "session_id": "ignored",
            "message": "done",
            "done": True,
            "session_state": {"status": "completed"},
        }),
    )
    sid = await runner.start_async(skill_name="demo", topic="x", project_name="datavibe")
    # Wait for the background task to finish.
    for _ in range(50):
        await asyncio.sleep(0.01)
        status = sessions.get_async_status(sid)
        if status and status["status"] == sessions.AsyncStatus.DONE.value:
            break
    final = sessions.get_async_status(sid)
    assert final is not None
    assert final["status"] == "done"
    assert final["result"]["done"] is True


@pytest.mark.asyncio
async def test_start_async_records_error_on_exception(monkeypatch):
    async def _boom(**kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(runner, "run_skill", _boom)
    sid = await runner.start_async(skill_name="demo", topic="x", project_name="datavibe")
    for _ in range(50):
        await asyncio.sleep(0.01)
        status = sessions.get_async_status(sid)
        if status and status["status"] == sessions.AsyncStatus.ERROR.value:
            break
    final = sessions.get_async_status(sid)
    assert final is not None
    assert final["status"] == "error"
    assert "kaboom" in (final.get("error") or "")


@pytest.mark.asyncio
async def test_continue_async_rejects_unknown_session():
    with pytest.raises(ValueError):
        await runner.continue_async(session_id="missing", feedback="hi")


# ---------------------------------------------------------------------------
# SDK client pool — best-effort cache around _run_turn
# ---------------------------------------------------------------------------

def _basic_collect_result(sdk_session_id: str = "sdk-pool") -> dict:
    return {
        "message": "ok",
        "skill_loaded": True,
        "sdk_session_id": sdk_session_id,
        "session_state": {"status": "in_progress", "stage_id": "s1"},
        "done": False,
        "duration_ms": 1,
        "cost_usd": 0.0,
    }


@pytest.mark.asyncio
async def test_pool_caches_client_after_successful_run(monkeypatch, tmp_path):
    _patch_run_dependencies(
        monkeypatch, collect_result=_basic_collect_result(), project_root=tmp_path,
    )
    sid = sessions.new_session_id()
    await runner.run_skill(
        session_id=sid, skill_name="demo", topic="x", project_name="datavibe",
    )
    # First turn populates the pool — client must NOT be disconnected.
    assert sid in runner._pool
    cached = runner._pool[sid]
    assert isinstance(cached, _FakeClient)
    assert cached.disconnected is False, "cached client should stay connected"


@pytest.mark.asyncio
async def test_pool_hit_skips_connect_on_chat(monkeypatch, tmp_path):
    """Second turn for the same session reuses the cached client — no second connect()."""
    _patch_run_dependencies(
        monkeypatch, collect_result=_basic_collect_result(), project_root=tmp_path,
    )
    sid = sessions.new_session_id()
    await runner.run_skill(
        session_id=sid, skill_name="demo", topic="x", project_name="datavibe",
    )
    instances_after_start = len(_FakeClient.instances)
    cached = runner._pool[sid]

    # Second call: chat() — should hit the pool, not build a new client.
    await runner.chat(session_id=sid, feedback="continue")

    assert len(_FakeClient.instances) == instances_after_start, (
        "chat() built a fresh client even though the pool had one"
    )
    assert runner._pool[sid] is cached, "pool entry was replaced on cache hit"
    assert cached.queries[-1] == "continue", "pooled client did not receive the new prompt"


@pytest.mark.asyncio
async def test_pool_evicts_on_query_failure_and_falls_through(monkeypatch, tmp_path):
    """When the cached client errors, drop it and run the cold path."""
    _patch_run_dependencies(
        monkeypatch, collect_result=_basic_collect_result(), project_root=tmp_path,
    )
    sid = sessions.new_session_id()
    await runner.run_skill(
        session_id=sid, skill_name="demo", topic="x", project_name="datavibe",
    )
    bad = runner._pool[sid]

    # Make the cached client's next query raise — but a cold-path build will
    # succeed (collect_turn keeps returning the canned result).
    async def _boom(prompt):
        raise RuntimeError("subprocess died")
    bad.query = _boom  # type: ignore[method-assign]

    await runner.chat(session_id=sid, feedback="continue")

    # The dead client must be evicted and disconnected.
    assert bad.disconnected is True, "evicted client was not disconnected"
    # A fresh client must have been built (populating the pool again).
    assert sid in runner._pool, "pool missing entry after cold-path recovery"
    assert runner._pool[sid] is not bad, "pool still holds the broken client"


@pytest.mark.asyncio
async def test_pool_failure_in_cold_path_disconnects_and_does_not_cache(monkeypatch, tmp_path):
    monkeypatch.setattr(runner, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner, "_provision_workspace", lambda sid, project: tmp_path / sid)

    async def _boom(*args, **kwargs):
        raise RuntimeError("collect failed")

    monkeypatch.setattr(runner, "collect_turn", _boom)
    sid = sessions.new_session_id()
    with pytest.raises(RuntimeError, match="collect failed"):
        await runner.run_skill(
            session_id=sid, skill_name="demo", topic="x", project_name="datavibe",
        )
    # Cold-path failure: client must NOT be cached, must BE disconnected.
    assert sid not in runner._pool
    assert _FakeClient.instances[-1].disconnected is True


@pytest.mark.asyncio
async def test_evict_idle_clients_drops_stale(monkeypatch, tmp_path):
    _patch_run_dependencies(
        monkeypatch, collect_result=_basic_collect_result(), project_root=tmp_path,
    )
    sid = sessions.new_session_id()
    await runner.run_skill(
        session_id=sid, skill_name="demo", topic="x", project_name="datavibe",
    )
    cached = runner._pool[sid]

    # Backdate so the entry is past TTL.
    runner._pool_last_use[sid] = 0.0
    n_evicted = await runner.evict_idle_clients()
    assert n_evicted == 1
    assert sid not in runner._pool
    assert cached.disconnected is True


@pytest.mark.asyncio
async def test_evict_idle_clients_keeps_fresh(monkeypatch, tmp_path):
    _patch_run_dependencies(
        monkeypatch, collect_result=_basic_collect_result(), project_root=tmp_path,
    )
    sid = sessions.new_session_id()
    await runner.run_skill(
        session_id=sid, skill_name="demo", topic="x", project_name="datavibe",
    )
    n_evicted = await runner.evict_idle_clients()
    assert n_evicted == 0
    assert sid in runner._pool


@pytest.mark.asyncio
async def test_shutdown_pool_disconnects_everything(monkeypatch, tmp_path):
    _patch_run_dependencies(
        monkeypatch, collect_result=_basic_collect_result(), project_root=tmp_path,
    )
    # Two sessions both populate the pool.
    sid_a = sessions.new_session_id()
    sid_b = sessions.new_session_id()
    await runner.run_skill(
        session_id=sid_a, skill_name="demo", topic="a", project_name="datavibe",
    )
    await runner.run_skill(
        session_id=sid_b, skill_name="demo", topic="b", project_name="datavibe",
    )
    cached_a = runner._pool[sid_a]
    cached_b = runner._pool[sid_b]

    await runner.shutdown_pool()

    assert runner._pool == {}
    assert cached_a.disconnected is True
    assert cached_b.disconnected is True


@pytest.mark.asyncio
async def test_pool_reuses_correct_client_per_session(monkeypatch, tmp_path):
    """Two sessions must not share clients — pool is keyed by session_id."""
    _patch_run_dependencies(
        monkeypatch, collect_result=_basic_collect_result(), project_root=tmp_path,
    )
    sid_a = sessions.new_session_id()
    sid_b = sessions.new_session_id()
    await runner.run_skill(
        session_id=sid_a, skill_name="demo", topic="a", project_name="datavibe",
    )
    await runner.run_skill(
        session_id=sid_b, skill_name="demo", topic="b", project_name="datavibe",
    )
    assert runner._pool[sid_a] is not runner._pool[sid_b]


@pytest.mark.asyncio
async def test_pool_disconnect_failure_during_eviction_does_not_raise(monkeypatch, tmp_path):
    """A pathological client that raises on disconnect must not break the sweep."""
    _patch_run_dependencies(
        monkeypatch, collect_result=_basic_collect_result(), project_root=tmp_path,
    )
    sid = sessions.new_session_id()
    await runner.run_skill(
        session_id=sid, skill_name="demo", topic="x", project_name="datavibe",
    )
    cached = runner._pool[sid]

    async def _bad_disconnect():
        raise RuntimeError("disconnect failed")
    cached.disconnect = _bad_disconnect  # type: ignore[method-assign]
    runner._pool_last_use[sid] = 0.0  # force stale

    # Must not raise even though disconnect throws.
    n_evicted = await runner.evict_idle_clients()
    assert n_evicted == 1
    assert sid not in runner._pool


@pytest.mark.asyncio
async def test_pool_evict_skips_in_use_clients(monkeypatch, tmp_path):
    """Regression for the in-flight subprocess kill discovered in the first
    PR-D integration run.

    Setup: a session whose ``last_use`` is past TTL, but whose client is
    currently mid-turn (``_in_use``). The 60s sweep must skip it — otherwise
    long datavibe turns (>5 min) get their subprocess disconnected mid-flight.
    """
    _patch_run_dependencies(
        monkeypatch, collect_result=_basic_collect_result(), project_root=tmp_path,
    )
    sid = sessions.new_session_id()
    await runner.run_skill(
        session_id=sid, skill_name="demo", topic="x", project_name="datavibe",
    )
    cached = runner._pool[sid]

    runner._pool_last_use[sid] = 0.0  # force "looks stale"
    runner._in_use.add(sid)            # but it's mid-turn

    n_evicted = await runner.evict_idle_clients()
    assert n_evicted == 0, "evicted an in-use client — long turns will break"
    assert sid in runner._pool
    assert cached.disconnected is False

    # Once the turn ends and _in_use is cleared, the next sweep should evict.
    runner._in_use.discard(sid)
    n_evicted = await runner.evict_idle_clients()
    assert n_evicted == 1
    assert sid not in runner._pool


@pytest.mark.asyncio
async def test_pool_in_use_set_cleared_after_successful_turn(monkeypatch, tmp_path):
    _patch_run_dependencies(
        monkeypatch, collect_result=_basic_collect_result(), project_root=tmp_path,
    )
    sid = sessions.new_session_id()
    await runner.run_skill(
        session_id=sid, skill_name="demo", topic="x", project_name="datavibe",
    )
    assert sid not in runner._in_use, "_in_use must be cleared after turn ends"


@pytest.mark.asyncio
async def test_pool_in_use_set_cleared_after_failed_turn(monkeypatch, tmp_path):
    """Failure path must still clear _in_use, otherwise the session is stuck
    'in use' forever and never gets evicted."""
    monkeypatch.setattr(runner, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner, "_provision_workspace", lambda sid, project: tmp_path / sid)

    async def _boom(*args, **kwargs):
        raise RuntimeError("collect failed")

    monkeypatch.setattr(runner, "collect_turn", _boom)
    sid = sessions.new_session_id()
    with pytest.raises(RuntimeError):
        await runner.run_skill(
            session_id=sid, skill_name="demo", topic="x", project_name="datavibe",
        )
    assert sid not in runner._in_use, "_in_use leaked after exception"
