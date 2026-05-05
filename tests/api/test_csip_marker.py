import pytest
from api.chat import parse_state_marker, strip_marker

def test_parses_valid_marker():
    output = "好的，我开始桌面研究。\n[STATE: stage=desk_research status=in_progress user_action=none]"
    result = parse_state_marker(output)
    assert result == {
        "stage_id": "desk_research",
        "status": "in_progress",
        "user_action": "none",
        "gate_id": None,
    }

def test_parses_marker_with_gate():
    output = "[STATE: stage=desk_research status=waiting_for_confirmation user_action=confirm gate=gate_1]"
    result = parse_state_marker(output)
    assert result["status"] == "waiting_for_confirmation"
    assert result["gate_id"] == "gate_1"

def test_marker_absent_returns_none():
    output = "这是一段普通输出，没有标记"
    result = parse_state_marker(output)
    assert result is None

def test_strips_marker_from_output():
    output = "好的，研究开始。\n[STATE: stage=desk_research status=in_progress user_action=none]"
    clean = strip_marker(output)
    assert "[STATE:" not in clean
    assert "好的，研究开始。" in clean