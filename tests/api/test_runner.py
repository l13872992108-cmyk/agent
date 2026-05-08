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
    yield
    _FakeClient.instances.clear()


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
