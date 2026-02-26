# QuantModels Data Warehouse Schema

## Overview

The QuantModels data warehouse is built on **SQLite**. It is composed of two main database files:

-   `QuantModels.db`: The authoritative serving database for production models and research.
-   `QuantModels_Warehouse.db`: A staging database for raw data, temporary tables, and model-specific data.

### Table Naming Conventions

-   **`dim_*`**: Dimension tables, containing descriptive attributes (e.g., `dim_instrument`, `dim_calendar`).
-   **`md_*`**: Market data tables, storing time-series data (e.g., `md_ohlcv_daily`).
-   **`_meta_*`**: Metadata tables for governance, monitoring, and operations (e.g., `_meta_backfill_queue`).
-   **`raw_*`, `stage_*`, `tmp_*`**: Tables in the staging warehouse for temporary or unprocessed data.

## Data Flow

Data is ingested into the warehouse primarily through scripts located in the `scripts/` directory.

-   **Ingestion & Backfilling**: `scripts/ingest_*.py` and `scripts/backfill_*.py` scripts are responsible for fetching data from various providers (e.g., Alpha Vantage, FactSet) and loading it into the warehouse.
-   **Orchestration**: `market_data/scripts/run_all.py` orchestrates the execution of these ingestion and backfilling scripts.
-   **Data Integrity**: `utilities/db_guard.py` enforces rules to ensure that authoritative data is only written to the serving database (`QuantModels.db`).

## Table Schema

---

### `_meta_backfill_queue`

Stores requests for backfilling missing data.

| Column Name     | Data Type | Constraints                             | Description                                            |
| --------------- | --------- | --------------------------------------- | ------------------------------------------------------ |
| `dataset_id`    | `VARCHAR` | `PRIMARY KEY`                           | The dataset to backfill (e.g., 'ohlcv_daily').         |
| `instrument_id` | `BIGINT`  | `PRIMARY KEY`                           | The instrument to backfill.                            |
| `target_date`   | `DATE`    | `PRIMARY KEY`                           | The date to backfill.                                  |
| `field_group`   | `VARCHAR` |                                         | The group of fields to backfill.                       |
| `reason`        | `VARCHAR` |                                         | The reason for the backfill request.                   |
| `priority`      | `INTEGER` | `DEFAULT 1`                             | The priority of the backfill request.                  |
| `status`        | `VARCHAR` | `DEFAULT 'open'`                        | The status of the request (e.g., 'open', 'closed').    |
| `last_error`    | `VARCHAR` |                                         | The last error message if the backfill failed.         |
| `updated_at`    | `TIMESTAMP` | `DEFAULT CURRENT_TIMESTAMP`             | The timestamp of the last update.                      |

---

### `dim_instrument`

Dimension table for financial instruments.

| Column Name       | Data Type | Constraints                  | Description                                        |
| ----------------- | --------- | ---------------------------- | -------------------------------------------------- |
| `instrument_id`   | `BIGINT`  | `PRIMARY KEY`                | The unique identifier for the instrument.          |
| `ticker`          | `VARCHAR` | `NOT NULL`                   | The stock ticker.                                  |
| `exchange`        | `VARCHAR` |                              | The exchange the instrument trades on.             |
| `asset_class`     | `VARCHAR` | `DEFAULT 'EQUITY'`           | The asset class of the instrument.                 |
| `is_active`       | `BOOLEAN` | `DEFAULT TRUE`               | Whether the instrument is currently active.        |
| `valid_from`      | `DATE`    |                              | The date from which this instrument record is valid. |
| `valid_to`        | `DATE`    | `DEFAULT '9999-12-31'`       | The date until which this instrument record is valid.|

---

### `dim_calendar`

Dimension table for trading calendar information.

| Column Name         | Data Type | Constraints   | Description                                     |
| ------------------- | --------- | ------------- | ----------------------------------------------- |
| `session_date`      | `DATE`    | `PRIMARY KEY` | The date of the trading session.                |
| `is_trading_day`    | `BOOLEAN` |               | True if the date is a trading day.              |
| `session_open_ts`   | `TIMESTAMP` |               | The timestamp of the session open.              |
| `session_close_ts`  | `TIMESTAMP` |               | The timestamp of the session close.             |
| `prev_session_date` | `DATE`    |               | The date of the previous trading session.       |

---

### `md_ohlcv_daily`

Daily Open, High, Low, Close, and Volume data for instruments.

| Column Name     | Data Type | Constraints   | Description                                            |
| --------------- | --------- | ------------- | ------------------------------------------------------ |
| `instrument_id` | `BIGINT`  | `PRIMARY KEY` | The identifier for the instrument.                     |
| `session_date`  | `DATE`    | `PRIMARY KEY` | The date of the trading session.                       |
| `open`          | `DOUBLE`  |               | The opening price.                                     |
| `high`          | `DOUBLE`  |               | The highest price.                                     |
| `low`           | `DOUBLE`  |               | The lowest price.                                      |
| `close`         | `DOUBLE`  |               | The closing price.                                     |
| `volume`        | `BIGINT`  |               | The trading volume.                                    |
| `adj_close`     | `DOUBLE`  |               | The adjusted closing price.                            |
| `split_factor`  | `DOUBLE`  | `DEFAULT 1.0` | The split factor for the day.                          |
| `dividend`      | `DOUBLE`  | `DEFAULT 0.0` | The dividend amount for the day.                       |
| `knowledge_ts`  | `TIMESTAMP` |               | The timestamp when this data was known.                |

---

### `md_fundamentals`

Point-in-time fundamental data for instruments.

| Column Name      | Data Type | Constraints   | Description                                       |
| ---------------- | --------- | ------------- | ------------------------------------------------- |
| `instrument_id`  | `BIGINT`  | `PRIMARY KEY` | The identifier for the instrument.                |
| `knowledge_ts`   | `TIMESTAMP` | `PRIMARY KEY` | The timestamp when this data was known.           |
| `market_cap`     | `DOUBLE`  |               | The market capitalization.                        |
| `float_shares`   | `DOUBLE`  |               | The number of shares in the float.                |
| `beta`           | `DOUBLE`  |               | The beta of the stock.                            |
| `inst_own_pct`   | `DOUBLE`  |               | The percentage of institutional ownership.        |
| `dataset_id`     | `VARCHAR` |               | The ID of the dataset this fundamental data is from.|

---

### `_meta_ohlcv_load_stats`

Statistics on the loading of OHLCV data.

| Column Name       | Data Type | Constraints                 | Description                                    |
| ----------------- | --------- | --------------------------- | ---------------------------------------------- |
| `ticker_raw`      | `VARCHAR` | `PRIMARY KEY`               | The raw ticker from the data source.           |
| `status`          | `VARCHAR` |                             | The status of the load (e.g., 'LOADED', 'MAP_FAIL'). |
| `n_rows_loaded`   | `INTEGER` |                             | The number of rows loaded for this ticker.     |
| `min_date`        | `DATE`    |                             | The minimum date loaded for this ticker.       |
| `max_date`        | `DATE`    |                             | The maximum date loaded for this ticker.       |
| `updated_at`      | `TIMESTAMP` | `DEFAULT CURRENT_TIMESTAMP` | The timestamp of the last update.              |

---

### `_meta_dq_violations`

Log of data quality violations.

| Column Name       | Data Type | Constraints                       | Description                                |
| ----------------- | --------- | --------------------------------- | ------------------------------------------ |
| `violation_id`    | `UUID`    | `DEFAULT gen_random_uuid()`       | The unique identifier for the violation.   |
| `dataset_id`      | `VARCHAR` |                                   | The dataset where the violation occurred.  |
| `instrument_id`   | `BIGINT`  |                                   | The instrument with the violation.         |
| `target_date`     | `DATE`    |                                   | The date of the violation.                 |
| `rule_name`       | `VARCHAR` |                                   | The name of the data quality rule.         |
| `severity`        | `VARCHAR` |                                   | The severity of the violation ('BLOCK' or 'WARN'). |
| `actual_value`    | `VARCHAR` |                                   | The value that caused the violation.       |
| `found_at`        | `TIMESTAMP` | `DEFAULT CURRENT_TIMESTAMP`       | The timestamp when the violation was found.|

---

### `_meta_model_runs`

Metadata for model training runs.

| Column Name       | Data Type | Constraints                 | Description                                  |
| ----------------- | --------- | --------------------------- | -------------------------------------------- |
| `run_ts`          | `TIMESTAMP` | `DEFAULT CURRENT_TIMESTAMP` | The timestamp of the model run.              |
| `model_id`        | `UUID`    | `PRIMARY KEY`               | The unique identifier for the model.         |
| `feature_version` | `INTEGER` |                             | The version of the features used.            |
| `auc`             | `DOUBLE`  |                             | The AUC score of the model.                  |
| `accuracy`        | `DOUBLE`  |                             | The accuracy of the model.                   |
| `params`          | `JSON`    |                             | The parameters used for the model run.       |

---

### `dim_universe`

Dimension table for instrument universes.

| Column Name   | Data Type | Constraints   | Description                               |
| ------------- | --------- | ------------- | ----------------------------------------- |
| `universe_id` | `VARCHAR` | `PRIMARY KEY` | The unique identifier for the universe.   |
| `description` | `VARCHAR` |               | A description of the universe.            |

---

### `universe_membership`

Associates instruments with universes.

| Column Name     | Data Type | Constraints                  | Description                                        |
| --------------- | --------- | ---------------------------- | -------------------------------------------------- |
| `universe_id`   | `VARCHAR` | `PRIMARY KEY`                | The identifier for the universe.                   |
| `instrument_id` | `BIGINT`  | `PRIMARY KEY`                | The identifier for the instrument.                 |
| `valid_from`    | `DATE`    | `PRIMARY KEY`                | The date from which this membership is valid.      |
| `valid_to`      | `DATE`    | `DEFAULT '9999-12-31'`       | The date until which this membership is valid.     |

---

### `md_options_gex`

Options GEX (Gamma Exposure) data.

| Column Name      | Data Type | Constraints   | Description                                  |
| ---------------- | --------- | ------------- | -------------------------------------------- |
| `snapshot_ts`    | `TIMESTAMP` | `PRIMARY KEY` | The timestamp of the snapshot.               |
| `instrument_id`  | `BIGINT`  | `PRIMARY KEY` | The identifier for the instrument.           |
| `snapshot_type`  | `VARCHAR` |               | The type of snapshot ('INTRADAY' or 'EOD').  |
| `net_gex`        | `DOUBLE`  |               | The net gamma exposure.                      |
| `call_wall`      | `DOUBLE`  |               | The call wall.                               |
| `put_wall`       | `DOUBLE`  |               | The put wall.                                |
| `gamma_strength` | `DOUBLE`  |               | The strength of the gamma.                   |
| `provider_used`  | `VARCHAR` |               | The data provider used for this snapshot.    |
| `source_ref`     | `VARCHAR` |               | A reference to the source data.              |
| `run_id`         | `UUID`    |               | The ID of the run that generated this snapshot.|

---

### `raw_fundamentals`

Raw fundamentals data before processing.

| Column Name     | Data Type | Constraints                 | Description                                       |
| --------------- | --------- | --------------------------- | ------------------------------------------------- |
| `ticker`        | `VARCHAR` |                             | The stock ticker.                                 |
| `asof_date`     | `DATE`    |                             | The date the fundamental data is for.             |
| `market_cap`    | `DOUBLE`  |                             | The market capitalization.                        |
| `shares_out`    | `DOUBLE`  |                             | The number of shares outstanding.                 |
| `beta`          | `DOUBLE`  |                             | The beta of the stock.                            |
| `inst_own_pct`  | `DOUBLE`  |                             | The percentage of institutional ownership.        |
| `provider`      | `VARCHAR` |                             | The data provider.                                |
| `ingested_at`   | `TIMESTAMP` | `DEFAULT CURRENT_TIMESTAMP` | The timestamp when this data was ingested.        |

---

### `md_snapshot_context`

Contextual data for model feature generation.

| Column Name             | Data Type | Constraints                     | Description                                       |
| ----------------------- | --------- | ------------------------------- | ------------------------------------------------- |
| `snapshot_ts`           | `TIMESTAMP` | `PRIMARY KEY`                   | The timestamp of the snapshot.                    |
| `instrument_id`         | `BIGINT`  | `PRIMARY KEY`                   | The identifier for the instrument.                |
| `context_version`       | `INTEGER` | `DEFAULT 1`, `PRIMARY KEY`      | The version of the context data.                  |
| `run_id`                | `UUID`    |                                 | The ID of the run that generated this context.    |
| `px_15m_ts`             | `TIMESTAMP` |                                 | The timestamp of the 15-minute price bar.         |
| `px_15m_close`          | `DOUBLE`  |                                 | The closing price of the 15-minute bar.           |
| `px_prev_close`         | `DOUBLE`  |                                 | The previous day's closing price.                 |
| `px_today_open`         | `DOUBLE`  |                                 | The opening price for the current day.            |
| `net_gex`               | `DOUBLE`  |                                 | The net gamma exposure.                           |
| `call_wall`             | `DOUBLE`  |                                 | The call wall.                                    |
| `put_wall`              | `DOUBLE`  |                                 | The put wall.                                     |
| `gamma_strength`        | `DOUBLE`  |                                 | The strength of the gamma.                        |
| `opt_snapshot_ts_used`  | `TIMESTAMP` |                                 | The timestamp of the options snapshot used.       |
| `opt_source_ref`        | `VARCHAR` |                                 | A reference to the options source data.           |
| `market_cap`            | `DOUBLE`  |                                 | The market capitalization.                        |
| `float_shares`          | `DOUBLE`  |                                 | The number of shares in the float.                |
| `beta`                  | `DOUBLE`  |                                 | The beta of the stock.                            |
| `inst_own_pct`          | `DOUBLE`  |                                 | The percentage of institutional ownership.        |
| `fund_knowledge_ts_used`| `TIMESTAMP` |                                 | The timestamp of the fundamentals data used.      |
| `fund_dataset_used`     | `VARCHAR` |                                 | The dataset of the fundamentals data used.        |
| `price_asof_session_date`| `DATE`    |                                 | The session date of the price data used.          |
| `is_reg_session`        | `BOOLEAN` | `DEFAULT FALSE`                 | True if the snapshot is from a regular session.   |
| `is_training_eligible`  | `BOOLEAN` | `DEFAULT FALSE`                 | True if the snapshot is eligible for training.    |
| `quality_flags`         | `VARCHAR` |                                 | Flags indicating the quality of the data.         |
| `context_hash`          | `VARCHAR` |                                 | A hash of the context data.                       |
| `built_at`              | `TIMESTAMP` | `DEFAULT CURRENT_TIMESTAMP`     | The timestamp when the context was built.         |

---

### `md_snapshot_features_v2`

Model features generated from snapshot context.

| Column Name             | Data Type | Constraints                 | Description                                       |
| ----------------------- | --------- | --------------------------- | ------------------------------------------------- |
| `snapshot_ts`           | `TIMESTAMP` | `PRIMARY KEY`               | The timestamp of the snapshot.                    |
| `instrument_id`         | `BIGINT`  | `PRIMARY KEY`               | The identifier for the instrument.                |
| `context_version`       | `INTEGER` | `DEFAULT 1`, `PRIMARY KEY`  | The version of the context data.                  |
| `run_id`                | `UUID`    |                             | The ID of the run that generated these features.  |
| `ret_1d`                | `DOUBLE`  |                             | 1-day return.                                     |
| `ret_5d`                | `DOUBLE`  |                             | 5-day return.                                     |
| `ret_20d`               | `DOUBLE`  |                             | 20-day return.                                    |
| `ret_63d`               | `DOUBLE`  |                             | 63-day return.                                    |
| `ret_252d`              | `DOUBLE`  |                             | 252-day return.                                   |
| `vol_20d`               | `DOUBLE`  |                             | 20-day volatility.                                |
| `vol_63d`               | `DOUBLE`  |                             | 63-day volatility.                                |
| `rel_strength_spy_20d`  | `DOUBLE`  |                             | 20-day relative strength to SPY.                  |
| `dist_from_high_126d`   | `DOUBLE`  |                             | Distance from the 126-day high.                   |
| `dist_from_high_252d`   | `DOUBLE`  |                             | Distance from the 252-day high.                   |
| `volume_z_20d`          | `DOUBLE`  |                             | 20-day volume z-score.                            |
| `gex_chg_1d`            | `DOUBLE`  |                             | 1-day change in GEX.                              |
| `gex_ret_5d`            | `DOUBLE`  |                             | 5-day return of GEX.                              |
| `gex_z_20d`             | `DOUBLE`  |                             | 20-day GEX z-score.                               |
| `is_split_day`          | `BOOLEAN` | `DEFAULT FALSE`             | True if it is a split day.                        |
| `is_dividend_day`       | `BOOLEAN` | `DEFAULT FALSE`             | True if it is a dividend day.                     |
| `has_price_252d`        | `BOOLEAN` | `DEFAULT FALSE`             | True if 252 days of price data are available.     |
| `has_options_20obs`     | `BOOLEAN` | `DEFAULT FALSE`             | True if 20 observations of options data are available.|
| `price_asof_session_date`| `DATE`   |                             | The session date of the price data used.          |
| `feature_quality_flags` | `VARCHAR` |                             | Flags indicating the quality of the features.     |
| `context_hash`          | `VARCHAR` |                             | A hash of the context data used.                  |
| `built_at`              | `TIMESTAMP` | `DEFAULT CURRENT_TIMESTAMP` | The timestamp when the features were built.       |
