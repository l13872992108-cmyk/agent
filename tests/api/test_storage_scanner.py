"""Filesystem scanner + text path extraction."""

from pathlib import Path

import pytest

from api.storage import scanner


def _write(path: Path, content: str = "data") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# extract_paths
# ---------------------------------------------------------------------------

def test_extract_paths_finds_existing_files(tmp_path):
    a = _write(tmp_path / "a.md")
    b = _write(tmp_path / "subdir" / "b.html")
    text = f"see {a} and also {b}"
    paths = scanner.extract_paths(text, tmp_path)
    assert sorted(p.name for p in paths) == ["a.md", "b.html"]


def test_extract_paths_skips_nonexistent_paths(tmp_path):
    text = f"see {tmp_path / 'missing.md'}"
    assert scanner.extract_paths(text, tmp_path) == []


def test_extract_paths_dedupes_repeats(tmp_path):
    f = _write(tmp_path / "x.md")
    text = f"path {f} again {f}"
    paths = scanner.extract_paths(text, tmp_path)
    assert paths == [f]


@pytest.mark.parametrize("terminator", ["，", "。", "：", "；", "「", "」", "《", "》"])
def test_extract_paths_handles_chinese_punctuation(tmp_path, terminator):
    """Paths followed by Chinese punctuation must not be truncated."""
    f = _write(tmp_path / "report.md")
    text = f"详见 {f}{terminator}另外见其他文件"
    paths = scanner.extract_paths(text, tmp_path)
    assert paths == [f]


def test_extract_paths_skips_directories(tmp_path):
    """Only regular files are returned — directories are dropped."""
    sub = tmp_path / "subdir"
    sub.mkdir()
    text = f"check {sub}"
    assert scanner.extract_paths(text, tmp_path) == []


# ---------------------------------------------------------------------------
# scan_workspace_artifacts
# ---------------------------------------------------------------------------

def test_scan_workspace_returns_supported_extensions_only(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _write(workspace / "report.html", "<html/>")
    _write(workspace / "data.csv", "a,b")
    _write(workspace / "tmp.log", "noise")  # not in allowlist
    artifacts = scanner.scan_workspace_artifacts(workspace)
    names = sorted(p.name for p in artifacts)
    assert "report.html" in names
    assert "data.csv" in names
    assert "tmp.log" not in names


def test_scan_workspace_skips_noise_files(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _write(workspace / "report.md")
    _write(workspace / ".DS_Store", "")
    _write(workspace / "Thumbs.db", "")
    artifacts = scanner.scan_workspace_artifacts(workspace)
    names = [p.name for p in artifacts]
    assert ".DS_Store" not in names
    assert "Thumbs.db" not in names


def test_scan_workspace_returns_empty_when_dir_missing(tmp_path):
    assert scanner.scan_workspace_artifacts(tmp_path / "missing") == []


def test_scan_workspace_excludes_template_copies(tmp_path, monkeypatch):
    """Files matching projects/<x>/<rel> by (rel, size) are skipped."""
    project_root = tmp_path / "repo"
    projects_dir = project_root / "projects"
    projects_dir.mkdir(parents=True)
    template = projects_dir / "demo"
    template.mkdir()
    _write(template / "shared.md", "template body")  # 13 bytes

    monkeypatch.setattr(scanner, "get_project_root", lambda: project_root)

    workspace = tmp_path / "ws"
    workspace.mkdir()
    _write(workspace / "shared.md", "template body")  # same content/size → template
    _write(workspace / "new.md", "fresh artifact")    # generated

    artifacts = scanner.scan_workspace_artifacts(workspace)
    names = [p.name for p in artifacts]
    assert names == ["new.md"]
