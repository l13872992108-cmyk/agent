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

Marker retry: ``stream_turn`` itself stays single-pass and emits
exactly one turn (turn_start → ... → turn_end). The retry that ``batch``
gets via ``collect_turn`` is implemented one level up in
``runner/stream.py:_drive_stream_turn`` — when its drain finishes without
seeing a ``state`` event, it calls ``client.query(_RETRY_NUDGE)`` and
re-drives ``stream_turn`` once, this time consuming events internally
(state captured, turn_start/turn_end not republished). This keeps a
single turn boundary on the wire while matching docs/02 §4.2's
"retry once, then fall back to unstructured" contract across paths.
2026-05-13 chaos run O3 motivated lifting this from a known v1 gap.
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
    RateLimitEvent,
    ResultMessage,
    ServerToolResultBlock,
    ServerToolUseBlock,
    StreamEvent,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
)

from security import (
    StreamingSanitizer,
    classify_upstream_error,
    get_audit_logger,
    sanitize_text,
    scan_output_patterns,
    scrub_csip_marker_for_thinking,
)

from _logging import get_logger

from _request_usage import record_llm_turn

from ..csip import StageCatalog
from ._usage import log_turn_usage
from .marker import default_state, parse_state, strip_markers
from .tool_progress import summarize_tool

logger = get_logger(__name__)

_MAIN = "main"
_THINKING = "thinking"

# Sliding-window size for the text path scrub. Sized to comfortably exceed
# any plausible absolute path the model would reference (PATH_MAX is 4 KiB
# but real ``/Users/...`` references rarely exceed a few hundred chars).
_TEXT_SANITIZER_WINDOW = 1024


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _now_ms() -> int:
    """Wall-clock epoch milliseconds — matches JS ``Date.now()`` shape so
    the frontend can use the value verbatim. Emitted on ``tool_progress``
    so the timer survives page refresh + SSE replay: the client uses the
    server's original start instant instead of the receive instant."""
    return int(datetime.datetime.now(datetime.timezone.utc).timestamp() * 1000)


def _chunks(text: str, n: int) -> list[str]:
    if not text:
        return []
    return [text[i:i + n] for i in range(0, len(text), n)]


def _sanitize(raw: str, *, source: str) -> str:
    """Block-granularity sanitize used for thinking content.

    Thinking blocks are not split mid-sentence by the SDK and the sidecar
    optimises for low-latency display, so the cross-block path-leak risk
    that motivates the streaming sanitizer for ``text`` doesn't apply.

    Adds a thinking-only ``[STATE:...]`` redact on top of the standard
    rules — see ``security.sanitize.scrub_csip_marker_for_thinking`` for
    why this isn't in the global ``_RULES`` (batch path's parse_state runs
    after sanitize and would break if the protocol marker got rewritten).
    """
    cleaned = scrub_csip_marker_for_thinking(sanitize_text(raw))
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
    api_error_status: int | None = None
    last_phase: str | None = None
    text_flush = int(os.environ.get("STREAM_TEXT_BLOCK_FLUSH_CHARS", "512"))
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
                        logger.info("[thinking] len=%d text=%r", len(cleaned), cleaned)
                        yield _THINKING, {
                            "event": "thinking_delta",
                            "data": {"delta": cleaned},
                        }
                    pe = _phase_evt("thinking")
                    if pe:
                        yield pe
                elif isinstance(block, ToolUseBlock):
                    # Raw tool invocations stay hidden from the wire —
                    # operators inspect them via the audit log, and the
                    # raw input may contain paths / tokens we don't want
                    # leaving the platform.
                    #
                    # We do, however, surface a *whitelisted, sanitized*
                    # progress event for known long-running tools (KB
                    # queries, web fetches) so the user sees something
                    # specific instead of the generic "调用工具" rotator
                    # for the 1-5 minutes the tool is blocking. See
                    # ``tool_progress.summarize_tool``.
                    if block.name == "Skill":
                        skill_loaded = True
                    pe = _phase_evt("tool_use")
                    if pe:
                        yield pe
                    summary = summarize_tool(block.name, block.input)
                    if summary is not None:
                        yield _MAIN, {
                            "event": "tool_progress",
                            "data": {
                                **summary,
                                "tool_use_id": block.id,
                                "started_at": _now_ms(),
                            },
                        }
                elif isinstance(block, ToolResultBlock):
                    # Tool results carry the same leakage risk as inputs,
                    # but the wire benefits from a "this tool finished"
                    # signal so the frontend timer can stop. Emit just
                    # the id + an ok flag — never the result body.
                    yield _MAIN, {
                        "event": "tool_progress_done",
                        "data": {
                            "tool_use_id": block.tool_use_id,
                            "ok": not bool(block.is_error),
                        },
                    }
                elif isinstance(block, ServerToolUseBlock):
                    # Server-executed tool calls (advisor / web_search /
                    # code_execution etc.) — claude-agent-sdk 0.1.65 stopped
                    # silently dropping these. Mirror the wire behaviour of
                    # local tool calls: emit a generic ``tool_progress``
                    # event so the frontend can render a spinner; the raw
                    # input never goes to the wire.
                    pe = _phase_evt("tool_use")
                    if pe:
                        yield pe
                    yield _MAIN, {
                        "event": "tool_progress",
                        "data": {
                            "tool": f"server:{block.name}",
                            "tool_use_id": block.id,
                            "started_at": _now_ms(),
                        },
                    }
                elif isinstance(block, ServerToolResultBlock):
                    yield _MAIN, {
                        "event": "tool_progress_done",
                        "data": {
                            "tool_use_id": block.tool_use_id,
                            # Server tool results don't carry an explicit
                            # is_error flag in the SDK shape; assume ok and
                            # let the model's subsequent text reflect any
                            # failure.
                            "ok": True,
                        },
                    }
        elif isinstance(msg, RateLimitEvent):
            # See chat/turn.py::_consume_stream for rationale. We do NOT
            # emit a wire event here — the model's prose already reflects
            # the slowdown and we don't want to leak provider quota state
            # to clients. Audit-only.
            info = msg.rate_limit_info
            logger.warning(
                "[stream-rate-limit] status=%s type=%s utilization=%s resets_at=%s",
                info.status, info.rate_limit_type,
                info.utilization, info.resets_at,
            )
        elif isinstance(msg, StreamEvent):
            # Token-level partials. The streaming UX path here aggregates on
            # the AssistantMessage block boundary and runs a sliding-window
            # path-leak sanitiser between blocks; consuming partial deltas
            # safely requires reworking that pipeline (UTF-8 boundary
            # handling, sanitiser window sizing). Until that lands we drop
            # the partials so flipping ``include_partial_messages=True``
            # doesn't break the wire format.
            pass
        elif isinstance(msg, ResultMessage):
            duration_ms = msg.duration_ms
            cost_usd = msg.total_cost_usd
            sdk_session_id = msg.session_id
            # Surface token usage incl. cache_*_input_tokens so audits can
            # actually verify ``exclude_dynamic_sections=True`` is hitting
            # the upstream prompt cache (the only way to confirm without
            # tcpdump is the per-turn ``cache_read_input_tokens`` field).
            # Format aligned with chat/turn.py so log consumers can parse
            # both paths uniformly. ``msg.usage`` is upstream-shape JSON;
            # we pull well-known fields explicitly *and* dump the raw dict
            # so any future API additions still get captured.
            if isinstance(msg.usage, dict):
                record_llm_turn(
                    log_turn_usage(logger, msg.usage, cost_usd, msg.model_usage)
                )
            if msg.is_error:
                # Mirrors the warning in chat/turn.py::_consume_stream so the
                # streaming path also classifies upstream HTTP failures
                # (claude-agent-sdk 0.1.76 ResultMessage.api_error_status —
                # not yet in pyright's stubs).
                api_error_status = msg.api_error_status  # pyright: ignore[reportAttributeAccessIssue]
                logger.warning(
                    "[stream-result-error] subtype=%s api_status=%s stop_reason=%s",
                    msg.subtype, api_error_status, msg.stop_reason,
                )
            if msg.result and pending_text is None:
                pending_text = msg.result
                # Egress/network failures (squid block, DNS, TCP reset) carry
                # the proxy's error body in ``msg.result``. Replace with a
                # safe message before it flows into marker parsing /
                # ``text_chunk`` emission. Clean upstream API errors pass
                # through unchanged. Mirror of the batch path in turn.py.
                if msg.is_error:
                    classified = classify_upstream_error(pending_text)
                    if classified is not None:
                        safe_msg, category = classified
                        get_audit_logger().warning(
                            "UPSTREAM_ERROR_CLASSIFIED category=%s api_status=%s "
                            "subtype=%s original_len=%d source=stream",
                            category, api_error_status, msg.subtype,
                            len(pending_text),
                        )
                        pending_text = safe_msg

    # End of stream — resolve marker on the held last text block.
    state = default_state()
    if pending_text is not None:
        parsed = parse_state(pending_text, catalog)
        if parsed is not None:
            state = parsed
            # Mirror chat/turn.py: tag subsequent tool calls with this
            # stage and emit STAGE_EXECUTION_PATTERN on transition.
            from security import observe_stage
            from _logging import current_session
            observe_stage(current_session(), state["stage_id"])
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
            "sdk_session_id": sdk_session_id,
            "skill_loaded": skill_loaded,
            "api_error_status": api_error_status,
        },
    }
