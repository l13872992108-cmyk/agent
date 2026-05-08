"""Per-session resource registry, SQLite-backed.

Resources are opaque ``sha256(session_id:filename)[:16]`` ids. The registry
maps each id to the canonical path on disk (always inside ``RESULTS_DIR``).
The DB lives at the same SQLite file as ``sessions`` (``_sessions.db``);
shared persistence + WAL mode handles concurrent readers/writers cleanly.

A filesystem fallback rebuilds entries when the DB is missing (e.g. after
manual file recovery or a fresh deployment with leftover ``results/`` data).
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from _logging import get_logger
from config import get_project_root
from security.constants import BLOCKED_PATH_PREFIXES

from .. import _db
from .. import results as results_mod
from .media import media_type
from .scanner import extract_paths, scan_workspace_artifacts

logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Path helpers
# ---------------------------------------------------------------------------

def _results_dir() -> Path:
    return results_mod.RESULTS_DIR


def _is_path_safe(path: Path) -> bool:
    """Allow anything inside RESULTS_DIR; otherwise reject sensitive prefixes."""
    resolved = path.resolve()
    try:
        resolved.relative_to(_results_dir().resolve())
        return True
    except ValueError:
        pass
    return not any(str(resolved).startswith(p) for p in BLOCKED_PATH_PREFIXES)


def _make_resource_id(session_id: str, filename: str) -> str:
    return hashlib.sha256(f"{session_id}:{filename}".encode()).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Registry entry (returned to callers; not directly tied to a row)
# ---------------------------------------------------------------------------

@dataclass
class ResourceEntry:
    role: str
    path: Path
    session_id: str
    filename: str
    media_type: str = "application/octet-stream"


def _row_to_entry(row: sqlite3.Row) -> Optional[ResourceEntry]:
    """Build an entry from a DB row; reject paths that escape RESULTS_DIR."""
    path = Path(row["path"])
    try:
        path.relative_to(_results_dir())
    except ValueError:
        logger.warning("[REGISTRY skip] path traversal: %s", path)
        return None
    return ResourceEntry(
        role=row["role"],
        path=path,
        session_id=row["session_id"],
        filename=row["filename"],
        media_type=row["media_type"],
    )


# ---------------------------------------------------------------------------
# DB ops
# ---------------------------------------------------------------------------

def _insert_resource(
    *,
    resource_id: str,
    session_id: str,
    role: str,
    filename: str,
    path: Path,
    mime: str,
) -> None:
    """Upsert a resource row. Same id → overwrite (path/role may change)."""
    with _db.connect() as conn:
        conn.execute(
            "INSERT INTO resources (resource_id, session_id, role, filename, path, media_type, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(resource_id) DO UPDATE SET "
            "session_id=excluded.session_id, role=excluded.role, "
            "filename=excluded.filename, path=excluded.path, "
            "media_type=excluded.media_type",
            (
                resource_id,
                session_id,
                role,
                filename,
                str(path),
                mime,
                datetime.now(timezone.utc).isoformat(),
            ),
        )


def _select_resource(resource_id: str) -> Optional[sqlite3.Row]:
    with _db.connect() as conn:
        cur = conn.execute(
            "SELECT * FROM resources WHERE resource_id=?", (resource_id,)
        )
        return cur.fetchone()


def _select_session_resources(session_id: str) -> list[sqlite3.Row]:
    with _db.connect() as conn:
        cur = conn.execute(
            "SELECT * FROM resources WHERE session_id=? ORDER BY created_at",
            (session_id,),
        )
        return cur.fetchall()


# ---------------------------------------------------------------------------
# Public registration + lookup
# ---------------------------------------------------------------------------

def register_file_resource(
    session_id: str,
    source_path: Path,
    *,
    role: str = "attachment",
) -> Optional[str]:
    """Copy ``source_path`` into ``results/{session_id}/`` and register it.

    Returns the ``resource_id``, or ``None`` when the source is missing or
    located inside a blocked path.
    """
    if not _is_path_safe(source_path):
        logger.warning("[RESOURCE skip] sensitive path=%s", source_path)
        return None
    if not source_path.exists():
        logger.warning("[RESOURCE skip] missing path=%s", source_path)
        return None

    session_dir = _results_dir() / session_id
    session_dir.mkdir(parents=True, exist_ok=True)
    dest_path = session_dir / source_path.name
    shutil.copy2(source_path, dest_path)

    rid = _make_resource_id(session_id, source_path.name)
    _insert_resource(
        resource_id=rid,
        session_id=session_id,
        role=role,
        filename=source_path.name,
        path=dest_path,
        mime=media_type(source_path.name),
    )
    logger.info("[RESOURCE registered] role=%s rid=%s file=%s", role, rid, source_path.name)
    return rid


def get_resource_entry(resource_id: str) -> Optional[ResourceEntry]:
    row = _select_resource(resource_id)
    return _row_to_entry(row) if row else None


def get_resource_path(resource_id: str) -> Optional[Path]:
    """Resolve ``resource_id`` to a file path.

    Two paths tried, in order:
    1. SQLite registry lookup.
    2. Filesystem fallback: scan ``results/`` for a file whose hash matches
       (used after fresh deploy / manual file recovery). On hit the entry is
       rebuilt in the DB so subsequent lookups are warm.
    """
    entry = get_resource_entry(resource_id)
    if entry is not None and entry.path.exists():
        return entry.path

    results = _results_dir()
    if not results.exists():
        return None
    for session_dir in results.iterdir():
        if not session_dir.is_dir():
            continue
        for fp in session_dir.iterdir():
            if fp.is_file() and _make_resource_id(session_dir.name, fp.name) == resource_id:
                _insert_resource(
                    resource_id=resource_id,
                    session_id=session_dir.name,
                    role="attachment",
                    filename=fp.name,
                    path=fp,
                    mime=media_type(fp.name),
                )
                return fp
    return None


# ---------------------------------------------------------------------------
# Listing
# ---------------------------------------------------------------------------

def list_session_resources(session_id: str) -> list[dict]:
    """List a session's resources (DB first, filesystem fallback)."""
    rows = _select_session_resources(session_id)
    if rows:
        return [
            {
                "resource_id": r["resource_id"],
                "role": r["role"],
                "filename": r["filename"],
                "media_type": r["media_type"],
            }
            for r in rows
        ]

    session_dir = _results_dir() / session_id
    if not (session_dir.exists() and session_dir.is_dir()):
        return []
    fallback = []
    for fp in session_dir.iterdir():
        if not fp.is_file():
            continue
        rid = _make_resource_id(session_id, fp.name)
        role = "artifact" if fp.suffix in (".md", ".html") else "attachment"
        fallback.append({
            "resource_id": rid,
            "role": role,
            "filename": fp.name,
            "media_type": media_type(fp.name),
        })
    return fallback


# ---------------------------------------------------------------------------
# Orchestration: workspace scan + text path extraction (called by runner)
# ---------------------------------------------------------------------------

@dataclass
class _SaveResult:
    artifacts: list[str] = field(default_factory=list)
    attachments: list[str] = field(default_factory=list)


def save_result(
    session_id: str,
    text: str,
    *,
    workspace_dir: Optional[str] = None,
) -> tuple[str, _SaveResult]:
    """Wrap workspace scan + register; timed for observability."""
    from _logging import timing

    with timing("save_result", logger_name=__name__):
        return _save_result_impl(session_id, text, workspace_dir=workspace_dir)


def _save_result_impl(
    session_id: str,
    text: str,
    *,
    workspace_dir: Optional[str] = None,
) -> tuple[str, _SaveResult]:
    """Register generated files; replace inline prose paths with ``resource://`` ids."""
    (_results_dir() / session_id).mkdir(parents=True, exist_ok=True)

    summary = _SaveResult()
    artifact_resolved: set[str] = set()

    if workspace_dir:
        for fp in scan_workspace_artifacts(Path(workspace_dir)):
            rid = register_file_resource(session_id, fp, role="artifact")
            if rid and rid not in summary.artifacts:
                summary.artifacts.append(rid)
                artifact_resolved.add(str(fp.resolve()))

    inline_paths = sorted(
        extract_paths(text, get_project_root()),
        key=lambda p: len(str(p)),
        reverse=True,
    )
    for fp in inline_paths:
        if str(fp.resolve()) in artifact_resolved:
            continue
        rid = register_file_resource(session_id, fp, role="attachment")
        if rid and rid not in summary.attachments:
            summary.attachments.append(rid)
            text = text.replace(str(fp), f"resource://{rid}")

    return text, summary


# ---------------------------------------------------------------------------
# One-time migration from legacy _registry.json
# ---------------------------------------------------------------------------

def migrate_legacy_registry() -> None:
    """Import old ``results/_registry.json`` into SQLite, then rename it."""
    legacy = results_mod.REGISTRY_FILE
    if not legacy.exists():
        return
    try:
        data = json.loads(legacy.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("[migrate] cannot read legacy %s: %s", legacy, exc)
        return
    if not isinstance(data, dict):
        return

    imported = 0
    for rid, payload in data.items():
        if not isinstance(payload, dict):
            continue
        path_str = payload.get("path", "")
        path = Path(path_str)
        try:
            path.relative_to(_results_dir())
        except ValueError:
            logger.warning("[migrate] skipping path traversal entry: %s", path)
            continue
        try:
            _insert_resource(
                resource_id=rid,
                session_id=payload["session_id"],
                role=payload.get("role", "attachment"),
                filename=payload["filename"],
                path=path,
                mime=payload.get("media_type", "application/octet-stream"),
            )
            imported += 1
        except (KeyError, sqlite3.Error) as exc:
            logger.warning("[migrate] skipping invalid entry %s: %s", rid, exc)

    legacy.rename(legacy.with_suffix(".json.migrated"))
    logger.info("[migrate] imported %d resources from legacy registry", imported)


# Variables retained for tests that monkeypatch internal state.
_resources: dict = {}  # legacy compatibility — no longer used at runtime
