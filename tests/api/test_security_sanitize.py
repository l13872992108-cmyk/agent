"""Output sanitisation — path scrubbing."""

from security.constants import PROJECT_ROOT
from security.sanitize import sanitize_text


def test_sanitize_replaces_results_paths():
    text = f"see {PROJECT_ROOT}/results/abcd1234/report.html for details"
    out = sanitize_text(text)
    assert "results/" not in out
    assert "[结果文件]" in out


def test_sanitize_passthrough_when_no_match():
    text = "regular text without any path"
    assert sanitize_text(text) == text


def test_sanitize_handles_empty_string():
    assert sanitize_text("") == ""


def test_sanitize_strips_multiple_paths():
    text = (
        f"first {PROJECT_ROOT}/results/a/x.md "
        f"second {PROJECT_ROOT}/results/b/y.md done"
    )
    out = sanitize_text(text)
    assert out.count("[结果文件]") == 2


def test_sanitize_does_not_touch_non_results_paths():
    """Only ``<repo>/results/...`` matches; other absolute paths pass through."""
    text = f"unrelated path {PROJECT_ROOT}/projects/datavibe/skill.md is fine"
    assert sanitize_text(text) == text
