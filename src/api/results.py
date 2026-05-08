"""Shared directory and file path constants."""

import os
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from _logging import get_logger
from config import get_project_root

RESULTS_DIR = get_project_root() / "results"
REGISTRY_FILE = RESULTS_DIR / "_registry.json"

# Default: evict results older than 7 days
RESULTS_TTL_HOURS = int(os.getenv("RESULTS_TTL_HOURS", "168"))

_logger = get_logger(__name__)


def cleanup_expired_results() -> int:
    """Remove results directories older than RESULTS_TTL_HOURS.

    Returns the number of directories removed.
    """
    if not RESULTS_DIR.exists():
        return 0

    cutoff = datetime.now(timezone.utc) - timedelta(hours=RESULTS_TTL_HOURS)
    removed = 0
    errors = 0

    for entry in RESULTS_DIR.iterdir():
        if not entry.is_dir():
            continue
        try:
            mtime = datetime.fromtimestamp(entry.stat().st_mtime, tz=timezone.utc)
            if mtime < cutoff:
                shutil.rmtree(entry)
                removed += 1
                _logger.info("[RESULTS cleanup] removed %s (mtime=%s)", entry.name, mtime.isoformat())
        except Exception as exc:
            _logger.warning("[RESULTS cleanup] failed to remove %s: %s", entry.name, exc)
            errors += 1

    if removed or errors:
        _logger.info("[RESULTS cleanup] done: removed=%d errors=%d", removed, errors)
    return removed
