# Evidence Rules

## Core Rule

No claim enters the final analysis without an explicit evidence status.

## Evidence Labels

- `Verified Fact`
  - supported by official source, direct routing result, platform data extract, or documented interview transcript
- `Inference`
  - derived from multiple verified inputs through stated logic
- `Open Hypothesis`
  - plausible but not yet verified; must be marked for follow-up

## Non-Negotiable Constraints

- use the current system date
- do not hard-code obsolete dates into the study logic
- if information is current, time-sensitive, or can be verified through web search, official sites, official APIs, or current platform data, verify it before using it
- do not replace required web verification with memory, intuition, or generic industry knowledge
- do not fabricate conversion rates, willingness rates, customer counts, payment ceilings, or competitor sell-through
- do not present sample-report numbers as if they belong to the current project
- cost, land price, gross margin, and margin-rate inputs may be collected internally, but must not appear in final outward-facing output unless the user explicitly requests them

## Source Handling

- official data outranks platform hearsay
- current verified web evidence outranks stale remembered knowledge
- when desktop logic conflicts across source types, present both and explain the contradiction
- the following categories are mandatory web-verification targets when used:
  - competitor price, sell-through, product mix, inventory
  - current housing price and second-hand market status
  - population, employment, income, industry, residential stock
  - rail, roads, bus, planning progress, commute times
  - land, planning, policy, school framing, amenity delivery

## Confidence Convention

- `High` for direct official or directly observed evidence
- `Medium` for multi-source supported inference
- `Low` for partial data, indirect evidence, or unverified field claim

## Minimum End-of-Step Disclosure

Every step must end with:

- verified facts
- inferences
- open hypotheses
- source list
- confidence note
- next-step missing inputs
