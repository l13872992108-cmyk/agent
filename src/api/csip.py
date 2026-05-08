"""CSIP frontmatter parsing, prompt construction, stage label catalog.

Marker parsing lives in chat.py. This module is the single source of truth
for SKILL.md frontmatter → stage manifest → prompt → label catalog.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Union

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from claude_agent_sdk import ClaudeAgentOptions

from _logging import get_logger
from config import build_agent_options

logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Marker vocabulary (referenced by chat.py marker parser)
# ---------------------------------------------------------------------------

ALLOWED_STATUSES = frozenset({
    "in_progress",
    "waiting_for_confirmation",
    "waiting_for_input",
    "waiting_for_choice",
    "blocked",
    "completed",
    "error",
})

ALLOWED_USER_ACTIONS = frozenset({
    "none",
    "confirm",
    "revise",
    "provide_info",
    "choose",
    "retry",
})

GATE_STATUSES = frozenset({"waiting_for_confirmation", "waiting_for_choice"})


# ---------------------------------------------------------------------------
# Stage catalog — TD-001: frontmatter labels are joined back into session_state
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class StageCatalog:
    """Frozen lookup tables built once per session start.

    Maps the opaque stage_id / gate_id strings emitted by markers back to
    their human-readable labels declared in SKILL.md frontmatter.
    """

    stage_labels: dict[str, str] = field(default_factory=dict)
    gate_labels: dict[str, str] = field(default_factory=dict)

    def stage_label(self, stage_id: Optional[str]) -> Optional[str]:
        if not stage_id:
            return None
        return self.stage_labels.get(stage_id)

    def gate_label(self, gate_id: Optional[str]) -> Optional[str]:
        if not gate_id:
            return None
        return self.gate_labels.get(gate_id)


def _empty_catalog() -> StageCatalog:
    return StageCatalog()


# ---------------------------------------------------------------------------
# Frontmatter schema (pydantic validation)
# ---------------------------------------------------------------------------

class GateObject(BaseModel):
    """Object form of a gate declaration: ``{id: ..., label: ...}``."""
    id: str
    label: Optional[str] = None
    model_config = ConfigDict(extra="forbid")


class StageDecl(BaseModel):
    """One stage in ``csip.stages[]``. ``gate`` accepts either string (shorthand) or object form."""
    id: str
    label: Optional[str] = None
    gate: Optional[Union[str, GateObject]] = None
    model_config = ConfigDict(extra="forbid")


class CSIPSection(BaseModel):
    """``csip:`` block. Currently only ``conversation`` mode is supported."""
    mode: str = Field(default="conversation")
    stages: list[StageDecl] = Field(default_factory=list)
    model_config = ConfigDict(extra="forbid")


class SkillFrontmatter(BaseModel):
    """Validated SKILL.md frontmatter; tolerates extra top-level fields."""
    name: str
    description: Optional[str] = None
    csip: Optional[CSIPSection] = None
    model_config = ConfigDict(extra="allow")


# ---------------------------------------------------------------------------
# Frontmatter parsing
# ---------------------------------------------------------------------------

_FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---", re.DOTALL)
_FRONTMATTER_END_RE = re.compile(r"^---\n.*?\n---\n", re.DOTALL)


def _parse_frontmatter(content: str) -> dict:
    match = _FRONTMATTER_RE.match(content)
    if not match:
        return {}
    return yaml.safe_load(match.group(1)) or {}


def validate_skill_frontmatter(content: str) -> Optional[SkillFrontmatter]:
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


def validate_all_skill_frontmatter(projects_root: Path) -> tuple[int, int]:
    """Walk ``projects/*/.claude/skills/*/SKILL.md`` and validate each.

    Returns ``(checked, error_count)``. Errors are logged but never raise —
    invalid skills will skip CSIP behavior at runtime (existing fallback),
    which is preferable to blocking startup over a single bad skill.
    """
    skill_files = list(projects_root.rglob(".claude/skills/*/SKILL.md"))
    errors = 0
    for path in skill_files:
        try:
            content = path.read_text(encoding="utf-8")
        except OSError as exc:
            logger.error("[csip] cannot read %s: %s", path, exc)
            errors += 1
            continue
        if validate_skill_frontmatter(content) is None:
            logger.error("[csip] invalid frontmatter in %s", path)
            errors += 1
    if skill_files:
        logger.info(
            "[csip] frontmatter validation: %d skills checked, %d invalid",
            len(skill_files), errors,
        )
    return len(skill_files), errors


def _extract_body(content: str) -> str:
    match = _FRONTMATTER_END_RE.match(content)
    return content[match.end():] if match else content


def parse_skill_stages(frontmatter: dict) -> list[dict]:
    """Extract csip.stages[] from frontmatter, normalising label/gate forms.

    Two ``gate`` shapes are accepted (both appear in production SKILL.md files):

    - String shorthand: ``gate: gate_summary`` → label falls back to id.
    - Object form: ``gate: {id: gate_summary, label: 摘要确认}``.
    """
    stages = frontmatter.get("csip", {}).get("stages", [])
    normalized: list[dict] = []
    for s in stages:
        stage_id = s["id"]
        normalized.append({
            "id": stage_id,
            "label": s.get("label", stage_id),
            "gate": _normalize_gate(s.get("gate")),
        })
    return normalized


def _normalize_gate(gate) -> Optional[dict]:
    """Return ``{id, label}`` dict from either string or object form, or None."""
    if gate is None:
        return None
    if isinstance(gate, str):
        return {"id": gate, "label": gate}
    if isinstance(gate, dict) and "id" in gate:
        gate_id = gate["id"]
        return {"id": gate_id, "label": gate.get("label", gate_id)}
    logger.warning("[CSIP frontmatter] unrecognised gate shape: %r", gate)
    return None


def build_catalog(stages: list[dict]) -> StageCatalog:
    stage_labels = {s["id"]: s["label"] for s in stages}
    gate_labels = {
        s["gate"]["id"]: s["gate"]["label"]
        for s in stages if s["gate"] is not None
    }
    return StageCatalog(stage_labels=stage_labels, gate_labels=gate_labels)


# ---------------------------------------------------------------------------
# Prompt construction
# ---------------------------------------------------------------------------

_STAGE_MANIFEST_TEMPLATE = """You are executing the {skill_name} skill.
Stages (in order):
{stage_list}

IMPORTANT: After every assistant turn, append a state marker as the LAST line of your output:
[STATE: stage=<current_stage_id> status=<status> user_action=<user_action> gate=<gate_id>]

Rules:
- stage / status / user_action are required; gate is required only when status is waiting_for_confirmation or waiting_for_choice.
- status ∈ {{in_progress, waiting_for_confirmation, waiting_for_choice, waiting_for_input, blocked, completed, error}}
- user_action ∈ {{none, confirm, choose, provide_info, revise, retry}}
- Emit the marker exactly once per turn, after the user-visible prose.

The Runtime parses the marker to drive client UI. Stage / gate ids must match this manifest.
"""


def _format_stage_list(stages: list[dict]) -> str:
    lines = []
    for i, stage in enumerate(stages, 1):
        gate = stage["gate"]
        gate_part = f" [gate: {gate['id']}]" if gate else ""
        lines.append(f"{i}. {stage['id']} — {stage['label']}{gate_part}")
    return "\n".join(lines)


@dataclass
class SkillPrompt:
    """Output of prompt construction: text to send + label catalog for response shaping."""

    prompt: str
    catalog: StageCatalog


def _load_skill(skill_name: str, workspace_dir: str) -> Optional[tuple[str, list[dict]]]:
    skill_path = Path(workspace_dir) / ".claude" / "skills" / skill_name / "SKILL.md"
    if not skill_path.exists():
        logger.warning("SKILL.md missing at %s", skill_path)
        return None
    content = skill_path.read_text(encoding="utf-8")
    stages = parse_skill_stages(_parse_frontmatter(content))
    return content, stages


def build_skill_prompt(skill_name: str, topic: str, workspace_dir: str) -> SkillPrompt:
    """Read SKILL.md from workspace, build manifest-prefixed prompt + label catalog.

    Falls back to a bare query string when SKILL.md is missing or has no
    csip.stages[] (catalog is empty and the response stays `unstructured`).
    """
    loaded = _load_skill(skill_name, workspace_dir)
    if loaded is None:
        return SkillPrompt(prompt=f"Use the {skill_name} skill to: {topic}", catalog=_empty_catalog())
    content, stages = loaded
    if not stages:
        return SkillPrompt(prompt=f"Use the {skill_name} skill to: {topic}", catalog=_empty_catalog())

    manifest = _STAGE_MANIFEST_TEMPLATE.format(
        skill_name=skill_name,
        stage_list=_format_stage_list(stages),
    )
    body = _extract_body(content)
    prompt = f"{manifest}\n\n{body}\n\nUse the {skill_name} skill to: {topic}"
    return SkillPrompt(prompt=prompt, catalog=build_catalog(stages))


def load_catalog(skill_name: str, workspace_dir: str) -> StageCatalog:
    """Rebuild the label catalog without constructing a full prompt.

    Used by chat() — manifest is only injected on the first turn (start);
    continued turns inherit it via SDK resume but still need the catalog
    to translate marker ids back into labels.
    """
    loaded = _load_skill(skill_name, workspace_dir)
    if loaded is None:
        return _empty_catalog()
    _, stages = loaded
    return build_catalog(stages) if stages else _empty_catalog()


# ---------------------------------------------------------------------------
# Agent options
# ---------------------------------------------------------------------------

def build_options(
    project_name: Optional[str],
    *,
    model: Optional[str] = None,
    resume: Optional[str] = None,
    cwd_override: Optional[str] = None,
) -> ClaudeAgentOptions:
    """Wrap config.build_agent_options for callers that don't need MCP injection."""
    return build_agent_options(
        project_name=project_name,
        model=model,
        resume=resume,
        cwd_override=cwd_override,
    )
