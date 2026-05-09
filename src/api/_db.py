"""SQLite persistence layer — shared by ``sessions`` and ``storage.registry``.

One DB file (``results/_sessions.db``), two tables (``sessions``, ``resources``).
Sharing a file means:

- Both modules participate in the same WAL log → consistent durability semantics.
- Tests can wipe everything by monkey-patching one path.
- A single startup ``init()`` call bootstraps the schema.

This module only owns connection plumbing + schema. Each table's queries and
migration helpers live in their respective modules (``sessions`` for sessions,
``storage.registry`` for resources).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .storage import cleanup as results_mod


# Module-level so tests can monkeypatch ``_db.DB_FILE`` to a tmp path.
DB_FILE: Path = results_mod.RESULTS_DIR / "_sessions.db"


_SCHEMA = """
-- Sessions metadata + sdk_session_id mapping.
CREATE TABLE IF NOT EXISTS sessions (
    session_id     TEXT PRIMARY KEY,
    sdk_session_id TEXT,
    skill_name     TEXT,
    project_name   TEXT,
    model          TEXT,
    workspace_dir  TEXT,
    status         TEXT NOT NULL DEFAULT 'active',
    session_state  TEXT,
    created_at     TEXT NOT NULL,
    last_active_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_status_last_active
    ON sessions(status, last_active_at);

-- Resource registry: opaque resource_id → on-disk file path.
CREATE TABLE IF NOT EXISTS resources (
    resource_id TEXT PRIMARY KEY,
    session_id  TEXT NOT NULL,
    role        TEXT NOT NULL,
    filename    TEXT NOT NULL,
    path        TEXT NOT NULL,
    media_type  TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_resources_session ON resources(session_id);
"""


def connect() -> sqlite3.Connection:
    """Open a fresh autocommit connection in WAL mode."""
    DB_FILE.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_FILE, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init() -> None:
    """Create both tables. Idempotent — safe to call repeatedly."""
    with connect() as conn:
        conn.executescript(_SCHEMA)
