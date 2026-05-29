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
import os
import time
from dataclasses import dataclass
from typing import Optional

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
    get_audit_logger,
    observe_stage,
    safe_result_message,
    sanitize_text,
    scan_output_patterns,
)

from _logging import current_session, get_logger, timed
from _request_usage import record_llm_turn
from ..csip import StageCatalog
from ._usage import log_turn_usage
from .marker import default_state, parse_state, strip_markers

logger = get_logger(__name__)


# Retry nudge — sent after a turn finishes without a parseable
# ``[STATE: ...]`` marker. Strong stop-and-emit-marker framing because the
# previous, weaker version ("respond with only the marker line") was
# routinely overridden by skill-level workflow priors: the model treated
# the nudge as a continuation signal and started the next stage instead
# of just appending the marker. Specific guards added based on observed
# failure modes:
#
# - ``STOP`` + ``Do not continue the workflow`` — explicit halt
# - ``Do not advance to the next stage`` — directly contradicts the most
#   common failure mode (datavibe Stage 3.5 → 4 transition)
# - ``Do not call any tool`` — observed turns where the model launched
#   fresh KB queries during retry instead of emitting the marker
# - ``for the turn you just finished`` — clarifies that the marker
#   describes the prior turn's state, not the next one's planned state
# - ``ONLY that single marker line — nothing before it, nothing after it``
#   — caps the response shape so retries are fast and cheap
_RETRY_NUDGE = (
    "Your previous turn did not include the required [STATE: ...] marker.\n\n"
    "STOP. Do not continue the workflow. Do not advance to the next stage. "
    "Do not call any tool. Do not write any new prose or reasoning. Your "
    "only task right now is to append the marker line for the turn you "
    "just finished — not for the stage you would do next.\n\n"
    "Output it in the format described in the skill manifest. Respond "
    "with ONLY that single marker line — nothing before it, nothing after it."
)

# CSIP retry timeout — see ``_compute_retry_timeout``. The constant is a
# *floor*, not a ceiling: heavy projects (datavibe) need retry budgets much
# larger than 60s because the model in practice keeps writing stage outputs
# during the retry pass instead of just emitting the missing marker, and a
# tight cap turns a slow but successful turn into a ``TimeoutError("")`` →
# ``async_status=error`` with an empty error string.
_RETRY_TIMEOUT_FLOOR_SECONDS = 60


def _compute_retry_timeout(main_timeout: int) -> int:
    """Retry budget for the CSIP-marker re-emission turn.

    Scales with the project's main turn timeout so per-project overrides
    (metadata.toml ``request_timeout_seconds``) propagate to retries
    automatically. Heavy turns can spend significant time in retry when
    the model continues writing stage outputs instead of just appending
    the marker; a fixed 60 s cap was empirically too tight for long-turn
    workloads (datavibe Stage 3.5/4/5 collapse).

    - ``main_timeout=300`` (default)         → ``max(60, 75)`` = 75 s
    - ``main_timeout=1800`` (long-turn opt-in) → ``max(60, 450)`` = 450 s
    """
    return max(_RETRY_TIMEOUT_FLOOR_SECONDS, main_timeout // 4)

# Best-effort context-usage probe at end of every turn. The SDK exposes
# ``client.get_context_usage()`` (claude-agent-sdk 0.1.52+) returning a
# breakdown matching the CLI ``/context`` command — total / max tokens,
# percentage, auto-compact threshold. Logging it on every turn lets ops
# spot context saturation before the model starts compacting (which
# changes its behavior — earlier turns become summaries). Set
# ``CONTEXT_USAGE_PROBE=0`` to disable if the probe ever causes latency
# regression. Hard-bounded by ``_CONTEXT_USAGE_PROBE_TIMEOUT`` so a stuck
# CLI can't extend the turn beyond the configured timeout.
_CONTEXT_USAGE_PROBE_ENABLED = os.environ.get(
    "CONTEXT_USAGE_PROBE", "1"
).strip().lower() not in ("0", "false", "no", "")
_CONTEXT_USAGE_PROBE_TIMEOUT = float(
    os.environ.get("CONTEXT_USAGE_PROBE_TIMEOUT_SECONDS", "1.5")
)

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

    # Latency profiling: monotonic-clock from the moment we begin draining
    # (callers invoke client.query() right before, so this is effectively
    # "time since the message was handed to the SDK"). Mirrors the same
    # ``[sdk-latency]`` lines in runner/stream.py so log queries can pull
    # cold-start vs first-thinking vs first-text gaps from either path.
    started_at = time.monotonic()
    first_msg_at: Optional[float] = None
    first_thinking_at: Optional[float] = None
    first_text_at: Optional[float] = None
    first_tool_at: Optional[float] = None

    async for msg in client.receive_response():
        if first_msg_at is None:
            first_msg_at = time.monotonic()
            logger.info(
                "[sdk-latency] first_msg after %.0fms (type=%s)",
                (first_msg_at - started_at) * 1000, type(msg).__name__,
            )
        if isinstance(msg, AssistantMessage):
            for block in msg.content:
                if isinstance(block, TextBlock):
                    if first_text_at is None:
                        first_text_at = time.monotonic()
                        logger.info(
                            "[sdk-latency] first_text after %.0fms",
                            (first_text_at - started_at) * 1000,
                        )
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
                    if first_thinking_at is None:
                        first_thinking_at = time.monotonic()
                        logger.info(
                            "[sdk-latency] first_thinking after %.0fms",
                            (first_thinking_at - started_at) * 1000,
                        )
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
                    if first_tool_at is None:
                        first_tool_at = time.monotonic()
                        logger.info(
                            "[sdk-latency] first_tool after %.0fms (tool=%s)",
                            (first_tool_at - started_at) * 1000, block.name,
                        )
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
                elif isinstance(block, ServerToolUseBlock):
                    # Server-executed tool calls (advisor / web_search /
                    # code_execution etc.) — claude-agent-sdk 0.1.65 stopped
                    # silently dropping these. We don't auto-allow any of
                    # them in the platform's allowlist today, but if a
                    # provider config exposes them they'll flow through;
                    # logging keeps them auditable instead of invisible.
                    raw_input = getattr(block, "input", None)
                    input_preview = repr(raw_input)[:240] if raw_input is not None else ""
                    logger.info(
                        "[turn-server-tool-use] name=%s id=%s input=%s",
                        block.name, getattr(block, "id", "?"), input_preview,
                    )
                elif isinstance(block, ServerToolResultBlock):
                    content = getattr(block, "content", None)
                    text = str(content or "")
                    snippet = sanitize_text(text).strip().replace("\n", " ")[:200]
                    logger.info(
                        "[turn-server-tool-result] tool_use_id=%s len=%d %s",
                        getattr(block, "tool_use_id", "?"), len(text), snippet,
                    )
        elif isinstance(msg, ResultMessage):
            result_text = msg.result or ""
            # ``api_error_status`` is a claude-agent-sdk 0.1.76+ field not yet
            # present in pyright's stubs.
            api_status = msg.api_error_status  # pyright: ignore[reportAttributeAccessIssue]
            # When the SDK reports an error, ``result`` carries whatever body
            # the upstream returned — squid's HTML error page if the egress
            # proxy blocked the host, OR an upstream API rejection body (auth
            # failure / quota / billing) that embeds the provider's identity
            # and billing URLs. ``safe_result_message`` replaces both with a
            # generic safe message (egress signatures, auth/quota signatures,
            # or any hard upstream-rejection HTTP status) so neither infra
            # detail nor provider identity reaches the client. Platform-
            # internal terminations (e.g. max_turns, no status, no signature)
            # still pass through unchanged.
            if msg.is_error:
                classified = safe_result_message(result_text, api_status=api_status)
                if classified is not None:
                    safe_msg, category = classified
                    get_audit_logger().warning(
                        "UPSTREAM_ERROR_CLASSIFIED category=%s api_status=%s "
                        "subtype=%s original_len=%d",
                        category, api_status, msg.subtype,
                        len(result_text),
                    )
                    # The same upstream error usually ALSO surfaced as an
                    # assistant TextBlock earlier this turn (the CLI prints it as
                    # text), already sitting in ``chunks`` verbatim — and
                    # ``sanitize_text`` doesn't redact error prose (provider
                    # name, billing URL). On a classified upstream rejection the
                    # whole turn IS the error, so discard the accumulated leaked
                    # text and keep only the safe message. (Trade-off: a rare
                    # real partial answer before a mid-stream quota hit is
                    # dropped too — leak-prevention wins; original_len is in the
                    # audit line above.)
                    chunks.clear()
                    result_text = safe_msg
            _append_chunk(chunks, result_text)
            sdk_session_id = msg.session_id
            duration_ms = msg.duration_ms
            cost_usd = msg.total_cost_usd
            # Always-on per-run stop signal. ``num_turns`` is the SDK's INTERNAL
            # agentic turn count (tool-use cycles) bounded by ``max_turns`` —
            # distinct from the platform's ``llm_turns`` in [request-summary]
            # (= query/collect cycles, usually 1). This is the headroom signal
            # for "are runs approaching the cap?": grep '[turn-stop]' to audit
            # the sdk_turns distribution + stop_reason without waiting for a
            # run to actually hit the cap. Unconditional (not just is_error) so
            # a max_turns truncation that the SDK doesn't flag as an error is
            # still visible. See docs/93.
            logger.info(
                "[turn-stop] source=batch sdk_turns=%s stop_reason=%s subtype=%s "
                "is_error=%s duration_ms=%s",
                # ``num_turns`` via getattr — observability must never crash a
                # turn if a message shape / SDK version lacks the field.
                getattr(msg, "num_turns", None),
                msg.stop_reason, msg.subtype, msg.is_error, duration_ms,
            )
            # Per-turn token usage. Third-party gateways may diverge from
            # the Anthropic field names, so we log the well-known counts
            # explicitly *and* dump the raw dict for any custom estimator
            # downstream. ``total_cost_usd`` is logged for comparison but
            # treated as advisory only when the backend is a proxy.
            if msg.usage:
                record_llm_turn(
                    log_turn_usage(logger, msg.usage, cost_usd, msg.model_usage)
                )
            # claude-agent-sdk 0.1.76 exposes the upstream HTTP status on
            # error results (e.g. 429 / 500 / 529). Surface it on errored
            # turns so operators can classify failures from one log line
            # instead of fishing in the audit trail. Safe to log — it's a
            # status code, no secrets or model output. ``api_status`` was
            # read once above and reused here.
            if msg.is_error:
                logger.warning(
                    "[turn-result-error] subtype=%s api_status=%s stop_reason=%s",
                    msg.subtype, api_status, msg.stop_reason,
                )
        elif isinstance(msg, RateLimitEvent):
            # SDK rate-limit notifications interleaved with the response
            # stream — surfacing them turns "the turn just felt slow" into
            # an explicit signal. Non-blocking: we still consume the rest
            # of the response. ``rate_limit_info.raw`` may carry vendor
            # extras but ``status`` / ``utilization`` / ``resets_at`` are
            # the cross-vendor common fields.
            info = msg.rate_limit_info
            logger.warning(
                "[turn-rate-limit] status=%s type=%s utilization=%s resets_at=%s",
                info.status, info.rate_limit_type,
                info.utilization, info.resets_at,
            )
        elif isinstance(msg, StreamEvent):
            # Token-level partial-message events — only emitted when
            # ``include_partial_messages=True`` in ClaudeAgentOptions. The
            # batch consumer aggregates on block boundaries via the
            # AssistantMessage path, so partials are not needed here. We
            # drop them defensively so the pipeline doesn't break if the
            # env knob is flipped before the streaming UX rework lands.
            pass

    def _fmt(t: Optional[float]) -> str:
        return f"{(t - started_at) * 1000:.0f}" if t is not None else "n/a"

    logger.info(
        "[sdk-latency] summary first_msg=%sms first_thinking=%sms first_text=%sms first_tool=%sms total=%.0fms",
        _fmt(first_msg_at), _fmt(first_thinking_at),
        _fmt(first_text_at), _fmt(first_tool_at),
        (time.monotonic() - started_at) * 1000,
    )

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


async def _log_context_usage(client: ClaudeSDKClient) -> None:
    """Best-effort probe of ``client.get_context_usage()``; never raises.

    Three failure modes the wrapper has to absorb:
    - ``AttributeError`` if the SDK or pooled client doesn't expose the method
      (e.g. tests pass a duck-typed fake).
    - Timeout — the probe goes over the CLI control channel and could
      coincide with backpressure; bounded by ``_CONTEXT_USAGE_PROBE_TIMEOUT``.
    - Generic exception — the SDK may surface CLI-side errors here; we
      degrade to a single warning rather than failing the whole turn.
    """
    if not _CONTEXT_USAGE_PROBE_ENABLED:
        return
    try:
        usage = await asyncio.wait_for(
            client.get_context_usage(),
            timeout=_CONTEXT_USAGE_PROBE_TIMEOUT,
        )
    except (AttributeError, asyncio.TimeoutError, asyncio.CancelledError):
        return
    except Exception as exc:
        logger.debug("[context-usage] probe failed: %r", exc)
        return

    pct = usage.get("percentage")
    total = usage.get("totalTokens")
    max_tokens = usage.get("maxTokens")
    auto_compact = usage.get("isAutoCompactEnabled")
    model = usage.get("model")
    logger.info(
        "[context-usage] model=%s total=%s/%s pct=%.2f%% auto_compact=%s",
        model, total, max_tokens,
        (pct * 100.0) if isinstance(pct, float) and pct <= 1.0 else (pct or 0.0),
        auto_compact,
    )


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

    retry_triggered = False
    retry_duration_ms: Optional[int] = None
    retry_outcome: Optional[str] = None  # "success" | "fallback_unstructured"

    if state is None and allow_retry:
        retry_triggered = True
        logger.info("[csip-retry] no valid marker — nudging LLM (TD-006)")
        await client.query(_RETRY_NUDGE)
        retry_timeout = min(timeout, _compute_retry_timeout(timeout))
        retry = await asyncio.wait_for(_consume_stream(client), timeout=retry_timeout)
        retry_duration_ms = retry.duration_ms
        retry_state = parse_state(retry.text, catalog)
        if retry_state is not None:
            state = retry_state
            first = _merge_retry_frame(first, retry)
            retry_outcome = "success"
        else:
            retry_outcome = "fallback_unstructured"

    if state is None:
        state = default_state()
        logger.info("[csip-unstructured] turn produced no parseable marker")
    else:
        logger.info(
            "[csip-structured] status=%s stage_id=%s gate_id=%s",
            state["status"], state["stage_id"], state["gate_id"],
        )
        # Tag subsequent tool calls with this stage_id and, on transition,
        # emit the prior stage's STAGE_EXECUTION_PATTERN audit row. Pure
        # observation — see security.execution_pattern.
        observe_stage(current_session(), state["stage_id"])

    if retry_triggered:
        # Structured audit row for retry-frequency analysis. Greppable by
        # ``[csip-retry-result]`` in logs/agent.log; correlated to a session
        # via the ``[sid=...]`` prefix that ``_logging`` adds. Lets ops
        # answer "how often does retry fire?", "which stages forget the
        # marker most?", and "is retry actually rescuing the turn or just
        # delaying the unstructured fallback?" without manually pairing
        # log lines.
        logger.info(
            "[csip-retry-result] outcome=%s stage_after=%s gate_after=%s "
            "status_after=%s retry_duration_ms=%s",
            retry_outcome,
            state.get("stage_id"), state.get("gate_id"), state.get("status"),
            retry_duration_ms,
        )

    await _log_context_usage(client)

    return {
        "message": strip_markers(first.text),
        "skill_loaded": first.skill_loaded,
        "sdk_session_id": first.sdk_session_id,
        "session_state": state,
        "done": state["status"] == "completed",
        "duration_ms": first.duration_ms,
        "cost_usd": first.cost_usd,
    }
