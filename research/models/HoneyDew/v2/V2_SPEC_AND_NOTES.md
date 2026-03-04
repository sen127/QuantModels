# HoneyDew V2 Spec and Notes

## What This Captures
This doc summarizes `v2` behavior from artifacts in:

- `research/models/HoneyDew/v2/`

plus current Step5 resolver mapping.

For live resolver matrix and exact defaults, also see:

- `research/models/HoneyDew/STEP5_LIVE_DECISION_MATRIX_AND_DEFAULTS.md`

## Evidence Snapshot

- Main table: `hd_parameter_analysis.csv`
- Rows: `2493`
- Columns: `194`
- Signal date range: `2026-01-30` to `2026-02-24`
- `step05__direction_model`: `FACTOR_V2` (all rows)

Direction columns observed:

- `step05__factor_v2_direction` populated
- `step05__final_direction` aligns with factor-v2 model output in this version
- `step05__factor_v3_direction` not present in v2 artifact schema

Return columns present:

- `5d_ret`, `10d_ret`, `20d_ret`, `30d_ret`

## Inferred V2 Direction Logic

V2 runs Step5 with factor-v2 as the selected resolver:

1. Compute legacy, factor-v1, factor-v2 candidates.
2. Final decision uses factor-v2 stream.

In current Step5 resolver terms:

- `direction_model == factor_v2 -> final_direction = factor_v2_direction`

## Pipeline Structure (from files)

`outputs/` shows standard step outputs by run date:

- step1 candidates/history
- step2 tradable/metrics
- step3 ranked by lane variants (`expanded`, `mid`, `latent`)
- step4 market regime snapshots
- step5 signals and step5 entry files

Also includes:

- `signals/step5_universe_history.parquet`
- `tape/step01..step05.parquet`
- a compact `hd_parameter_analysis_v2.csv` (small derived table)

## Practical Notes

1. Compared to v1, v2 is clearly more selective in final accepted directions.
2. V2 artifacts do not expose v3 model fields in the same way as later datasets.
3. Exact historical invocation params are inferred, not fully recoverable from this folder alone.
