"""Clean summary generation — final post-processing on done=true.

Always returns a usable string: when no LLM credentials are configured or the
remote call fails, falls back to the (already-sanitized) raw output instead of
blocking the response.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from typing import Optional

import httpx

from security import sanitize_text, scan_output_patterns

from _logging import get_logger, timed
from _request_usage import record_summary

from ._usage import estimate_cost_usd, total_tokens

logger = get_logger(__name__)


_ANTHROPIC_DEFAULT_BASE = "https://api.anthropic.com"
_MINIMAX_DEFAULT_BASE = "https://api.minimaxi.com/anthropic/"

_SUMMARY_PROMPT = """你是一个专业的研究报告编辑。请将以下原始输出精炼为一段面向终端用户的结论文本。

要求：
1. 提取并总结 3-5 个核心研究发现
2. 每条发现一句话，不超过 30 字
3. 保留原始输出中的置信度说明或风险提示
4. 绝对禁止出现文件路径、URL、resource:// 等运行时标识符
5. 绝对禁止提及 session_id、result_id、resource_id
6. 用自然中文段落呈现，不用要点列表

原始输出：
{raw_output}

请直接输出结论文本，不要解释，不要前缀，直接开始：
"""

_RAW_OUTPUT_BUDGET_CHARS = 8000


@dataclass
class SummaryConfig:
    """Resolved configuration for the post-run summary call."""

    api_key: str = ""
    auth_token: str = ""
    base_url: str = ""
    model: str = ""
    timeout: float = 30.0
    max_tokens: int = 512

    @classmethod
    def from_env(cls) -> "SummaryConfig":
        enabled = os.environ.get("SUMMARY_ENABLED", "true").lower() in ("true", "1", "yes")
        return cls(
            api_key=os.environ.get("ANTHROPIC_API_KEY", ""),
            auth_token=os.environ.get("ANTHROPIC_AUTH_TOKEN", ""),
            base_url=os.environ.get("ANTHROPIC_BASE_URL", ""),
            model=os.environ.get("SUMMARY_MODEL", "claude-sonnet-4-6"),
            timeout=-1 if not enabled else float(os.environ.get("SUMMARY_TIMEOUT", "30")),
            max_tokens=int(os.environ.get("SUMMARY_MAX_TOKENS", "512")),
        )


def _resolve_credentials(config: SummaryConfig) -> Optional[tuple[str, str]]:
    """Return (token, base_url) if a credential is configured, else None."""
    if config.api_key:
        return config.api_key, config.base_url or _ANTHROPIC_DEFAULT_BASE
    if config.auth_token:
        return config.auth_token, config.base_url or _MINIMAX_DEFAULT_BASE
    return None


@timed("generate_clean_summary")
async def generate_clean_summary(
    raw_output: str,
    *,
    model: Optional[str] = None,
    config: Optional[SummaryConfig] = None,
) -> str:
    """Summarize ``raw_output`` via the LLM; fall back to raw on any failure."""
    config = config or SummaryConfig.from_env()

    if config.timeout < 0:
        return raw_output  # explicitly disabled

    creds = _resolve_credentials(config)
    if creds is None:
        logger.warning("[SUMMARY] no API credential — returning raw output")
        return raw_output
    token, base_url = creds

    resolved_model = model or config.model or "claude-sonnet-4-6"
    prompt = _SUMMARY_PROMPT.format(raw_output=raw_output[:_RAW_OUTPUT_BUDGET_CHARS])

    start = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=config.timeout) as http:
            resp = await http.post(
                f"{base_url.rstrip('/')}/v1/messages",
                headers={
                    "Authorization": f"Bearer {token}",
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
            payload = resp.json()
            elapsed_ms = (time.monotonic() - start) * 1000
            # Summary call bypasses the SDK so it never appears in ``[turn-usage]``;
            # log it here so token accounting covers every billable round-trip
            # against the LLM provider. The Anthropic v1/messages response carries
            # the same ``usage`` shape used by ``[turn-usage]``; no upstream
            # ``cost_usd`` field exists on this endpoint, so we emit only the
            # locally-priced estimate.
            usage = payload.get("usage") or {}
            if usage:
                total = total_tokens(usage)
                logger.info(
                    "[summary-usage] model=%s total=%d input=%s output=%s cache_create=%s cache_read=%s est_cost_usd=%.6f elapsed_ms=%.1f raw=%s",
                    payload.get("model", resolved_model),
                    total,
                    usage.get("input_tokens"),
                    usage.get("output_tokens"),
                    usage.get("cache_creation_input_tokens"),
                    usage.get("cache_read_input_tokens"),
                    estimate_cost_usd(usage),
                    elapsed_ms,
                    json.dumps(usage, ensure_ascii=False, default=str),
                )
                record_summary(total)
            for block in payload.get("content") or []:
                if isinstance(block, dict) and block.get("type") == "text":
                    summary = (block.get("text") or "").strip()
                    if summary:
                        sanitized = sanitize_text(summary)
                        # Exit-side audit scan — see security.sanitize.
                        scan_output_patterns(sanitized, source="summary")
                        return sanitized
    except Exception as exc:
        logger.warning("[SUMMARY] failed: %s — returning raw output", exc)

    return raw_output
