# QuantModels

QuantModels is a private multi-strategy quantitative research and trading monorepo focused on systematic equity models. It combines institutional-flow, relative-volume, options-flow, catalyst, event-driven, and multi-factor frameworks into script-driven pipelines for data ingestion, feature engineering, signal generation, ranking, backtesting, and automated reporting.

## What This Repo Contains

- End-to-end research and production pipelines for multiple equity trading models.
- Shared market data ingestion, normalization, caching, and storage utilities.
- Nightly and intraday orchestration scripts for signal generation and reporting.
- Backtesting, post-trade analytics, and model-specific research tooling.

Large datasets, runtime artifacts, and generated outputs are intentionally excluded from version control where possible.

## Model Families

### HoneyDew
Flagship systematic swing-trading platform built around institutional-flow detection, tradability filters, price-structure analysis, market-regime alignment, and ranked trade construction.

### HoneyDew-RV
Relative-volume and live-flow variant of HoneyDew focused on abnormal participation, continuation behavior, and watchlist-to-trade conversion.

### HoneyDew-Legacy
Original ATS-driven HoneyDew implementation centered on FINRA dark-pool anomalies, VWAP/compression behavior, and risk-based swing trade ranking.

### WhiteLotus
Institutional flow-intelligence model that looks for pre-price signals in options activity, cross-asset context, and volatility structure.

### SnowFlake
Biotech catalyst-anticipation model targeting the pre-announcement window before FDA decisions to capture drift and volatility expansion without holding binary event risk.

### WoodPecker
Multi-factor stock-selection and risk framework combining trend, relative strength, earnings-reaction, insider, dilution, liquidity, and regime signals.

### LeapFrog
Event-driven forced-flow model designed to trade multi-day continuation moves created by offerings, index changes, and other mechanically driven institutional flows.

## Shared Platform

Across the model families, the repo provides:

- Vendor and database-backed market data access layers.
- Reusable nightly/intraday orchestration and reporting utilities.
- Point-in-time outputs, rolling signal histories, and archival workflows.
- Research scaffolding for strategy iteration, validation, and deployment hardening.

## Top-Level Layout

- `HoneyDew/`, `HoneyDew-RV/`, `HoneyDew-Legacy/`: core production model families.
- `WhiteLotus/`, `SnowFlake/`, `WoodPecker/`, `LeapFrog/`: specialized research and execution frameworks.
- `market_data/`: shared data pulls, database loaders, and normalization pipelines.
- `utilities/`: common helpers for access layers, reporting, orchestration, and analytics.
- `research/`: experimental work, studies, and model iteration support.
