# LeapFrog Script Index

## Live Pipeline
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

## Backtest / Historical Execution
- Physical location:
  - `scripts/research/backtests/backtest_run.py`
  - `scripts/research/backtests/07_run_history.py`
- Compatibility wrappers retained at root:
  - `scripts/backtest_run.py`
  - `scripts/07_run_history.py`

## Research Analysis
- `scripts/research/01_enrich_events.py`
- `scripts/research/02_grid_runner.py`
- `scripts/research/03_plot_paths.py`
- `scripts/research/04_analyze_factors.py`

## Notes
- Runtime chain uses `data/outputs/*_latest.parquet` as handoff files.
- Machine history is append-only in `data/tape/*.parquet`.
- Backtest artifacts are centralized in `data/backtests/*`.
- `data/reports` is deprecated for runtime latest copies.
