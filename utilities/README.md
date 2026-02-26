# Utilities

This directory contains a collection of shared utility scripts and Python modules that provide common functionality used across the entire QuantModels project.

## How to Navigate This Directory

-   If you are looking for project-wide configuration, such as database paths, see **`config.py`**.
-   For modules that interact with external data providers, look for files named after the provider (e.g., **`alpha_vantage.py`**, **`tiingo.py`**).
-   The **`migrations/`** subdirectory contains scripts for managing database schema changes.

## Subdirectories

-   **`migrations/`**: Contains database migration scripts, which are used to apply incremental and reversible changes to the data warehouse schema.

## Files

-   **`alpha_vantage.py`**: A client library for interacting with the Alpha Vantage API, providing functions to fetch time series data, options, and news sentiment.
-   **`clean_signal_history.py`**: A script used for cleaning and maintaining the history of trading signals.
-   **`config.py`**: A critical file that defines project-wide configuration variables, most importantly the paths to the serving and staging databases.
-   **`csv_to_parquet_converter.py`**: A utility script for converting data from CSV format to the more efficient Parquet format.
-   **`db_guard.py`**: A module that enforces rules about which scripts can write to which database, ensuring the integrity of the production data warehouse.
-   **`env_loader.py`**: A module responsible for loading environment variables from a `.env` file, which is used to store secrets like API keys.
-   **`failure_registry.py`**: A utility for recording and tracking failures in various parts of the system.
-   **`generate_automated_report.py`**: A script that generates automated reports, likely summarizing data quality or model performance.
-   **`generate_next_chat_handover.sh`**: A shell script used to generate handover notes, which helps in continuing development work across sessions.
-   **`provider_workers.py`**: Contains worker functions or classes for processing data from different providers in parallel.
-   **`rate_limiter.py`**: A module that provides rate limiting functionality to avoid exceeding the limits of external APIs.
-   **`record_step_artifacts.py`**: A utility for recording artifacts (e.g., intermediate data, plots) from different steps in a pipeline.
-   **`tiingo.py`**: A client library for interacting with the Tiingo API.
