# Prompt Templates

Use these as **step prompts**, not as one-shot mega-prompts. Replace bracketed inputs before use.

## Global Execution Requirements

1. Use the current system date.
2. If information is current or web-verifiable, verify it first.
3. Mandatory web-verification categories include:
   - competitor price, sell-through, product mix, inventory
   - current housing price and second-hand market status
   - population, employment, income, industry, residential stock
   - rail, bus, roads, and planning progress
   - policy, school framing, and amenity delivery
4. Distinguish `Verified Facts`, `Inferences`, and `Open Hypotheses`.
5. If prior steps changed, state whether this step must be rerun or revised.

## Step 0

You are running Step 0 of a single-site pre-positioning study.

Inputs:
- Current system date: [DATE]
- City: [CITY]
- Parcel name: [PARCEL_NAME]
- Parcel address or coordinates: [PARCEL_LOCATION]
- Study objective: [OBJECTIVE]
- Scope constraints: [CONSTRAINTS]
- Output formats required: [OUTPUT_FORMATS]

Tasks:
1. Define the project card and study boundary.
2. State evidence rules, confidence rules, and the no-fabrication rule.
3. Force Step 1 anchors to cover both city-level nodes and nearby town-level nodes.
4. List the minimum required inputs for Steps 1-7.
5. Output a readiness map showing what is available, missing, or pending validation.
6. Output the required delivery formats, including whether `md`, `PDF`, and `Excel/CSV` are required.

## Step 1

You are running Step 1 of a single-site pre-positioning study.

Inputs:
- Step 0 outputs
- Parcel coordinates: [COORDINATES]
- Commute thresholds: 30/45/60 minutes
- Required travel modes: driving, rail transit, and bus/public transit
- City-level anchors: [CITY_ANCHORS]
- Town-level anchors: [TOWN_ANCHORS]
- Planned rail/network changes to test separately: [PLANNED_NETWORK]

Tasks:
1. Build current reachability logic separately for driving, rail transit, and bus/public transit.
2. Check all city-level anchors, town-level anchors, and key POIs against the thresholds.
3. Distinguish verified current reachability from planned-network reachability effects.
4. Identify which nodes move across thresholds after the planned network change.
5. Output the anchor coverage check for both city-level and town-level anchors.
6. Require map outputs at minimum as `GeoJSON`, `CSV`, and `HTML`.

## Step 2

You are running Step 2 of a single-site pre-positioning study.

Inputs:
- Step 1 outputs
- Sector naming standard: [SECTOR_STANDARD]
- POI scan scope: [POI_SCOPE]
- Nine customer archetypes: [ARCHETYPE_LIST]

Tasks:
1. Assign all scanned POIs to sectors.
2. Expand the macro archetypes into finer-grained subtypes.
3. Quantify sector occupational mix across at least:
   - public-sector / institutional
   - white-collar
   - gold-collar
   - self-employed
   - business owner / operator
4. Estimate sector customer structure using both macro archetypes and finer-grained subtypes.
5. Explain payment certainty using income stability, income slope, and occupational constraints.
6. Map replacement demand, commute-balance demand, academic demand, and spillover demand to concrete subtypes.

## Step 3

You are running Step 3 of a single-site pre-positioning study.

Inputs:
- Step 2 outputs
- Residential stock pool: [RESIDENTIAL_POOL]
- Employment base pool: [EMPLOYMENT_POOL]
- Funnel assumptions: [FUNNEL_ASSUMPTIONS]

Tasks:
1. Web-verify population, residential stock, employment/industry, and income or income proxies.
2. Run the residential replacement engine.
3. Run the employment funnel engine.
4. Mark each coefficient as verified, inferred, or pending.
5. For each not-fully-verified coefficient, state where to check, what indicator to check, and why it remains inferred.
6. Deduplicate residential-employment overlap.
7. Produce sector-level final effective capacity.

## Step 4

You are running Step 4 of a single-site pre-positioning study.

Inputs:
- Step 3 outputs
- Payment and asset assumptions: [PAYMENT_ASSUMPTIONS]
- Competitor anchoring results: [COMPETITOR_ANCHORING]
- Site quality view: [SITE_QUALITY]

Tasks:
1. Do not passively accept a given unit price; estimate it through:
   - payment-capacity backsolve
   - competitor anchoring
   - site-quality adjustment
2. Filter from the subtype pool to retained target subtypes.
3. Cluster upward from the retained target subtypes into 3-4 core groups.
4. Preserve subtype explanations under each clustered group.
5. Build three-dimensional payment logic: existing asset base, cash-flow leverage, and total-price ceiling.
6. Distinguish theoretical affordability from actual willingness to buy, and estimate conversion logic.
7. Output purchase triggers, resistance points, and product fit by subtype.

## Step 5

You are running Step 5 of a single-site pre-positioning study.

Inputs:
- Step 4 outputs
- Parcel planning conditions: [LAND_CONDITIONS]
- Competitor candidate list: [COMPETITOR_CANDIDATES]

Tasks:
1. Diagnose hard land constraints and product limits.
2. Web-verify competitor facts across price, sell-through, product mix, launch rhythm, and remaining supply.
3. Build stable matrices for:
   - first-hand near intercept competitors
   - cross-district total-price substitutes
   - second-hand quality benchmarks
4. Run pressure tests on price, product weakness, and differentiation space.
5. Output explicit whitespace / misalignment opportunity analysis.
6. Summarize the most decision-relevant desktop evidence gaps.

## Step 6

You are running Step 6 of a single-site pre-positioning study.

Inputs:
- Step 5 outputs
- Product and pricing assumptions: [FINAL_ASSUMPTIONS]

Tasks:
1. Reconcile desktop conclusions across data sources and confidence levels.
2. Score site-customer fit across:
   - sector fit
   - amenity fit
   - site fit
   - price-constraint fit
3. Output a five-star radar or equivalent structured score.
4. Recommend across four decision ports:
   - product
   - total price
   - marketing
   - investment / land acquisition
5. Run four price-pressure scenarios:
   - optimistic
   - base
   - pessimistic
   - extreme pessimistic

## Step 7

You are running Step 7 of a single-site pre-positioning study.

Default setup:
- Deck 1: General Positioning for land-acquisition use
- Deck 2: Marketing Deepening
- Deck 3: Product Deepening
- Page target: 30-40 pages each

Inputs:
- All Step 0-6 outputs: [STEP_OUTPUTS]
- Final PDF if available: [FINAL_PDF]
- Deck 1 name and purpose: [DECK1]
- Deck 2 name and purpose: [DECK2]
- Deck 3 name and purpose: [DECK3]
- Page target per deck: [PAGE_RANGE]
- Presentation constraints: [PRESENTATION_RULES]

Tasks:
1. If a final PDF exists, use it as the master document; otherwise first consolidate Step 0-6 outputs into one master document.
2. Build a master content pool from that master document only.
3. Tag each extract as:
   - common foundation
   - general positioning
   - marketing deepening
   - product deepening
4. Create three long-form deck outlines.
5. Create page-by-page plans for each deck.
6. Create full page-level prompts for each deck.
7. Create a source map showing which master-document section, chart, or conclusion each page comes from.

Rules:
- Do not add any fact outside the master document.
- Use plain-language Chinese titles and conclusions.
- Avoid English in page titles and conclusion lines.
- Reuse the master document’s chapter logic, chart logic, and source logic wherever possible.
