"""Streaming counterpart of ``chat/stream.py::collect_turn``.

Yields ``(channel, event)`` pairs as the SDK turn unfolds:

- ``"main"`` — events for ``/chat/stream`` subscribers (turn_start /
  phase / text_chunk / state / turn_end). Tool-use and tool-result
  blocks are intentionally **not** emitted to the wire — they are
  consumed locally so ``skill_loaded`` tracking and phase transitions
  still work, but operators inspect tool invocations via the audit log
  rather than the SSE stream.
- ``"thinking"`` — events for ``/thinking/stream`` sidecar subscribers
  (thinking_chunk only)

The producer task that consumes ``stream_turn`` is responsible for fan-
out, heartbeat injection on a separate timer, and terminal save_result /
clean_summary work — see ``runner._stream_producer``.

Marker retry from the batch path is intentionally not replicated here in
v1; missing markers leave ``done=False`` and no ``state`` event. A
follow-up task can add retry by re-driving ``stream_turn`` against the
same client + a nudge prompt.
"""

from __future__ import annotations

import asyncio
import datetime
import os
import uuid
from typing import AsyncIterator

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeSDKClient,
    ResultMessage,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
)

from security import StreamingSanitizer, sanitize_text, scan_output_patterns

from _logging import get_logger

from ..csip import StageCatalog
from .marker import default_state, parse_state, strip_markers

logger = get_logger(__name__)

_MAIN = "main"
_THINKING = "thinking"

# Sliding-window size for the text path scrub. Sized to comfortably exceed
# any plausible absolute path the model would reference (PATH_MAX is 4 KiB
# but real ``/Users/...`` references rarely exceed a few hundred chars).
_TEXT_SANITIZER_WINDOW = 1024


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _chunks(text: str, n: int) -> list[str]:
    if not text:
        return []
    return [text[i:i + n] for i in range(0, len(text), n)]


def _sanitize(raw: str, *, source: str) -> str:
    """Block-granularity sanitize used for thinking content.

    Thinking blocks are not split mid-sentence by the SDK and the sidecar
    optimises for low-latency display, so the cross-block path-leak risk
    that motivates the streaming sanitizer for ``text`` doesn't apply.
    """
    cleaned = sanitize_text(raw)
    scan_output_patterns(cleaned, source=source)
    return cleaned


async def stream_turn(
    client: ClaudeSDKClient,
    catalog: StageCatalog,
    *,
    timeout: int,
    lang: str = "zh",
    raw_text_sink: list[str] | None = None,
) -> AsyncIterator[tuple[str, dict]]:
    """Drain one ``client.receive_response()`` cycle as SSE event tuples.

    ``raw_text_sink``, when supplied, accumulates the *pre-sanitize* text
    blocks (markers stripped from the final block) so callers can run
    end-of-turn checks like grounding against the model's true output
    rather than the redacted wire view.
    """

    turn_id = uuid.uuid4().hex
    yield _MAIN, {
        "event": "turn_start",
        "data": {"turn_id": turn_id, "started_at": _now_iso()},
    }

    pending_text: str | None = None
    duration_ms: int | None = None
    cost_usd: float | None = None
    sdk_session_id: str | None = None
    skill_loaded = False
    last_phase: str | None = None
    text_flush = int(os.environ.get("STREAM_TEXT_BLOCK_FLUSH_CHARS", "512"))
    thinking_flush = int(os.environ.get("STREAM_THINKING_BLOCK_FLUSH_CHARS", "512"))
    text_sanitizer = StreamingSanitizer(
        window=_TEXT_SANITIZER_WINDOW, source="stream-text",
    )

    def _phase_evt(new_phase: str):
        nonlocal last_phase
        if last_phase != new_phase:
            last_phase = new_phase
            return (_MAIN, {"event": "phase", "data": {"phase": new_phase}})
        return None

    async def _drain():
        async for msg in client.receive_response():
            yield msg

    drain = _drain()
    while True:
        try:
            msg = await asyncio.wait_for(drain.__anext__(), timeout=timeout)
        except StopAsyncIteration:
            break

        if isinstance(msg, AssistantMessage):
            for block in msg.content:
                if isinstance(block, TextBlock):
                    if pending_text is not None:
                        # The previously held text block is now confirmed
                        # not to be the last one — feed it through the
                        # sliding-window sanitizer so a path string that
                        # straddles this block and the next is still
                        # caught when the next block's text arrives.
                        if raw_text_sink is not None:
                            raw_text_sink.append(pending_text)
                        emitted = text_sanitizer.feed(pending_text)
                        for chunk in _chunks(emitted, text_flush):
                            yield _MAIN, {
                                "event": "text_chunk",
                                "data": {"text": chunk},
                            }
                    pending_text = block.text
                    pe = _phase_evt("text")
                    if pe:
                        yield pe
                elif isinstance(block, ThinkingBlock):
                    text = (
                        getattr(block, "thinking", None)
                        or getattr(block, "text", "")
                        or ""
                    )
                    if text:
                        cleaned = _sanitize(text, source="stream-thinking")
                        for chunk in _chunks(cleaned, thinking_flush):
                            yield _THINKING, {
                                "event": "thinking_chunk",
                                "data": {"text": chunk},
                            }
                    pe = _phase_evt("thinking")
                    if pe:
                        yield pe
                elif isinstance(block, ToolUseBlock):
                    # Tool invocations are intentionally hidden from the
                    # wire — operators inspect them via the audit log.
                    # We still consume the block so ``skill_loaded``
                    # tracking and the ``tool_use`` phase transition
                    # continue to work; we just don't emit a tool_use
                    # event to subscribers.
                    if block.name == "Skill":
                        skill_loaded = True
                    pe = _phase_evt("tool_use")
                    if pe:
                        yield pe
                elif isinstance(block, ToolResultBlock):
                    # Tool results are likewise hidden from the wire;
                    # consumed here only to satisfy the isinstance chain.
                    pass
        elif isinstance(msg, ResultMessage):
            duration_ms = msg.duration_ms
            cost_usd = msg.total_cost_usd
            sdk_session_id = msg.session_id
            if msg.result and pending_text is None:
                pending_text = msg.result

    # End of stream — resolve marker on the held last text block.
    state = default_state()
    if pending_text is not None:
        parsed = parse_state(pending_text, catalog)
        if parsed is not None:
            state = parsed
        body = strip_markers(pending_text)
        if body:
            if raw_text_sink is not None:
                raw_text_sink.append(body)
            tail = text_sanitizer.feed(body) + text_sanitizer.flush()
        else:
            # Final block was just the marker — drain any tail held over
            # from prior blocks so it still ships to the client.
            tail = text_sanitizer.flush()
        for chunk in _chunks(tail, text_flush):
            yield _MAIN, {
                "event": "text_chunk",
                "data": {"text": chunk},
            }
    else:
        # No text blocks at all — still drain in case prior feeds left
        # bytes in the buffer (defensive; should be empty here).
        tail = text_sanitizer.flush()
        for chunk in _chunks(tail, text_flush):
            yield _MAIN, {
                "event": "text_chunk",
                "data": {"text": chunk},
            }

    pe = _phase_evt("finalizing")
    if pe:
        yield pe

    if state["status"] != "unstructured":
        yield _MAIN, {
            "event": "state",
            "data": {
                "stage_id": state.get("stage_id"),
                "stage_label": state.get("stage_label"),
                "gate_id": state.get("gate_id"),
                "gate_label": state.get("gate_label"),
                "status": state.get("status"),
                "user_action_required": state.get("user_action_required"),
                "is_final": state.get("is_final"),
            },
        }

    yield _MAIN, {
        "event": "turn_end",
        "data": {
            "turn_id": turn_id,
            "done": state["status"] == "completed",
            "duration_ms": duration_ms,
            "cost_usd": cost_usd,
            "sdk_session_id": sdk_session_id,
            "skill_loaded": skill_loaded,
        },
    }
