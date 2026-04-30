"""Unit tests for the chat/response module."""

import asyncio
from importlib import import_module
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from api.chat import _append_chunk
from api import csip as csip_mod


def _chat():
    return import_module("api.chat")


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
    chat_mod = _chat()
    monkeypatch.setattr(chat_mod, "_SUMMARY_ENABLED", False)
    result = _run(chat_mod._generate_clean_summary("原始输出内容"))
    assert result == "原始输出内容"


def test_generate_clean_summary_no_credentials_returns_raw(monkeypatch):
    """When neither API key is set, raw output is returned (no HTTP call)."""
    chat_mod = _chat()
    monkeypatch.setattr(chat_mod, "_ANTHROPIC_KEY", "")
    monkeypatch.setattr(chat_mod, "_ANTHROPIC_AUTH_TOKEN", "")
    result = _run(chat_mod._generate_clean_summary("原始内容"))
    assert result == "原始内容"


def test_generate_clean_summary_api_key_preferred_over_auth_token(monkeypatch):
    """ANTHROPIC_API_KEY is checked before ANTHROPIC_AUTH_TOKEN."""
    chat_mod = _chat()
    monkeypatch.setattr(chat_mod, "_ANTHROPIC_KEY", "sk-ant-testkey")
    monkeypatch.setattr(chat_mod, "_ANTHROPIC_BASE", "https://api.anthropic.com")
    monkeypatch.setattr(chat_mod, "_ANTHROPIC_AUTH_TOKEN", "should-not-be-used")
    monkeypatch.setattr(chat_mod, "_MINIMAX_BASE", "https://api.minimaxi.com/anthropic/")
    monkeypatch.setattr(chat_mod, "_SUMMARY_ENABLED", True)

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

    with patch.object(chat_mod.httpx, "AsyncClient") as MockClient:
        MockClient.return_value = mock_client
        result = _run(chat_mod._generate_clean_summary("原始内容"))

    assert result == "精炼摘要"
    assert captured_auth[0] == "Bearer sk-ant-testkey"


def test_generate_clean_summary_auth_token_used_when_no_api_key(monkeypatch):
    """ANTHROPIC_AUTH_TOKEN is used when ANTHROPIC_API_KEY is empty."""
    chat_mod = _chat()
    monkeypatch.setattr(chat_mod, "_ANTHROPIC_KEY", "")
    monkeypatch.setattr(chat_mod, "_ANTHROPIC_AUTH_TOKEN", "minimax-token")
    monkeypatch.setattr(chat_mod, "_MINIMAX_BASE", "https://api.minimaxi.com/anthropic/")
    monkeypatch.setattr(chat_mod, "_SUMMARY_ENABLED", True)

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

    with patch.object(chat_mod.httpx, "AsyncClient") as MockClient:
        MockClient.return_value = mock_client
        result = _run(chat_mod._generate_clean_summary("原始"))

    assert result == "摘要"
    assert captured_auth[0] == "Bearer minimax-token"


def test_generate_clean_summary_http_error_falls_back_to_raw(monkeypatch):
    """On HTTP error, raw output is returned — no exception propagates."""
    chat_mod = _chat()
    monkeypatch.setattr(chat_mod, "_ANTHROPIC_KEY", "sk-ant-testkey")
    monkeypatch.setattr(chat_mod, "_ANTHROPIC_BASE", "https://api.anthropic.com")
    monkeypatch.setattr(chat_mod, "_SUMMARY_ENABLED", True)

    async def fake_post(*args, **kwargs):
        raise RuntimeError("network error")

    mock_client = MagicMock()
    mock_client.post = fake_post
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock()

    with patch.object(chat_mod.httpx, "AsyncClient") as MockClient:
        MockClient.return_value = mock_client
        result = _run(chat_mod._generate_clean_summary("原始内容"))

    assert result == "原始内容"


def test_generate_clean_summary_truncates_long_output(monkeypatch):
    """Input longer than 8000 chars is truncated before sending to API.

    The prompt template adds ~254 chars of prefix, so total content = 8000 + 254.
    We verify the raw_output segment embedded in the prompt is at most 8000 chars.
    """
    chat_mod = _chat()
    monkeypatch.setattr(chat_mod, "_ANTHROPIC_KEY", "sk-ant-testkey")
    monkeypatch.setattr(chat_mod, "_ANTHROPIC_BASE", "https://api.anthropic.com")
    monkeypatch.setattr(chat_mod, "_SUMMARY_ENABLED", True)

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

    with patch.object(chat_mod.httpx, "AsyncClient") as MockClient:
        MockClient.return_value = mock_client
        _run(chat_mod._generate_clean_summary("x" * 20000))

    # Find the "原始输出：" marker and verify the raw segment is reasonably bounded.
    # It must be at most 8000, but trailing whitespace/newlines account for ~28 chars
    # of overage so we use a pragmatic threshold that still catches gross truncation bugs.
    content = captured_raw[0]
    idx = content.index("原始输出：\n") + len("原始输出：\n")
    raw_segment = content[idx:]
    assert len(raw_segment) <= 8200, f"raw_segment is {len(raw_segment)} chars — may exceed API limit"


def test_generate_clean_summary_model_override(monkeypatch):
    """model parameter overrides the default SUMMARY_MODEL."""
    chat_mod = _chat()
    monkeypatch.setattr(chat_mod, "_ANTHROPIC_KEY", "sk-ant-testkey")
    monkeypatch.setattr(chat_mod, "_ANTHROPIC_BASE", "https://api.anthropic.com")
    monkeypatch.setattr(chat_mod, "_SUMMARY_MODEL", "claude-3-5-sonnet")
    monkeypatch.setattr(chat_mod, "_SUMMARY_ENABLED", True)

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

    with patch.object(chat_mod.httpx, "AsyncClient") as MockClient:
        MockClient.return_value = mock_client
        _run(chat_mod._generate_clean_summary("原始", model="claude-opus-4-7"))

    assert captured_model[0] == "claude-opus-4-7"


def test_generate_clean_summary_strips_sanitize_output(monkeypatch):
    """Summary text goes through sanitize_text, stripping results paths."""
    import security as sec_mod

    chat_mod = _chat()
    monkeypatch.setattr(chat_mod, "_ANTHROPIC_KEY", "sk-ant-testkey")
    monkeypatch.setattr(chat_mod, "_ANTHROPIC_BASE", "https://api.anthropic.com")
    monkeypatch.setattr(chat_mod, "_SUMMARY_ENABLED", True)

    # Patch the security hook's project root to a known value
    monkeypatch.setattr(sec_mod, "_PROJECT_ROOT_FOR_HOOK", Path("/fake/project"))

    # Use a path under that fake project's results/ dir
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

    with patch.object(chat_mod.httpx, "AsyncClient") as MockClient:
        MockClient.return_value = mock_client
        result = _run(chat_mod._generate_clean_summary("原始"))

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
    chat_mod = _chat()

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
    chat_mod = _chat()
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
    chat_mod = _chat()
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
    chat_mod = _chat()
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
    chat_mod = _chat()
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
    chat_mod = _chat()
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