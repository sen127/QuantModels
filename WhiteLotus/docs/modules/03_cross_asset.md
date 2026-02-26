# Module 03: Macro Regime & Divergence

**Script:** `wl_03_cross_asset_pull.py`  
**Type:** Global Risk Model / Sizing  
**Frequency:** Daily (After Step 02)

## 1. Overview
The "Weather Report." Before authorizing any trades, this module determines if the global market environment is conducive to Swing Trading.

It does **not** attempt to predict the future. Instead, it identifies the current **Capital Flow Regime** (Risk On vs. Risk Off) to adjust position sizing dynamically. If the "smart money" (Bond Market) is selling risk, WhiteLotus will refuse to buy stocks, regardless of how good the chart looks.

## 2. Core Logic (The Truth Tellers)

### A. The Credit Pulse (HYG / LQD)
The ratio of High Yield (Junk) Bonds to Investment Grade (Safe) Bonds.
* **Metric:** `Close(HYG) / Close(LQD)`
* **Interpretation:**
    * **Rising Ratio:** Capital is chasing yield (Greed) -> **Risk On**.
    * **Falling Ratio:** Capital is fleeing to safety (Fear) -> **Risk Off**.
* **Why it works:** The bond market is larger and mathematically "smarter" than the stock market. Credit stress almost always appears before equity selling.

### B. The Divergence Trap
Detects when the Stock Market is "lying" (e.g., a Short Squeeze or Retail FOMO rally).
* **Scenario:** SPY is making new highs (Trend = UP), but the Credit Ratio is making new lows (Trend = DOWN).
* **Signal:** `WARNING_DIV` (Bearish Divergence).
* **Action:** Cuts position sizes by 75% (`0.25x` multiplier). This is a "Bull Trap" filter.

### C. Volatility Trend
Checks the trend of VIX (Fear Index).
* **Metric:** `Close(^VIX)` vs `SMA(20)`.
* **Signal:** If VIX is trending **UP** (above its 20-day average), the regime is defensive. Long positions are dangerous when volatility is expanding.

## 3. The "Sizer Multiplier"
The module outputs a single floating-point number (`0.0` to `1.0`) that dictates how aggressive the portfolio should be. This multiplier is applied directly to the Risk Budget in Step 07.

| Regime | Sizer Mult | Condition | Description |
| :--- | :--- | :--- | :--- |
| **RISK_ON** | `1.0` | SPY Up, Credit Up, VIX Down | Full size. Green light. |
| **ACCUMULATION** | `0.5` | SPY Down, Credit Up | Smart money is buying the dip while price falls. |
| **CHOP/NEUTRAL** | `0.3` | Signals disagree | Market has no clear direction. Small pilots only. |
| **WARNING_DIV** | `0.25` | SPY Up, Credit Down | **Trap Warning.** Price is rallying without credit support. |
| **RISK_OFF** | `0.0` | SPY Down, Credit Down | Everything breaking. **No new longs allowed.** |

## 4. Inputs
* **YFinance API:** Tickers `SPY` (Equities), `IWM` (Small Caps), `HYG` (Junk Bonds), `LQD` (Corp Bonds), `^VIX` (Volatility).
* **History:** Pulls 1 Year of daily closes to establish valid trends (SMA20/SMA50).

## 5. Outputs
* `data/processed/features/macro_regime_YYYY-MM-DD.json`: JSON file containing the decision logic.
  * **Key Fields:** `regime`, `sizer_multiplier`, `reason`.
* `data/processed/features/macro_history_YYYY-MM-DD.csv`: Raw data table used for the calculation (useful for debugging or charting).

## 6. Usage
```bash
python3 scripts/wl_03_cross_asset_pull.py --date today