# Module 04: Volatility Structure (The Seismograph)

**Script:** `wl_04_vol_structure.py`  
**Type:** Feature Engineering / Risk  
**Frequency:** Daily (After Step 02)

## 1. Overview
This module calculates the **Realized Volatility (RV)** profile for every tradable ticker. It answers the question: *"Is this stock asleep (coiling), or is it waking up (exploding)?"*

Unlike expensive systems that rely on Real-Time Option Implied Volatility (IV), this module uses **Realized Volatility** derived from OHLCV history. This makes it "Free Data Friendly" while still providing institutional-grade regime detection.

## 2. Core Logic (The Regimes)

### A. The "Squeeze" (Compression)
Detects when a stock is unusually quiet, often preceding a violent move.
* **Metric:** `rv_percentile`
* **Formula:** The percentile rank of today's RV20 against the last 6 months (126 days).
* **Signal:**
    * `< 15th Percentile`: **SQUEEZE.** Energy is coiling. (Flag: `is_squeeze`).
    * `> 90th Percentile`: **EXHAUSTION.** The move has likely already happened.

### B. The "Explosion" (Expansion)
Detects when volatility is accelerating rapidly.
* **Metric:** `rv_expansion`
* **Formula:** `RV5 (Weekly Vol) / RV20 (Monthly Vol)`
* **Signal:**
    * `> 1.2`: Volatility is expanding. The stock is "in play" or breaking out. (Flag: `is_exploding`).
    * `< 0.8`: Volatility is decelerating/stabilizing.

### C. Tail Risk (Sizing)
Calculates the "Worst Case" drop to size positions safely.
* **Metric:** `gap_risk_20d`
* **Formula:** The single worst 1-day log return in the last 20 days.
* **Usage:** Used by Step 07 to adjust position sizing (e.g., smaller size for stocks with -15% gap risk).

## 3. Infrastructure
* **Caching:** Implements a local Parquet cache (`data/cache/yfinance_ohlcv/`) to prevent re-downloading history for 200 tickers every run.
* **Merging:** Automatically merges its results with the Step 2 output to create `tradable_plus_vol_{date}.csv`.

## 4. Inputs
* `data/processed/features/tradable_YYYY-MM-DD.csv`: The filtered list from Step 02.
* **YFinance:** Pulls 1 Year of OHLCV history.

## 5. Outputs
* `data/processed/features/vol_features_YYYY-MM-DD.parquet`: Raw volatility metrics.
* `data/processed/features/tradable_plus_vol_YYYY-MM-DD.csv`: The intermediate master file.

## 6. CLI Parameters
| Argument | Default | Description |
| :--- | :--- | :--- |
| `--squeeze-pct` | `15.0` | Percentile threshold for "Squeeze" detection. |
| `--explosion-ratio` | `1.2` | RV5/RV20 ratio for "Expansion" detection. |
| `--use-cache` | `True` | Reuse local OHLCV data to save time/bandwidth. |

## 7. Usage
```bash
python3 scripts/wl_04_vol_structure.py --date today --use-cache