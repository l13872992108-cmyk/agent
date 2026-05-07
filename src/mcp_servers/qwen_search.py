"""In-process MCP server proxy for Aliyun Bailian (DashScope) web search.

Uses the Responses API with built-in ``web_search`` tool (qwen3.6-plus).
This is more reliable than ``enable_search`` in chat completions because
``tools: [{"type": "web_search"}]`` forces the model to search explicitly.

Environment:
    DASHSCOPE_API_KEY — required. Bailian general API key (sk-xxx format).
    QWEN_SEARCH_DEBUG — set to ``1`` or ``true`` to enable request/response logging.
"""

import json
import logging
import os
import re
import time
from html import unescape
from typing import Any
from urllib.parse import quote
from xml.etree import ElementTree

import httpx

from claude_agent_sdk import create_sdk_mcp_server, tool

logger = logging.getLogger(__name__)

_DASHSCOPE_API_KEY = os.environ.get("DASHSCOPE_API_KEY", "")
_DASHSCOPE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/responses"
_BING_SEARCH_RSS_URL = "https://www.bing.com/search?format=rss&q={query}"
_DEBUG = os.environ.get("QWEN_SEARCH_DEBUG", "").lower() in ("1", "true", "yes")
_TOOL_NAME = "web_search"
_TOOL_DESCRIPTION = (
    "Search the web for current information using Aliyun Bailian (Qwen). "
    "Best for Chinese internet content, recent news, and technical docs."
)
_TOOL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "Search query in natural language. Be specific.",
        },
    },
    "required": ["query"],
}


def _extract_search_result(data: dict[str, Any]) -> str:
    """Parse Responses API output into a single text result.

    Extracts:
    - web_search_call sources (URLs searched)
    - final message text
    """
    output = data.get("output", [])
    if not output:
        return "Error: No output from search service."

    parts: list[str] = []
    sources: list[str] = []
    answer = ""

    for item in output:
        item_type = item.get("type")
        if item_type == "web_search_call" and item.get("status") == "completed":
            action = item.get("action", {})
            query = action.get("query", "")
            for src in action.get("sources", []):
                url = src.get("url", "")
                if url:
                    sources.append(url)
            if _DEBUG and sources:
                logger.debug(
                    "[qwen-search] SEARCH | query=%r | sources=%d",
                    query,
                    len(sources),
                )
        elif item_type == "message":
            for block in item.get("content", []):
                if block.get("type") == "output_text":
                    answer = block.get("text", "")

    if answer:
        parts.append(answer)
    else:
        parts.append("No search results found.")

    if sources:
        parts.append("\n\n--- Sources ---")
        for i, url in enumerate(sources, 1):
            parts.append(f"{i}. {url}")

    return "\n".join(parts)


def _strip_html(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text)
    text = unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _extract_bing_results(html_text: str, limit: int = 5) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    pattern = re.compile(
        r'<li class="b_algo".*?<h2[^>]*>\s*<a[^>]*href="(?P<url>[^"]+)"[^>]*>(?P<title>.*?)</a>\s*</h2>(?P<body>.*?)</li>',
        re.DOTALL,
    )
    for match in pattern.finditer(html_text):
        title = _strip_html(match.group("title"))
        url = unescape(match.group("url"))
        body = match.group("body")
        snippet_match = re.search(r"<p[^>]*>(?P<snippet>.*?)</p>", body, re.DOTALL)
        snippet = _strip_html(snippet_match.group("snippet")) if snippet_match else ""
        if not title or not url:
            continue
        results.append({"title": title, "url": url, "snippet": snippet})
        if len(results) >= limit:
            break
    return results


async def _fallback_html_search(query: str) -> str:
    url = _BING_SEARCH_RSS_URL.format(query=quote(query))
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"
        )
    }
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        resp = await client.get(url, headers=headers)
        resp.raise_for_status()
        root = ElementTree.fromstring(resp.text)

    results: list[dict[str, str]] = []
    for item in root.findall("./channel/item")[:5]:
        title = (item.findtext("title") or "").strip()
        result_url = (item.findtext("link") or "").strip()
        snippet = (item.findtext("description") or "").strip()
        if not title or not result_url:
            continue
        results.append({"title": title, "url": result_url, "snippet": snippet})

    if not results:
        return "Error: search fallback returned no parseable results."

    lines = ["Fallback web search results:"]
    for i, item in enumerate(results, 1):
        lines.append(f"{i}. {item['title']}")
        lines.append(f"   URL: {item['url']}")
        if item["snippet"]:
            lines.append(f"   Snippet: {item['snippet']}")
    return "\n".join(lines)


async def _call_qwen_search(query: str) -> str:
    """Call DashScope Responses API with web_search tool."""
    if not _DASHSCOPE_API_KEY:
        return "Error: DASHSCOPE_API_KEY not configured."

    payload = {
        "model": "qwen3.6-plus",
        "input": query,
        "tools": [{"type": "web_search"}],
    }

    if _DEBUG:
        logger.debug(
            "[qwen-search] REQUEST | url=%s | model=%s | query=%r",
            _DASHSCOPE_URL,
            payload["model"],
            query,
        )
        logger.debug(
            "[qwen-search] REQUEST BODY | %s",
            json.dumps(payload, ensure_ascii=False, indent=2),
        )

    start = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                _DASHSCOPE_URL,
                headers={
                    "Authorization": f"Bearer {_DASHSCOPE_API_KEY}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:
        logger.warning("[qwen-search] primary provider failed, falling back to Bing HTML search: %s", exc)
        return await _fallback_html_search(query)

    elapsed_ms = (time.monotonic() - start) * 1000

    if _DEBUG:
        logger.debug(
            "[qwen-search] RESPONSE | status=%s | elapsed_ms=%.1f",
            resp.status_code,
            elapsed_ms,
        )
        usage = data.get("usage", {})
        model = data.get("model", "?")
        output_len = len(data.get("output", []))
        logger.debug(
            "[qwen-search] RESPONSE META | model=%s | output_items=%d",
            model,
            output_len,
        )
        if usage:
            logger.debug(
                "[qwen-search] RESPONSE USAGE | input=%s | output=%s | total=%s",
                usage.get("input_tokens", "?"),
                usage.get("output_tokens", "?"),
                usage.get("total_tokens", "?"),
            )
            x_tools = usage.get("x_tools", {})
            if x_tools:
                logger.debug(
                    "[qwen-search] RESPONSE TOOL USAGE | %s",
                    json.dumps(x_tools, ensure_ascii=False),
                )
        # Log output item types
        for item in data.get("output", []):
            item_type = item.get("type", "?")
            if item_type == "web_search_call":
                action = item.get("action", {})
                q = action.get("query", "?")
                src_count = len(action.get("sources", []))
                logger.debug(
                    "[qwen-search] OUTPUT web_search_call | query=%r | sources=%d",
                    q,
                    src_count,
                )
            elif item_type == "message":
                text_len = sum(
                    len(b.get("text", ""))
                    for b in item.get("content", [])
                    if b.get("type") == "output_text"
                )
                logger.debug(
                    "[qwen-search] OUTPUT message | text_len=%d",
                    text_len,
                )
            else:
                logger.debug("[qwen-search] OUTPUT %s", item_type)
        # Full raw response (truncated)
        raw = json.dumps(data, ensure_ascii=False)
        if len(raw) > 4000:
            raw = raw[:4000] + " ... [truncated]"
        logger.debug("[qwen-search] RESPONSE RAW | %s", raw)

    return _extract_search_result(data)


@tool(_TOOL_NAME, _TOOL_DESCRIPTION, _TOOL_SCHEMA)
async def web_search(args: dict[str, Any]) -> dict[str, Any]:
    """Execute web search via DashScope Responses API."""
    query = args.get("query", "")
    if not query:
        return {
            "content": [{"type": "text", "text": "Error: query is required."}],
            "is_error": True,
        }

    if _DEBUG:
        logger.debug("[qwen-search] TOOL CALL | query=%r", query)

    result = await _call_qwen_search(query)

    if _DEBUG:
        logger.debug(
            "[qwen-search] TOOL RESULT | length=%d | preview=%r",
            len(result),
            result[:200],
        )

    return {"content": [{"type": "text", "text": result}]}


def build_qwen_search_server() -> Any:
    """Create the SDK MCP server instance.

    Returns None when DASHSCOPE_API_KEY is not set.
    """
    if not _DASHSCOPE_API_KEY:
        return None
    return create_sdk_mcp_server(name="qwen_search", tools=[web_search])
