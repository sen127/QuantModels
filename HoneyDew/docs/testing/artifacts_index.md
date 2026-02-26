# Testing Artifacts Index

## Canonical Documentation Folder
- `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/docs/testing/`

## Canonical Combined Changelog
- `/Users/bhimmishra/code_with_bhim/QuantModels/docs/changelog/2026/`
- Latest entry for this patch set:
  - `/Users/bhimmishra/code_with_bhim/QuantModels/docs/changelog/2026/2026-02-11.md`

## Patch Reports (Copied Here)
- `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/docs/testing/reports/patch_report_step97_rate_limit_20260211.md`
- `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/docs/testing/reports/patch_report_step98_step99_step102_20260211.md`
- `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/docs/testing/reports/patch_report_step100_backfill_20260211.md`

## Step97 Status Ledger
- `/Users/bhimmishra/code_with_bhim/QuantModels/market_data/processed/options/alphavantage/_fetch_status/status_<YYYY-MM-DD>.parquet`

What it tells you:
- Final fetch status per ticker-date, attempts, error type/message, HTTP code, timestamps.

## Step100 Date Manifests
- `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/data/backtests/reports/backfill_step100/<YYYY-MM-DD>/manifest.json`

What it tells you:
- Requested tickers, Step97 config and pass A/B result, status summary, gate decision, step exit codes.

## Phase 6m Diagnostics (Current Main Run)
Folder:
- `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/data/backtests/reports/phase_6m/diagnostics_gamma_coverage_v4_step98_placeholders/`

Key files:
- `reason_counts.csv`
- `coverage_thresholds.csv`
- `reason_x_layer_crosstab.csv`
- `step99_layer_diagnostics.csv`
- `core_missing_step99_missing_fields.csv`
- `missing_chain_rootcause.csv`
- `missing_chain_raw_type_target.csv`
- `missing_chain_raw_type_anyhhmm.csv`

## Maturity Panels
- `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/data/backtests/reports/phase_6m/maturity_panel_6m_v4_step98_placeholders.parquet`
- Prior panel versions retained in same folder for comparison.

## Coverage Summaries (Legacy/Variant Runs)
- Multiple `coverage_summary.csv` files under:
  - `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/data/backtests/reports/phase_6m/`
  - subfolders such as `phase_relaxed*`, `gamma_eligible*`, `*_min50`, etc.

Recommendation:
- Treat `phase_6m/diagnostics_gamma_coverage_v4_step98_placeholders/` + Step100 manifests as current source of truth.

## Gravity Phase Artifacts (Step110)
Default folder:
- `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/data/backtests/reports/gravity_phase/`

Core files:
- `gravity_phase_panel_20d.parquet` (one row per `signal_id x day_idx`)
- `gravity_signal_summary.csv` (MFE/MDD/peak labels + completeness)
- `gravity_avg_paths_long.csv`
- `gravity_avg_paths_short.csv`
- `gravity_regression_daily.csv`
- `gravity_regression_event.csv`
- `gravity_sanity_failures.csv`
- `event_day_deltas.csv`
- `gravity_run_metadata.json`

Smoke-test folder currently used:
- `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/data/backtests/reports/gravity_phase_smoke/`
