# HoneyDew Data Structure (Canonical)

This is the authoritative storage layout for HoneyDew.

## Folder Roles

- `HoneyDew/data/outputs`
  - Dated step outputs from pipeline runs (`step1_*`, `step2_*`, ..., `step99_YYYY-MM-DD_HHMM.csv` when enabled).
  - Human-readable operational CSVs only.
  - No `_latest.csv` views by default.

- `HoneyDew/data/tape`
  - Append-only machine tape parquet, one file per step.
  - Current convention:
    - `step01.parquet`
    - `step02.parquet`
    - `step03.parquet`
    - `step04.parquet`
    - `step05.parquet`
    - `step07.parquet`
  - Step tier/source is preserved in `_record_step`.

- `HoneyDew/data/signals`
  - Canonical strategy ledgers used by the pipeline.
  - Key files:
    - `step5_universe_history.parquet`
    - `step5b_enriched_history.parquet`
    - `step7_plan_universe.parquet`

- `HoneyDew/data/gates/step99`
  - Machine gate snapshots/tape for intraday options gate.
  - Canonical live feed for Step114:
    - `latest_snap.parquet`
    - `latest_ready.parquet`
    - `<YYYY-MM-DD>/snap_<HHMM>.parquet`
    - `<YYYY-MM-DD>/ready_<HHMM>.parquet`
    - `<YYYY-MM-DD>/tape_<YYYY-MM-DD>.parquet`

- `HoneyDew/data/live`
  - Active live state only.
  - Keep only `HoneyDew/data/live/step114` for production live state.

- `HoneyDew/data/backtests`
  - All research, replay, validation, and study artifacts.
  - Canonical buckets:
    - `HoneyDew/data/backtests/reports/*`
    - `HoneyDew/data/backtests/maturity/*`
    - `HoneyDew/data/backtests/step100/*`
    - `HoneyDew/data/backtests/step114/*` (quickchecks, replay, legacy test runs)

- `HoneyDew/data/reports`
  - Reserved/deprecated for legacy paths.
  - Do not write new run outputs here.

## Script Layout

- `HoneyDew/scripts`
  - Live pipeline entrypoints (`step1`-`step8`, `step97`-`step99`, `step114`, `run_all.sh`).

- `HoneyDew/scripts/research/backtests`
  - Physical location for Step100-Step113 research/backtest scripts.
  - Compatibility wrappers remain in `HoneyDew/scripts/step100_*.py` ... `step113_*.py`.

## Naming Rules

- Use dated filenames for generated CSVs/parquet snapshots.
- Avoid `_latest.csv` materializations by default.
- For machine history, append to parquet tapes instead of creating per-run folders.
- For live state, store only current operational state under `data/live/step114`.

## Operational Defaults

- `DISABLE_LATEST_VIEWS=1` (default): do not generate `_latest.csv` copies.
- Step114 default snapshot source:
  - `HoneyDew/data/gates/step99/latest_snap.parquet`

## Migration Notes

- Legacy backtest study folders previously under `HoneyDew/data/reports/*` were moved to `HoneyDew/data/backtests/reports/*`.
- Step114 quickcheck/replay artifacts were moved from `HoneyDew/data/live/*` to `HoneyDew/data/backtests/step114/*`.
