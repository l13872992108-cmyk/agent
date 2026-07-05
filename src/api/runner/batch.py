"""Batch (non-streaming) turn execution: ``run_skill`` + ``chat`` + ``_run_turn``.

Used by ``POST /start`` and ``POST /chat`` (sync) and by the ``async``
task wrappers in ``runner.py``. The streaming counterparts live in
``runner_stream.py`` and share the SDK client pool defined in
``runner_pool.py``.

Includes manifest-driven outputs retry: when a turn lands ``done=true``
but the declared ``csip.outputs`` aren't correctly produced (missing /
empty / non-UTF-8 for text types), the platform nudges the LLM **on the
same SDK conversation** — same pattern as ``chat.collect_turn``'s marker
retry. Bounded to one retry; surviving misses propagate as
``warnings=['missing_required_output:<name>']``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

from claude_agent_sdk import ClaudeSDKClient
from claude_agent_sdk._errors import CLIConnectionError

import _load_metrics
from _logging import get_logger, set_session, timed
from _request_timing import request_timing_scope
from _request_timing import set_extras as set_timing_extras
from _request_usage import (
    accumulate_to_session,
    finalize_session_usage,
    request_usage_scope,
)
from config import get_request_timeout
from security import (
    check_prompt_injection,
    get_audit_logger,
    register_skill_content,
)
from security.guard import _MARKER_REANCHOR

from .. import csip, inflight, sessions, storage
from ..chat import collect_turn, generate_clean_summary
from . import pool as pool
from . import workspace as ws
from .attachments import write_attachments
from .stream_classify import (
    _declared_terminal_stage,
    demote_gate_state_if_stage_outputs_missing,
    demote_terminal_state_if_outputs_missing,
)

logger = get_logger("api.runner")
_audit = get_audit_logger()


# ---------------------------------------------------------------------------
# Conversational outputs retry
# ---------------------------------------------------------------------------

# Cap retry collect at 10 min — same as ``chat._RETRY_TIMEOUT_CAP``. We
# mirror it here instead of importing because that constant is a private
# of the marker module and the cap should be specific to *this* retry.
_OUTPUTS_RETRY_TIMEOUT_CAP = 600

# After this many consecutive failed nudges for the same required outputs,
# demote user_action_required to "manual_intervention" so callers (e.g.
# datavibe) stop auto-retrying and surface the blockage to the human.
_OUTPUTS_BLOCK_MAX = 3


def _apply_output_block_escalation(state: dict, prior_output_block_count: int) -> int:
    """Bump the consecutive-block counter on a demoted state and, at the cap,
    flip user_action to ``manual_intervention``. Returns the new count (callers
    use it for messaging). Shared by the batch + SSE (``stream_drive``)
    outputs-retry paths so the escalation rule lives in one place."""
    block_count = prior_output_block_count + 1
    state["output_block_count"] = block_count
    if block_count >= _OUTPUTS_BLOCK_MAX:
        state["user_action_required"] = "manual_intervention"
    return block_count


def _build_outputs_retry_prompt(
    issues: list[tuple[str, str]],
    workspace: Path | None = None,
    *,
    terminal_stage: str | None = None,
) -> str:
    """Compose the corrective ``[平台校验]`` user message for the retry.

    Listing each issue with its specific reason (missing / empty /
    invalid_utf8) lets the LLM choose the right corrective action — write
    a fresh file, replace an empty one, or re-encode a binary blob —
    without us having to spell out a generic "please fix it" instruction.

    When ``workspace`` is supplied the prompt also lists the files currently
    in ``output/`` so a model that mis-named the file can rename rather than
    regenerate from scratch.
    """
    from .outputs_probe import format_present_files_hint

    found: list[str] = []
    if workspace is not None:
        output_dir = workspace / "output"
        if output_dir.is_dir():
            found = sorted(p.name for p in output_dir.iterdir() if p.is_file())

    bullets = []
    needs_marker_retry = False
    for name, reason in issues:
        if reason == "terminal_stage_not_allowed":
            needs_marker_retry = True
            if terminal_stage:
                bullets.append(
                    f"- `{name}`：你把工作流提前标成了 completed。"
                    f"只有 `{terminal_stage}` 这个 stage 可以返回 `status=completed`；"
                    f"当前这个 stage 先继续推进，不要在这里结束工作流。"
                )
            else:
                bullets.append(
                    f"- `{name}`：你把工作流提前标成了 completed。"
                    "当前这个 stage 还不能结束工作流；请改回非 completed 状态。"
                )
            continue
        if reason == "missing":
            bullets.append(
                f"- `{name}`：在 output/ 目录下找不到。"
                f"用 Write 工具，**file_path 直接写 `output/{name}`**"
                "（你的工作目录已经是 session workspace，不要加 `workspace/` 前缀，"
                "否则会写到 `workspace/output/` 这种错位置）。"
            )
        elif reason == "empty":
            bullets.append(
                f"- `{name}`：文件存在但为空（0 字节）。"
                f"用 Write 工具 file_path=`output/{name}` 重新写入完整内容。"
            )
        elif reason == "invalid_utf8":
            bullets.append(
                f"- `{name}`：声明为文本类型但内容不是有效 UTF-8。"
                f"用 Write 工具 file_path=`output/{name}` 写入纯文本内容（不要写入二进制）。"
            )
        else:
            bullets.append(f"- `{name}`：{reason}")

    if needs_marker_retry:
        tail = (
            "\n\n请修正后重新输出一条正确的 [STATE: stage="
            f"{terminal_stage or '...'} status=completed user_action=none] marker，"
            "不要猜别的 stage 名，也不要在这个 stage 标成 completed。"
        )
    else:
        tail = (
            "\n\n请修正后回应一句简短确认（不需要重写 [STATE: ...] marker，"
            "也不需要解释原因，专注修正即可）。"
        )

    return (
        "[平台校验] 你声明的 csip.outputs 必填产物有以下问题：\n"
        + "\n".join(bullets)
        + format_present_files_hint(found)
        + tail
    )


def _attach_request_usage(finalized: dict, request_usage, session_id: str) -> None:
    """Inject ``total_tokens`` into the response dict and strip ``cost_usd``.

    Called inside ``run_skill`` / ``chat`` (within the ``request_usage_scope``)
    just before returning. The same dict is what async-mode persists into
    ``async_result``, so both sync and async paths see the same shape.

    ``cost_usd`` is removed at the boundary — the SDK's USD figure is computed
    against its bundled-CLI pricing table and doesn't reflect third-party
    gateway billing, so it's misleading to integrators. The internal
    ``[turn-usage]`` log still records it for ops triage.

    Session-level accumulation (and the ``[session-usage]`` emission on
    ``done=true``) deliberately fires *outside* the ``request_usage_scope``
    so the log order is request-usage → session-usage, matching the
    causal flow "this request finished, now roll into the session total".
    """
    finalized["total_tokens"] = request_usage.to_dict()
    finalized.pop("cost_usd", None)


def _record_request_into_session(session_id: str, request_usage, done: bool) -> None:
    """Roll the finished request into the session accumulator; on ``done``
    emit ``[session-usage]`` and clear. Must be called *after* the
    ``request_usage_scope`` exits so logs land in the natural order."""
    accumulate_to_session(session_id, request_usage)
    # One completed request for the load window's throughput counter (any
    # outcome). Both run_skill and chat funnel through here.
    _load_metrics.record_request_done(_load_metrics.skill_for(session_id))
    if done:
        finalize_session_usage(session_id, logger)
        # Terminal lifecycle marker — see ``sessions.log_close``. Pairs with
        # the TTL-eviction ``[session-cleanup]`` in ``api/sessions.py``.
        sessions.log_close(logger)


def _sum_opt(a, b):
    if a is None and b is None:
        return None
    return (a or 0) + (b or 0)


async def _collect_with_outputs_retry(
    client: ClaudeSDKClient,
    catalog: csip.StageCatalog,
    workspace: Path | None,
    *,
    timeout: int,
    on_sdk_session_id=None,
    prior_output_block_count: int = 0,
) -> dict:
    """Wrap ``collect_turn`` with conversational outputs retry.

    On ``done=true`` with declared outputs and a real workspace path,
    walk the manifest, identify required failures (missing / empty /
    non-UTF-8 text), nudge the LLM on the same SDK conversation, and
    merge the retry frame's metadata back into the original turn.

    ``allow_retry=False`` on the retry's own ``collect_turn`` keeps the
    marker re-injection logic from compounding — if the retry response
    has no marker, fall back to the current state rather than triggering
    yet another nudge.
    """
    turn = await collect_turn(
        client,
        catalog,
        timeout=timeout,
        on_sdk_session_id=on_sdk_session_id,
    )
    if not catalog.outputs or workspace is None:
        return turn
    if not turn.get("done"):
        # Non-terminal turn pausing at a step gate: enforce that stage's
        # declared intermediate files exist before the gate hands back to the
        # user. No nudge (the gate hands back regardless) — demote the state in
        # place, mirroring the SSE path's per-gate guard so batch + stream
        # enforce the same contract.
        demoted_state, gate_issues = demote_gate_state_if_stage_outputs_missing(
            turn.get("session_state"), workspace, catalog.outputs
        )
        if gate_issues:
            logger.warning(
                "[outputs-gate] step-gate state demoted to blocked — "
                "required output(s) missing: %s",
                [f"{n}:{r}" for n, r in gate_issues],
            )
            turn = dict(turn)
            turn["session_state"] = demoted_state
            turn["warnings"] = [f"missing_stage_output:{n}" for n, _ in gate_issues]
        return turn

    from ..storage.scanner import collect_declared_outputs, required_issues

    issues = required_issues(collect_declared_outputs(workspace, list(catalog.outputs)))
    if not issues:
        return turn

    # App-log line mirrors the audit row so a single grep on the request's
    # sid reveals the outputs-retry trigger without having to cross-reference
    # ``agent_audit.log``. Audit log keeps its tamper-evident copy too.
    logger.info(
        "[outputs-retry] nudging LLM — %d required output(s) failed: %s",
        len(issues),
        [f"{n}:{r}" for n, r in issues],
    )
    _audit.warning(
        "MANIFEST_RETRY workspace=%s issues=%s",
        workspace,
        [(n, r) for n, r in issues],
    )
    await client.query(
        _build_outputs_retry_prompt(
            issues,
            workspace,
            terminal_stage=_declared_terminal_stage(catalog.outputs),
        )
    )
    retry = await collect_turn(
        client,
        catalog,
        timeout=min(timeout, _OUTPUTS_RETRY_TIMEOUT_CAP),
        allow_retry=False,
    )

    merged = dict(turn)
    # Use the retry's prose when present (the LLM's "wrote it" ack);
    # otherwise keep the original status=completed message so downstream
    # summary generation has something to work with.
    if retry.get("message"):
        merged["message"] = retry["message"]
    merged["duration_ms"] = _sum_opt(turn.get("duration_ms"), retry.get("duration_ms"))
    merged["cost_usd"] = _sum_opt(turn.get("cost_usd"), retry.get("cost_usd"))
    # Prefer the retry's session_state only if it's still terminal — a
    # mid-state marker would falsely re-open the workflow on the client.
    retry_state = retry.get("session_state") or {}
    if retry_state.get("status") == "completed":
        merged["session_state"] = retry_state
        merged["done"] = True

    demoted_state, issues_after = demote_terminal_state_if_outputs_missing(
        merged.get("session_state"), workspace, catalog.outputs
    )
    if issues_after:
        # Mirror ``[csip-retry-result] outcome=fallback_unstructured`` so the
        # two retry families parse the same way: outcome=resolved when the
        # retry recovered every required output; outcome=degraded when at
        # least one required file is still missing/empty after the nudge.
        logger.warning(
            "[outputs-retry-result] outcome=degraded surviving=%s",
            [f"{n}:{r}" for n, r in issues_after],
        )
        _audit.warning(
            "MANIFEST_DEGRADED workspace=%s issues=%s",
            workspace,
            [(n, r) for n, r in issues_after],
        )
        # One nudge already failed above, so DON'T lock the workflow as done
        # with a required deliverable still missing — that false-complete
        # strands the user with no report and no PPT button (no ``role=final``
        # resource ever gets registered). Demote to the blocked state from the
        # shared guard and hand control back so the user can re-prompt;
        # looping the nudge would spin forever when the model keeps mis-naming
        # the file.
        surviving = "、".join(n for n, _ in issues_after)
        final_demoted = dict(demoted_state or {})
        block_count = _apply_output_block_escalation(
            final_demoted, prior_output_block_count
        )
        if final_demoted.get("user_action_required") == "manual_intervention":
            msg = (
                f"⚠️ 报告已连续 {block_count} 次未按声明文件名落盘（缺：{surviving}）。"
                "平台已停止自动重试，请人工检查 output/ 目录后重新操作。"
            )
        else:
            msg = (
                f"⚠️ 工作流未完成：声明的必填最终交付物还没写进 output/（缺：{surviving}）。"
                "请回复「重新生成报告」，我会按声明的文件名把母版报告补齐后再交付。"
            )
        merged["session_state"] = final_demoted
        merged["done"] = False
        merged["warnings"] = [f"missing_required_output:{n}" for n, _ in issues_after]
        merged["message"] = msg
    else:
        logger.info(
            "[outputs-retry-result] outcome=resolved required=%d",
            len(issues),
        )
    return merged


# ---------------------------------------------------------------------------
# Per-turn execution
# ---------------------------------------------------------------------------


async def _try_pooled_turn(
    session_id: str,
    prompt: str,
    catalog: csip.StageCatalog,
    workspace: Path | None,
    timeout: int,
    prior_output_block_count: int = 0,
) -> dict | None:
    """Best-effort cache hit. Returns the turn dict on success, ``None`` on
    miss / cached-client failure (caller falls through to the cold path)."""
    cached = pool.get_cached(session_id)
    if cached is None:
        return None
    # Cache hit = the heavy ``client.connect()`` + jsonl-resume replay are
    # skipped. The ``[pool-hit]`` line is the signal in ops dashboards that
    # turn latency for this session is on the warm path; a session that
    # never produces ``[pool-hit]`` between turns means every turn is
    # paying cold-path cost (often because TTL evicted it).
    logger.info("[pool-hit] session=%s", session_id)
    pool.mark_in_use(session_id)
    try:
        try:
            await cached.query(prompt)
            result = await _collect_with_outputs_retry(
                cached,
                catalog,
                workspace,
                timeout=timeout,
                prior_output_block_count=prior_output_block_count,
            )
        except Exception as exc:
            logger.warning(
                "[pool] cached client failed for session=%s: %r — evicting",
                session_id,
                exc,
            )
            pool.evict(session_id)
            try:
                await cached.disconnect()
            except Exception:
                # Cached client teardown is best-effort after an SDK failure.
                pass
            return None
        pool.touch(session_id)
        return result
    finally:
        pool.unmark_in_use(session_id)


@timed("turn")
async def _run_turn(
    *,
    options,
    prompt: str,
    catalog: csip.StageCatalog,
    project_name: str | None,
    session_id: str | None = None,
    prior_output_block_count: int = 0,
) -> dict:
    """Run one CSIP turn against the SDK.

    Hot path: if ``session_id`` is in the pool and the cached client succeeds,
    skip ``connect`` entirely. On any cached-client error we evict and fall
    through to the cold path (fresh ``ClaudeSDKClient(options)``).

    Cold path: build a new client from ``options`` (which include ``resume``
    when chatting), connect, query, collect. On success, cache it for next
    turn. On failure, disconnect and re-raise without caching.

    Both paths run ``_collect_with_outputs_retry`` so any
    ``csip.outputs`` failures get one corrective nudge **inside the same
    SDK conversation** before the turn dict propagates upward.
    """
    timeout = get_request_timeout(project_name)
    workspace = ws.workspace_from_options(options)

    # Early-bind hook (cold path only — the pooled path is always a continue,
    # so its session already has a persisted sdk_session_id). Persists the SDK
    # session id mid-turn so a FIRST turn interrupted by a restart is resumable
    # instead of being downgraded to ``error``. None when the caller didn't
    # opt into pooling (no session_id → nothing to bind against).
    _early_bind: Callable[[str], Awaitable[None]] | None = None
    if session_id is not None:
        _bind_sid = session_id

        async def _do_early_bind(sdk_sid: str) -> None:
            await sessions.bind_sdk_session(_bind_sid, sdk_sid)

        _early_bind = _do_early_bind

    # ② Marker reanchor (recency): append the condensed [STATE: ...] reminder
    # at the end of every turn's user prompt — closest to the generation point.
    # Counters the drift where the opening manifest's marker rules fall out of
    # attention range as the conversation grows. ① (guard.py PostToolUse) covers
    # tool-heavy turns; this covers pure-text continuation turns. The retry nudge
    # path (collect_turn) is separate and intentionally not wrapped.
    prompt = prompt + "\n\n" + _MARKER_REANCHOR

    if session_id is not None:
        cached = await _try_pooled_turn(
            session_id, prompt, catalog, workspace, timeout, prior_output_block_count
        )
        if cached is not None:
            return cached

    if session_id is not None:
        # Reached the cold path → no usable pooled client. The complement of
        # ``[pool-hit]``; pair them in dashboards to compute hit ratio.
        logger.info("[pool-miss] session=%s", session_id)
        pool.mark_in_use(session_id)
    try:
        client = ClaudeSDKClient(options=options)
        await client.connect()
        if session_id is not None:
            inflight.set_client(session_id, client)
        try:
            await client.query(prompt)
            result = await _collect_with_outputs_retry(
                client,
                catalog,
                workspace,
                timeout=timeout,
                on_sdk_session_id=_early_bind,
                prior_output_block_count=prior_output_block_count,
            )
        except Exception as exc:
            # Classify the failure so ``grep '\[turn-failed\]'`` answers
            # "which turn dies and how"; the bare ``raise`` upstream still
            # propagates to the request boundary where it gets a stack
            # trace via ``logger.exception``. ``%r`` on ``exc`` is bounded
            # (the SDK wraps long upstream errors with ``__repr__``), so
            # this single line stays small.
            logger.warning(
                "[turn-failed] cold path type=%s exc=%r",
                type(exc).__name__,
                exc,
            )
            try:
                await client.disconnect()
            except Exception:
                # Cold-path teardown is best-effort while propagating failure.
                pass
            raise

        if session_id is not None:
            await pool.cache_client(session_id, client)
        else:
            # Caller didn't opt into pooling — disconnect now to keep the old
            # "ephemeral client" semantics for any future code path that wants it.
            try:
                await client.disconnect()
            except Exception:
                # Ephemeral client teardown is best-effort after success.
                pass
        return result
    finally:
        if session_id is not None:
            pool.unmark_in_use(session_id)


# ---------------------------------------------------------------------------
# Done-turn finalization (manifest snapshot + clean summary)
# ---------------------------------------------------------------------------


@timed("finalize_done_turn")
async def _finalize_done_turn(
    session_id: str,
    workspace: str,
    turn: dict,
    *,
    model: str | None,
    outputs: tuple = (),
) -> dict:
    """On done=true: register manifest-declared artifacts and shape the
    user-visible summary.

    The conversational outputs retry already ran inside ``_run_turn``
    (see ``_collect_with_outputs_retry``); by the time we get here the
    workspace is in its final state. This function just snapshots it
    via ``save_result`` (manifest-driven) and surfaces any required
    misses that survived the retry as response warnings.
    """
    if not turn.get("done"):
        return turn

    raw_msg = turn.get("message") or ""
    sanitized_text, save_summary = storage.save_result(
        session_id,
        raw_msg,
        workspace_dir=workspace,
        outputs=list(outputs),
    )

    warnings: list[str] = [
        f"missing_required_output:{name}" for name in save_summary.missing_required
    ]
    resources = storage.list_session_resources(session_id)
    # One greppable line at done=true so ops can answer "did this session
    # deliver the manifest?" without inspecting the registry. Resources
    # count is the full session view (including any prior turn's artifacts),
    # missing_required is just *this* finalize's misses.
    logger.info(
        "[manifest-collect] artifacts=%d resources=%d missing_required=%d declared=%d",
        len(save_summary.artifacts),
        len(resources),
        len(save_summary.missing_required),
        len(outputs),
    )

    if sanitized_text.strip():
        summary = await generate_clean_summary(sanitized_text, model=model)
    else:
        if resources:
            filenames = ", ".join(r["filename"] for r in resources)
            summary = f"工作流已完成。产出文件：{filenames}。"
        else:
            summary = "工作流已完成。"

    return {
        **turn,
        "message": summary,
        "resources": resources,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Public API — used by main.py (sync) and sessions task wrappers (async)
# ---------------------------------------------------------------------------


@timed("run_skill")
async def run_skill(
    *,
    session_id: str,
    skill_name: str,
    topic: str,
    project_name: str,
    upstream: str | None = None,
    attachments: list | None = None,
) -> dict:
    """Start a fresh skill run bound to ``session_id`` (caller must allocate).

    Steps:
    1. Validate input (prompt injection guard).
    2. Provision per-session workspace from projects/{project}.
    3. Build prompt + label catalog from SKILL.md frontmatter.
    4. Execute one SDK turn.
    5. Persist session metadata + sdk session mapping.
    6. On done=true, finalize artifacts and replace message with clean summary.
    """
    set_session(session_id)
    _load_metrics.bind_session(session_id, skill_name, project_name=project_name or "-")
    # Stamp the request-scope ContextVars so every downstream audit
    # emission (STATE_SOURCE / STATE_TURN_BOUNDARY_VIOLATION / SESSION_SUMMARY)
    # carries skill + project without lookup overhead.
    from _logging import set_project, set_skill, set_upstream

    set_skill(skill_name)
    set_project(project_name or "-")
    set_upstream(upstream or "-")
    with (
        request_timing_scope("run_skill", logger),
        request_usage_scope(logger) as request_usage,
    ):
        # Pre-init [request-summary] extras so the line ALWAYS carries
        # done/status/model/upstream — even when build_options / _run_turn /
        # _finalize_done_turn raises before the success-path set_timing_extras
        # below. Mirrors the stream paths' pre-init pattern. Later calls below
        # override (set_extras is dict.update, last write wins).
        set_timing_extras(
            done=False,
            status="unknown",
            model="-",
            upstream=upstream or "-",
        )
        logger.info(
            "[run-skill-start] skill=%s project=%s topic_len=%d",
            skill_name,
            project_name,
            len(topic),
        )
        await check_prompt_injection(topic)

        workspace = ws.provision_workspace(session_id, project_name)
        attachments_note = write_attachments(workspace, attachments)
        options = csip.build_options(
            project_name,
            cwd_override=str(workspace),
            session_id=session_id,
            upstream_label=upstream,
        )
        # Announce the resolved routing immediately — one grep on the request_id
        # answers "which upstream/model handled this?" without waiting for the
        # [request-summary] line at the end (also useful on errored / timed-out
        # runs that never reach the summary).
        logger.info(
            "[upstream-resolved] upstream=%s model=%s",
            upstream or "-",
            getattr(options, "model", None) or "-",
        )
        skill_prompt = csip.build_skill_prompt(
            skill_name,
            topic,
            str(workspace),
            session_id=session_id,
        )
        # Attachment handling stays out of CSIP prompt construction: append the
        # seeded files' skill-neutral manifest to the built prompt. No-op when
        # there are no attachments (conversational skills unaffected).
        if attachments_note:
            skill_prompt.prompt = f"{skill_prompt.prompt}\n\n{attachments_note}"
        catalog = skill_prompt.catalog
        register_skill_content(session_id, skill_prompt.raw_content)

        turn = await _run_turn(
            options=options,
            prompt=skill_prompt.prompt,
            catalog=catalog,
            project_name=project_name,
            session_id=session_id,
        )

        sdk_session_id = turn.get("sdk_session_id")
        if sdk_session_id:
            await sessions.bind_sdk_session(session_id, sdk_session_id)
        else:
            logger.warning(
                "[no-sdk-session] returned — chat() will not be resumable",
            )

        now = datetime.now(UTC)
        await sessions.upsert(
            session_id,
            {
                "skill_name": skill_name,
                "project_name": project_name,
                "model": getattr(options, "model", None),
                "upstream_label": upstream,
                "created_at": now,
                "last_active_at": now,
                "status": "completed" if turn.get("done") else "active",
                "session_state": turn.get("session_state"),
                "workspace_dir": str(workspace),
            },
        )

        finalized = await _finalize_done_turn(
            session_id,
            str(workspace),
            turn,
            model=getattr(options, "model", None),
            outputs=catalog.outputs,
        )
        finalized["session_id"] = session_id
        # Persist the turn's message + bump the idempotency seq (survives restart).
        finalized["turn_seq"] = await sessions.record_turn_result(
            session_id,
            finalized.get("message", "") or "",
            request_usage.to_dict(),
        )
        _attach_request_usage(finalized, request_usage, session_id)
        # Surface end-of-request facts on the ``[request-summary]`` line so
        # one grep answers "did this finish, and as what" — including the
        # upstream/model that actually handled it (mirrors the start-time
        # ``upstream=X model=Y`` line; here for grep without joining lines).
        set_timing_extras(
            done=bool(finalized.get("done")),
            status=finalized.get("session_state", {}).get("status") or "unknown",
            llm_turns=request_usage.llm_turns,
            search_calls=request_usage.online_search_calls,
            kb_calls=request_usage.knowledge_qa_calls,
            model=getattr(options, "model", None) or "-",
            upstream=upstream or "-",
        )
    # ``request_usage_scope`` and ``request_timing_scope`` have now exited
    # (``[request-usage]`` and ``[request-summary]`` emitted); rolling
    # into the session total + the ``[session-usage]`` line follows so
    # log order is request-usage → request-summary → session-usage,
    # matching causality "this request finished, now roll into session".
    _record_request_into_session(session_id, request_usage, bool(finalized.get("done")))
    return finalized


@timed("chat")
async def chat(*, session_id: str, feedback: str) -> dict:
    """Continue an existing session. Raises ValueError if session unknown."""
    set_session(session_id)
    with (
        request_timing_scope("chat", logger),
        request_usage_scope(logger) as request_usage,
    ):
        # Pre-init [request-summary] extras — see ``run_skill`` for rationale.
        # ``upstream`` is unknown until meta loads (unlike run_skill where it's
        # a function arg), so it starts at ``-`` and is overridden after the
        # meta fetch below.
        set_timing_extras(
            done=False,
            status="unknown",
            model="-",
            upstream="-",
        )
        logger.info("[chat-start] feedback_len=%d", len(feedback))
        await check_prompt_injection(feedback)

        meta = sessions.get(session_id)
        if meta is None:
            raise ValueError(f"Session not found: {session_id}")

        sdk_session_id = sessions.get_sdk_session(session_id)
        if not sdk_session_id:
            raise ValueError(
                f"Session has no SDK resume id (run never produced one): {session_id}"
            )

        project_name = meta.get("project_name")
        # Resume-path guard: re-provision if the TTL janitor reaped the
        # workspace while the (TTL-less) DB row stayed resumable, and refresh
        # its mtime so an actively-used session isn't reaped next sweep. Must
        # run before load_catalog / read_skill_raw below, which read from it.
        workspace = str(
            ws.ensure_workspace(
                session_id,
                project_name,
                meta.get("workspace_dir") or str(ws.workspace_for(session_id)),
            )
        )
        options = csip.build_options(
            project_name,
            model=meta.get("model"),
            resume=sdk_session_id,
            cwd_override=workspace,
            session_id=session_id,
            upstream_label=meta.get("upstream_label"),
        )
        # See ``run_skill`` for the start-time announce rationale.
        logger.info(
            "[upstream-resolved] upstream=%s model=%s",
            meta.get("upstream_label") or "-",
            meta.get("model") or "-",
        )
        prior_output_block_count = int(
            (meta.get("session_state") or {}).get("output_block_count", 0)
        )
        skill_name = meta.get("skill_name") or ""
        _load_metrics.bind_session(
            session_id, skill_name, project_name=project_name or "-"
        )
        # Same ContextVar stamp as run_skill so /chat continuation also
        # writes enriched audit rows.
        from _logging import set_project, set_skill, set_upstream

        set_skill(skill_name)
        set_project(project_name or "-")
        set_upstream(meta.get("upstream_label") or "-")
        catalog = csip.load_catalog(skill_name, workspace)
        # Refresh fingerprints in case the platform restarted between turns
        # (registry is in-memory). Idempotent for the warm path.
        register_skill_content(session_id, csip.read_skill_raw(skill_name, workspace))

        try:
            turn = await _run_turn(
                options=options,
                prompt=feedback,
                catalog=catalog,
                project_name=project_name,
                session_id=session_id,
                prior_output_block_count=prior_output_block_count,
            )
        except CLIConnectionError as exc:
            if "Working directory does not exist" not in str(exc):
                raise
            # TOCTOU backstop for ``ensure_workspace`` above: the janitor
            # reaped the workspace in the gap before the SDK ``connect()``.
            # Re-provision, evict any pooled client bound to the dead cwd,
            # and retry once cold.
            logger.warning(
                "[chat-workspace-heal] session=%s cwd vanished mid-connect — "
                "re-provisioning + retrying",
                session_id,
            )
            evicted = pool.evict(session_id)
            if evicted is not None:
                with suppress(Exception):
                    await evicted.disconnect()
            ws.ensure_workspace(session_id, project_name, workspace)
            turn = await _run_turn(
                options=options,
                prompt=feedback,
                catalog=catalog,
                project_name=project_name,
                session_id=session_id,
                prior_output_block_count=prior_output_block_count,
            )

        await sessions.update(
            session_id,
            {
                "last_active_at": datetime.now(UTC),
                "session_state": turn.get("session_state"),
                "status": "completed" if turn.get("done") else "active",
            },
        )

        finalized = await _finalize_done_turn(
            session_id,
            workspace,
            turn,
            model=meta.get("model"),
            outputs=catalog.outputs,
        )
        finalized["session_id"] = session_id
        # Persist the turn's message + bump the idempotency seq (survives restart).
        finalized["turn_seq"] = await sessions.record_turn_result(
            session_id,
            finalized.get("message", "") or "",
            request_usage.to_dict(),
        )
        _attach_request_usage(finalized, request_usage, session_id)
        set_timing_extras(
            done=bool(finalized.get("done")),
            status=finalized.get("session_state", {}).get("status") or "unknown",
            llm_turns=request_usage.llm_turns,
            search_calls=request_usage.online_search_calls,
            kb_calls=request_usage.knowledge_qa_calls,
            model=meta.get("model") or "-",
            upstream=meta.get("upstream_label") or "-",
        )
    # See ``run_skill`` — log order request-usage → request-summary → session-usage.
    _record_request_into_session(session_id, request_usage, bool(finalized.get("done")))
    return finalized
