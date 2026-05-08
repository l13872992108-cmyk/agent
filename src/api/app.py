"""FastAPI app factory: lifespan, middleware, rate limiter, route mount."""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from starlette.middleware.base import BaseHTTPMiddleware

# ---------------------------------------------------------------------------
# sys.path bootstrap — keeps `import config` etc. working when running with
# `uvicorn api.app:app` from the repo root.
# ---------------------------------------------------------------------------
_SRC = Path(__file__).resolve().parent.parent
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

load_dotenv(_SRC.parent / ".env")

from security import init_audit_logging  # noqa: E402  (after sys.path setup)

from . import sessions  # noqa: E402
from _logging import configure_logging_from_env, get_logger  # noqa: E402
from .results import cleanup_expired_results  # noqa: E402
from .routes import register_routes  # noqa: E402

log = get_logger("api.app")


# ---------------------------------------------------------------------------
# Rate limiter (process-wide, used by route decorators)
# ---------------------------------------------------------------------------

limiter = Limiter(
    key_func=get_remote_address,
    storage_uri=os.getenv("RATE_LIMIT_STORAGE_URL") or None,
    default_limits=["1000/minute"],
)


# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------

class RequestIDMiddleware(BaseHTTPMiddleware):
    """Stamp every response with an X-Request-ID and bind it as a logging context.

    The contextvar set here propagates to every ``await`` downstream, so any
    ``get_logger`` adapter call automatically picks up the right ``req=`` tag.
    """

    async def dispatch(self, request: Request, call_next):
        from _logging import _request_id  # local import: avoid module-load cycle
        request_id = request.headers.get("x-request-id") or str(uuid.uuid4())
        request.state.request_id = request_id
        token = _request_id.set(request_id)
        try:
            response: Response = await call_next(request)
            response.headers["X-Request-ID"] = request_id
            return response
        finally:
            _request_id.reset(token)


def _resolve_cors_origins() -> list[str]:
    raw = os.getenv("CORS_ALLOWED_ORIGINS", "").strip()
    if not raw:
        return []
    origins = [o.strip() for o in raw.split(",") if o.strip()]
    if "*" in origins:
        raise ValueError("CORS_ALLOWED_ORIGINS must not contain '*' — list specific origins")
    return origins


# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------

async def _periodic_cleanup() -> None:
    while True:
        await asyncio.sleep(3600)
        try:
            cleanup_expired_results()
            await sessions.cleanup_expired()
        except Exception as exc:
            log.warning("[cleanup] failed: %s", exc)


async def _periodic_pool_evict() -> None:
    """Sweep idle SDK clients out of the pool every 60s.

    Hourly is too coarse for a 5-minute TTL — we'd accumulate up to an hour's
    worth of stale subprocess handles. 60s gives bounded memory + tight FD
    cleanup without burning CPU.
    """
    from . import runner
    while True:
        await asyncio.sleep(60)
        try:
            await runner.evict_idle_clients()
        except Exception as exc:
            log.warning("[pool] periodic evict failed: %s", exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    from generate_projects import LambdaConfirmator, regenerate_all

    # Initialise the SQLite-backed persistence layer (sessions + resources).
    # Run one-time migrations from legacy JSON files if present.
    try:
        await asyncio.to_thread(sessions.init)
        from .storage.registry import migrate_legacy_registry
        await asyncio.to_thread(migrate_legacy_registry)
    except Exception as exc:
        log.error("[startup] DB init failed: %s", exc)
        raise

    # Diff-sync mode (clean=False): only writes/replaces symlinks that need
    # updating. Idempotent and won't rmtree projects/ out from under any
    # SDK subprocess that may be reading. For a full clean rebuild during
    # development, run ``uv run src/generate_projects.py --clean`` manually.
    try:
        await asyncio.to_thread(regenerate_all, clean=False, confirmator=LambdaConfirmator(True))
    except Exception as exc:
        log.warning("[startup] project regeneration failed: %s", exc)

    # Validate every SKILL.md frontmatter against the pydantic schema. Errors
    # are logged but don't block startup — the runtime fallback handles
    # missing csip.stages by treating the skill as unstructured.
    try:
        from .csip import validate_all_skill_frontmatter
        from paths import REPO_ROOT
        validate_all_skill_frontmatter(REPO_ROOT / "projects")
    except Exception as exc:
        log.warning("[startup] skill frontmatter validation failed: %s", exc)

    try:
        cleanup_expired_results()
        await sessions.cleanup_expired()
    except Exception as exc:
        log.warning("[startup] cleanup failed: %s", exc)

    cleanup_task = asyncio.create_task(_periodic_cleanup())
    pool_evict_task = asyncio.create_task(_periodic_pool_evict())
    try:
        yield
    finally:
        for task in (cleanup_task, pool_evict_task):
            task.cancel()
        for task in (cleanup_task, pool_evict_task):
            try:
                await task
            except asyncio.CancelledError:
                pass
        # Disconnect every cached SDK client cleanly so the claude CLI
        # subprocesses exit instead of being orphaned at process teardown.
        from . import runner
        try:
            await runner.shutdown_pool()
        except Exception as exc:
            log.warning("[pool] shutdown failed: %s", exc)


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def create_app() -> FastAPI:
    """Build the FastAPI app with middleware + routes wired in."""
    # Application logging: stdout always; file rotation when LOG_DIR is set.
    # See ``_logging.configure_logging_from_env`` for env-driven config.
    configure_logging_from_env()
    # Audit logger lives on its own sink (security event isolation; see
    # security.audit). It does not propagate into application logs.
    init_audit_logging()

    app = FastAPI(
        title="Agent Skill Platform",
        description="AI Agent Skill 服务端运行时平台",
        version="1.0.0",
        lifespan=lifespan,
    )
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

    app.add_middleware(RequestIDMiddleware)

    cors_origins = _resolve_cors_origins()
    if cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    app.add_middleware(GZipMiddleware, minimum_size=1024)

    register_routes(app, limiter)
    return app


app = create_app()
