"""Response collection, text chunking, and clean summary generation.

This module handles the per-turn response loop and post-processing:
- Text chunk assembly with deduplication
- CSIP state extraction
- LLM-based clean summary (optional)
"""

import logging
import os
from typing import Optional

import httpx
from claude_agent_sdk import (
    AssistantMessage,
    ClaudeSDKClient,
    ResultMessage,
    TextBlock,
    ToolUseBlock,
)

from . import csip
from security import sanitize_text

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Clean summary
# ---------------------------------------------------------------------------

_ANTHROPIC_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
_ANTHROPIC_BASE = os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com")
_ANTHROPIC_AUTH_TOKEN = os.environ.get("ANTHROPIC_AUTH_TOKEN", "")
_MINIMAX_BASE = os.environ.get("ANTHROPIC_BASE_URL", "https://api.minimaxi.com/anthropic/")
_SUMMARY_MODEL = os.environ.get("SUMMARY_MODEL", "claude-sonnet-4-6")
_SUMMARY_ENABLED = os.environ.get("SUMMARY_ENABLED", "true").lower() in ("true", "1", "yes")

_SUMMARY_PROMPT = """你是一个专业的研究报告编辑。请将以下原始输出精炼为一段面向终端用户的结论文本。

要求：
1. 提取并总结 3-5 个核心研究发现
2. 每条发现一句话，不超过 30 字
3. 如果原始输出中有置信度说明或风险提示，保留它们
4. 绝对不要出现任何文件路径、URL、或 resource:// 等运行时标识符
5. 绝对不要提及 session_id、result_id、resource_id
6. 用自然的中文段落呈现，不是要点列表

原始输出：
{raw_output}

请直接输出结论文本，不要解释，不要前缀，直接开始：
"""


async def _generate_clean_summary(raw_output: str, model: Optional[str] = None) -> str:
    """Generate a clean summary from raw skill output using a direct API call.

    Uses the same credentials as the main skill run (ANTHROPIC_API_KEY or
    ANTHROPIC_AUTH_TOKEN + ANTHROPIC_BASE_URL). Falls back to raw output on
    any error, so it never blocks the response.
    """
    if not _SUMMARY_ENABLED:
        return raw_output

    if _ANTHROPIC_KEY:
        auth_token = _ANTHROPIC_KEY
        base_url = _ANTHROPIC_BASE
        logger.info("[SUMMARY] Using ANTHROPIC_API_KEY with base=%s", base_url)
    elif _ANTHROPIC_AUTH_TOKEN:
        auth_token = _ANTHROPIC_AUTH_TOKEN
        base_url = _MINIMAX_BASE
        logger.info("[SUMMARY] Using ANTHROPIC_AUTH_TOKEN with base=%s", base_url)
    else:
        logger.warning("[SUMMARY] No API credentials found, returning raw output")
        return raw_output

    resolved_model = model or _SUMMARY_MODEL
    prompt = _SUMMARY_PROMPT.format(raw_output=raw_output[:8000])

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                f"{base_url.rstrip('/')}/v1/messages",
                headers={
                    "Authorization": f"Bearer {auth_token}",
                    "Content-Type": "application/json",
                    "anthropic-version": "2023-06-01",
                    "anthropic-dangerous-direct-password-access": "true",
                },
                json={
                    "model": resolved_model,
                    "max_tokens": 512,
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
            resp.raise_for_status()
            data = resp.json()
            content = data.get("content") or []
            summary = ""
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    summary = block.get("text", "").strip()
                    break
            if summary:
                summary = sanitize_text(summary)
                logger.info("[SUMMARY] Generated clean summary, len=%d", len(summary))
                return summary
    except Exception as exc:
        logger.warning("[SUMMARY] Failed: %s — returning raw output", exc)

    return raw_output


# ---------------------------------------------------------------------------
# Response collection
# ---------------------------------------------------------------------------

def _append_chunk(chunks: list[str], text: str) -> None:
    normalized = text.rstrip()
    if not normalized:
        return
    if chunks and chunks[-1] == normalized:
        return
    chunks.append(normalized)


async def _collect_response(client: ClaudeSDKClient, capture: csip._CsipCapture) -> dict:
    chunks: list[str] = []
    skill_loaded = False
    session_id: Optional[str] = None
    duration_ms: Optional[int] = None
    cost_usd: Optional[float] = None

    msg_count = 0
    text_chunk_count = 0
    tool_count = 0
    logger.info("[RESPONSE collect start] waiting for messages...")

    async for msg in client.receive_response():
        msg_count += 1
        if isinstance(msg, AssistantMessage):
            for block in msg.content:
                if isinstance(block, TextBlock):
                    text_chunk_count += 1
                    _append_chunk(chunks, block.text)
                elif isinstance(block, ToolUseBlock):
                    tool_count += 1
                    logger.info("[RESPONSE tool] name=%s input_keys=%s", block.name, list((block.input or {}).keys()))
                    if block.name == "Skill":
                        skill_loaded = True
        elif isinstance(msg, ResultMessage):
            result_text = msg.result or ""
            _append_chunk(chunks, result_text)
            session_id = msg.session_id
            duration_ms = msg.duration_ms
            cost_usd = msg.total_cost_usd
            logger.info(
                "[RESPONSE result] session_id=%s duration_ms=%s cost_usd=%s",
                session_id, duration_ms, cost_usd,
            )

    logger.info(
        "[RESPONSE collect end] msgs=%d text_chunks=%d tools=%d total_text_len=%d",
        msg_count, text_chunk_count, tool_count, len("\n".join(chunks)),
    )

    message = "\n".join(chunks).strip()
    message = sanitize_text(message)

    if capture.state is not None and capture.validation_error is None:
        session_state = capture.state
        protocol_compliance = "structured"
        logger.info(
            "[CSIP structured] status=%s stage_id=%s gate_id=%s",
            session_state.get("status"), session_state.get("stage_id"), session_state.get("gate_id"),
        )
    else:
        if capture.validation_error:
            logger.warning("CSIP validation failed: %s", capture.validation_error)
        session_state = csip._default_session_state()
        protocol_compliance = "unstructured"
        logger.info("[CSIP unstructured] no valid state captured")

    done = session_state["status"] == "completed"

    if session_id is None:
        logger.warning("[RESPONSE no_session_id] no ResultMessage received, session may be unresumable")

    return {
        "message": message,
        "session_id": session_id,
        "skill_loaded": skill_loaded,
        "done": done,
        "session_state": session_state,
        "artifacts": capture.artifacts,
        "protocol_compliance": protocol_compliance,
        "duration_ms": duration_ms,
        "cost_usd": cost_usd,
    }
