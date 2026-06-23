"""In-memory pub/sub channel used to fan out streaming SSE events.

One publisher (the producer task that drains the SDK), zero or more
subscribers (each HTTP connection). When a subscriber connects mid-stream,
a bounded backlog buffer replays the most recent events so the subscriber
doesn't miss what was published before its connection.

Closing a channel both terminates all subscribers' iteration AND prevents
new subscriptions.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator
from typing import Any

from .. import sse_protocol as proto


class ChannelClosedError(Exception):
    """Raised when ``subscribe()`` is called after ``close()``."""


class EventChannel:
    def __init__(self, *, backlog: int = 0) -> None:
        self._subscribers: list[asyncio.Queue[dict[str, Any] | None]] = []
        self._closed = False
        # Bounded backlog buffer: replays recent events to late subscribers.
        # Only active when backlog > 0 and there are zero live subscribers.
        # Drops oldest items when full (FIFO).
        self._backlog: deque[dict[str, Any]] | None = (
            deque(maxlen=backlog) if backlog > 0 else None
        )

    async def subscribe(self) -> AsyncIterator[dict[str, Any]]:
        if self._closed:
            raise ChannelClosedError()
        q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._subscribers.append(q)
        # Drain backlog into the new subscriber's queue first.
        if self._backlog is not None:
            # Synthesise a single ``thinking_full`` from the last buffered
            # thinking_delta, then replay everything else as-is.
            # Why: thinking blocks are cumulative (each delta = full accumulated
            # text up to that point). Replaying all 200 deltas → frontend
            # appends each one → exponential duplicate growth.
            # ``thinking_full`` tells the frontend to REPLACE its accumulated
            # buffer, not append. See frontend ``useThinkingStream`` handler.
            last_thinking_text: str | None = None
            non_thinking_events: list[dict[str, Any]] = []
            for evt in self._backlog:
                if evt.get("event") == proto.EVENT_THINKING_DELTA:
                    last_thinking_text = evt.get("data", {}).get("delta", "")
                else:
                    non_thinking_events.append(evt)
            for evt in non_thinking_events:
                await q.put(evt)
            if last_thinking_text is not None:
                await q.put(
                    {
                        "event": proto.EVENT_THINKING_FULL,
                        "data": {"text": last_thinking_text},
                    }
                )
        return self._iterate(q)

    async def publish(self, event: dict[str, Any]) -> None:
        if self._closed:
            return
        # Buffer into backlog when no live subscribers.
        if self._backlog is not None and not self._subscribers:
            self._backlog.append(event)
            return
        for q in self._subscribers:
            await q.put(event)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for q in self._subscribers:
            await q.put(None)

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    @property
    def closed(self) -> bool:
        return self._closed

    async def _iterate(
        self, q: asyncio.Queue[dict[str, Any] | None]
    ) -> AsyncIterator[dict[str, Any]]:
        while True:
            evt = await q.get()
            if evt is None:
                return
            yield evt
