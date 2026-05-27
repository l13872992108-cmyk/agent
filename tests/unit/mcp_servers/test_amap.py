"""Unit tests for the Amap routing MCP server (``mcp_servers/amap.py``).

The live request path against ``restapi.amap.com`` is not exercised here; the
network boundary (``_fetch_route``) is monkeypatched with canned Amap-shaped
payloads so the provider-agnostic pipeline (sampling → banding → reachability
table) is tested deterministically. These assertions port the former bundled
``scripts/test_build_isochrones.py`` execute-mode test into the tool.

Also pins the registration contract (tool name / description / required params)
the same way ``test_online_search_schema.py`` does for online search.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest


@pytest.fixture
def amap_module(monkeypatch):
    """Import the module with a fake key so ``build_amap_server`` returns a
    server instance (the module disables itself when the env is unset)."""
    monkeypatch.setenv("AMAP_WEBSERVICE_KEY", "fake-key-not-used")
    import importlib
    import mcp_servers.amap as mod
    importlib.reload(mod)
    yield mod
    monkeypatch.delenv("AMAP_WEBSERVICE_KEY", raising=False)
    importlib.reload(mod)


async def _list_tools(server_instance: Any) -> list[dict[str, Any]]:
    from mcp.types import ListToolsRequest
    handler = server_instance.request_handlers[ListToolsRequest]
    result = await handler(ListToolsRequest(method="tools/list"))
    return result.model_dump().get("tools", [])


# --- registration contract -------------------------------------------------

def test_tool_registers_with_expected_name_and_description(amap_module):
    tools = asyncio.run(_list_tools(amap_module.build_amap_server()["instance"]))
    assert len(tools) == 1
    t = tools[0]
    assert t["name"] == "commute_reachability"
    desc = t["description"]
    assert "reachability" in desc.lower()
    # Batch directive — keep the "all anchors in one call" rule from gutting.
    assert "ONE origin per call" in desc
    # Cost anchor so the model can reason about wall-clock before fanning out.
    assert "10–60s" in desc


def test_input_schema_requires_only_origin_and_anchors(amap_module):
    """Tuning params (thresholds / modes / sampling) have server-side defaults
    and must stay optional, so the model isn't forced to send boilerplate."""
    tools = asyncio.run(_list_tools(amap_module.build_amap_server()["instance"]))
    schema = tools[0]["inputSchema"]
    assert schema["type"] == "object"
    assert schema["required"] == ["origin", "anchors"]
    assert set(schema["properties"]) == {
        "origin", "anchors", "thresholds_minutes",
        "travel_modes", "sample_bearing_step", "sample_distance_km",
    }


def test_build_server_returns_none_without_key(monkeypatch):
    monkeypatch.delenv("AMAP_WEBSERVICE_KEY", raising=False)
    import importlib
    import mcp_servers.amap as mod
    importlib.reload(mod)
    try:
        assert mod.build_amap_server() is None
    finally:
        importlib.reload(mod)


def test_tool_returns_error_payload_on_invalid_origin(amap_module):
    result = asyncio.run(amap_module.commute_reachability.handler({"anchors": []}))
    assert result.get("is_error") is True
    assert "origin" in result["content"][0]["text"]


# --- pure banding / geometry ------------------------------------------------

def test_band_minutes_bins_into_smallest_satisfied_threshold(amap_module):
    band = amap_module._band_minutes
    assert band(1320, [30, 45, 60]) == 30   # 22 min
    assert band(2580, [30, 45, 60]) == 45   # 43 min
    assert band(3120, [30, 45, 60]) == 60   # 52 min
    assert band(3700, [30, 45, 60]) is None  # 61.7 min — unreachable


def test_destination_point_projects_along_bearing(amap_module):
    # Due north (bearing 0) raises latitude, leaves longitude ~unchanged.
    p = amap_module._destination_point(116.0, 40.0, 10.0, 0.0)
    assert p["lat"] > 40.0
    assert abs(p["lng"] - 116.0) < 1e-3


# --- full pipeline with the network boundary mocked -------------------------

_ANCHORS = [
    {"name": "上地", "lng": 116.3201, "lat": 40.0418, "sector": "上地"},
    {"name": "中关村", "lng": 116.316, "lat": 39.9834, "sector": "中关村"},
]

# duration_seconds keyed by (is_transit, destination "lng,lat")
_DRIVING = {"116.3201,40.0418": 1320, "116.316,39.9834": 2580}
_TRANSIT = {"116.3201,40.0418": 1860, "116.316,39.9834": 3120}


def _make_fake_fetch():
    # v5 shape: duration lives under ``cost`` (only returned with
    # show_fields=cost), distance stays top-level. See _extract_route_metrics.
    async def fake(client, endpoint, origin, destination, extra=None):  # noqa: ANN001
        is_transit = "transit" in endpoint
        table = _TRANSIT if is_transit else _DRIVING
        duration = table.get(destination, 1000)  # samples → 1000s (~17 min)
        key = "transits" if is_transit else "paths"
        return {"route": {key: [{"cost": {"duration": str(duration)}, "distance": "9000"}]}}
    return fake


async def _fake_resolve_citycode(client, lng, lat):  # noqa: ANN001
    """Stub the regeo boundary so transit tests stay offline + deterministic."""
    return "010"


def test_compute_reachability_bands_anchors_per_mode(amap_module, monkeypatch):
    monkeypatch.setattr(amap_module, "_fetch_route", _make_fake_fetch())
    monkeypatch.setattr(amap_module, "_resolve_citycode", _fake_resolve_citycode)
    result = asyncio.run(
        amap_module._compute_reachability(
            origin={"name": "新都路地块", "lng": 116.3585, "lat": 40.0445},
            thresholds=[30, 45, 60],
            travel_modes=["driving", "transit"],
            anchors=_ANCHORS,
            bearing_step=90,
            distance_km=12.0,
        )
    )
    assert result["anchor_results"]["driving"]["上地"]["band_minutes"] == 30
    assert result["anchor_results"]["driving"]["中关村"]["band_minutes"] == 45
    assert result["anchor_results"]["transit"]["中关村"]["band_minutes"] == 60
    assert result["summary"]["driving"] == {"reachable_anchor_count": 2, "total_anchor_count": 2}
    assert result["errors"] == []


def test_compute_reachability_degrades_failed_lookup_to_error(amap_module, monkeypatch):
    import httpx

    async def flaky(client, endpoint, origin, destination, extra=None):  # noqa: ANN001
        if destination == "116.316,39.9834":  # 中关村 fails
            raise httpx.ConnectError("boom")
        return {"route": {"paths": [{"cost": {"duration": "1320"}, "distance": "9000"}]}}

    monkeypatch.setattr(amap_module, "_fetch_route", flaky)
    result = asyncio.run(
        amap_module._compute_reachability(
            origin={"lng": 116.3585, "lat": 40.0445},
            thresholds=[30, 45, 60],
            travel_modes=["driving"],
            anchors=_ANCHORS,
            bearing_step=120,
            distance_km=12.0,
        )
    )
    # 上地 still banded; 中关村 absent from results but recorded as an error.
    assert "上地" in result["anchor_results"]["driving"]
    assert "中关村" not in result["anchor_results"]["driving"]
    assert any(e.get("target") == "中关村" for e in result["errors"])


# --- v5 response-shape parsing (regression for the 2026-05-26 live bug) -----

def test_extract_route_metrics_reads_cost_duration(amap_module):
    """Amap v5 puts duration under ``cost`` (only with show_fields=cost), not
    top-level. Distance stays top-level."""
    ex = amap_module._extract_route_metrics
    driving = {"route": {"paths": [{"distance": "20345", "cost": {"duration": "2608"}}]}}
    assert ex("driving", driving) == (2608, 20345)
    transit = {"route": {"transits": [{"distance": "21960", "cost": {"duration": "3494"}}]}}
    assert ex("transit", transit) == (3494, 21960)


def test_extract_route_metrics_raises_without_cost_block(amap_module):
    """Pre-fix the code read top-level ``duration`` → KeyError on every v5
    route. A missing cost block must now raise ValueError (caught upstream and
    degraded to unreachable), proving the old top-level read is gone."""
    with pytest.raises(ValueError):
        amap_module._extract_route_metrics("driving", {"route": {"paths": [{"distance": "100"}]}})


def test_pipeline_sends_show_fields_and_transit_city(amap_module, monkeypatch):
    """Driving + transit both request show_fields=cost; transit also passes the
    resolved city1/city2 (driving must not)."""
    calls: list[tuple[str, dict]] = []

    async def capture(client, endpoint, origin, destination, extra=None):  # noqa: ANN001
        calls.append((endpoint, extra or {}))
        key = "transits" if "transit" in endpoint else "paths"
        return {"route": {key: [{"cost": {"duration": "1320"}, "distance": "9000"}]}}

    monkeypatch.setattr(amap_module, "_fetch_route", capture)
    monkeypatch.setattr(amap_module, "_resolve_citycode", _fake_resolve_citycode)
    asyncio.run(amap_module._compute_reachability(
        origin={"lng": 116.0, "lat": 40.0}, thresholds=[30],
        travel_modes=["driving", "transit"], anchors=[{"name": "a", "lng": 116.1, "lat": 40.1}],
        bearing_step=180, distance_km=5.0,
    ))
    driving = [e for ep, e in calls if "transit" not in ep]
    transit = [e for ep, e in calls if "transit" in ep]
    assert driving and transit
    assert all(e.get("show_fields") == "cost" for e in driving + transit)
    assert all("city1" not in e and "city2" not in e for e in driving)
    assert all(e.get("city1") == "010" and e.get("city2") == "010" for e in transit)


def test_transit_degrades_when_city_resolution_fails(amap_module, monkeypatch):
    """If regeo fails, transit is recorded as unavailable (one error, zero
    targets) but driving still runs."""
    async def boom(client, lng, lat):  # noqa: ANN001
        raise ValueError("regeo down")

    async def ok_route(client, endpoint, origin, destination, extra=None):  # noqa: ANN001
        return {"route": {"paths": [{"cost": {"duration": "1320"}, "distance": "9000"}]}}

    monkeypatch.setattr(amap_module, "_resolve_citycode", boom)
    monkeypatch.setattr(amap_module, "_fetch_route", ok_route)
    res = asyncio.run(amap_module._compute_reachability(
        origin={"lng": 116.0, "lat": 40.0}, thresholds=[30],
        travel_modes=["driving", "transit"], anchors=[{"name": "a", "lng": 116.1, "lat": 40.1}],
        bearing_step=180, distance_km=5.0,
    ))
    assert res["anchor_results"]["driving"]["a"]["reachable"] is True
    assert res["summary"]["transit"]["total_anchor_count"] == 0
    assert any(e.get("mode") == "transit" and "city resolution" in e.get("error", "")
               for e in res["errors"])


def test_tool_handler_returns_json_text(amap_module, monkeypatch):
    monkeypatch.setattr(amap_module, "_fetch_route", _make_fake_fetch())
    result = asyncio.run(
        amap_module.commute_reachability.handler(
            {
                "origin": {"lng": 116.3585, "lat": 40.0445},
                "anchors": _ANCHORS,
                "travel_modes": ["driving"],
                "sample_bearing_step": 120,
            }
        )
    )
    assert "is_error" not in result
    payload = json.loads(result["content"][0]["text"])
    assert payload["summary"]["driving"]["total_anchor_count"] == 2
