"""stream_turn — splits SDK output into main + thinking SSE event channels."""

from __future__ import annotations

import asyncio

import pytest

from api.chat import stream_events as se
from api.csip import StageCatalog


# ---------------------------------------------------------------------------
# Fake SDK objects — same shape collect_turn / stream_turn expect via isinstance.
# ---------------------------------------------------------------------------

class _FakeTextBlock:
    def __init__(self, text: str): self.text = text


class _FakeThinkingBlock:
    def __init__(self, text: str): self.thinking = text


class _FakeToolUseBlock:
    def __init__(self, name: str, id: str = "t1", input=None):
        self.name = name
        self.id = id
        self.input = input or {}


class _FakeToolResultBlock:
    def __init__(self, tool_use_id="t1", name="Skill", content="ok", is_error=False):
        self.tool_use_id = tool_use_id
        self.name = name
        self.content = content
        self.is_error = is_error


class _FakeAssistantMessage:
    def __init__(self, blocks: list): self.content = blocks


class _FakeResultMessage:
    def __init__(self, *, session_id="sdk-x", duration_ms=10, cost_usd=0.001, result=""):
        self.session_id = session_id
        self.duration_ms = duration_ms
        self.total_cost_usd = cost_usd
        self.result = result


class _FakeStream:
    def __init__(self, messages: list): self._messages = list(messages)

    def __aiter__(self): return self

    async def __anext__(self):
        if not self._messages:
            raise StopAsyncIteration
        return self._messages.pop(0)


class _FakeClient:
    def __init__(self, batches: list):
        self._batches = list(batches)

    async def query(self, prompt: str): pass

    def receive_response(self):
        return _FakeStream(self._batches.pop(0))


@pytest.fixture(autouse=True)
def _patch_sdk_types(monkeypatch):
    monkeypatch.setattr(se, "AssistantMessage", _FakeAssistantMessage)
    monkeypatch.setattr(se, "TextBlock", _FakeTextBlock)
    monkeypatch.setattr(se, "ThinkingBlock", _FakeThinkingBlock)
    monkeypatch.setattr(se, "ToolUseBlock", _FakeToolUseBlock)
    monkeypatch.setattr(se, "ToolResultBlock", _FakeToolResultBlock)
    monkeypatch.setattr(se, "ResultMessage", _FakeResultMessage)


def _drain(client, catalog=None, **kw):
    """Helper: collect all (channel, event) tuples."""
    catalog = catalog or StageCatalog()

    async def _run():
        events = []
        async for ch, evt in se.stream_turn(client, catalog, timeout=5, **kw):
            events.append((ch, evt))
        return events

    return _run


# ---------------------------------------------------------------------------
# Happy paths
# ---------------------------------------------------------------------------

async def test_emits_turn_start_first_and_turn_end_last():
    client = _FakeClient([[
        _FakeAssistantMessage([_FakeTextBlock(
            "ok\n[STATE: stage=s1 status=completed user_action=none]"
        )]),
        _FakeResultMessage(),
    ]])
    events = await _drain(client)()
    assert events[0][1]["event"] == "turn_start"
    assert events[-1][1]["event"] == "turn_end"


async def test_text_chunk_appears_with_marker_stripped():
    client = _FakeClient([[
        _FakeAssistantMessage([_FakeTextBlock(
            "Here is my answer.\n[STATE: stage=s1 status=completed user_action=none]"
        )]),
        _FakeResultMessage(),
    ]])
    events = await _drain(client)()
    text_events = [e for ch, e in events if ch == "main" and e["event"] == "text_chunk"]
    full = "".join(e["data"]["text"] for e in text_events)
    assert "Here is my answer." in full
    assert "[STATE:" not in full


async def test_state_event_emitted_when_marker_present():
    client = _FakeClient([[
        _FakeAssistantMessage([_FakeTextBlock(
            "done\n[STATE: stage=s1 status=completed user_action=none]"
        )]),
        _FakeResultMessage(),
    ]])
    events = await _drain(client)()
    state_events = [e for ch, e in events if e["event"] == "state"]
    assert len(state_events) == 1
    assert state_events[0]["data"]["status"] == "completed"


async def test_no_state_event_when_marker_missing():
    client = _FakeClient([[
        _FakeAssistantMessage([_FakeTextBlock("no marker here")]),
        _FakeResultMessage(),
    ]])
    events = await _drain(client)()
    assert not [e for ch, e in events if e["event"] == "state"]


async def test_thinking_block_lands_on_thinking_channel_not_main():
    client = _FakeClient([[
        _FakeAssistantMessage([
            _FakeThinkingBlock("internal reasoning"),
            _FakeTextBlock("answer\n[STATE: stage=s1 status=completed user_action=none]"),
        ]),
        _FakeResultMessage(),
    ]])
    events = await _drain(client)()
    main_types = [e["event"] for ch, e in events if ch == "main"]
    thinking_types = [e["event"] for ch, e in events if ch == "thinking"]
    assert "thinking_chunk" in thinking_types
    assert "thinking_chunk" not in main_types
    assert any(e["data"]["text"] == "internal reasoning"
               for ch, e in events if ch == "thinking")


async def test_tool_use_and_tool_result_not_emitted_on_main():
    """Tool invocations are intentionally hidden from the wire.

    The blocks are still consumed so ``skill_loaded`` tracking and the
    ``tool_use`` phase transition keep working — covered by
    ``test_skill_loaded_flag_propagates_to_turn_end`` and
    ``test_phase_event_changes_with_block_type``.
    """
    client = _FakeClient([[
        _FakeAssistantMessage([
            _FakeToolUseBlock(name="Skill", id="t1", input={"q": "x"}),
            _FakeToolResultBlock(tool_use_id="t1", name="Skill", content="answer"),
            _FakeTextBlock("done\n[STATE: stage=s1 status=completed user_action=none]"),
        ]),
        _FakeResultMessage(),
    ]])
    events = await _drain(client)()
    main_types = [e["event"] for ch, e in events if ch == "main"]
    assert "tool_use" not in main_types
    assert "tool_result" not in main_types


async def test_phase_event_changes_with_block_type():
    client = _FakeClient([[
        _FakeAssistantMessage([
            _FakeThinkingBlock("thinking..."),
            _FakeToolUseBlock(name="Skill"),
            _FakeTextBlock("ok\n[STATE: stage=s1 status=completed user_action=none]"),
        ]),
        _FakeResultMessage(),
    ]])
    events = await _drain(client)()
    phases = [e["data"]["phase"] for ch, e in events if e["event"] == "phase"]
    assert phases == ["thinking", "tool_use", "text", "finalizing"]


async def test_turn_end_includes_done_and_metadata():
    client = _FakeClient([[
        _FakeAssistantMessage([_FakeTextBlock(
            "ok\n[STATE: stage=s1 status=completed user_action=none]"
        )]),
        _FakeResultMessage(session_id="sdk-7", duration_ms=42, cost_usd=0.0123),
    ]])
    events = await _drain(client)()
    end = [e for ch, e in events if e["event"] == "turn_end"][0]
    assert end["data"]["done"] is True
    assert end["data"]["duration_ms"] == 42
    assert end["data"]["cost_usd"] == 0.0123
    assert end["data"]["sdk_session_id"] == "sdk-7"


async def test_turn_end_done_false_when_status_not_completed():
    client = _FakeClient([[
        _FakeAssistantMessage([_FakeTextBlock(
            "wip\n[STATE: stage=s1 status=in_progress user_action=none]"
        )]),
        _FakeResultMessage(),
    ]])
    events = await _drain(client)()
    end = [e for ch, e in events if e["event"] == "turn_end"][0]
    assert end["data"]["done"] is False


async def test_long_text_block_split_into_multiple_chunks(monkeypatch):
    monkeypatch.setenv("STREAM_TEXT_BLOCK_FLUSH_CHARS", "10")
    client = _FakeClient([[
        _FakeAssistantMessage([_FakeTextBlock(
            "abcdefghijklmnopqrstuvwxy\n[STATE: stage=s1 status=completed user_action=none]"
        )]),
        _FakeResultMessage(),
    ]])
    events = await _drain(client)()
    texts = [e["data"]["text"] for ch, e in events if e["event"] == "text_chunk"]
    # 25 chars + newline split into chunks of 10
    assert len(texts) >= 2


async def test_long_thinking_block_split_into_multiple_chunks(monkeypatch):
    monkeypatch.setenv("STREAM_THINKING_BLOCK_FLUSH_CHARS", "8")
    client = _FakeClient([[
        _FakeAssistantMessage([
            _FakeThinkingBlock("abcdefghijklmnopqrst"),  # 20 chars
            _FakeTextBlock("ok\n[STATE: stage=s1 status=completed user_action=none]"),
        ]),
        _FakeResultMessage(),
    ]])
    events = await _drain(client)()
    thinking_chunks = [
        e for ch, e in events if ch == "thinking" and e["event"] == "thinking_chunk"
    ]
    assert len(thinking_chunks) == 3  # 20 / 8 -> 8/8/4


async def test_path_in_text_is_sanitized():
    client = _FakeClient([[
        _FakeAssistantMessage([_FakeTextBlock(
            "see /Users/alice/secret.txt\n[STATE: stage=s1 status=completed user_action=none]"
        )]),
        _FakeResultMessage(),
    ]])
    events = await _drain(client)()
    full = "".join(
        e["data"]["text"] for ch, e in events if e["event"] == "text_chunk"
    )
    assert "/Users/alice/secret.txt" not in full


async def test_marker_retry_disabled_in_streaming_v1():
    """Streaming v1 does not implement marker retry — missing marker just yields
    no state event and turn_end.done=False. (Retry will be a separate task.)"""
    client = _FakeClient([[
        _FakeAssistantMessage([_FakeTextBlock("forgot the marker")]),
        _FakeResultMessage(),
    ]])
    events = await _drain(client)()
    assert not [e for ch, e in events if e["event"] == "state"]
    end = [e for ch, e in events if e["event"] == "turn_end"][0]
    assert end["data"]["done"] is False


async def test_skill_loaded_flag_propagates_to_turn_end():
    client = _FakeClient([[
        _FakeAssistantMessage([
            _FakeToolUseBlock(name="Skill", id="t1"),
            _FakeTextBlock("ok\n[STATE: stage=s1 status=completed user_action=none]"),
        ]),
        _FakeResultMessage(),
    ]])
    events = await _drain(client)()
    end = [e for ch, e in events if e["event"] == "turn_end"][0]
    assert end["data"]["skill_loaded"] is True


async def test_timeout_raises_when_stream_hangs():
    class _HangingStream:
        def __aiter__(self): return self
        async def __anext__(self):
            await asyncio.sleep(10)
            raise StopAsyncIteration

    class _HangingClient:
        async def query(self, prompt: str): ...
        def receive_response(self): return _HangingStream()

    with pytest.raises(asyncio.TimeoutError):
        async for _ in se.stream_turn(_HangingClient(), StageCatalog(), timeout=1):
            pass
