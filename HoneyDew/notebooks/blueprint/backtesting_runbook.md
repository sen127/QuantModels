#Last run on: backtesting data of June 2025 

Step 2
/usr/local/bin/python3 HoneyDew/scripts/step2_liquidity_vol.py \
  --in-csv HoneyDew/data/outputs/step1_candidates_2025-06-16_T2.csv \
  --out-dir HoneyDew/data/outputs \
  --min-adv 2000000 \
  --min-atr-pct 0.01 \
  --max-atr-pct 0.08 \
  --latent-adv-mult 0.5 \
  --vol-persist-window 60 \
  --vol-persist-mult 0.6 \
  --min-vol-persist 0.40 \
  --capability-window 60 \
  --min-capability 0.25 \
  --pause-sec 0.0 \
  --source yahoo \
  --verbose

Step 3
/usr/local/bin/python3 HoneyDew/scripts/step3_vwap_behavior.py \
  --in-csv HoneyDew/data/outputs/step2_tradable_step1_candidates_2025-06-16_T1.csv \
  --out-dir HoneyDew/data/outputs \
  --lookback-days 180 \
  --asof-date 2025-06-16 \
  --cache-dir HoneyDew/data/cache/ohlcv \
  --rank-mode lanes \
  --show-top 30 \
  --pause-sec 0.0 \
  --verbose

/usr/local/bin/python3 HoneyDew/scripts/step3_vwap_behavior.py \
  --in-csv HoneyDew/data/outputs/step2_tradable_step1_candidates_2025-06-16_T2.csv \
  --out-dir HoneyDew/data/outputs \
  --lookback-days 180 \
  --asof-date 2025-06-16 \
  --cache-dir HoneyDew/data/cache/ohlcv \
  --rank-mode lanes \
  --show-top 30 \
  --pause-sec 0.0 \
  --verbose

Step 5
/usr/local/bin/python3 HoneyDew/scripts/step5_entry_trigger.py \
  --in-csv HoneyDew/data/outputs/step3_ranked_step2_tradable_step1_candidates_2025-06-16_T2.csv \
  --out-dir HoneyDew/data/outputs \
  --asof-date 2025-06-16 \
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
  --cache-dir HoneyDew/data/cache/ohlcv \
  --verbose \
  --show-top 50

Step 6
/usr/local/bin/python3 HoneyDew/scripts/step6_risk_invalidation.py \
  --in-csv HoneyDew/data/outputs/step5_signals_step3_ranked_step2_tradable_step1_candidates_2025-06-16_T2.csv \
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
  --tag T2b_long_breakout_only \
  --allow-long 1 \
  --allow-short 0 \
  --allow-latent 0 \
  --allow-breakout 1 \
  --verbose
Outputs:
  • Machine pipeline artifacts: HoneyDew/data/outputs/
  • Human latest CSVs: HoneyDew/data/reports/ (stepXX_latest.csv; tiered steps also write stepXX_T2_latest.csv)
