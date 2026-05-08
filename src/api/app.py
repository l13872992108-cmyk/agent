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
from starlette.responses import PlainTextResponse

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
# Resource caps (env-tunable)
#
# ``API_MAX_BODY_BYTES`` — hard upper bound on a single request's body. The
# Pydantic ``max_length=4000`` on ``topic``/``feedback`` already caps the
# happy-path payload, but a malicious client could send other fields, a
# gigantic URL, a gzip bomb, etc. The middleware below stops them at the
# ASGI border before any handler runs. Default 1 MiB matches the reference.
#
# ``API_GLOBAL_CONCURRENCY`` — hard cap on simultaneously-running requests
# *across all sessions*. Skill turns can be 5–20 minutes each (datavibe);
# without a cap, slow turns pile up and exhaust the connection pool. Excess
# traffic is refused immediately with 429 + ``Retry-After`` so clients can
# back off cleanly instead of hanging on a queued request.
# ---------------------------------------------------------------------------

_DEFAULT_MAX_BODY_BYTES = 1 * 1024 * 1024  # 1 MiB
_API_MAX_BODY_BYTES = int(os.getenv("API_MAX_BODY_BYTES", str(_DEFAULT_MAX_BODY_BYTES)))
_API_GLOBAL_CONCURRENCY = int(os.getenv("API_GLOBAL_CONCURRENCY", "32"))
_API_QUEUE_RETRY_AFTER = int(os.getenv("API_QUEUE_RETRY_AFTER", "30"))

# Process-wide in-flight counter for ``GlobalConcurrencyMiddleware``. We use
# a plain int (not ``asyncio.Semaphore``) because single-threaded asyncio
# makes ``check → increment`` atomic without an explicit lock — there is no
# ``await`` between the two statements, so no other task can interleave.
# An asyncio.Semaphore plus ``wait_for(..., timeout=0)`` looked tempting
# but ``wait_for`` raises ``TimeoutError`` *without* running the coroutine
# when timeout is 0, so the slot would never be acquired. Health endpoints
# bypass the cap entirely.
_inflight: int = 0

_BYPASS_CONCURRENCY_PATHS: frozenset[str] = frozenset({
    "/health", "/healthz", "/api/v1/health",
})


def _inflight_count() -> int:
    """Inspection helper — used by tests, never by production code."""
    return _inflight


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


class BodySizeLimitMiddleware(BaseHTTPMiddleware):
    """Reject requests whose body exceeds ``max_bytes``.

    Two-layer check, since ``Content-Length`` is advisory and a malicious
    client can omit or lie about it:

    1. If the header is present and parses as an int, refuse immediately
       at 413.
    2. If the header is missing/garbled, wrap the receive callable so we
       count bytes as the body streams in; the first message that pushes
       the running total past the cap aborts with 413 too.

    Either way the handler never sees a body bigger than ``max_bytes``.
    """

    def __init__(self, app, max_bytes: int):
        super().__init__(app)
        self.max_bytes = max_bytes

    async def dispatch(self, request: Request, call_next):
        cl = request.headers.get("content-length")
        if cl is not None:
            try:
                if int(cl) > self.max_bytes:
                    return PlainTextResponse(
                        f"Request body exceeds {self.max_bytes} bytes.",
                        status_code=413,
                    )
            except ValueError:
                # Malformed header — fall through to streaming check.
                pass

        # Streaming guard for missing / lying Content-Length. We replace
        # ``request._receive`` with a wrapper that aborts once the running
        # total exceeds the cap. Starlette caches the body on first read,
        # so wrapping receive once is enough.
        original_receive = request.receive
        seen = 0
        too_big = False

        async def limited_receive():
            nonlocal seen, too_big
            message = await original_receive()
            if message["type"] == "http.request":
                seen += len(message.get("body") or b"")
                if seen > self.max_bytes:
                    too_big = True
            return message

        request._receive = limited_receive  # type: ignore[attr-defined]
        response = await call_next(request)
        if too_big:
            # If the handler already ran with partial body it may have
            # produced a 422; prefer 413 so the client knows the real cause.
            return PlainTextResponse(
                f"Request body exceeds {self.max_bytes} bytes.",
                status_code=413,
            )
        return response


class GlobalConcurrencyMiddleware(BaseHTTPMiddleware):
    """Cap simultaneous in-flight requests; overflow → 429 + ``Retry-After``.

    Health-check paths bypass the cap so an overloaded worker can still
    answer the load balancer.

    Decision is non-blocking: if the current in-flight count is at the cap
    *right now* we refuse immediately. We never queue inside the API
    process — the client is in a better position to back off and retry
    than to wait blocking on this connection.
    """

    async def dispatch(self, request: Request, call_next):
        global _inflight
        if request.url.path in _BYPASS_CONCURRENCY_PATHS:
            return await call_next(request)
        # No await between the check and the increment → atomic in
        # single-threaded asyncio. No race possible without a thread.
        if _inflight >= _API_GLOBAL_CONCURRENCY:
            log.warning(
                "[concurrency] queue full (cap=%d) — refusing %s %s",
                _API_GLOBAL_CONCURRENCY, request.method, request.url.path,
            )
            return PlainTextResponse(
                "Server at capacity. Retry later.",
                status_code=429,
                headers={"Retry-After": str(_API_QUEUE_RETRY_AFTER)},
            )
        _inflight += 1
        try:
            return await call_next(request)
        finally:
            _inflight -= 1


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

    # Middleware run-order on each request (Starlette stacks them in
    # reverse — the *last* added is the outermost / first to run).
    #
    # Desired run-order (outside → in):
    #   1. RequestID — bind req= so every other layer can log with it
    #   2. BodySizeLimit — refuse oversize payloads before they consume
    #      a concurrency slot or reach an expensive route
    #   3. GlobalConcurrency — cap simultaneous heavy requests
    #   4. CORS (when configured)
    #   5. GZip — innermost so we don't compress 413/429 short replies
    #
    # ``add_middleware`` order below is therefore the REVERSE of the desired
    # run-order. Edits here must respect that or the layering breaks.
    app.add_middleware(GZipMiddleware, minimum_size=1024)

    cors_origins = _resolve_cors_origins()
    if cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    app.add_middleware(GlobalConcurrencyMiddleware)
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=_API_MAX_BODY_BYTES)
    app.add_middleware(RequestIDMiddleware)

    register_routes(app, limiter)
    return app


app = create_app()
