"""Runner adapter for the API.

Thin orchestration layer that wires together csip, session, resource,
and chat submodules.

See docs/csip-protocol.md for the protocol contract.
"""

import logging
import platform
import subprocess
import shutil
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from config import get_project_root
from security import check_prompt_injection

from . import chat as chat_mod
from . import csip
from . import pool
from . import resource as resource_mod
from . import session as session_mod
from .resource import _get_dirs

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Session directory isolation (copy-on-run)
# ---------------------------------------------------------------------------

def _get_session_dir(session_id: str) -> Path:
    results_dir, _ = _get_dirs()
    session_dir = results_dir / session_id
    session_dir.mkdir(parents=True, exist_ok=True)
    return session_dir


def _provision_session_dir(project_name: str) -> tuple[Path, str]:
    provisional_id = str(uuid.uuid4())[:8]
    results_dir, _ = _get_dirs()
    session_dir = results_dir / provisional_id
    session_dir.mkdir(parents=True, exist_ok=True)
    workspace = session_dir / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)

    source = get_project_root() / "projects" / project_name
    # --dereference (GNU) = -L (BSD/macOS); use -L for macOS compatibility
    deref_flag = "-L" if platform.system() == "Darwin" else "--dereference"
    subprocess.run(
        ["cp", "-R", deref_flag, str(source) + "/", str(workspace)],
        check=True,
    )
    return session_dir, provisional_id


def _finalize_session_dir(provisional_id: str, real_session_id: str) -> Path:
    results_dir, _ = _get_dirs()
    provisional_dir = results_dir / provisional_id
    final_dir = results_dir / real_session_id

    if provisional_dir == final_dir:
        return final_dir

    if final_dir.exists():
        for item in provisional_dir.rglob("*"):
            if item.is_file():
                rel = item.relative_to(provisional_dir)
                dest = final_dir / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, dest)
        shutil.rmtree(provisional_dir)
    else:
        provisional_dir.rename(final_dir)
    return final_dir


def _resolve_workspace_dir(session: dict, session_id: str) -> str:
    workspace_dir = session.get("workspace_dir")
    if workspace_dir:
        return str(workspace_dir)
    return str(_get_session_dir(session_id) / "workspace")


# ---------------------------------------------------------------------------
# Post-processing helpers
# ---------------------------------------------------------------------------

@dataclass
class FinalizedResult:
    """Result of post-processing a done=true skill run."""
    message: str
    resources: list


async def _finalize_result(session_id: str, result: dict, model: Optional[str]) -> dict:
    """Run post-processing for done=true: save files, generate clean summary, build resources.

    All three steps are I/O-bound and must run outside any lock.
    Returns the modified result dict with clean message, resources fields.
    """
    if not (result.get("done") and result.get("message")):
        return result

    raw_msg = result["message"]
    _, resources = resource_mod.save_result(session_id, raw_msg, result.get("artifacts"))
    clean_summary = await chat_mod._generate_clean_summary(raw_msg, model=model)
    resource_list = resource_mod.list_session_resources(session_id)
    logger.info(
        "[RESULT saved] session_id=%s artifacts=%d attachments=%d",
        session_id, len(resources.artifacts), len(resources.attachments),
    )
    return {
        **result,
        "message": clean_summary,
        "resources": resource_list,
    }


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------


async def run_skill(
    skill_name: str,
    topic: str,
    project_name: str,
) -> dict:
    logger.info("[SKILL run_skill start] skill=%s project=%s", skill_name, project_name)
    check_prompt_injection(topic)

    provisional_dir, provisional_id = _provision_session_dir(project_name)
    cwd = str(provisional_dir / "workspace")

    capture = csip._CsipCapture()
    options = csip._build_options(project_name, capture, cwd_override=cwd)
    resolved_model = getattr(options, "model", None)

    client, capture, resolved_model = await pool._get_pooled_client(project_name, resolved_model, options)
    logger.info("[SKILL run_skill query] skill=%s cwd=%s", skill_name, cwd)
    prompt = csip._build_skill_prompt(skill_name, topic, cwd)
    await client.query(prompt)
    result = await chat_mod._collect_response(client, capture)

    session_id = result.get("session_id")
    if not session_id:
        session_id = provisional_id
        logger.warning("[SKILL run_skill] no session_id from SDK, using provisional=%s", provisional_id)

    logger.info(
        "[SKILL run_skill end] skill=%s session_id=%s done=%s compliance=%s status=%s",
        skill_name, session_id, result.get("done"), result.get("protocol_compliance"),
        result.get("session_state", {}).get("status") if result.get("session_state") else None,
    )

    if session_id:
        now = datetime.now(timezone.utc)
        await session_mod.store_session_async(session_id, {
            "skill_name": skill_name,
            "project_name": project_name,
            "model": resolved_model,
            "created_at": now,
            "last_active_at": now,
            "status": "completed" if result.get("done") else "active",
            "session_state": result.get("session_state"),
            "workspace_dir": cwd,
        })
        logger.info("[SESSION stored] session_id=%s status=%s", session_id, "completed" if result.get("done") else "active")
        result = await _finalize_result(session_id, result, resolved_model)

    return result


async def chat(session_id: str, feedback: str) -> dict:
    logger.info("[SKILL chat start] session_id=%s feedback=%.30s...", session_id, feedback)
    check_prompt_injection(feedback)

    async with session_mod._sessions_lock:
        if session_id not in session_mod._sessions:
            logger.warning("[SKILL chat error] session_id=%s not_found", session_id)
            raise ValueError(f"Session not found: {session_id}")
        session = session_mod._sessions[session_id].copy()

    capture = csip._CsipCapture()
    cwd = _resolve_workspace_dir(session, session_id)
    options = csip._build_options(
        session.get("project_name"),
        capture,
        model=session.get("model"),
        resume=session_id,
        cwd_override=cwd,
    )

    result: Optional[dict] = None
    client, capture, _ = await pool._get_pooled_client(
        session.get("project_name"),
        session.get("model"),
        options,
    )
    logger.info("[SKILL chat query] session_id=%s", session_id)
    await client.query(feedback)
    result = await chat_mod._collect_response(client, capture)

    # Post-processing: save files + generate clean summary (no lock held)
    result = await _finalize_result(session_id, result, session.get("model"))

    # Atomic session metadata update (uses lock internally)
    await session_mod.update_session(session_id, {
        "last_active_at": datetime.now(timezone.utc),
        "session_state": result.get("session_state"),
        "status": "completed" if result.get("done") else "active",
        })

    # client is closed; log the final outcome
    logger.info(
        "[SKILL chat end] session_id=%s done=%s compliance=%s status=%s",
        session_id,
        result.get("done"),
        result.get("protocol_compliance"),
        result.get("session_state", {}).get("status") if result.get("session_state") else None,
    )
    return result
