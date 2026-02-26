# LeapFrog

Short summary of the model in plain English.

**Goal**
Describe the edge this model is trying to capture.

**Pipeline (high level)**
- Step 1: 
- Step 2: 
- Step 3: 

**Where to look**
- `LeapFrog/docs/`
- `LeapFrog/docs/data_structure.md` (canonical storage contract)
- `LeapFrog/scripts/`
- `LeapFrog/scripts/SCRIPT_INDEX.md` (live vs research/backtest script map)
- `docs/universal_data_spec.md` (repo-wide data layout)

**Data layout**
- `data/raw/` raw pulls and downloads
- `data/processed/` feature tables and cleaned data
- `data/outputs/` operational step handoff files (`step##_latest.parquet`)
- `data/tape/` append-only machine tape (`step##.parquet`)
- `data/signals/` rolling signal history
- `data/snapshots/` optional point-in-time state (disabled by default for live steps)
- `data/trades/` executed trades and performance
- `data/live/` reserved for live broker/runtime state
- `data/archive/` historical snapshots
- `data/cache/` intermediate caches
- `data/backtests/` all backtest/research/history artifacts
- `data/research/` live-facing research config (e.g., production rule set)
