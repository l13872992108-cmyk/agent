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

import httpx

from config import get_project_root
from config import get_request_timeout
from config import get_anthropic_auth_token
from config import get_anthropic_base_url
from config import get_summary_model
from security import check_prompt_injection

from . import chat as chat_mod
from . import csip
from . import resource as resource_mod
from . import session as session_mod
from .resource import _get_dirs
from claude_agent_sdk import ClaudeSDKClient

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


async def _finalize_result(
    cwd: str,
    session_id: str,
    result: dict,
    model: Optional[str],
) -> dict:
    """Run post-processing for done=true: save files, generate clean summary, build resources.

    All three steps are I/O-bound and must run outside any lock.
    Returns the modified result dict with clean message, resources fields.
    """
    if not (result.get("done") and result.get("message")):
        return result

    raw_msg = result["message"]
    _, resources = resource_mod.save_result(session_id, raw_msg, result.get("artifacts"), workspace_dir=cwd)
    clean_summary = await chat_mod._generate_clean_summary(raw_msg, model=model)
    resource_list = resource_mod.list_session_resources(session_id)
    logger.info(
        "[RESULT saved] session_id=%s artifacts=%d attachments=%d",
        session_id, len(resources.artifacts), len(resources.attachments),
    )

    # Post-save verification: probe LLM for artifact self-report, compare with registry
    verification_warn = await _verify_artifacts(session_id, resource_list, cwd)
    if verification_warn:
        logger.warning("[VERIFY] session_id=%s mismatch: %s", session_id, verification_warn)

    return {
        **result,
        "message": clean_summary,
        "resources": resource_list,
    }


async def _verify_artifacts(
    session_id: str,
    resource_list: list[dict],
    workspace_dir: str,
) -> Optional[str]:
    """Probe LLM for artifact self-report and compare with registered resources.

    Runs only after save_result() completed. Issues a lightweight structured query
    to the model asking what files were produced, then diffs against registry.
    Returns a warning string if mismatches found, None if everything matches.
    """
    from config import get_anthropic_auth_token, get_anthropic_base_url, get_summary_model

    auth_token = get_anthropic_auth_token()
    base_url = get_anthropic_base_url() or "https://api.minimaxi.com/anthropic"
    model = get_summary_model() or "claude-sonnet-4-6"
    if not auth_token:
        return None

    VERIFY_PROMPT = f"""You are executing the post-verification step for session {session_id}.

The skill has completed. Inspect the workspace at:
{workspace_dir}/

List all files produced by the skill (HTML reports, markdown reports, data files, etc).
For each file, respond with exactly one line in this format:
FILE: path=<absolute_path> format=<html|markdown|csv|json|other> description=<one-line description>

If no files were produced, respond with exactly:
NO_RESULT: reason=<brief explanation>

Be precise. Use absolute paths, not relative."""

    try:
        async with httpx.AsyncClient(timeout=60.0) as http_client:
            resp = await http_client.post(
                f"{base_url.rstrip('/')}/v1/messages",
                headers={
                    "Authorization": f"Bearer {auth_token}",
                    "Content-Type": "application/json",
                    "anthropic-version": "2023-06-01",
                    "anthropic-dangerous-direct-password-access": "true",
                },
                json={
                    "model": model,
                    "max_tokens": 512,
                    "messages": [{"role": "user", "content": VERIFY_PROMPT}],
                },
            )
            resp.raise_for_status()
            data = resp.json()
            content = data.get("content", [])
            raw = ""
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    raw = block.get("text", "")
                    break

        # parse lines like FILE: path=... format=... description=...
        reported: list[dict] = []
        for line in raw.splitlines():
            line = line.strip()
            if line.startswith("FILE:"):
                entry = {"format": "other", "path": "", "description": ""}
                for part in line[5:].split():
                    if part.startswith("path="):
                        entry["path"] = part[5:]
                    elif part.startswith("format="):
                        entry["format"] = part[7:]
                    elif part.startswith("description="):
                        entry["description"] = part[13:]
                if entry["path"]:
                    reported.append(entry)
            elif line.startswith("NO_RESULT:"):
                pass  # no artifact produced

        # diff against registry
        registry_paths = {r["filename"] for r in resource_list}
        reported_paths = {Path(p["path"]).name for p in reported if p.get("path")}

        missing = reported_paths - registry_paths
        extra = registry_paths - reported_paths

        if missing or extra:
            parts = []
            if missing:
                parts.append(f"LLM reported {missing} but not found in registry")
            if extra:
                parts.append(f"Registry has {extra} but LLM did not report them")
            return "; ".join(parts)
        return None
    except Exception as e:
        logger.warning("[VERIFY] session_id=%s error: %s", session_id, e)
        return None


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

    client = ClaudeSDKClient(options=options)
    await client.connect()
    logger.info("[RUN-PHASE connected] skill=%s cwd=%s", skill_name, cwd)
    prompt = csip._build_skill_prompt(skill_name, topic, cwd)
    try:
        await client.query(prompt)
        logger.info("[RUN-PHASE queried] skill=%s prompt_len=%d", skill_name, len(prompt))
        result = await chat_mod._collect_response(
            client,
            capture,
            timeout=get_request_timeout(project_name),
            project_name=project_name,
        )
        logger.info("[RUN-PHASE collected] skill=%s session_id=%s done=%s",
                    skill_name, result.get("session_id"), result.get("done"))
    finally:
        await client.disconnect()
        logger.info("[RUN-PHASE disconnected] skill=%s", skill_name)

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
        result = await _finalize_result(cwd, session_id, result, resolved_model)

    return result


async def chat(session_id: str, feedback: str) -> dict:
    logger.info("[SKILL chat start] session_id=%s feedback=%.30s...", session_id, feedback)
    check_prompt_injection(feedback)

    # DEBUG: log incoming session_state from session store
    async with session_mod._sessions_lock:
        if session_id not in session_mod._sessions:
            logger.warning("[SKILL chat error] session_id=%s not_found", session_id)
            raise ValueError(f"Session not found: {session_id}")
        session = session_mod._sessions[session_id].copy()
        logger.info("[DEBUG] chat session_state from store: status=%s stage_id=%s gate_id=%s",
            session.get("session_state", {}).get("status") if session.get("session_state") else None,
            session.get("session_state", {}).get("stage_id") if session.get("session_state") else None,
            session.get("session_state", {}).get("gate_id") if session.get("session_state") else None,
        )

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
    # Always create fresh client for chat (session resumption is handled via
    # --resume CLI flag on each new subprocess, not via pooled client reuse)
    client = ClaudeSDKClient(options=options)
    await client.connect()
    logger.info("[RUN-PHASE chat-connected] session_id=%s", session_id)
    try:
        await client.query(feedback)
        logger.info("[RUN-PHASE chat-queried] session_id=%s feedback_len=%d", session_id, len(feedback))
        result = await chat_mod._collect_response(
            client,
            capture,
            timeout=get_request_timeout(session.get("project_name")),
            project_name=session.get("project_name"),
        )
        logger.info("[RUN-PHASE chat-collected] session_id=%s done=%s", session_id, result.get("done"))
    finally:
        await client.disconnect()
        logger.info("[RUN-PHASE chat-disconnected] session_id=%s", session_id)

    # Post-processing: save files + generate clean summary (no lock held)
    result = await _finalize_result(cwd, session_id, result, session.get("model"))

    # DEBUG: log result session_state before return
    logger.info("[DEBUG] chat result session_state: status=%s stage_id=%s gate_id=%s done=%s",
        result.get("session_state", {}).get("status") if result.get("session_state") else None,
        result.get("session_state", {}).get("stage_id") if result.get("session_state") else None,
        result.get("session_state", {}).get("gate_id") if result.get("session_state") else None,
        result.get("done"),
    )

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
