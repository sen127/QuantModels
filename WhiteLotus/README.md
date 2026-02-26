# WhiteLotus

WhiteLotus is an institutional flow intelligence model. It looks for pre-price signals in options activity and cross-asset behavior, then turns them into scored trade setups. It is designed to complement HoneyDew without overlapping it.

**What it does**
- Scans options chains for unusual open interest and volume.
- Filters for tradable names and avoids near-term earnings noise.
- Adds cross-asset context (SPY, VIX, HYG, LQD).
- Checks volatility structure for stress and expansion.
- Scores signals and produces trade setups.

**Pipeline (high level)**
- Step 0a/0b: Build and prefilter the universe.
- Step 00: Download options for candidates.
- Step 01: Options anomaly scan.
- Step 02: Price and tradability filter.
- Step 03: Cross-asset regime pull.
- Step 04: Volatility structure features.
- Step 05: Dark vs lit divergence (optional).
- Step 06: Scoring and direction engine.
- Step 07: Trade signals.
- Step 08: Backtest.

**Where to look**
- `WhiteLotus/docs/blueprint/blueprint.md`
- `WhiteLotus/docs/blueprint/runbook.md`
- `docs/universal_data_spec.md` (repo-wide data layout)

**Key scripts**
- `WhiteLotus/scripts/wl_01_options_scan.py`
- `WhiteLotus/scripts/wl_02_prices_for_candidates.py`
- `WhiteLotus/scripts/wl_03_cross_asset_pull.py`
- `WhiteLotus/scripts/wl_04_vol_structure.py`
- `WhiteLotus/scripts/wl_05_dark_vs_lit.py`
- `WhiteLotus/scripts/wl_06_score.py`
- `WhiteLotus/scripts/wl_07_signals.py`
- `WhiteLotus/scripts/wl_08_backtest.py`

**Outputs**
- Candidate sets in `WhiteLotus/data/processed/candidates/`.
- Model features/signals in `WhiteLotus/data/processed/features/`.
- Shared options raw/processed snapshots in `market_data/raw/options/` and `market_data/processed/options/`.
