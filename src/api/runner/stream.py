"""Streaming SSE producers + heartbeat + no-subscriber watchdog.

Two entry points share most of their machinery:

- ``_run_skill_stream_producer`` — first-turn streaming start, mirrors the
  setup of ``run_skill`` (workspace provisioning, fresh skill prompt,
  bind sdk_session_id post-turn).
- ``_stream_producer`` — continued chat stream, mirrors ``chat`` (look up
  meta, resume SDK conversation, accept ``feedback`` text).

The body of both — drive ``stream_events.stream_turn``, fan into the two
channels, run done-turn finalization (warnings + summary trailers),
publish errors on cancel, and drain the watchdog/heartbeat sibling tasks
— lives in ``_drive_stream_turn`` so a fix to one path applies to both.
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from claude_agent_sdk import ClaudeSDKClient
from claude_agent_sdk._errors import ProcessError

import config
from config import get_request_timeout
from security import (
    PromptInjectionError,
    check_prompt_injection,
    find_missing_kb_files,
    register_skill_content,
)

from .. import csip
from .. import inflight
from .. import sessions
from .. import storage
from . import pool as pool
from . import workspace as ws
import _load_metrics
from _logging import get_logger, set_session
from _request_timing import (
    finalize as finalize_request_timing,
    set_extras as set_timing_extras,
    start as start_request_timing,
)
from _request_usage import (
    accumulate_to_session,
    finalize_request_usage,
    finalize_session_usage,
    start_request_usage,
)

logger = get_logger("api.runner")


# ---------------------------------------------------------------------------
# Terminal-reason classifier
# ---------------------------------------------------------------------------
#
# After ``_drive_stream_turn`` resolves a turn (incl. one CSIP retry), it
# tags the turn with one of these reasons. Clients use this to decide what
# UI to render at the end of the SSE stream:
#
# - ``workflow_complete``  marker said ``status=completed`` + ``is_final=True``
# - ``awaiting_gate``      marker carries ``gate_id`` → user must approve the gate
# - ``awaiting_user``      marker says ``user_action_required != "none"`` → ask user
# - ``auto_continuing``    marker ``status=in_progress`` + no gate + no user_action
#                          → backend will spawn the next turn automatically
# - ``invalid_marker``     model emitted a recognisable-but-malformed marker AND
#                          the retry also failed. The producer additionally
#                          publishes ``event:error code=csip_invalid_marker``
#                          so clients can short-circuit instead of waiting on
#                          a ``done`` they cannot interpret.
# - ``ambiguous``          no marker after retry — model never tried. Distinct
#                          from ``invalid_marker``: the model wasn't confused
#                          about the shape, it just didn't emit one (e.g.
#                          mid-thinking timeout / refusal).
#
# Distinction matters because ``invalid_marker`` typically indicates a
# protocol-fidelity regression (model forgot ``gate=`` field on
# ``waiting_for_*`` states — observed pattern in 2026-05-23 final_report
# turn), whereas ``ambiguous`` is a transient model-state issue that
# usually self-corrects on the next user turn.


def _classify_terminal_reason(
    state: Optional[dict],
    saw_invalid_marker: bool,
) -> str:
    if state is None or state.get("status") == "unstructured":
        return "invalid_marker" if saw_invalid_marker else "ambiguous"
    if state.get("is_final"):
        return "workflow_complete"
    if state.get("gate_id"):
        return "awaiting_gate"
    user_action = state.get("user_action_required")
    if user_action not in (None, "none"):
        return "awaiting_user"
    if state.get("status") == "in_progress":
        return "auto_continuing"
    return "ambiguous"


# ---------------------------------------------------------------------------
# Heartbeat + no-subscriber watchdog
# ---------------------------------------------------------------------------

async def _heartbeat_emitter(
    main_channel,
    phase_state: dict,
    lang: str,
    *,
    interval_ms: Optional[int] = None,
    quiet_after_ms: int = 500,
) -> None:
    """Emit ``heartbeat`` events on ``main_channel`` during quiet stretches.

    Frontends use the heartbeat ``label`` to rotate placeholder text in
    the in-flight bubble — without this, long thinking / tool-execution
    phases look frozen to the user.

    Behavior:

    - Every ``interval_ms`` (env ``STREAM_HEARTBEAT_INTERVAL_MS``,
      default 1000) publish ``{"event": "heartbeat", "data": {...}}``.
    - Skip the beat when a real event landed within the last
      ``quiet_after_ms`` — avoids piling a heartbeat on top of a fresh
      ``text_chunk`` / ``tool_use`` frame and keeps the rotation tied to
      *idle* time rather than wall-clock time.
    - Read the current phase from ``phase_state["current"]``; the
      producer mutates this when a ``phase`` event flows through.
    - ``phase_state["last_event_at"]`` is the monotonic timestamp of the
      most recent non-heartbeat publish; producer must update it.
    - Cancellation by the producer's ``finally`` is the normal exit;
      ``CancelledError`` propagates so ``asyncio.gather`` can clean up.
    """
    if interval_ms is None:
        interval_ms = int(os.environ.get("STREAM_HEARTBEAT_INTERVAL_MS", "1000"))
    interval = max(interval_ms / 1000, 0.1)
    started_at = time.monotonic()

    from ..chat import heartbeat_labels

    while True:
        await asyncio.sleep(interval)
        now = time.monotonic()
        last_evt = phase_state.get("last_event_at") or 0.0
        # If a real event published within the quiet window, skip this beat
        # so the heartbeat doesn't stomp on freshly-arrived content.
        if (now - last_evt) * 1000 < quiet_after_ms:
            continue
        phase = phase_state.get("current") or "thinking"
        label = heartbeat_labels.pick_label(phase=phase, lang=lang)
        elapsed_ms = int((now - started_at) * 1000)
        try:
            await main_channel.publish({
                "event": "heartbeat",
                "data": {
                    "elapsed_ms": elapsed_ms,
                    "phase": phase,
                    "label": label,
                },
            })
        except Exception:  # nosec — channel may have closed mid-publish
            return


async def _no_subscriber_watchdog(
    main_channel, session_id: str, grace_ms: int,
) -> None:
    """Periodically check whether ``main_channel`` still has subscribers.

    If the count drops to zero AND stays there past ``grace_ms``, call
    ``interrupt_turn(session_id)`` so the orphaned turn doesn't keep
    burning SDK time. Sidecar subscribers are intentionally NOT counted —
    sidecar is a passive observer (see streaming spec §9.3).
    """
    # Lazy import: ``interrupt_turn`` lives in the package ``__init__`` and
    # transitively imports this stream module — importing it eagerly would
    # cycle. Per-call import is cheap (one dict lookup after first call).
    from . import interrupt_turn

    poll_ms = max(min(grace_ms // 4, 5000), 250)
    empty_since: Optional[float] = None
    while True:
        await asyncio.sleep(poll_ms / 1000)
        count = getattr(main_channel, "subscriber_count", 0)
        if count > 0:
            empty_since = None
            continue
        now = time.monotonic()
        if empty_since is None:
            empty_since = now
            continue
        if (now - empty_since) * 1000 >= grace_ms:
            logger.warning(
                "[stream] no subscribers for %s after %dms; interrupting",
                session_id, grace_ms,
            )
            try:
                await interrupt_turn(session_id)
            except Exception as exc:
                logger.warning(
                    "[stream] watchdog interrupt failed for %s: %r",
                    session_id, exc,
                )
            return


# ---------------------------------------------------------------------------
# Orphan resume-id detection
# ---------------------------------------------------------------------------

# Stderr signature emitted by the bundled ``claude`` CLI when ``--resume <id>``
# points at a jsonl file that no longer exists. Triggered most commonly when
# the container's overlay layer was wiped (``podman rm``) before
# ``/root/.claude/projects`` was persisted to a host volume — the platform
# SQLite ``sessions.sdk_session_id`` survives the wipe but its target jsonl
# does not, so the next resume attempt exits 1. After the deploy script
# learns to mount ``claude-projects/`` this stops happening for new sessions,
# but pre-existing orphans + cross-machine migrations still need the
# self-heal path here.
_ORPHAN_RESUME_RE = re.compile(r"No conversation found with session ID:")


def _is_orphan_resume_error(session_id: str, exc: BaseException) -> bool:
    """True iff ``exc`` looks like ``claude --resume <stale-uuid>`` exit 1.

    The SDK transport hardcodes ``ProcessError.stderr="Check stderr output
    for details"`` (subprocess_cli.py:705), so the captured per-line stderr
    buffer (``config.recent_sdk_stderr``) is the only reliable signal —
    inspecting ``exc.stderr`` would always miss.
    """
    if not isinstance(exc, ProcessError):
        return False
    if getattr(exc, "exit_code", None) != 1:
        return False
    for line in config.recent_sdk_stderr(session_id):
        if _ORPHAN_RESUME_RE.search(line):
            return True
    return False


# ---------------------------------------------------------------------------
# Client acquisition (shared between both producers)
# ---------------------------------------------------------------------------

async def _acquire_stream_client(
    session_id: str, options,
) -> tuple[ClaudeSDKClient, bool]:
    """Return (client, came_from_pool). Cold path on miss.

    Emits ``[pool-hit]`` / ``[pool-miss]`` matching the batch path so the
    SSE path's hit ratio shows up on the same dashboard query.
    """
    cached = pool.get_cached(session_id)
    if cached is not None:
        logger.info("[pool-hit] session=%s", session_id)
        return cached, True
    logger.info("[pool-miss] session=%s", session_id)
    client = ClaudeSDKClient(options=options)
    await client.connect()
    return client, False


# ---------------------------------------------------------------------------
# Common drive — used by both producers below
# ---------------------------------------------------------------------------

async def _publish_done_trailers(
    *,
    session_id: str,
    workspace: str | Path,
    accumulated_text: list[str],
    raw_text_sink: list[str],
    catalog: csip.StageCatalog,
    main_channel,
    model: Optional[str],
) -> None:
    """Run save_result + grounding + clean_summary; publish warnings + summary
    + done frames on ``main_channel``. Called only when the turn ended with
    ``done=true``."""
    from ..chat.summary import generate_clean_summary

    raw_text = "\n".join(accumulated_text).strip()
    workspace_str = str(workspace)
    sanitized_text, save_summary = storage.save_result(
        session_id, raw_text,
        workspace_dir=workspace_str, outputs=list(catalog.outputs),
    )
    warnings = [
        f"missing_required_output:{n}" for n in save_summary.missing_required
    ]
    missing_kb = find_missing_kb_files(
        "\n".join(raw_text_sink), workspace_str,
    )
    warnings.extend(f"missing_kb_file:{p}" for p in missing_kb)
    resources = storage.list_session_resources(session_id)
    await main_channel.publish({
        "event": "warnings",
        "data": {"warnings": warnings, "resources": resources},
    })
    if sanitized_text:
        summary_text = await generate_clean_summary(sanitized_text, model=model)
    else:
        if resources:
            files = ", ".join(r["filename"] for r in resources)
            summary_text = f"工作流已完成。产出文件：{files}。"
        else:
            summary_text = "工作流已完成。"
    await main_channel.publish({
        "event": "summary",
        "data": {"summary": summary_text},
    })


async def _publish_resources_mid_turn(
    *,
    session_id: str,
    workspace: str | Path,
    catalog: csip.StageCatalog,
    main_channel,
) -> None:
    """Register output/ deliverables and push a ``warnings``/``resources`` frame
    on a NON-final turn.

    Deliverables are written mid-workflow (the orchestrator writes its report
    at Stage 6, then pauses at the report-confirm gate) but ``_publish_done_
    trailers`` only runs at ``done=true`` — so the client had no resources to
    show until the whole workflow completed, even though the report was on disk
    and the model said so. Run the same manifest registration each turn so the
    result panel populates as soon as the file exists. The clean summary stays
    a done-only trailer; this emits resources only (idempotent UPSERT, so the
    done turn re-registering is harmless).
    """
    if not catalog.outputs:
        return
    _, save_summary = storage.save_result(
        session_id, "", workspace_dir=str(workspace), outputs=list(catalog.outputs),
    )
    resources = storage.list_session_resources(session_id)
    if not resources:
        return
    warnings = [
        f"missing_required_output:{name}" for name in save_summary.missing_required
    ]
    await main_channel.publish({
        "event": "warnings",
        "data": {"warnings": warnings, "resources": resources},
    })


async def _publish_terminal_error(
    *, exc: BaseException, session_id: str, log_tag: str,
    main_channel, thinking_channel,
) -> tuple[bool, str, str]:
    """Publish ``event: error`` on both channels and return
    ``(is_cancel, code, msg)`` for the caller's cleanup branch."""
    is_cancel = isinstance(exc, asyncio.CancelledError)
    # ``content_policy`` is a distinct terminal code so the frontend can stop
    # the SSE silent-retry loop and surface a clear "请求未通过内容审核" toast
    # instead of looking like a transient outage. The message text stays
    # generic — never echo the matched keyword (see _UNTRUSTED_DATA_ANCHOR).
    if isinstance(exc, PromptInjectionError):
        code = "content_policy"
        # Message authoritatively lives on the exception (guard.py:616) —
        # don't duplicate the literal here.
        msg = str(exc)
    elif isinstance(exc, config.UpstreamOptionError):
        # Caller requested an upstream label the project doesn't allow — a
        # request error, not a transient outage. Distinct non-retryable code so
        # the frontend stops the SSE retry loop (mirrors the sync path's HTTP
        # 400 fail-loud). Message is on the exception (no keyword echo concern).
        code = "invalid_upstream"
        msg = str(exc)
    elif is_cancel:
        code = "interrupted"
        msg = "Turn interrupted"
    else:
        code = "stream_failed"
        msg = "Service temporarily unavailable. Please retry."
    logger.warning("[%s] %s for session=%s: %r", log_tag, code, session_id, exc)
    # Mirror the batch path's ``[turn-failed]`` so dashboards can count
    # SDK-failing turns across batch + SSE with one query. Distinguish
    # interrupted (user/watchdog cancel) and content-policy rejection
    # (audited separately via INJECTION_REJECTED) from real SDK failure
    # so we don't false-positive on intentional cancels.
    if not is_cancel and not isinstance(exc, (PromptInjectionError, config.UpstreamOptionError)):
        logger.warning(
            "[turn-failed] stream path type=%s exc=%r",
            type(exc).__name__, exc,
        )
    for ch in (main_channel, thinking_channel):
        try:
            await ch.publish({
                "event": "error",
                "data": {"code": code, "message": msg},
            })
        except Exception:  # nosec — channel may already be closed
            pass
    return is_cancel, code, msg


async def _drive_stream_turn(
    *,
    session_id: str,
    client: ClaudeSDKClient,
    catalog: csip.StageCatalog,
    timeout: int,
    lang: str,
    main_channel,
    thinking_channel,
    phase_state: dict,
    raw_text_sink: list[str],
) -> tuple[bool, list[str], Optional[dict], Optional[int], Optional[float], Optional[str], str]:
    """Drain ``stream_events.stream_turn`` into channels, return summary state.

    Returns: ``(done_flag, accumulated_text, session_state, duration_ms,
    cost_usd, sdk_session_id, terminal_reason)``. ``session_state`` is only
    populated when a ``state`` event flows through (i.e. the marker parsed
    successfully). ``terminal_reason`` is one of the values listed at
    :func:`_classify_terminal_reason` and is also used by this function to
    decide whether to publish ``event:error code=csip_invalid_marker``
    (only when ``terminal_reason == "invalid_marker"``).

    Logs (parity with the batch ``@timed("turn")`` path so a single grep
    of agent.log answers "how long did each stream-mode turn take?" and
    "did each turn emit a clean CSIP marker?"):

    - ``[turn] start`` / ``[turn] end duration_ms=NNN`` around the drain
    - ``[csip-structured] status=... stage_id=... gate_id=...`` once a
      ``state`` event arrives, OR ``[csip-no-marker]`` if the turn
      finishes without one **and** the retry below also failed. The
      stream path now mirrors batch ``collect_turn`` TD-006: missing
      marker → send ``_RETRY_NUDGE`` → re-drive ``stream_turn`` once →
      capture state from the retry (events NOT republished to the wire).
      Retry-only frames are logged via ``[csip-stream-retry]`` and
      ``[csip-stream-retry-result]`` for ops greppability.
    """
    from ..chat import stream_events
    from _request_timing import record_stage as _record_stage

    accumulated_text: list[str] = []
    done_flag = False
    session_state: Optional[dict] = None
    duration_ms: Optional[int] = None
    cost_usd: Optional[float] = None
    sdk_returned: Optional[str] = None
    csip_logged = False
    # Track whether *any* turn (initial or retry) produced a malformed-but-
    # recognisable marker. Distinguishes "no marker emitted" (model didn't
    # try) from "marker shape broken" (model tried, got syntax wrong). The
    # latter escalates to a ``csip_invalid_marker`` error event below; the
    # former falls through to ``terminal_reason=ambiguous``.
    saw_invalid_marker = False

    turn_started_at = time.monotonic()
    logger.info("[turn] start")
    first_msg_at: Optional[float] = None
    first_thinking_at: Optional[float] = None
    first_text_at: Optional[float] = None
    first_tool_at: Optional[float] = None
    try:
        async for ch, evt in stream_events.stream_turn(
            client, catalog, timeout=timeout, lang=lang,
            raw_text_sink=raw_text_sink,
        ):
            if ch == "main":
                await main_channel.publish(evt)
                phase_state["last_event_at"] = time.monotonic()
                event = evt["event"]
                data = evt["data"]
                # Latency profiling: `turn_start` is synthesised by
                # stream_events before the SDK drain begins, so anything
                # else on the main channel is the first SDK-sourced event.
                if event != "turn_start" and first_msg_at is None:
                    first_msg_at = time.monotonic()
                    logger.info(
                        "[sdk-latency] first_msg after %.0fms (event=%s)",
                        (first_msg_at - turn_started_at) * 1000, event,
                    )
                if event == "phase":
                    phase_state["current"] = data.get("phase") or phase_state["current"]
                elif event == "text_chunk":
                    if first_text_at is None:
                        first_text_at = time.monotonic()
                        logger.info(
                            "[sdk-latency] first_text after %.0fms",
                            (first_text_at - turn_started_at) * 1000,
                        )
                    accumulated_text.append(data.get("text", ""))
                elif event in ("tool_progress", "tool_progress_done"):
                    if first_tool_at is None and event == "tool_progress":
                        first_tool_at = time.monotonic()
                        logger.info(
                            "[sdk-latency] first_tool after %.0fms (tool=%s)",
                            (first_tool_at - turn_started_at) * 1000,
                            data.get("name") or data.get("tool") or "?",
                        )
                elif event == "state":
                    session_state = dict(data)
                    # Mirror api.chat.turn._build_turn_dict so log queries
                    # joining stream + batch sessions don't need two greps.
                    logger.info(
                        "[csip-structured] status=%s stage_id=%s gate_id=%s",
                        data.get("status"), data.get("stage_id"), data.get("gate_id"),
                    )
                    csip_logged = True
                elif event == "turn_end":
                    done_flag = bool(data.get("done"))
                    duration_ms = data.get("duration_ms")
                    cost_usd = data.get("cost_usd")
                    sdk_returned = data.get("sdk_session_id")
                    pr = data.get("parse_reason")
                    if pr not in (None, "no_marker"):
                        saw_invalid_marker = True
            else:  # thinking
                if first_thinking_at is None and evt.get("event") == "thinking_delta":
                    first_thinking_at = time.monotonic()
                    logger.info(
                        "[sdk-latency] first_thinking after %.0fms",
                        (first_thinking_at - turn_started_at) * 1000,
                    )
                    if first_msg_at is None:
                        first_msg_at = first_thinking_at
                        logger.info(
                            "[sdk-latency] first_msg after %.0fms (event=thinking_delta)",
                            (first_msg_at - turn_started_at) * 1000,
                        )
                await thinking_channel.publish(evt)

        # If the turn drained cleanly without a CSIP marker, send one nudge
        # and re-drive ``stream_turn`` against the same client. Matches the
        # batch path's TD-006 retry (see ``chat/turn.py:collect_turn``) so
        # the protocol contract in docs/02 §4.2 ("retry once, then fall back
        # to unstructured") holds across batch + stream. Retry events are
        # NOT republished to the wire — the client already saw one complete
        # turn; the retry is a purely internal patch to recover the missing
        # marker. Bounded to one attempt; cost/duration get merged. Discovered
        # by 2026-05-13 chaos run O3 — workflow stalls at stage transitions
        # when model forgets the marker.
        if not csip_logged:
            from ..chat.turn import _RETRY_NUDGE
            logger.info("[csip-stream-retry] no marker — nudging LLM")
            retry_started_at = time.monotonic()
            try:
                await client.query(_RETRY_NUDGE)
                async for ch, evt in stream_events.stream_turn(
                    client, catalog, timeout=timeout, lang=lang,
                    raw_text_sink=None,  # retry should emit only the marker; don't pollute outer sink
                ):
                    if ch != "main":
                        continue
                    event = evt["event"]
                    data = evt["data"]
                    if event == "state":
                        session_state = dict(data)
                        logger.info(
                            "[csip-structured] status=%s stage_id=%s gate_id=%s (after retry)",
                            data.get("status"), data.get("stage_id"), data.get("gate_id"),
                        )
                        csip_logged = True
                    elif event == "turn_end":
                        if data.get("duration_ms"):
                            duration_ms = (duration_ms or 0) + int(data["duration_ms"])
                        if data.get("cost_usd"):
                            cost_usd = (cost_usd or 0.0) + float(data["cost_usd"])
                        # Retry can ALSO produce a malformed marker
                        # (the model often repeats the same syntax error
                        # — see 2026-05-23 final_report turn at
                        # 01:39:36/01:39:42 where both passes emitted
                        # ``status=waiting_for_choice`` with no ``gate=``).
                        # Capturing parse_reason here lets the post-retry
                        # classifier promote the turn to ``invalid_marker``
                        # instead of the softer ``ambiguous``.
                        pr = data.get("parse_reason")
                        if pr not in (None, "no_marker"):
                            saw_invalid_marker = True
            except Exception as exc:
                # Retry failure shouldn't break the outer ``finally`` book-
                # keeping — keep the original turn's data and let the
                # csip-no-marker line fire as before.
                logger.warning("[csip-stream-retry] failed: %s", exc)
            retry_duration_ms = (time.monotonic() - retry_started_at) * 1000
            logger.info(
                "[csip-stream-retry-result] outcome=%s retry_duration_ms=%.0f",
                "success" if csip_logged else "still_no_marker", retry_duration_ms,
            )
    finally:
        # Emit even on cancellation / exception so partial-turn audits
        # still see *something*. The duration is wall-clock for the
        # drive call; the SDK's own ``duration_ms`` (if any) lands in
        # ``turn_end`` and is captured separately above.
        #
        # ``no-marker`` (vs the batch path's ``unstructured``) reflects
        # the fallback after retry above also failed — same semantics as
        # batch's ``[csip-unstructured]``. The retry block bridges them so
        # the line now fires only when the model truly refuses to emit a
        # marker despite the nudge.
        if not csip_logged:
            logger.info("[csip-no-marker] turn ended without CSIP marker (retry attempted, still missing)")
        # Wall-clock turn duration measured at the platform — distinct from
        # the SDK-self-reported ``duration_ms`` captured around line 518 from
        # the result message. Both end up under the spec-mandated output field
        # name ``duration_ms=`` but they describe different things; named
        # explicitly here to avoid the shadow.
        turn_wall_ms = (time.monotonic() - turn_started_at) * 1000

        def _fmt(t: Optional[float]) -> str:
            return f"{(t - turn_started_at) * 1000:.0f}" if t is not None else "n/a"

        logger.info(
            "[sdk-latency] summary first_msg=%sms first_thinking=%sms first_text=%sms first_tool=%sms total=%.0fms",
            _fmt(first_msg_at), _fmt(first_thinking_at),
            _fmt(first_text_at), _fmt(first_tool_at), turn_wall_ms,
        )
        logger.info("[turn] end duration_ms=%.0f", turn_wall_ms)
        # Feed the request-timing accumulator so the SSE path's
        # ``[request-summary]`` line lists ``turn_ms`` the same way the
        # batch path does (which gets it for free via ``@timed("turn")``).
        _record_stage("turn", turn_wall_ms)

    terminal_reason = _classify_terminal_reason(session_state, saw_invalid_marker)
    if terminal_reason == "invalid_marker":
        # The model emitted a marker the regex matched but vocabulary /
        # gate validation rejected (e.g. ``status=waiting_for_choice``
        # with no ``gate=<id>``). Retry produced the same error. Surface
        # to the client as a hard ``csip_invalid_marker`` error rather
        # than the soft ``done`` path — the workflow state is genuinely
        # unknown and any client UI that pretends otherwise (showing
        # "still thinking" or "completed") misleads the user. Backend
        # translator short-circuits its loop on ``error``, so the
        # subsequent ``request_end`` / ``done`` from the producer never
        # double-handle for this case.
        logger.warning(
            "[csip-invalid-marker] turn ended with malformed marker; "
            "publishing csip_invalid_marker error event"
        )
        try:
            await main_channel.publish({
                "event": "error",
                "data": {
                    "code": "csip_invalid_marker",
                    "message": (
                        "Model emitted a CSIP marker with invalid syntax "
                        "(missing or malformed required field); workflow "
                        "state is ambiguous for this turn. Try again."
                    ),
                },
            })
        except Exception:  # nosec — channel may be closed mid-publish
            pass

    return (
        done_flag, accumulated_text, session_state,
        duration_ms, cost_usd, sdk_returned, terminal_reason,
    )


# ---------------------------------------------------------------------------
# Producer entry points
# ---------------------------------------------------------------------------

async def _stream_producer(
    *,
    session_id: str,
    feedback: str,
    lang: str,
    main_channel,
    thinking_channel,
) -> None:
    """Run one streaming **continued** chat turn."""
    set_session(session_id)
    logger.info("[stream-chat-start] feedback_len=%d", len(feedback))
    inflight.register_thinking_channel(session_id, thinking_channel)
    grace_ms = int(os.environ.get("STREAM_NO_SUBSCRIBER_GRACE_MS", "30000"))
    watchdog_task = asyncio.create_task(
        _no_subscriber_watchdog(main_channel, session_id, grace_ms),
    )
    phase_state: dict = {"current": "thinking", "last_event_at": 0.0}
    heartbeat_task = asyncio.create_task(
        _heartbeat_emitter(main_channel, phase_state, lang),
    )
    raw_text_sink: list[str] = []
    used_pool = False
    client: Optional[ClaudeSDKClient] = None
    # Per-request token + timing accumulators — manual start/finalize
    # here (not the ``request_usage_scope`` / ``request_timing_scope``
    # context managers) because the existing try/except/finally tree is
    # already deep; wrapping with another ``with`` would re-indent ~80
    # lines for no gain. Both accumulators are torn down in the outer
    # ``finally`` so partial / errored streams still emit their summary.
    request_usage = start_request_usage()
    start_request_timing("stream-chat")
    done_flag = False  # captured in outer finally for session-level emit
    # ``[stream-close]`` reason — answers "did the frontend's thinking
    # state turn off because the turn completed, the user interrupted,
    # or something errored?". Updated to ``completed`` only after the
    # final ``done`` event is published; updated to ``interrupted`` /
    # ``errored`` in the except handler.
    t_stream_start = time.monotonic()
    close_reason: str = "unknown"
    # Pre-init for the [request-summary] line in case meta load fails before
    # we can capture them — keeps the finally block defensive.
    upstream_for_summary: str = "-"
    model_for_summary: str = "-"
    try:
        check_prompt_injection(feedback)
        meta = sessions.get(session_id)
        if meta is None:
            raise ValueError(f"Session not found: {session_id}")
        sdk_session_id = sessions.get_sdk_session(session_id)
        if not sdk_session_id:
            raise ValueError(
                f"Session has no SDK resume id (run never produced one): {session_id}"
            )
        workspace = meta.get("workspace_dir") or str(ws.workspace_for(session_id))
        project_name = meta.get("project_name")
        options = csip.build_options(
            project_name,
            model=meta.get("model"),
            resume=sdk_session_id,
            cwd_override=workspace,
            session_id=session_id,
            upstream_label=meta.get("upstream_label"),
        )
        # Announce + capture upstream/model for the [request-summary] line.
        # See ``runner.batch.run_skill`` for the same announce pattern.
        upstream_for_summary = meta.get("upstream_label") or "-"
        model_for_summary = meta.get("model") or "-"
        logger.info(
            "[upstream-resolved] upstream=%s model=%s",
            upstream_for_summary, model_for_summary,
        )
        skill_name = meta.get("skill_name") or ""
        _load_metrics.bind_session(session_id, skill_name)
        catalog = csip.load_catalog(skill_name, workspace)
        register_skill_content(
            session_id, csip.read_skill_raw(skill_name, workspace),
        )
        timeout = get_request_timeout(project_name)

        # Wrap "connect + query + drive" so we can retry once when the
        # first attempt fails with an orphan ``--resume`` ID. ``pool``
        # bookkeeping stays bound to the attempt — unmark on every exit
        # path so a failed attempt doesn't leave the session marked busy.
        async def _attempt(opts):
            cl, pooled = await _acquire_stream_client(session_id, opts)
            pool.mark_in_use(session_id)
            try:
                await cl.query(feedback)
                drive = await _drive_stream_turn(
                    session_id=session_id,
                    client=cl,
                    catalog=catalog,
                    timeout=timeout,
                    lang=lang,
                    main_channel=main_channel,
                    thinking_channel=thinking_channel,
                    phase_state=phase_state,
                    raw_text_sink=raw_text_sink,
                )
                return cl, pooled, drive
            finally:
                pool.unmark_in_use(session_id)

        try:
            client, used_pool, drive_result = await _attempt(options)
        except ProcessError as exc:
            if not _is_orphan_resume_error(session_id, exc):
                raise
            # Stale sdk_session_id — the jsonl it referenced was wiped from
            # ``/root/.claude/projects`` (most likely by a pre-mount
            # ``podman rm``). Self-heal by retrying without ``--resume`` so
            # the SDK starts a fresh conversation. Caller-visible
            # ``session_id`` stays the same; the SDK-side history is
            # already gone, so we lose nothing additional vs. failing here.
            logger.warning(
                "[stream-fallback] session=%s orphan sdk_session_id=%s — "
                "retrying without resume",
                session_id, sdk_session_id,
            )
            # Pooled client (if any) is also bound to the dead conversation —
            # evict + disconnect so the retry starts cold. Fresh clients from
            # the failed attempt are local to ``_attempt`` and torn down by
            # the SDK on ProcessError; we don't have a handle here.
            evicted = pool.evict(session_id)
            if evicted is not None:
                with suppress(Exception):
                    await evicted.disconnect()
            # Drop the captured stderr lines so a second (unrelated) failure
            # isn't mis-classified by stale "No conversation found" entries.
            config.clear_sdk_stderr_buffer(session_id)
            options = csip.build_options(
                project_name,
                model=meta.get("model"),
                cwd_override=workspace,
                session_id=session_id,
                upstream_label=meta.get("upstream_label"),
            )
            client, used_pool, drive_result = await _attempt(options)

        (
            done_flag, accumulated_text, _state,
            _duration_ms, _cost_usd, sdk_returned, terminal_reason,
        ) = drive_result

        # Rebind sdk_session_id if it changed. Under normal resume this is
        # a no-op (SDK returns the same id); after the fallback it's the
        # critical update that prevents the NEXT turn from tripping on the
        # same orphan UUID still cached in DB.
        if sdk_returned and sdk_returned != sdk_session_id:
            await sessions.bind_sdk_session(session_id, sdk_returned)

        await sessions.update(session_id, {
            "last_active_at": datetime.now(timezone.utc),
            "status": "completed" if done_flag else "active",
        })

        if done_flag:
            await _publish_done_trailers(
                session_id=session_id,
                workspace=workspace,
                accumulated_text=accumulated_text,
                raw_text_sink=raw_text_sink,
                catalog=catalog,
                main_channel=main_channel,
                model=meta.get("model"),
            )
        else:
            # Mid-workflow turn (e.g. report written at Stage 6, paused at the
            # report-confirm gate): register + push resources so the result
            # panel shows the file now, not only after the whole workflow ends.
            await _publish_resources_mid_turn(
                session_id=session_id,
                workspace=workspace,
                catalog=catalog,
                main_channel=main_channel,
            )

        await main_channel.publish({
            "event": "request_end",
            "data": {"total_tokens": request_usage.to_dict()},
        })
        # Carry the platform's terminal classification on the ``done`` event
        # so SSE consumers can branch UI without reconstructing the decision
        # from the prior ``state`` event + retry logs. Values listed at
        # ``_classify_terminal_reason``. Backwards compat: older clients
        # treating ``done`` as a bare lifecycle frame ignore the new field.
        await main_channel.publish({
            "event": "done",
            "data": {"terminal_reason": terminal_reason},
        })
        logger.info("[stream-terminal-reason] %s", terminal_reason)
        close_reason = "completed"

        # Cache the client for the next turn (mirrors batch path
        # behaviour). On failure paths below we drop it.
        if not used_pool:
            await pool.cache_client(session_id, client)
        else:
            pool.touch(session_id)
    except (Exception, asyncio.CancelledError) as exc:
        is_cancel, _code, _msg = await _publish_terminal_error(
            exc=exc, session_id=session_id, log_tag="stream-chat-start",
            main_channel=main_channel, thinking_channel=thinking_channel,
        )
        close_reason = "interrupted" if is_cancel else "errored"
        # If a fresh (non-pooled) client was created, disconnect it; pooled
        # clients stay where they are unless the failure suggests they're
        # broken — for simplicity v1 keeps them.
        if client is not None and not used_pool:
            try:
                await client.disconnect()
            except Exception:
                pass
        if is_cancel:
            raise
    finally:
        watchdog_task.cancel()
        heartbeat_task.cancel()
        for t in (watchdog_task, heartbeat_task):
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        # ``[stream-close]`` is emitted **before** channel.close() so the
        # subscriber-count snapshot reflects whether the frontend was
        # still attached at termination. After ``main_channel.close()``
        # subscribers detach immediately and ``subscriber_count`` is
        # always 0. This is the line a debugger wants when investigating
        # "stop button returned 204 but UI still thinking" — the time
        # between ``[interrupt-recv]`` and this log is exactly the gap
        # between user click and frontend state-update.
        sub_count = getattr(main_channel, "subscriber_count", None)
        logger.info(
            "[stream-close] session=%s reason=%s total_ms=%d subs_at_close=%s "
            "done=%s",
            session_id, close_reason,
            int((time.monotonic() - t_stream_start) * 1000),
            sub_count, done_flag,
        )
        inflight.unregister_thinking_channel(session_id)
        await main_channel.close()
        await thinking_channel.close()
        await inflight.release_stream(session_id)
        set_timing_extras(
            done=done_flag,
            # Mirror batch's status vocabulary ("completed" / "active") so
            # grep recipes that filter ``status=completed`` across paths
            # don't have to know the entrypoint. Stream-specific terminal
            # states (interrupted / errored / unknown) live in the
            # ``[stream-close] reason=`` field, which is the right place
            # for the stream-only nuance.
            status="completed" if done_flag else "active",
            llm_turns=request_usage.llm_turns,
            search_calls=request_usage.online_search_calls,
            kb_calls=request_usage.knowledge_qa_calls,
            model=model_for_summary,
            upstream=upstream_for_summary,
        )
        finalize_request_usage(logger)
        finalize_request_timing(logger)
        # Roll into session totals after [request-usage] / [request-summary]
        # have emitted so log order is request-usage → request-summary →
        # session-usage.
        _load_metrics.record_request_done(_load_metrics.skill_for(session_id))
        accumulate_to_session(session_id, request_usage)
        if done_flag:
            finalize_session_usage(session_id, logger)
            sessions.log_close(logger)


async def _run_skill_stream_producer(
    *,
    session_id: str,
    skill_name: str,
    topic: str,
    project_name: str,
    lang: str,
    main_channel,
    thinking_channel,
    upstream: Optional[str] = None,
) -> None:
    """Streaming counterpart of :func:`runner_batch.run_skill`."""
    set_session(session_id)
    _load_metrics.bind_session(session_id, skill_name)
    logger.info(
        "[stream-skill-start] skill=%s project=%s topic_len=%d",
        skill_name, project_name, len(topic),
    )
    inflight.register_thinking_channel(session_id, thinking_channel)
    grace_ms = int(os.environ.get("STREAM_NO_SUBSCRIBER_GRACE_MS", "30000"))
    watchdog_task = asyncio.create_task(
        _no_subscriber_watchdog(main_channel, session_id, grace_ms),
    )
    phase_state: dict = {"current": "thinking", "last_event_at": 0.0}
    heartbeat_task = asyncio.create_task(
        _heartbeat_emitter(main_channel, phase_state, lang),
    )
    raw_text_sink: list[str] = []
    used_pool = False
    client: Optional[ClaudeSDKClient] = None
    # See ``_stream_producer`` for why these use manual start/finalize
    # instead of the ``request_usage_scope`` / ``request_timing_scope``
    # context managers.
    request_usage = start_request_usage()
    start_request_timing("stream-skill")
    done_flag = False
    # See ``_stream_producer`` for the [stream-close] reason contract.
    t_stream_start = time.monotonic()
    close_reason: str = "unknown"
    # Pre-init for [request-summary] — upstream is a function arg (always
    # bound), model only known after build_options succeeds.
    model_for_summary: str = "-"
    try:
        check_prompt_injection(topic)

        workspace = ws.provision_workspace(session_id, project_name)
        options = csip.build_options(
            project_name, cwd_override=str(workspace), session_id=session_id,
            upstream_label=upstream,
        )
        # See ``runner.batch.run_skill`` for the start-time announce rationale.
        model_for_summary = getattr(options, "model", None) or "-"
        logger.info(
            "[upstream-resolved] upstream=%s model=%s",
            upstream or "-", model_for_summary,
        )
        skill_prompt = csip.build_skill_prompt(skill_name, topic, str(workspace))
        catalog = skill_prompt.catalog
        register_skill_content(session_id, skill_prompt.raw_content)
        timeout = get_request_timeout(project_name)

        client, used_pool = await _acquire_stream_client(session_id, options)
        pool.mark_in_use(session_id)
        try:
            await client.query(skill_prompt.prompt)
            (
                done_flag, accumulated_text, session_state,
                _duration_ms, _cost_usd, sdk_returned, terminal_reason,
            ) = await _drive_stream_turn(
                session_id=session_id,
                client=client,
                catalog=catalog,
                timeout=timeout,
                lang=lang,
                main_channel=main_channel,
                thinking_channel=thinking_channel,
                phase_state=phase_state,
                raw_text_sink=raw_text_sink,
            )

            # Persist session metadata + sdk binding so /chat/stream can
            # resume from this run (mirror run_skill's post-turn block).
            if sdk_returned:
                await sessions.bind_sdk_session(session_id, sdk_returned)
            else:
                logger.warning(
                    "[no-sdk-session] returned — chat() will not be resumable"
                )

            now = datetime.now(timezone.utc)
            await sessions.upsert(session_id, {
                "skill_name": skill_name,
                "project_name": project_name,
                "model": getattr(options, "model", None),
                "upstream_label": upstream,
                "created_at": now,
                "last_active_at": now,
                "status": "completed" if done_flag else "active",
                "session_state": session_state,
                "workspace_dir": str(workspace),
            })

            if done_flag:
                await _publish_done_trailers(
                    session_id=session_id,
                    workspace=workspace,
                    accumulated_text=accumulated_text,
                    raw_text_sink=raw_text_sink,
                    catalog=catalog,
                    main_channel=main_channel,
                    model=getattr(options, "model", None),
                )
            else:
                # Mid-workflow turn: register + push resources now so a report
                # produced at a gate is viewable without waiting for done.
                await _publish_resources_mid_turn(
                    session_id=session_id,
                    workspace=workspace,
                    catalog=catalog,
                    main_channel=main_channel,
                )

            await main_channel.publish({
                "event": "request_end",
                "data": {"total_tokens": request_usage.to_dict()},
            })
            # See ``_stream_producer`` for the rationale on ``terminal_reason``.
            await main_channel.publish({
                "event": "done",
                "data": {"terminal_reason": terminal_reason},
            })
            logger.info("[stream-terminal-reason] %s", terminal_reason)
            close_reason = "completed"

            if not used_pool:
                await pool.cache_client(session_id, client)
            else:
                pool.touch(session_id)
        finally:
            pool.unmark_in_use(session_id)
    except (Exception, asyncio.CancelledError) as exc:
        is_cancel, _code, _msg = await _publish_terminal_error(
            exc=exc, session_id=session_id, log_tag="stream-skill-start",
            main_channel=main_channel, thinking_channel=thinking_channel,
        )
        close_reason = "interrupted" if is_cancel else "errored"
        if client is not None and not used_pool:
            try:
                await client.disconnect()
            except Exception:
                pass
        if is_cancel:
            raise
    finally:
        watchdog_task.cancel()
        heartbeat_task.cancel()
        for t in (watchdog_task, heartbeat_task):
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        sub_count = getattr(main_channel, "subscriber_count", None)
        logger.info(
            "[stream-close] session=%s reason=%s total_ms=%d subs_at_close=%s "
            "done=%s entry=run_skill",
            session_id, close_reason,
            int((time.monotonic() - t_stream_start) * 1000),
            sub_count, done_flag,
        )
        inflight.unregister_thinking_channel(session_id)
        await main_channel.close()
        await thinking_channel.close()
        await inflight.release_stream(session_id)
        set_timing_extras(
            done=done_flag,
            # See ``_stream_producer`` for the status-vocabulary rationale.
            status="completed" if done_flag else "active",
            llm_turns=request_usage.llm_turns,
            search_calls=request_usage.online_search_calls,
            kb_calls=request_usage.knowledge_qa_calls,
            model=model_for_summary,
            upstream=upstream or "-",
        )
        finalize_request_usage(logger)
        finalize_request_timing(logger)
        _load_metrics.record_request_done(_load_metrics.skill_for(session_id))
        accumulate_to_session(session_id, request_usage)
        if done_flag:
            finalize_session_usage(session_id, logger)
            sessions.log_close(logger)
