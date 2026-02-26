exhaustive list of the decision-making parameters for each specified step in the HoneyDew pipeline.

  Step 1: step1_ats_anomaly.py
  This step identifies stocks with unusual trading activity in Alternative Trading Systems (ATS), often called "dark pools."


   * Anomaly Detection Thresholds:
       * z_threshold (default: 2.0): Minimum Z-score of weekly ATS shares versus its historical mean to be flagged as anomalous.
       * pct_threshold (default: 0.90): Minimum percentile rank of weekly ATS shares to be flagged.
       * pct_anomaly_min_z (default: -999.0): A floor on the Z-score for anomalies flagged only by percentile, preventing signals on activity that is declining but still high relative to a sparse history.


   * Data Filtering & History:
       * lookback (default: 12 weeks): The rolling window for calculating historical mean and standard deviation.
       * min_history (default: 6 weeks): Minimum number of weeks of data required to calculate statistics for a symbol.
       * min_venues (default: 3): Minimum number of unique ATS venues (e.g., JPM-X, CSFB-CROSS) that must report trading in a stock for it to be considered.
       * min_weekly_shares (default: 50,000): Minimum total shares traded in a week for a stock to be considered.
       * tier_mode (default: ALL): Filters data for specific FINRA tiers (Tier 1 for highly liquid stocks, Tier 2 for less liquid).


   * Scoring & Calculation:
       * std_floor_abs (default: 1,000.0): An absolute floor for the standard deviation of weekly shares to prevent Z-scores from becoming infinitely large for very stable tickers.
       * std_floor_frac (default: 0.15): A proportional floor on the standard deviation (as a fraction of the mean) to stabilize Z-scores.
       * venue_alpha (default: 0.35): A multiplier controlling how much the number of participating venues boosts the final institutional score, rewarding widespread interest.
       * min_insti_score (default: 0.0): A final quality filter on the computed institutional score.

  Step 2: step2_liquidity_vol.py
  This step filters the anomaly candidates from Step 1 for tradability, ensuring they have sufficient liquidity and a suitable volatility profile.


   * Liquidity & Volume Filters:
       * min_adv_usd (default: 1,000,000): The primary liquidity gate: minimum Average Daily Volume in dollar terms.
       * latent_adv_mult (default: 0.5): A secondary, more permissive ADV check. A stock can pass if its dollar volume is above min_adv_usd * latent_adv_mult AND it shows strong volume persistence.
       * vol_persist_window (default: 60 days): The lookback period for the volume persistence check.
       * min_vol_persist (default: 0.40): The minimum fraction of days within the persistence window where volume exceeds a threshold (adv * vol_persist_mult). This identifies stocks with sustained interest,
         not just a one-day spike.


   * Volatility & Range Filters:
       * min_atr_pct (default: 0.01): Minimum Average True Range (ATR) as a percentage of price. Filters out stocks that don't move enough to be profitable.
       * max_atr_pct (default: 0.08): Maximum ATR as a percentage of price. Filters out stocks that are excessively volatile and unpredictable.
       * max_range_eff (default: 0.25): Filters out stocks where the average daily range is a very high percentage of its price, which can indicate inefficient, gappy movement.
       * min_capability (default: 0.25): Minimum price movement ((high-low)/close) over the capability_window, ensuring the stock has a demonstrated ability to trend.


   * Calculation Windows:
       * adv_window (default: 20 days): Rolling window for calculating Average Daily Volume.
       * atr_window (default: 14 days): Rolling window for calculating Average True Range.
       * capability_window (default: 60 days): Window for the "capability" metric.


  Step 3: step3_vwap_behavior.py
  This step analyzes the price behavior of tradable candidates, scoring and ranking them based on patterns that suggest consolidation and potential for a breakout.


   * Pattern Scoring & Feature Calculation:
       * compression_window (default: 10 days): Lookback window for calculating the compression_score, which measures how tightly price is consolidating.
       * absorption_window (default: 20 days): Lookback window for counting absorption_count events, which are days with high volume but a narrow price range, suggesting large orders are being filled without
         moving the price.


   * Lane Classification & Ranking:
       * rank_mode (default: lanes): The primary sorting logic. "lanes" mode intelligently groups stocks into "Expanded" (already moving) vs. "Latent" (coiling for a move) categories.
       * lane_a_ret60_min (default: 0.35): Minimum 60-day return for a stock to be classified as "Lane A" (already in an uptrend).
       * lane_b_ret60_max (default: 0.25): The maximum absolute 60-day return for a stock to be considered "Lane B" (latent/consolidating). This ensures stocks that have already moved significantly are not
         misclassified.


   * Capability & Liveness Filters (for Lane B):
       * travel_window (default: 60 days): Lookback period for capability and volume persistence metrics.
       * min_travel_60d (default: 0.15): A capability floor for "Lane B," requiring the stock to have moved at least 15% over the last 60 days to ensure it's not "dead money."
       * min_vol_persist (default: 0.25): A liquidity persistence floor for "Lane B," ensuring continued interest in the stock.


  Step 4: step4_market_regime.py
  This step produces a simple, robust market regime label (BULL, NEUTRAL, BEAR) to avoid fighting the overall market trend.


   * Core Trend & Volatility Proxies:
       * spy_symbol (default: SPY): The ticker for the primary market index (S&P 500).
       * sma_fast / sma_slow (defaults: 20, 50): Moving average periods for the market index to determine the primary trend.
       * vix_symbol (default: ^VIX): The ticker for the volatility index.
       * vix_low / vix_high (defaults: 16.0, 22.0): Thresholds for VIX levels that define low (bullish) and high (bearish) volatility environments.


   * Risk-On / Breadth Proxies:
       * iwm_symbol (default: IWM): Small-cap ETF proxy. When IWM outperforms SPY, it's a "risk-on" signal.
       * hyg_symbol (default: HYG): High-yield ("junk") bond ETF proxy. When HYG outperforms government bonds, it indicates appetite for credit risk.
       * ratio_sma (default: 50 days): The moving average period used on the IWM/SPY and HYG/TLT ratios to determine their trend.


   * Scoring & Sizing:
       * score_bull / score_neutral / score_caution (defaults: 70, 50, 35): Thresholds based on the final regime_score (0-100) that determine the recommended portfolio risk multiplier (e.g., 1.25x for BULL,
         0.50x for CAUTION).

  Step 5: step5_entry_trigger.py
  This step scans for the final entry trigger, confirming a breakout from the consolidation patterns identified in previous steps.


   * Breakout Regime Parameters:
       * cons_bars (default: 10): The lookback window to define the consolidation range.
       * accept_closes (default: 2): The number of consecutive closes required outside the range to confirm a breakout.
       * buffer_pct / buffer_atr_mult (defaults: 0.001, 0.0): Defines a volatility-adjusted buffer around the consolidation range to create the final trigger levels.
       * vol_mult (default: 1.25): The required volume expansion factor on the breakout day.
       * breakout_range_max_pct (default: 0.15): A filter to ignore stocks that are consolidating in a range that is too wide.


   * Latent Regime Parameters:
       * latent_vwap_min (default: 0.01): Minimum required price distance from VWAP to trigger a signal.
       * latent_compression_min (default: 20.0): Minimum required compression_score from Step 3.
       * latent_volpersist_min (default: 0.60): Minimum required volume persistence from Step 3.
       * latent_trigger_bps (default: 20): Defines the trigger as a basis-point offset from the current price, used for names that are coiling but haven't broken a clear range.


   * Shared & General Parameters:
       * vwap_pin_pct (default: 0.003): If the price is too close ("pinned") to the VWAP, breakout signals are suppressed as the stock may be directionless.
       * max_anomaly_age_bdays (default: auto): A decay timer that suppresses signals if the original Step 1 institutional activity is too old.

  Step 97: step97_hd_download_options.py
  This step is responsible for downloading the options chain data (OI, volume, greeks) for the candidate tickers.


   * Data Source & Ticker Selection:
       * source (default: "alphavantage"): The data provider for options.
       * build_rolling (default: False): If true, it first rebuilds the list of tickers to download by analyzing recent signals from Step 5B.
       * rolling_bdays / top_n (defaults: 20, 200): Parameters to control the rolling ticker selection, keeping the universe focused on recent, high-scoring candidates.


   * API Control:
       * historical (default: False): Whether to fetch historical options data for a specific date or realtime data.
       * max_attempts / backoff_base_seconds (defaults: 10, 2.0): Controls the retry and exponential backoff logic to handle transient API errors and rate limits.
       * max_inflight (default: 1): Limits the number of concurrent API requests to be polite to the provider.

  Step 98: step98_hd_options_scan.py
  This step processes the raw options data, calculating key gamma exposure (GEX) metrics and identifying important structural levels.


   * Input Data Source:
       * snapshot_source (default: "auto"): "auto" uses a Postgres database first with a file fallback; "db" uses the database exclusively.
       * asof_date / asof_hhmm: Specifies the exact date and time snapshot to process.


   * Feature Calculation Parameters:
       * trend_bars (default: 8): The number of 15-minute bars used to calculate the short-term intraday trend state.
       * trend_deadzone (default: 0.20): A neutral zone for the trend's Z-score; if the slope is not statistically significant, the trend is "FLAT".
       * pin_pct (default: 0.01): The percentage threshold to determine if a stock is at "pin risk" (trading very close to a major gamma wall).
       * pocket_quantile (default: 0.20): Defines a "gamma pocket" as a strike price where the gamma exposure is in the bottom 20% of the distribution, indicating a zone of low resistance and potential for
         rapid price movement.


  Step 99: step99_gamma_gate.py
  This step acts as the final decision gate, fusing the Step 98 options features with the Step 5B candidates to produce a final, scored list of tradeable setups.


   * Decision Matrix Scoring Weights (Implicit):
       * gamma_signal: 30% weight
       * trend_signal: 25% weight
       * flow_signal: 20% weight
       * pocket_signal: 15% weight
       * clearance_signal: 10% weight


   * Gating Thresholds:
       * trade_threshold (default: 0.50): The minimum final gate_score required to produce a TRADE_NOW decision.
       * long_neg_regime_threshold (default: 0.65): A higher, stricter entry threshold for long trades if the options-derived gamma bias is negative.
       * max_spread_pct (default: 3.0): A hard gate that rejects candidates if their options have excessively wide bid-ask spreads, indicating poor liquidity.
       * min_target_ret, min_target_distance_atr: Hard gates that reject signals if the potential reward (distance to target) is too small relative to the risk or ATR.


   * Persistence Filter:
       * min_streak (default: 2): Requires a signal to be present for at least two consecutive 15-minute snapshots before it becomes actionable, filtering out noise.
       * max_flip_rate (default: 0.50): Rejects signals that are unstable and frequently flip between "WAIT" and "TRADE_NOW".


  Step 114: step114_dual_sniper_engine.py
  This is the execution engine that consumes Step 99 signals, manages positions, and applies risk management rules.


   * Candidate Gating & Entry Logic:
       * confirm_windows (default: 2): The number of consecutive 15-minute snapshots for which a candidate must pass all gates before an entry is executed.
       * long_enter_threshold / short_enter_threshold (defaults: 0.58, 0.64): The final side_score thresholds required for entry.
       * min_clearance_atr (default: 0.70): The minimum required distance to the next major gamma wall, measured in ATRs, ensuring there is room for the trade to move.
       * min_entry_rr (default: 0.75): A hard gate requiring a minimum reward/risk ratio for any new trade.


   * Sniper Timing Logic (Pullback/Reversal Entry):
       * sniper_timing_enabled (default: True): Enables a specific tactic that waits for a price pullback to a key level (like a gamma wall or VWAP) before entering, rather than chasing a breakout.
       * sniper_reversal_wall_atr_max (default: 2.5): Price must be within this distance (in ATRs) of a key support/resistance wall to trigger the sniper entry.
       * sniper_reversal_trend_z_min (default: 0.05): Requires the intraday trend to show early signs of reversing in the desired direction.


   * Position & Risk Management:
       * max_positions (default: 5): The maximum number of concurrent active positions.
       * max_hold_bdays (default: 20): The maximum time to hold a position before a time-based exit.
       * trailing_dd (default: 0.05): A 5% drawdown from a position's peak profit will trigger a trailing stop.
       * day5_kill_enabled (default: True): Automatically exits any position that is unprofitable after 5 business days.
       * replace_margin (default: 0.04): A new trade candidate's score must be at least 4% higher than the score of the weakest existing position to justify replacing it.