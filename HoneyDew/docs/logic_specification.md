# HoneyDew: System Architecture & Logic Specification

## 1. System Overview
**HoneyDew** is a hybrid **Dark Pool (ATS) + Technical + Options GEX** strategy. It identifies equities with unusual institutional accumulation (ATS footprints), waits for constructive price consolidation (AVWAP/Compression), and triggers entries based on volume expansion and options market confirmation (Gamma structures).

**Core Philosophy:** "Follow the whales (ATS), wait for the squeeze (Compression), enter on the explosion (Breakout), verify with the dealer (GEX)."
The decision matrix formulas and ranking logic across the HoneyDew model steps are
  summarized below:


  Step 1: ATS Anomaly Detection
   * Scoring Formula: insti_score = base * venue_mult
       * base = (z_score.clip(lower=0) * 0.7) + (percentile * 0.3)
       * venue_mult = 1.0 + (venue_alpha * log1p(venue_count))
   * Ranking: Candidates are sorted by insti_score and ats_weekly_shares in descending order.

---

## 2. Data Flow Architecture

The system operates in two phases:
1.  **Daily Batch Pipeline (Steps 1-8):** Filters universe, identifies setups, generates candidate signals.
2.  **Intraday Gating Pipeline (Steps 97-99):** Real-time validation using options chains and intraday price action.

### Data Sources
*   **ATS:** FINRA Weekly Tier 1/2 reports (Institutional block trades).
*   **OHLCV:** Daily/Intraday price data (Tiingo/AlphaVantage/Yahoo).
*   **Options:** Options chains, OI, Volume (AlphaVantage/Questrade).
*   **Macro:** SPY, VIX (Market Regime).

  Step 2: Liquidity & Volatility Filters
   * Filters (Hard Gates):
       * adv_usd >= min_adv_usd (Primary liquidity floor).
       * atr_pct must be within a specific range (e.g., 1% to 8%).
       * capability >= min_capability (Minimum movement potential).
       * range_eff <= max_range_eff (Filters out excessively noisy tickers).

---

## 3. Daily Decision Pipeline (Steps 1-5)

### Step 1: Anomaly Detection (ATS Ingestion)
**Goal:** Identify tickers with statistically significant dark pool activity.
*   **Input:** FINRA ATS Weekly Data.
*   **Metrics & Logic:**
    *   **`std_floor_frac` (0.15):** Minimum variation required to consider a deviation.
    *   **`venue_alpha` (0.35):** Weighting given to "quality" venues vs generic aggregates.
    *   **Z-Score:** Calculates `(Current_Shares - 12wk_Avg) / 12wk_StdDev`.
*   **Selection Criteria:**
    *   **Tier 1 (High Quality):** High Z-score (>2.0), min 3 venues, min 150k shares.
    *   **Tier 2 (Broad):** Moderate Z-score, min 250k shares.


  Step 3: VWAP Behavior & Pattern Intelligence
   * Scoring Formula (`pattern_score`):
       * 35% Liquidity (Log10 of ADV).
       * 25% ATR% (Optimized for a "sweet spot" around 6%).
       * 25% Compression (Range relative to ATR).
       * 10% VWAP Distance (Proximity to anchored VWAP).
       * 5% Absorption Count (High volume/Low range events).
   * Scoring Formula (`latent_score` for Lane B):
       * Focuses on "pressure without expansion": 35% Compression, 30% Vol Persistence, 20%
         Absorption, 15% Travel.
   * Ranking: Uses a rank_score which is a weighted mix of latent_score and pattern_score for
     Lane B, or just pattern_score for others.


### Step 2: Liquidity & Volatility Filter
**Goal:** Remove untradable names and penny stocks.
*   **Input:** Step 1 Candidates + Daily OHLCV.
*   **Metrics:**
    *   **`min_adv_usd` ($1M - $2M):** Average Daily Dollar Volume (20-day).
    *   **`atr_pct` (1.2% - 8.0%):** Volatility band. Rejects overly sleepy (<1.2%) or hyper-volatile (>8%) stocks.
    *   **`range_eff` (<0.25):** Efficiency ratio to filter out "bar-coding" charts.

### Step 3: Behavior & Pattern Intelligence
**Goal:** Score the "constructiveness" of the chart (Compression & Accumulation).
*   **Core Concept: Anchored VWAP (AVWAP).** Anchors from the start of the consolidation or the ATS anomaly date.
*   **Decision Lanes:**
    *   **Lane A (Expanded):** Stock has already moved (`ret_60d` > 35%). Momentum play.
    *   **Lane B (Latent):** Stock is quiet (`ret_60d` < 25%). Squeeze play.
*   **Scoring Metrics (0-100):**
    *   **`compression_score`:** Ratio of (High-Low Range) to (ATR). Higher is better (tighter).
    *   **`vol_persist_60d`:** % of days where volume > 0.7 * ADV. Measures sustained interest.
    *   **`absorption_count`:** Count of days with high volume but low price range (hidden buying).
    *   **`vwap_dist_pct`:** Distance from AVWAP. Closer is better (mean reversion/support).

### Step 4: Market Regime (The Traffic Light)
**Goal:** Determine global risk-on/risk-off sizing multipliers.
*   **Inputs:** SPY, VIX, IWM/SPY Ratio, HYG/TLT Ratio.
*   **Logic:**
    *   **Trend:** SPY > SMA20 > SMA50 (+1 point).
    *   **Vol:** VIX < 16 (+1), VIX > 22 (-1).
    *   **Credit:** HYG/TLT Ratio trending up (Risk On).
*   **Outputs:**
    *   **BULL:** Full sizing (1.25x).
    *   **NEUTRAL:** Normal sizing (1.0x).
    *   **BEAR:** Reduced sizing (0.5x or 0.0x).

  Step 4: Market Regime Filter
   * Scoring Formula: regime_score (0-100) derived from:
       * Trend Points: SPY vs. Fast/Slow SMAs.
       * Vol Points: VIX level and trend.
       * Risk-On Points: IWM/SPY and HYG/TLT ratio trends.
   * Ranking/Outcome: Determines the risk_mult (position sizing multiplier) applied in Step 7.

### Step 5: The Entry Trigger
**Goal:** Generate actionable buy/short signals.
*   **Regime 1: BREAKOUT**
    *   **Setup:** Tight consolidation (`range_pct` < 15%).
    *   **Trigger:** Close > `Range_High` + Buffer (0.1%).
    *   **Confirmation:** Volume > 1.25x Moving Average.
    *   **Validation:** Close must be above AVWAP.
*   **Regime 2: LATENT (Squeeze)**
    *   **Setup:** High compression score (>20), High volume persistence (>0.60).
    *   **Trigger:** Price "pinned" to VWAP (distance < 1%).
    *   **Signal:** Latent triggers allow entry *before* the breakout if structure is perfect.

  Step 5: Entry Trigger & Watchlist
   * Scoring Formula (`watch_score`):
       * Starts with base points: 60 for Entry signals, 30 for Watchlist.
       * Bonuses: vwap_unpinned (+4), vol_expansion (+3), acceptance (+3), and distance from
         anchored VWAP.
       * Regime-Specific: Tighter ranges boost Breakout scores; higher compression boosts
         Latent scores.
       * Penalties: Large deductions for failure reasons like vwap_pinned or
         polarity_conflict.
   * Ranking: Uses action_tier (2=ENTRY, 1=WATCH, 0=RESEARCH) as the primary sort, then
     watch_score.


---

## 4. Intraday Gamma Gate (Steps 97-99)

This is the sophisticated "second opinion" engine running closer to execution time.

### Step 97: Options Snapshot
*   **Action:** Fetches full option chain (All strikes, all expiries) for signal candidates.
*   **Standardization:** Normalizes data from AlphaVantage/Questrade into a standard Parquet schema.


### Step 98: Topology Scanner
**Goal:** Map the "terrain" of the options market.
*   **Metrics:**
    *   **GEX (Gamma Exposure):** Net Gamma at every strike.
    *   **Call Wall:** Strike with highest Call GEX (Major Resistance).
    *   **Put Wall:** Strike with highest Put GEX (Major Support).
    *   **Gamma Neutral (Zero GEX):** The transition zone between volatility regimes.
    *   **Net Delta:** Directional bias of the options market (Bullish vs Bearish).

  Step 98: Options Scan (Gamma Topology)
   * Formula: gex = cp_sign * gamma * oi * multiplier * spot^2 * 0.01
       * Determines gamma_bias (UP/DOWN/NEUTRAL) and gamma_regime
         (PINNING/POCKET/TREND/RANGE).

### Step 99: The Gamma Gate (Decision Matrix)
**Goal:** Final GO/NO-GO decision.
*   **Inputs:** Step 5 Signal Direction (Long/Short) + Step 98 Topology.
*   **Long Logic:**
    1.  **Room to Run:** Is Current Price < Call Wall? (If Price > Call Wall, upside is capped/exhausted).
    2.  **Support:** Is Net GEX Positive? (Dealers dampening volatility).
    3.  **Flow:** Is Call Volume > Put Volume?
*   **Short Logic:**
    1.  **Room to Drop:** Is Current Price > Put Wall?
    2.  **Instability:** Is Net GEX Negative? (Dealers accelerating volatility).
*   **Output:**
    *   `GATE_OPEN`: Trade authorized.
    *   `GATE_CLOSED`: Trade blocked (e.g., trying to buy right into a Call Wall).

Step 99: Gamma Gate (Decision Matrix)
* Scoring Formula (`gate_score`):
    * score_raw = 0.30*gamma_sig + 0.25*trend_sig + 0.20*flow_sig + 0.15*pocket_sig +
        0.10*clearance_sig
    * gate_score = (score_raw + 1.0) / 2.0
* Ranking: Focuses on gate_pass (binary decision) based on a trade_threshold.


Step 114: Dual Sniper Engine
    * Scoring Formula (`side_score`):
        * LONG: 25% GEX, 18% Flow, 20% Trend, 22% Clearance, 15% Gravity.
        * SHORT: 35% GEX, 25% Flow, 10% Trend, 20% Clearance, 10% Gravity.
    * Ranking: Final execution priority is sorted by side_score descending. Requires a "2-window confirmation" (consistent signal for 30 minutes) before entry.

---

## 5. Execution & Risk (Step 6-7)

### Step 6: Risk Invalidation
**Goal:** Calculate Stops and Position Sizing.
*   **Stop Loss:** ATR-based trailing stop (usually 2x or 3x ATR from entry).
*   **Invalidation:** If price closes back inside the consolidation range (False Breakout).

### Step 7: Rank Allocator
**Goal:** Portfolio construction.
*   **Logic:**
    1.  Filter by Market Regime Multiplier (Step 4).
    2.  Rank candidates by `pattern_score` (Step 3).
    3.  Allocate equity based on account size and risk-per-trade (e.g., 1% risk).
    4.  Apply `max_open_positions` constraint.


Step 7: Rank Allocator
    * Ranking: Final prioritization for manual review and sizing:
    * Sorted by action_tier (Desc),  then watch_score (Desc), then review_rank (Asc).



---

## Summary of Key Decision Metrics (The "Cheat Sheet")

| Metric | Source | Good Value (Long) | Meaning |
| :--- | :--- | :--- | :--- |
| **ATS Z-Score** | Step 1 | `> 2.0` | Heavy dark pool buying detected. |
| **Adv USD** | Step 2 | `> $2M` | Stock is liquid enough to trade. |
| **ATR %** | Step 2 | `1.5% - 6%` | Stock moves enough to profit, not too crazy. |
| **Compression** | Step 3 | `> 50` | Price coil is very tight (energy stored). |
| **Vol Persistence** | Step 3 | `> 0.60` | Constant accumulation volume (no gaps). |
| **AVWAP Dist** | Step 3 | `-1% to +2%` | Price is holding the institutional average price. |
| **Market Score** | Step 4 | `> 70` | General market (SPY) is in an uptrend. |
| **Vol Expansion** | Step 5 | `True` | Breakout is supported by volume. |
| **Call Wall** | Step 98 | `> Current Price` | Dealers not yet suppressing price (room to move). |
| **Net GEX** | Step 98 | `> 0` | Low volatility, "grind up" environment. |
