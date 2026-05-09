"""Per-session skill content registry — for output scrubbing.

At skill load (start-of-session and continued chat), distinctive substrings
of ``SKILL.md`` are extracted and bound to the ``session_id``. Output
sanitisation then calls ``scrub_skill_text(text)`` which looks up the
active session via the logging contextvar and replaces any matching
substring with ``[REDACTED:skill]``.

The goal is to catch *verbatim* echo of skill content into user-facing
prose or thinking. Semantic extraction — paraphrase, translation,
selective summarisation — is **not** in scope; that's a model-side
concern that this layer can't defend against.

Lifecycle: registration is idempotent; cleanup happens on
``runner.evict_idle_clients`` to bound memory across long-running
deployments. ``unregister_skill_content`` is also called explicitly
when the producer ends abnormally so stale fingerprints don't survive.
"""

from __future__ import annotations

import re
import threading

from _logging import current_session

# Distinctive-substring threshold. Below this, the false-positive rate of
# matching unrelated prose is too high. 40 chars is roughly a short
# sentence — long enough to be unlikely to collide with random output.
_MIN_FINGERPRINT_LEN = 40

# Cap fingerprint count per session. Skills with hundreds of long
# sentences are rare; this bounds the per-chunk scrub cost.
_MAX_FINGERPRINTS = 200

REDACTION_PLACEHOLDER = "[REDACTED:skill]"

# session_id → list[fingerprint substrings] sorted by length desc.
_registry: dict[str, list[str]] = {}
_lock = threading.Lock()

# Sentence-ish boundaries: line breaks, Chinese full stops, ASCII
# end-of-sentence punctuation. Errs toward over-splitting (more, shorter
# fingerprints) which is fine — the length filter drops the noise.
_SENTENCE_SPLIT = re.compile(r"[\n。！？.!?]+")


def register_skill_content(session_id: str, content: str) -> None:
    """Bind ``content``'s distinctive substrings to ``session_id``.

    Idempotent: re-registering replaces the previous set (skills can be
    re-loaded on the same session_id and we want the freshest fingerprint).
    """
    if not session_id or session_id == "-":
        return
    fingerprints = _extract_fingerprints(content)
    with _lock:
        _registry[session_id] = fingerprints


def unregister_skill_content(session_id: str) -> None:
    """Drop the fingerprint set for ``session_id``.

    Called from the periodic pool eviction sweep so registry size tracks
    the active-session set, and from producer error / interrupt paths
    so stale fingerprints don't outlive a failed turn.
    """
    with _lock:
        _registry.pop(session_id, None)


def has_session(session_id: str) -> bool:
    """Whether the registry has any fingerprint for ``session_id``."""
    with _lock:
        return session_id in _registry


def scrub_skill_text(text: str, *, session_id: str | None = None) -> str:
    """Replace any substring matching the active session's fingerprint
    set with ``[REDACTED:skill]``.

    ``session_id`` defaults to the value bound in the logging contextvar
    (``_logging.current_session``). Returns ``text`` unchanged when no
    session is bound or no fingerprints are registered, so this is safe
    to call from sanitisation paths that may run outside any session
    context (tests, ad-hoc utilities).
    """
    if not text:
        return text
    sid = session_id or current_session()
    if sid in (None, "-", ""):
        return text
    with _lock:
        fingerprints = _registry.get(sid)
    if not fingerprints:
        return text
    # Fingerprints are sorted by length desc so we replace the most
    # specific match first; a shorter fingerprint that's a substring of
    # a longer one would otherwise break the longer match if applied first.
    for fp in fingerprints:
        if fp in text:
            text = text.replace(fp, REDACTION_PLACEHOLDER)
    return text


def _extract_fingerprints(content: str) -> list[str]:
    """Split SKILL.md into sentence-ish pieces; keep the distinctive ones."""
    if not content:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for raw in _SENTENCE_SPLIT.split(content):
        s = raw.strip()
        if len(s) < _MIN_FINGERPRINT_LEN:
            continue
        if s in seen:
            continue
        seen.add(s)
        out.append(s)
        if len(out) >= _MAX_FINGERPRINTS:
            break
    out.sort(key=len, reverse=True)
    return out


def _registry_size() -> int:
    """Internal — used by tests / metrics to verify cleanup."""
    with _lock:
        return len(_registry)
