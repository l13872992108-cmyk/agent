"""Structured application logging — single source of truth for the platform.

Every log line carries ``[sid=<session_id> req=<request_id>]`` automatically:
both flow as ``ContextVar`` and propagate across ``await`` / ``asyncio.to_thread``
boundaries without explicit threading. Set them at request entry; downstream
modules inherit them.

Usage::

    from _logging import get_logger, set_session, set_request, timed, timing

    log = get_logger(__name__)
    log.info("starting work")
    # → "2026-05-08T10:00:00 INFO  api.runner [sid=abcd1234 req=550e8400] starting work"

    @timed("run_skill")
    async def run_skill(...): ...

    with timing("db_write", logger_name=__name__):
        ...

Configuration (call once at startup, e.g. from app factory)::

    from _logging import configure_logging
    configure_logging(level="INFO", log_dir=Path("logs"))

This wires:
- stdout handler (always; container logs / dev)
- ``TimedRotatingFileHandler`` rotating at midnight UTC, retains 14 days
- 3rd-party noise suppression (httpx / httpcore / anyio → WARNING)

The audit logger (``security.audit``) is intentionally NOT routed through here.
It owns its own handler and sets ``propagate=False`` so security events stay
isolated for tamper-evident review.
"""

from __future__ import annotations

import inspect
import logging
import logging.handlers
import os
import sys
import time
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from pathlib import Path
from typing import Callable, Iterator, Optional


# ---------------------------------------------------------------------------
# Context variables (auto-propagate through asyncio)
# ---------------------------------------------------------------------------

_session_id: ContextVar[str] = ContextVar("session_id", default="-")
_request_id: ContextVar[str] = ContextVar("request_id", default="-")


def set_session(session_id: str) -> None:
    _session_id.set(session_id)


def set_request(request_id: str) -> None:
    _request_id.set(request_id)


def current_session() -> str:
    return _session_id.get()


def current_request() -> str:
    return _request_id.get()


@contextmanager
def session_context(session_id: str) -> Iterator[None]:
    """Bind ``session_id`` for the duration of the block; restore on exit."""
    token = _session_id.set(session_id)
    try:
        yield
    finally:
        _session_id.reset(token)


# ---------------------------------------------------------------------------
# Context-aware logger adapter
# ---------------------------------------------------------------------------

class _ContextAdapter(logging.LoggerAdapter):
    def process(self, msg, kwargs):  # type: ignore[override]
        sid = _session_id.get()
        rid = _request_id.get()
        return f"[sid={sid} req={rid[:8]}] {msg}", kwargs


def get_logger(name: str) -> _ContextAdapter:
    """Return a context-aware logger.

    Every call returns a fresh adapter wrapping the named stdlib logger;
    safe to call at module load time (no I/O, no side effects).
    """
    return _ContextAdapter(logging.getLogger(name), {})


# ---------------------------------------------------------------------------
# Timing helpers
# ---------------------------------------------------------------------------

def timed(label: str) -> Callable:
    """Decorator: log start + duration of a function (sync or async).

    Also records the duration into the active
    :mod:`_request_timing` accumulator (silent no-op outside a request
    scope), so the boundary's ``[request-summary]`` line auto-aggregates
    every ``@timed`` stage without explicit per-call wiring.
    """

    def decorator(fn: Callable) -> Callable:
        log = get_logger(fn.__module__)

        if inspect.iscoroutinefunction(fn):
            @wraps(fn)
            async def async_wrapper(*args, **kwargs):
                start = time.monotonic()
                log.info("[%s] start", label)
                try:
                    return await fn(*args, **kwargs)
                finally:
                    dur_ms = (time.monotonic() - start) * 1000
                    log.info("[%s] end duration_ms=%.0f", label, dur_ms)
                    _record_stage_safe(label, dur_ms)
            return async_wrapper

        @wraps(fn)
        def sync_wrapper(*args, **kwargs):
            start = time.monotonic()
            log.info("[%s] start", label)
            try:
                return fn(*args, **kwargs)
            finally:
                dur_ms = (time.monotonic() - start) * 1000
                log.info("[%s] end duration_ms=%.0f", label, dur_ms)
                _record_stage_safe(label, dur_ms)
        return sync_wrapper

    return decorator


@contextmanager
def timing(label: str, *, logger_name: Optional[str] = None) -> Iterator[None]:
    """Inline timing for blocks that aren't naturally a function.

    Also feeds the active :mod:`_request_timing` accumulator so the
    ``[request-summary]`` line picks up the stage automatically.
    """
    log = get_logger(logger_name or __name__)
    start = time.monotonic()
    log.info("[%s] start", label)
    try:
        yield
    finally:
        dur_ms = (time.monotonic() - start) * 1000
        log.info("[%s] end duration_ms=%.0f", label, dur_ms)
        _record_stage_safe(label, dur_ms)


def _record_stage_safe(label: str, duration_ms: float) -> None:
    """Forward to :func:`_request_timing.record_stage`, swallowing import
    races (e.g. during interpreter teardown) so logging never raises."""
    try:
        from _request_timing import record_stage
        record_stage(label, duration_ms)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

# %(name)-22s gives enough room for "api.routes.sessions" without truncating.
_LOG_FORMAT = "%(asctime)s %(levelname)-5s %(name)-22s %(message)s"
_DATE_FORMAT = "%Y-%m-%dT%H:%M:%S"

_DEFAULT_BACKUP_COUNT = 14
_NOISY_THIRD_PARTY = ("httpx", "httpcore", "anyio", "asyncio", "urllib3")


def configure_logging(
    *,
    level: str = "INFO",
    log_dir: Optional[Path] = None,
    log_filename: str = "app.log",
    backup_count: int = _DEFAULT_BACKUP_COUNT,
    rotate_when: str = "midnight",
    rotate_utc: bool = True,
    suppress_noisy: bool = True,
) -> None:
    """Install the canonical handlers on the root logger.

    Idempotent: existing handlers are removed before new ones are added so
    repeated calls (e.g. during tests or reload) don't accumulate sinks.

    Args:
        level: Application log level (``"DEBUG"`` / ``"INFO"`` / ``"WARNING"`` …).
        log_dir: When provided, also write to a ``TimedRotatingFileHandler``
            in this directory. ``None`` skips the file handler — useful in
            dev / tests.
        log_filename: File name within ``log_dir``.
        backup_count: How many rotated files to keep. Default ``14`` (two weeks).
        rotate_when: ``midnight`` / ``H`` (hourly) / ``D`` (daily). See stdlib docs.
        rotate_utc: Rotate at UTC midnight (default) vs local time.
        suppress_noisy: Bump 3rd-party loggers to WARNING.
    """
    root = logging.getLogger()
    root.setLevel(level.upper())

    # Wipe prior handlers — keep this idempotent across reloads / re-init.
    for h in list(root.handlers):
        root.removeHandler(h)
        h.close()

    fmt = logging.Formatter(fmt=_LOG_FORMAT, datefmt=_DATE_FORMAT)

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    root.addHandler(console)

    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.TimedRotatingFileHandler(
            log_dir / log_filename,
            when=rotate_when,
            interval=1,
            backupCount=backup_count,
            encoding="utf-8",
            utc=rotate_utc,
        )
        file_handler.suffix = "%Y-%m-%d"
        file_handler.setFormatter(fmt)
        root.addHandler(file_handler)

    if suppress_noisy:
        for name in _NOISY_THIRD_PARTY:
            logging.getLogger(name).setLevel(logging.WARNING)


def configure_logging_from_env() -> None:
    """Convenience: read ``LOG_LEVEL`` and ``LOG_DIR`` env vars and configure.

    Defaults to writing to ``./logs/agent.log`` (next to the audit log) so
    operators have a single place to inspect. Set ``LOG_DIR=`` (empty) to
    explicitly disable file logging — useful in unit tests where the
    handler would clobber pytest's capture.
    """
    level = os.environ.get("LOG_LEVEL", "INFO")
    log_dir_str = os.environ.get("LOG_DIR")
    if log_dir_str is None:
        log_dir: Path | None = Path("logs")
    elif log_dir_str == "":
        log_dir = None
    else:
        log_dir = Path(log_dir_str)
    configure_logging(level=level, log_dir=log_dir, log_filename="agent.log")
