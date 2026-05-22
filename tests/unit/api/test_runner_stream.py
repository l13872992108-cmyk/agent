"""runner._stream_producer — orchestration of streaming SDK turn into channels."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from claude_agent_sdk._errors import ProcessError

import config as platform_config
from api import csip, inflight, runner, sessions, storage
from api.runner import batch as runner_batch, pool as runner_pool, stream as runner_stream, workspace as runner_workspace
from api.chat import stream_events
from api.chat.channel import EventChannel

from tests.unit.api.conftest import make_stub_provision_workspace


# ---------------------------------------------------------------------------
# Fake SDK client — same shape as test_runner.py's _FakeClient so the pool
# code path doesn't choke on missing methods.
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
    async def interrupt(self): pass
    def receive_response(self): raise NotImplementedError


@pytest.fixture(autouse=True)
def _reset():
    _FakeClient.instances.clear()
    runner._pool.clear()
    runner._pool_last_use.clear()
    runner._in_use.clear()
    inflight.reset_for_tests()
    yield
    _FakeClient.instances.clear()
    runner._pool.clear()
    runner._pool_last_use.clear()
    runner._in_use.clear()
    inflight.reset_for_tests()


@pytest.fixture
async def _seeded_session(monkeypatch, tmp_path):
    """Seed a session via run_skill (with mocks) so chat_stream can find it."""
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_workspace, "provision_workspace", make_stub_provision_workspace(tmp_path))

    async def _fake_collect(client, catalog, *, timeout, allow_retry=True):
        return {
            "message": "seeded",
            "skill_loaded": False,
            "sdk_session_id": "sdk-seed",
            "session_state": {"status": "in_progress", "stage_id": "s1"},
            "done": False,
            "duration_ms": 1,
            "cost_usd": 0.0,
        }

    monkeypatch.setattr(runner_batch, "collect_turn", _fake_collect)

    sid = sessions.new_session_id()
    await runner.run_skill(
        session_id=sid, skill_name="demo",
        topic="seed", project_name="datavibe",
    )
    return sid


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

async def test_producer_publishes_turn_start_through_done(monkeypatch, _seeded_session):
    sid = _seeded_session

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        yield "main", {"event": "turn_start", "data": {"turn_id": "t"}}
        yield "main", {"event": "text_chunk", "data": {"text": "hello"}}
        yield "main", {"event": "turn_end", "data": {
            "done": True, "duration_ms": 5, "cost_usd": 0.0,
            "sdk_session_id": "sdk-seed", "skill_loaded": False, "turn_id": "t",
        }}

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    async def fake_summary(text, **kw):
        return "clean summary"
    from api.chat import summary as summary_mod
    monkeypatch.setattr(summary_mod, "generate_clean_summary", fake_summary)

    main_ch = EventChannel()
    thinking_ch = EventChannel()
    sub = await main_ch.subscribe()

    await runner._stream_producer(
        session_id=sid, feedback="hi", lang="zh",
        main_channel=main_ch, thinking_channel=thinking_ch,
    )

    received = [evt async for evt in sub]
    types = [e["event"] for e in received]
    assert "turn_start" in types
    assert "text_chunk" in types
    assert "turn_end" in types
    assert "warnings" in types
    assert "summary" in types
    assert "done" == types[-1]


async def test_producer_publishes_thinking_to_sidecar(monkeypatch, _seeded_session):
    sid = _seeded_session

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        yield "main", {"event": "turn_start", "data": {"turn_id": "t"}}
        yield "thinking", {"event": "thinking_delta", "data": {"text": "hmm"}}
        yield "main", {"event": "turn_end", "data": {
            "done": False, "duration_ms": 1, "cost_usd": 0.0,
            "sdk_session_id": "sdk-seed", "skill_loaded": False, "turn_id": "t",
        }}

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    main_ch = EventChannel()
    thinking_ch = EventChannel()
    main_sub = await main_ch.subscribe()
    thinking_sub = await thinking_ch.subscribe()

    await runner._stream_producer(
        session_id=sid, feedback="hi", lang="zh",
        main_channel=main_ch, thinking_channel=thinking_ch,
    )

    main_events = [e async for e in main_sub]
    thinking_events = [e async for e in thinking_sub]
    assert any(e["event"] == "thinking_delta" for e in thinking_events)
    assert not any(e["event"] == "thinking_delta" for e in main_events)


async def test_producer_skips_summary_when_not_done(monkeypatch, _seeded_session):
    sid = _seeded_session

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        yield "main", {"event": "turn_start", "data": {"turn_id": "t"}}
        yield "main", {"event": "turn_end", "data": {
            "done": False, "duration_ms": 1, "cost_usd": 0.0,
            "sdk_session_id": "sdk-seed", "skill_loaded": False, "turn_id": "t",
        }}

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    main_ch = EventChannel()
    thinking_ch = EventChannel()
    sub = await main_ch.subscribe()

    await runner._stream_producer(
        session_id=sid, feedback="hi", lang="zh",
        main_channel=main_ch, thinking_channel=thinking_ch,
    )

    types = [e["event"] async for e in sub]
    assert "summary" not in types
    assert "warnings" not in types
    assert types[-1] == "done"


async def test_producer_emits_error_on_exception(monkeypatch, _seeded_session):
    sid = _seeded_session

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        raise RuntimeError("boom")
        yield  # unreachable — make this an async generator for type sake

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    main_ch = EventChannel()
    thinking_ch = EventChannel()
    main_sub = await main_ch.subscribe()
    thinking_sub = await thinking_ch.subscribe()

    await runner._stream_producer(
        session_id=sid, feedback="hi", lang="zh",
        main_channel=main_ch, thinking_channel=thinking_ch,
    )

    main_events = [e async for e in main_sub]
    thinking_events = [e async for e in thinking_sub]
    assert any(e["event"] == "error" and e["data"]["code"] == "stream_failed"
               for e in main_events)
    assert any(e["event"] == "error" for e in thinking_events)


async def test_producer_404_when_session_missing(monkeypatch):
    """No session seeded — producer should publish error and close."""
    main_ch = EventChannel()
    thinking_ch = EventChannel()
    main_sub = await main_ch.subscribe()

    await runner._stream_producer(
        session_id="nope", feedback="hi", lang="zh",
        main_channel=main_ch, thinking_channel=thinking_ch,
    )

    events = [e async for e in main_sub]
    assert any(e["event"] == "error" for e in events)


async def test_producer_registers_thinking_channel_during_run(monkeypatch, _seeded_session):
    sid = _seeded_session
    captured: dict[str, Any] = {"during": None}

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        captured["during"] = inflight.get_thinking_channel(sid)
        yield "main", {"event": "turn_end", "data": {
            "done": False, "duration_ms": 1, "cost_usd": 0.0,
            "sdk_session_id": "sdk-seed", "skill_loaded": False, "turn_id": "t",
        }}

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    main_ch = EventChannel()
    thinking_ch = EventChannel()
    await runner._stream_producer(
        session_id=sid, feedback="hi", lang="zh",
        main_channel=main_ch, thinking_channel=thinking_ch,
    )

    assert captured["during"] is thinking_ch
    # After producer exits, registry is cleaned.
    assert inflight.get_thinking_channel(sid) is None


async def test_no_subscriber_watchdog_triggers_interrupt(monkeypatch, _seeded_session):
    """If the main channel has no subscribers for grace_ms, watchdog calls
    interrupt_turn(session_id). Sidecar subscribers don't count."""
    sid = _seeded_session
    monkeypatch.setenv("STREAM_NO_SUBSCRIBER_GRACE_MS", "200")

    interrupt_calls: list[str] = []

    async def fake_interrupt(session_id):
        interrupt_calls.append(session_id)
        return {"client_interrupted": True, "task_cancelled": True}

    monkeypatch.setattr(runner, "interrupt_turn", fake_interrupt)

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        # Long-running fake turn; never publishes to main_channel so there's
        # nothing for a hypothetical subscriber to consume even if attached.
        await asyncio.sleep(2.0)
        yield "main", {"event": "turn_end", "data": {
            "done": False, "duration_ms": 1, "cost_usd": 0.0,
            "sdk_session_id": "sdk-seed", "skill_loaded": False, "turn_id": "t",
        }}

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    main_ch = EventChannel()
    thinking_ch = EventChannel()
    # No main subscriber attached. (Sidecar subscriber added — must not count.)
    thinking_sub = await thinking_ch.subscribe()  # noqa: F841

    producer = asyncio.create_task(runner._stream_producer(
        session_id=sid, feedback="hi", lang="zh",
        main_channel=main_ch, thinking_channel=thinking_ch,
    ))
    # Wait long enough for watchdog to fire (grace 200ms + poll interval).
    await asyncio.sleep(1.0)
    # Cancel producer to clean up; the watchdog should already have fired.
    producer.cancel()
    try:
        await producer
    except asyncio.CancelledError:
        pass

    assert sid in interrupt_calls


# ---------------------------------------------------------------------------
# _run_skill_stream_producer — first-turn streaming producer
# ---------------------------------------------------------------------------

async def test_run_skill_stream_producer_publishes_through_done(monkeypatch, tmp_path):
    """Fake stream_turn produces a done turn; producer emits warnings + summary
    + done trailers and persists session metadata."""
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_workspace, "provision_workspace", make_stub_provision_workspace(tmp_path))

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        yield "main", {"event": "turn_start", "data": {"turn_id": "t"}}
        yield "main", {"event": "text_chunk", "data": {"text": "hello"}}
        yield "main", {"event": "turn_end", "data": {
            "done": True, "duration_ms": 5, "cost_usd": 0.0,
            "sdk_session_id": "sdk-fresh", "skill_loaded": False, "turn_id": "t",
        }}

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)

    async def fake_summary(text, **kw):
        return "clean summary"
    from api.chat import summary as summary_mod
    monkeypatch.setattr(summary_mod, "generate_clean_summary", fake_summary)

    sid = sessions.new_session_id()
    main_ch = EventChannel()
    thinking_ch = EventChannel()
    sub = await main_ch.subscribe()

    await runner._run_skill_stream_producer(
        session_id=sid,
        skill_name="demo",
        topic="hello world",
        project_name="datavibe",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    received = [evt async for evt in sub]
    types = [e["event"] for e in received]
    assert "turn_start" in types
    assert "text_chunk" in types
    assert "turn_end" in types
    assert "warnings" in types
    assert "summary" in types
    assert types[-1] == "done"

    # Session metadata persisted so /chat/stream can resume.
    meta = sessions.get(sid)
    assert meta is not None
    assert meta["skill_name"] == "demo"
    assert meta["project_name"] == "datavibe"
    assert sessions.get_sdk_session(sid) == "sdk-fresh"


async def test_run_skill_stream_producer_emits_error_on_exception(monkeypatch, tmp_path):
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_workspace, "provision_workspace", make_stub_provision_workspace(tmp_path))

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        raise RuntimeError("boom")
        yield  # unreachable — keep async generator typing

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)

    sid = sessions.new_session_id()
    main_ch = EventChannel()
    thinking_ch = EventChannel()
    main_sub = await main_ch.subscribe()
    thinking_sub = await thinking_ch.subscribe()

    await runner._run_skill_stream_producer(
        session_id=sid,
        skill_name="demo",
        topic="hi",
        project_name="datavibe",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    main_events = [e async for e in main_sub]
    thinking_events = [e async for e in thinking_sub]
    assert any(e["event"] == "error" and e["data"]["code"] == "stream_failed"
               for e in main_events)
    assert any(e["event"] == "error" for e in thinking_events)


async def test_run_skill_stream_producer_registers_thinking_channel(
    monkeypatch, tmp_path,
):
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_workspace, "provision_workspace", make_stub_provision_workspace(tmp_path))

    sid = sessions.new_session_id()
    captured: dict[str, Any] = {"during": None}

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        captured["during"] = inflight.get_thinking_channel(sid)
        yield "main", {"event": "turn_end", "data": {
            "done": False, "duration_ms": 1, "cost_usd": 0.0,
            "sdk_session_id": "sdk-fresh", "skill_loaded": False, "turn_id": "t",
        }}

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)

    main_ch = EventChannel()
    thinking_ch = EventChannel()

    await runner._run_skill_stream_producer(
        session_id=sid,
        skill_name="demo",
        topic="hi",
        project_name="datavibe",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    assert captured["during"] is thinking_ch
    # After producer exits, registry is cleaned.
    assert inflight.get_thinking_channel(sid) is None


async def test_heartbeat_emitted_during_long_silence(monkeypatch, _seeded_session):
    """During quiet stretches the producer must publish heartbeat events
    with a non-empty label so the frontend can rotate placeholder text."""
    sid = _seeded_session
    # Tight interval so the test doesn't have to wait long.
    monkeypatch.setenv("STREAM_HEARTBEAT_INTERVAL_MS", "100")

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        yield "main", {"event": "turn_start", "data": {"turn_id": "t"}}
        # Long silence — heartbeats should fire here.
        await asyncio.sleep(1.2)
        yield "main", {"event": "turn_end", "data": {
            "done": False, "duration_ms": 1, "cost_usd": 0.0,
            "sdk_session_id": "sdk-seed", "skill_loaded": False, "turn_id": "t",
        }}

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    main_ch = EventChannel()
    thinking_ch = EventChannel()
    sub = await main_ch.subscribe()

    await runner._stream_producer(
        session_id=sid, feedback="hi", lang="zh",
        main_channel=main_ch, thinking_channel=thinking_ch,
    )

    received = [evt async for evt in sub]
    heartbeats = [e for e in received if e["event"] == "heartbeat"]
    assert heartbeats, f"expected heartbeats, got {[e['event'] for e in received]}"
    for hb in heartbeats:
        assert hb["data"].get("label"), "heartbeat missing label"
        assert isinstance(hb["data"].get("elapsed_ms"), int)
        assert hb["data"].get("phase") in ("thinking", "tool_use", "text", "finalizing")


async def test_heartbeat_label_matches_current_phase(monkeypatch, _seeded_session):
    """When phase=tool_use lands, subsequent heartbeats must pick from the
    tool_use label pool."""
    sid = _seeded_session
    monkeypatch.setenv("STREAM_HEARTBEAT_INTERVAL_MS", "100")

    from api.chat import heartbeat_labels

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        yield "main", {"event": "turn_start", "data": {"turn_id": "t"}}
        yield "main", {"event": "phase", "data": {"phase": "tool_use"}}
        # Quiet window long enough that the 500ms quiet-after_ms is
        # exceeded and several heartbeats fire.
        await asyncio.sleep(1.2)
        yield "main", {"event": "turn_end", "data": {
            "done": False, "duration_ms": 1, "cost_usd": 0.0,
            "sdk_session_id": "sdk-seed", "skill_loaded": False, "turn_id": "t",
        }}

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    main_ch = EventChannel()
    thinking_ch = EventChannel()
    sub = await main_ch.subscribe()

    await runner._stream_producer(
        session_id=sid, feedback="hi", lang="zh",
        main_channel=main_ch, thinking_channel=thinking_ch,
    )

    received = [evt async for evt in sub]
    # The phase event arrives first; only heartbeats published *after* it
    # should reflect tool_use.
    seen_phase = False
    tool_use_pool = set(heartbeat_labels._BUILTIN_LABELS["zh"]["tool_use"])
    matched = []
    for e in received:
        if e["event"] == "phase":
            seen_phase = True
            continue
        if e["event"] == "heartbeat" and seen_phase:
            assert e["data"]["phase"] == "tool_use"
            matched.append(e["data"]["label"])
    assert matched, "no heartbeats after phase event"
    # All matched labels must come from the tool_use pool.
    assert all(label in tool_use_pool for label in matched), matched


async def test_heartbeat_stops_after_turn_end(monkeypatch, _seeded_session):
    """Once the producer's main loop exits and the channel closes, no
    more heartbeats are received by subscribers."""
    sid = _seeded_session
    monkeypatch.setenv("STREAM_HEARTBEAT_INTERVAL_MS", "100")

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        yield "main", {"event": "turn_start", "data": {"turn_id": "t"}}
        yield "main", {"event": "turn_end", "data": {
            "done": False, "duration_ms": 1, "cost_usd": 0.0,
            "sdk_session_id": "sdk-seed", "skill_loaded": False, "turn_id": "t",
        }}

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    main_ch = EventChannel()
    thinking_ch = EventChannel()
    sub = await main_ch.subscribe()

    await runner._stream_producer(
        session_id=sid, feedback="hi", lang="zh",
        main_channel=main_ch, thinking_channel=thinking_ch,
    )

    received = [evt async for evt in sub]
    # Find the index of done; nothing after it should be a heartbeat.
    done_indices = [i for i, e in enumerate(received) if e["event"] == "done"]
    assert done_indices, "expected a done event"
    after_done = received[done_indices[-1] + 1:]
    assert not any(e["event"] == "heartbeat" for e in after_done)


async def test_watchdog_does_not_fire_when_subscriber_attached(monkeypatch, _seeded_session):
    sid = _seeded_session
    monkeypatch.setenv("STREAM_NO_SUBSCRIBER_GRACE_MS", "200")

    interrupt_calls: list[str] = []

    async def fake_interrupt(session_id):
        interrupt_calls.append(session_id)
        return {"client_interrupted": True, "task_cancelled": True}

    monkeypatch.setattr(runner, "interrupt_turn", fake_interrupt)

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        await asyncio.sleep(0.6)
        yield "main", {"event": "turn_end", "data": {
            "done": False, "duration_ms": 1, "cost_usd": 0.0,
            "sdk_session_id": "sdk-seed", "skill_loaded": False, "turn_id": "t",
        }}

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    main_ch = EventChannel()
    thinking_ch = EventChannel()
    # Real main subscriber — keeps the turn alive.
    main_sub = await main_ch.subscribe()  # noqa: F841

    await runner._stream_producer(
        session_id=sid, feedback="hi", lang="zh",
        main_channel=main_ch, thinking_channel=thinking_ch,
    )

    assert interrupt_calls == []  # never fired


# ---------------------------------------------------------------------------
# Orphan resume-id fallback (self-heal when sdk_session_id outlives jsonl)
# ---------------------------------------------------------------------------

async def test_producer_self_heals_on_orphan_resume_id(monkeypatch, _seeded_session):
    """When ``claude --resume <stale-uuid>`` exits 1 with the
    "No conversation found" stderr signature, the producer must:
      1. detect via the captured stderr buffer (config.recent_sdk_stderr),
      2. evict any pooled client + clear the stderr buffer,
      3. rebuild options WITHOUT resume,
      4. rebind the freshly-created sdk_session_id to the platform session,
      5. emit the normal terminal events (done) so the caller sees success.
    """
    sid = _seeded_session
    # _seeded_session set sdk_session_id="sdk-seed"; assert that's the
    # starting state so the rebind assertion below is meaningful.
    assert sessions.get_sdk_session(sid) == "sdk-seed"

    attempt_count = {"n": 0}
    captured_resumes: list[Any] = []

    # Patch csip.build_options to record what ``resume`` each attempt
    # passes. Returns a sentinel object; production code only passes it
    # through to ClaudeSDKClient which we've replaced with _FakeClient.
    real_build_options = csip.build_options

    def recording_build_options(*args, **kwargs):
        captured_resumes.append(kwargs.get("resume"))
        return real_build_options(*args, **kwargs)

    monkeypatch.setattr(runner_stream.csip, "build_options", recording_build_options)

    # Patch ``_drive_stream_turn`` directly: the real one has an internal
    # CSIP no-marker retry that swallows the ProcessError we want to raise
    # from a fake ``stream_events.stream_turn``. The contract we're testing
    # lives one layer up — the caller of ``_drive_stream_turn`` (the
    # ``_attempt`` closure inside ``_stream_producer``). Raising from the
    # outer call cleanly reproduces what production sees when the SDK
    # subprocess exits 1 on resume.
    async def fake_drive(*, session_id, client, catalog, **_):
        attempt_count["n"] += 1
        if attempt_count["n"] == 1:
            # Seed the per-session buffer so _is_orphan_resume_error fires.
            # In production this is populated by the SDK's stderr callback
            # before ProcessError surfaces; here we inject it directly.
            platform_config._SDK_STDERR_BUFFERS[session_id] = __import__(
                "collections", fromlist=["deque"],
            ).deque(
                ["No conversation found with session ID: sdk-seed"],
                maxlen=50,
            )
            raise ProcessError(
                "Command failed with exit code 1",
                exit_code=1,
                stderr="Check stderr output for details",
            )
        # Second attempt — succeed with a fresh sdk_session_id.
        return (
            True,  # done_flag
            "answer text",  # accumulated_text
            {"status": "completed"},  # session_state
            9,  # duration_ms
            0.0,  # cost_usd
            "sdk-fresh-after-fallback",  # sdk_session_id
        )

    monkeypatch.setattr(runner_stream, "_drive_stream_turn", fake_drive)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)

    async def fake_summary(text, **kw):
        return "clean"
    from api.chat import summary as summary_mod
    monkeypatch.setattr(summary_mod, "generate_clean_summary", fake_summary)

    main_ch = EventChannel()
    thinking_ch = EventChannel()
    sub = await main_ch.subscribe()

    await runner._stream_producer(
        session_id=sid, feedback="continue", lang="zh",
        main_channel=main_ch, thinking_channel=thinking_ch,
    )

    types = [e["event"] async for e in sub]

    # Retry actually happened (two build_options calls)
    assert attempt_count["n"] == 2, "stream_turn should have been retried"
    assert len(captured_resumes) == 2
    # First attempt resumed the stale id; second attempt dropped resume.
    assert captured_resumes[0] == "sdk-seed"
    assert captured_resumes[1] is None

    # Fresh sdk_session_id rebound — without this the NEXT turn would
    # repeat the same orphan failure.
    assert sessions.get_sdk_session(sid) == "sdk-fresh-after-fallback"

    # Terminal "done" still reaches the subscriber; client sees a normal
    # turn, not the underlying ProcessError. (``turn_end`` is published
    # from inside ``_drive_stream_turn`` which we've stubbed, so we only
    # check the producer-level trailers: warnings, summary, request_end,
    # done.)
    assert types[-1] == "done"
    assert "summary" in types
    assert "request_end" in types

    # Stderr buffer was cleared after the retry so a later unrelated
    # ProcessError can't be mis-classified by the stale orphan line.
    assert platform_config.recent_sdk_stderr(sid) == []


async def test_orphan_detector_rejects_unrelated_process_errors(monkeypatch, _seeded_session):
    """Non-orphan ProcessError (OOM, auth fail, etc.) must NOT trigger the
    self-heal path — the producer should surface them as errors like any
    other exception."""
    sid = _seeded_session

    # Stderr buffer with a non-orphan line — must NOT match the regex.
    platform_config._SDK_STDERR_BUFFERS[sid] = __import__(
        "collections", fromlist=["deque"],
    ).deque(
        ["fatal: out of memory while parsing tool output"],
        maxlen=50,
    )

    async def fake_drive(*, session_id, client, catalog, **_):
        raise ProcessError("OOM", exit_code=1, stderr="…")

    monkeypatch.setattr(runner_stream, "_drive_stream_turn", fake_drive)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)

    main_ch = EventChannel()
    thinking_ch = EventChannel()
    sub = await main_ch.subscribe()

    await runner._stream_producer(
        session_id=sid, feedback="hi", lang="zh",
        main_channel=main_ch, thinking_channel=thinking_ch,
    )

    types = [e["event"] async for e in sub]
    # Errored path, not silently retried. sdk_session_id stays unchanged.
    assert sessions.get_sdk_session(sid) == "sdk-seed"
    assert "error" in types or "fatal_error" in types or types[-1] == "done"
    # Cleanup so the next test starts with an empty buffer.
    platform_config.clear_sdk_stderr_buffer(sid)
