# HoneyDew V3 Spec and Notes

## What This Captures
This doc summarizes `v3` behavior from artifacts in:

- `research/models/HoneyDew/v3/`

and current Step5 model-resolution semantics.

For live resolver matrix and exact defaults, also see:

- `research/models/HoneyDew/STEP5_LIVE_DECISION_MATRIX_AND_DEFAULTS.md`

## Evidence Snapshot

- Main table: `hd_parameter_analysis.csv`
- Rows: `2861`
- Columns: `208`
- Signal date range: `2026-02-11` to `2026-02-24`
- `step05__direction_model`: `FACTOR_V2` (all rows in this artifact)

Direction columns observed:

- `step05__factor_v2_direction` present
- `step05__factor_v3_direction` present (diagnostic/model stream available)
- `step05__final_direction` still matches selected model (`FACTOR_V2` in this snapshot)

Return columns present:

- `5d_ret`, `10d_ret`, `20d_ret`, `30d_ret`

## Inferred V3 Behavior

V3 snapshot appears to include v3 model diagnostics but still resolves final direction with factor-v2 in the stored run:

1. Compute legacy, factor-v1, factor-v2, and factor-v3 directional streams.
2. Persist all these directional columns.
3. Final direction is still selected by `direction_model=FACTOR_V2` for this artifact.

So this v3 folder behaves like a transition version where v3 signals are tracked but not the selected final resolver in this particular run set.

## Pipeline Structure (from files)

`outputs/` includes complete step exports:

- step1 candidates/history
- step2 tradable/metrics
- step3 ranked splits (`expanded`, `mid`, `latent`, combined)
- step4 regime files
- step5 signals + step5 entry files

Also includes:

- `signals/step5_universe_history.parquet`
- `tape/step01..step05.parquet`

## Practical Notes

1. V3 folder schema is richer than v2 (includes factor_v3 columns).
2. The selected resolver in this artifact remains `FACTOR_V2`, so treat v3 columns as additional diagnostics for this historical export.
3. To run true v3-final selection, Step5 would need `direction_model=factor_v3` (or another v3 composite mode) at execution time.

