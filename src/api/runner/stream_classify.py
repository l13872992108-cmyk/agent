"""Terminal-reason classifier for stream turns.

Extracted from ``stream.py`` as part of the P2.1 split: the classification
is a pure function over ``(session_state, saw_invalid_marker)`` with no
SDK / channel coupling, so it lives alone here to keep ``stream.py``
focused on orchestration.

After ``_drive_stream_turn`` resolves a turn (incl. one CSIP retry), it
tags the turn with one of these reasons. Clients use this to decide what
UI to render at the end of the SSE stream:

- ``workflow_complete``  marker said ``status=completed`` + ``is_final=True``
- ``awaiting_gate``      marker carries ``gate_id`` → user must approve the gate
- ``awaiting_user``      marker says ``user_action_required != "none"`` → ask user
- ``auto_continuing``    marker ``status=in_progress`` + no gate + no user_action
                         → backend will spawn the next turn automatically
- ``invalid_marker``     model emitted a recognisable-but-malformed marker AND
                         the retry also failed. The producer additionally
                         publishes ``event:error code=csip_invalid_marker``
                         so clients can short-circuit instead of waiting on
                         a ``done`` they cannot interpret.
- ``ambiguous``          no marker after retry — model never tried. Distinct
                         from ``invalid_marker``: the model wasn't confused
                         about the shape, it just didn't emit one (e.g.
                         mid-thinking timeout / refusal).

Distinction matters because ``invalid_marker`` typically indicates a
protocol-fidelity regression (model forgot ``gate=`` field on
``waiting_for_*`` states — observed pattern in 2026-05-23 final_report
turn), whereas ``ambiguous`` is a transient model-state issue that
usually self-corrects on the next user turn.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any


def demote_terminal_state_if_outputs_missing(
    state: dict | None,
    workspace: str | Path | None,
    outputs: Iterable[Any] | None,
) -> tuple[dict | None, list[tuple[str, str]]]:
    """Guard a ``workflow_complete`` marker against missing required deliverables.

    A turn that claims ``is_final`` / ``status=completed`` while a *required*
    declared output is absent from ``output/`` would lock the client as
    finished with no ``role=final`` resource ever registered — the
    false-complete that strands the user with no report and no PPT button (the
    model wrote the report under an undeclared filename, or not at all). One
    prose nudge already had its chance upstream; rather than loop (the model
    keeps mis-naming the file), demote the terminal state so the conversation
    stays open and the user can re-prompt.

    Returns ``(demoted_state, surviving_issues)`` when a required output is
    missing — ``demoted_state`` is a copy with ``status=blocked``,
    ``is_final=False``, ``user_action_required=retry``. Returns
    ``(state, [])`` unchanged when the turn isn't terminal or every required
    output is present. Shared by the batch retry path and the SSE drive path
    so both enforce the same contract.
    """
    if not state or workspace is None:
        return state, []
    declared = list(outputs or [])
    if not declared:
        return state, []
    if not (state.get("is_final") or state.get("status") == "completed"):
        return state, []

    # Local import keeps the storage layer out of this module's import graph
    # (it's a pure classifier elsewhere) and avoids a runner→storage cycle.
    from ..storage.scanner import collect_declared_outputs, required_issues

    issues = required_issues(collect_declared_outputs(Path(workspace), declared))
    if not issues:
        terminal_stage = _declared_terminal_stage(declared)
        if terminal_stage is None or state.get("stage_id") == terminal_stage:
            return state, []

        stage_id = state.get("stage_id") or "<missing>"
        demoted = dict(state)
        demoted["status"] = "blocked"
        demoted["is_final"] = False
        demoted["user_action_required"] = "retry"
        demoted["gate_id"] = None
        demoted["blocking_reason"] = f"invalid_terminal_stage:{stage_id}"
        return demoted, [(stage_id, "terminal_stage_not_allowed")]

    demoted = dict(state)
    demoted["status"] = "blocked"
    demoted["is_final"] = False
    demoted["user_action_required"] = "retry"
    demoted["gate_id"] = None
    demoted["blocking_reason"] = "missing_required_output:" + ",".join(
        n for n, _ in issues
    )
    return demoted, issues


def _declared_terminal_stage(outputs: Iterable[Any]) -> str | None:
    """Infer the only stage allowed to emit ``status=completed``.

    Staged CSIP outputs are ordered by the skill's frontmatter. The final
    required staged output is the runtime's best generic signal for the stage
    where workflow completion is legal. Skills with no staged required outputs
    keep legacy behavior.
    """
    terminal_stage: str | None = None
    for output in outputs:
        if getattr(output, "required", True) is False:
            continue
        stage = getattr(output, "stage", None)
        if stage:
            terminal_stage = stage
    return terminal_stage


# Statuses where the turn is handing control back to the user at a step's gate
# (as opposed to ``blocked`` / ``error`` — explicit can't-proceed states the
# skill uses for missing hard prerequisites, which must NOT trip the outputs
# guard since the step legitimately produced nothing yet).
_GATE_WAITING_STATUSES = frozenset(
    {"waiting_for_input", "waiting_for_confirmation", "waiting_for_choice"}
)


def demote_gate_state_if_stage_outputs_missing(
    state: dict | None,
    workspace: str | Path | None,
    outputs: Iterable[Any] | None,
) -> tuple[dict | None, list[tuple[str, str]]]:
    """Guard a per-step gate against the step's deliverables being unwritten.

    The terminal guard (:func:`demote_terminal_state_if_outputs_missing`) only
    fires at workflow completion. This sibling enforces *intermediate* files at
    each step's gate: an output declared with ``stage=<id>`` MUST be on disk
    before the turn pauses at that stage's waiting gate. Without this, a step's
    artifact (e.g. the Step 1 isochrone map) narrated only in chat slips past
    its gate — it never reaches the user's results panel, and the workflow
    walks on as if the deliverable existed.

    Fires only when **all** hold:

    - the turn is pausing at a gate (``status`` ∈ :data:`_GATE_WAITING_STATUSES`)
      and not terminal — ``blocked`` / ``error`` are skipped on purpose, so a
      step blocked on a missing hard prerequisite (which produces no file by
      design) is never flagged. Skills MUST emit ``status=blocked`` for the
      hard-prereq case rather than reusing the step-complete waiting status.
    - the current ``stage_id`` has ≥1 *required* output tagged for it, and
    - at least one such output is missing / empty / malformed on disk.

    Returns ``(demoted_state, issues)`` — ``demoted_state`` is a copy with
    ``status=blocked``, ``user_action_required=retry`` so control still returns
    to the user (a gate already does) but the step is not recorded as cleanly
    done. Returns ``(state, [])`` unchanged otherwise. No in-turn nudge: a gate
    hands back to the user regardless, and looping a nudge here would burn
    tokens when the model keeps mis-naming the file (same stance the terminal
    guard takes after its one upstream nudge). Shared by the batch + SSE paths.
    """
    if not state or workspace is None:
        return state, []
    stage_id = state.get("stage_id")
    if not stage_id:
        return state, []
    if state.get("is_final") or state.get("status") not in _GATE_WAITING_STATUSES:
        return state, []
    stage_outputs = [
        o for o in (outputs or []) if getattr(o, "stage", None) == stage_id
    ]
    if not stage_outputs:
        return state, []

    # Local import — same runner→storage cycle avoidance as the terminal guard.
    from ..storage.scanner import collect_declared_outputs, required_issues

    issues = required_issues(collect_declared_outputs(Path(workspace), stage_outputs))
    if not issues:
        return state, []

    demoted = dict(state)
    demoted["status"] = "blocked"
    demoted["is_final"] = False
    demoted["user_action_required"] = "retry"
    demoted["gate_id"] = None
    demoted["blocking_reason"] = "missing_stage_output:" + ",".join(
        n for n, _ in issues
    )
    return demoted, issues


def _classify_terminal_reason(
    state: dict | None,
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
