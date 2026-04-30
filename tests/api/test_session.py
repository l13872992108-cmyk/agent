"""Unit tests for the session management module."""

from datetime import datetime, timezone

from api.session import _sessions, get_session, list_sessions, close_session


# ---------------------------------------------------------------------------
# get_session
# ---------------------------------------------------------------------------


def test_get_session_not_found():
    """Returns None for unknown session_id."""
    _sessions.clear()
    assert get_session("nonexistent") is None


def test_get_session_returns_meta():
    """Returns full metadata dict for known session."""
    _sessions.clear()
    now = datetime.now(timezone.utc)
    _sessions["sess_abc"] = {
        "skill_name": "datavibe",
        "project_name": "radar",
        "model": "claude-sonnet-4-6",
        "created_at": now,
        "last_active_at": now,
        "status": "active",
        "session_state": None,
    }
    result = get_session("sess_abc")
    assert result is not None
    assert result["skill_name"] == "datavibe"
    assert result["status"] == "active"


# ---------------------------------------------------------------------------
# list_sessions
# ---------------------------------------------------------------------------


def test_list_sessions_empty():
    """Returns empty list when no sessions exist."""
    _sessions.clear()
    assert list_sessions() == []


def test_list_sessions_multiple():
    """Returns all sessions with session_id injected."""
    _sessions.clear()
    now = datetime.now(timezone.utc)
    _sessions["s1"] = {
        "skill_name": "a", "project_name": "p", "model": None,
        "created_at": now, "last_active_at": now, "status": "active", "session_state": None,
    }
    _sessions["s2"] = {
        "skill_name": "b", "project_name": "q", "model": "claude-3-5",
        "created_at": now, "last_active_at": now, "status": "completed", "session_state": None,
    }
    result = list_sessions()
    assert len(result) == 2
    ids = {r["session_id"] for r in result}
    assert ids == {"s1", "s2"}


def test_list_sessions_isoformat_timestamps():
    """created_at and last_active_at must be ISO strings, not datetime objects."""
    _sessions.clear()
    now = datetime.now(timezone.utc)
    _sessions["s1"] = {
        "skill_name": "x", "project_name": "y", "model": None,
        "created_at": now, "last_active_at": now, "status": "active", "session_state": None,
    }
    result = list_sessions()
    assert isinstance(result[0]["created_at"], str)
    assert isinstance(result[0]["last_active_at"], str)
    # ISO format contains 'T'
    assert "T" in result[0]["created_at"]


# ---------------------------------------------------------------------------
# close_session — run via asyncio.run() so no extra plugin needed
# ---------------------------------------------------------------------------


def test_close_session_not_found():
    """Returns False when session doesn't exist."""
    import asyncio
    _sessions.clear()
    loop = asyncio.new_event_loop()
    try:
        result = loop.run_until_complete(close_session("ghost"))
    finally:
        loop.close()
    assert result is False


def test_close_session_removes_from_dict():
    """close_session removes the session from _sessions and returns True."""
    import asyncio
    _sessions.clear()
    now = datetime.now(timezone.utc)
    _sessions["sess_del"] = {
        "skill_name": "x", "project_name": "y", "model": None,
        "created_at": now, "last_active_at": now, "status": "active", "session_state": None,
    }
    loop = asyncio.new_event_loop()
    try:
        result = loop.run_until_complete(close_session("sess_del"))
    finally:
        loop.close()
    assert result is True
    assert "sess_del" not in _sessions




def test_close_session_idempotent():
    """Calling close_session twice returns False the second time."""
    import asyncio
    _sessions.clear()
    now = datetime.now(timezone.utc)
    _sessions["sess_idem"] = {
        "skill_name": "x", "project_name": "y", "model": None,
        "created_at": now, "last_active_at": now, "status": "active", "session_state": None,
    }
    loop = asyncio.new_event_loop()
    try:
        r1 = loop.run_until_complete(close_session("sess_idem"))
        r2 = loop.run_until_complete(close_session("sess_idem"))
    finally:
        loop.close()
    assert r1 is True
    assert r2 is False