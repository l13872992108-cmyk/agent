"""Test fixtures and global patches for api tests."""

import os
import subprocess
import sys
from pathlib import Path

# pythonpath = ["src"] in pyproject.toml handles module resolution.
# conftest.py runs before pytest config is applied, so ensure src/ is on path.
_SRC = Path(__file__).resolve().parent.parent.parent / "src"
for p in [_SRC, str(_SRC)]:
    if p not in sys.path:
        sys.path.insert(0, str(_SRC))
        break

os.environ.setdefault("ANTHROPIC_API_KEY", "test-key")
os.environ.setdefault("CORS_ALLOWED_ORIGINS", "http://localhost:3000")

# ---------------------------------------------------------------------------
# Fake project directories — required by resolve_project_cwd() in build_agent_options
# ---------------------------------------------------------------------------
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_PROJECTS_DIR = _REPO_ROOT / "projects"


def _ensure_test_projects():
    for name in ("radar", "badproject"):
        d = _PROJECTS_DIR / name
        d.mkdir(parents=True, exist_ok=True)
        if not (d / "metadata.toml").exists():
            (d / "metadata.toml").write_text("[project.radar]\nmodel = 'claude-sonnet-4-6'\n", encoding="utf-8")


_ensure_test_projects()


# ---------------------------------------------------------------------------
# subprocess.run — mock globally so no test ever hits real cp
# ---------------------------------------------------------------------------
_original_run = subprocess.run
_pending_cp_errors: list = []


class _FakeCompletedProcess:
    def __init__(self):
        self.returncode = 0
        self.args = []


def _fake_run(*args, **kwargs):
    cmd = args[0] if args else kwargs.get("args", [])
    if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "cp":
        if _pending_cp_errors:
            exc_class, exc_msg, exc_args, exc_kwargs = _pending_cp_errors.pop(0)
            raise exc_class(exc_msg, *exc_args, **exc_kwargs)
        return _FakeCompletedProcess()
    return _original_run(*args, **kwargs)


subprocess.run = _fake_run


# ---------------------------------------------------------------------------
# App and fixtures
# ---------------------------------------------------------------------------
import pytest
from fastapi.testclient import TestClient

from api.main import app


@pytest.fixture(autouse=True)
def clean_sessions():
    """Clear session state before and after each test."""
    from api.session import _sessions
    _sessions.clear()
    _pending_cp_errors.clear()
    yield
    _sessions.clear()
    _pending_cp_errors.clear()


@pytest.fixture
def client():
    """Synchronous test client."""
    return TestClient(app)


@pytest.fixture
def inject_cp_error():
    """Inject an exception into the next cp subprocess call.

    Usage:
        with inject_cp_error(ValueError, "Project not found"):
            resp = client.post("/api/v1/projects/badproject/...")
    """
    class _Injector:
        def __init__(self, exc_class, exc_msg, *args, **kwargs):
            self._exc_class = exc_class
            self._exc_msg = exc_msg
            self._args = args
            self._kwargs = kwargs

        def __enter__(self):
            _pending_cp_errors.append((self._exc_class, self._exc_msg, self._args, self._kwargs))
            return self

        def __exit__(self, *args):
            # Clean up any leftover errors if test didn't consume them
            if _pending_cp_errors:
                _pending_cp_errors.pop()

    return _Injector
