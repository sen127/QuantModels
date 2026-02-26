# Fortress Data Gaps and Decisions

## 1. Intraday 15-Minute OHLCV
- **Status**: Missing. No 15-min tables or views exist in `QuantModels.db`.
- **Decision**: **Daily-only fortress**.
- **Reasoning**: To maintain a compact and high-integrity single source of truth, intraday data is excluded from the primary canonical warehouse. If needed, a separate `QuantModels_Intraday.db` should be scaffolded to avoid DuckDB bloat.

## 2. Live Options Surface Snapshots
- **Status**: Missing (0 rows in `md_options_surface`).
- **Decision**: **Marked out of scope**.
- **Reasoning**: Historical options surfaces are provided via the WRDS views (`vw_wrds_options_surface`). Live snapshot ingestion is not yet operational and is deferred to a future development phase.

## 3. Fundamentals History
- **Status**: Limited (1 ingestion day observed).
- **Decision**: **Historical backfill required**.
- **Reasoning**: Current data represents a single point-in-time snapshot. `scripts/backfill_fundamentals_av.py` has been scaffolded to address this gap.
