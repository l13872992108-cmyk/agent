---
name: single-site-positioning-workflow
description: Use when running a manual, step-by-step pre-positioning study for a single land parcel or proposed residential site, especially when the work needs commute-circle analysis, sector-based customer profiling, capacity modeling, competitor pressure testing, and a fixed consulting-style report structure based on desktop research and structured data.
trigger: /single-site-positioning-workflow
csip:
  mode: conversation
  stages:
    - id: step0_initialize
      label: Step 0
      gate: { id: gate_step0, label: Provide study inputs, kind: provide_info }
    - id: step1_commute
      label: Step 1
      gate: { id: gate_step1, label: Request next step, kind: provide_info }
    - id: step2_sectors
      label: Step 2
      gate: { id: gate_step2, label: Request next step, kind: provide_info }
    - id: step3_capacity
      label: Step 3
      gate: { id: gate_step3, label: Request next step, kind: provide_info }
    - id: step4_clusters
      label: Step 4
      gate: { id: gate_step4, label: Request next step, kind: provide_info }
    - id: step5_competitors
      label: Step 5
      gate: { id: gate_step5, label: Request next step, kind: provide_info }
    - id: step6_fit
      label: Step 6
      gate: { id: gate_step6, label: Request next step, kind: provide_info }
    - id: step7_decks
      label: Step 7
      gate: { id: gate_step7, label: Request revisions or finish, kind: provide_info }
  outputs:
    - name: positioning-report.md
      type: text/markdown
      required: true
      description: Consolidated single-site positioning report following the report-skeleton.md structure; Markdown source of truth, assembled at Step 6 and extended in place through Step 7.
    - name: positioning-report.html
      type: text/html
      required: false
      description: Same-source HTML rendering of positioning-report.md for client delivery.
---

# Single-Site Positioning Workflow

## Overview

Use this skill to run a **single residential site pre-positioning study** as a manual workflow. The user must explicitly choose `Step 0` through `Step 7`; do not auto-advance, do not skip missing prerequisites, and do not convert unverified assumptions into facts.

## Workflow Rule

- Accept only explicit step requests such as `Step 0`, `Step 1`, or `Run Step 5`. Stay at the current step until the user names the next one.
- **Whenever you are waiting on the user, end the turn with the current step's gate-bearing waiting marker — never `status=in_progress user_action=none`.** This includes greeting the user, explaining how to start, reporting missing inputs, or pausing after a step until the next is named. Use the gate of the step you are paused at (`gate_step0`…`gate_step7`), e.g. at the very start:
  `[STATE: stage=step0_initialize status=waiting_for_input user_action=provide_info gate=gate_step0]`
  Reserve `status=in_progress user_action=none` for output you produce while actively executing a step within the same turn. Because this is a manual, gate-per-step workflow, a turn that hands control back to the user must carry `status=waiting_for_input` — a no-gate `in_progress` marker signals the runtime that no input is needed and it will auto-advance, re-running the same step in a loop without you.
- **Only `Step 7` may end the workflow. Never emit `status=completed` / `is_final` while paused at `Step 0`–`Step 6`.** Finishing a step is NOT finishing the workflow: when a step's output is done you are *waiting for the user to name the next step*, so the closing marker is that step's `gate_stepN` waiting marker (e.g. after Step 1: `[STATE: stage=step1_commute status=waiting_for_input user_action=provide_info gate=gate_step1]`), never `status=completed`. Emit `status=completed` **only** when the user explicitly finishes at `Step 7`'s gate (`gate_step7`, "Request revisions or finish"). A premature `status=completed` makes the runtime classify the turn as `workflow_complete`; the client then locks the conversation as finished, stranding the user mid-workflow with no way to continue.
- **A step's deliverables are FILES on disk, not chat prose. Write them to the `output/` directory before you present that step's gate.** Analysis shown only in the chat transcript is NOT a deliverable — the runtime registers resources by scanning `output/` after each turn, so anything you only narrated never reaches the user's results panel. Before emitting a `gate_stepN` marker, actually write that step's declared artifacts to `output/` (Step 1 map/CSV/GeoJSON, per-step tables, etc.). In particular **`Step 6` MUST assemble and write `output/positioning-report.md`** (and `output/positioning-report.html` when an HTML deliverable was requested at Step 0) following `references/report-skeleton.md`, then verify the file exists on disk before pausing at `gate_step6`; if it is missing, write it and re-check rather than proceeding. Do not emit `status=completed` at `Step 7` unless `output/positioning-report.md` exists. Note: "确认完成" is a client-side acknowledgement that archives the session — it does **not** trigger any report generation, so the report must already be on disk before you hand control back.
- Before each step, read `references/workflow.md` and `references/output-schema.md`.
- Before running a step, verify its prerequisites against that step's **Required Inputs** in `references/workflow.md`: every prior-step output it lists must already exist, and every required input field must be present and non-empty. If any are missing, stop and output only:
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

## Deliverables

- The consolidated study is delivered as `positioning-report.md` — the Markdown source of truth, following the `references/report-skeleton.md` structure. Assemble it when `Step 6` completes, then extend it in place through `Step 7` rather than creating new report filenames.
- When an HTML deliverable is wanted, render the same content to `positioning-report.html`; it must carry no conclusion absent from the Markdown.
- Per-step tables, `Step 1` map files (`GeoJSON` / `CSV` / `HTML`), and `Step 7` deck plans are additional deliverables; produce the output formats the user declared at `Step 0`.

## Required References

- `references/workflow.md` for step prerequisites and outputs
- `references/prompt-templates.md` for step execution prompts
- `references/report-skeleton.md` for the final report structure
- `references/ppt-step7-spec.zh-CN.md` for Step 7 PPT rebuilding rules
- `references/evidence-rules.md` for fact handling and confidence rules
- `references/output-schema.md` for the per-step output contract
- `references/quality-checklist.md` for final QA before handing off

## Common Mistakes

- Running `Step 3` before Step 1 and Step 2 outputs exist
- Forgetting to rerun downstream logic after a prior step changed
- Treating sample reports as reusable fact libraries
- Mixing desktop inference and official data into one undifferentiated conclusion
- Using "payable in theory" as equivalent to "willing to buy now"
- Skipping the "macro archetypes -> finer subtypes -> retained target subtypes -> clustered core groups" sequence
- Forgetting to restate confidence and unresolved assumptions at the end of each step
- Expanding Step 7 beyond the final master document instead of strictly reusing source content
