# LeapFrog Schemas (v1 stubs)

## event_raw.parquet
Required columns:
- event_id (string, unique)
- source (SEC, INDEX, ETF)
- source_ref (url or accession)
- ticker (string or null until resolved)
- cik (optional)
- form_type (SEC only)
- headline (string)
- filed_at_utc (timestamp)
- raw_text (string, optional)
- keyword_hits (list/string)
- status (NEW/SKIP)
- skip_reason (nullable)

## event_table.parquet
Required columns:
- event_id
- ticker
- event_type (INDEX_ADD, INDEX_DROP, FOLLOW_ON, ATM_PRICED, ASR, BUYBACK_ACCEL, TENDER, MNA, ETF_REBAL)
- announce_date (date)
- effective_date (date, nullable)
- event_direction (BUY_FLOW/SELL_FLOW/MIXED)
- expected_flow_window_bdays (int)
- strength_score (0-100)
- confidence (HIGH/MED/LOW)
- parsed (json: offering_price, shares, proceeds, underwriters, tender_price, etc.)

## event_signals_today.csv
Required columns:
- ticker
- event_id
- side (LONG/SHORT)
- entry_model (PULLBACK_VWAP, BREAK_DAY1, CLOSE_CONFIRM, MEAN_REVERT)
- entry_level
- stop_level
- target1
- target2
- time_stop_bdays
- size_mult
- notes (reason codes)

## event_orders.csv
Required columns:
- ticker
- side
- order_type (LIMIT/STOP_LIMIT)
- qty (or notional)
- entry_level
- stop_level
- tif
- event_id

## event_state.parquet
Required columns:
- event_id
- status (NEW, PARSED, CLASSIFIED, SIGNALLED, SKIPPED)
- last_updated_utc
- reason_code (nullable)
