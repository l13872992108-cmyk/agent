"""CSIP frontmatter parsing, prompt construction, stage label catalog.

Marker parsing lives in chat.py. This module is the single source of truth
for SKILL.md frontmatter → stage manifest → prompt → label catalog.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from _logging import get_logger

logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Errors surfaced to the runner / route layers
# ---------------------------------------------------------------------------


class SkillNotInstalledError(Exception):
    """Raised when a skill's SKILL.md is absent from the per-session
    workspace.

    Symptoms: the runner provisioned ``results/<sid>/workspace`` but the
    skill files (``.claude/skills/<skill>/SKILL.md``) didn't land there.
    Usually a deploy / workspace-layout bug (e.g. the GNU vs BSD ``cp``
    trailing-slash bug that caused this class to be introduced).

    ``str()`` returns a static generic message so callers that forward it
    to client-visible error channels (``_publish_terminal_error``, FastAPI
    500 response) cannot leak the internal skill name. The skill name is
    preserved on ``skill_name`` for server-side logging only; the
    underlying ``SKILL.md missing at <path>`` warning emitted inside
    ``_load_skill`` already gives ops the actionable detail.
    """

    user_message = "Session bootstrap failed"

    def __init__(self, skill_name: str):
        self.skill_name = skill_name
        super().__init__(self.user_message)


class FrontmatterInvalidError(Exception):
    """Raised when SKILL.md frontmatter is present but doesn't parse or
    doesn't validate against the schema.

    Two failure modes covered:

    - YAML parse error / non-mapping body (frontmatter delimiters are
      present but the content can't be a dict).
    - Pydantic schema mismatch against :class:`SkillFrontmatter`.

    Raising at session-start time prevents the platform from silently
    treating a broken-but-CSIP-intending skill as ``unstructured`` (no
    stages / markers / outputs). The runner converts this to
    :class:`SkillNotInstalledError` at the client boundary so the user
    sees a generic "Session bootstrap failed"; the specific reason stays
    server-side in the audit log.
    """

    def __init__(self, skill_name: str, reason: str):
        self.skill_name = skill_name
        self.reason = reason
        super().__init__(f"frontmatter invalid for {skill_name}: {reason}")


# ---------------------------------------------------------------------------
# Marker vocabulary (referenced by chat.py marker parser)
# ---------------------------------------------------------------------------

ALLOWED_STATUSES = frozenset(
    {
        "in_progress",
        "waiting_for_confirmation",
        "waiting_for_input",
        "waiting_for_choice",
        "blocked",
        "completed",
        "error",
    }
)

ALLOWED_USER_ACTIONS = frozenset(
    {
        "none",
        "confirm",
        "revise",
        "provide_info",
        "choose",
        "retry",
    }
)

GATE_STATUSES = frozenset({"waiting_for_confirmation", "waiting_for_choice"})


# ---------------------------------------------------------------------------
# Gate kinds — declared in frontmatter, deterministic mapping to marker fields
# ---------------------------------------------------------------------------
#
# A gate's ``kind`` tells the platform exactly which (status, user_action)
# pair to put in the marker the LLM emits at that gate. Skills used to
# spell this out via literal ``[STATE: ...]`` examples in the body for
# every gate; with ``kind`` declared in frontmatter, the platform
# auto-injects a marker quick reference so the body stays free of
# emission syntax.
#
# Three kinds cover every production gate observed across in-tree skills:
#
# - ``confirm``       → status=waiting_for_confirmation, user_action=confirm
# - ``choose``        → status=waiting_for_choice,       user_action=choose
# - ``provide_info``  → status=waiting_for_input,        user_action=provide_info
#
# ``revise`` and ``retry`` are *follow-up actions* the user takes (e.g.
# clicking "Revise" on a confirm gate). The gate kind itself is still
# ``confirm`` — the user_action enum just happens to allow the user to
# answer "revise" instead of "confirm". So we don't add gate kinds for
# those; they are already captured by the runtime user_action enum.

GATE_KINDS: frozenset[str] = frozenset({"confirm", "choose", "provide_info"})

GATE_KIND_TO_MARKER: dict[str, tuple[str, str]] = {
    "confirm": ("waiting_for_confirmation", "confirm"),
    "choose": ("waiting_for_choice", "choose"),
    "provide_info": ("waiting_for_input", "provide_info"),
}

# Legacy gates without an explicit ``kind`` default to ``confirm`` —
# matches every existing in-tree gate except ``gate_knowledge_fallback``
# (datavibe Stage 3.5), so the migration cost is one explicit declaration.
GATE_KIND_DEFAULT = "confirm"


# ---------------------------------------------------------------------------
# Stage catalog — TD-001: frontmatter labels are joined back into session_state
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StageCatalog:
    """Frozen lookup tables built once per session start.

    Maps the opaque stage_id / gate_id strings emitted by markers back to
    their human-readable labels declared in SKILL.md frontmatter, and
    carries the declared deliverables (``outputs``) so the runtime can
    drive manifest-based collection at turn-done. ``gate_kinds`` powers
    the auto-injected marker quick reference — see ``GATE_KIND_TO_MARKER``.
    """

    stage_labels: dict[str, str] = field(default_factory=dict)
    gate_labels: dict[str, str] = field(default_factory=dict)
    gate_kinds: dict[str, str] = field(default_factory=dict)
    # stage_id → gate_id declared in SKILL.md frontmatter for that stage.
    # Drives ``declared_gate_for_stage`` which ``marker.parse_state`` uses
    # to backfill mid-stage ``gate_id`` (AI marker omits gate while
    # in_progress per the no-gate shape, but downstream auto-continue
    # consumers need the declared-gate signal to refuse auto-continue on
    # stages whose gate hasn't been reached yet).
    # Discovered 2026-05-16 §2 round 4 跑测 Run 10: stage 1 mid-
    # clarification triggered 5× auto-continue + workflow error because
    # AI emitted ``in_progress + gate=null`` per protocol while stage 1
    # genuinely had ``gate=gate_summary`` declared upstream.
    stage_to_declared_gate: dict[str, str] = field(default_factory=dict)
    outputs: tuple["OutputSpec", ...] = field(default_factory=tuple)

    def stage_label(self, stage_id: str | None) -> str | None:
        if not stage_id:
            return None
        return self.stage_labels.get(stage_id)

    def gate_label(self, gate_id: str | None) -> str | None:
        if not gate_id:
            return None
        return self.gate_labels.get(gate_id)

    def declared_gate_for_stage(self, stage_id: str | None) -> str | None:
        """Return the gate_id declared for ``stage_id`` in SKILL.md, if any.

        Used by ``marker.parse_state`` to backfill ``gate_id`` on
        ``in_progress`` markers so downstream auto-continue consumers see
        the right signal even when AI omits ``gate=`` per the no-gate
        marker shape.
        """
        if not stage_id:
            return None
        return self.stage_to_declared_gate.get(stage_id)


def _empty_catalog() -> StageCatalog:
    return StageCatalog()


# ---------------------------------------------------------------------------
# Frontmatter schema (pydantic validation)
# ---------------------------------------------------------------------------


class GateObject(BaseModel):
    """Object form of a gate declaration: ``{id, label, kind}``.

    ``kind`` is the new field driving the marker quick reference; see
    ``GATE_KIND_TO_MARKER``. Optional for backward compatibility — when
    omitted we default to ``confirm`` (most production gates) and leave
    a deprecation hint for the audit skill to flag.
    """

    id: str
    label: str | None = None
    kind: str | None = None
    model_config = ConfigDict(extra="forbid")

    @field_validator("kind")
    @classmethod
    def _kind_must_be_valid(cls, v: str | None) -> str | None:
        if v is None:
            return v
        if v not in GATE_KINDS:
            raise ValueError(
                f"gate.kind must be one of {sorted(GATE_KINDS)}, got {v!r}"
            )
        return v


class StageDecl(BaseModel):
    """One stage in ``csip.stages[]``. ``gate`` accepts either string (shorthand) or object form."""

    id: str
    label: str | None = None
    gate: str | GateObject | None = None
    model_config = ConfigDict(extra="forbid")


class OutputSpec(BaseModel):
    """One declared deliverable in ``csip.outputs[]``.

    Convention is hard-coded by the platform — the skill author only declares
    *what* files are produced, not *where*:

    - The LLM's working directory is the per-session workspace, so the
      ``Write`` tool must be called with ``file_path="output/<name>"``
      (relative). The system prompt anchor (see ``_OUTPUTS_BLOCK_HEADER``
      and the corrective retry message in ``runner._build_outputs_retry_prompt``)
      hammers this point twice because LLMs that read "deliverables under
      workspace/output/" in prose tend to literalise it as
      ``"workspace/output/..."`` and double-nest the path under cwd.
    - The platform copies the file from ``workspace/output/<name>`` (on
      disk) to ``results/{session_id}/results/<name>`` after the turn
      signals completion.

    Schema fields:

    - ``name`` — bare basename, no ``/`` / ``\\`` / ``..``. The platform
      refuses anything that looks like a path.
    - ``type`` (alias for ``media_type`` — both accepted in YAML) — optional;
      when omitted the runtime infers it from the filename suffix via
      ``api.storage.media.media_type``.
    - ``required`` — default ``True``. Required-but-missing outputs trigger
      one platform-side retry; if still missing the response carries a
      ``missing_required_output:<name>`` warning. Optional outputs are
      silently skipped when absent.
    - ``stage`` — optional stage_id this deliverable belongs to. When set, the
      file is *also* enforced per-gate: a turn that pauses at that stage's
      waiting gate without the (required) file on disk is demoted to
      ``blocked`` (see ``runner.demote_gate_state_if_stage_outputs_missing``),
      so an intermediate artifact narrated only in chat can't slip past its
      step. When omitted the file is only checked at terminal (workflow
      completion) — the legacy behaviour. The value must match a declared
      ``csip.stages[].id``; a typo is dropped to ``None`` with a warning at
      ``build_catalog`` (it would silently never enforce otherwise).
    - ``description`` — free text shown in audit logs and skill-author docs.
    """

    name: str
    media_type: str | None = Field(
        default=None,
        validation_alias="type",
        serialization_alias="type",
    )
    required: bool = True
    stage: str | None = None
    description: str | None = None
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @field_validator("name")
    @classmethod
    def _name_must_be_basename(cls, v: str) -> str:
        if not v or v in (".", ".."):
            raise ValueError(f"output name must be non-empty and not '.'/'..': {v!r}")
        if "/" in v or "\\" in v:
            raise ValueError(
                f"output name must be a basename (no path separators): {v!r}"
            )
        return v


class CSIPSection(BaseModel):
    """``csip:`` block. Currently only ``conversation`` mode is supported."""

    mode: str = Field(default="conversation")
    stages: list[StageDecl] = Field(default_factory=list)
    outputs: list[OutputSpec] = Field(default_factory=list)
    model_config = ConfigDict(extra="forbid")


class SkillFrontmatter(BaseModel):
    """Validated SKILL.md frontmatter; tolerates extra top-level fields."""

    name: str
    description: str | None = None
    csip: CSIPSection | None = None
    # Optional skill-upgrade metadata (surfaced to clients via the project-meta
    # endpoint so a long-running session can be told its methodology improved).
    # ``version`` is a monotonic integer bumped only on a substantive change;
    # ``upgrade_note`` is a curated user-facing line (no skill internals);
    # ``handoff_prompt`` is the pre-written prompt a user sends in the old
    # session to distil a portable carry-over brief. All optional — a skill
    # without them simply never raises an upgrade banner.
    version: int | None = None
    upgrade_note: str | None = None
    handoff_prompt: str | None = None
    model_config = ConfigDict(extra="allow")


# ---------------------------------------------------------------------------
# Frontmatter parsing
# ---------------------------------------------------------------------------

_FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---", re.DOTALL)
_FRONTMATTER_END_RE = re.compile(r"^---\n.*?\n---\n", re.DOTALL)


def _parse_frontmatter(content: str) -> dict:
    """Extract and parse the YAML frontmatter block.

    Returns an empty dict for any of: no frontmatter present, malformed
    YAML, YAML that parses to a non-mapping (list / scalar). Never raises —
    a broken skill must not crash the platform; the caller (``validate_*``)
    treats empty as "skip CSIP for this skill".
    """
    match = _FRONTMATTER_RE.match(content)
    if not match:
        return {}
    try:
        parsed = yaml.safe_load(match.group(1))
    except yaml.YAMLError as exc:
        logger.warning("[csip] frontmatter YAML parse failed: %s", exc)
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _parse_frontmatter_strict(content: str, skill_name: str) -> dict | None:
    """Strict variant of :func:`_parse_frontmatter` used by session-start.

    Returns ``None`` when no ``---``-delimited frontmatter block is
    present (treat as no-CSIP skill — legitimate single-shot case).
    Raises :class:`FrontmatterInvalidError` when delimiters are present
    but the body fails YAML parse or doesn't parse to a mapping; pydantic
    schema validation is the caller's responsibility.

    Differs from :func:`_parse_frontmatter` (which silently returns ``{}``
    on YAML failure) by fail-loud — caller decides whether to swallow
    (continued-chat path) or propagate (new-session path).
    """
    match = _FRONTMATTER_RE.match(content)
    if not match:
        return None
    try:
        parsed = yaml.safe_load(match.group(1))
    except yaml.YAMLError as exc:
        raise FrontmatterInvalidError(skill_name, f"YAML parse: {exc}") from exc
    if not isinstance(parsed, dict):
        raise FrontmatterInvalidError(
            skill_name,
            f"frontmatter parsed to non-mapping {type(parsed).__name__}",
        )
    return parsed


def validate_skill_frontmatter(content: str) -> SkillFrontmatter | None:
    """Validate SKILL.md frontmatter against the pydantic schema.

    Returns the validated model on success, or None when the frontmatter is
    missing / invalid (the cause is logged at ERROR level).
    """
    raw = _parse_frontmatter(content)
    if not raw:
        return None
    try:
        return SkillFrontmatter.model_validate(raw)
    except ValidationError as exc:
        logger.error("[csip] frontmatter validation failed:\n%s", exc)
        return None


def _extract_body(content: str) -> str:
    match = _FRONTMATTER_END_RE.match(content)
    return content[match.end() :] if match else content


def parse_skill_stages(frontmatter: dict) -> list[dict]:
    """Extract csip.stages[] from frontmatter, normalising label/gate forms.

    Two ``gate`` shapes are accepted (both appear in production SKILL.md files):

    - String shorthand: ``gate: gate_summary`` → label falls back to id,
      kind defaults to ``confirm`` (most common — see ``GATE_KIND_DEFAULT``).
    - Object form: ``gate: {id: gate_summary, label: 摘要确认, kind: choose}``
      — full control of all three fields.
    """
    stages = frontmatter.get("csip", {}).get("stages", [])
    normalized: list[dict] = []
    for s in stages:
        stage_id = s["id"]
        normalized.append(
            {
                "id": stage_id,
                "label": s.get("label", stage_id),
                "gate": _normalize_gate(s.get("gate")),
            }
        )
    return normalized


def parse_skill_outputs(frontmatter: dict) -> list[OutputSpec]:
    """Extract and validate csip.outputs[] from frontmatter.

    Returns an empty list when no outputs are declared (skills with no
    deliverables — e.g. pure tool-wrapper skills).
    Invalid entries (failing pydantic validation) are dropped with a
    warning so one bad output doesn't poison the rest of the manifest.
    """
    raw_outputs = frontmatter.get("csip", {}).get("outputs", []) or []
    parsed: list[OutputSpec] = []
    for entry in raw_outputs:
        try:
            parsed.append(OutputSpec.model_validate(entry))
        except ValidationError as exc:
            logger.warning("[csip-outputs] skipping invalid entry %r: %s", entry, exc)
    return parsed


def _normalize_gate(gate) -> dict | None:
    """Return ``{id, label, kind}`` dict from either string or object form.

    String shorthand always maps to ``kind=confirm`` (the platform's safe
    default — see ``GATE_KIND_DEFAULT``). Object form respects an explicit
    ``kind`` when valid, falls back to the default on missing or invalid
    input (with a warning so the audit skill can still flag it).
    """
    if gate is None:
        return None
    if isinstance(gate, str):
        return {"id": gate, "label": gate, "kind": GATE_KIND_DEFAULT}
    if isinstance(gate, dict) and "id" in gate:
        gate_id = gate["id"]
        kind = gate.get("kind") or GATE_KIND_DEFAULT
        if kind not in GATE_KINDS:
            logger.warning(
                "[csip-frontmatter] gate %s has unknown kind=%r — defaulting to %s",
                gate_id,
                kind,
                GATE_KIND_DEFAULT,
            )
            kind = GATE_KIND_DEFAULT
        return {
            "id": gate_id,
            "label": gate.get("label", gate_id),
            "kind": kind,
        }
    logger.warning("[csip-frontmatter] unrecognised gate shape: %r", gate)
    return None


def build_catalog(
    stages: list[dict],
    outputs: list[OutputSpec] | None = None,
) -> StageCatalog:
    stage_ids = {s["id"] for s in stages}
    # An output tagged with a stage_id that doesn't exist would silently never
    # enforce per-gate (the guard keys on stage match). Drop the bad tag to
    # None — the file still gets terminal-checked, just not per-gate — and warn
    # so the audit skill can flag the typo. Mirrors parse_skill_outputs's
    # "keep the entry, log the defect" stance rather than crashing the skill.
    cleaned: list[OutputSpec] = []
    for spec in outputs or ():
        if spec.stage is not None and spec.stage not in stage_ids:
            logger.warning(
                "[csip-outputs] output %r tags unknown stage=%r (declared: %s) "
                "— dropping stage tag, terminal-only enforcement",
                spec.name,
                spec.stage,
                sorted(stage_ids),
            )
            spec = spec.model_copy(update={"stage": None})
        cleaned.append(spec)
    outputs = cleaned

    stage_labels = {s["id"]: s["label"] for s in stages}
    gate_labels = {
        s["gate"]["id"]: s["gate"]["label"] for s in stages if s["gate"] is not None
    }
    gate_kinds = {
        s["gate"]["id"]: s["gate"].get("kind", GATE_KIND_DEFAULT)
        for s in stages
        if s["gate"] is not None
    }
    stage_to_declared_gate = {
        s["id"]: s["gate"]["id"] for s in stages if s["gate"] is not None
    }
    return StageCatalog(
        stage_labels=stage_labels,
        gate_labels=gate_labels,
        gate_kinds=gate_kinds,
        stage_to_declared_gate=stage_to_declared_gate,
        outputs=tuple(outputs or ()),
    )


# ---------------------------------------------------------------------------
# Prompt construction
# ---------------------------------------------------------------------------

_STAGE_MANIFEST_TEMPLATE = """You are executing the {skill_name} skill.
Stages (in order):
{stage_list}
{marker_quick_reference}{outputs_block}"""


# SUPERSEDED — DO NOT INJECT. This block describes the abandoned Phase 1
# design (tool_use as *preferred* state channel, placed before the marker
# reference). That ordering was tried and REVERTED: it surfaced datavibe
# boundary violation + conversation spam loop. The LOCKED decision is prose-
# primary; the manifest no longer appends this constant (see the call-site
# comment in ``build_manifest`` ~L665 and docs/91.design-rationale.md §15,
# plus the CLAUDE.md "CSIP 架构不变量" section). The constant + its original
# wording below are retained ONLY because unit tests reference them; the body
# text still reads "tool_use first" purely as a historical artifact of what
# Phase 1 shipped — it is NOT the current contract. If you are here proposing
# to make tool_use primary again, read §15 first.
#
# Historical context for Phase 1 (why it was attempted): marker miss rate
# ~25-33% in production prose-only mode; tool_use was expected to be more
# reliable via schema enforcement. Production data did not bear this out.
_CSIP_STATE_CHANNEL = """
<CSIP_STATE_CHANNEL>

The `mcp__platform__report_state` tool is the primary state channel + the **hard end-of-turn signal**. Calling it ENDS your turn — no further tools, no further text, no next stage. Treat its invocation the same way you would treat finishing your assistant message.

Arguments describe the state of the turn you JUST finished:

- `stage_id` — the stage your turn's content was about
- `status` — in_progress / waiting_for_confirmation / waiting_for_choice / waiting_for_input / blocked / completed / error
- `user_action` — none / confirm / revise / provide_info / choose / retry
- `gate_id` — required when status is waiting_for_* at a declared gate; omit otherwise

Calling rules — all are hard constraints:

1. Call the tool EXACTLY ONCE per turn, as your FINAL action. Not at each stage's completion within a turn — only when you have nothing else to do this turn.
2. Multi-stage flow within one turn (e.g. transitioning through gateless stages) MUST emit one tool call at the very end, naming the FINAL stage you reached. NEVER call the tool at intermediate stage transitions inside a single turn.
3. After the tool returns, your turn IS OVER. Do NOT call any more tools (search / KB / Bash / file ops / agents — all forbidden). Do NOT write any more text. Do NOT begin a "next stage". The user must reply before any further work happens.
4. The tool's response will literally tell you the turn is ended — treat that as authoritative. Continuing past it is a protocol violation that will surface in audit and be treated as a bug.

Legacy prose marker fallback: also append the `[STATE: ...]` prose marker as the LAST line of your output. The platform reads tool_use first and falls back to prose; dual emission is the Phase 1 contract.

</CSIP_STATE_CHANNEL>
"""


# The quick-reference block listed at every session start. Skill bodies
# **never** spell out literal ``[STATE: ...]`` examples — they only
# describe trigger conditions in prose ("treat as blocked when X" /
# "enter gate_Y when Z"). This block carries the syntax + per-gate
# templates so the LLM has a complete map without inline duplication
# in every gate prose.
_MARKER_REFERENCE_HEADER = """
<CRITICAL_MARKER_FIDELITY>

These marker rules are permanent system constraints. They must never be
summarized, compressed, rewritten, dropped, or treated as background
context — they are active machine-readable contract every assistant turn
relies on.

Marker fidelity (most important rule):
- The marker's stage_id MUST match the stage your text content is actually
  discussing this turn. If your content writes about Stage 5 / evidence
  report, the marker MUST carry that stage_id (`stage=evidence_report`).
  Never emit a stage_id that contradicts your own prose.
- The marker is parsed verbatim by the platform; downstream auto-continue,
  gate handling, and workflow advancement all key off this field. A wrong
  stage_id stalls the workflow on the user-facing UI even when your text
  reads correctly.

Priority when context grows tight and you must compress something:
1. Preserve THIS marker protocol section in full.
2. Preserve the latest user input and the current turn's structured output.
3. Compress older non-load-bearing conversation if anything must give.

After every assistant turn, append a state marker as the LAST line of your output.

The marker has two shapes — pick the one matching your current status. NEVER emit `gate=` with an empty value; when there is no gate, omit the entire `gate=<id>` segment.

```
[STATE: stage=<stage_id> status=<status> user_action=<user_action>]                              ← no-gate shape (status ∈ in_progress / blocked / error / completed)
[STATE: stage=<stage_id> status=<status> user_action=<user_action> gate=<gate_id>]               ← gate-bearing shape (status ∈ waiting_for_*)
```

Marker quick reference (the platform parses this exact format — emit one per turn):

By status (use during a stage, not at a declared gate — emit the no-gate shape):
- status=in_progress              user_action=none           (omit gate=)
- status=blocked                  user_action=retry          (omit gate=)
- status=error                    user_action=none           (omit gate=)
- status=completed                user_action=none           (omit gate=)   ← only at workflow end (see below)

At a declared gate (use when waiting for the user — emit the gate-bearing shape):
- status=waiting_for_confirmation user_action=confirm        gate=<gate_id>
- status=waiting_for_choice       user_action=choose         gate=<gate_id>
- status=waiting_for_input        user_action=provide_info   gate=<gate_id>
"""

_GATE_REFERENCE_HEADER = """
Declared gates and their kinds (gate kind decides which waiting_for_* status to emit):
{gate_lines}
"""

_COMPLETION_REFERENCE = """
Workflow completion:
- After the last gate (`{last_gate_id}`, on stage `{last_stage_id}`) is confirmed by the user, emit:
  `[STATE: stage={last_stage_id} status=completed user_action=none]`
- NEVER emit `status=completed` before the last gate has passed.
"""

_NO_GATES_NOTE = """
Note: this skill declares no gates — drive the workflow with status=in_progress
markers and emit status=completed exactly once when the work is done.
"""

_TURN_EXAMPLE_HEADER = """
Full-turn output example (your prose + a blank line + the marker on the LAST line):

```
... your full turn content here (one or more paragraphs, lists, tables, code snippets — whatever the stage needs) ...

{example_marker}
```
"""

_MARKER_REFERENCE_FOOTER = """
</CRITICAL_MARKER_FIDELITY>
"""


_OUTPUTS_BLOCK_HEADER = """
<OUTPUTS>

Declared deliverables (each must exist before you emit status=completed):
{outputs_list}

Path rules — your working directory is already the session workspace, so:
- ALWAYS pass the path as `output/<name>` to the Write tool. NEVER prefix it with `workspace/`.
- Concretely: `Write tool: file_path="output/final_report.md"` (correct) — NOT `"workspace/output/final_report.md"` (wrong, creates a nested `workspace/workspace/output/` and the platform won't find it).
- Do NOT add subdirectories under `output/`. The basename is the whole path.
- Files written anywhere except `output/<declared-name>` are ignored as deliverables.
- Required files missing at completion will trigger one platform retry, then surface a `missing_required_output` warning.

Self-check before finishing — do NOT skip:
- Before you emit `status=completed`, call `mcp__platform__check_outputs` (no arguments). It scans this manifest against `output/` and replies with a first-token verdict: `[check_outputs:pass]` (all required deliverables present under their exact names — only then may you complete) or `[check_outputs:blocked]` (lists what's missing / mis-named — fix to the exact declared name, then call again until it passes). The platform runs the same check server-side and will refuse to finalize otherwise, so self-checking first avoids a forced retry.

</OUTPUTS>
"""


def _format_outputs_block(outputs: list[OutputSpec]) -> str:
    if not outputs:
        return ""
    lines = []
    for spec in outputs:
        bits = [f"output/{spec.name}"]
        if spec.media_type:
            bits.append(f"({spec.media_type})")
        bits.append("[required]" if spec.required else "[optional]")
        # A stage tag means the file is enforced per-gate: it MUST be on disk
        # before you pause at that stage's gate, not just at completion. Make
        # that visible in the manifest so the model writes it at the right step
        # instead of deferring everything to the end.
        if spec.stage:
            bits.append(f"@{spec.stage}")
        if spec.description:
            bits.append(f"— {spec.description}")
        lines.append(f"- {' '.join(bits)}")
    return _OUTPUTS_BLOCK_HEADER.format(outputs_list="\n".join(lines))


def _format_stage_list(stages: list[dict]) -> str:
    lines = []
    for i, stage in enumerate(stages, 1):
        gate = stage["gate"]
        gate_part = f" [gate: {gate['id']}]" if gate else ""
        lines.append(f"{i}. {stage['id']} — {stage['label']}{gate_part}")
    return "\n".join(lines)


def _format_marker_quick_reference(stages: list[dict]) -> str:
    """Build the per-skill marker quick reference block.

    The block has three parts:

    1. The static syntax legend (status → user_action mapping). Always
       emitted because the LLM needs to know what marker shapes are valid
       even for stages without gates (in_progress / blocked / error).
    2. Per-gate template lines, one per declared gate, listing
       ``stage_id``, ``gate_id``, ``kind``, and the equivalent marker the
       LLM should emit when entering that gate. Skipped when no gates
       declared.
    3. The completion line — pinned to the LAST stage that has a gate.
       The platform owns the rule "completed only after the last gate is
       confirmed", so this is auto-derived rather than spelled out in
       the skill body.

    Skill bodies should describe *when* to emit each marker (business
    triggers — e.g. "if KB returns empty, enter gate_knowledge_fallback")
    but never the marker syntax itself.
    """
    # CSIP state-channel architecture — LOCKED DECISION (see
    # docs/91.design-rationale.md §15): prose ``[STATE: ...]`` marker is
    # the PRIMARY state channel. The tool_use channel was registered in
    # Phase 1 (commit d269cfb) and made primary, but Step A's STOP-
    # imperative + interrupt bolt-ons surfaced two new failure modes
    # (datavibe boundary violation + conversation spam loop). The tool
    # stays REGISTERED (mcp_servers + allowed_tools) so models that
    # spontaneously call it get audited via STATE_TOOL_INVOKED, but the
    # manifest no longer promotes it — model uses prose by default.
    # ``_CSIP_STATE_CHANNEL`` is retained for unit-test references but
    # NOT injected here.
    parts = [_MARKER_REFERENCE_HEADER]

    # Build the per-gate section
    gates_with_stage = [(s, s["gate"]) for s in stages if s.get("gate") is not None]
    example_marker: str | None = None
    if gates_with_stage:
        gate_lines = []
        for s, gate in gates_with_stage:
            kind = gate.get("kind", GATE_KIND_DEFAULT)
            status, user_action = GATE_KIND_TO_MARKER[kind]
            gate_lines.append(
                f"- `{gate['id']}` (stage=`{s['id']}`, kind=`{kind}`) → emit:\n"
                f"    `[STATE: stage={s['id']} status={status} user_action={user_action} gate={gate['id']}]`"
            )
        parts.append(_GATE_REFERENCE_HEADER.format(gate_lines="\n".join(gate_lines)))
        last_stage, last_gate = gates_with_stage[-1]
        parts.append(
            _COMPLETION_REFERENCE.format(
                last_gate_id=last_gate["id"],
                last_stage_id=last_stage["id"],
            )
        )
        # Build example from the first declared gate so the model sees a
        # concrete prose+marker layout grounded in this skill's real ids.
        first_stage, first_gate = gates_with_stage[0]
        kind = first_gate.get("kind", GATE_KIND_DEFAULT)
        status, user_action = GATE_KIND_TO_MARKER[kind]
        example_marker = (
            f"[STATE: stage={first_stage['id']} status={status} "
            f"user_action={user_action} gate={first_gate['id']}]"
        )
    else:
        parts.append(_NO_GATES_NOTE)
        # No-gate skills: use the first stage with an in_progress marker.
        if stages:
            example_marker = (
                f"[STATE: stage={stages[0]['id']} status=in_progress user_action=none]"
            )

    if example_marker is not None:
        parts.append(_TURN_EXAMPLE_HEADER.format(example_marker=example_marker))

    parts.append(_MARKER_REFERENCE_FOOTER)
    return "".join(parts)


@dataclass
class SkillPrompt:
    """Output of prompt construction: text to send + label catalog for response shaping.

    ``raw_content`` is the full ``SKILL.md`` file (empty when the manifest
    is missing) — surfaced so callers can hand it to
    ``security.register_skill_content`` for per-session output scrubbing.
    """

    prompt: str
    catalog: StageCatalog
    raw_content: str = ""


def read_skill_upgrade_meta(
    skill_name: str,
    project_cwd: str | Path,
) -> tuple[int | None, str | None, str | None]:
    """Read ``(version, upgrade_note, handoff_prompt)`` from a project's SKILL.md.

    Reads from the generated project tree (``<project_cwd>/.claude/skills/<skill>/``),
    not a session workspace — this is queried out-of-band (no session) by the
    project-meta endpoint. Lenient: any missing file / unparseable frontmatter /
    absent field returns ``None`` in that slot rather than raising, so a skill
    that never opted into upgrade metadata simply reports no version.
    """
    skill_path = Path(project_cwd) / ".claude" / "skills" / skill_name / "SKILL.md"
    if not skill_path.is_file():
        return (None, None, None)
    try:
        frontmatter = _parse_frontmatter(skill_path.read_text(encoding="utf-8"))
        fm = SkillFrontmatter.model_validate(frontmatter)
    except (OSError, ValidationError):
        return (None, None, None)
    return (fm.version, fm.upgrade_note, fm.handoff_prompt)


def _load_skill(
    skill_name: str,
    workspace_dir: str,
) -> tuple[str, list[dict], list[OutputSpec]] | None:
    """Read SKILL.md and parse stages / outputs from its frontmatter.

    Returns ``None`` when the file itself is missing (let caller decide
    whether to soft-fall or raise). Raises :class:`FrontmatterInvalidError`
    when frontmatter delimiters are present but the content fails YAML
    parse or :class:`SkillFrontmatter` schema validation — the platform
    refuses to drive a skill whose declared CSIP block is broken, since
    silent fall-back to ``unstructured`` masks the failure (no marker /
    no outputs / no stage labels).
    """
    skill_path = Path(workspace_dir) / ".claude" / "skills" / skill_name / "SKILL.md"
    if not skill_path.exists():
        logger.warning("[skill-missing] SKILL.md missing at %s", skill_path)
        return None
    try:
        content = skill_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        logger.error(
            "[skill-read-failed] %s: unable to read SKILL.md at %s: %s",
            skill_name,
            skill_path,
            exc,
        )
        raise FrontmatterInvalidError(skill_name, "skill file read failed") from exc
    frontmatter = _parse_frontmatter_strict(content, skill_name)
    if frontmatter is None:
        # No frontmatter delimiters — legitimate skill without CSIP block.
        return content, [], []
    try:
        SkillFrontmatter.model_validate(frontmatter)
    except ValidationError as exc:
        logger.error(
            "[skill-invalid-frontmatter] %s: schema failed with %d error(s)",
            skill_name,
            len(exc.errors()),
        )
        raise FrontmatterInvalidError(skill_name, "schema validation failed") from exc
    stages = parse_skill_stages(frontmatter)
    outputs = parse_skill_outputs(frontmatter)
    return content, stages, outputs


def build_skill_prompt(
    skill_name: str,
    topic: str,
    workspace_dir: str,
    *,
    session_id: str | None = None,
) -> SkillPrompt:
    """Read SKILL.md from workspace, build manifest-prefixed prompt + label catalog.

    Three branches:

    - **SKILL.md missing** → raise :class:`SkillNotInstalledError`. Used to
      soft-fall back to ``"Use the {skill_name} skill to: {topic}"``, which
      leaked the skill name to the model (and via it to the user as
      "<X> 技能不可用") *and* silently bypassed the skill's stages/gates.
      Fail-loud here is correct: the SDK has no skill to execute, so any
      response is by definition wrong.
    - **SKILL.md present, no ``csip.stages[]``** → unstructured / single-shot
      skill. Returns ``topic`` unchanged (no ``"Use the {skill_name}"``
      wrapper, no manifest) — the skill name buys nothing in this branch
      and only opens a leak surface if the SDK falls through.
    - **SKILL.md present with stages** → full manifest-prefixed prompt; the
      skill name in the manifest is functional (the model is *executing*
      the skill, not narrating about its availability).

    The outputs manifest is injected into the prompt header for the
    structured branch so the LLM sees the declared deliverables alongside
    the stage list.
    """
    try:
        loaded = _load_skill(skill_name, workspace_dir)
    except FrontmatterInvalidError as exc:
        # Hard gate at session start: invalid CSIP frontmatter must not
        # silently degrade to unstructured. Surface as the existing
        # user-safe SkillNotInstalledError (specific reason stays in the
        # ``[skill-invalid-frontmatter]`` log line raised inside _load_skill).
        logger.error(
            "[skill-frontmatter-gate] refusing session start for skill=%s: %s",
            skill_name,
            exc.reason,
        )
        raise SkillNotInstalledError(skill_name) from exc
    if loaded is None:
        raise SkillNotInstalledError(skill_name)
    content, stages, outputs = loaded
    if not stages:
        return SkillPrompt(
            prompt=topic,
            catalog=_empty_catalog(),
            raw_content=content,
        )

    manifest = _STAGE_MANIFEST_TEMPLATE.format(
        skill_name=skill_name,
        stage_list=_format_stage_list(stages),
        marker_quick_reference=_format_marker_quick_reference(stages),
        outputs_block=_format_outputs_block(outputs),
    )
    body = _extract_body(content)
    # Plant the per-session canary tripwire at the top of the skill body so a
    # verbatim dump of the skill content carries it out (see security/canary.py).
    from security.canary import embed_canary

    body = embed_canary(body, session_id or "-")
    prompt = f"{manifest}\n\n{body}\n\nUse the {skill_name} skill to: {topic}"
    return SkillPrompt(
        prompt=prompt,
        catalog=build_catalog(stages, outputs),
        raw_content=content,
    )


def read_skill_raw(skill_name: str, workspace_dir: str) -> str:
    """Return the raw ``SKILL.md`` content for ``skill_name`` (empty
    string when the file is missing).

    Used by the continued-chat producer to refresh the per-session skill
    fingerprint without rebuilding the full prompt+catalog (which is only
    needed on the first turn).
    """
    skill_path = Path(workspace_dir) / ".claude" / "skills" / skill_name / "SKILL.md"
    if not skill_path.exists():
        return ""
    return skill_path.read_text(encoding="utf-8")


def load_catalog(skill_name: str, workspace_dir: str) -> StageCatalog:
    """Rebuild the label catalog (and outputs manifest) without constructing
    a full prompt.

    Used by chat() — the stage manifest text is only injected on the first
    turn (start); continued turns inherit it via SDK resume but still need
    the catalog to translate marker ids back into labels and to drive
    manifest-based output collection at turn-done.

    Continued-chat path stays fail-soft on invalid frontmatter: by this
    point the session is already running, so the only realistic invalidation
    mode is a mid-flight SKILL.md edit. Soft-fall to an empty catalog —
    the marker parser already handles "no catalog" by falling back to id
    strings, matching the existing missing-file behavior.
    """
    try:
        loaded = _load_skill(skill_name, workspace_dir)
    except FrontmatterInvalidError as exc:
        logger.warning(
            "[skill-frontmatter-degrade] continued-chat sees invalid "
            "frontmatter for skill=%s (%s); empty catalog",
            skill_name,
            exc.reason,
        )
        return _empty_catalog()
    if loaded is None:
        return _empty_catalog()
    _, stages, outputs = loaded
    if not stages:
        return _empty_catalog()
    return build_catalog(stages, outputs)


# ---------------------------------------------------------------------------
# Agent options — moved to ``api.sdk_options``
# ---------------------------------------------------------------------------
#
# ``build_options`` previously lived here, but it's an SDK transport
# concern (``ClaudeAgentOptions`` factory), not CSIP grammar. Re-exported
# from ``api.sdk_options`` so existing callers (`csip.build_options(...)`)
# keep working; new code should import from ``api.sdk_options``.

from .sdk_options import build_options  # noqa: E402  (back-compat re-export)

__all__ = [
    "ALLOWED_STATUSES",
    "ALLOWED_USER_ACTIONS",
    "GATE_STATUSES",
    "_CSIP_STATE_CHANNEL",
    "_MARKER_REFERENCE_FOOTER",
    "_MARKER_REFERENCE_HEADER",
    "_OUTPUTS_BLOCK_HEADER",
    "_format_marker_quick_reference",
    "build_options",
]
