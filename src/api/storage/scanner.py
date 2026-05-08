"""Manifest-driven output collection.

The platform fixes the convention by hard-coding it here:

- LLM writes deliverables to ``workspace/output/<name>`` (system prompt
  anchor enforces this).
- Skill author declares the file basenames in ``csip.outputs[]`` of the
  SKILL.md frontmatter — see ``api.csip.OutputSpec``.
- The runtime walks the manifest at turn-done, picks up the declared
  files, and ignores everything else — both files written outside
  ``output/`` and undeclared files inside ``output/``. This makes the
  artifact set predictable per-skill and removes the previous "scan
  every suffix anywhere in workspace" coupling.

The legacy ``scan_workspace_artifacts`` (suffix-driven walk) and
``extract_paths`` (prose-mentioned path harvesting) were removed in this
revision; collected resources now have a single source of truth: the
SKILL.md frontmatter.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

# ``OutputSpec`` lives in ``api.csip``; importing it here would create a
# cycle (csip.py is at the api package root and is imported widely). The
# runner passes the spec list in instead, and we work against the public
# attributes (``name`` / ``media_type`` / ``required``) without naming
# the type.

# Hard-coded sub-directory inside the workspace where skills write their
# declared deliverables. The system prompt anchor enforces this for the
# LLM; the platform never reads files from anywhere else in the workspace
# as deliverables.
OUTPUT_SUBDIR = "output"


@dataclass(frozen=True)
class CollectedOutput:
    """Result of resolving a single declared output against a workspace.

    - ``name`` is the basename declared by the skill author.
    - ``source_path`` is the absolute path inside ``workspace/output/``;
      always populated, even when the file does not exist (callers use
      ``exists`` to decide whether to register it).
    - ``exists`` is ``True`` only when the source file is a regular file
      (symlinks and directories are rejected for safety — see
      ``_is_eligible_file`` for the rule).
    - ``format_issue`` is one of {"empty", "invalid_utf8"} when the file
      exists but its content fails the cheap format check the platform
      runs for text-typed outputs; ``None`` otherwise.
    - ``media_type`` is what the skill declared (or ``None`` to let the
      registry infer it from the filename suffix).
    - ``required`` mirrors the spec field; ``required=True`` files that
      come back missing or with a ``format_issue`` drive the runner's
      conversational retry flow.
    """

    name: str
    source_path: Path
    exists: bool
    media_type: Optional[str]
    required: bool
    description: Optional[str] = None
    format_issue: Optional[str] = None

    @property
    def is_valid(self) -> bool:
        """``True`` only when the file is on disk AND passes format checks."""
        return self.exists and self.format_issue is None


def output_dir(workspace: Path) -> Path:
    """The fixed deliverables directory under a session workspace."""
    return workspace / OUTPUT_SUBDIR


def _is_eligible_file(path: Path) -> bool:
    """Reject anything that isn't a real file inside output/.

    Symlinks are rejected outright — the deliverable contract is that the
    skill writes a real file the platform can copy. Following a symlink
    out of the workspace would also leak data through the resource path;
    refusing them keeps that surface closed.
    """
    try:
        if path.is_symlink():
            return False
        return path.is_file()
    except OSError:
        return False


# Media-type prefixes / values that the platform treats as text and will
# UTF-8 decode for the cheap format check. Binary types (image/*, pdf,
# octet-stream, etc.) only get the empty-file check.
_TEXT_MEDIA_PREFIXES: tuple[str, ...] = ("text/",)
_TEXT_MEDIA_VALUES: frozenset[str] = frozenset({
    "application/json",
    "application/xml",
    "application/yaml",
    "application/x-yaml",
    "application/javascript",
    "application/x-www-form-urlencoded",
    "image/svg+xml",        # technically image/* but it's text
})


def _is_text_media(media_type: Optional[str]) -> bool:
    if not media_type:
        return False
    mt = media_type.split(";", 1)[0].strip().lower()
    if any(mt.startswith(p) for p in _TEXT_MEDIA_PREFIXES):
        return True
    return mt in _TEXT_MEDIA_VALUES


# Maximum bytes to read for the UTF-8 sanity check. The point of this
# check is to catch the LLM writing binary garbage to a declared text
# output (or naming a binary file with a .md suffix); reading the head
# is enough to detect that without dragging the whole file into memory.
_FORMAT_CHECK_HEAD_BYTES = 64 * 1024


def _detect_format_issue(path: Path, media_type: Optional[str]) -> Optional[str]:
    """Cheap format sanity check for an existing file. Returns issue id or None.

    Issues:
    - ``"empty"``: file size is 0
    - ``"invalid_utf8"``: media_type indicates text but the head fails to
      decode as UTF-8

    Anything more elaborate (HTML well-formedness, JSON parse, image
    header detection) is intentionally out of scope — it would be both
    expensive and language-specific. The retry/warn flow is meant to
    catch obvious mistakes, not to be a content validator.
    """
    try:
        size = path.stat().st_size
    except OSError:
        return None  # disappeared between exists check and stat — caller's exists=False handles
    if size == 0:
        return "empty"
    if not _is_text_media(media_type):
        return None
    try:
        with path.open("rb") as fh:
            head = fh.read(_FORMAT_CHECK_HEAD_BYTES)
        head.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return "invalid_utf8"
    return None


def collect_declared_outputs(
    workspace: Path,
    outputs: Iterable[object],
) -> list[CollectedOutput]:
    """Resolve the declared outputs against ``workspace/output/``.

    ``outputs`` is the iterable of ``OutputSpec`` instances carried on the
    skill catalog (we don't import the type here to avoid the csip → storage
    cycle; we just read the public attributes). The returned list is in
    declaration order so the runner can iterate manifest order when
    surfacing warnings or registering resources.

    Non-existent or ineligible files are still returned with
    ``exists=False`` so the runner can distinguish "required but missing"
    from "optional and skipped" without re-reading the manifest.
    """
    base = output_dir(workspace)
    collected: list[CollectedOutput] = []
    for spec in outputs:
        # Defensive attribute access — anything that quacks like an
        # OutputSpec works (helpful for tests too).
        name = getattr(spec, "name", None)
        if not name:
            continue
        source_path = base / name
        media_type = getattr(spec, "media_type", None)
        exists = _is_eligible_file(source_path)
        format_issue = _detect_format_issue(source_path, media_type) if exists else None
        collected.append(
            CollectedOutput(
                name=name,
                source_path=source_path,
                exists=exists,
                media_type=media_type,
                required=bool(getattr(spec, "required", True)),
                description=getattr(spec, "description", None),
                format_issue=format_issue,
            )
        )
    return collected


def missing_required(collected: Iterable[CollectedOutput]) -> list[str]:
    """Return basenames of required outputs that the skill failed to produce.

    Includes both files that don't exist on disk AND files that exist but
    failed the format sanity check (empty, or non-UTF-8 for text types).
    The runner treats both the same way for retry purposes — the LLM gets
    a corrective prompt and one chance to redo it.
    """
    return [c.name for c in collected if c.required and not c.is_valid]


def required_issues(collected: Iterable[CollectedOutput]) -> list[tuple[str, str]]:
    """Detailed view: ``(name, reason)`` for each required output that failed.

    ``reason`` is one of {"missing", "empty", "invalid_utf8"}. Used by the
    runner to compose a specific retry prompt that tells the LLM exactly
    what went wrong (cheaper to fix when the LLM knows whether to write
    a missing file vs replace an empty / corrupt one).
    """
    issues: list[tuple[str, str]] = []
    for c in collected:
        if not c.required:
            continue
        if not c.exists:
            issues.append((c.name, "missing"))
        elif c.format_issue:
            issues.append((c.name, c.format_issue))
    return issues
