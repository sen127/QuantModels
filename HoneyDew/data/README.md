# HoneyDew Data Layout (Canonical)

This folder uses canonical paths only (no compatibility symlink aliases).

## Canonical now
- Shared vendor raw: `/Users/bhimmishra/code_with_bhim/QuantModels/market_data/raw/...`
- Shared vendor processed: `/Users/bhimmishra/code_with_bhim/QuantModels/market_data/processed/...`
- HoneyDew model transforms: `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/data/processed/...`
- HoneyDew model-native raw inputs only (non-vendor): `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/data/raw/...`
- Machine latest artifacts: `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/data/outputs/...`
- Human latest reports: `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/data/reports/...`
- Append-only model history: `signals/`, `tape/`, `snapshots/`, `trades/`, `live/`

## Legacy folder note
- `raw/ohlcv_raw` is legacy local artifact storage.
- New Step2 runs do not write to `raw/ohlcv_raw` unless `--write-legacy-ohlcv-raw` is explicitly passed.
