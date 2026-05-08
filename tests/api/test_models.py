"""Pydantic model contracts."""

import pytest
from pydantic import ValidationError

from api.models import (
    AsyncStartRequest,
    ChatRequest,
    SessionState,
    SkillRunRequest,
    SkillRunResponse,
)


def test_skill_run_request_rejects_oversize_topic():
    with pytest.raises(ValidationError):
        SkillRunRequest(topic="x" * 4001)


def test_chat_request_rejects_oversize_feedback():
    with pytest.raises(ValidationError):
        ChatRequest(feedback="x" * 4001)


def test_async_start_request_minimal():
    req = AsyncStartRequest(topic="hello")
    assert req.topic == "hello"


def test_session_state_defaults_to_unstructured():
    state = SessionState()
    assert state.status == "unstructured"
    assert state.user_action_required == "none"
    assert state.is_final is False


def test_skill_run_response_excludes_protocol_compliance():
    """TD-002: protocol_compliance must NOT be part of the API contract."""
    schema = SkillRunResponse.model_json_schema()
    assert "protocol_compliance" not in schema["properties"]
    assert "response" not in schema["properties"]  # TD-010


def test_skill_run_response_minimal():
    resp = SkillRunResponse(session_id="abcd1234")
    assert resp.message == ""
    assert resp.done is False
    assert resp.session_state.status == "unstructured"
    assert resp.resources == []
