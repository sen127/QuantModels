Outputs:
  • Machine pipeline artifacts: HoneyDew/data/outputs/
  • Human latest CSVs: HoneyDew/data/reports/ (stepXX_latest.csv; tiered steps also write stepXX_T2_latest.csv)

mkdir -p /Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/data/archive/runs/$(date +%Y-%m-%d_%H%M%S)

./HoneyDew/scripts/run_all.sh



Step 1: ATS Anomaly Detection

This step identifies abnormal institutional volume in dark pools.

--tier-mode (T1/T2): T1 focuses on liquid blue-chip names, while T2 targets noisier but higher-potential rotation plays.

--lookback (12): The number of weeks used to calculate the "normal" baseline volume. Shorter lookbacks make the model more sensitive to recent changes.

--min-venues (3): Requires activity across at least 3 unique dark pools. This rewards "breadth," ensuring the signal isn't just one off-market block trade.

--min-weekly-shares (50,000): A liquidity floor to prevent tiny, illiquid stocks from appearing as anomalies.

--std-floor-abs (1000) & --std-floor-frac (0.15): These prevent Z-score "blowups" in stocks that usually have zero dark pool volume, ensuring the "anomaly" is statistically meaningful.

--venue-alpha (0.35): A multiplier that boosts the insti_score if volume is spread across many different venues, signaling broad institutional urgency.

--exclude-etf: This is vital. It prevents your ATS signal from being "polluted" by arbitrage flow in ETFs (like SPY or IWM). It ensures your Alpha is coming from individual companies.

--min-history 6: This requires a stock to have at least 6 weeks of ATS data before it can be an anomaly. This prevents "newly listed" or "sporadic" tickers from creating fake Z-scores.


python3 HoneyDew/scripts/step1_ats_anomaly.py \
  --ats-dir market_data/raw/ats/finra \
  --out-dir HoneyDew/data/outputs \
  --tier-mode T1 \
  --verbose

/usr/local/bin/python3 HoneyDew/scripts/step1_ats_anomaly.py \
  --ats-dir market_data/raw/ats/finra \
  --out-dir HoneyDew/data/outputs \
  --tier-mode T2 \
  --exclude-etf \
  --lookback 12 \
  --min-history 6 \
  --min-venues 3 \
  --min-weekly-shares 50000 \
  --std-floor-abs 1000 \
  --std-floor-frac 0.15 \
  --venue-alpha 0.35 \
  --verbose


Step 2: Liquidity & Volatility Filter

This acts as a "hard gate" to ensure the stocks are actually tradable.

--min-adv (2,000,000): Average Daily Volume floor. High values ensure you can enter and exit without significant slippage.

--min-atr-pct (0.01) & --max-atr-pct (0.08): The "Goldilocks" zone for volatility. It rejects "dead" stocks (too stable) and "chaotic" ones (too wild to manage risk).

--min-vol-persist (0.40): Requires that volume stays consistently high over 60 days, filtering out "one-day-wonder" pump-and-dump stocks.

--min-capability (0.25): Ensures the stock has a historical range large enough to actually hit your profit targets.

--refresh-buffer-bdays 10: This tells the script that when it refreshes the price cache, it only grabs the last 10 days instead of the whole year.

Impact: If you are running this daily, this saves bandwidth and prevents Yahoo Finance from rate-limiting you (getting you banned).

/usr/local/bin/python3 HoneyDew/scripts/step2_liquidity_vol.py \
  --in-csv HoneyDew/data/outputs/step1_T1.csv \
  --out-dir HoneyDew/data/outputs \
  --source yahoo \
  --lookback-days 260 \
  --cache-dir HoneyDew/data/cache/ohlcv \
  --max-cache-age-days 1 \
  --refresh-buffer-bdays 10 \
  --pause-sec 0.1 \
  --min-adv-usd 1000000 \
  --min-atr-pct 0.015 \
  --max-atr-pct 0.08 \
  --min-vol-persist 0.55 \
  --min-capability 0.25 \
  --verbose


/usr/local/bin/python3 HoneyDew/scripts/step2_liquidity_vol.py \
  --in-csv HoneyDew/data/outputs/step1_T2.csv \
  --out-dir HoneyDew/data/outputs \
  --source yahoo \
  --lookback-days 260 \
  --cache-dir HoneyDew/data/cache/ohlcv \
  --max-cache-age-days 1 \
  --refresh-buffer-bdays 10 \
  --pause-sec 0.1 \
  --min-adv-usd 750000 \
  --min-atr-pct 0.02 \
  --max-atr-pct 0.10 \
  --min-vol-persist 0.50 \
  --min-capability 0.25 \
  --verbose



Step 3: VWAP Behavior & Lanes

Assigns structural context to identify where a stock is in its cycle.

--rank-mode lanes: Groups stocks into A_EXPANDED (already moved), MID (neutral), or B_LATENT (compressed/coiled).

--asof-date: Crucial for backtesting; it truncates price data to a specific date to prevent "lookahead bias" (knowing what happened tomorrow).

This script has the most nuanced settings which will define your "Missed Fills" report:

--vwap-pin-pct 0.003: This is a "tightness" filter. It requires the price to be within 0.3% of the VWAP to be considered "compressed". If you loosen this to 0.004 (as seen in your "Loosened" profile), you get more signals but lower quality.

--anomaly-anchor-pre/post-bdays: This is the "Temporal Link" we discussed earlier. It anchors the VWAP logic specifically to a window around the ATS anomaly week. This is the "brain" of the system that aligns the 3-week-old data with today's price.

/usr/local/bin/python3 HoneyDew/scripts/step3_vwap_behavior.py \
  --in-csv HoneyDew/data/outputs/step2_T1.csv \
  --out-dir HoneyDew/data/outputs \
  --lookback-days 260 \
  --cache-dir HoneyDew/data/cache/ohlcv \
  --cache-fresh-days 1 \
  --refresh-buffer-bdays 3 \
  --rank-mode lanes \
  --min-travel-60d 0.20 \
  --min-vol-persist 0.40 \
  --pause-sec 0.1 \
  --anchor latest \
  --verbose \
  --show-top 25


/usr/local/bin/python3 HoneyDew/scripts/step3_vwap_behavior.py \
  --in-csv HoneyDew/data/outputs/step2_T2.csv \
  --out-dir HoneyDew/data/outputs \
  --lookback-days 260 \
  --cache-dir HoneyDew/data/cache/ohlcv \
  --cache-fresh-days 1 \
  --refresh-buffer-bdays 3 \
  --rank-mode lanes \
  --min-travel-60d 0.15 \
  --min-vol-persist 0.30 \
  --pause-sec 0.1 \
  --anchor latest \
  --verbose \
  --show-top 25

Step 4

/usr/local/bin/python3 HoneyDew/scripts/step4_market_regime.py \
  --out-dir HoneyDew/data/outputs \
  --cache-dir HoneyDew/data/raw/market_raw \
  --cache-fresh-bdays 0 \
  --verbose

Step 5: Entry Trigger (The Timing Engine)

This is the most sensitive script, determining the exact "Buy" or "Watch" signals.

--scan-days: If set to 20, it looks for any signal that occurred in the last month; if set to 1, it only looks for signals today.

--cons-bars (10): The window used to define the "tight" consolidation range.

--breakout-range-max-pct (0.15): Rejects breakouts if the range was wider than 15%. This protects your Risk/Reward ratio.

--buffer-atr-mult (0.5): Dynamically widens your entry trigger based on current volatility, preventing you from being "faked out" by normal price noise.

--accept-closes (2): Requires the price to close outside the range for 2 consecutive days to confirm the breakout isn't a "trap".

--vol-mult (1.25): Requires a 25% volume spike to confirm institutional "urgency" during the breakout.

--max-anomaly-age-bdays (25): Rejects signals if the Step 1 dark pool activity is more than 5 weeks old, as the "institutional edge" has likely decayed.

Watchlist - conservative

/usr/local/bin/python3 HoneyDew/scripts/step5_entry_trigger.py \
  --in-csv HoneyDew/data/outputs/step3_T1.csv \
  --out-dir HoneyDew/data/outputs \
  --scan-days 1 \
  --lookback-days 365 \
  --cons-bars 10 \
  --buffer-pct 0.001 \
  --buffer-atr-mult 0.5 \
  --buffer-cap-pct 0.02 \
  --breakout-range-max-pct 0.15 \
  --accept-closes 2 \
  --vol-ma 20 \
  --vol-mult 1.25 \
  --vwap-pin-pct 0.003 \
  --range-max-pct 0.12 \
  --edge-pct 0.02 \
  --vol-build-mult 1.05 \
  --latent-vwap-min 0.01 \
  --latent-compression-min 20 \
  --latent-volpersist-min 0.60 \
  --latent-absorption-min 0 \
  --latent-trigger-bps 20 \
  --max-anomaly-age-bdays 25 \
  --anomaly-anchor-pre-bdays 5 \
  --anomaly-anchor-post-bdays 25 \
  --cache-dir HoneyDew/data/cache/ohlcv \
  --verbose \
  --show-top 50

--enable-watchlist \
--skip-5b  \


/usr/local/bin/python3 HoneyDew/scripts/step5_entry_trigger.py \
  --in-csv HoneyDew/data/outputs/step3_T2.csv \
  --out-dir HoneyDew/data/outputs \
  --scan-days 1 \
  --lookback-days 365 \
  --cons-bars 10 \
  --buffer-pct 0.001 \
  --buffer-atr-mult 0.5 \
  --buffer-cap-pct 0.02 \
  --breakout-range-max-pct 0.22 \
  --accept-closes 2 \
  --vol-ma 20 \
  --vol-mult 1.10 \
  --vwap-pin-pct 0.005 \
  --range-max-pct 0.20 \
  --edge-pct 0.02 \
  --vol-build-mult 1.05 \
  --latent-vwap-min 0.01 \
  --latent-compression-min 10 \
  --latent-volpersist-min 0.50 \
  --latent-absorption-min 0 \
  --latent-trigger-bps 15 \
  --max-anomaly-age-bdays 25 \
  --anomaly-anchor-pre-bdays 5 \
  --anomaly-anchor-post-bdays 25 \
  --cache-dir HoneyDew/data/cache/ohlcv \
  --verbose \
  --show-top 50


To remove parquet logs

python3 - << 'EOF'
import pandas as pd

path = "HoneyDew/data/signals/step5b_enriched_history.parquet"

df = pd.read_parquet(path)

# remove rows where asof_date = today
df = df[df["asof_date"] != "2026-01-26"]

df.to_parquet(path, index=False)
print("Removed today's Step5 universe log safely.")
EOF



Watchlist - loosened
/usr/local/bin/python3 HoneyDew/scripts/step5_entry_trigger.py \
  --in-csv HoneyDew/data/outputs/step3_T1.csv \
  --out-dir HoneyDew/data/outputs \
  --scan-days 20 \
  --lookback-days 365 \
  --cons-bars 10 \
  --buffer-pct 0.001 \
  --buffer-atr-mult 0.5 \
  --buffer-cap-pct 0.02 \
  --breakout-range-max-pct 0.18 \
  --accept-closes 1 \
  --vol-ma 20 \
  --vol-mult 1.15 \
  --vwap-pin-pct 0.004 \
  --range-max-pct 0.12 \
  --edge-pct 0.02 \
  --vol-build-mult 1.05 \
  --latent-vwap-min 0.01 \
  --latent-compression-min 18 \
  --latent-volpersist-min 0.55 \
  --latent-absorption-min 0 \
  --latent-trigger-bps 20 \
  --max-anomaly-age-bdays 25 \
  --anomaly-anchor-pre-bdays 5 \
  --anomaly-anchor-post-bdays 25 \
  --enable-watchlist \
  --cache-dir HoneyDew/data/cache/ohlcv \
  --verbose \
  --show-top 50

Live - make sure to run watchlist before live
/usr/local/bin/python3 HoneyDew/scripts/step5_entry_trigger.py \
  --in-csv HoneyDew/data/outputs/step3_T2.csv \
  --out-dir HoneyDew/data/outputs \
  --scan-days 5 \
  --lookback-days 365 \
  --cons-bars 10 \
  --buffer-pct 0.001 \
  --buffer-atr-mult 0.5 \
  --buffer-cap-pct 0.02 \
  --breakout-range-max-pct 0.15 \
  --accept-closes 2 \
  --vol-ma 20 \
  --vol-mult 1.25 \
  --vwap-pin-pct 0.003 \
  --range-max-pct 0.12 \
  --edge-pct 0.02 \
  --vol-build-mult 1.05 \
  --latent-vwap-min 0.01 \
  --latent-compression-min 20 \
  --latent-volpersist-min 0.60 \
  --latent-absorption-min 0 \
  --latent-trigger-bps 20 \
  --max-anomaly-age-bdays 25 \
  --anomaly-anchor-pre-bdays 5 \
  --anomaly-anchor-post-bdays 25 \
  --cache-dir HoneyDew/data/cache/ohlcv \
  --verbose \
  --show-top 50

5b
/usr/local/bin/python3 HoneyDew/scripts/step5b_float_flow_enrichment.py --verbose

Optional overrides:

/usr/local/bin/python3 HoneyDew/scripts/step5b_float_flow_enrichment.py \
  --in-parquet HoneyDew/data/signals/step5_universe_history.parquet \
  --out-parquet HoneyDew/data/signals/

step5_universe_enriched_history.parquet \
  --show-top 50 --verbose


Step 6 (latest, mixed)

Step 6 & 7: Risk & Allocation

Your Step 6 commands use parameters that define your "Exit Logic" (Tab 7):

--dead-bars 5 & --dead-vol-mult 0.7: This is an "Inactivity Exit." If the stock doesn't move and volume drops below 70% of the average for 5 days, the model exits. This protects you from "Opportunity Cost"—sitting in a stock that is doing nothing.

--trail-lock-r 0.75: This is a "Capital Protection" rule. Once you are up 1.5R, it locks in at least 0.75R of profit.

These parameters control how much money you put into each trade.

--risk-pct (0.005): Risks 0.5% of your total account on each trade.

--atr-stop-mult (2.0): Places your stop loss 2.0 ATRs away from entry.

--min-trades (3): Ensures you have a diversified portfolio. If you only have 1 signal, it will "fill" the other 2 spots from your WATCHLIST or RESEARCH buckets at a reduced size (--fill-risk-mult 0.25).

--regime-csv: Automatically adjusts your position sizes based on the Step 4 market regime (e.g., trading larger in a BULL market and smaller in a BEAR market).


/usr/local/bin/python3 HoneyDew/scripts/step6_risk_invalidation.py \
  --in-csv HoneyDew/data/outputs/step5_T1.csv \
  --out-dir HoneyDew/data/outputs \
  --cache-dir HoneyDew/data/cache/ohlcv \
  --account-size 10000 \
  --risk-pct 0.005 \
  --max-hold-days 20 \
  --vwap-accept-bars 2 \
  --vwap-buffer-atr 0.10 \
  --range-fail-days 3 \
  --range-fail-buffer-atr 0.25 \
  --atr-stop-mult 2.0 \
  --dead-bars 5 \
  --dead-vol-mult 0.7 \
  --trail-start-r 1.5 \
  --trail-lock-r 0.75 \
  --tag LIVE_MIXED \
  --allow-long 1 \
  --allow-short 1 \
  --allow-latent 1 \
  --allow-breakout 1 \
  --verbose


Step 6 (latest, breakout long only)

/usr/local/bin/python3 HoneyDew/scripts/step6_risk_invalidation.py \
  --in-csv HoneyDew/data/outputs/step5_signals_step3_ranked_step2_tradable_step1_candidates_2025-12-15_T2.csv \
  --out-dir HoneyDew/data/outputs \
  --cache-dir HoneyDew/data/cache/ohlcv \
  --account-size 10000 \
  --risk-pct 0.005 \
  --max-hold-days 20 \
  --vwap-accept-bars 2 \
  --vwap-buffer-atr 0.10 \
  --range-fail-days 3 \
  --range-fail-buffer-atr 0.25 \
  --atr-stop-mult 2.0 \
  --dead-bars 5 \
  --dead-vol-mult 0.7 \
  --trail-start-r 1.5 \
  --trail-lock-r 0.75 \
  --tag LIVE_BREAKOUT_LONG \
  --allow-long 1 \
  --allow-short 0 \
  --allow-latent 1 \
  --allow-breakout 1 \
  --allowed-lanes MID \
  --verbose

Step 7

--include-tier0: This allows the script to pull from the "RESEARCH" bucket (low-conviction signals) if you don't have enough high-conviction trades.

--fill-risk-mult 0.25: Crucially, it sizes those "Tier 0" trades at 25% of a normal position. This is how you maintain a diversified portfolio without taking on "dumb risk."

  both sides
/usr/local/bin/python3 HoneyDew/scripts/step7_rank_allocator.py \
  --in-csv HoneyDew/data/outputs/step5_T2.csv \
  --out-dir HoneyDew/data/outputs \
  --equity 52854 \
  --risk-pct 0.01 \
  --side BOTH \
  --min-trades 3 \
  --fill-min-trades-from WATCH \
  --fill-risk-mult 0.25 \
  --include-tier0 \
  --regime-csv HoneyDew/data/outputs/step4.csv \
  --verbose

--no-step7b
--top-k 10 \

  long only
/usr/local/bin/python3 HoneyDew/scripts/step7_rank_allocator.py \
  --in-csv HoneyDew/data/outputs/step5_entry_step3_ranked_step2_tradable_step1_candidates_2025-12-15_T2.csv \
  --out-dir HoneyDew/data/outputs \
  --risk-dollars 50 \
  --regime-csv HoneyDew/data/outputs/step4_market_regime_2026-01-16.csv \
  --side LONG \
  --min-trades 3 \
  --fill-min-trades-from RESEARCH \
  --fill-risk-mult 0.25 \
  --include-tier0 \
  --verbose

  short only
/usr/local/bin/python3 HoneyDew/scripts/step7_rank_allocator.py \
  --in-csv HoneyDew/data/outputs/step5_entry_step3_ranked_step2_tradable_step1_candidates_2025-12-08_T2.csv \
  --out-dir HoneyDew/data/outputs \
  --risk-dollars 50 \
  --regime-csv HoneyDew/data/outputs/step4_market_regime_2026-01-16.csv \
  --side SHORT \
  --min-trades 3 \
  --fill-min-trades-from RESEARCH \
  --fill-risk-mult 0.25 \
  --include-tier0 \
  --verbose

Step 8: Exit Logic

/usr/local/bin/python3 HoneyDew/scripts/step8_exit_logic.py \
  --plans-parquet HoneyDew/data/signals/step7_plan_universe.parquet \
  --holdings-csv HoneyDew/data/outputs/Holdings.csv \
  --cache-dir HoneyDew/data/cache/ohlcv \
  --verbose

 --asof-date 2026-01-25 \
  --portfolio-value 50000 \


/usr/local/bin/python3 HoneyDew/scripts/step8_exit_logic.py \
  --plans-parquet HoneyDew/data/signals/step7_plan_universe.parquet \
  --holdings-csv HoneyDew/data/live/holdings_2026-01-25
  --asof-date 2026-01-25 \
  --cache-dir HoneyDew/data/cache/ohlcv \
  --prefer-cache \
  --vol-lookback 20 \
  --atr-z-reduce 1.0 \
  --atr-z-exit 2.0 \
  --verbose

Step 10a:
/usr/local/bin/python3 HoneyDew/scripts/step10a_ingest_broker_data.py \
  --txns-csv HoneyDew/data/live/transactions_2026-01-25.csv \
  --holdings-csv HoneyDew/data/live/holdings_2026-01-25.csv

Step 10
/usr/local/bin/python3 HoneyDew/scripts/step10_post_trade_analytics.py \
  --mode MONTHLY \
  --asof-date 2026-01-25 \
  --include-mtd \
  --overwrite

  --initial-cash 73078 \

Step 11
/usr/local/bin/python3 HoneyDew/scripts/
