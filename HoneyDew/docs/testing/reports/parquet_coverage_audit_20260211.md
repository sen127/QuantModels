# HoneyDew Parquet Coverage Audit (2026-02-11)

## Scope
- Verify machine-history parquet coverage for Step1-5 core pipeline and enrichment.
- Confirm active CSV folders are latest-view only.

## Verified Canonical Parquet Stores

1. Step5 universe history (canonical signal history)
- Path: `HoneyDew/data/signals/step5_universe_history.parquet`
- Rows: `23,276`
- Unique `signal_key`: `23,276`
- Signal date range: `2025-05-02` to `2026-02-05`

2. Step5b enriched history (canonical enrichment history)
- Path: `HoneyDew/data/signals/step5b_enriched_history.parquet`
- Rows: `23,276`
- Unique `signal_key`: `23,276`
- Join integrity vs Step5 universe:
  - Missing in enriched: `0`
  - Extra in enriched: `0`

3. Step1 weekly history (canonical parquet copies for machine use)
- Path: `HoneyDew/data/signals/step1_weekly_agg_history_T1.parquet`
  - Rows: `50,343`
  - Week range: `2025-02-03` to `2026-01-12`
- Path: `HoneyDew/data/signals/step1_weekly_agg_history_T2.parquet`
  - Rows: `258,687`
  - Week range: `2025-02-03` to `2025-12-29`

4. Step99 machine snapshots/tapes
- Root: `HoneyDew/data/gates/step99/`
- Day folders detected: `55`
- Date range: `2025-09-15` to `2026-02-09`
- Step114 now consumes `latest_snap.parquet` for live mode.

## Active View Policy (Human Read)

- `HoneyDew/data/outputs` and `HoneyDew/data/reports` root are pruned to latest-view files only.
- Old root-level CSV snapshots are archived under:
  - `HoneyDew/data/archive/active_view_prune/`

## Important Note on Enrichment Fields

Current Step5b canonical enrichment includes fundamentals/ownership (e.g., `beta`, `market_cap`, `short_pct_float`) and conviction scoring.

It does **not** currently include dedicated columns for:
- RSI
- Relative volume
- SMA200 / SMA slope
- Sentiment score

Those can be added as a separate Step5b enrichment extension if required.
