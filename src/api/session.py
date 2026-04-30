"""Session management (in-memory MVP)."""

import asyncio
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Optional

logger = logging.getLogger(__name__)

# Default: evict completed/closed sessions after 24 hours
_SESSION_TTL_HOURS = int(os.getenv("SESSION_TTL_HOURS", "24"))

_sessions: dict[str, dict] = {}
_sessions_lock = asyncio.Lock()


def get_session(session_id: str) -> Optional[dict]:
    return _sessions.get(session_id)


def list_sessions() -> list[dict]:
    return [
        {
            "session_id": sid,
            **meta,
            "created_at": meta["created_at"].isoformat(),
            "last_active_at": meta["last_active_at"].isoformat(),
        }
        for sid, meta in _sessions.items()
    ]


async def close_session(session_id: str) -> bool:
    async with _sessions_lock:
        if session_id not in _sessions:
            return False
        _sessions[session_id]["status"] = "closed"
        del _sessions[session_id]
        return True


def _store_session(session_id: str, data: dict) -> None:
    """Store or update a session (called from runner_adapter)."""
    _sessions[session_id] = data


async def _cleanup_expired_sessions() -> int:
    """Remove completed/closed sessions older than SESSION_TTL_HOURS.

    Returns the number of sessions evicted.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(hours=_SESSION_TTL_HOURS)
    to_remove: list[str] = []
    async with _sessions_lock:
        for sid, meta in _sessions.items():
            if meta.get("status") in ("completed", "closed"):
                last_active: datetime | None = meta.get("last_active_at")
                if last_active and last_active < cutoff:
                    to_remove.append(sid)
        for sid in to_remove:
            del _sessions[sid]
    if to_remove:
        logger.info("[SESSION cleanup] evicted %d expired sessions", len(to_remove))
    return len(to_remove)
