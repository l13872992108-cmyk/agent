# Output Schema

Use this schema for every step output.

## Standard Sections

### 1. Step Header

- step number
- step name
- execution date
- scope

### 2. Inputs Received

- confirmed inputs
- missing inputs
- assumptions supplied by user

### 3. Verified Facts

- bullet list of facts with source type

### 4. Inferences

- bullet list of derived conclusions with logic summary

### 5. Open Hypotheses

- bullet list of unresolved points

### 6. Analysis Output

- core tables
- core findings
- chart list or file list if applicable

### 7. Confidence

- high / medium / low per major conclusion

### 8. Risks and Gaps

- data gaps
- method risks
- contradiction notes

### 9. Next-Step Requirements

- required files
- required validations
- required user decisions

## Step-Specific Must-Haves

- `Step 0`: project card, readiness map, output-format list, and explicit anchor-coverage requirement for city-level plus town-level nodes
- `Step 1`: separate driving / rail / bus outputs, city-level and town-level anchor reachability, and map files at minimum as `GeoJSON`, `CSV`, and `HTML`
- `Step 2`: sector-to-POI mapping, macro-archetype matrix, subtype matrix, occupational-composition table, and driver-to-subtype mapping
- `Step 3`: residential engine, employment engine, overlap deduction, web-verified base-data list, and coefficient verification notes
- `Step 4`: subtype-pool screening table, retained target subtype table, 3-4 core groups, unit-price estimation logic, affordability-vs-willingness split, and subtype trigger/resistance outputs
- `Step 5`: three competitor matrices, competitor verification list, pressure test, and whitespace / misalignment opportunity analysis
- `Step 6`: four-dimension fit scorecard, four-port recommendation set, and four-scenario price pressure test
- `Step 7`: master content pool, three deck outlines, page plans, full slide prompts, and source map from the final master document
