"""Integration test: ysinsight-knowledge-qa skill against the real YS knowledge base.

Runs the skill's bundled ``scripts/knowledge_qa.py`` as a subprocess (the same way
the platform invokes it via the Bash tool) and asserts that a real-estate
question returns sensible content.

Skipped automatically when the YS env vars are not configured. Marked
``integration`` so a default ``pytest`` run does not hit the network — invoke
explicitly with ``pytest -m integration`` (or rely on auto-skip if vars unset).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

# ---------------------------------------------------------------------------
# Paths & marks
# ---------------------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SKILL_DIR = REPO_ROOT / "project_sources/skills/tools/ysinsight-knowledge-qa"
SCRIPT_PATH = SKILL_DIR / "scripts/knowledge_qa.py"

# Tokens that must appear somewhere in a real-estate answer for it to count
# as "topical". Tolerant on purpose — the KB phrasing varies.
REAL_ESTATE_TOKENS = ("房", "楼市", "地产", "住宅", "购房", "成交", "房价")

# Database known to live on the production YS server (verified via
# --list-databases). Pinning avoids fuzzy routing flakes.
REAL_ESTATE_DATABASE = "北京房地产社媒库"

# Real-estate question used as the integration probe. Crafted to match the
# Beijing real-estate social-media corpus so retrieval should succeed.
REAL_ESTATE_QUESTION = "近期社媒上北京楼市的主要讨论话题有哪些？"

# Generous total budget — KB queries are documented as 1–5 min, sometimes longer.
MAX_POLL_TIME_SECONDS = 900
SUBPROCESS_TIMEOUT_SECONDS = MAX_POLL_TIME_SECONDS + 60


pytestmark = pytest.mark.integration


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _load_dotenv_if_present() -> dict[str, str]:
    """Surface the .env file's YS vars into a dict (does not mutate os.environ)."""
    env_file = REPO_ROOT / ".env"
    if not env_file.exists():
        return {}
    out: dict[str, str] = {}
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


@pytest.fixture(scope="module")
def ys_env() -> dict[str, str]:
    """Resolve YS credentials from os.environ first, then .env file."""
    dotenv = _load_dotenv_if_present()
    url = os.environ.get("YSINSIGHT_KNOWLEDGE_QA_URL") or dotenv.get("YSINSIGHT_KNOWLEDGE_QA_URL")
    token = os.environ.get("YSINSIGHT_KNOWLEDGE_QA_TOKEN") or dotenv.get("YSINSIGHT_KNOWLEDGE_QA_TOKEN")
    if not url or not token:
        pytest.skip(
            "YSINSIGHT_KNOWLEDGE_QA_URL / _TOKEN not configured — set them or "
            "populate .env to run this integration test"
        )
    if not SCRIPT_PATH.exists():
        pytest.skip(f"skill script missing: {SCRIPT_PATH}")
    assert url and token  # narrow types past the conditional skip
    return {
        "YSINSIGHT_KNOWLEDGE_QA_URL": url,
        "YSINSIGHT_KNOWLEDGE_QA_TOKEN": token,
        # Override script's internal HTTP socket timeout — KB calls are long-tail.
        "YSINSIGHT_KNOWLEDGE_QA_TIMEOUT": str(SUBPROCESS_TIMEOUT_SECONDS),
    }


def _run_script(env: dict[str, str], *args: str) -> subprocess.CompletedProcess:
    """Run ``knowledge_qa.py`` as the platform would (Bash tool subprocess)."""
    python = shutil.which("python3") or sys.executable
    full_env = {**os.environ, **env}
    return subprocess.run(
        [python, str(SCRIPT_PATH), *args],
        env=full_env,
        capture_output=True,
        text=True,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
    )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_list_databases_smoke(ys_env):
    """Sanity gate: KB is reachable, auth works, real-estate DB is registered.

    If this fails, the query test below cannot succeed either — so it isolates
    "is the server up" from "did the query produce content".
    """
    result = _run_script(ys_env, "--list-databases")
    assert result.returncode == 0, (
        f"list-databases failed (exit {result.returncode}).\n"
        f"stdout:\n{result.stdout}\n\nstderr:\n{result.stderr}"
    )
    databases = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    assert databases, f"server returned an empty database list — stdout: {result.stdout!r}"
    assert REAL_ESTATE_DATABASE in databases, (
        f"expected real-estate KB {REAL_ESTATE_DATABASE!r} not registered on server.\n"
        f"available: {databases}"
    )


def test_real_estate_query_returns_topical_answer(ys_env):
    """Ask a real-estate question; assert the response is non-empty and on-topic.

    "On-topic" is judged by the presence of at least one real-estate token —
    deliberately tolerant because phrasing in retrieved snippets varies. We do
    NOT assert specific facts (the KB content can change).
    """
    result = _run_script(
        ys_env,
        "--question", REAL_ESTATE_QUESTION,
        "--database", REAL_ESTATE_DATABASE,
        "--poll-interval", "10",
        "--max-poll-time", str(MAX_POLL_TIME_SECONDS),
    )

    # Surface stderr (poll progress) on failure so flakes are diagnosable.
    assert result.returncode == 0, (
        f"knowledge_qa.py exited {result.returncode}.\n"
        f"stdout (truncated):\n{result.stdout[:2000]}\n\n"
        f"stderr:\n{result.stderr}"
    )

    answer = result.stdout.strip()
    assert answer, "knowledge_qa.py returned empty stdout — KB likely returned an empty result"

    matched = [t for t in REAL_ESTATE_TOKENS if t in answer]
    assert matched, (
        f"answer did not contain any real-estate token {REAL_ESTATE_TOKENS!r}.\n"
        f"answer (first 1000 chars):\n{answer[:1000]}"
    )

    # Length sanity — true KB responses for trend questions tend to be at
    # least a couple of sentences. Very short answers usually indicate a
    # routing failure (e.g. KB selected was unrelated).
    assert len(answer) >= 60, (
        f"answer suspiciously short ({len(answer)} chars) — likely KB routing miss.\n"
        f"answer:\n{answer}"
    )
