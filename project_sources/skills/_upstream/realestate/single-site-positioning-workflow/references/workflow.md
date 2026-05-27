# Workflow

## Operating Mode

- This skill is **manual-step only**.
- The user must explicitly request `Step 0` through `Step 7`.
- Do not continue to the next step unless the user asks.
- If a step is blocked, return the blockage list instead of partial execution.
- If any prior step is updated, recomputed, or materially re-scoped, you must reassess whether downstream steps are invalid and state which later steps need reruns.

## Global Method

- Use the configurable layered customer method defined in `references/customer-subtypes.zh-CN.md`.
- The method is fixed; the exact counts are not.
- Default structure:
  - macro archetypes
  - finer-grained subtypes
  - retained target subtypes
  - 3-4 clustered core groups
- Step 2 defines macro archetypes, finer-grained subtypes, board-level occupational structure, and driver mapping.
- Step 4 filters from the subtype pool to retained target subtypes, then clusters upward into 3-4 core groups.
- Final outputs must preserve both the clustered group view and the retained subtype evidence.

## Mandatory Web-Verification List

If a step touches any of the following, verify through current web search and cite the source:

- competitor pricing, sell-through, product mix, launch rhythm, remaining inventory
- current housing prices and second-hand market status
- population, employment, income, industry, residential stock
- rail, roads, bus, planning progress, and commute times
- land, planning, policy, school-admission framing, amenity delivery
- any fact implied to be current, latest, live, or present-state

## Step 0 — Study Initialization

### Required Inputs

- city
- parcel name
- parcel address or coordinates
- study objective
- current system date
- scope constraints
- required output formats, including whether `md`, `PDF`, and `Excel/CSV` are needed

### Required Checks

- confirm the study is for one parcel only
- declare evidence rules and no-fabrication rules
- declare report output structure
- force the anchor list to cover both:
  - city-level nodes
  - nearby town-level nodes

### Outputs

- project card
- study scope statement
- evidence and confidence rules
- output-format list
- missing-data checklist
- step readiness map

## Step 1 — Commute Circle and Reachability

### Required Inputs

- Step 0 outputs
- parcel coordinates
- target commute thresholds: 30/45/60 minutes
- travel modes split into driving, rail transit, and bus/public transit
- tiered anchor list:
  - city-level anchors
  - town-level anchors
- planned network changes to test separately

### Required Checks

- read `amap-commute.md`
- distinguish current conditions from planned rail/network effects
- verify both city-level and town-level anchor coverage
- output driving, rail-transit, and bus/public-transit results separately
- require map outputs at minimum as `GeoJSON`, `CSV`, and `HTML`

### Outputs

- commute-circle definition
- driving reachability summary
- rail-transit reachability summary
- bus/public-transit reachability summary
- city-level anchor reachability table
- town-level anchor reachability table
- planned-rail impact notes
- map/output file list including `GeoJSON`, `CSV`, and `HTML`

## Step 2 — Sector Boxing and Customer Packing

### Required Inputs

- Step 1 outputs
- sector naming standard
- POI scan scope
- macro customer archetype framework

### Required Checks

- all scanned POIs must be assigned to a sector
- macro archetypes must be expanded into finer-grained subtypes that are sufficient for payment-capacity differentiation
- board-level occupational structure must quantify at least:
  - public-sector / institutional
  - white-collar
  - gold-collar
  - self-employed
  - business owner / operator
- the four demand drivers must map to concrete subtypes, not just to sectors

### Outputs

- sector list
- sector-to-POI mapping
- nine-archetype and 36-subtype definition table
- sector occupational-composition table
- sector customer-structure summary
- nine-type matrix
- 36-subtype distribution matrix
- payment-stability and income-slope framing
- driver-to-subtype mapping table

## Step 3 — Capacity Engine

### Required Inputs

- Step 2 outputs
- residential-stock candidate pool
- employment-base candidate pool
- funnel logic and exclusion logic

### Required Checks

- current web verification is mandatory for:
  - population
  - residential stock
  - employment / industry
  - income or income proxies
- keep residential and employment engines separate before merge
- annotate all coefficients as verified, inferred, or pending
- for every not-fully-verified coefficient, state:
  - where to check
  - what indicator to check
  - why it remains inferred for now
- perform overlap deduction explicitly

### Outputs

- residential replacement engine result
- employment funnel result
- overlap deduction logic
- final sector capacity table
- web-verified data list
- coefficient verification note
- assumptions and sensitivity notes

## Step 4 — Customer Clustering and Payment Modeling

### Required Inputs

- Step 3 outputs
- payment and asset assumptions
- competitor and site-quality comparison results

### Required Checks

- unit-price logic must be estimated, not passively accepted from user input
- estimate pricing through three intersecting lines:
  - payment-capacity backsolve
  - competitor anchoring
  - site-quality adjustment
- first filter from the subtype pool to retained target subtypes, then cluster upward into `3-4 core groups`
- preserve subtype explanations after clustering
- explicitly distinguish:
  - theoretical affordability
  - actual willingness to buy
- output purchase triggers and resistance by subtype

### Outputs

- 36-subtype screening table
- retained target subtype table
- 3-4 core customer group definitions
- capacity share per group
- retained subtype notes
- three-dimensional payment logic
- unit-price estimation engine note
- affordability vs willingness comparison table
- conversion-factor estimation note
- subtype-level triggers and resistance
- suggested product and total-price fit

## Step 5 — Land Constraint and Competitor Pressure Test

### Required Inputs

- Step 4 outputs
- parcel planning conditions
- competitor shortlist inputs

### Required Checks

- competitor facts must be web-verified across at least:
  - price
  - sell-through
  - product mix
  - launch rhythm
  - remaining supply
- separate competitors into stable matrix sections:
  - first-hand near intercept
  - cross-district substitute
  - second-hand benchmark
- output explicit misalignment / whitespace opportunity analysis

### Outputs

- land-constraint diagnosis
- first-hand near-intercept matrix
- cross-district substitute matrix
- second-hand benchmark matrix
- competitor verification list
- pressure-test findings
- misalignment opportunity analysis
- pending external verification list

## Step 6 — Final Fit and Decision Support

### Required Inputs

- Step 5 outputs
- product and pricing boundary assumptions

### Required Checks

- fit evaluation must use structured scoring across:
  - sector fit
  - amenity fit
  - site fit
  - price-constraint fit
- recommendations must be structured into:
  - product
  - total price
  - marketing
  - investment / land-acquisition
- price pressure testing must cover:
  - optimistic
  - base
  - pessimistic
  - extreme pessimistic

### Outputs

- four-dimension fit scorecard
- five-star radar or equivalent structured scoring note
- product recommendation
- total-price recommendation
- marketing recommendation
- investment recommendation
- four-scenario price pressure test
- major risks and mitigations

## Step 7 — Three PPT Rebuilds

### Default Configuration

- Deck 1: General Positioning for land-acquisition / investment use
- Deck 2: Marketing Deepening
- Deck 3: Product Deepening
- Default page count: 30-40 pages each

### Required Inputs

- all Step 0-6 outputs
- if available, a final consolidated PDF may serve as the master document
- if no final PDF exists, first consolidate Step 0-6 outputs into one master document
- deck names and purposes, unless default configuration is retained
- page count, unless default configuration is retained
- presentation constraints

### Required Checks

- use the master document as the only factual source
- do not add any fact, judgment, chart logic, or number outside the master document
- allow only limited shared foundation pages across the three decks
- ensure titles and conclusions use plain-language Chinese, not English

### Outputs

- master content pool
- content-to-deck tagging map
- three deck outlines
- page-by-page plans for each deck
- page-level full prompts for each deck
- page-to-source mapping table
