"""CSIP `[STATE: ...]` marker grammar — pure, side-effect free.

The marker is the only Runtime↔SDK channel for workflow state. Every helper
here is deterministic and easy to unit test in isolation.
"""

from __future__ import annotations

import re
from typing import Literal, Optional, Tuple

from _logging import get_logger

from ..csip import ALLOWED_STATUSES, ALLOWED_USER_ACTIONS, GATE_STATUSES, StageCatalog

logger = get_logger(__name__)

# Distinguishable parse outcomes. ``None`` (success) and ``"no_marker"``
# (model emitted no marker at all) are the two states callers previously
# could not tell apart from ``parse_state``'s ``None`` return — collapsing
# them caused malformed markers to be reported to clients as identical to
# "completely missing", which hides the distinct "model is confused about
# the protocol shape" failure mode behind the generic ambiguous path.
ParseReason = Literal[
    "no_marker",
    "invalid_status",
    "invalid_user_action",
    "gate_status_without_gate_id",
]

# ``gate`` capture uses ``\S*`` (not ``\S+``) so the regex also matches the
# malformed-but-common shape ``gate=`` (empty value) that some models emit
# when the manifest template is read as "always fill the slot". Without
# this tolerance ``strip_markers`` would leave the entire marker string in
# the user-visible text. ``parse_state`` normalises the empty capture to
# ``None`` so downstream code sees one shape for "no gate".
STATE_MARKER_RE = re.compile(
    r"\[STATE:\s*stage=(\S+)\s+status=(\S+)\s+user_action=(\S+)(?:\s+gate=(\S*))?\]"
)


def find_last_marker(text: str) -> Optional[re.Match[str]]:
    """Return the LAST match in ``text`` (markers are appended per turn)."""
    last: Optional[re.Match[str]] = None
    for match in STATE_MARKER_RE.finditer(text):
        last = match
    return last


def strip_markers(text: str) -> str:
    """Remove all marker substrings; collapse whitespace at the boundaries."""
    return STATE_MARKER_RE.sub("", text).strip()


def parse_state_with_reason(
    text: str, catalog: StageCatalog,
) -> Tuple[Optional[dict], Optional[ParseReason]]:
    """Like :func:`parse_state` but also returns the failure reason.

    Reason vocabulary:

    - ``None`` — success, ``state`` is populated.
    - ``"no_marker"`` — regex found nothing. The model wrote no marker.
    - ``"invalid_status"`` — marker present but ``status=`` value outside
      ``ALLOWED_STATUSES``.
    - ``"invalid_user_action"`` — marker present but ``user_action=`` value
      outside ``ALLOWED_USER_ACTIONS``.
    - ``"gate_status_without_gate_id"`` — marker present with a gate-shaped
      ``status`` (``waiting_for_*``) but no ``gate=<id>`` (or empty value),
      and the entry-clarification backfill didn't apply.

    Callers that only need the state can use :func:`parse_state`; the
    streaming producer uses this richer form to classify a turn's
    terminal state — a malformed-but-recognisable marker becomes a hard
    ``csip_invalid_marker`` error event rather than collapsing into the
    ambiguous ``no marker`` path, so clients can distinguish "model
    refused to emit a marker" from "model tried but got the shape wrong".
    """
    match = find_last_marker(text)
    if match is None:
        return None, "no_marker"

    stage_id, status, user_action, gate_id = match.groups()
    # Normalise empty ``gate=`` capture (see regex comment) to ``None`` so
    # the dict contract is a single shape regardless of whether the model
    # wrote ``... user_action=none`` or ``... user_action=none gate=``.
    gate_id = gate_id or None
    # Backfill ``gate_id`` only on the entry-clarification stage. A wider
    # backfill (all stages with a declared gate) stalls legitimate
    # gateless segments mid-turn in stages 3.5/6 (``in_progress + gate``
    # limbo) since datavibe-backend's ``_should_auto_continue`` then
    # refuses to advance. The narrow form still catches the runaway
    # ``继续`` loop on stage 1 mid-clarification turns that motivated the
    # safety net originally. ``requirement_clarification`` is currently
    # datavibe-specific; lift into SKILL.md frontmatter when a second
    # skill needs it.
    if gate_id is None and stage_id == "requirement_clarification":
        gate_id = catalog.declared_gate_for_stage(stage_id)
    if status not in ALLOWED_STATUSES:
        logger.warning("[csip-marker] invalid status=%s", status)
        return None, "invalid_status"
    if user_action not in ALLOWED_USER_ACTIONS:
        logger.warning("[csip-marker] invalid user_action=%s", user_action)
        return None, "invalid_user_action"
    if status in GATE_STATUSES and not gate_id:
        logger.warning("[csip-marker] gate status=%s without gate_id", status)
        return None, "gate_status_without_gate_id"

    return {
        "stage_id": stage_id,
        "stage_label": catalog.stage_label(stage_id),
        "gate_id": gate_id,
        "gate_label": catalog.gate_label(gate_id),
        "status": status,
        "user_action_required": user_action,
        "blocking_reason": None,
        "summary": None,
        "is_final": status == "completed",
    }, None


def parse_state(text: str, catalog: StageCatalog) -> Optional[dict]:
    """Extract the trailing marker and shape it into a session_state dict.

    Returns None when the marker is absent OR fails vocabulary / gate validation
    (caller treats both as ``unstructured``). Thin wrapper kept for the batch
    path; streaming uses :func:`parse_state_with_reason` to distinguish
    "no marker" from "malformed marker".
    """
    state, _reason = parse_state_with_reason(text, catalog)
    return state


def default_state() -> dict:
    """Fallback state used when no valid marker is observed."""
    return {
        "stage_id": None,
        "stage_label": None,
        "gate_id": None,
        "gate_label": None,
        "status": "unstructured",
        "user_action_required": "none",
        "blocking_reason": None,
        "summary": None,
        "is_final": False,
    }
