# Amap Commute Notes

## Purpose

Use this reference when Step 1 requires a map-backed commute-circle workflow.

## Current Capability Boundary

- Treat Amap as a routing and POI-search provider.
- Do not assume a direct public “isochrone API” exists unless it is re-verified at runtime.
- Preferred approach:
  - route planning for driving and transit
  - POI search for anchor nodes and candidate destinations
  - external polygon generation from sampled travel-time points

## Recommended Workflow

1. Define parcel coordinates and time thresholds: 30, 45, 60 minutes.
2. Build a candidate point set or anchor-node set.
3. Query travel duration for:
   - driving
   - public transit
4. Keep durations separate by mode.
5. Group results by threshold bands.
6. Generate:
   - reachability table
   - sampled point layer
   - polygon or contour layer if external geometry processing is available

## Required Distinctions

- current network vs planned network
- driving vs transit
- measured routing result vs analyst judgment
- anchor-node validation vs full-surface approximation

## Minimum Deliverables for Step 1

- parcel coordinate record
- anchor-node reachability table
- threshold classification by mode
- note on how the map boundary was derived
- risk note if the output is anchor-based rather than full-surface sampled
