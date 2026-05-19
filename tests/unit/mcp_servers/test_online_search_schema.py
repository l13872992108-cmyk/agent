"""Schema-registration unit test for the platform online-search MCP tool.

The integration test in ``tests/integration/test_online_search_e2e.py`` covers
the live request path against DashScope; this file pins the *registration
contract* — the JSON Schema the SDK builds from ``@tool`` and presents to
Claude — so a refactor that moves the tool description or parameter signature
to a different SDK pattern can't silently change what Claude sees.

The schema must match what we documented as the API contract for skill
authors in ``docs/03.skill-execution-protocol.md`` §7.1.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest


@pytest.fixture
def online_search_module(monkeypatch):
    """Import the module with a fake API key so ``build_online_search_server``
    actually returns a server instance (the real module disables itself when
    the env is unset)."""
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test-fake-key-not-used")
    import importlib
    import mcp_servers.online_search as mod
    importlib.reload(mod)
    yield mod
    # Reset the module-level state so other tests don't see the fake key.
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    importlib.reload(mod)


async def _list_tools(server_instance: Any) -> list[dict[str, Any]]:
    """Drive the MCP server's tools/list handler the same way the runtime does.

    Returns the ``tools`` array out of ``ServerResult`` — the wrapper that
    the lowlevel ``mcp.server.Server`` returns from a registered handler.
    Going through ``model_dump`` rather than attribute access because
    ``ServerResult`` is a ``RootModel``-style wrapper without direct
    ``.tools`` access.
    """
    from mcp.types import ListToolsRequest
    handler = server_instance.request_handlers[ListToolsRequest]
    result = await handler(ListToolsRequest(method="tools/list"))
    return result.model_dump().get("tools", [])


def test_search_tool_registers_with_expected_name_and_description(online_search_module):
    """Pin the tool name and description — these are what Claude reads when
    deciding *whether* to call the tool. A regression here can silently
    redirect web-search traffic to native WebSearch (lower-quality for
    Chinese content per the description's promise) or strip the dispatch
    rules that keep multi-query workloads from running wave-by-wave."""
    tools = asyncio.run(_list_tools(online_search_module.build_online_search_server()["instance"]))
    assert len(tools) == 1
    t = tools[0]
    assert t["name"] == "search"
    desc = t["description"]
    # Positioning claims — guard against future "one-liner" gutting.
    assert "Chinese-internet" in desc
    # Cost anchor — without this the model can't reason about wall-clock cost
    # of issuing N searches and won't bother batching.
    assert "40–90 seconds" in desc
    # Batch rule — the key behavioural directive at this tool's callsite,
    # complementing the system-prompt-level _TOOL_DISPATCH_POLICY.
    assert "same assistant message" in desc.lower() or "SAME assistant message" in desc


def test_search_tool_input_schema_matches_contract(online_search_module):
    """Pin the JSON Schema the @tool decorator builds from
    ``Annotated[str, "..."]``. Skill authors and the platform API contract
    documented in ``docs/03.skill-execution-protocol.md`` depend on:

    - One required ``query`` parameter
    - String type
    - The exact human-readable description that nudges the model toward
      well-formed natural-language queries (vendor-neutral phrasing —
      switching upstream provider must not require a query-format change)
    """
    tools = asyncio.run(_list_tools(online_search_module.build_online_search_server()["instance"]))
    schema = tools[0]["inputSchema"]
    assert schema["type"] == "object"
    assert schema["required"] == ["query"]
    assert schema["properties"]["query"]["type"] == "string"
    assert "natural language" in schema["properties"]["query"]["description"]
    assert "Be specific" in schema["properties"]["query"]["description"]


def test_search_returns_error_payload_on_missing_query(online_search_module):
    """When Claude calls the tool without ``query`` (or with empty string),
    return a clean error payload instead of crashing the in-process MCP
    server. Pin the error shape because skills may surface it to the user."""
    tool_obj = online_search_module.search
    result = asyncio.run(tool_obj.handler({}))
    assert result.get("is_error") is True
    text = result["content"][0]["text"]
    assert "query is required" in text


def test_build_online_search_server_returns_none_without_key(monkeypatch):
    """The platform's offline mode (no DASHSCOPE_API_KEY) is the test
    fixture default; ensure the server factory returns ``None`` so
    ``config.build_agent_options()`` falls back to native WebSearch."""
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    import importlib
    import mcp_servers.online_search as mod
    importlib.reload(mod)
    try:
        assert mod.build_online_search_server() is None
    finally:
        importlib.reload(mod)
