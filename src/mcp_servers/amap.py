"""Amap (高德) routing MCP server — commute-circle reachability.

Lift-and-shift of the former ``single-site-positioning-workflow`` bundled
script ``scripts/build_isochrones.py`` into a platform-provided MCP tool.
The narrow boundary-crossing piece (route-duration lookups against the Amap
Web Service) now runs *inside the platform process* instead of a sandboxed
Bash script, so:

- the API key (``AMAP_WEBSERVICE_KEY``) never reaches the skill sandbox
  (it can't read ``.env``, and passing a key via Bash argv would land in the
  audit log);
- egress goes through the deployment's squid whitelist
  (``restapi.amap.com``) like every other platform outbound call;
- the tool result flows through the PostToolUse untrusted-data boundary scan.

Env:
    AMAP_WEBSERVICE_KEY — required to enable. Amap Web Service key.

The provider-agnostic logic (radial sampling, threshold banding, reachability
table assembly) is bundled here too — it is the "thick" shape the original
script already had; the skill calls one tool and gets the table back.
"""

from __future__ import annotations

import json
import math
import os
from typing import Any

import httpx
from claude_agent_sdk import create_sdk_mcp_server, tool

from _logging import get_logger

logger = get_logger(__name__)

_AMAP_KEY = os.environ.get("AMAP_WEBSERVICE_KEY", "")
_SERVER_NAME = "amap"
_TOOL_NAME = "commute_reachability"

# Full tool name(s) the model sees — see ``mcp_servers.ALL_MCP_TOOL_NAMES``.
TOOL_NAMES: tuple[str, ...] = (f"mcp__{_SERVER_NAME}__{_TOOL_NAME}",)

# Amap Web Service v5 routing endpoints, one per supported travel mode.
_MODE_ENDPOINTS = {
    "driving": "https://restapi.amap.com/v5/direction/driving",
    "transit": "https://restapi.amap.com/v5/direction/transit/integrated",
}

# Reverse-geocode endpoint — transit routing requires origin/destination city
# codes (``city1``/``city2``), which driving does not. We resolve the origin's
# city once per call (a commute circle is intra-city) and reuse it for both.
_REGEO_ENDPOINT = "https://restapi.amap.com/v3/geocode/regeo"

# Per-request network timeout. A single call fans out to many requests, so
# keep each one short; a slow anchor degrades to "unreachable" rather than
# stalling the whole tool.
_REQUEST_TIMEOUT_S = 15.0

_TOOL_DESCRIPTION = (
    "Measure commute-circle reachability for ONE origin (a parcel/site) against "
    "a set of anchor nodes, using Amap driving/transit routing. Returns, per "
    "mode, each anchor's travel duration, the threshold band it falls in "
    "(e.g. 30/45/60 min), and a reachability summary; radial sample points "
    "around the origin are also measured to approximate the circle. Use in "
    "Step 1 of single-site positioning.\n"
    "\n"
    "RULES (violating these wastes API calls and wall-clock):\n"
    "1. ONE origin per call. Pass ALL anchors for that origin in the same call "
    "— the tool batches them internally. Bad: one call per anchor. "
    "Good: one call with the full anchor list.\n"
    "2. Each call fans out to (anchors + radial samples) × modes routing "
    "requests and can take 10–60s. Keep the anchor list focused; raise "
    "sample_bearing_step to cut sample requests.\n"
    "3. Coordinates are lng,lat order (Amap GCJ-02). This measures the CURRENT "
    "network only — distinguish planned-network effects yourself."
)


# ---------------------------------------------------------------------------
# Provider-agnostic geometry + banding (pure, no network)
# ---------------------------------------------------------------------------


def _destination_point(
    lng: float, lat: float, distance_km: float, bearing_deg: float
) -> dict[str, float]:
    """Great-circle projection: origin + distance + bearing → destination coord."""
    radius_km = 6371.0
    bearing = math.radians(bearing_deg)
    lat1 = math.radians(lat)
    lng1 = math.radians(lng)
    angular_distance = distance_km / radius_km

    lat2 = math.asin(
        math.sin(lat1) * math.cos(angular_distance)
        + math.cos(lat1) * math.sin(angular_distance) * math.cos(bearing)
    )
    lng2 = lng1 + math.atan2(
        math.sin(bearing) * math.sin(angular_distance) * math.cos(lat1),
        math.cos(angular_distance) - math.sin(lat1) * math.sin(lat2),
    )
    return {"lng": round(math.degrees(lng2), 6), "lat": round(math.degrees(lat2), 6)}


def _build_sample_points(
    origin: dict[str, Any], bearing_step: int, distance_km: float
) -> list[dict[str, Any]]:
    """Fan sample points out around the origin every ``bearing_step`` degrees."""
    points = []
    for bearing in range(0, 360, max(1, bearing_step)):
        target = _destination_point(origin["lng"], origin["lat"], distance_km, bearing)
        points.append({"name": f"sample_{bearing:03d}", "bearing": bearing, **target})
    return points


def _band_minutes(duration_seconds: int, thresholds: list[int]) -> int | None:
    """Bin a travel duration into the smallest threshold band it satisfies."""
    minutes = duration_seconds / 60
    for threshold in sorted(thresholds):
        if minutes <= threshold:
            return threshold
    return None


def _extract_route_metrics(mode: str, payload: dict[str, Any]) -> tuple[int, int]:
    """Parse Amap v5's per-mode response into (duration_seconds, distance_meters).

    v5 moved travel duration out of the top-level path/transit object into a
    ``cost`` sub-block that is **only present when the request asks for
    ``show_fields=cost``** (see ``_fetch_route``); the legacy v3/v4 top-level
    ``duration`` is gone. Distance stays top-level. A missing ``cost`` block
    raises ``ValueError`` (caught upstream → that target degrades to
    unreachable) rather than a bare ``KeyError``.
    """
    route = payload.get("route", {})
    if mode == "driving":
        paths = route.get("paths", [])
        if not paths:
            raise ValueError("no driving paths returned")
        first = paths[0]
    elif mode == "transit":
        transits = route.get("transits", [])
        if not transits:
            raise ValueError("no transit routes returned")
        first = transits[0]
    else:
        raise ValueError(f"unsupported mode: {mode}")
    duration = first.get("cost", {}).get("duration")
    if duration is None:
        raise ValueError(f"{mode} route missing cost.duration (show_fields=cost?)")
    return int(float(duration)), int(float(first.get("distance", 0)))


# ---------------------------------------------------------------------------
# Network execution (Amap-specific)
# ---------------------------------------------------------------------------


async def _fetch_route(
    client: httpx.AsyncClient,
    endpoint: str,
    origin: str,
    destination: str,
    extra: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Single Amap routing request. Raises on HTTP / API error.

    ``extra`` carries per-mode params — always ``show_fields=cost`` (v5 omits
    the duration block otherwise), plus ``city1``/``city2`` for transit.
    """
    params = {"key": _AMAP_KEY, "origin": origin, "destination": destination}
    if extra:
        params.update(extra)
    response = await client.get(endpoint, params=params, timeout=_REQUEST_TIMEOUT_S)
    response.raise_for_status()
    return response.json()


async def _resolve_citycode(client: httpx.AsyncClient, lng: float, lat: float) -> str:
    """Reverse-geocode a coord to its Amap city code (for transit city1/city2).

    Prefers ``citycode``; falls back to ``adcode`` when citycode is empty (some
    municipalities return it as ``[]``). Raises on HTTP / API error so the
    caller can degrade transit to unavailable instead of erroring every target.
    """
    response = await client.get(
        _REGEO_ENDPOINT,
        params={"key": _AMAP_KEY, "location": f"{lng},{lat}"},
        timeout=_REQUEST_TIMEOUT_S,
    )
    response.raise_for_status()
    comp = response.json().get("regeocode", {}).get("addressComponent", {})
    citycode = comp.get("citycode")
    if isinstance(citycode, list):
        citycode = citycode[0] if citycode else None
    code = citycode or comp.get("adcode")
    if not code:
        raise ValueError("regeo returned no citycode/adcode")
    return str(code)


async def _compute_reachability(
    origin: dict[str, Any],
    thresholds: list[int],
    travel_modes: list[str],
    anchors: list[dict[str, Any]],
    bearing_step: int,
    distance_km: float,
) -> dict[str, Any]:
    """Run the full thick pipeline: sample → route every target → band → summarize."""
    sample_points = _build_sample_points(origin, bearing_step, distance_km)
    targets = [{**a, "target_type": "anchor"} for a in anchors] + [
        {**p, "target_type": "sample"} for p in sample_points
    ]
    origin_str = f"{origin['lng']},{origin['lat']}"

    anchor_results: dict[str, dict[str, Any]] = {mode: {} for mode in travel_modes}
    sample_results: dict[str, list[dict[str, Any]]] = {
        mode: [] for mode in travel_modes
    }
    errors: list[dict[str, str]] = []

    async with httpx.AsyncClient() as client:
        # Transit needs city codes (driving doesn't). Resolve the origin's city
        # once and reuse it for both city1/city2 — a commute circle is intra-city.
        # If resolution fails, transit degrades to unavailable (one recorded
        # error) rather than erroring on every target.
        transit_city: str | None = None
        if "transit" in travel_modes:
            try:
                transit_city = await _resolve_citycode(
                    client, origin["lng"], origin["lat"]
                )
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                errors.append(
                    {
                        "mode": "transit",
                        "error": f"city resolution failed: {type(exc).__name__}: {exc}",
                    }
                )

        for mode in travel_modes:
            endpoint = _MODE_ENDPOINTS.get(mode)
            if not endpoint:
                errors.append({"mode": mode, "error": "unsupported travel mode"})
                continue
            if mode == "transit":
                if transit_city is None:
                    continue  # city-resolution error already recorded above
                extra = {
                    "show_fields": "cost",
                    "city1": transit_city,
                    "city2": transit_city,
                }
            else:
                extra = {"show_fields": "cost"}
            for target in targets:
                destination = f"{target['lng']},{target['lat']}"
                try:
                    payload = await _fetch_route(
                        client, endpoint, origin_str, destination, extra
                    )
                    duration_s, distance_m = _extract_route_metrics(mode, payload)
                except (httpx.HTTPError, ValueError, KeyError) as exc:
                    # A failed lookup degrades that target to unreachable rather
                    # than aborting the whole table.
                    errors.append(
                        {
                            "mode": mode,
                            "target": target["name"],
                            "error": f"{type(exc).__name__}: {exc}",
                        }
                    )
                    continue
                band = _band_minutes(duration_s, thresholds)
                record = {
                    "name": target["name"],
                    "sector": target.get("sector", ""),
                    "duration_seconds": duration_s,
                    "duration_minutes": round(duration_s / 60, 1),
                    "distance_meters": distance_m,
                    "band_minutes": band,
                    "reachable": band is not None,
                    "target_type": target["target_type"],
                }
                if target["target_type"] == "anchor":
                    anchor_results[mode][target["name"]] = record
                else:
                    sample_results[mode].append(record)

    summary = {}
    for mode in travel_modes:
        anchors_for_mode = anchor_results.get(mode, {})
        summary[mode] = {
            "reachable_anchor_count": sum(
                1 for r in anchors_for_mode.values() if r["reachable"]
            ),
            "total_anchor_count": len(anchors_for_mode),
        }

    return {
        "origin": origin,
        "thresholds_minutes": thresholds,
        "travel_modes": travel_modes,
        "anchor_results": anchor_results,
        "sample_results": sample_results,
        "summary": summary,
        "errors": errors,
    }


# Full JSON Schema (not the ``{name: type}`` shorthand) so only origin + anchors
# are required; the four tuning params have server-side defaults and stay
# optional. ``create_sdk_mcp_server`` passes a dict through verbatim when it
# carries top-level ``type`` + ``properties``, otherwise it marks every key
# required — which would force the model to send defaults on every call.
@tool(
    _TOOL_NAME,
    _TOOL_DESCRIPTION,
    {
        "type": "object",
        "properties": {
            "origin": {
                "type": "object",
                "description": "Origin parcel/site: {lng, lat, name?}. lng,lat order (GCJ-02).",
            },
            "anchors": {
                "type": "array",
                "items": {"type": "object"},
                "description": "Anchor nodes to test: [{lng, lat, name, sector?}, ...]. Pass all anchors for this origin in one call.",
            },
            "thresholds_minutes": {
                "type": "array",
                "items": {"type": "number"},
                "description": "Reachability bands in minutes, ascending. Default [30, 45, 60].",
            },
            "travel_modes": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Subset of ['driving', 'transit']. Default both.",
            },
            "sample_bearing_step": {
                "type": "integer",
                "description": "Degrees between radial sample bearings (higher = fewer samples). Default 30.",
            },
            "sample_distance_km": {
                "type": "number",
                "description": "Radial sampling distance in km. Default 12.",
            },
        },
        "required": ["origin", "anchors"],
    },
)
async def commute_reachability(args: dict[str, Any]) -> dict[str, Any]:
    """Measure commute-circle reachability for one origin against anchor nodes."""
    if not _AMAP_KEY:
        return {
            "content": [
                {"type": "text", "text": "Error: AMAP_WEBSERVICE_KEY not configured."}
            ],
            "is_error": True,
        }

    origin = args.get("origin") or {}
    anchors = args.get("anchors") or []
    if not isinstance(origin, dict) or "lng" not in origin or "lat" not in origin:
        return {
            "content": [
                {"type": "text", "text": "Error: origin must be {lng, lat, name?}."}
            ],
            "is_error": True,
        }

    thresholds = args.get("thresholds_minutes") or [30, 45, 60]
    travel_modes = args.get("travel_modes") or ["driving", "transit"]
    bearing_step = int(args.get("sample_bearing_step") or 30)
    distance_km = float(args.get("sample_distance_km") or 12.0)

    result = await _compute_reachability(
        origin, thresholds, travel_modes, anchors, bearing_step, distance_km
    )
    logger.info(
        "[amap-commute] anchors=%d modes=%s errors=%d",
        len(anchors),
        ",".join(travel_modes),
        len(result["errors"]),
    )
    return {
        "content": [
            {"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=2)}
        ]
    }


def build_amap_server() -> Any:
    """Create the SDK MCP server (``amap``). None when no API key is configured."""
    if not _AMAP_KEY:
        return None
    return create_sdk_mcp_server(name=_SERVER_NAME, tools=[commute_reachability])
