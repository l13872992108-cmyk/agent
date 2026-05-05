"""Unit tests for the chat/response module."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api.chat import _append_chunk, _collect_response, _generate_clean_summary
from api import csip as csip_mod


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# ---------------------------------------------------------------------------
# _append_chunk
# ---------------------------------------------------------------------------


def test_append_chunk_dedupes_consecutive_repeats():
    chunks = []
    _append_chunk(chunks, "hello")
    _append_chunk(chunks, "hello")
    _append_chunk(chunks, "world")
    assert chunks == ["hello", "world"]


def test_append_chunk_skips_empty():
    chunks = []
    _append_chunk(chunks, "")
    _append_chunk(chunks, "   \n  ")
    assert chunks == []


def test_append_chunk_strips_trailing_whitespace():
    chunks = []
    _append_chunk(chunks, "hello  \n  ")
    assert chunks == ["hello"]


def test_append_chunk_allows_duplicate_after_intervening():
    chunks = []
    _append_chunk(chunks, "a")
    _append_chunk(chunks, "b")
    _append_chunk(chunks, "a")
    assert chunks == ["a", "b", "a"]


def test_append_chunk_whitespace_only_skipped():
    chunks = []
    _append_chunk(chunks, "a")
    _append_chunk(chunks, "   ")
    _append_chunk(chunks, "b")
    assert chunks == ["a", "b"]


# ---------------------------------------------------------------------------
# _generate_clean_summary
# ---------------------------------------------------------------------------


def test_generate_clean_summary_disabled_returns_raw(monkeypatch):
    """When SUMMARY_ENABLED is false, raw output is returned without any HTTP call."""
    import api.chat as chat_mod
    config = chat_mod.SummaryConfig(api_key="", auth_token="", timeout=-1)
    result = _run(chat_mod._generate_clean_summary("原始输出内容", config=config))
    assert result == "原始输出内容"


def test_generate_clean_summary_no_credentials_returns_raw(monkeypatch):
    """When neither API key is set, raw output is returned (no HTTP call)."""
    import api.chat as chat_mod
    config = chat_mod.SummaryConfig(api_key="", auth_token="", timeout=30)
    result = _run(chat_mod._generate_clean_summary("原始内容", config=config))
    assert result == "原始内容"


def test_generate_clean_summary_api_key_preferred_over_auth_token(monkeypatch):
    """api_key is checked before auth_token."""
    import api.chat as chat_mod

    captured_auth = []
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()
    mock_resp.json.return_value = {"content": [{"type": "text", "text": "精炼摘要"}]}

    async def fake_post(*args, **kwargs):
        captured_auth.append(kwargs.get("headers", {}).get("Authorization"))
        return mock_resp

    mock_client = MagicMock()
    mock_client.post = fake_post
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock()

    config = chat_mod.SummaryConfig(
        api_key="sk-ant-testkey",
        auth_token="should-not-be-used",
        base_url="https://api.anthropic.com",
        timeout=30,
    )

    with patch.object(chat_mod.httpx, "AsyncClient") as MockClient:
        MockClient.return_value = mock_client
        result = _run(chat_mod._generate_clean_summary("原始内容", config=config))

    assert result == "精炼摘要"
    assert captured_auth[0] == "Bearer sk-ant-testkey"


def test_generate_clean_summary_auth_token_used_when_no_api_key(monkeypatch):
    """auth_token is used when api_key is empty."""
    import api.chat as chat_mod

    captured_auth = []
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()
    mock_resp.json.return_value = {"content": [{"type": "text", "text": "摘要"}]}

    async def fake_post(*args, **kwargs):
        captured_auth.append(kwargs.get("headers", {}).get("Authorization"))
        return mock_resp

    mock_client = MagicMock()
    mock_client.post = fake_post
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock()

    config = chat_mod.SummaryConfig(
        api_key="",
        auth_token="minimax-token",
        base_url="https://api.minimaxi.com/anthropic/",
        timeout=30,
    )

    with patch.object(chat_mod.httpx, "AsyncClient") as MockClient:
        MockClient.return_value = mock_client
        result = _run(chat_mod._generate_clean_summary("原始", config=config))

    assert result == "摘要"
    assert captured_auth[0] == "Bearer minimax-token"


def test_generate_clean_summary_http_error_falls_back_to_raw(monkeypatch):
    """On HTTP error, raw output is returned — no exception propagates."""
    import api.chat as chat_mod

    async def fake_post(*args, **kwargs):
        raise RuntimeError("network error")

    mock_client = MagicMock()
    mock_client.post = fake_post
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock()

    config = chat_mod.SummaryConfig(
        api_key="sk-ant-testkey",
        base_url="https://api.anthropic.com",
        timeout=30,
    )

    with patch.object(chat_mod.httpx, "AsyncClient") as MockClient:
        MockClient.return_value = mock_client
        result = _run(chat_mod._generate_clean_summary("原始内容", config=config))

    assert result == "原始内容"


def test_generate_clean_summary_truncates_long_output(monkeypatch):
    """Input longer than 8000 chars is truncated before sending to API."""
    import api.chat as chat_mod

    captured_raw = []
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()
    mock_resp.json.return_value = {"content": [{"type": "text", "text": "摘要"}]}

    async def fake_post(*args, **kwargs):
        captured_raw.append(kwargs.get("json", {}).get("messages", [{}])[0].get("content", ""))
        return mock_resp

    mock_client = MagicMock()
    mock_client.post = fake_post
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock()

    config = chat_mod.SummaryConfig(
        api_key="sk-ant-testkey",
        base_url="https://api.anthropic.com",
        timeout=30,
    )

    with patch.object(chat_mod.httpx, "AsyncClient") as MockClient:
        MockClient.return_value = mock_client
        _run(chat_mod._generate_clean_summary("x" * 20000, config=config))

    content = captured_raw[0]
    idx = content.index("原始输出：\n") + len("原始输出：\n")
    raw_segment = content[idx:]
    assert len(raw_segment) <= 8200, f"raw_segment is {len(raw_segment)} chars — may exceed API limit"


def test_generate_clean_summary_model_override(monkeypatch):
    """model parameter overrides the SummaryConfig model."""
    import api.chat as chat_mod

    captured_model = []
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()
    mock_resp.json.return_value = {"content": [{"type": "text", "text": "摘要"}]}

    async def fake_post(*args, **kwargs):
        captured_model.append(kwargs.get("json", {}).get("model"))
        return mock_resp

    mock_client = MagicMock()
    mock_client.post = fake_post
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock()

    config = chat_mod.SummaryConfig(
        api_key="sk-ant-testkey",
        base_url="https://api.anthropic.com",
        model="claude-3-5-sonnet",
        timeout=30,
    )

    with patch.object(chat_mod.httpx, "AsyncClient") as MockClient:
        MockClient.return_value = mock_client
        _run(chat_mod._generate_clean_summary("原始", model="claude-opus-4-7", config=config))

    assert captured_model[0] == "claude-opus-4-7"


def test_generate_clean_summary_strips_sanitize_output(monkeypatch):
    """Summary text goes through sanitize_text, stripping results paths."""
    import security as sec_mod

    import api.chat as chat_mod

    # Patch the security hook's project root to a known value
    monkeypatch.setattr(sec_mod, "_PROJECT_ROOT_FOR_HOOK", Path("/fake/project"))

    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()
    mock_resp.json.return_value = {
        "content": [{"type": "text", "text": "完成！结果路径：/fake/project/results/sess_abc/output.md"}]
    }

    async def fake_post(*args, **kwargs):
        return mock_resp

    mock_client = MagicMock()
    mock_client.post = fake_post
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock()

    config = chat_mod.SummaryConfig(
        api_key="sk-ant-testkey",
        base_url="https://api.anthropic.com",
        timeout=30,
    )

    with patch.object(chat_mod.httpx, "AsyncClient") as MockClient:
        MockClient.return_value = mock_client
        result = _run(chat_mod._generate_clean_summary("原始", config=config))

    assert "results/" not in result


# ---------------------------------------------------------------------------
# _collect_response
# ---------------------------------------------------------------------------


def _result_msg(session_id, result_text, duration_ms=100, cost=0.001):
    from claude_agent_sdk import ResultMessage
    return ResultMessage(
        subtype="result",
        duration_ms=duration_ms,
        duration_api_ms=50,
        is_error=False,
        num_turns=1,
        session_id=session_id,
        result=result_text,
        total_cost_usd=cost,
    )


def test_collect_response_structured_session(monkeypatch):
    """Valid CSIP capture → protocol_compliance='structured' and done=True."""
    import api.chat as chat_mod

    capture = csip_mod._CsipCapture()
    csip_mod.apply_csip_args(capture, {
        "stage_id": "final",
        "status": "completed",
        "user_action_required": "none",
    })

    async def mock_messages():
        from claude_agent_sdk import AssistantMessage, TextBlock
        yield AssistantMessage(content=[TextBlock(text="报告已完成。")], model="claude-3-5")
        yield _result_msg("sess_abc", "报告已完成。", duration_ms=5000, cost=0.01)

    mock_client = MagicMock()
    mock_client.receive_response = mock_messages

    result = _run(chat_mod._collect_response(mock_client, capture))

    assert result["session_id"] == "sess_abc"
    assert result["done"] is True
    assert result["protocol_compliance"] == "structured"


def test_collect_response_unstructured_fallback(monkeypatch):
    """No CSIP call → protocol_compliance='unstructured'."""
    import api.chat as chat_mod
    capture = csip_mod._CsipCapture()

    async def mock_messages():
        from claude_agent_sdk import AssistantMessage, TextBlock
        yield AssistantMessage(content=[TextBlock(text="hello world")], model="claude-3-5")
        yield _result_msg(None, "hello world")

    mock_client = MagicMock()
    mock_client.receive_response = mock_messages

    result = _run(chat_mod._collect_response(mock_client, capture))

    assert result["protocol_compliance"] == "unstructured"
    assert result["done"] is False


def test_collect_response_validation_error_is_unstructured(monkeypatch):
    """CSIP validation failure degrades to unstructured."""
    import api.chat as chat_mod
    capture = csip_mod._CsipCapture()
    csip_mod.apply_csip_args(capture, {
        "stage_id": "x",
        "status": "invalid_status_value",
        "user_action_required": "none",
    })
    assert capture.validation_error is not None

    async def mock_messages():
        yield _result_msg("s1", "output", duration_ms=100, cost=0.001)

    mock_client = MagicMock()
    mock_client.receive_response = mock_messages

    result = _run(chat_mod._collect_response(mock_client, capture))

    assert result["protocol_compliance"] == "unstructured"


def test_collect_response_no_result_message_session_id_none(monkeypatch):
    """If no ResultMessage is emitted, session_id is None."""
    import api.chat as chat_mod
    capture = csip_mod._CsipCapture()

    async def mock_messages():
        from claude_agent_sdk import AssistantMessage, TextBlock
        yield AssistantMessage(content=[TextBlock(text="thinking...")], model="claude-3-5")

    mock_client = MagicMock()
    mock_client.receive_response = mock_messages

    result = _run(chat_mod._collect_response(mock_client, capture))

    assert result["session_id"] is None
    assert result["done"] is False


def test_collect_response_skill_loaded_flag(monkeypatch):
    """skill_loaded is True when a Skill tool call is observed."""
    import api.chat as chat_mod
    capture = csip_mod._CsipCapture()

    async def mock_messages():
        from claude_agent_sdk import AssistantMessage, ToolUseBlock
        yield AssistantMessage(
            content=[ToolUseBlock(id="t1", name="Skill", input={"skill": "datavibe"})],
            model="claude-3-5",
        )
        yield _result_msg("s2", "done", duration_ms=1000, cost=0.005)

    mock_client = MagicMock()
    mock_client.receive_response = mock_messages

    result = _run(chat_mod._collect_response(mock_client, capture))

    assert result["skill_loaded"] is True


def test_collect_response_waiting_for_confirmation_not_done(monkeypatch):
    """status=waiting_for_confirmation → done is False."""
    import api.chat as chat_mod
    capture = csip_mod._CsipCapture()
    csip_mod.apply_csip_args(capture, {
        "stage_id": "outline_review",
        "gate_id": "gate_1",
        "status": "waiting_for_confirmation",
        "user_action_required": "confirm",
    })

    async def mock_messages():
        yield _result_msg("s3", "请确认大纲", duration_ms=3000, cost=0.003)

    mock_client = MagicMock()
    mock_client.receive_response = mock_messages

    result = _run(chat_mod._collect_response(mock_client, capture))

    assert result["done"] is False
    assert result["protocol_compliance"] == "structured"


def test_collect_response_timeout_raises_timeout_error(monkeypatch):
    """When receive_response hangs beyond timeout, TimeoutError propagates to caller.

    Callers (run_skill, chat) are responsible for handling TimeoutError appropriately.
    """
    import api.chat as chat_mod
    capture = csip_mod._CsipCapture()

    # Stream some TextBlock before hanging
    async def mock_messages():
        from claude_agent_sdk import AssistantMessage, TextBlock
        yield AssistantMessage(content=[TextBlock(text="部分输出...")], model="claude-3-5")
        await asyncio.sleep(999)  # simulates hang
        yield _result_msg("sess_abc", "完整输出", duration_ms=100, cost=0.001)

    mock_client = MagicMock()
    mock_client.receive_response = mock_messages

    # Very short timeout (1 second) to trigger fast
    # TimeoutError is raised rather than returned as a dict
    with pytest.raises(TimeoutError):
        _run(chat_mod._collect_response(mock_client, capture, timeout=1))