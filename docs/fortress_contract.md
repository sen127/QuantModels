# Fortress Contract

## Canonical Database
`market_data/warehouse/QuantModels.db`

## Authorized Tables & Views

### 1. Daily Equities
- **Table**: `md_ohlcv_daily`
- **View (Default)**: `md_ohlcv_daily_default`
- **Grain**: instrument_id, session_date

### 2. Intraday 15-Min OHLCV
- **Table**: `md_ohlcv_15m_hot`
- **Grain**: instrument_id, bar_start_ts, bar_interval, adjustment_type, session_type
- **Window**: Last 60 trading days (approx)

### 3. Fundamentals (PIT-Safe)
- **Table**: `md_fundamentals_pit`
- **View (Default)**: `md_fundamentals_default`
- **Grain**: instrument_id, dataset_id, asof_date, knowledge_ts

### 4. Options
- **Table**: `md_options_eod_daily`
- **View (Default)**: `md_options_default`
- **Grain**: instrument_id, session_date

### 5. Events
- **Table**: `md_events`
- **Grain**: event_id, event_type, event_ts, knowledge_ts

## Consumption Rule
Models and features must query `*_default` views to ensure data quality and Point-In-Time integrity.
