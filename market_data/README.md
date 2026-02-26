# Market Data

This directory is the central hub for all market data used in the QuantModels project. It serves as the single source of truth for all data-related assets, from raw provider files to the final data warehouse.

## How to Navigate This Directory

-   To understand the data processing flow, start with the **`scripts/`** directory. The `README.md` inside provides a good overview of the ETL pipelines.
-   If you need to access the final, cleaned data, you will likely find it in the **`warehouse/`** directory, which contains the SQLite databases.
-   For details on the database schema, refer to the documentation in the **`docs/`** directory.
-   Raw data from external providers is stored in the **`raw/`** directory, organized by provider.

## Subdirectories

-   **`config/`**: Contains configuration files for market data providers, API keys, and other settings related to data processing.
-   **`docs/`**: A crucial directory for understanding the data. It holds documentation for the data warehouse schema, data dictionaries, and other important information.
-   **`logs/`**: Stores logs specifically from market data processing scripts. This is the first place to look when an ETL job fails.
-   **`processed/`**: This directory holds intermediate and final processed data files, often in Parquet or CSV format. For example, the `processed/tickers` subdirectory contains the canonical ticker lists. See the `README.md` in that directory for more details.
-   **`raw/`**: Contains raw, unmodified data downloaded from various external providers (e.g., Alpha Vantage, FactSet).
-   **`scripts/`**: A key directory containing all the Python and SQL scripts for downloading, ingesting, and processing market data. The `README.md` inside provides a detailed breakdown of the ETL pipelines.
-   **`snapshots/`**: Contains point-in-time snapshots of data, which can be useful for reproducing research or backtests.
-   **`utilities/`**: A collection of utility scripts and modules that support the market data processing pipelines.
-   **`warehouse/`**: The heart of the market data system. This directory contains the SQLite database files (`QuantModels.db` for serving and `QuantModels_Warehouse.db` for staging) that make up the data warehouse.
-   **`wrds_compact/`**: Stores data from Wharton Research Data Services (WRDS) in a compacted format (e.g., Parquet) for efficient querying.
