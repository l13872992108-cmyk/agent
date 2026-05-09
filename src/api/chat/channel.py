"""In-memory pub/sub channel used to fan out streaming SSE events.

One publisher (the producer task that drains the SDK), zero or more
subscribers (each HTTP connection). Subscribers added after a ``publish``
do not see the historical event — the channel does not buffer history,
matching the streaming spec's "no replay" decision (see §9.2 of the
streaming design doc).

Closing a channel both terminates all subscribers' iteration AND prevents
new subscriptions.
"""

from __future__ import annotations

import asyncio
from typing import Any, AsyncIterator


class ChannelClosed(Exception):
    """Raised when ``subscribe()`` is called after ``close()``."""


class EventChannel:
    def __init__(self) -> None:
        self._subscribers: list[asyncio.Queue[dict[str, Any] | None]] = []
        self._closed = False

    def subscribe(self) -> AsyncIterator[dict[str, Any]]:
        if self._closed:
            raise ChannelClosed()
        q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._subscribers.append(q)
        return self._iterate(q)

    async def publish(self, event: dict[str, Any]) -> None:
        if self._closed:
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
