# Module 02: Price & Tradability Gatekeeper

**Script:** `wl_02_prices_for_candidates.py`  
**Type:** Risk Management / Filter  
**Frequency:** Daily (After Step 01)

## 1. Overview
The "Gatekeeper." While Module 01 identifies stocks with unusual *options* activity, Module 02 checks if the *underlying stock* is actually safe to trade.

This module applies "Hard Gates" to reject tickers that are:
1.  **Too Illiquid:** You cannot enter/exit with size without slippage.
2.  **Too Stagnant:** "Zombie stocks" that do not move enough to pay for the option premium (Theta).
3.  **Too Risky:** Heading into a binary event (Earnings) blindly.

## 2. Core Logic (The Quant Gates)

### A. Liquidity Gate (Rolling Median)
Rejects tickers with insufficient dollar volume.
* **Metric:** 20-Day Rolling **Median** Dollar Volume (`Close * Volume`).
* **Threshold:** > $5,000,000/day.
* **Why Median?** A simple average is flawed because one massive block trade or index rebalancing day can skew the average for weeks. A median ensures the stock is *consistently* liquid every single day.

### B. Volatility Gate (The "Zombie Filter")
Rejects tickers that are physically incapable of moving enough to overcome time decay.
* **Metric:** **ADR%** (Average Daily Range as % of Price).
* **Threshold:** > 1.5% per day.
* **Logic:** If a stock moves 0.5% a day, buying a Call is mathematically negative Expected Value (EV-). The stock must have enough "natural energy" to reach your profit target.

### C. Earnings Safety
Prevents accidental gambling on binary events.
* **Metric:** Days to Next Earnings.
* **Rule:** If Earnings is within `EARNINGS_BUFFER_DAYS` (default 5), **REJECT**.
* **Exception:** Unless the strategy specifically targets earnings (handled by a different model), WhiteLotus requires a clean runway.

### D. Advanced Context Features (for Scoring)
This module also calculates advanced technical metrics used later in Step 06 (Scoring), even if they are not used as hard gates:
* **Lane Normalization:** Where is price relative to the 20-day High/Low channel? 
    * `0.0` = At 20-Day Low (Value Setup).
    * `1.0` = At 20-Day High (Breakout/Chase Setup).
* **Relative Volatility (RV Score):** Ratio of `ATR(14) / ATR(60)`.
    * `> 1.0`: Volatility is expanding (Waking up).
    * `< 0.8`: Volatility is compressing (Sleeping).
* **Relative Volume (RVol):** Ratio of `Today's Volume / 20-Day Avg Volume`.

## 3. Inputs
* `data/processed/features/features_YYYY-MM-DD.parquet`: The candidate list from Step 01.
* **YFinance API:** OHLCV history (1 Year) and Calendar data.

## 4. Outputs
* `data/processed/features/tradable_YYYY-MM-DD.csv`: The "Green Light" list. Contains merged Options Features + Price Technicals.
* `data/processed/features/rejected_YYYY-MM-DD.csv`: The "Red Light" list. Useful for auditing *why* a ticker was rejected (e.g., "Pass_Liquidity: False").

## 5. CLI Parameters
| Argument | Default | Description |
| :--- | :--- | :--- |
| `--date` | `today` | Date to process. |
| `--min-dollar-vol` | `5,000,000` | (Internal Constant) Min daily liquidity. |
| `--min-adr` | `1.5` | (Internal Constant) Min daily range %. |

## 6. Usage Examples

**Standard Daily Run:**
```bash
python3 scripts/wl_02_prices_for_candidates.py --date today