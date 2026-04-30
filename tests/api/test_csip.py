"""Unit tests for the CSIP protocol module."""

import pytest  # noqa: F401 — test framework marker
from unittest.mock import patch

from api.csip import (
    ALLOWED_STATUSES,
    ALLOWED_USER_ACTIONS,
    GATE_STATUSES,
    CSIP_SERVER_NAME,
    CSIP_TOOL_NAME,
    CSIP_QUALIFIED_TOOL,
    CSIP_TOOL_SCHEMA,
    _CsipCapture,
    apply_csip_args,
    _default_session_state,
    _build_options,
)


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------


def test_csip_constants_are_consistent():
    """GATE_STATUSES must be a subset of ALLOWED_STATUSES."""
    assert GATE_STATUSES.issubset(ALLOWED_STATUSES)


def test_csip_tool_name_matches_qualified():
    """CSIP_QUALIFIED_TOOL must derive from CSIP_SERVER_NAME and CSIP_TOOL_NAME."""
    assert CSIP_QUALIFIED_TOOL == f"mcp__{CSIP_SERVER_NAME}__{CSIP_TOOL_NAME}"


def test_csip_schema_required_fields():
    """CSIP_TOOL_SCHEMA must require stage_id, status, user_action_required."""
    required = CSIP_TOOL_SCHEMA.get("required", [])
    assert set(required) == {"stage_id", "status", "user_action_required"}


def test_csip_schema_status_enum_matches_allowed():
    """Schema status enum must match ALLOWED_STATUSES exactly."""
    schema_enum = set(CSIP_TOOL_SCHEMA["properties"]["status"]["enum"])
    assert schema_enum == ALLOWED_STATUSES


def test_csip_schema_action_enum_matches_allowed():
    """Schema user_action_required enum must match ALLOWED_USER_ACTIONS."""
    schema_enum = set(CSIP_TOOL_SCHEMA["properties"]["user_action_required"]["enum"])
    assert schema_enum == ALLOWED_USER_ACTIONS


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


def test_apply_csip_args_waiting_for_choice_with_gate():
    capture = _CsipCapture()
    apply_csip_args(
        capture,
        {
            "stage_id": "choose_path",
            "gate_id": "gate_choices",
            "status": "waiting_for_choice",
            "user_action_required": "choose",
        },
    )
    assert capture.validation_error is None
    assert capture.state["gate_id"] == "gate_choices"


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


def test_apply_csip_args_error_status():
    """error status is valid even without a gate."""
    capture = _CsipCapture()
    apply_csip_args(
        capture,
        {
            "stage_id": "x",
            "status": "error",
            "user_action_required": "retry",
        },
    )
    assert capture.validation_error is None
    assert capture.state["status"] == "error"


def test_apply_csip_args_optional_fields_defaults():
    """stage_label, gate_label, summary default to None."""
    capture = _CsipCapture()
    apply_csip_args(capture, {"stage_id": "x", "status": "in_progress", "user_action_required": "none"})
    assert capture.state["stage_label"] is None
    assert capture.state["gate_label"] is None
    assert capture.state["summary"] is None
    assert capture.state["blocking_reason"] is None


def test_apply_csip_args_summary_preserved():
    capture = _CsipCapture()
    apply_csip_args(
        capture,
        {"stage_id": "x", "status": "in_progress", "user_action_required": "none", "summary": "已完成初步分析"},
    )
    assert capture.state["summary"] == "已完成初步分析"


def test_apply_csip_args_artifacts_empty_list():
    """Explicit empty artifacts list should be preserved, not dropped."""
    capture = _CsipCapture()
    apply_csip_args(
        capture,
        {"stage_id": "x", "status": "in_progress", "user_action_required": "none", "artifacts": []},
    )
    assert capture.artifacts == []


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
    """waiting_for_confirmation requires gate_id."""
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
    """waiting_for_choice requires gate_id."""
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
    """Exactly one call allowed; second call sets validation_error."""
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


def test_apply_csip_args_rejects_none_status():
    capture = _CsipCapture()
    apply_csip_args(capture, {"stage_id": "x", "status": None, "user_action_required": "none"})
    assert capture.state is None
    assert capture.validation_error == "invalid_status:None"


def test_apply_csip_args_rejects_missing_stage_id():
    """stage_id is required by schema but apply_csip_args doesn't validate it directly — it just stores None."""
    capture = _CsipCapture()
    apply_csip_args(capture, {"status": "in_progress", "user_action_required": "none"})
    assert capture.validation_error is None
    assert capture.state["stage_id"] is None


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


def test_default_session_state_all_keys_present():
    """All keys from CSIP state should be present as None or defaults."""
    state = _default_session_state()
    expected_keys = {
        "stage_id", "stage_label", "gate_id", "gate_label",
        "status", "user_action_required", "blocking_reason", "summary", "is_final",
    }
    assert set(state.keys()) == expected_keys


# ---------------------------------------------------------------------------
# _build_options
# ---------------------------------------------------------------------------


def test_build_options_injects_csip_server():
    """_build_options should inject the CSIP MCP server with the capture."""
    with patch("api.csip.build_agent_options") as mock_build:
        capture = _CsipCapture()
        _build_options("myproject", capture)
        mock_build.assert_called_once()
        call_kwargs = mock_build.call_args.kwargs
        assert "extra_mcp_servers" in call_kwargs
        assert CSIP_SERVER_NAME in call_kwargs["extra_mcp_servers"]
        assert "extra_allowed_tools" in call_kwargs
        assert CSIP_QUALIFIED_TOOL in call_kwargs["extra_allowed_tools"]


def test_build_options_passes_all_parameters():
    """model, resume, cwd_override should all be forwarded to build_agent_options."""
    with patch("api.csip.build_agent_options") as mock_build:
        capture = _CsipCapture()
        _build_options("myproject", capture, model="claude-3-5", resume="sess123", cwd_override="/tmp/cwd")
        call_kwargs = mock_build.call_args.kwargs
        assert call_kwargs["project_name"] == "myproject"
        assert call_kwargs["model"] == "claude-3-5"
        assert call_kwargs["resume"] == "sess123"
        assert call_kwargs["cwd_override"] == "/tmp/cwd"


def test_build_options_model_none_allowed():
    """model=None should be passed as None, not skipped."""
    with patch("api.csip.build_agent_options") as mock_build:
        capture = _CsipCapture()
        _build_options("myproject", capture, model=None)
        call_kwargs = mock_build.call_args.kwargs
        assert call_kwargs["model"] is None


# ---------------------------------------------------------------------------
# _build_csip_server smoke test
# ---------------------------------------------------------------------------


def test_build_csip_server_returns_server():
    """Smoke test: _build_csip_server should return a non-None object without raising."""
    from api.csip import _build_csip_server
    capture = _CsipCapture()
    server = _build_csip_server(capture)
    assert server is not None