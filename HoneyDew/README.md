# HoneyDew Quant Pipeline

## Data Architecture (Human-First)

### 1. `HoneyDew/data/outputs/` (Active Workspace)
- **`core/`**: CSV files from the most recent **Evening Run** (Steps 1-7). These stay here for 24 hours until the next evening run wipes them. Use these for your daily setup.
- **`sniper/YYYY-MM-DD/HHMM/`**: CSV files from every **15-minute Intraday Run**. These accumulate throughout the day so you can track signal changes.
- **`run_manifest_latest.json`**: A single file showing the status of the last run.

### 2. `HoneyDew/data/archive/runs/YYYY-MM-DD/HHMM/` (The Vault)
- This is the **Permanent Point-in-Time History**.
- Every file generated in a run is copied here and **converted to Parquet** to save space.
- Partitioned by Date then Time for easy navigation.

### 3. `HoneyDew/data/live/` (Execution State)
- **`step114/`**: Active positions and decision tape for the live sniper model.

### 4. `HoneyDew/data/reports/` (Analysis)
- Reserved for P&L reports, performance analytics, and custom studies (e.g., Step 10+).

---

## Script Organization

### Production Pipeline (`HoneyDew/scripts/`)
- `step1_...` to `step7_...`: Core nightly ATS and volume anomaly models.
- `step97_...` to `step114_...`: Intraday sniper options and gamma models.
- `run_all.sh`: The master orchestrator.

### Backtesting & Research (`HoneyDew/scripts/backtest/`)
- Contains all simulation scripts, factor studies, and legacy post-trade analytics.
