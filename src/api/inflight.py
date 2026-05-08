"""Per-session in-flight turn registry — concurrency control for /chat and /continue.

The platform's runner accepts one turn at a time per session. Without this
registry, two near-simultaneous requests for the same ``session_id`` would:

- both build / reuse a ``ClaudeSDKClient`` for the same SDK session, racing
  the subprocess's stdin/stdout (cache hit) or the jsonl resume file
  (cache miss). Both failure modes produce silent state divergence.
- /chat blocks for minutes; a client retry / network reconnect would spawn
  a *second* turn rather than attaching to the first.

This module gives endpoints atomic check-or-register semantics:

- ``acquire("attach"|"new"|"conflict")`` — caller decides what to do.
- Same-prompt retry → ``attach`` to the existing ``asyncio.Task`` and await
  its result. Multi-await on a Task is safe; every awaiter gets the same
  resolved value (or the same exception).
- Different-prompt while busy → ``conflict`` (HTTP 409) so the client can
  decide whether to wait, poll status, or back off.
- No in-flight → ``new``; caller's task factory runs inside the global lock,
  so two ``new`` verdicts can't race-register two tasks for the same session.

The registry self-cleans via ``add_done_callback`` — the entry is popped when
the task resolves (success, exception, or cancellation).

Prompt fingerprint is plain SHA-1 of the UTF-8-encoded feedback. Only used
for retry-vs-conflict identity — not security-sensitive, so SHA-1 is fine.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from dataclasses import dataclass
from typing import Callable, Literal


@dataclass
class InFlightTurn:
    """One running turn for a session, shared across attached awaiters."""
    task: asyncio.Task
    prompt_fingerprint: str
    started_at: float


_inflight: dict[str, InFlightTurn] = {}
_lock = asyncio.Lock()


Verdict = Literal["new", "attach", "conflict"]


def fingerprint(prompt: str) -> str:
    """Stable SHA-1 of the prompt text — used to dedupe retries."""
    return hashlib.sha1(prompt.encode("utf-8")).hexdigest()


async def acquire(
    session_id: str,
    prompt_fingerprint: str,
    task_factory: Callable[[], asyncio.Task],
) -> tuple[Verdict, InFlightTurn]:
    """Atomic check-or-register for a session's in-flight turn.

    - ``new``: no entry existed; ``task_factory()`` was called inside the
      lock to create the task and the new ``InFlightTurn`` is registered.
    - ``attach``: an entry exists with the same fingerprint; caller should
      await ``entry.task``. ``task_factory`` is **not** called.
    - ``conflict``: an entry exists with a different fingerprint; caller
      should reject (e.g. HTTP 409) without awaiting. ``task_factory`` is
      **not** called.

    The registry pops the entry automatically when the task finishes.
    """
    async with _lock:
        existing = _inflight.get(session_id)
        if existing is None:
            task = task_factory()
            entry = InFlightTurn(
                task=task,
                prompt_fingerprint=prompt_fingerprint,
                started_at=time.time(),
            )
            _inflight[session_id] = entry
            task.add_done_callback(_make_cleanup(session_id))
            return ("new", entry)
        if existing.prompt_fingerprint == prompt_fingerprint:
            return ("attach", existing)
        return ("conflict", existing)


def _make_cleanup(session_id: str) -> Callable[[asyncio.Task], None]:
    def _cleanup(task: asyncio.Task) -> None:
        # ``add_done_callback`` runs on the loop synchronously; no lock
        # available without a thread-safe primitive. The dict.pop is
        # itself atomic at the GIL level, and the only writer outside
        # this callback is ``acquire`` (which holds ``_lock``), so the
        # worst case is a benign 'already gone' on a double-fire.
        _inflight.pop(session_id, None)
    return _cleanup


def get(session_id: str) -> InFlightTurn | None:
    """Inspection helper for tests and future status endpoints."""
    return _inflight.get(session_id)


def stats() -> dict:
    """Lightweight snapshot for health endpoints."""
    return {
        "size": len(_inflight),
        "session_ids": list(_inflight.keys()),
    }


def reset_for_tests() -> None:
    """Test-only: drop all entries without awaiting tasks. Production code
    must never call this."""
    _inflight.clear()
