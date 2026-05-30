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
    upstream_label TEXT,
    workspace_dir  TEXT,
    status         TEXT NOT NULL DEFAULT 'active',
    session_state  TEXT,
    async_status   TEXT,
    async_error    TEXT,
    created_at     TEXT NOT NULL,
    last_active_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_status_last_active
    ON sessions(status, last_active_at);

-- Resource registry: opaque resource_id → on-disk file path.
-- ``byte_size`` + ``content_hash`` (sha256) are used by downstream
-- consumers (e.g. datavibe-backend's capture loop) to skip re-downloading
-- unchanged files when a continued turn re-emits the same logical
-- deliverable. ``content_hash`` is NULL for pre-migration rows.
CREATE TABLE IF NOT EXISTS resources (
    resource_id  TEXT PRIMARY KEY,
    session_id   TEXT NOT NULL,
    role         TEXT NOT NULL,
    filename     TEXT NOT NULL,
    path         TEXT NOT NULL,
    media_type   TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    byte_size    INTEGER NOT NULL DEFAULT 0,
    content_hash TEXT
);
CREATE INDEX IF NOT EXISTS idx_resources_session ON resources(session_id);
"""


# ALTER statements applied after ``executescript`` so that DBs created
# before the schema bump pick up the new columns. SQLite's ``ALTER TABLE
# ADD COLUMN`` lacks an ``IF NOT EXISTS`` form, so we swallow the
# "duplicate column" error and rely on the explicit name match.
_COLUMN_MIGRATIONS: tuple[str, ...] = (
    "ALTER TABLE resources ADD COLUMN byte_size INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE resources ADD COLUMN content_hash TEXT",
    # Async task lifecycle persisted on the session row so a poll after a
    # restart returns a definitive terminal state (not a None/ghost). NULL
    # for sync-only sessions.
    "ALTER TABLE sessions ADD COLUMN async_status TEXT",
    "ALTER TABLE sessions ADD COLUMN async_error TEXT",
    "ALTER TABLE sessions ADD COLUMN upstream_label TEXT",
    # How many times this async session has been auto-resumed after a restart
    # interruption. Capped by ``ASYNC_RESUME_MAX_ATTEMPTS`` so a crash-loop
    # can't re-run (and re-bill) a job forever — see
    # ``runner.resume_orphaned_async`` / ``sessions.reconcile_orphaned_async``.
    "ALTER TABLE sessions ADD COLUMN async_resume_attempts INTEGER NOT NULL DEFAULT 0",
)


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
        for stmt in _COLUMN_MIGRATIONS:
            try:
                conn.execute(stmt)
            except sqlite3.OperationalError as exc:
                # "duplicate column name" → column already exists from
                # a previous boot; any other OperationalError is genuine
                # and should surface.
                if "duplicate column name" not in str(exc).lower():
                    raise
