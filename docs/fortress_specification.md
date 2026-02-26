# DuckDB Fortress Specification

## Overview
The QuantModels Fortress is a unified DuckDB-based market data warehouse. It enforces strict data quality, uniqueness, and completeness standards.

## Database Location
- Canonical DB: `market_data/warehouse/QuantModels.db`

## Primary Tables
- `md_ohlcv_daily`: Daily adjusted price data.
- `dim_instrument`: Master list of tickers and metadata.
- `dim_calendar`: US Equity trading session calendar (including holidays).
- `dim_universe_price`: Registry of tickers belonging to the canonical trading universe.
- `_meta_fill_policy`: Governance for data sourcing and backfill priority.
- `_meta_backfill_queue`: Bounded queue for automated gap filling.

## Constraints & Standards
- **Uniqueness**: 
  - `md_ohlcv_daily`: Key `(instrument_id, session_date)` must be unique.
  - **Convention**: All price data is currently split-adjusted (SPLIT_ADJ).
- **Data Quality (DQ)**:
  - `high >= greatest(open, close)`
  - `low <= least(open, close)`
  - `volume >= 0`
  - All price fields must be non-null.
- **Canonical Consumption**:
  - Always query `md_ohlcv_daily_default`. This view excludes historical physics violations quarantined in `_meta_dq_violations_prices`.

## Future Schema Evolution
- **Adjustment Type**: Future migration will add an `adjustment_type` column.
- **Primary Key**: Upon migration, the primary key will evolve to `(instrument_id, session_date, adjustment_type)`.

## Operational Scripts
- `scripts/gap_sweep_prices.py`: Detects gaps and enqueues backfill items.
- `scripts/backfill_prices_av.py`: Safe Alpha Vantage backfill engine.
- `scripts/run_fortress_checks.py`: Comprehensive acceptance test suite.

## How to Verify
Run the acceptance checks:
```bash
python3 scripts/run_fortress_checks.py
```
A system is "Fortress-Ready" only if duplicate keys = 0 and hard DQ violations = 0 in the canonical tables.
