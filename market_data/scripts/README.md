# Provider ETL Scripts + Pipelines

This directory contains ETL scripts and pipelines for various data providers. The scripts are organized into subdirectories by provider or function.

## Subdirectories

-   **`alpha_vantage/`**: Scripts related to Alpha Vantage data.
-   **`archive/`**: Archived scripts.
-   **`compustat/`**: Scripts for processing Compustat data.
-   **`diagnostics/`**: Scripts for diagnosing data issues.
-   **`factset/`**: Scripts for processing FactSet data.
-   **`ohlcv/`**: Scripts for processing OHLCV (Open, High, Low, Close, Volume) data.
-   **`pipelines/`**: Data processing pipelines.
-   **`temp/`**: Temporary or experimental scripts.
-   **`ticker_builders/`**: Scripts for building ticker universes.
-   **`utilities/`**: Utility scripts used by the ETL processes.

## Scripts

-   **`ingest_factset_emails.py`**: Ingests data from FactSet emails.
-   **`run_all.py`**: A master script to run all ETL processes.
