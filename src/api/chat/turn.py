"""Per-turn (batch) consumption: drain SDK output, sanitize, parse marker.

Despite the SDK calling its iterator "stream", this is the **non-streaming**
collection path used by ``run_skill`` / ``chat`` — drain to completion,
return one ``_TurnFrame``, no SSE. The SSE counterpart lives in
``api.chat.stream_events``.

Includes TD-006 retry: when the model forgets the trailing ``[STATE: ...]``
marker we send one nudge and retry once before falling back to
``unstructured`` state.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Optional

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeSDKClient,
    ResultMessage,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
)

from security import sanitize_text, scan_output_patterns

from _logging import get_logger, timed
from ..csip import StageCatalog
from .marker import default_state, parse_state, strip_markers

logger = get_logger(__name__)


_RETRY_NUDGE = (
    "Your previous turn did not include the required [STATE: ...] marker. "
    "Append it now as the LAST line of your reply, in the format described in the "
    "skill manifest. Do not repeat earlier prose; respond with only the marker line."
)

_RETRY_TIMEOUT_CAP = 60


@dataclass
class _TurnFrame:
    """Raw aggregate of a single SDK turn before marker post-processing."""

    text: str
    skill_loaded: bool
    sdk_session_id: Optional[str]
    duration_ms: Optional[int]
    cost_usd: Optional[float]


def _append_chunk(chunks: list[str], text: str) -> None:
    """Append text deduped against the last entry (drops stream re-emits)."""
    normalized = text.rstrip()
    if not normalized:
        return
    if chunks and chunks[-1] == normalized:
        return
    chunks.append(normalized)


async def _consume_stream(client: ClaudeSDKClient) -> _TurnFrame:
    """Drain a single client.receive_response() cycle into a _TurnFrame."""
    chunks: list[str] = []
    skill_loaded = False
    sdk_session_id: Optional[str] = None
    duration_ms: Optional[int] = None
    cost_usd: Optional[float] = None

    async for msg in client.receive_response():
        if isinstance(msg, AssistantMessage):
            for block in msg.content:
                if isinstance(block, TextBlock):
                    _append_chunk(chunks, block.text)
                    # First 200 chars of every text chunk — gives operators a
                    # streaming view of what the model is saying without dumping
                    # the full prose into logs (the prose is also returned on
                    # the API response, so duplicating it here is wasteful).
                    # Sanitize before logging: this snippet runs *before* the
                    # turn-level ``sanitize_text`` at the end of the function,
                    # so a token / IP-URL leaked by the model would otherwise
                    # land in ``logs/agent.log`` unredacted.
                    snippet = sanitize_text(block.text).strip().replace("\n", " ")[:200]
                    if snippet:
                        logger.info("[turn-text] %s", snippet)
                elif isinstance(block, ThinkingBlock):
                    # Extended thinking blocks — the model's internal reasoning
                    # before user-visible prose. Hugely useful for debugging why
                    # a turn went one way vs another. Log full text at DEBUG,
                    # snippet at INFO so default logs stay readable.
                    text = getattr(block, "thinking", None) or getattr(block, "text", "") or ""
                    sanitized_text = sanitize_text(text)
                    snippet = sanitized_text.strip().replace("\n", " ")[:300]
                    logger.info("[turn-thinking] len=%d %s", len(text), snippet)
                    logger.debug("[turn-thinking-full] %s", sanitized_text)
                elif isinstance(block, ToolUseBlock):
                    if block.name == "Skill":
                        skill_loaded = True
                    # Inputs already go to the audit log via PreToolUse hook,
                    # but having them on the regular logger too lets ops
                    # correlate "what did the model decide to call" against
                    # neighbouring text/thinking blocks in one timeline.
                    raw_input = getattr(block, "input", None)
                    input_preview = repr(raw_input)[:240] if raw_input is not None else ""
                    logger.info("[turn-tool-use] name=%s id=%s input=%s",
                                block.name, getattr(block, "id", "?"), input_preview)
                elif isinstance(block, ToolResultBlock):
                    # Tool results aren't in audit; this is the only place they
                    # surface. Truncate aggressively — KB queries can return
                    # tens of KB of UGC text we don't want flooding the log.
                    # Tool results may carry attacker-controlled content
                    # (search hits, fetched pages, KB docs) so the same
                    # sanitize rules apply before we log it.
                    content = block.content
                    if isinstance(content, list):
                        text = " ".join(
                            (getattr(c, "text", None) or "") for c in content
                        )
                    else:
                        text = str(content or "")
                    snippet = sanitize_text(text).strip().replace("\n", " ")[:200]
                    logger.info(
                        "[turn-tool-result] tool_use_id=%s is_error=%s len=%d %s",
                        getattr(block, "tool_use_id", "?"),
                        getattr(block, "is_error", False),
                        len(text), snippet,
                    )
        elif isinstance(msg, ResultMessage):
            _append_chunk(chunks, msg.result or "")
            sdk_session_id = msg.session_id
            duration_ms = msg.duration_ms
            cost_usd = msg.total_cost_usd

    sanitized = sanitize_text("\n".join(chunks).strip())
    # Exit-side scan: patterns that suggest the LLM is leaking system state,
    # claiming privileged actions, or echoing injection prose. Audit-only —
    # never blocks the response. See security.constants.OUTPUT_PATTERNS.
    #
    # Scan against the marker-stripped form so the trailing CSIP
    # ``[STATE: stage=...]`` line — which is the protocol channel between
    # runtime and SDK and *expected* in every well-formed turn — doesn't
    # trigger ``skill_manifest_leak``. We still return the un-stripped
    # ``sanitized`` text because ``collect_turn`` needs the marker for
    # ``parse_state`` before its own ``strip_markers`` call shapes the
    # client-facing message.
    scan_output_patterns(strip_markers(sanitized), source="turn")
    return _TurnFrame(
        text=sanitized,
        skill_loaded=skill_loaded,
        sdk_session_id=sdk_session_id,
        duration_ms=duration_ms,
        cost_usd=cost_usd,
    )


def _merge_retry_frame(initial: _TurnFrame, retry: _TurnFrame) -> _TurnFrame:
    """Keep the user-visible prose from the first frame; carry SDK metadata
    from whichever frame produced it; sum cost / duration so accounting reflects
    both LLM round-trips."""
    return _TurnFrame(
        text=initial.text,
        skill_loaded=initial.skill_loaded or retry.skill_loaded,
        sdk_session_id=retry.sdk_session_id or initial.sdk_session_id,
        duration_ms=_sum(initial.duration_ms, retry.duration_ms),
        cost_usd=_sum(initial.cost_usd, retry.cost_usd),
    )


def _sum(a, b):
    if a is None and b is None:
        return None
    return (a or 0) + (b or 0)


@timed("collect_turn")
async def collect_turn(
    client: ClaudeSDKClient,
    catalog: StageCatalog,
    *,
    timeout: int,
    allow_retry: bool = True,
) -> dict:
    """Run one collect cycle; on missing marker send a single nudge (TD-006).

    Returns a turn dict consumed by ``runner.py``: message, skill_loaded, done,
    session_state, sdk_session_id, duration_ms, cost_usd.
    """
    first = await asyncio.wait_for(_consume_stream(client), timeout=timeout)
    state = parse_state(first.text, catalog)

    if state is None and allow_retry:
        logger.info("[CSIP retry] no valid marker — nudging LLM (TD-006)")
        await client.query(_RETRY_NUDGE)
        retry_timeout = min(timeout, _RETRY_TIMEOUT_CAP)
        retry = await asyncio.wait_for(_consume_stream(client), timeout=retry_timeout)
        retry_state = parse_state(retry.text, catalog)
        if retry_state is not None:
            state = retry_state
            first = _merge_retry_frame(first, retry)

    if state is None:
        state = default_state()
        logger.info("[CSIP unstructured] turn produced no parseable marker")
    else:
        logger.info(
            "[CSIP structured] status=%s stage_id=%s gate_id=%s",
            state["status"], state["stage_id"], state["gate_id"],
        )

    return {
        "message": strip_markers(first.text),
        "skill_loaded": first.skill_loaded,
        "sdk_session_id": first.sdk_session_id,
        "session_state": state,
        "done": state["status"] == "completed",
        "duration_ms": first.duration_ms,
        "cost_usd": first.cost_usd,
    }
