"""Uvicorn entry point — mounts the app built by ``api.app``.

Kept for `uv run src/api/main.py` invocation; production should prefer
`uvicorn api.app:app`.
"""

from __future__ import annotations

import os

from .app import app

__all__ = ["app"]


if __name__ == "__main__":
    import uvicorn

    reload = os.getenv("UVICORN_RELOAD", "false").lower() in ("true", "1", "yes")
    uvicorn.run("api.app:app", host="0.0.0.0", port=8000, reload=reload)
