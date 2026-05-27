#!/usr/bin/env python3

from __future__ import annotations

import argparse
import csv
import json
import math
import os
from pathlib import Path
from typing import Any, Optional

import requests


MODE_ENDPOINTS = {
    "driving": "https://restapi.amap.com/v5/direction/driving",
    "transit": "https://restapi.amap.com/v5/direction/transit/integrated",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build or execute Step 1 isochrone routing requests.")
    parser.add_argument("--config", required=True, help="Path to JSON config")
    parser.add_argument("--output", required=True, help="Path to JSON output")
    parser.add_argument("--dry-run", action="store_true", help="Do not execute API calls; emit a manifest only")
    parser.add_argument("--execute", action="store_true", help="Execute routing requests")
    parser.add_argument("--api-key", help="Amap Web Service API key; falls back to AMAP_WEBSERVICE_KEY")
    parser.add_argument("--sample-bearing-step", type=int, default=30, help="Bearing step in degrees for sample points")
    parser.add_argument("--sample-distance-km", type=float, default=12.0, help="Default radial sampling distance in km")
    parser.add_argument("--mock-response-file", help="JSON file for deterministic test responses")
    return parser.parse_args()


def destination_point(lng: float, lat: float, distance_km: float, bearing_deg: float) -> dict[str, float]:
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


def build_sample_points(origin: dict[str, Any], bearing_step: int, distance_km: float) -> list[dict[str, Any]]:
    points = []
    for bearing in range(0, 360, bearing_step):
        target = destination_point(origin["lng"], origin["lat"], distance_km, bearing)
        points.append({"name": f"sample_{bearing:03d}", "bearing": bearing, **target})
    return points


def build_requests(origin: dict[str, Any], targets: list[dict[str, Any]], travel_modes: list[str]) -> list[dict[str, Any]]:
    requests_plan = []
    for mode in travel_modes:
        endpoint = MODE_ENDPOINTS.get(mode)
        if not endpoint:
            raise ValueError(f"Unsupported travel mode: {mode}")
        for target in targets:
            requests_plan.append(
                {
                    "mode": mode,
                    "endpoint": endpoint,
                    "origin": f"{origin['lng']},{origin['lat']}",
                    "destination": f"{target['lng']},{target['lat']}",
                    "target_name": target["name"],
                    "target_type": target.get("target_type", "anchor"),
                    "sector": target.get("sector", ""),
                }
            )
    return requests_plan


def build_manifest(payload: dict[str, Any], bearing_step: int, distance_km: float, dry_run: bool) -> dict[str, Any]:
    origin = payload["origin"]
    thresholds = payload["thresholds_minutes"]
    travel_modes = payload["travel_modes"]
    anchors = payload.get("anchors", [])
    sample_points = build_sample_points(origin, bearing_step, distance_km)
    request_targets = [{**anchor, "target_type": "anchor"} for anchor in anchors] + [
        {**point, "target_type": "sample"} for point in sample_points
    ]

    return {
        "status": "dry-run" if dry_run else "planned",
        "origin": origin,
        "thresholds_minutes": thresholds,
        "travel_modes": travel_modes,
        "anchors": anchors,
        "sample_points": sample_points,
        "request_count": len(request_targets) * len(travel_modes),
        "requests": build_requests(origin, request_targets, travel_modes),
        "notes": [
            "Dry-run only emits a request manifest.",
            "Execute mode requires Amap Web Service routing access.",
        ],
    }


def get_api_key(cli_key: Optional[str]) -> str:
    api_key = cli_key or os.getenv("AMAP_WEBSERVICE_KEY")
    if not api_key:
        raise ValueError("Missing API key. Provide --api-key or set AMAP_WEBSERVICE_KEY.")
    return api_key


def band_minutes(duration_seconds: int, thresholds: list[int]) -> Optional[int]:
    minutes = duration_seconds / 60
    for threshold in sorted(thresholds):
        if minutes <= threshold:
            return threshold
    return None


def extract_route_metrics(mode: str, payload: dict[str, Any]) -> tuple[int, int]:
    if mode == "driving":
        paths = payload.get("route", {}).get("paths", [])
        if not paths:
            raise ValueError("No driving paths returned")
        first = paths[0]
    elif mode == "transit":
        transits = payload.get("route", {}).get("transits", [])
        if not transits:
            raise ValueError("No transit routes returned")
        first = transits[0]
    else:
        raise ValueError(f"Unsupported mode: {mode}")
    return int(float(first["duration"])), int(float(first.get("distance", 0)))


def fetch_route(request_plan: dict[str, Any], api_key: str, mock_payloads: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    mock_key = f"{request_plan['mode']}|{request_plan['target_name']}"
    if mock_payloads is not None:
        return mock_payloads.get(mock_key)

    params = {
        "key": api_key,
        "origin": request_plan["origin"],
        "destination": request_plan["destination"],
    }
    response = requests.get(request_plan["endpoint"], params=params, timeout=30)
    response.raise_for_status()
    return response.json()


def execute_manifest(
    manifest: dict[str, Any],
    api_key: str,
    mock_payloads: Optional[dict[str, Any]],
    output_path: Path,
) -> dict[str, Any]:
    thresholds = manifest["thresholds_minutes"]
    anchor_results: dict[str, dict[str, Any]] = {mode: {} for mode in manifest["travel_modes"]}
    sample_results: dict[str, list[dict[str, Any]]] = {mode: [] for mode in manifest["travel_modes"]}
    csv_rows = []

    for request_plan in manifest["requests"]:
        payload = fetch_route(request_plan, api_key, mock_payloads)
        if payload is None:
            continue
        duration_seconds, distance_meters = extract_route_metrics(request_plan["mode"], payload)
        band = band_minutes(duration_seconds, thresholds)
        record = {
            "name": request_plan["target_name"],
            "sector": request_plan["sector"],
            "duration_seconds": duration_seconds,
            "duration_minutes": round(duration_seconds / 60, 1),
            "distance_meters": distance_meters,
            "band_minutes": band,
            "reachable": band is not None,
            "target_type": request_plan["target_type"],
        }
        csv_rows.append({"mode": request_plan["mode"], **record})
        if request_plan["target_type"] == "anchor":
            anchor_results[request_plan["mode"]][request_plan["target_name"]] = record
        else:
            sample_results[request_plan["mode"]].append(record)

    csv_path = output_path.with_suffix(".csv")
    write_csv(csv_rows, csv_path)

    summary = {}
    for mode in manifest["travel_modes"]:
        anchors = anchor_results[mode]
        reachable_count = sum(1 for item in anchors.values() if item["reachable"])
        summary[mode] = {
            "reachable_anchor_count": reachable_count,
            "total_anchor_count": len(anchors),
            "csv_path": str(csv_path),
        }

    return {
        "status": "executed",
        "origin": manifest["origin"],
        "thresholds_minutes": thresholds,
        "travel_modes": manifest["travel_modes"],
        "anchors": manifest["anchors"],
        "anchor_results": anchor_results,
        "sample_results": sample_results,
        "summary": summary,
        "artifacts": {"csv": str(csv_path)},
    }


def write_csv(rows: list[dict[str, Any]], csv_path: Path) -> None:
    fieldnames = [
        "mode",
        "name",
        "sector",
        "duration_seconds",
        "duration_minutes",
        "distance_meters",
        "band_minutes",
        "reachable",
        "target_type",
    ]
    with csv_path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    args = parse_args()
    payload = json.loads(Path(args.config).read_text(encoding="utf-8"))
    output_path = Path(args.output)
    manifest = build_manifest(payload, args.sample_bearing_step, args.sample_distance_km, args.dry_run)

    if args.dry_run or not args.execute:
        output_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0

    api_key = get_api_key(args.api_key)
    mock_payloads = None
    if args.mock_response_file:
        mock_payloads = json.loads(Path(args.mock_response_file).read_text(encoding="utf-8"))
    result = execute_manifest(manifest, api_key, mock_payloads, output_path)
    output_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
