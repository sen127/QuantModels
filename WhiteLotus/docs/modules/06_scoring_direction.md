# Module 06: Scoring Engine (The Analyst)

**Script:** `wl_06_score.py`  
**Type:** Signal Generation / Alpha Model  
**Frequency:** Daily (After Step 05)

## 1. Overview
The "Analyst." This is the master integration layer. It ingests features from all 5 previous steps, normalizes them using **Cross-Sectional Ranking** (Percentiles), and outputs a weighted score and trade plan.

It does not just check hard thresholds (e.g., "Vol > 1000"). Instead, it asks: *"Is this ticker in the top 10% of flow today?"* This makes the system robust to changing market conditions.

## 2. Core Logic (The Scorecard)

The engine calculates a Score (0-100) and a Direction (-1.0 to +1.0).

### A. Flow Component (40 pts)
* **Fresh Flow Rank:** Percentile of fresh institutional volume.
* **Gamma Exposure Rank:** Percentile of GEX (Stability/Volatility).
* **Net Delta Flow:** Measures directional aggression of the option flow.
* **Wall Proximity:** Bonus points if price is pinning a Call Wall.

### B. Money Flow Component (20 pts)
* **Metric:** Composite rank of `OBV_Slope` and `Buy_Pressure`.
* **Logic:** If price is flat but Money Flow is in the 90th percentile -> **Stealth Accumulation**.

### C. Volatility Component (20 pts)
* **Squeeze:** +12 points if `is_squeeze == 1` (Coiling).
* **Expansion:** +10 points if `is_exploding == 1` (Momentum).
* **Percentile:** Bonus points for high RV Expansion relative to peers.

### D. Technical Component (10 pts)
* **Trend:** UP/DOWN trend alignment.
* **Lane Normalization:**
    * Reward **Value** (Lane < 0.15).
    * Reward **Momentum** (Lane 0.25 - 0.85).
    * Penalize **Over-extension** (Lane > 0.90).

### E. Macro Component (10 pts)
* Scales the entire score based on the Step 3 `macro_multiplier` (Risk On/Off).

## 3. Trade Plans (Setup Types)

The engine classifies valid signals into specific "Plays":

| Setup Type | Logic | Stop Loss | Catalyst |
| :--- | :--- | :--- | :--- |
| **BULL_COIL** | Squeeze detected + Bullish Flow | Tight (1.5x ATR) | Volatility Squeeze |
| **BULL_EXPANSION** | RV Expanding + Bullish Flow | Standard (2.0x ATR) | Momentum Breakout |
| **BULL_TREND** | High Score + Uptrend | Standard (2.0x ATR) | Trend Continuation |

## 4. Inputs
* `tradable_full_YYYY-MM-DD.csv`: Master file (Step 2 Price + Step 4 Vol + Step 5 Money Flow).
* `features_YYYY-MM-DD.parquet`: Option Flow (Step 1).
* `macro_regime_YYYY-MM-DD.json`: Macro Context (Step 3).

## 5. Outputs
* `data/processed/features/signals_YYYY-MM-DD.csv`: Final actionable trade list.

## 6. Usage
```bash
python3 scripts/wl_06_score.py --date today