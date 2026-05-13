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
from typing import Any, AsyncIterator


class ChannelClosed(Exception):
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
            raise ChannelClosed()
        q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._subscribers.append(q)
        # Drain backlog into the new subscriber's queue first.
        if self._backlog is not None:
            for evt in self._backlog:
                await q.put(evt)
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
