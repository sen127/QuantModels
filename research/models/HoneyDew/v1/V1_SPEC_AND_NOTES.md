# HoneyDew V1 Spec and Notes

## What This Captures
This doc summarizes how `v1` appears to work based on stored artifacts in:

- `research/models/HoneyDew/v1/`

and current Step5 resolver code behavior.

For live resolver matrix and exact defaults, also see:

- `research/models/HoneyDew/STEP5_LIVE_DECISION_MATRIX_AND_DEFAULTS.md`

## Evidence Snapshot

- Main table: `hd_parameter_analysis.csv`
- Rows: `4898`
- Columns: `188`
- Signal date range: `2026-01-16` to `2026-02-23`
- `step05__direction_model`: `FACTOR_V1` (all rows)

Observed direction columns:

- `step05__legacy_direction` mostly `SKIP`
- `step05__factor_direction` populated
- `step05__final_direction` matches factor-v1 behavior for this dataset

Return columns present:

- `5d_ret`, `10d_ret`, `20d_ret`, `30d_ret`

## Inferred V1 Direction Logic

V1 is effectively a factor-v1 direction resolver run:

1. Use factor-v1 directional checks (`factor_direction`) as final direction source.
2. Legacy direction is tracked as a separate diagnostic column but not the selected model in this version snapshot.

In current Step5 resolver terms:

- `direction_model == factor_v1 -> final_direction = factor_direction`

## Pipeline Structure (from files)

V1 folder includes:

- `tape/step01_candidates.parquet`
- `tape/step01_history.parquet`
- `tape/step02.parquet`
- `tape/step03.parquet`
- `tape/step04.parquet`
- `tape/step05.parquet`

Signals folder includes:

- `signals/step5_universe_history.parquet`
- `signals/step5b_enriched_history.parquet`
- step97 outputs (`rolling` and `intraday` ticker lists)

## Practical Notes

1. This is an artifact-based reconstruction; exact CLI flags used during historical v1 runs are not stored in this folder.
2. V1 appears to be the broader, less selective stage compared to later v2/v3 snapshots.
3. For precise reproducibility, you would need the exact backfill invocation used at the time.
