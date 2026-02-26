Based on the comprehensive architectural deep dive and migration master plan from docs/changelog/2026/2026-02-13.md,
  here is the detailed action plan and summary for the QuantModels Unified Data Warehouse.


  Executive Summary
  The objective is to consolidate all disparate data sources (market data, model signals, execution logs) into a single
  DuckDB-based Unified Data Warehouse located at market_data/warehouse/QuantModels.db. The architecture shifts away from
  ticker-based files to an instrument-ID-based relational model, implementing Canonical vs. Raw separation to ensure data
  integrity, auditability, and point-in-time safety for backtesting.

  ---

  1. Unified Database Inventory (Tables List)

  The warehouse uses a strict prefixing convention to separate concerns:



  ┌───────────┬────────────┬────────────────────────────────────────────────────────────┐
  │ Namespace │ Category   │ Purpose                                                    │
  ├───────────┼────────────┼────────────────────────────────────────────────────────────┤
  │ `dim_`      │ Dimensions │ Stable lookup tables (Instruments, Calendar, Providers).   │
  │ `md_`       │ Canonical  │ The Source of Truth used by models. One row per key.       │
  │ `raw_`      │ Landing    │ Immutable, vendor-specific data as received (Audit trail). │
  │ `stg_`      │ Staging    │ Temporary workspace for normalization and DQ checks.       │
  │ `hd_`       │ HoneyDew   │ Logs, signals, and execution state from HoneyDew.          │
  │ `lf_`       │ LeapFrog   │ Logs and signals from LeapFrog.                            │
  │ `_meta_`      │ Governance │ Metadata, lineage, quality rules, and backfill queues.     │
  └───────────┴────────────┴────────────────────────────────────────────────────────────┘



  A. Core Dimension Tables
   * dim_instrument: Security Master mapping (SCD Type 2: valid_from, valid_to).
   * dim_calendar: Trading day calendar.
   * dim_provider: Vendor priority and metadata (TIINGO, YAHOO, AV, WRDS).
   * dim_dataset: Inventory of managed datasets (e.g., md_ohlcv_daily).


  B. Canonical Market Data (`md_`)
   * md_ohlcv_daily: Daily bars (Key: instrument_id, session_date, adjustment_type).
   * md_ohlcv_15min: View unifying Hot (DuckDB) and Cold (Compacted Parquet).
   * md_fundamentals: PIT-safe fundamentals (Key: asof_date + knowledge_ts).
   * md_options_gex / md_options_surface: Timestamped snapshots of options positioning.
   * md_ats_history: Weekly dark pool (ATS) activity.
   * md_corporate_actions: Log of splits and dividends.
   * md_snapshot_context: Unified "state of the world" at any specific run time.


  C. Governance & Ops (`_meta_`)
   * _meta_fill_policy: Rules for provider fallback.
   * _meta_backfill_queue: To-do list for missing/bad data.
   * _meta_gap_report / _meta_gap_detail: Completeness tracking and gap classification.
   * _meta_dq_rules / _meta_dq_violations: Quality gates (Hard vs. Soft).

  ---

  2. Strategic Action Plan


  Phase 1: Foundation & Skeleton (Completed/In-Progress)
   * [x] Create QuantModels.db.
   * [x] Bootstrap dim_instrument from md_security_master_equities.csv.
   * [x] Populate dim_calendar and dim_provider.
   * [x] Seed _meta_fill_policy and _meta_dq_rules.
   * Next: Verify exchange field normalization (fix numeric codes to strings like NASDAQ/NYSE).


  Phase 2: Historical Ingestion (Priority Focus)
   * Step 2A: Daily OHLCV Scale-up
       * Load all historical Tiingo/Yahoo/AV data into raw_ landing tables.
       * Implement staging mapping (stg_ohlcv_daily) with SCD2 logic.
       * Enforce Hard DQ Gates (e.g., high >= max(open, close)).
       * Generate _meta_gap_report to identify missing instrument-days.
   * Step 2B: Fundamentals (PIT Safety)
       * Ingest FactSet/AV/YF into raw_ payloads.
       * Extract canonical metrics into md_fundamentals using mandatory knowledge_ts.
   * Step 2C: Options Snapshots
       * Migrate Sniper outputs to md_options_gex and md_options_surface.
       * Key everything by snapshot_ts (no 15-min bars, just snapshots).


  Phase 3: Backfill & Maintenance
   * [ ] Activate _meta_backfill_queue engine.
   * [ ] Use secondary providers (Yahoo/WRDS) to fill gaps in Tiingo primary data.
   * [ ] Implement monthly compaction for md_ohlcv_15min_cold parquet files.


  Phase 4: Operational Integration
   * [ ] Update HoneyDew and LeapFrog scripts to read from md_ohlcv_daily and md_snapshot_context.
   * [ ] Replace Step 114 CSV truncation with File Rotation (decision_tape_YYYYMMDD.csv).
   * [ ] Set up nightly Cron jobs for Ingest -> Gap Sweep -> Backfill.

  ---


  3. Key Governance Rules (The "Hard Rules")
   1. Ticker is NOT a Primary Key: Always join on instrument_id.
   2. No Overwrites: Canonical merges only insert missing keys or replace HARD_BAD data.
   3. Point-In-Time (PIT) Only: Backtests must filter by knowledge_ts <= backtest_ts.
   4. Raw is Immutable: Never modify raw_ tables; rebuild canonical from raw if logic changes.
   5. Audit Trail: Every row in md_ must have provider_used, fill_status, and ingested_at.


  4. Existing Implementation Artifacts
   * utilities/warehouse_create_schema.sql: DDL for all tables.
   * utilities/warehouse_phase1_bootstrap.py: Initial setup of dims and meta.
   * utilities/warehouse_phase2_ohlcv_load.py: Logic for daily price ingestion.
   * utilities/warehouse_step4_snapshot_context.py: Builder for the unified run-time state.

  ---

  Part 1: The Complete Table Inventory (Database Schema)

  The warehouse is a single DuckDB file: market_data/warehouse/QuantModels.db.


  1.1 Dimension Tables (`dim_`)
  Small, stable lookup tables. These are the "glue" for all joins.



  ┌─────────┬────────┬────────────────────────────────────────────────────────┬─────────────────────────────────────────┐
  │ Table … │ Prima… │ Critical Columns                                       │ Logic / Source                          │
  ├─────────┼────────┼────────────────────────────────────────────────────────┼─────────────────────────────────────────┤
  │ **`dim… │ `inst… │ ticker, exchange, valid_from, valid_to, is_active, `ven… │ SCD Type 2. Handles ticker changes (e.…
  │
  │ **`dim… │ `sess… │ is_trading_day, is_half_day, exchange_mic                  │ Populated for 10 years back and 10
  yea… │
  │ **`dim… │ `prov… │ tier (1=Primary, 2=Backup), priority, enabled          │ Controls which vendor wins during the … │
  │ **`dim… │ `data… │ grain (Daily/15min), key_schema, description           │ Registry of all md_ tables (e.g., `md_oh…
  │
  └─────────┴────────┴────────────────────────────────────────────────────────┴─────────────────────────────────────────┘

  1.2 Canonical Market Data (`md_`)
  The "Clean Room" tables. These are the ONLY tables your models query.



  ┌───────────────┬────────────────────────────┬───────────────────────────────┬────────────────────────────────────────┐
  │ Table Name    │ Grain / Key                │ Data Columns                  │ Lineage Columns (Audit)                │
  ├───────────────┼────────────────────────────┼───────────────────────────────┼────────────────────────────────────────┤
  │ `md_ohlcv_daily`  │ instrument_id, `session_dat… │ open, high, low, close, `vol… │ provider_used, fill_status,
  ingested_at… │
  │ **`md_ohlcv_15… │ instrument_id, bar_start_ts  │ open, high, low, close, `vol… │ Last 60 days only. Stored in DuckDB.
  │
  │ **`md_fundam… │ instrument_id, asof_date, `… │ mkt_cap, pe, float_shares, `in… │ Point-In-Time. knowledge_ts prevents
  … │
  │ `md_options_gex`  │ instrument_id, snapshot_ts   │ call_wall, put_wall, net_gex, … │ Snapshots from Sniper runs.
  │
  │ **`md_corpor… │ instrument_id, ex_date       │ action_type (Split/Div), `ra… │ Explains price jumps; used for adjust…
  │
  └───────────────┴────────────────────────────┴───────────────────────────────┴────────────────────────────────────────┘

  1.3 Metadata & Governance (`_meta_`)
  The "Operating System" that manages the data.


   * `_meta_fill_policy`: Rules per dataset (e.g., "For md_ohlcv_daily, try Tiingo first, then WRDS, then Yahoo").
   * `_meta_backfill_queue`: Tracks specific gaps (e.g., "Ticker AAPL is missing prices for 2026-02-10").
   * `_meta_gap_report`: Daily summary of coverage (e.g., "SPY coverage is 100%, TSLA is 94%").
   * `_meta_dq_violations`: Log of failed data (e.g., "High < Low for MSFT on 2026-02-12").
   * `_meta_ingest_state`: High-water marks for every source file to prevent double-ingestion.

  ---

  2. The Data Pipeline (How a Row is Born)

  This 4-step process replaces "just appending to a CSV."


   1. LANDING (`raw_`):
       * Ingest the file (CSV/JSON/Parquet) exactly as it is into a raw_ohlcv_daily_tiingo table.
       * Add payload_hash and ingested_at. Never delete these.
   2. STAGING (`stg_`):
       * Run a query to join raw_ data with dim_instrument to get the instrument_id.
       * Apply Hard Data Quality (DQ) Gates: If Low > High or Price < 0, flag it as HARD_BAD.
   3. CANONICAL MERGE (`md_`):
       * INSERT into the md_ table only if the key doesn't exist.
       * If it does exist, only overwrite if the existing row is HARD_BAD and the new row is GOOD.
       * Tag the row as fill_status = 'PRIMARY'.
   4. GAP ANALYSIS:
       * Compare md_ohlcv_daily against dim_calendar.
       * Any missing date for an active ticker gets pushed to _meta_backfill_queue.
       * A separate job triggers a Yahoo/WRDS pull for just those specific gaps, tagged as fill_status = 'FILLED'.

  ---

  3. Detailed Execution Roadmap (Phases)


  Phase 1: Skeleton & Master Data (Current Focus)
   * Task 1.1: Deploy DDL script to create all dim_, md_, and _meta_ tables.
   * Task 1.2: Populate dim_instrument using md_security_master_equities.csv.
       * Correction needed: Convert exchange from float (19.0) to String (NASDAQ).
   * Task 1.3: Seed _meta_fill_policy with your provider priorities.


  Phase 2: The "Grand Sweep" (Historical Load)
   * Task 2.1 (Prices): Load all 23M+ rows of Tiingo history.
       * Rule: Use deterministic dedupe (Order by: adj_close IS NOT NULL DESC, ingested_at DESC, volume DESC).
   * Task 2.2 (Fundamentals): Load FactSet/Tiingo fundamentals.
       * Constraint: Must include knowledge_ts (the time you actually received the data) for backtesting.
   * Task 2.3 (Options): Migrate all Sniper GEX/Surface snapshots into md_options_gex.


  Phase 3: Operational Cutover
   * Task 3.1 (HoneyDew): Update Step 114 to stop truncating decision_tape.csv.
       * New Logic: Append to hd_s114_tape_raw in DuckDB directly.
   * Task 3.2 (LeapFrog): Update Step 03/05 to join against md_ohlcv_daily via instrument_id.
   * Task 3.3 (Automation): Set up the nightly "Gap Sweep" job to auto-queue missing history.

  ---

  4. Summary of Improvements (What this fixes)


   1. Ticker Survival: If a company changes tickers, your backtest won't break because we join on instrument_id.
   2. Point-In-Time Truth: You can't "cheat" in backtests by using fundamental data that wasn't actually released yet
      (enforced by knowledge_ts).
   3. No More Vendor Soup: You can have Tiingo and Yahoo data in the same DB, but the md_ tables only show you the "Best"
      version based on your priority rules.
   4. Auditability: Every single price or signal in your DB can be traced back to the exact raw file and timestamp it came
      from.
   5. Schema Safety: If Step 114 adds a new column, the hd_s114_tape_raw table accepts it, but your clean md_ views stay
      stable and won't crash your code.
