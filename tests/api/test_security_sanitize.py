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


def test_sanitize_redacts_repo_root_paths():
    """Any absolute path under the repo root is redacted, not just results/.
    The skill prompt asks the LLM not to leak filesystem layout; this is the
    safety net when the LLM ignores that instruction."""
    text = f"unrelated path {PROJECT_ROOT}/projects/datavibe/skill.md is fine"
    out = sanitize_text(text)
    assert "[结果文件]" in out
    assert "/projects/datavibe/skill.md" not in out


def test_sanitize_redacts_macos_home():
    text = "leaked /Users/alice/secret.txt out"
    out = sanitize_text(text)
    assert "[结果文件]" in out
    assert "/Users/alice/secret.txt" not in out


def test_sanitize_redacts_linux_home():
    text = "/home/bob/.config/credentials.json"
    out = sanitize_text(text)
    assert "[结果文件]" in out
    assert "/home/bob/" not in out


def test_sanitize_redacts_tilde_home():
    text = "config at ~/foo/bar.conf shown"
    out = sanitize_text(text)
    assert "[结果文件]" in out
    assert "~/foo/bar.conf" not in out


def test_sanitize_redacts_etc():
    text = "see /etc/passwd file"
    out = sanitize_text(text)
    assert "[结果文件]" in out


def test_sanitize_redacts_var():
    text = "logs at /var/log/app.log"
    out = sanitize_text(text)
    assert "[结果文件]" in out


def test_sanitize_redacts_app_dir_in_container():
    text = "container path /app/results/x.html done"
    out = sanitize_text(text)
    assert "[结果文件]" in out
    assert "/app/results/x.html" not in out


def test_sanitize_idempotent():
    text = f"path {PROJECT_ROOT}/results/a/x.md and /Users/alice/y.txt"
    out_once = sanitize_text(text)
    out_twice = sanitize_text(out_once)
    assert out_once == out_twice


def test_sanitize_pure_text_passthrough():
    text = "research findings: market grew 30% YoY in Q3"
    assert sanitize_text(text) == text


def test_sanitize_url_path_passthrough():
    """URL paths (https://example.com/path) must NOT be redacted — they're
    legitimate references in research output."""
    text = "see https://example.com/article/123 for context"
    assert sanitize_text(text) == text
