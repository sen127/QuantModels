# Universal Model Architecture Spec (v2.0)

All models in this repository (HoneyDew, LeapFrog, etc.) MUST adhere to this file and data structure.

## 1. Directory Structure
Each model folder (e.g., `LeapFrog/`) should look like this:
- `config/` : YAML/JSON configurations.
- `data/` : Local data storage (see Data Hierarchy below).
- `docs/` : Model-specific documentation.
- `logs/` : Execution logs.
- `scripts/` : Production pipeline scripts (Step 1, Step 2, etc.)
- `scripts/backtest/` : Research, simulations, and legacy code.

## 2. Data Hierarchy (The "Clean" Pattern)

### A. Production Workspace (`data/outputs/`)
- **`core/`**: Latest nightly/evening results. **Format: CSV**. Machines read/write here. Overwritten every 24 hours.
- **`sniper/YYYY-MM-DD/HHMM/`**: Intraday run results. **Format: CSV**. Accumulates throughout the day.

### B. The History Vault (`data/archive/runs/`)
- Path: `YYYY-MM-DD/HHMM/`
- Every file from a run is copied here and **Converted to Parquet**.
- This is the point-in-time snapshot of the model's brain.

### C. The Master Database (`data/tape/`)
- Path: `step_name.parquet`
- Cumulative, appended history of all signals/results. Used for long-term backtesting.

### D. Human Analytics (`data/reports/`)
- ONLY for P&L, risk reports, and post-trade analytics. No script mirrors.

## 3. Orchestration Rules
- Scripts should default to reading/writing CSVs in `data/outputs/core` or `data/outputs/sniper`.
- The orchestrator (`run_all.sh` or `run_all.py`) is responsible for:
  1. Cleanup of `core/` at the start of a daily cycle.
  2. Copying to `archive/runs/`.
  3. Running the CSV -> Parquet converter on the archive.
