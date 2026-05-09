"""Per-turn (batch) collection + collect_turn (with TD-006 retry).

Module under test was renamed from ``api.chat.stream`` to ``api.chat.turn``
to disambiguate from the SSE streaming path in ``stream_events``."""

import asyncio

import pytest

from api.chat import turn as stream_mod
from api.csip import StageCatalog


# ---------------------------------------------------------------------------
# Fake SDK objects — mirror the duck-typed shape collect_turn expects.
# ---------------------------------------------------------------------------

class _FakeTextBlock:
    def __init__(self, text: str):
        self.text = text


class _FakeToolUseBlock:
    def __init__(self, name: str):
        self.name = name


class _FakeAssistantMessage:
    def __init__(self, blocks: list):
        self.content = blocks


class _FakeResultMessage:
    def __init__(self, *, session_id=None, duration_ms=None, cost_usd=None, result=""):
        self.session_id = session_id
        self.duration_ms = duration_ms
        self.total_cost_usd = cost_usd
        self.result = result


class _FakeStream:
    def __init__(self, messages: list):
        self._messages = list(messages)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._messages:
            raise StopAsyncIteration
        return self._messages.pop(0)


class _FakeClient:
    """Multi-turn fake client. Each .receive_response() pulls the next batch."""

    def __init__(self, batches: list[list]):
        self._batches = list(batches)
        self.queries: list[str] = []

    async def query(self, prompt: str) -> None:
        self.queries.append(prompt)

    def receive_response(self):
        return _FakeStream(self._batches.pop(0))


@pytest.fixture(autouse=True)
def _patch_sdk_types(monkeypatch):
    """collect_turn uses isinstance() against SDK message classes — patch them."""
    monkeypatch.setattr(stream_mod, "AssistantMessage", _FakeAssistantMessage)
    monkeypatch.setattr(stream_mod, "TextBlock", _FakeTextBlock)
    monkeypatch.setattr(stream_mod, "ToolUseBlock", _FakeToolUseBlock)
    monkeypatch.setattr(stream_mod, "ResultMessage", _FakeResultMessage)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _turn(text: str, *, session_id="sdk-x", duration_ms=100, cost_usd=0.001, skill_use=False) -> list:
    """Build one turn's worth of streamed messages."""
    blocks = [_FakeTextBlock(text)]
    if skill_use:
        blocks.append(_FakeToolUseBlock("Skill"))
    return [
        _FakeAssistantMessage(blocks),
        _FakeResultMessage(
            session_id=session_id,
            duration_ms=duration_ms,
            cost_usd=cost_usd,
        ),
    ]


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_consume_stream_sanitizes_per_block_log_snippets(caplog):
    """Regression: ``[turn-text]`` / ``[turn-thinking]`` / ``[turn-tool-result]``
    log lines run BEFORE the turn-level ``sanitize_text`` at the end of the
    function. Without per-block sanitize, anything the model leaks (token,
    IP-URL, JWT, secret assignment) lands in ``logs/agent.log`` unredacted."""
    import logging

    class _Thinking:
        def __init__(self, text: str): self.thinking = text

    class _ToolResult:
        def __init__(self, content: str):
            self.content = content
            self.tool_use_id = "tu-1"
            self.is_error = False

    blocks = [
        _FakeTextBlock(
            "see http://10.0.0.5/api with token=secret-abc-xyz now\n"
            "[STATE: stage=s1 status=in_progress user_action=none]"
        ),
        _Thinking("URL is http://192.168.1.10/admin and api_key=hunter2"),
        _ToolResult("found at http://172.16.0.4/svc, password='p@ss'"),
        _FakeTextBlock(
            "wrap up [STATE: stage=s1 status=completed user_action=none]"
        ),
    ]
    client = _FakeClient([[_FakeAssistantMessage(blocks), _FakeResultMessage()]])

    # Patch the SDK isinstance targets used by ``_consume_stream`` for
    # thinking and tool-result blocks too.
    import api.chat.turn as stream_mod_inner
    original_thinking = getattr(stream_mod_inner, "ThinkingBlock", None)
    original_tool_result = getattr(stream_mod_inner, "ToolResultBlock", None)
    stream_mod_inner.ThinkingBlock = _Thinking  # type: ignore[attr-defined]
    stream_mod_inner.ToolResultBlock = _ToolResult  # type: ignore[attr-defined]

    app_logger = logging.getLogger("api.chat.turn")
    app_logger.addHandler(caplog.handler)
    app_logger.setLevel(logging.INFO)
    try:
        await stream_mod._consume_stream(client)
    finally:
        app_logger.removeHandler(caplog.handler)
        if original_thinking is not None:
            stream_mod_inner.ThinkingBlock = original_thinking  # type: ignore[attr-defined]
        if original_tool_result is not None:
            stream_mod_inner.ToolResultBlock = original_tool_result  # type: ignore[attr-defined]

    full_log = "\n".join(r.getMessage() for r in caplog.records)
    # Every secret family must be redacted in the per-block snippets.
    assert "10.0.0.5" not in full_log
    assert "192.168.1.10" not in full_log
    assert "172.16.0.4" not in full_log
    assert "secret-abc-xyz" not in full_log
    assert "hunter2" not in full_log
    assert "p@ss" not in full_log
    # And the placeholder confirms sanitize ran (not just absent by chance).
    assert "[URL]" in full_log
    assert "[REDACTED]" in full_log


@pytest.mark.asyncio
async def test_consume_stream_scans_after_strip_markers(caplog):
    """Regression: the trailing CSIP ``[STATE: ...]`` marker is the protocol
    channel between runtime and SDK and present in *every* well-formed turn.
    The exit-side ``scan_output_patterns`` must run on the marker-stripped
    text so the audit log isn't flooded with false-positive
    ``skill_manifest_leak`` hits on every turn."""
    import logging
    text = (
        "Some perfectly normal turn output. The conclusion is X.\n"
        "[STATE: stage=s1 status=completed user_action=none]"
    )
    client = _FakeClient([_turn(text)])
    audit_logger = logging.getLogger("audit")
    audit_logger.addHandler(caplog.handler)
    audit_logger.setLevel(logging.WARNING)
    try:
        await stream_mod._consume_stream(client)
    finally:
        audit_logger.removeHandler(caplog.handler)
    audit_messages = [r.getMessage() for r in caplog.records if r.name == "audit"]
    skill_manifest_hits = [m for m in audit_messages if "skill_manifest_leak" in m]
    assert not skill_manifest_hits, (
        "trailing CSIP marker must not trigger skill_manifest_leak audit; "
        f"got: {skill_manifest_hits}"
    )


@pytest.mark.asyncio
async def test_collect_turn_parses_marker_on_first_pass():
    text = "Working on it. [STATE: stage=s1 status=in_progress user_action=none]"
    client = _FakeClient([_turn(text)])
    catalog = StageCatalog(stage_labels={"s1": "First"})
    result = await stream_mod.collect_turn(client, catalog, timeout=5)  # type: ignore[arg-type]

    assert result["session_state"]["status"] == "in_progress"
    assert result["session_state"]["stage_label"] == "First"
    assert result["done"] is False
    assert result["sdk_session_id"] == "sdk-x"
    assert result["message"] == "Working on it."  # marker stripped
    assert client.queries == []  # no retry


@pytest.mark.asyncio
async def test_collect_turn_propagates_skill_loaded_flag():
    text = "Loaded. [STATE: stage=s1 status=in_progress user_action=none]"
    client = _FakeClient([_turn(text, skill_use=True)])
    result = await stream_mod.collect_turn(client, StageCatalog(), timeout=5)  # type: ignore[arg-type]
    assert result["skill_loaded"] is True


@pytest.mark.asyncio
async def test_collect_turn_dedupes_repeated_text_chunks(monkeypatch):
    """Streaming SDKs sometimes re-emit the same TextBlock — collect_turn dedups."""
    repeated = [
        _FakeAssistantMessage([_FakeTextBlock("hello")]),
        _FakeAssistantMessage([_FakeTextBlock("hello")]),  # dup
        _FakeAssistantMessage([
            _FakeTextBlock("[STATE: stage=s1 status=in_progress user_action=none]")
        ]),
        _FakeResultMessage(session_id="sdk-x", duration_ms=10, cost_usd=0.0),
    ]
    client = _FakeClient([repeated])
    result = await stream_mod.collect_turn(client, StageCatalog(), timeout=5)  # type: ignore[arg-type]
    assert result["message"].count("hello") == 1


# ---------------------------------------------------------------------------
# Retry path (TD-006)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_collect_turn_retries_when_marker_missing():
    first = _turn("I forgot the marker.", session_id="sdk-x", duration_ms=50, cost_usd=0.005)
    retry = _turn(
        "[STATE: stage=s1 status=completed user_action=none]",
        session_id="sdk-y",
        duration_ms=20,
        cost_usd=0.001,
    )
    client = _FakeClient([first, retry])
    result = await stream_mod.collect_turn(client, StageCatalog(), timeout=5)  # type: ignore[arg-type]

    assert result["session_state"]["status"] == "completed"
    assert result["done"] is True
    assert len(client.queries) == 1


@pytest.mark.asyncio
async def test_collect_turn_keeps_first_prose_after_retry():
    """The user-visible body must come from the first turn; the retry is only the marker."""
    first = _turn("Here is my analysis.", session_id="sdk-x", duration_ms=50, cost_usd=0.005)
    retry = _turn(
        "[STATE: stage=s1 status=completed user_action=none]",
        session_id="sdk-y",
        duration_ms=20,
        cost_usd=0.001,
    )
    client = _FakeClient([first, retry])
    result = await stream_mod.collect_turn(client, StageCatalog(), timeout=5)  # type: ignore[arg-type]

    assert "Here is my analysis." in result["message"]
    assert "[STATE:" not in result["message"]


@pytest.mark.asyncio
async def test_collect_turn_retry_carries_sdk_session_from_retry_when_present():
    first = _turn("forgot marker", session_id="sdk-first")
    retry = _turn(
        "[STATE: stage=s1 status=completed user_action=none]",
        session_id="sdk-retry",
    )
    client = _FakeClient([first, retry])
    result = await stream_mod.collect_turn(client, StageCatalog(), timeout=5)  # type: ignore[arg-type]
    assert result["sdk_session_id"] == "sdk-retry"


@pytest.mark.asyncio
async def test_collect_turn_retry_falls_back_to_unstructured():
    first = _turn("no marker")
    retry = _turn("still no marker")
    client = _FakeClient([first, retry])
    result = await stream_mod.collect_turn(client, StageCatalog(), timeout=5)  # type: ignore[arg-type]

    assert result["session_state"]["status"] == "unstructured"
    assert result["done"] is False


@pytest.mark.asyncio
async def test_collect_turn_skips_retry_when_disabled():
    client = _FakeClient([_turn("no marker")])
    result = await stream_mod.collect_turn(
        client, StageCatalog(), timeout=5, allow_retry=False,  # type: ignore[arg-type]
    )
    assert result["session_state"]["status"] == "unstructured"
    assert client.queries == []


# ---------------------------------------------------------------------------
# Cost / duration accounting after retry
# ---------------------------------------------------------------------------

def test_merge_retry_frame_sums_cost_and_duration():
    first = stream_mod._TurnFrame(
        text="t1", skill_loaded=False, sdk_session_id="a", duration_ms=100, cost_usd=0.5,
    )
    retry = stream_mod._TurnFrame(
        text="t2", skill_loaded=False, sdk_session_id="b", duration_ms=50, cost_usd=0.2,
    )
    merged = stream_mod._merge_retry_frame(first, retry)
    assert merged.duration_ms == 150
    assert merged.cost_usd == pytest.approx(0.7)
    assert merged.sdk_session_id == "b"


def test_merge_retry_frame_preserves_first_session_when_retry_missing_it():
    first = stream_mod._TurnFrame(
        text="t1", skill_loaded=False, sdk_session_id="a", duration_ms=100, cost_usd=0.1,
    )
    retry = stream_mod._TurnFrame(
        text="t2", skill_loaded=False, sdk_session_id=None, duration_ms=None, cost_usd=None,
    )
    merged = stream_mod._merge_retry_frame(first, retry)
    assert merged.sdk_session_id == "a"
    assert merged.duration_ms == 100
    assert merged.cost_usd == pytest.approx(0.1)


def test_merge_retry_frame_returns_none_for_both_none():
    first = stream_mod._TurnFrame(
        text="", skill_loaded=False, sdk_session_id=None, duration_ms=None, cost_usd=None,
    )
    retry = stream_mod._TurnFrame(
        text="", skill_loaded=False, sdk_session_id=None, duration_ms=None, cost_usd=None,
    )
    merged = stream_mod._merge_retry_frame(first, retry)
    assert merged.duration_ms is None
    assert merged.cost_usd is None


# ---------------------------------------------------------------------------
# Timeout
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_collect_turn_raises_timeout_when_stream_hangs(monkeypatch):
    class _HangingStream:
        def __aiter__(self): return self
        async def __anext__(self):
            await asyncio.sleep(10)
            raise StopAsyncIteration

    class _HangingClient:
        async def query(self, prompt: str) -> None: ...
        def receive_response(self): return _HangingStream()

    with pytest.raises(asyncio.TimeoutError):
        await stream_mod.collect_turn(_HangingClient(), StageCatalog(), timeout=1)  # type: ignore[arg-type]
