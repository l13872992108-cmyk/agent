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
        return state, []

    demoted = dict(state)
    demoted["status"] = "blocked"
    demoted["is_final"] = False
    demoted["user_action_required"] = "retry"
    demoted["gate_id"] = None
    demoted["blocking_reason"] = "missing_required_output:" + ",".join(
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
