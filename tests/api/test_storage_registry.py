"""Resource registry: register, lookup, list, save_result orchestration."""

from pathlib import Path

import pytest

from api.storage import registry


def _write(path: Path, content: str = "data") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# register_file_resource
# ---------------------------------------------------------------------------

def test_register_writes_into_session_dir(tmp_results_dir, tmp_path):
    src = _write(tmp_path / "src.md", "# hello")
    rid = registry.register_file_resource("sess1", src, role="artifact")
    assert rid is not None
    entry = registry.get_resource_entry(rid)
    assert entry is not None
    assert entry.role == "artifact"
    assert entry.session_id == "sess1"
    assert entry.path.read_text() == "# hello"
    assert entry.path.parent == tmp_results_dir / "sess1"


def test_register_skips_missing_file(tmp_results_dir, tmp_path):
    assert registry.register_file_resource("sess1", tmp_path / "missing.md") is None


def test_register_blocks_sensitive_path(tmp_results_dir):
    assert registry.register_file_resource("sess1", Path("/etc/passwd")) is None


def test_register_assigns_correct_media_type(tmp_results_dir, tmp_path):
    src = _write(tmp_path / "data.csv", "a,b,c")
    rid = registry.register_file_resource("sess1", src)
    assert rid is not None
    entry = registry.get_resource_entry(rid)
    assert entry is not None
    assert entry.media_type == "text/csv"


def test_resource_id_is_stable_across_calls(tmp_results_dir, tmp_path):
    src = _write(tmp_path / "x.md")
    rid1 = registry.register_file_resource("sess1", src)
    registry._resources.clear()
    rid2 = registry.register_file_resource("sess1", src)
    assert rid1 == rid2


def test_resource_id_differs_across_sessions(tmp_results_dir, tmp_path):
    src = _write(tmp_path / "x.md")
    rid_a = registry.register_file_resource("sessA", src)
    rid_b = registry.register_file_resource("sessB", src)
    assert rid_a != rid_b


# ---------------------------------------------------------------------------
# get_resource_path
# ---------------------------------------------------------------------------

def test_warm_lookup(tmp_results_dir, tmp_path):
    src = _write(tmp_path / "warm.md")
    rid = registry.register_file_resource("sess1", src)
    assert rid is not None
    assert registry.get_resource_path(rid) == tmp_results_dir / "sess1" / "warm.md"


def test_filesystem_fallback_after_db_wipe(tmp_results_dir, tmp_path):
    """After DROPPING the resources table, file scan still finds and re-registers."""
    src = _write(tmp_path / "cold.md")
    rid = registry.register_file_resource("sess1", src)
    assert rid is not None

    # Wipe the resources table to simulate a fresh-deploy / migration scenario.
    from api import _db
    with _db.connect() as conn:
        conn.execute("DELETE FROM resources")

    found = registry.get_resource_path(rid)
    assert found is not None
    assert found.name == "cold.md"
    # Fallback re-inserted the row; subsequent lookups go through DB again.
    assert registry.get_resource_entry(rid) is not None


def test_get_resource_path_returns_none_for_unknown_id(tmp_results_dir):
    assert registry.get_resource_path("deadbeef" * 2) is None


# ---------------------------------------------------------------------------
# Persistence — SQLite-backed
# ---------------------------------------------------------------------------

def test_registry_persists_to_sqlite(tmp_results_dir, tmp_path):
    """TD-020 regression: registration writes through to the resources table."""
    from api import _db

    src = _write(tmp_path / "x.md", "hi")
    rid = registry.register_file_resource("sess1", src)
    assert rid is not None

    with _db.connect() as conn:
        cur = conn.execute(
            "SELECT session_id, filename, media_type FROM resources WHERE resource_id=?",
            (rid,),
        )
        row = cur.fetchone()
    assert row is not None
    assert row["session_id"] == "sess1"
    assert row["filename"] == "x.md"


def test_path_traversal_entries_blocked_on_read(tmp_results_dir):
    """If somehow a row escapes RESULTS_DIR, ``get_resource_entry`` rejects it."""
    from api import _db

    # Force-insert a row whose path escapes the results dir.
    bad_path = (tmp_results_dir / ".." / "outside.md").resolve()
    with _db.connect() as conn:
        conn.execute(
            "INSERT INTO resources (resource_id, session_id, role, filename, path, media_type, created_at) "
            "VALUES (?, 'sess1', 'attachment', 'outside.md', ?, 'text/markdown', '2026-01-01T00:00:00')",
            ("badbadbadbadbad1", str(bad_path)),
        )
    assert registry.get_resource_entry("badbadbadbadbad1") is None


def test_concurrent_registration_does_not_lose_entries(tmp_results_dir, tmp_path):
    """TD-020 fix: SQLite-backed registry no longer overwrites between writers.

    Pre-fix, parallel processes both writing the JSON file would last-writer-win.
    With SQLite WAL, both rows persist independently.
    """
    src1 = _write(tmp_path / "alpha.md")
    src2 = _write(tmp_path / "beta.md")
    rid1 = registry.register_file_resource("sessA", src1)
    rid2 = registry.register_file_resource("sessB", src2)
    assert rid1 and rid2 and rid1 != rid2

    # Both rows present after either registration.
    assert registry.get_resource_entry(rid1) is not None
    assert registry.get_resource_entry(rid2) is not None


# ---------------------------------------------------------------------------
# list_session_resources
# ---------------------------------------------------------------------------

def test_list_uses_registry_when_warm(tmp_results_dir, tmp_path):
    src = _write(tmp_path / "a.md")
    registry.register_file_resource("sess1", src, role="artifact")
    listing = registry.list_session_resources("sess1")
    assert len(listing) == 1
    assert listing[0]["filename"] == "a.md"
    assert listing[0]["role"] == "artifact"


def test_list_falls_back_to_filesystem(tmp_results_dir):
    session_dir = tmp_results_dir / "sess2"
    session_dir.mkdir(parents=True)
    (session_dir / "report.html").write_text("<html/>")
    (session_dir / "data.csv").write_text("a,b")
    listing = registry.list_session_resources("sess2")
    names = sorted(item["filename"] for item in listing)
    assert names == ["data.csv", "report.html"]


def test_list_empty_for_unknown_session(tmp_results_dir):
    assert registry.list_session_resources("nope") == []


# ---------------------------------------------------------------------------
# save_result orchestration
# ---------------------------------------------------------------------------

def test_save_result_registers_workspace_artifacts(tmp_results_dir, tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _write(workspace / "report.html", "<html/>")
    out_text, summary = registry.save_result("sess1", "see results.", workspace_dir=str(workspace))
    assert out_text == "see results."
    assert len(summary.artifacts) == 1


def test_save_result_replaces_inline_paths(tmp_results_dir, tmp_path, monkeypatch):
    """Paths the LLM wrote into prose are registered AND scrubbed from text."""
    import config

    monkeypatch.setattr(config, "_REPO_ROOT", tmp_path)
    target = _write(tmp_path / "extra.md", "data")

    text = f"Output is at {target}"
    new_text, summary = registry.save_result("sess1", text)
    assert "resource://" in new_text
    assert str(target) not in new_text
    assert len(summary.attachments) == 1


def test_save_result_dedupes_artifacts_already_seen_via_workspace(tmp_results_dir, tmp_path, monkeypatch):
    """Files matched by both workspace scan AND text path extraction land once."""
    import config

    workspace = tmp_path / "ws"
    workspace.mkdir()
    fp = _write(workspace / "report.md", "x")
    monkeypatch.setattr(config, "_REPO_ROOT", tmp_path)

    text = f"see {fp}"
    new_text, summary = registry.save_result("sess1", text, workspace_dir=str(workspace))
    # Artifact path was found via workspace scan AND text — but only registered once.
    assert len(summary.artifacts) == 1
    assert len(summary.attachments) == 0
    # And the prose path is NOT replaced (artifact takes precedence).
    assert str(fp) in new_text


def test_save_result_creates_session_dir_even_without_artifacts(tmp_results_dir):
    registry.save_result("sess-empty", "no paths here")
    assert (tmp_results_dir / "sess-empty").exists()
