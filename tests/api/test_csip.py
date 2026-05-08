"""CSIP frontmatter parsing, stage catalog, prompt construction."""

from pathlib import Path

import pytest

from api import csip


# ---------------------------------------------------------------------------
# Frontmatter parsing
# ---------------------------------------------------------------------------

def test_parse_frontmatter_extracts_csip_block():
    content = """---
name: example
csip:
  mode: conversation
  stages:
    - id: research
      label: Stage 1
      gate:
        id: outline_review
        label: Outline review
    - id: report
---

body
"""
    fm = csip._parse_frontmatter(content)
    assert fm["name"] == "example"
    assert fm["csip"]["mode"] == "conversation"


def test_parse_frontmatter_returns_empty_when_missing():
    assert csip._parse_frontmatter("# just markdown") == {}


def test_extract_body_strips_frontmatter():
    content = "---\nname: x\n---\nhello world"
    assert csip._extract_body(content) == "hello world"


def test_extract_body_passthrough_when_no_frontmatter():
    assert csip._extract_body("plain") == "plain"


# ---------------------------------------------------------------------------
# Stage normalization + catalog
# ---------------------------------------------------------------------------

def test_parse_skill_stages_falls_back_label_to_id():
    fm = {"csip": {"stages": [{"id": "alpha"}, {"id": "beta", "label": "Beta!"}]}}
    stages = csip.parse_skill_stages(fm)
    assert stages[0] == {"id": "alpha", "label": "alpha", "gate": None}
    assert stages[1]["label"] == "Beta!"


def test_parse_skill_stages_normalizes_gate_label():
    fm = {"csip": {"stages": [{"id": "s1", "gate": {"id": "g1"}}]}}
    stages = csip.parse_skill_stages(fm)
    assert stages[0]["gate"] == {"id": "g1", "label": "g1"}


def test_parse_skill_stages_accepts_string_gate_shorthand():
    """``gate: gate_summary`` (string) is the form used by datavibe / conversation-style."""
    fm = {"csip": {"stages": [{"id": "s1", "gate": "gate_summary"}]}}
    stages = csip.parse_skill_stages(fm)
    assert stages[0]["gate"] == {"id": "gate_summary", "label": "gate_summary"}


def test_parse_skill_stages_accepts_full_gate_object():
    fm = {"csip": {"stages": [{"id": "s1", "gate": {"id": "g1", "label": "Confirm"}}]}}
    stages = csip.parse_skill_stages(fm)
    assert stages[0]["gate"] == {"id": "g1", "label": "Confirm"}


def test_parse_skill_stages_drops_unrecognised_gate_shape():
    fm = {"csip": {"stages": [{"id": "s1", "gate": ["bad", "shape"]}]}}
    stages = csip.parse_skill_stages(fm)
    assert stages[0]["gate"] is None


def test_build_catalog_handles_string_gate_shorthand():
    """Both gate shapes feed the catalog uniformly — labels look up by gate id."""
    fm = {
        "csip": {
            "stages": [
                {"id": "s1", "label": "First", "gate": "gate_summary"},
                {"id": "s2", "gate": {"id": "g2", "label": "Choose"}},
            ]
        }
    }
    stages = csip.parse_skill_stages(fm)
    catalog = csip.build_catalog(stages)
    assert catalog.gate_label("gate_summary") == "gate_summary"
    assert catalog.gate_label("g2") == "Choose"


def test_build_catalog_provides_label_lookup():
    stages = [
        {"id": "s1", "label": "First", "gate": {"id": "g1", "label": "Confirm"}},
        {"id": "s2", "label": "Second", "gate": None},
    ]
    catalog = csip.build_catalog(stages)
    assert catalog.stage_label("s1") == "First"
    assert catalog.stage_label("s2") == "Second"
    assert catalog.gate_label("g1") == "Confirm"
    assert catalog.gate_label(None) is None
    assert catalog.stage_label("missing") is None


# ---------------------------------------------------------------------------
# Prompt construction
# ---------------------------------------------------------------------------

@pytest.fixture
def sample_skill_workspace(tmp_path) -> Path:
    workspace = tmp_path / "workspace"
    skill_dir = workspace / ".claude" / "skills" / "demo"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        """---
name: demo
csip:
  mode: conversation
  stages:
    - id: stage_one
      label: Stage One
      gate:
        id: gate_one
        label: Confirm
---

# Demo skill

Body content here.
""",
        encoding="utf-8",
    )
    return workspace


def test_build_skill_prompt_injects_stage_manifest(sample_skill_workspace):
    out = csip.build_skill_prompt("demo", "research X", str(sample_skill_workspace))
    assert "stage_one" in out.prompt
    assert "[STATE:" in out.prompt
    assert "Use the demo skill to: research X" in out.prompt
    assert out.catalog.stage_label("stage_one") == "Stage One"
    assert out.catalog.gate_label("gate_one") == "Confirm"


def test_build_skill_prompt_falls_back_when_skill_missing(tmp_path):
    out = csip.build_skill_prompt("nope", "topic", str(tmp_path))
    assert out.prompt == "Use the nope skill to: topic"
    assert out.catalog.stage_labels == {}


def test_load_catalog_skips_prompt_construction(sample_skill_workspace):
    catalog = csip.load_catalog("demo", str(sample_skill_workspace))
    assert catalog.stage_label("stage_one") == "Stage One"
    assert catalog.gate_label("gate_one") == "Confirm"


# ---------------------------------------------------------------------------
# Frontmatter pydantic schema (TD-011)
# ---------------------------------------------------------------------------

def test_validate_frontmatter_accepts_minimal_skill():
    content = """---
name: tool-skill
description: A tool that does X
---

body
"""
    fm = csip.validate_skill_frontmatter(content)
    assert fm is not None
    assert fm.name == "tool-skill"
    assert fm.csip is None  # tool skills can omit csip


def test_validate_frontmatter_accepts_full_csip():
    content = """---
name: workflow-skill
csip:
  mode: conversation
  stages:
    - id: s1
      label: Stage One
      gate: g1
    - id: s2
      label: Stage Two
      gate:
        id: g2
        label: Confirm
---

body
"""
    fm = csip.validate_skill_frontmatter(content)
    assert fm is not None
    assert fm.csip is not None
    assert len(fm.csip.stages) == 2
    # gate string shorthand
    assert fm.csip.stages[0].gate == "g1"
    # gate object form
    gate1 = fm.csip.stages[1].gate
    assert isinstance(gate1, csip.GateObject)
    assert gate1.id == "g2"
    assert gate1.label == "Confirm"


def test_validate_frontmatter_rejects_missing_name():
    content = """---
description: oops, no name
---
body
"""
    assert csip.validate_skill_frontmatter(content) is None


def test_validate_frontmatter_rejects_unknown_csip_field():
    content = """---
name: bad
csip:
  mode: conversation
  stages: []
  unknown_field: oops
---
"""
    assert csip.validate_skill_frontmatter(content) is None


def test_validate_frontmatter_rejects_unknown_stage_field():
    content = """---
name: bad
csip:
  stages:
    - id: s1
      bogus: extra
---
"""
    assert csip.validate_skill_frontmatter(content) is None


def test_validate_frontmatter_returns_none_when_absent():
    content = "# just markdown, no frontmatter"
    assert csip.validate_skill_frontmatter(content) is None


def test_validate_frontmatter_tolerates_extra_top_level_fields():
    """Top-level extras (e.g. ``trigger``) are allowed (extra='allow')."""
    content = """---
name: workflow-skill
trigger: /workflow
custom_business_field: whatever
csip:
  mode: conversation
  stages: []
---
"""
    fm = csip.validate_skill_frontmatter(content)
    assert fm is not None


def test_validate_all_skill_frontmatter_walks_projects(tmp_path):
    """Walks ``projects/*/.claude/skills/*/SKILL.md`` and tallies invalid files."""
    projects = tmp_path / "projects"
    # Valid skill
    good = projects / "p1" / ".claude" / "skills" / "good-skill"
    good.mkdir(parents=True)
    (good / "SKILL.md").write_text(
        "---\nname: good\ndescription: ok\n---\nbody",
        encoding="utf-8",
    )
    # Invalid skill (no name)
    bad = projects / "p1" / ".claude" / "skills" / "bad-skill"
    bad.mkdir(parents=True)
    (bad / "SKILL.md").write_text(
        "---\ndescription: missing name\n---\nbody",
        encoding="utf-8",
    )

    checked, errors = csip.validate_all_skill_frontmatter(projects)
    assert checked == 2
    assert errors == 1


def test_validate_all_skill_frontmatter_handles_empty_tree(tmp_path):
    checked, errors = csip.validate_all_skill_frontmatter(tmp_path / "nonexistent")
    assert (checked, errors) == (0, 0)
