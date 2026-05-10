"""Test fixtures for the api package."""

import os
import subprocess
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

os.environ.setdefault("ANTHROPIC_API_KEY", "test-key")
os.environ.setdefault("CORS_ALLOWED_ORIGINS", "http://localhost:3000")
os.environ.setdefault("SUMMARY_ENABLED", "false")  # avoid LLM calls in tests

# ``api.app`` calls ``load_dotenv(.env)`` at module-load with the library
# default ``override=False`` — so values *already* in os.environ are kept.
# By forcing ``API_AUTH_TOKEN`` to the empty string here (before any test
# imports ``api.main``), we shadow the developer's local ``.env`` and the
# auth middleware skip path runs. Empty string disables
# ``BearerTokenMiddleware`` (see ``api.app.create_app``), so every test in
# this directory talks to the app on the unauthenticated path. Auth itself
# is covered separately by ``test_auth_middleware.py`` which constructs the
# middleware with an explicit token.
os.environ["API_AUTH_TOKEN"] = ""

# ---------------------------------------------------------------------------
# Fake project directories — required by config.resolve_project_cwd()
# ---------------------------------------------------------------------------
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_PROJECTS_DIR = _REPO_ROOT / "projects"


def _ensure_test_projects() -> None:
    for name in ("radar", "datavibe"):
        d = _PROJECTS_DIR / name
        d.mkdir(parents=True, exist_ok=True)


_ensure_test_projects()


# ---------------------------------------------------------------------------
# Stub subprocess.run so workspace cp never executes
# ---------------------------------------------------------------------------

_original_run = subprocess.run


class _FakeCompleted:
    returncode = 0
    args: list = []


def _fake_run(*args, **kwargs):
    cmd = args[0] if args else kwargs.get("args", [])
    if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "cp":
        return _FakeCompleted()
    return _original_run(*args, **kwargs)


subprocess.run = _fake_run


# ---------------------------------------------------------------------------
# Pytest fixtures
# ---------------------------------------------------------------------------

import pytest
from fastapi.testclient import TestClient

from api import sessions as sessions_mod
from api.main import app


@pytest.fixture(autouse=True)
def _isolate_session_state(tmp_path, monkeypatch):
    """Per-test SQLite DB + clean in-memory async-task state + inflight registry."""
    from api import _db, inflight
    db_path = tmp_path / "_sessions.db"
    monkeypatch.setattr(_db, "DB_FILE", db_path)
    sessions_mod.init()
    sessions_mod._async_status.clear()
    sessions_mod._tasks.clear()
    inflight.reset_for_tests()
    yield
    sessions_mod._async_status.clear()
    sessions_mod._tasks.clear()
    inflight.reset_for_tests()


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture
def tmp_results_dir(tmp_path, monkeypatch):
    """Redirect RESULTS_DIR / REGISTRY_FILE to a temp directory."""
    from api.storage import cleanup as results_mod
    from api.storage import registry as registry_mod

    results = tmp_path / "results"
    registry = results / "_registry.json"
    monkeypatch.setattr(results_mod, "RESULTS_DIR", results)
    monkeypatch.setattr(results_mod, "REGISTRY_FILE", registry)
    registry_mod._resources.clear()
    yield results
    registry_mod._resources.clear()
