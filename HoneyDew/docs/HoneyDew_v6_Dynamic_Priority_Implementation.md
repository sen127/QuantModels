# HoneyDew v6 Dynamic Priority Implementation

## Purpose
This document specifies how dynamic priority is implemented for v6 systems in production.

It covers:
1. Data source and required fields
2. Exact formulas and scoring logic
3. Rank-shift constraints
4. How priorities are applied in Step5 gate
5. Runtime wiring in `run_all.sh`
6. Validation/audit checks

## Code Locations
1. Updater script:
- [`update_v6_dynamic_priorities.py`](/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/scripts/tools/update_v6_dynamic_priorities.py)

2. Gate consumer:
- [`step5_v6e_system10_gate.py`](/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/scripts/step5_v6e_system10_gate.py)

3. Orchestration wiring:
- [`run_all.sh`](/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/scripts/run_all.sh)

## Scope and Non-Scope
Dynamic priority changes only:
1. `v6_priority`
2. `v6_priority_source`

Dynamic priority does not change:
1. System matching conditions
2. Long/short direction assignment
3. Rule thresholds
4. System IDs selected per row

## Input Data
Default exits source:
- `HoneyDew/data/live/step7_core/ledger/exits.csv`

The updater resolves columns with fallback names:
1. System ID column: `v6_system_id` or `system_id`
2. Return column: `gross_ret` or `last_gross` or `redd`
3. Date column: `exit_date` or `exit_ts` or `event_ts` or `last_update_ts` or `entry_date`

Rows are filtered to lookback window:
- `start = asof_date - lookback_days`
- keep rows where `start <= exit_date <= asof_date`

## Default Parameters
From `run_all.sh`:
1. `lookback_days = 35`
2. `half_life_days = 20`
3. `gamma = 0.75`
4. `k = 30`
5. `max_rank_shift = 2`
6. `min_n_eff = 8`

These are passed into updater at runtime.

## Static Priority Baseline
Static systems are loaded from:
1. `SYSTEM_RULES` (long systems)
2. `SHORT_SYSTEM_RULES` (short systems)
3. `S2_SHORT_TO_LONG` conversion pseudo-system

Each system has:
1. `static_priority`
2. `static_rank` (ordered by static priority)

## Weighted Performance Computation
For each exit record `j` of system `i`:
1. Age in days:
- `age_j = asof_date - exit_date_j`

2. Exponential decay weight (half-life):
- `w_j = exp(-ln(2) * age_j / half_life_days)`

For each system `i`:
1. Weighted mean return:
- `mu_i = sum(w_j * r_j) / sum(w_j)`

2. Weighted variance and sigma:
- `var_i = sum(w_j * (r_j - mu_i)^2) / sum(w_j)`
- `sigma_i = sqrt(var_i)`

3. Effective sample size:
- `n_eff_i = (sum(w_j)^2) / sum(w_j^2)`

## Dynamic Score
Dynamic score is only trusted when `n_eff_i >= min_n_eff`.

If eligible:
1. Sample shrink factor:
- `shrink_i = sqrt(n_eff_i / (n_eff_i + k))`

2. Raw dynamic score:
- `score_dyn_raw_i = (mu_i / (sigma_i + 1e-6)) * shrink_i`

If not eligible:
- `score_dyn_raw_i = NaN`

## Normalization and Blend
1. Static component:
- `static_score_i = -static_rank_i`
- `z_static_i = zscore(static_score_i)`

2. Dynamic component:
- `z_dynamic_i = zscore(score_dyn_raw_i)` across finite dynamic scores
- if insufficient finite values, dynamic z defaults to 0

3. Final score blend:
- `score_final_i = gamma * z_static_i + (1 - gamma) * z_dynamic_i`

With default `gamma=0.75`, static prior dominates.

## Rank Shift Constraint
1. Compute provisional `raw_rank` by sorting `score_final` descending.
2. Compute `delta_rank = raw_rank - static_rank`.
3. Clip movement:
- `delta_clipped = clip(delta_rank, -max_rank_shift, +max_rank_shift)`
4. Target rank:
- `target_rank = static_rank + delta_clipped`
5. Re-rank by target rank (with tie breaks) to get `new_rank`.
6. Map `new_rank` onto original static priority ladder to get `new_priority`.

This ensures bounded weekly movement.

## Output Artifact
Updater writes JSON:
- `HoneyDew/config/v6_dynamic_priority.json`

Contains:
1. `priority_overrides` mapping:
- `{system_id: new_priority}`

2. Per-system diagnostics:
- `n`, `n_eff`, `mu_ew`, `sigma_ew`, `score_dyn_raw`, `score_final`, movement flags

3. Metadata:
- as-of date, week tag, parameters, `rows_used`

## Runtime Wiring in `run_all.sh`
Order in core flow:
1. Step5 entry files produced
2. `update_v6_dynamic_priorities` runs
3. Step5 v6 gate runs with `--priority-override-json` if enabled

Relevant flags:
1. `RUN_STEP5_V6_DYNAMIC_PRIORITY` (default `1`)
2. `STEP5_V6_PRIORITY_JSON` (default config path)
3. `STEP5_V6_PRIORITY_LOOKBACK_DAYS`
4. `STEP5_V6_PRIORITY_HALFLIFE_DAYS`
5. `STEP5_V6_PRIORITY_GAMMA`
6. `STEP5_V6_PRIORITY_K`
7. `STEP5_V6_PRIORITY_MAX_SHIFT`
8. `STEP5_V6_PRIORITY_MIN_NEFF`

## How Step5 Gate Applies Overrides
In Step5 gate:
1. Load override JSON (optional)
2. Build override map `system_id -> new_priority`
3. For each selected row:
- if override exists: `v6_priority = override`, `v6_priority_source = dynamic_override`
- else: `v6_priority = static`, `v6_priority_source = static`

Final row sort in combined output:
1. `v6_direction` ascending
2. `v6_priority` ascending
3. `class_priority` descending
4. `watch_score` descending
5. `ticker` ascending

## Backfill Wiring
`run_backfill.py` passes:
1. `--priority-override-json` to Step5 v6 gate
2. Defaults to `HoneyDew/config/v6_dynamic_priority.json`

Important:
- Backfill does not auto-generate dynamic JSON per day unless explicitly done externally.
- If using static/empty JSON, priorities remain effectively static.

## Practical Interpretation
1. Dynamic priority is a constrained overlay on top of static ranking.
2. With low/zero recent exits (`rows_used` near 0), behavior collapses to static.
3. Strong dynamic effect requires:
- sufficient recent exits
- sufficient `n_eff`
- non-trivial cross-system dispersion in dynamic scores

## Audit Checklist
For any run, verify:
1. Gate summary has `priority_overrides_loaded > 0`
2. Gate summary shows non-empty `priority_override_json`
3. Output rows include `v6_priority_source = dynamic_override` for at least some systems
4. Dynamic JSON has `rows_used > 0`
5. Dynamic JSON `update_week` matches run week (unless intentionally reusing)

## Known Current Observation
In recent checks, dynamic file existed but had `rows_used: 0`, which means no effective dynamic re-ranking despite feature being enabled.

