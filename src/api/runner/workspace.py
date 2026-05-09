"""Per-session workspace provisioning.

Each ``session_id`` gets its own copy of ``projects/<project>/`` under
``results/<session_id>/workspace`` so the SDK subprocess can run with that
directory as cwd without touching the read-only project source. Symlinks
are dereferenced so the SDK never sees a symlink it might fail to follow.
"""

from __future__ import annotations

import platform
import subprocess
from pathlib import Path
from typing import Optional

from config import get_project_root

from ..storage import cleanup as results_mod


def workspace_for(session_id: str) -> Path:
    return results_mod.RESULTS_DIR / session_id / "workspace"


def provision_workspace(session_id: str, project_name: str) -> Path:
    """Copy projects/{project} (deref symlinks) into per-session workspace."""
    workspace = workspace_for(session_id)
    workspace.mkdir(parents=True, exist_ok=True)
    source = get_project_root() / "projects" / project_name
    deref = "-L" if platform.system() == "Darwin" else "--dereference"
    subprocess.run(
        ["cp", "-R", deref, f"{source}/", str(workspace)],
        check=True,
    )
    return workspace


def workspace_from_options(options) -> Optional[Path]:
    cwd = getattr(options, "cwd", None)
    return Path(cwd) if cwd else None
