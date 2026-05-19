"""Streaming variants of the inflight registry."""

from __future__ import annotations

import pytest

from api import inflight
from api.chat.channel import EventChannel


@pytest.fixture(autouse=True)
def _reset():
    inflight.reset_for_tests()
    yield
    inflight.reset_for_tests()


async def test_acquire_stream_new_registers_channel():
    ch = EventChannel()
    verdict, entry = await inflight.acquire_stream(
        "sess-1", inflight.fingerprint("hi"), lambda: ch,
    )
    assert verdict == "new"
    assert entry.channel is ch
    assert entry.prompt_fingerprint == inflight.fingerprint("hi")
    assert inflight.get_stream("sess-1") is entry


async def test_acquire_stream_attach_returns_existing_channel():
    ch1 = EventChannel()
    ch2 = EventChannel()
    fp = inflight.fingerprint("hi")
    _, entry1 = await inflight.acquire_stream("sess-2", fp, lambda: ch1)
    verdict, entry2 = await inflight.acquire_stream("sess-2", fp, lambda: ch2)
    assert verdict == "attach"
    assert entry2.channel is ch1


async def test_acquire_stream_conflict_on_different_prompt():
    await inflight.acquire_stream(
        "sess-3", inflight.fingerprint("a"), EventChannel,
    )
    verdict, _ = await inflight.acquire_stream(
        "sess-3", inflight.fingerprint("b"), EventChannel,
    )
    assert verdict == "conflict"


async def test_release_stream_clears_entry():
    await inflight.acquire_stream(
        "sess-4", inflight.fingerprint("hi"), EventChannel,
    )
    assert inflight.get_stream("sess-4") is not None
    await inflight.release_stream("sess-4")
    assert inflight.get_stream("sess-4") is None


async def test_thinking_channel_lifecycle():
    ch = EventChannel()
    inflight.register_thinking_channel("sess-th", ch)
    assert inflight.get_thinking_channel("sess-th") is ch
    inflight.unregister_thinking_channel("sess-th")
    assert inflight.get_thinking_channel("sess-th") is None


async def test_reset_for_tests_clears_streams_and_thinking_channels():
    await inflight.acquire_stream(
        "sess-r", inflight.fingerprint("x"), EventChannel,
    )
    inflight.register_thinking_channel("sess-r", EventChannel())
    assert inflight.get_stream("sess-r") is not None
    assert inflight.get_thinking_channel("sess-r") is not None
    inflight.reset_for_tests()
    assert inflight.get_stream("sess-r") is None
    assert inflight.get_thinking_channel("sess-r") is None
