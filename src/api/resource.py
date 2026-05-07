"""Resource registry and file handling.

Manages resource registration, path safety checks, and the on-disk registry.
"""

import hashlib
import json as _json
import logging
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import constants

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Shared directory constants (resolved at call time so test patches propagate)
# ---------------------------------------------------------------------------

# Module-level cache — None = not yet resolved from results.
# Set directly by tests via monkeypatch.setattr("api.resource", "RESULTS_DIR", ...).
RESULTS_DIR: Optional[Path] = None  # type: ignore[assignment]
REGISTRY_FILE: Optional[Path] = None  # type: ignore[assignment]


def _get_dirs() -> tuple[Path, Path]:
    """Return (RESULTS_DIR, REGISTRY_FILE), resolving from results on first call.

    Tests patch api.resource.RESULTS_DIR / REGISTRY_FILE directly.
    """
    global RESULTS_DIR, REGISTRY_FILE
    if RESULTS_DIR is None:
        from . import results

        RESULTS_DIR = results.RESULTS_DIR
        REGISTRY_FILE = results.REGISTRY_FILE
    return RESULTS_DIR, REGISTRY_FILE


# Path safety checks
# ---------------------------------------------------------------------------

# Uses constants._BLOCKED_PATH_PREFIXES — the single canonical source.
# Paths inside RESULTS_DIR are always allowed (results files may live under home).



def _is_path_safe(path: Path) -> bool:
    """Return False if path resolves to a sensitive prefix.

    Paths inside RESULTS_DIR are always considered safe (results files may
    be under home directories, which would otherwise be blocked).
    Uses resolve() early so that /etc/passwd on macOS (→ /private/etc/passwd)
    is correctly identified as sensitive.
    """
    results_dir, _ = _get_dirs()
    resolved_path = path.resolve()
    resolved = str(resolved_path)
    try:
        resolved_path.relative_to(results_dir.resolve())
        return True
    except ValueError:
        pass
    return not any(resolved.startswith(p) for p in constants._BLOCKED_PATH_PREFIXES)


# ---------------------------------------------------------------------------
# Media type detection
# ---------------------------------------------------------------------------

_MEDIA_TYPE_MAP = {
    ".md": "text/markdown",
    ".html": "text/html",
    ".json": "application/json",
    ".txt": "text/plain",
    ".csv": "text/csv",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}


def _media_type(filename: str) -> str:
    return _MEDIA_TYPE_MAP.get(Path(filename).suffix.lower(), "application/octet-stream")


# ---------------------------------------------------------------------------
# Resource entry
# ---------------------------------------------------------------------------

@dataclass
class ResourceEntry:
    role: str
    path: Path
    session_id: str
    filename: str
    media_type: str = "application/octet-stream"

    def to_dict(self) -> dict:
        return {
            "role": self.role,
            "path": str(self.path),
            "session_id": self.session_id,
            "filename": self.filename,
            "media_type": self.media_type,
        }

    @classmethod
    def from_dict(cls, data: dict) -> Optional["ResourceEntry"]:
        """Deserialize from JSON dict, validating path is inside RESULTS_DIR.

        Returns None if path escapes RESULTS_DIR (path traversal attempt).
        """
        results_dir, _ = _get_dirs()
        path = Path(data["path"])
        try:
            path.relative_to(results_dir)
        except ValueError:
            logger.warning(
                "[REGISTRY skip] malicious path=%s (outside RESULTS_DIR=%s)",
                path, results_dir,
            )
            return None
        return cls(
            role=data.get("role", "attachment"),
            path=path,
            session_id=data["session_id"],
            filename=data["filename"],
            media_type=data.get("media_type", "application/octet-stream"),
        )


# ---------------------------------------------------------------------------
# Registry (in-memory + on-disk)
# ---------------------------------------------------------------------------

# _resources — module-level so tests can patch api.resource._resources directly.
_resources: dict = {}


def _get_resources() -> dict:
    """Return the live _resources dict.

    Tests patch api.resource._resources directly.
    """
    return _resources


def _ensure_results_dir() -> None:
    results_dir, _ = _get_dirs()
    results_dir.mkdir(parents=True, exist_ok=True)


def _load_registry() -> None:
    """Load resource registry from JSON file on startup."""
    _, registry_file = _get_dirs()
    if not registry_file.exists():
        return
    try:
        data = _json.loads(registry_file.read_text(encoding="utf-8"))
        for rid, entry_data in data.items():
            entry = ResourceEntry.from_dict(entry_data)
            if entry is not None:
                _get_resources()[rid] = entry
        logger.info("[REGISTRY loaded] entries=%d", len(_get_resources()))
    except Exception as exc:
        logger.warning("[REGISTRY load failed] %s — starting fresh", exc)


def _save_registry() -> None:
    """Persist registry to JSON file (write-through)."""
    _, registry_file = _get_dirs()
    try:
        data = {rid: entry.to_dict() for rid, entry in _get_resources().items()}
        registry_file.write_text(_json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception as exc:
        logger.error("[REGISTRY save failed] %s", exc)


def _save_registry_to(path: Path) -> None:
    """Persist registry to a specific path (for test isolation with patched RESULTS_DIR)."""
    try:
        data = {rid: entry.to_dict() for rid, entry in _get_resources().items()}
        path.write_text(_json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception as exc:
        logger.error("[REGISTRY save failed to %s] %s", path, exc)


# ---------------------------------------------------------------------------
# Resource ID generation
# ---------------------------------------------------------------------------

def _make_resource_id(session_id: str, filename: str) -> str:
    """Generate a stable, opaque short hash as resource ID.

    Using SHA256 of ``session_id:filename`` truncated to 16 hex chars.
    This is opaque — no information about the session or filename leaks.
    """
    return hashlib.sha256(f"{session_id}:{filename}".encode()).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Path extraction
# ---------------------------------------------------------------------------

def _extract_file_paths(text: str, project_root: Path) -> list[Path]:
    """Extract absolute file paths under project_root from text.

    Supports Chinese punctuation so paths followed by Chinese periods
    (。) are not truncated.
    """
    pattern = re.escape(str(project_root)) + r"[/\\][^\s'\"<>|*?，。：；「」『』【】《》〈〉]+"
    paths: list[Path] = []
    for match in re.finditer(pattern, text):
        path = Path(match.group(0))
        if path.exists() and path.is_file():
            paths.append(path)
    seen: set[str] = set()
    unique_paths: list[Path] = []
    for p in paths:
        key = str(p.resolve())
        if key not in seen:
            seen.add(key)
            unique_paths.append(p)
    return unique_paths


# ---------------------------------------------------------------------------
# Public resource API
# ---------------------------------------------------------------------------

def register_file_resource(
    session_id: str,
    source_path: Path,
    role: str = "attachment",
    save: bool = True,
) -> Optional[str]:
    """Copy file to results/{session_id}/ and register as a resource.

    Args:
        session_id: the session this resource belongs to
        source_path: source file to copy
        role: "attachment" | "artifact" — determines which role field to store
        save: if True, persist registry to disk after registration (set False
              when registering multiple files in a batch — call _save_registry()
              once at the end instead)

    Returns the opaque resource_id, or None if source file does not exist
    or is in a sensitive path.
    """
    if not _is_path_safe(source_path):
        logger.warning("[RESOURCE skip] sensitive path=%s", source_path)
        return None
    if not source_path.exists():
        logger.warning("Resource file not found, skipping: %s", source_path)
        return None

    results_dir, _ = _get_dirs()
    session_dir = results_dir / session_id
    session_dir.mkdir(parents=True, exist_ok=True)

    dest_path = session_dir / source_path.name
    shutil.copy2(source_path, dest_path)

    resource_id = _make_resource_id(session_id, source_path.name)
    _get_resources()[resource_id] = ResourceEntry(
        role=role,
        path=dest_path,
        session_id=session_id,
        filename=source_path.name,
        media_type=_media_type(source_path.name),
    )
    if save:
        _save_registry()
    logger.info("[RESOURCE registered] role=%s id=%s path=%s", role, resource_id, dest_path)
    return resource_id


def get_resource_entry(resource_id: str) -> Optional[ResourceEntry]:
    """Return the ResourceEntry for a resource_id, or None if not found."""
    return _get_resources().get(resource_id)


def get_resource_path(resource_id: str) -> Optional[Path]:
    """Resolve a resource_id to its filesystem path.

    Supports:
    1. Opaque hash (in-memory registry, warm)
    2. Path-style: session_id/filename (filesystem fallback after restart)
    3. Session ID shorthand (session_id -> session_id/output.md, backward compat)
    4. Opaque hash reverse-lookup (scan RESULTS_DIR, compute hash for each file)
    """
    results_dir, _ = _get_dirs()
    # 1. In-memory registry
    entry = _get_resources().get(resource_id)
    if entry is not None and entry.path.exists():
        return entry.path

    # 2. Path-style: session_id/filename
    if "/" in resource_id:
        candidate = results_dir / resource_id
        if candidate.exists() and candidate.is_file():
            return candidate
        return None

    # 3. Backward compat: resource_id might be the session_id itself -> output.md
    candidate = results_dir / resource_id / "output.md"
    if candidate.exists() and candidate.is_file():
        return candidate

    # 4. Reverse-lookup: scan RESULTS_DIR, compute hash for each file
    if results_dir.exists():
        for session_dir in results_dir.iterdir():
            if session_dir.is_dir():
                for fp in session_dir.iterdir():
                    if fp.is_file():
                        computed = _make_resource_id(session_dir.name, fp.name)
                        if computed == resource_id:
                            return fp
    return None


@dataclass
class _ResultResources:
    artifacts: list[str] = field(default_factory=list)
    attachments: list[str] = field(default_factory=list)


def list_session_resources(session_id: str) -> list[dict]:
    """List all resources for a session with full metadata.

    Returns ResourceInfo dicts from registry when warm; falls back to filesystem
    scan after restart so /result still works without re-running the skill.
    """
    results_dir, _ = _get_dirs()
    found = [
        {
            "resource_id": rid,
            "role": entry.role,
            "filename": entry.filename,
            "media_type": entry.media_type,
        }
        for rid, entry in _get_resources().items()
        if entry.session_id == session_id
    ]
    if found:
        return found
    # Fallback: scan filesystem after restart
    session_dir = results_dir / session_id
    if session_dir.exists() and session_dir.is_dir():
        result = []
        for fp in session_dir.iterdir():
            if fp.is_file():
                rid = _make_resource_id(session_id, fp.name)
                role = "artifact" if fp.suffix in (".md", ".html") else "attachment"
                result.append({
                    "resource_id": rid,
                    "role": role,
                    "filename": fp.name,
                    "media_type": _media_type(fp.name),
                })
        return result
    return []


def save_result(
    session_id: str,
    text: str,
    artifacts: Optional[list] = None,
    workspace_dir: Optional[str] = None,
) -> tuple[str, _ResultResources]:
    """Persist output and register all file resources.

    Returns (possibly_modified_text, _ResultResources).
    """
    _ensure_results_dir()
    results_dir, _ = _get_dirs()
    session_dir = results_dir / session_id
    session_dir.mkdir(parents=True, exist_ok=True)

    result = _ResultResources()

    # Process CSIP artifacts (before modifying text)
    if artifacts:
        for artifact in artifacts:
            if artifact.get("type") == "file":
                file_path_str = artifact.get("path") or artifact.get("file_path")
                if file_path_str:
                    fp = Path(file_path_str)
                    rid = register_file_resource(session_id, fp, role="artifact", save=False)
                    if rid and rid not in result.artifacts:
                        result.artifacts.append(rid)

    # Option B: scan workspace directory for generated artifacts (auto-discovery)
    workspace_path = Path(workspace_dir) if workspace_dir else None
    # Build set of source file relative paths + sizes to exclude template copies
    # Use os.walk with followlinks=True to resolve symlinks in project templates
    import os
    from config import get_project_root
    source_paths: set[tuple[str, int]] = set()
    source_root = get_project_root() / "projects"
    for proj_dir in source_root.iterdir():
        if proj_dir.is_dir():
            for dirpath, _, filenames in os.walk(proj_dir, followlinks=True):
                for fname in filenames:
                    src_file = Path(dirpath) / fname
                    try:
                        rel = src_file.relative_to(proj_dir)
                        source_paths.add((str(rel), src_file.stat().st_size))
                    except ValueError:
                        pass

    if workspace_path and workspace_path.exists() and workspace_path.is_dir():
        for fp in workspace_path.rglob("*"):
            if not (fp.is_file() and fp.suffix.lower() in (".html", ".md", ".csv", ".json", ".png", ".jpg", ".pdf")):
                continue
            if fp.name in (".DS_Store", "Thumbs.db"):
                continue
            # Skip files that exist in source template with same relative path and size
            # (they are copies of existing project files, not generated artifacts)
            try:
                rel = fp.relative_to(workspace_path)
                size = fp.stat().st_size
                if (str(rel), size) in source_paths:
                    logger.info("[WORKSPACE scan] skipped template file session_id=%s file=%s", session_id, fp.name)
                    continue
            except ValueError:
                pass
            rid = register_file_resource(session_id, fp, role="artifact", save=False)
            if rid and rid not in result.artifacts:
                result.artifacts.append(rid)
                logger.info("[WORKSPACE scan] registered artifact session_id=%s file=%s", session_id, fp.name)

    # Extract and replace paths in text
    from config import get_project_root
    project_root = get_project_root()
    file_paths = sorted(
        _extract_file_paths(text, project_root),
        key=lambda p: len(str(p)),
        reverse=True,
    )
    # Track paths already registered as artifacts (dedup: artifact takes precedence)
    artifact_paths: set[str] = set()
    if artifacts:
        for artifact in artifacts:
            if artifact.get("type") == "file":
                fp_str = artifact.get("path") or artifact.get("file_path")
                if fp_str:
                    artifact_paths.add(str(Path(fp_str).resolve()))
    for fp in file_paths:
        if str(fp.resolve()) in artifact_paths:
            continue
        rid = register_file_resource(session_id, fp, role="attachment", save=False)
        if rid and rid not in result.attachments:
            result.attachments.append(rid)
            text = text.replace(str(fp), f"resource://{rid}")

    _save_registry()
    return text, result


def get_resource(result_id: str) -> Optional[str]:
    """Retrieve persisted result content by resource ID. Returns None if not found."""
    path = get_resource_path(result_id)
    if not path:
        return None
    return path.read_text(encoding="utf-8")


# Load registry on module import so it survives restarts
_load_registry()
