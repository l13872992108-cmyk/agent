"""Per-session workspace provisioning.

Each ``session_id`` gets its own copy of ``projects/<project>/`` under
``results/<session_id>/workspace`` so the SDK subprocess can run with that
directory as cwd without touching the read-only project source. Symlinks
are dereferenced so the SDK never sees a symlink it might fail to follow.
"""

from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Optional

from config import resolve_project_cwd

from _logging import get_logger
from _request_timing import record_stage

from ..storage import cleanup as results_mod

logger = get_logger(__name__)


def workspace_for(session_id: str) -> Path:
    return results_mod.RESULTS_DIR / session_id / "workspace"


def provision_workspace(session_id: str, project_name: str) -> Path:
    """Copy projects/{project} (deref symlinks) into per-session workspace.

    Uses ``shutil.copytree`` instead of ``cp -R`` because ``cp``'s
    trailing-slash semantics differ between BSD (macOS dev) and GNU
    (Linux/podman prod): BSD cp with ``src/`` copies contents into an
    existing dst; GNU cp ignores the trailing slash and nests ``src``
    under dst as ``dst/src/``. The latter broke skill discovery in
    production (``workspace/datavibe/.claude/...`` instead of
    ``workspace/.claude/...``). ``symlinks=False`` matches the previous
    ``cp -L``/``--dereference`` behaviour.

    Times the copy explicitly because it can dominate first-turn latency
    on large projects (datavibe carries tens of MB of bundled assets).
    The duration also feeds the request's ``[request-summary]`` line as
    ``workspace_provision_ms`` so the breakdown stays in one grep.
    """
    workspace = workspace_for(session_id)
    workspace.mkdir(parents=True, exist_ok=True)
    # Resolve via the shared helper so unknown projects surface as the typed
    # ``ProjectNotFoundError`` with sanitized message (→ 404 at the routes
    # layer), instead of leaking the absolute path through copytree's bare
    # ``FileNotFoundError`` (LEAK-API-1, 2026-05-17 §5 跑测).
    source = resolve_project_cwd(project_name)
    start = time.monotonic()
    shutil.copytree(source, workspace, symlinks=False, dirs_exist_ok=True)
    duration_ms = (time.monotonic() - start) * 1000
    logger.info(
        "[workspace-provision] project=%s duration_ms=%.0f",
        project_name, duration_ms,
    )
    record_stage("workspace_provision", duration_ms)
    return workspace


def workspace_from_options(options) -> Optional[Path]:
    cwd = getattr(options, "cwd", None)
    return Path(cwd) if cwd else None
