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
    entry = _sessions.get(session_id)
    return dict(entry) if entry is not None else None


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
        del _sessions[session_id]
        return True


async def store_session_async(session_id: str, data: dict) -> None:
    """Thread-safe session store — for brand new sessions only.

    Deprecated: use update_session(session_id, data, upsert=True) instead.
    """
    await update_session(session_id, data, upsert=True)


async def update_session(session_id: str, updates: dict, upsert: bool = False) -> bool:
    """Atomically update specific fields of an existing session.

    Returns True if session existed and was updated, False otherwise.
    When upsert=True, creates the session if it doesn't exist.
    """
    async with _sessions_lock:
        if session_id not in _sessions:
            if upsert:
                _sessions[session_id] = updates
            return False
        # DEBUG: log before and after session_state changes
        before_state = _sessions[session_id].get("session_state")
        _sessions[session_id].update(updates)
        after_state = _sessions[session_id].get("session_state")
        if before_state != after_state:
            logger.info("[DEBUG] session_id=%s session_state updated: %s -> %s", session_id, before_state, after_state)
        return True


async def cleanup_expired_sessions() -> int:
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
