"""Pin test: the `ysinsight-conversation-skill-audit` SKILL.md stays aligned
with the protocol/code it references.

The audit skill is a source-coupled doc artifact — its Section A inlines the
frontmatter schema and its Section B names the platform's prompt-injection
layers by their *exact constant + module* (e.g. ``config._TOOL_DISPATCH_POLICY``,
``csip._MARKER_REFERENCE_HEADER``). When those symbols are renamed or moved,
the skill silently drifts and starts giving authors wrong advice. This test
turns that drift into a CI failure instead.

See `.claude/code-to-doc-map.md` 代码文件 → 文档映射表 (config.py / csip.py / skills row).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

# If any of these imports fail, a referenced constant was renamed/moved —
# update the skill (and this list) together. They are asserted on in
# `test_referenced_constants_resolve` so the binding is a real use, not dead.
from api import csip as csip_mod
from api.csip import (
    _COMPLETION_REFERENCE,
    _GATE_REFERENCE_HEADER,
    _MARKER_REFERENCE_HEADER,
    _NO_GATES_NOTE,
    _OUTPUTS_BLOCK_HEADER,
)
from api.csip import SkillFrontmatter, validate_skill_frontmatter
from config import _TOOL_DISPATCH_POLICY, _UNTRUSTED_DATA_ANCHOR

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SKILL_MD = _REPO_ROOT / "skills" / "ysinsight-conversation-skill-audit" / "SKILL.md"

# Symbol → defining module. The skill must never attribute a symbol to the
# wrong module (the bug fixed 2026-05-24: config._MARKER_REFERENCE_HEADER).
_CSIP_SYMBOLS = {
    "_MARKER_REFERENCE_HEADER",
    "_GATE_REFERENCE_HEADER",
    "_COMPLETION_REFERENCE",
    "_OUTPUTS_BLOCK_HEADER",
    "_NO_GATES_NOTE",
}
_CONFIG_SYMBOLS = {
    "_UNTRUSTED_DATA_ANCHOR",
    "_TOOL_DISPATCH_POLICY",
}


@pytest.fixture(scope="module")
def skill_text() -> str:
    return _SKILL_MD.read_text(encoding="utf-8")


def test_skill_file_exists() -> None:
    assert _SKILL_MD.is_file(), f"audit skill missing at {_SKILL_MD}"


def test_referenced_constants_resolve() -> None:
    """Every injection-layer constant the skill names must exist and be a
    non-empty prompt string in its stated module."""
    csip_consts = {
        "csip._MARKER_REFERENCE_HEADER": _MARKER_REFERENCE_HEADER,
        "csip._GATE_REFERENCE_HEADER": _GATE_REFERENCE_HEADER,
        "csip._COMPLETION_REFERENCE": _COMPLETION_REFERENCE,
        "csip._OUTPUTS_BLOCK_HEADER": _OUTPUTS_BLOCK_HEADER,
        "csip._NO_GATES_NOTE": _NO_GATES_NOTE,
        "config._UNTRUSTED_DATA_ANCHOR": _UNTRUSTED_DATA_ANCHOR,
        "config._TOOL_DISPATCH_POLICY": _TOOL_DISPATCH_POLICY,
    }
    for name, value in csip_consts.items():
        assert isinstance(value, str) and value.strip(), f"{name} is empty/not a str"
    # Module attribution: the csip-defined constants live on the csip module.
    assert csip_mod._MARKER_REFERENCE_HEADER is _MARKER_REFERENCE_HEADER


def test_csip_symbols_not_attributed_to_config(skill_text: str) -> None:
    for sym in _CSIP_SYMBOLS:
        m = re.search(rf"config(?:\.py)?[.:]{re.escape(sym)}", skill_text)
        assert m is None, (
            f"{sym} is defined in src/api/csip.py but the skill references it "
            f"under `config` ({m.group(0) if m else ''}) — fix the module prefix."
        )


def test_config_symbols_not_attributed_to_csip(skill_text: str) -> None:
    for sym in _CONFIG_SYMBOLS:
        m = re.search(rf"\bcsip(?:\.py)?[.:]{re.escape(sym)}", skill_text)
        assert m is None, (
            f"{sym} is defined in src/config.py but the skill references it "
            f"under `csip` ({m.group(0) if m else ''}) — fix the module prefix."
        )


def test_trigger_is_not_a_validated_frontmatter_field() -> None:
    """The skill marks `trigger:` optional because the platform does not
    validate or consume it. If it ever becomes a real schema field, this
    fails — re-check Section A's `# optional` annotation and docs/04 §2.1.
    """
    assert "trigger" not in SkillFrontmatter.model_fields, (
        "`trigger` is now a SkillFrontmatter field — update the audit skill's "
        "Section A (currently marks it optional/unconsumed) and docs/04 §2.1."
    )


def test_audit_skill_is_itself_csip_valid() -> None:
    """Dogfood: the auditor's own SKILL.md must pass frontmatter validation."""
    content = _SKILL_MD.read_text(encoding="utf-8")
    fm = validate_skill_frontmatter(content)
    assert fm is not None, "audit skill's own frontmatter fails validation"
    assert fm.csip is not None and fm.csip.stages, "audit skill must declare csip.stages"
