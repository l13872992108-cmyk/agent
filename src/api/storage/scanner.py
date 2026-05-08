"""Filesystem scanning + text path extraction.

Pure functions — no registry knowledge, no I/O on the registry.
The orchestrator in ``registry`` calls into these helpers when finalising
a turn.
"""

from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path

from config import get_project_root

_GENERATED_ARTIFACT_SUFFIXES: frozenset[str] = frozenset({
    ".html", ".md", ".csv", ".json", ".png", ".jpg", ".pdf",
})

_NOISE_FILENAMES: frozenset[str] = frozenset({".DS_Store", "Thumbs.db"})


# ---------------------------------------------------------------------------
# Text path extraction
# ---------------------------------------------------------------------------

# Chinese / Japanese punctuation classes that must NOT terminate a path. Without
# these the regex would chop off paths in zh-CN prose like "见 /a/b.md。".
_PATH_TERMINATORS = r"\s'\"<>|*?，。：；「」『』【】《》〈〉"


@lru_cache(maxsize=8)
def _path_pattern(project_root: Path) -> re.Pattern[str]:
    return re.compile(re.escape(str(project_root)) + r"[/\\][^" + _PATH_TERMINATORS + r"]+")


def extract_paths(text: str, project_root: Path) -> list[Path]:
    """Return existing absolute paths under ``project_root`` mentioned in text.

    Deduped by ``path.resolve()`` so the same file referenced twice only
    appears once.
    """
    seen: set[str] = set()
    paths: list[Path] = []
    for match in _path_pattern(project_root).finditer(text):
        path = Path(match.group(0))
        if path.exists() and path.is_file():
            key = str(path.resolve())
            if key not in seen:
                seen.add(key)
                paths.append(path)
    return paths


# ---------------------------------------------------------------------------
# Workspace scan
# ---------------------------------------------------------------------------

def _build_template_index() -> set[tuple[str, int]]:
    """(relative_path, size) of every file under ``projects/`` — used to skip
    template files copied into per-session workspaces."""
    index: set[tuple[str, int]] = set()
    source_root = get_project_root() / "projects"
    if not source_root.exists():
        return index
    for project_dir in source_root.iterdir():
        if not project_dir.is_dir():
            continue
        for dirpath, _, filenames in os.walk(project_dir, followlinks=True):
            for name in filenames:
                src = Path(dirpath) / name
                try:
                    rel = src.relative_to(project_dir)
                    index.add((str(rel), src.stat().st_size))
                except (OSError, ValueError):
                    pass
    return index


def scan_workspace_artifacts(workspace: Path) -> list[Path]:
    """Return artifacts generated under ``workspace`` (excludes template copies).

    A file is treated as a template copy when both its relative path and size
    match an entry under any ``projects/`` source tree.
    """
    if not (workspace.exists() and workspace.is_dir()):
        return []

    template_index = _build_template_index()
    artifacts: list[Path] = []
    for fp in workspace.rglob("*"):
        if not fp.is_file() or fp.suffix.lower() not in _GENERATED_ARTIFACT_SUFFIXES:
            continue
        if fp.name in _NOISE_FILENAMES:
            continue
        try:
            rel = fp.relative_to(workspace)
            if (str(rel), fp.stat().st_size) in template_index:
                continue
        except (OSError, ValueError):
            continue
        artifacts.append(fp)
    return artifacts
