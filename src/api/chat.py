"""Response collection, text chunking, and clean summary generation.

This module handles the per-turn response loop and post-processing:
- Text chunk assembly with deduplication
- CSIP state extraction
- LLM-based clean summary (optional)
"""

import asyncio
import logging
import os
import re
from dataclasses import dataclass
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
# CSIP [STATE: ...] marker parser
# ---------------------------------------------------------------------------

STATE_MARKER_RE = re.compile(
    r'\[STATE:\s*stage=(\S+)\s+status=(\S+)\s+user_action=(\S+)(?:\s+gate=(\S+))?\]'
)

def parse_state_marker(output: str) -> dict | None:
    """Parse [STATE: ...] marker from Claude output. Returns dict or None."""
    match = STATE_MARKER_RE.search(output)
    if not match:
        return None
    return {
        "stage_id": match.group(1),
        "status": match.group(2),
        "user_action": match.group(3),
        "gate_id": match.group(4),
    }

def strip_marker(output: str) -> str:
    """Remove [STATE: ...] marker from output text."""
    return STATE_MARKER_RE.sub("", output).strip()

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

TIMEOUT_MESSAGE = "请求超时，LLM 响应未完成。"


@dataclass
class SummaryConfig:
    """Configuration for clean summary generation.

    Attributes:
        api_key: Anthropic API key (overrides ANTHROPIC_API_KEY env var)
        auth_token: Alternative auth token (ANTHROPIC_AUTH_TOKEN env var fallback)
        base_url: API base URL (defaults to api.anthropic.com or minimaxi.com)
        model: Model for summary generation (defaults to SUMMARY_MODEL env var)
        timeout: HTTP request timeout in seconds (default 30)
        max_tokens: Max tokens for summary (default 512)
    """
    api_key: str = ""
    auth_token: str = ""
    base_url: str = ""
    model: str = ""
    timeout: float = 30.0
    max_tokens: int = 512

    @classmethod
    def from_env(cls) -> "SummaryConfig":
        """Construct config from environment variables."""
        api_key = os.environ.get("ANTHROPIC_API_KEY", "")
        auth_token = os.environ.get("ANTHROPIC_AUTH_TOKEN", "")
        base_url = os.environ.get("ANTHROPIC_BASE_URL", "")
        model = os.environ.get("SUMMARY_MODEL", "claude-sonnet-4-6")
        enabled = os.environ.get("SUMMARY_ENABLED", "true").lower() in ("true", "1", "yes")
        timeout = float(os.environ.get("SUMMARY_TIMEOUT", "30"))
        max_tokens = int(os.environ.get("SUMMARY_MAX_TOKENS", "512"))
        if not enabled:
            timeout = -1  # signals disabled
        return cls(
            api_key=api_key,
            auth_token=auth_token,
            base_url=base_url,
            model=model,
            timeout=timeout,
            max_tokens=max_tokens,
        )


_ANTHROPIC_BASE = os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com")
_MINIMAX_BASE = os.environ.get("ANTHROPIC_BASE_URL", "https://api.minimaxi.com/anthropic/")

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


async def _generate_clean_summary(raw_output: str, model: Optional[str] = None, config: Optional[SummaryConfig] = None) -> str:
    """Generate a clean summary from raw skill output using a direct API call.

    Args:
        raw_output: The raw skill output text
        model: Override model (optional)
        config: SummaryConfig instance. If None, loads from environment via SummaryConfig.from_env().

    Falls back to raw output on any error, so it never blocks the response.
    """
    if config is None:
        config = SummaryConfig.from_env()

    # Disabled via env
    if config.timeout < 0:
        return raw_output

    if config.api_key:
        auth_token = config.api_key
        base_url = config.base_url or _ANTHROPIC_BASE
        logger.info("[SUMMARY] Using ANTHROPIC_API_KEY with base=%s", base_url)
    elif config.auth_token:
        auth_token = config.auth_token
        base_url = config.base_url or _MINIMAX_BASE
        logger.info("[SUMMARY] Using ANTHROPIC_AUTH_TOKEN with base=%s", base_url)
    else:
        logger.warning("[SUMMARY] No API credentials found, returning raw output")
        return raw_output

    resolved_model = model or config.model or "claude-sonnet-4-6"
    prompt = _SUMMARY_PROMPT.format(raw_output=raw_output[:8000])

    try:
        async with httpx.AsyncClient(timeout=config.timeout) as client:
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
                    "max_tokens": config.max_tokens,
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


async def _collect_response(
    client: ClaudeSDKClient,
    capture: csip._CsipCapture,
    timeout: Optional[int] = None,
    project_name: Optional[str] = None,
) -> dict:
    """Collect streaming response from SDK client with optional timeout.

    Args:
        client: connected ClaudeSDKClient
        capture: _CsipCapture instance for CSIP state
        timeout: seconds to wait before raising TimeoutError.
        project_name: optional project name for project-specific default timeout lookup.
    """
    from config import get_request_timeout

    chunks: list[str] = []
    skill_loaded = False
    session_id: Optional[str] = None
    duration_ms: Optional[int] = None
    cost_usd: Optional[float] = None

    msg_count = 0
    text_chunk_count = 0
    tool_count = 0
    logger.info("[RESPONSE collect start] waiting for messages...")

    async def _consume_stream():
        nonlocal msg_count, text_chunk_count, tool_count, session_id, duration_ms, cost_usd, skill_loaded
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

    effective_timeout = timeout if timeout is not None else get_request_timeout(project_name)
    try:
        await asyncio.wait_for(_consume_stream(), timeout=effective_timeout)
    except asyncio.TimeoutError:
        logger.error("[RESPONSE timeout] exceeded %ds — raising TimeoutError", effective_timeout)
        raise

    logger.info(
        "[RESPONSE collect end] msgs=%d text_chunks=%d tools=%d total_text_len=%d",
        msg_count, text_chunk_count, tool_count, len("\n".join(chunks)),
    )

    message = "\n".join(chunks).strip()
    message = sanitize_text(message)

    # Option B: parse [STATE: ...] marker first (takes precedence over MCP capture)
    marker_state = parse_state_marker(message)
    if marker_state:
        message = strip_marker(message)
        session_state = {
            "stage_id": marker_state["stage_id"],
            "stage_label": None,
            "gate_id": marker_state["gate_id"],
            "gate_label": None,
            "status": marker_state["status"],
            "user_action_required": marker_state["user_action"],
            "blocking_reason": None,
            "summary": None,
            "is_final": marker_state["status"] == "completed",
        }
        protocol_compliance = "structured"
        logger.info(
            "[CSIP Option B marker] status=%s stage_id=%s gate_id=%s",
            session_state.get("status"), session_state.get("stage_id"), session_state.get("gate_id"),
        )
    elif capture.state is not None and capture.validation_error is None:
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
        logger.info("[CSIP unstructured] no marker, no capture")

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
