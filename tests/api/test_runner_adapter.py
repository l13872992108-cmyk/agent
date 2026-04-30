"""Unit tests for the CSIP-aware runner adapter."""

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from api.csip import _CsipCapture, apply_csip_args, _default_session_state
from api.chat import _append_chunk


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# ---------------------------------------------------------------------------
# apply_csip_args — happy path
# ---------------------------------------------------------------------------


def test_apply_csip_args_in_progress_minimal():
    capture = _CsipCapture()
    apply_csip_args(
        capture,
        {
            "stage_id": "stage_1",
            "status": "in_progress",
            "user_action_required": "provide_info",
        },
    )
    assert capture.validation_error is None
    assert capture.state["status"] == "in_progress"
    assert capture.state["stage_id"] == "stage_1"
    assert capture.state["is_final"] is False
    assert capture.state["gate_id"] is None
    assert capture.artifacts == []


def test_apply_csip_args_waiting_for_confirmation_with_gate():
    capture = _CsipCapture()
    apply_csip_args(
        capture,
        {
            "stage_id": "outline",
            "stage_label": "Stage 2",
            "gate_id": "gate_outline",
            "gate_label": "Gate 2",
            "status": "waiting_for_confirmation",
            "user_action_required": "confirm",
        },
    )
    assert capture.validation_error is None
    assert capture.state["gate_id"] == "gate_outline"
    assert capture.state["gate_label"] == "Gate 2"
    assert capture.state["status"] == "waiting_for_confirmation"


def test_apply_csip_args_completed_sets_is_final():
    capture = _CsipCapture()
    apply_csip_args(
        capture,
        {
            "stage_id": "final",
            "status": "completed",
            "user_action_required": "none",
        },
    )
    assert capture.validation_error is None
    assert capture.state["is_final"] is True


def test_apply_csip_args_keeps_artifacts_list():
    capture = _CsipCapture()
    apply_csip_args(
        capture,
        {
            "stage_id": "final",
            "status": "completed",
            "user_action_required": "none",
            "artifacts": [{"type": "html_report", "title": "Final"}],
        },
    )
    assert capture.artifacts == [{"type": "html_report", "title": "Final"}]


def test_apply_csip_args_blocked_with_reason():
    capture = _CsipCapture()
    apply_csip_args(
        capture,
        {
            "stage_id": "tool_call",
            "status": "blocked",
            "user_action_required": "retry",
            "blocking_reason": "knowledge_base_no_results",
        },
    )
    assert capture.validation_error is None
    assert capture.state["blocking_reason"] == "knowledge_base_no_results"


# ---------------------------------------------------------------------------
# apply_csip_args — validation failures
# ---------------------------------------------------------------------------


def test_apply_csip_args_rejects_invalid_status():
    capture = _CsipCapture()
    apply_csip_args(
        capture,
        {
            "stage_id": "x",
            "status": "halfway_done",
            "user_action_required": "none",
        },
    )
    assert capture.state is None
    assert capture.validation_error == "invalid_status:halfway_done"


def test_apply_csip_args_rejects_gate_status_without_gate_id():
    capture = _CsipCapture()
    apply_csip_args(
        capture,
        {
            "stage_id": "x",
            "status": "waiting_for_confirmation",
            "user_action_required": "confirm",
        },
    )
    assert capture.state is None
    assert capture.validation_error == "missing_gate_id"


def test_apply_csip_args_rejects_choice_status_without_gate_id():
    capture = _CsipCapture()
    apply_csip_args(
        capture,
        {
            "stage_id": "x",
            "status": "waiting_for_choice",
            "user_action_required": "choose",
        },
    )
    assert capture.state is None
    assert capture.validation_error == "missing_gate_id"


def test_apply_csip_args_rejects_multiple_calls():
    capture = _CsipCapture()
    valid_args = {
        "stage_id": "x",
        "status": "in_progress",
        "user_action_required": "none",
    }
    apply_csip_args(capture, valid_args)
    assert capture.state is not None

    apply_csip_args(capture, valid_args)
    assert capture.validation_error == "multiple_calls"


# ---------------------------------------------------------------------------
# Default session state
# ---------------------------------------------------------------------------


def test_default_session_state_is_unstructured():
    state = _default_session_state()
    assert state["status"] == "unstructured"
    assert state["is_final"] is False
    assert state["stage_id"] is None
    assert state["gate_id"] is None
    assert state["user_action_required"] == "none"


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------


def test_append_chunk_dedupes_consecutive_repeats():
    chunks: list[str] = []
    _append_chunk(chunks, "hello")
    _append_chunk(chunks, "hello")
    _append_chunk(chunks, "world")
    assert chunks == ["hello", "world"]


def test_append_chunk_skips_empty():
    chunks: list[str] = []
    _append_chunk(chunks, "")
    _append_chunk(chunks, "   \n  ")
    assert chunks == []


# ---------------------------------------------------------------------------
# Tool wiring smoke test
# ---------------------------------------------------------------------------


def test_build_csip_server_accepts_schema():
    """Verify the SDK accepts our CSIP_TOOL_SCHEMA without raising."""
    from api.csip import _build_csip_server

    capture = _CsipCapture()
    server = _build_csip_server(capture)
    assert server is not None


# ---------------------------------------------------------------------------
# run_skill / chat — workspace isolation
# ---------------------------------------------------------------------------


def test_run_skill_uses_fresh_client_and_stores_workspace_dir(tmp_path):
    from api import session as session_mod
    from api.runner_adapter import run_skill

    provisional_dir = tmp_path / "prov1234"
    workspace_dir = provisional_dir / "workspace"
    workspace_dir.mkdir(parents=True)

    mock_client = MagicMock()
    mock_client.query = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)
    options = object()

    with patch("api.runner_adapter.check_prompt_injection"), \
         patch("api.runner_adapter._provision_session_dir", return_value=(provisional_dir, "prov1234")), \
         patch("api.runner_adapter.csip._build_options", return_value=options) as mock_build_options, \
         patch("api.runner_adapter.ClaudeSDKClient", return_value=mock_client) as MockSDK, \
         patch("api.runner_adapter.chat_mod._collect_response", new=AsyncMock(return_value={
             "message": "working",
             "session_id": "sdk-session",
             "done": False,
             "session_state": {"status": "in_progress"},
             "artifacts": [],
             "protocol_compliance": "structured",
         })):
        result = _run(run_skill("datavibe", "research topic", "radar"))

    assert result["session_id"] == "sdk-session"
    mock_build_options.assert_called_once()
    assert mock_build_options.call_args.kwargs["cwd_override"] == str(workspace_dir)
    MockSDK.assert_called_once_with(options=options)
    mock_client.query.assert_awaited_once_with("Use the datavibe skill to: research topic")
    assert session_mod._sessions["sdk-session"]["workspace_dir"] == str(workspace_dir)
    assert session_mod._sessions["sdk-session"]["created_at"].tzinfo == timezone.utc


def test_chat_uses_stored_workspace_dir(tmp_path):
    from api import session as session_mod
    from api.runner_adapter import chat

    session_mod._sessions["sess-123"] = {
        "skill_name": "datavibe",
        "project_name": "radar",
        "model": "claude-test",
        "created_at": datetime.now(timezone.utc),
        "last_active_at": datetime.now(timezone.utc),
        "status": "active",
        "session_state": {"status": "in_progress"},
        "workspace_dir": str(tmp_path / "custom-workspace"),
    }

    mock_client = MagicMock()
    mock_client.query = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)
    options = object()

    with patch("api.runner_adapter.check_prompt_injection"), \
         patch("api.runner_adapter.csip._build_options", return_value=options) as mock_build_options, \
         patch("api.runner_adapter.ClaudeSDKClient", return_value=mock_client), \
         patch("api.runner_adapter.chat_mod._collect_response", new=AsyncMock(return_value={
             "message": "next",
             "session_id": "sess-123",
             "done": False,
             "session_state": {"status": "in_progress"},
             "artifacts": [],
             "protocol_compliance": "structured",
         })):
        result = _run(chat("sess-123", "continue"))

    assert result["session_id"] == "sess-123"
    mock_build_options.assert_called_once()
    assert mock_build_options.call_args.kwargs["resume"] == "sess-123"
    assert mock_build_options.call_args.kwargs["cwd_override"] == str(tmp_path / "custom-workspace")
