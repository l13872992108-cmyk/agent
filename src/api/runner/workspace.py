"""Per-session workspace provisioning.

Each ``session_id`` gets its own copy of ``projects/<project>/`` under
``results/<session_id>/workspace`` so the SDK subprocess can run with that
directory as cwd without touching the read-only project source. Symlinks
are dereferenced so the SDK never sees a symlink it might fail to follow.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Optional

from config import get_project_root

from ..storage import cleanup as results_mod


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
    ``cp -L``/``--dereference`` behaviour."""
    workspace = workspace_for(session_id)
    workspace.mkdir(parents=True, exist_ok=True)
    source = get_project_root() / "projects" / project_name
    shutil.copytree(source, workspace, symlinks=False, dirs_exist_ok=True)
    return workspace


def workspace_from_options(options) -> Optional[Path]:
    cwd = getattr(options, "cwd", None)
    return Path(cwd) if cwd else None
