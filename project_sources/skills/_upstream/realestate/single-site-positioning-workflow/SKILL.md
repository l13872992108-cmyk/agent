---
name: single-site-positioning-workflow
description: Use when running a manual, step-by-step pre-positioning study for a single land parcel or proposed residential site, especially when the work needs commute-circle analysis, sector-based customer profiling, capacity modeling, competitor pressure testing, and a fixed consulting-style report structure based on desktop research and structured data.
---

# Single-Site Positioning Workflow

## Overview

Use this skill to run a **single residential site pre-positioning study** as a manual workflow. The user must explicitly choose `Step 0` through `Step 7`; do not auto-advance, do not skip missing prerequisites, and do not convert unverified assumptions into facts.

## Workflow Rule

- Accept only explicit step requests such as `Step 0`, `Step 1`, or `Run Step 5`.
- Before each step, read `references/workflow.md` and `references/output-schema.md`.
- If required inputs are missing, stop and output only:
  - missing inputs
  - missing prior outputs
  - blocked validations
- Treat `references/report-skeleton.md` as the output shape baseline.
- Treat prior reports as formatting exemplars, not as factual evidence for the current project.
- If any previous step has changed, reassess downstream dependency impact before continuing.

## Global Standards

- Read `references/evidence-rules.md` at the start of the task.
- If a step involves web-searchable facts or time-sensitive information, you must search and verify it with current sources instead of relying on memory or inference alone.
- Mandatory current-source verification categories include:
  - competitor pricing, sell-through, product mix, and inventory
  - current housing price and second-hand market status
  - population, employment, income, industry, and residential stock
  - rail, road, bus, planning progress, and commute times
  - land, planning, policy, school framing, and amenity delivery
- Always separate:
  - `Verified Facts`
  - `Inferences`
  - `Open Hypotheses`
- Never fabricate:
  - conversion rates
  - willingness rates
  - population counts
  - payment capacity numbers
  - competitor sell-through claims
- Use the current system date; never hard-code a historical date into the workflow.
- When Step 1 requires commute-circle drawing, read `references/amap-commute.md`.
- Follow the global customer method defined in `references/customer-subtypes.zh-CN.md`:
  - macro archetypes
  - finer-grained subtypes
  - retained target subtypes
  - clustered core groups

## Step Map

- `Step 0` Initialize study boundary, date, parcel identity, evidence rules, output formats, and required inputs.
- `Step 1` Build 30/45/60 minute commute circles for driving, rail transit, and bus/public transit, with both city-level and town-level anchors.
- `Step 2` Box POIs into sectors and expand macro archetypes into project-fit subtypes with occupational composition and driver mapping.
- `Step 3` Run residential-stock and employment-base capacity engines, enforce web verification for core base data, then deduplicate overlap.
- `Step 4` Filter from the subtype pool to retained target subtypes, cluster to 3-4 core groups, and estimate unit price through payment, competitor, and site-quality logic.
- `Step 5` Run land-constraint and competitor pressure testing with mandatory competitor web verification and explicit whitespace analysis.
- `Step 6` Produce the final site-customer fit judgment through four-dimension scoring, four-port recommendations, and four-scenario price pressure testing.
- `Step 7` Rebuild three long-form PPT tracks from the final master document assembled from Step 0-6 outputs, using a final PDF if available.

## Required References

- `references/workflow.md` for step prerequisites and outputs
- `references/prompt-templates.md` for step execution prompts
- `references/report-skeleton.md` for the final report structure
- `references/ppt-step7-spec.zh-CN.md` for Step 7 PPT rebuilding rules
- `references/evidence-rules.md` for fact handling and confidence rules
- `references/output-schema.md` for the per-step output contract
- `references/quality-checklist.md` for final QA before handing off

## Scripts

- `scripts/validate_step_inputs.py`
  - Validates whether a step has the required inputs and prior outputs
  - Use before running a step when the input package is structured as JSON

## Common Mistakes

- Running `Step 3` before Step 1 and Step 2 outputs exist
- Forgetting to rerun downstream logic after a prior step changed
- Treating sample reports as reusable fact libraries
- Mixing desktop inference and official data into one undifferentiated conclusion
- Using “payable in theory” as equivalent to “willing to buy now”
- Skipping the “macro archetypes -> finer subtypes -> retained target subtypes -> clustered core groups” sequence
- Forgetting to restate confidence and unresolved assumptions at the end of each step
- Expanding Step 7 beyond the final master document instead of strictly reusing source content
