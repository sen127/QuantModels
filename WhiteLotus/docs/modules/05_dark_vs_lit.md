---

### File: `docs/modules/wl_05_dark_vs_lit.md`

```markdown
# Module 05: Money Flow (The Dark Pool Proxy)

**Script:** `wl_05_money_flow.py`  
**Type:** Alpha Signal / Volume Analysis  
**Frequency:** Daily (After Step 04)

## 1. Overview
The "X-Ray." This module detects **Stealth Accumulation** and **Distribution** by analyzing the divergence between Price and Volume.

It acts as a mathematical proxy for Dark Pool activity. It identifies when large players are aggressively buying (Volume Up) while keeping the price suppressed (Price Flat).

## 2. Core Logic (The Signals)

### A. Stealth Accumulation
Detects "Bag Filling" behavior.
* **Condition:**
    1.  **Price is Flat:** 10-day Price Slope is near zero (`abs < 0.002`).
    2.  **Volume is Ripping:** 10-day Normalized OBV Slope is strongly positive (`> 0.15`).
* **Signal:** `is_accumulation = 1`. This is a massive "Buy" signal for Step 06.

### B. Stealth Distribution
Detects "Bag Dumping" behavior.
* **Condition:** Price is Flat/Up, but OBV is crashing (`< -0.15`).
* **Signal:** `is_distribution = 1`. Avoid longs, even if the chart looks okay.

### C. VWAP Trend
Determines who is in control relative to the average price.
* **Metric:** `vwap_dist_pct`
* **Formula:** `(Close - VWAP_20) / VWAP_20`.
* **Signal:** Positive values imply Bulls are paying above average (Momentum).

### D. Buy Pressure Ratio
A simple "Tug of War" metric.
* **Formula:** `Sum(Up Volume) / Sum(Down Volume)` over 20 days.
* **Usage:** Used as a tie-breaker in scoring.

## 3. Infrastructure
* **Smart Caching:** Reuses the OHLCV cache built by Step 04. If Step 4 ran, Step 5 is nearly instant.
* **Master Merge:** Merges results into `tradable_full_{date}.csv`, creating the final dataset for the Analyst.

## 4. Inputs
* `data/processed/features/tradable_plus_vol_YYYY-MM-DD.csv`: The output from Step 04.
* **Cache:** `data/cache/yfinance_ohlcv/`.

## 5. Outputs
* `data/processed/features/money_flow_YYYY-MM-DD.parquet`: Raw Money Flow metrics.
* `data/processed/features/tradable_full_YYYY-MM-DD.csv`: **The Master File**. Contains Price + Vol + Money Flow features.

## 6. CLI Parameters
| Argument | Default | Description |
| :--- | :--- | :--- |
| `--min-bars` | `90` | Minimum history required to calculate OBV slopes. |
| `--use-cache` | `True` | Reuse Step 4 data (Highly Recommended). |

## 7. Usage
```bash
python3 scripts/wl_05_money_flow.py --date today --use-cache