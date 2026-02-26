# Universal Quant Model File Structure Specification (v3, repo-compatible)

## Scope
- Defines folder structure, naming conventions, responsibilities, retention, and write modes.
- No column rules. No schema constraints. No overreach.

---

## 1. Global market_data (shared vendor data)
Root: /Users/bhimmishra/code_with_bhim/QuantModels/market_data

### 1.1 Raw vendor data
Path:
- market_data/raw/<datatype>/<vendor>/...

Examples:
- /Users/bhimmishra/code_with_bhim/QuantModels/market_data/raw/ohlcv_daily/tiingo/by_ticker/AAPL.parquet
- /Users/bhimmishra/code_with_bhim/QuantModels/market_data/raw/ohlcv_intraday/tiingo/2026-02-08/ohlcv_15min.parquet
- /Users/bhimmishra/code_with_bhim/QuantModels/market_data/raw/options/questrade/2026-02-08/AAPL.json
- /Users/bhimmishra/code_with_bhim/QuantModels/market_data/raw/ats/finra/T1_2026-02-08.parquet
- /Users/bhimmishra/code_with_bhim/QuantModels/market_data/raw/sec/company_tickers.json

Rules:
- Append-only or date-partitioned.
- Never overwritten.
- Stored exactly as delivered by provider.
- Zero transformation.
- New vendor raw writes must go to `market_data/raw/...` (not model-local duplicates).

Canonical partitions:
- Options raw: `market_data/raw/options/<vendor>/<YYYY-MM-DD>/<TICKER>.json`
- Daily OHLCV raw: `market_data/raw/ohlcv_daily/<vendor>/by_ticker/<TICKER>.parquet`

### 1.2 Processed vendor data
Path:
- market_data/processed/<datatype>/<vendor>/...

Examples:
- /Users/bhimmishra/code_with_bhim/QuantModels/market_data/processed/ohlcv_daily/tiingo/clean/AAPL.parquet
- /Users/bhimmishra/code_with_bhim/QuantModels/market_data/processed/options/questrade/2026-02-08_gex.parquet
- /Users/bhimmishra/code_with_bhim/QuantModels/market_data/processed/mappings/factset/factset_id_map.parquet
- /Users/bhimmishra/code_with_bhim/QuantModels/market_data/processed/statistics/market_cap_daily.parquet

Rules:
- Cleaned, merged, or derived from raw.
- Overwrite allowed.
- Used to reduce vendor load and reuse heavy transforms.
- Shared provider transforms should stay in `market_data/processed/...` so all models reuse one copy.

### Compatibility note
- Any remaining top-level market_data legacy folders should be migrated into `market_data/raw/...` or `market_data/processed/...`.
- Do not introduce new top-level dataset roots outside `raw/` and `processed/`.

---

## 2. Model root layout (each model)
Example: /Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew

Standard:
- config/
- scripts/
- data/
- logs/
- docs/
- notebooks/
- models/ (optional, can be empty)

No extra nesting. Each model folder is the root.

---

## 3. Model data layout
Path: /Users/bhimmishra/code_with_bhim/QuantModels/<ModelName>/data

Standard folders:
- raw/
- processed/
- outputs/
- signals/
- tape/
- snapshots/
- trades/
- live/
- reports/
- cache/
- archive/
- backtests/ (if used)
- results/ (if used)

### 3.1 raw/
Purpose: model-specific raw inputs only (rare, non-vendor).
Examples: broker CSV drops, manually imported one-off files, ad-hoc analyst inputs.
Not allowed: vendor feeds that belong in `market_data/raw/...`.
Write mode: append only.

### 3.2 processed/
Purpose: model-specific intermediate transforms.
Write mode: overwrite allowed.

### 3.3 outputs/
Purpose: machine-friendly latest artifacts.
Write mode: overwrite.

### 3.4 reports/
Purpose: human-readable latest CSVs.
Write mode: overwrite.

### 3.5 signals/
Purpose: rolling signal history.
Write mode: append only (parquet).

### 3.6 tape/
Purpose: append-only audit trail by step/run.
Write mode: append only (partitioned).

### 3.7 snapshots/
Purpose: full state captures per timestamp.
Write mode: append only.

### 3.8 trades/
Purpose: fills, executions, performance.
Write mode: append only.

### 3.9 live/
Purpose: broker snapshots and live holdings.
Write mode: append only.

### 3.10 cache/
Purpose: helper caches.
Write mode: overwrite.

### 3.11 archive/
Purpose: deprecated runs or legacy files.
Write mode: manual.

### 3.12 HoneyDew canonical paths
Canonical (going forward):
- Shared vendor raw: `market_data/raw/...`
- Shared vendor processed: `market_data/processed/...`
- Model-specific transforms: `HoneyDew/data/processed/...`

Legacy note:
- `HoneyDew/data/raw/ohlcv_raw` has been consolidated into `market_data/raw/ohlcv_daily`. New runs read from `market_data` caches.

---

## 4. Naming conventions (strict)
- Daily files: {prefix}_{YYYY-MM-DD}.parquet
- Intraday files: {prefix}_{YYYY-MM-DD_HHMM}.parquet
- Date partitions: dt=YYYY-MM-DD
- Snapshots: stepXX_{YYYY-MM-DD_HHMM}.parquet
- Latest pointers:
- stepXX_latest.parquet for machine
- stepXX_latest.csv for human

### Step naming
- Use step05, step06, step07 style across all models.

---

## 5. Step output behavior (all models)
Every pipeline step produces:

1. Human CSV (latest only)
- Path: data/reports/stepXX_latest.csv
- Mode: overwrite every run

2. Append-only tape
- Path: data/tape/stepXX/dt=YYYY-MM-DD.parquet
- Mode: append every run

3. Snapshot
- Path: data/snapshots/dt=YYYY-MM-DD/stepXX_YYYY-MM-DD_HHMM.parquet
- Mode: append every run

4. Signal history (if applicable)
- Path: data/signals/stepXX_history.parquet
- Mode: append

### HoneyDew safety clause
- HoneyDew is live and operational.
- Do not create parallel duplicate writes when a canonical path already exists.
- Use canonical paths directly in scripts; avoid cosmetic alias folders.

---

## 6. Run manifest (lightweight provenance)
Each run writes one JSON manifest.

Location (standard):
- data/outputs/run_manifest_YYYY-MM-DD_HHMM.json

Minimal keys:
- run_id
- asof_ts
- model
- step
- git_commit
- config_hash
- inputs (list of source paths)
- outputs (list of output paths)

---

## 7. Retention (env-driven, 365 days default)
Set in /Users/bhimmishra/code_with_bhim/QuantModels/.env

Suggested variables:
- QM_RETENTION_DAYS_RAW=365
- QM_RETENTION_DAYS_PROCESSED=365
- QM_RETENTION_DAYS_SIGNALS=365
- QM_RETENTION_DAYS_TAPE=365
- QM_RETENTION_DAYS_SNAPSHOTS=365
- QM_RETENTION_DAYS_TRADES=365
- QM_RETENTION_DAYS_LIVE=365
- QM_RETENTION_DAYS_REPORTS=365
- QM_RETENTION_DAYS_LOGS=365
- QM_RETENTION_DAYS_CACHE=365
- QM_RETENTION_DAYS_ARCHIVE=365

Notes:
- Retention applies to append-only stores.
- Overwrite-only folders are not governed by retention.

---

## 8. Overwrite vs append (summary)

| Folder | Purpose | Write mode |
| --- | --- | --- |
| market_data/raw | vendor raw | append |
| market_data/processed | cleaned vendor | overwrite |
| data/raw | model-native raw only (non-vendor) | append |
| data/processed | model transforms | overwrite |
| data/outputs | machine latest | overwrite |
| data/reports | human latest | overwrite |
| data/signals | history | append |
| data/tape | audit log | append |
| data/snapshots | full state | append |
| data/trades | executions | append |
| data/live | broker snapshots | append |
| data/cache | helpers | overwrite |
| data/archive | legacy | manual |

## 9. Redundancy guardrails
- One dataset, one canonical write location.
- Vendor raw belongs only in `market_data/raw/...`.
- HoneyDew OHLCV is now centrally managed in `market_data/raw/ohlcv_daily`. Avoid creating local duplicates.
