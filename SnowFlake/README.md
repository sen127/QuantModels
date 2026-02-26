# SnowFlake

SnowFlake is a pre-announcement biotech anticipation model. It targets the 10–18 trading day window before a known FDA catalyst, capturing drift, volatility expansion, and positive skew without holding through the decision.

**What it does**
- Builds a biotech universe with known catalyst windows.
- Requires real volatility expansion and positive drift.
- Scores candidates on drift, vol, skew, and positioning stress.
- Generates signals, backtests, and simple reports.

**Core rules (short version)**
- Only enter when 10–18 days to the decision date.
- Do not hold through the event (hard exit when days_to_T0 ≤ 3).
- Vol expansion and positive drift are required gates.

**Pipeline (high level)**
- 01: Ingest OHLCV and catalyst calendar.
- 02: Clean and align data.
- 03: Build features (drift, vol, skew, positioning).
- 04: Apply gates and score signals.
- 05: Backtest.
- 06: Report.

**Where to look**
- `SnowFlake/docs/blueprint/blueprint.md`
- `SnowFlake/docs/blueprint/scoting_engine.md`
- `SnowFlake/docs/blueprint/file_structure.md`
- `docs/universal_data_spec.md` (repo-wide data layout)

**Key scripts**
- `SnowFlake/scripts/01_ingest_all.py`
- `SnowFlake/scripts/02_clean_build.py`
- `SnowFlake/scripts/03_feature_store.py`
- `SnowFlake/scripts/04_score_signals.py`
- `SnowFlake/scripts/05_backtest.py`
- `SnowFlake/scripts/06_report.py`

**Outputs**
- Signals in `SnowFlake/data/signals/` and reports in `SnowFlake/data/reports/`.
