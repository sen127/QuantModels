Outputs:
  • Machine pipeline artifacts: HoneyDew/data/outputs/
  • Human latest CSVs: HoneyDew/data/reports/ (stepXX_latest.csv; tiered steps also write stepXX_T2_latest.csv)

#step 1: ATS Anomaly Detection
python3 HoneyDew/scripts/step1_ats_anomaly.py \
  --ats-dir market_data/raw/ats/finra \
  --out-dir HoneyDew/data/outputs \
  --tier-mode T2 \
  --verbose

/usr/local/bin/python3 HoneyDew/scripts/step1_ats_anomaly.py \
  --ats-dir market_data/raw/ats/finra \
  --out-dir HoneyDew/data/outputs \
  --tier-mode T1 \
  --exclude-etf \
  --lookback 12 \
  --min-history 6 \
  --min-venues 3 \
  --min-weekly-shares 50000 \
  --std-floor-abs 1000 \
  --std-floor-frac 0.15 \
  --venue-alpha 0.35 \
  --verbose

python3 HoneyDew/scripts/step1_ats_anomaly.py \
  --ats-dir market_data/raw/ats/finra \
  --out-dir HoneyDew/data/outputs \
  --tier-mode T1 \
  --verbose

Step 2
/usr/local/bin/python3 HoneyDew/scripts/step2_liquidity_vol.py \
  --in-csv HoneyDew/data/outputs/step1_candidates_2025-12-29_T1.csv \
  --out-dir HoneyDew/data/outputs \
  --source yahoo \
  --lookback-days 260 \
  --cache-dir HoneyDew/data/cache/ohlcv \
  --max-cache-age-days 1 \
  --pause-sec 0 \
  --verbose

  /usr/local/bin/python3 HoneyDew/scripts/step2_liquidity_vol.py \
  --in-csv HoneyDew/data/outputs/step1_T1.csv \
  --out-dir HoneyDew/data/outputs \
  --source yahoo \
  --lookback-days 260 \
  --cache-dir HoneyDew/data/cache/ohlcv \
  --max-cache-age-days 0 \
  --refresh-buffer-bdays 0 \
  --pause-sec 0 \
  --verbose

  /usr/local/bin/python3 HoneyDew/scripts/step2_liquidity_vol.py \
  --in-csv HoneyDew/data/outputs/step1_candidates_2025-12-15_T2.csv \
  --out-dir HoneyDew/data/outputs \
  --source yahoo \
  --lookback-days 260 \
  --cache-dir HoneyDew/data/cache/ohlcv \
  --max-cache-age-days 1 \
  --refresh-buffer-bdays 10 \
  --pause-sec 0 \
  --verbose

Step 3 (latest)

/usr/local/bin/python3 HoneyDew/scripts/step3_vwap_behavior.py \
  --in-csv HoneyDew/data/outputs/step2_tradable_step1_candidates_2025-12-15_T2.csv \
  --out-dir HoneyDew/data/outputs \
  --lookback-days 180 \
  --asof-date 2026-01-22 \
  --cache-dir HoneyDew/data/cache/ohlcv \
  --rank-mode lanes \
  --pause-sec 0 \
  --verbose \
  --show-top 25

/usr/local/bin/python3 HoneyDew/scripts/step3_vwap_behavior.py \
  --in-csv HoneyDew/data/outputs/step2_T2.csv \
  --out-dir HoneyDew/data/outputs \
  --lookback-days 180 \
  --cache-dir HoneyDew/data/cache/ohlcv \
  --cache-fresh-days 1 \
  --refresh-buffer-bdays 10 \
  --rank-mode lanes \
  --pause-sec 0 \
  --verbose \
  --show-top 25

Step 4
/usr/local/bin/python3 HoneyDew/scripts/step4_market_regime.py \
  --out-dir HoneyDew/data/outputs \
  --cache-dir HoneyDew/data/raw/market_raw \
  --cache-fresh-bdays 0 \
  --verbose

Step 5 (latest)

Watchlist - conservative

/usr/local/bin/python3 HoneyDew/scripts/step5_entry_trigger.py \
  --in-csv HoneyDew/data/outputs/step3_ranked_step2_tradable_step1_candidates_2025-12-15_T2.csv \
  --out-dir HoneyDew/data/outputs \
  --scan-days 20 \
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
  --enable-watchlist \
  --cache-dir HoneyDew/data/cache/ohlcv \
  --verbose \
  --show-top 50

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

Step 6 (latest, mixed)

/usr/local/bin/python3 HoneyDew/scripts/step6_risk_invalidation.py \
  --in-csv HoneyDew/data/outputs/step5_T2.csv \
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
  both sides
/usr/local/bin/python3 HoneyDew/scripts/step7_rank_allocator.py \
  --in-csv HoneyDew/data/outputs/step5_T2.csv \
  --out-dir HoneyDew/data/outputs \
  --risk-dollars 50 \
  --side BOTH \
  --min-trades 3 \
  --fill-min-trades-from WATCH \
  --fill-risk-mult 0.25 \
  --include-tier0 \
  --regime-csv HoneyDew/data/outputs/step4.csv \
  --verbose

  long only
/usr/local/bin/python3 HoneyDew/scripts/step7_rank_allocator.py \
  --in-csv HoneyDew/data/outputs/step5_entry_step3_ranked_step2_tradable_step1_candidates_2025-12-15_T2.csv \
  --out-dir HoneyDew/data/outputs \
  --asof-date 2025-12-08 \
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
  --asof-date 2025-12-08 \
  --risk-dollars 50 \
  --regime-csv HoneyDew/data/outputs/step4_market_regime_2026-01-16.csv \
  --side SHORT \
  --min-trades 3 \
  --fill-min-trades-from RESEARCH \
  --fill-risk-mult 0.25 \
  --include-tier0 \
  --verbose

  Step 8
  /usr/local/bin/python3 HoneyDew/scripts/step8_exit_logic.py \
  --in-trade-sheet HoneyDew/data/outputs/step7_trade_sheet_2026-01-20.csv \
  --asof-date
  --out-dir HoneyDew/data/outputs \
  --cache-dir HoneyDew/data/cache \
  --trail-mode atr \
  --trail-atr-mult 1.5 \
  --time-stop-days 10 \
  --verbose

  -----------
  Yes, now you restart the full live pipeline from Step 1, but do it cleanly and in the correct order. I’ll give you the exact commands and the correct logic so you don’t corrupt the run.

Below is the proper sequence for moving from backtesting mode to live mode.

⸻

✔ Step 1: Rebuild Step 1 fresh (ATS anomaly detection)

Command

Run it exactly from the project root:

python3 HoneyDew/scripts/step1_ats_anomaly.py \
  --ats-dir market_data/raw/ats/finra \
  --out-dir HoneyDew/data/outputs \
  --tier T2 \
  --weeks 52 \
  --verbose

If you want both tiers:

python3 HoneyDew/scripts/step1_ats_anomaly.py \
  --ats-dir market_data/raw/ats/finra \
  --out-dir HoneyDew/data/outputs \
  --tier T1 \
  --weeks 52 \
  --verbose

Output you should see:
	•	step1_candidates_<YYYY-MM-DD>_T2.csv
	•	step1_weekly_agg_history_T2.csv
	•	step1_weekly_agg_history_T1.csv

This is your live ATS universe.

⸻

✔ Should you delete previous outputs first?

Yes.
Delete only the old outputs (they are archived), keep the ATS data.

Run this:

rm -rf HoneyDew/data/outputs/*
mkdir -p HoneyDew/data/outputs

ATS stays untouched:

market_data/raw/ats/finra     ← KEEP


⸻

✔ Do NOT delete OHLCV cache

You already fixed step 3’s cache freshness. It will auto refresh stale tickers.

No need to delete or clear:

HoneyDew/data/cache/ohlcv

If a ticker is stale, step 3 will download fresh.

⸻

✔ After Step 1, the normal live sequence is:

Step 2: Liquidity + volatility constraints

python3 HoneyDew/scripts/step2_liquidity_vol.py \
  --in-csv HoneyDew/data/outputs/step1_candidates_<DATE>_T2.csv \
  --out-dir HoneyDew/data/outputs \
  --source yahoo \
  --lookback-days 260 \
  --verbose

Step 3: VWAP behavior + regime labeling

python3 HoneyDew/scripts/step3_vwap_behavior.py \
  --in-csv HoneyDew/data/outputs/step2_tradable_step1_candidates_<DATE>_T2.csv \
  --out-dir HoneyDew/data/outputs \
  --cache-dir HoneyDew/data/cache/ohlcv \
  --lookback-days 260 \
  --verbose

Step 4: Market regime

python3 HoneyDew/scripts/step4_market_regime.py \
  --out-dir HoneyDew/data/outputs \
  --verbose

Step 5: Entry signals

python3 HoneyDew/scripts/step5_entry_trigger.py \
  --in-csv HoneyDew/data/outputs/step3_ranked_step2_tradable_step1_candidates_<DATE>_T2.csv \
  --out-dir HoneyDew/data/outputs \
  --cache-dir HoneyDew/data/cache/ohlcv \
  --lookback-days 260 \
  --verbose

Step 6: Risk + invalidation + sizing

Use the breakout long profile:

python3 HoneyDew/scripts/step6_risk_invalidation.py \
  --in-csv HoneyDew/data/outputs/step5_signals_*.csv \
  --out-dir HoneyDew/data/outputs \
  --cache-dir HoneyDew/data/cache/ohlcv \
  --account-size 10000 \
  --risk-pct 0.005 \
  --max-hold-days 20 \
  --atr-stop-mult 2.0 \
  --trail-start-r 1.5 \
  --trail-lock-r 0.75 \
  --range-fail-days 3 \
  --range-fail-buffer-atr 0.25 \
  --vwap-accept-bars 2 \
  --vwap-buffer-atr 0.10 \
  --dead-bars 5 \
  --dead-vol-mult 0.7 \
  --allow-long 1 \
  --allow-short 0 \
  --allow-breakout 1 \
  --allow-latent 0 \
  --tag LIVE \
  --verbose


⸻

✔ Summary: You can now restart Step 1 safely

You archived everything. Cache logic is correct. OHLCV freshness fixed.
Now just restart Step 1, then run 2 → 3 → 4 → 5 → 6 in live mode.

If you want, I can:
	•	generate a one-command master script to run steps 1–6 automatically
	•	simplify naming
	•	auto timestamp output folders
	•	auto-purge stale files
	•	produce a daily cron-like runner

Just say the word.
