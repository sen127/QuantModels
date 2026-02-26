# Research

This directory is the primary workspace for model research, development, and backtesting. It contains everything needed to go from a training dataset to a trained model and performance analysis.

## How to Navigate This Directory

-   If you are looking to train a model, start with the `train_*.py` scripts.
-   To evaluate a model's performance, look at the `backtest_and_report_v1.py` and `attribution_audit_v1.py` scripts.
-   The `training_set_*.parquet` files are the starting point for any modeling work.
-   Trained model artifacts are stored in the **`models/`** subdirectory.

## Subdirectories

-   **`models/`**: This directory contains the output of model training processes. This can include serialized model files (e.g., pickled objects), model weights, and other artifacts needed to load and use a trained model.

## Files

-   **`attribution_audit_v1.py`**: A script for running attribution audits on model predictions to understand which features are driving performance.
-   **`backtest_and_report_v1.py`**: The main script for running backtests on a trained model and generating a report with performance metrics.
-   **`backtest_pnl_v1.csv`**: A CSV file containing the profit and loss (PnL) data from a backtest run. This can be used for more detailed analysis and plotting.
-   **`model_manifest_v1.json`**: A JSON file that acts as a manifest for a specific version of a model. It typically includes information about the model's parameters, the training data used, and other metadata.
-   **`production_v1_config.json`**: A configuration file for the v1 production model, specifying parameters and other settings needed to run the model in a live environment.
-   **`train_advanced_baseline.py`**: A script for training an advanced baseline model, which can be used as a benchmark for more complex models.
-   **`training_set_*.parquet`**: These Parquet files contain different versions of the training data used for modeling. The versioning allows for experimentation with different feature sets and data cleaning methods.
