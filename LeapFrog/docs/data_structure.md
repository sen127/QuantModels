# LeapFrog Data Structure (Canonical)

This file is the authoritative storage contract for LeapFrog.

## Folder Roles

- `LeapFrog/data/outputs`
  - Operational pipeline outputs used by downstream live steps.
  - Current machine handoff files:
    - `step00_latest.parquet`
    - `step00_latest.csv`
    - `step00b_outlook.parquet`
    - `step01_latest.parquet`
    - `step01_latest.csv`
    - `step02_latest.parquet`
    - `step02_latest.csv`
    - `step03_latest.parquet`
    - `step03_latest.csv`
    - `step04_latest.parquet`
    - `step04_latest.csv`
    - `step04_rejects_latest.parquet`
    - `step04_rejects_latest.csv`
    - `step05_latest.parquet`
    - `step05_latest.csv`

- `LeapFrog/data/logs/json`
  - Run and step metadata:
    - `run_manifest_YYYYMMDD.json`
    - `step*_latest.meta.json`

- `LeapFrog/data/tape`
  - Append-only live tape, one parquet per step:
    - `step00.parquet`
    - `step01.parquet`
    - `step02.parquet`
    - `step03.parquet`
    - `step04.parquet`
    - `step04_rejects.parquet`
    - `step05.parquet`
  - Provenance columns include `_record_step`, `_record_asof_date`, `_record_asof_hhmm`.

- `LeapFrog/data/processed`
  - Canonical processed tables and state (`event_state.parquet`, SEC index, feature tables).

- `LeapFrog/data/backtests`
  - All backtest/research/history outputs.
  - Canonical subfolders:
    - `reports/`
    - `runs/`
    - `cache/`
    - `tape/` (single parquet per step)
    - `snapshots/`
    - `signals/`
    - `research/`
    - `history/`

- `LeapFrog/data/research`
  - Live-facing research config only.
  - Keep `production_rule_set.json` here (used by Step04).

- `LeapFrog/data/reports`
  - Legacy/deprecated latest-view folder.
  - Do not rely on it for runtime artifacts.

- `LeapFrog/data/live`
  - Reserved for future live broker state snapshots.

## Script Layout

- `LeapFrog/scripts`
  - Live pipeline entrypoints:
    - `00_factset_ingest.py`
    - `00b_outlook_ingest.py`
    - `00b_outlook_local_ingest.py`
    - `00c_etf_holdings.py`
    - `01_event_normalize.py`
    - `02_event_enrich.py`
    - `03_event_classify.py`
    - `04_signal_generation.py`
    - `05_allocator.py`
    - `06_run_all.py`

- `LeapFrog/scripts/research`
  - Research analysis scripts.

- `LeapFrog/scripts/research/backtests`
  - Backtest/history execution scripts.
  - Compatibility wrappers are preserved at root for:
    - `backtest_run.py`
    - `07_run_history.py`

## Artifact Writing Defaults

- Live step writer (`io_utils.write_step_artifacts`):
  - writes outputs latest parquet (required for step chaining)
  - writes outputs latest CSV (overwritten daily with de-dupe)
  - writes tape append parquet
  - does not write snapshots by default

- Backtest writer (`io_utils.write_backtest_artifacts`):
  - writes cache parquet
  - writes report CSV (default on)
  - writes backtest tape append parquet
  - writes per-run snapshots (default on)

## Environment Toggles

- `LEAPFROG_WRITE_REPORT_LATEST=1` to enable live latest CSV reports.
- `LEAPFROG_WRITE_SNAPSHOTS=1` to enable live snapshots.
- `LEAPFROG_BT_WRITE_REPORTS=0` to disable backtest report CSVs.
- `LEAPFROG_BT_WRITE_SNAPSHOTS=0` to disable backtest snapshots.
