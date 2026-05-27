# Amap Commute Notes

## Purpose

Use this reference when Step 1 requires a map-backed commute-circle workflow.

## Capability

- Commute reachability is a platform tool: `mcp__amap__commute_reachability`. For one origin against a set of anchor nodes (plus radial sample points), it returns each target's driving/transit travel duration and the threshold band it falls in, as a per-mode reachability table. Do not shell out to a routing script.
- It measures the current network only. Planned rail/road effects are an analyst-judgment layer applied on top of the returned table.

## Recommended Workflow

1. Define parcel coordinates (lng,lat) and time thresholds: 30, 45, 60 minutes.
2. Assemble the anchor-node set (city-level + town-level), each with coordinates and a sector tag.
3. Call `mcp__amap__commute_reachability` once with the origin, thresholds, travel_modes (driving + transit), and the full anchor list — not once per anchor.
4. From the returned table, keep durations separate by mode and read off the threshold bands.
5. Write the Step 1 deliverables to `output/`: the reachability table, the sampled-point layer, and a polygon/contour layer if you can derive one from the sample points.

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
