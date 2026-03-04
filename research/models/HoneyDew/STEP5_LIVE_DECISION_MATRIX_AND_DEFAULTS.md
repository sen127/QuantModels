# HoneyDew Step5 Live Decision Matrix and Defaults

## Source of Truth
This doc is extracted from live code (not inferred from CSV only):

- `HoneyDew/scripts/step5_entry_trigger.py`
- `HoneyDew/scripts/tools/run_backfill.py`

Composite-model deep dive:

- `research/models/HoneyDew/COMPOSITE_DIRECTION_MODELS_SPEC_AND_NOTES.md`

## Direction Resolver Matrix (Live)

Function: `resolve_direction_model(...)` in Step5.

Selected model (`direction_model`) determines `final_direction` as below.

| direction_model | final_direction rule |
|---|---|
| `legacy` | `legacy_direction` |
| `factor_v1` | `factor_direction` |
| `factor_v2` | `factor_v2_direction` |
| `factor_v2_p0` | `factor_v2_p0_direction` |
| `factor_v3` | `factor_v3_direction` |
| `factor_v3_long_v2mid_short` | LONG side from v3, SHORT side from v2, can return BOTH |
| `factor_v4_tight` | same side-composition behavior as `factor_v3_long_v2mid_short` in current resolver |
| `hybrid` / `hybrid_v1` | intersection of `legacy_direction` and `factor_direction` |
| `hybrid_v2` | intersection of `legacy_direction` and `factor_v2_direction` |
| `long_v1_short_v2` | LONG from v1 + SHORT from v2 side composition |

If model is unknown, fallback is `legacy_direction`.

## Core Model Mechanics (Live)

### factor_v1 (`compute_factor_direction`)

Long checks include:

- bias long AVWAP distance above threshold
- `ret_20d` above threshold
- positive AVWAP slope
- positive VWAP drift
- volume persistence above threshold

Short checks are symmetric on short-side fields.

Hard vetoes:

- `deal_pop_fade`
- range hard cap (`factor_range_hard_max_pct`)

### factor_v2 (`compute_factor_v2_direction`)

Bounded-range style checks for LONG/SHORT:

- bias in allowed band
- `ret_20d` in allowed band
- `vwap_drift_atr` in allowed band

Hard vetoes:

- `deal_pop_fade`
- ATR hard cap (`factor_v2_atr_hard_max_pct`)

Note: range hard veto is disabled for pure `factor_v2`.

### factor_v2_p0 (`compute_factor_v2_p0_direction`)

Starts from v2 checks, then adds P0 breakout guards:

- disable BREAKOUT SHORT
- suppress BREAKOUT LONG in bull macro unless strong breakout-volume override

### factor_v3 (`compute_factor_v3_direction`)

Starts from v2-like core, with:

- P0 guards enabled
- range hard veto enabled
- ATR cap relaxed to `max(factor_v2_atr_hard_max_pct, 0.085)`

## Live Default Parameters (Step5 Script)

From `parse_args()` in `step5_entry_trigger.py`:

- `direction_model`: `factor_v1`
- `factor_bias_avwap_min`: `0.03`
- `factor_ret20_min`: `0.02`
- `factor_volpersist_min`: `0.35`
- `factor_range_hard_max_pct`: `0.25`
- `factor_v2_long_drift_min/max`: `0.30 / 1.20`
- `factor_v2_long_bias_min/max`: `0.10 / 0.40`
- `factor_v2_long_ret20_min/max`: `0.01 / 0.25`
- `factor_v2_short_drift_min/max`: `-1.20 / -0.30`
- `factor_v2_short_bias_min/max`: `-0.40 / -0.10`
- `factor_v2_short_ret20_min/max`: `-0.25 / -0.01`
- `factor_v2_range_hard_max_pct`: `0.14`
- `factor_v2_atr_hard_max_pct`: `0.07`

## Backfill-Orchestrator Defaults (Important)

From `run_backfill.py`:

- `--step5-direction-model` default is `factor_v4_tight`

This means Step5 standalone default (`factor_v1`) and backfill default (`factor_v4_tight`) differ.

## Mapping to Historical Folders (Observed)

Based on each folder's `hd_parameter_analysis.csv` direction model column:

- `v1`: `FACTOR_V1`
- `v2`: `FACTOR_V2`
- `v3`: `FACTOR_V2` in the saved artifact (even though v3 columns exist)

So v3 folder is richer schema, but the specific saved run appears v2-selected for final direction.

## "Legacy" in Practice

- `legacy_direction` is always computed as the base structural stream.
- It becomes actual `final_direction` only when selected via `direction_model=legacy`, or when hybrid/composite models use it.
