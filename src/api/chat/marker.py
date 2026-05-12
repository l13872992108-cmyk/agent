"""CSIP `[STATE: ...]` marker grammar — pure, side-effect free.

The marker is the only Runtime↔SDK channel for workflow state. Every helper
here is deterministic and easy to unit test in isolation.
"""

from __future__ import annotations

import re
from typing import Optional

from _logging import get_logger

from ..csip import ALLOWED_STATUSES, ALLOWED_USER_ACTIONS, GATE_STATUSES, StageCatalog

logger = get_logger(__name__)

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


def parse_state(text: str, catalog: StageCatalog) -> Optional[dict]:
    """Extract the trailing marker and shape it into a session_state dict.

    Returns None when the marker is absent OR fails vocabulary / gate validation
    (caller treats both as ``unstructured``).
    """
    match = find_last_marker(text)
    if match is None:
        return None

    stage_id, status, user_action, gate_id = match.groups()
    # Normalise empty ``gate=`` capture (see regex comment) to ``None`` so
    # the dict contract is a single shape regardless of whether the model
    # wrote ``... user_action=none`` or ``... user_action=none gate=``.
    gate_id = gate_id or None
    if status not in ALLOWED_STATUSES:
        logger.warning("[CSIP marker] invalid status=%s", status)
        return None
    if user_action not in ALLOWED_USER_ACTIONS:
        logger.warning("[CSIP marker] invalid user_action=%s", user_action)
        return None
    if status in GATE_STATUSES and not gate_id:
        logger.warning("[CSIP marker] gate status=%s without gate_id", status)
        return None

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
    }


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
