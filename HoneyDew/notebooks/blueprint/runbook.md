HoneyDew Runbook (v2 Updated)

Purpose
  This runbook defines every step of the HoneyDew pipeline. It explains:
    • What each step does
    • Why it exists
    • How to run it
    • Key parameters
    • What to expect from outputs
  The goal is to give full operational clarity without overlong explanations.

Outputs
  • Machine pipeline artifacts: HoneyDew/data/outputs/
  • Human latest CSVs: HoneyDew/data/reports/ (stepXX_latest.csv; tiered steps also write stepXX_T2_latest.csv)

----------------------------------------------------------------------------------------------------
STEP 1 — ATS ANOMALY (Institutional Activity Filter)
----------------------------------------------------------------------------------------------------
Role
  Identify stocks with abnormal ATS participation (Tier 1 or Tier 2). This is the institutional
  activity filter that seeds all downstream logic.

Notes
  • FINRA reporting delays are normal. T1 and T2 may have different <LATEST> weeks.
  • This step does not determine trades. It only creates the universe.

Key Parameters
  • --exclude-etf
      Prevents ETF arbitrage and index flow from polluting ATS anomaly signals. Keeps the universe focused on single-name equity flow.

  • --min-history 6
      Requires at least 6 weeks of ATS data before Z-scores are computed. Prevents newly listed or sporadic tickers from generating unstable anomalies.

  • --lookback 12
      Baseline window (weeks) used to define normal ATS behavior. Shorter lookbacks increase sensitivity, longer lookbacks increase stability.

  • --min-venues 3
      Requires the anomaly to be present across at least 3 ATS venues. This rewards breadth and reduces one-off prints.

  • --min-weekly-shares 50000
      Weekly liquidity floor. Filters out tiny names where ATS prints are not practically tradable.

  • --venue-alpha 0.35
      Weights venue breadth into the institutional score. Higher values increase preference for multi-venue urgency.

Commands
  Tier 1:
    /usr/local/bin/python3 HoneyDew/scripts/step1_ats_anomaly.py \
      --ats-dir market_data/raw/ats/finra \
      --out-dir HoneyDew/data/outputs \
      --tier-mode T1 \
      --exclude-etf \
      --lookback 12 \
      --min-history 6 \
      --min-venues 3 \
      --min-weekly-shares 50000 \
      --venue-alpha 0.35 \
      --verbose

  Tier 2:
    /usr/local/bin/python3 HoneyDew/scripts/step1_ats_anomaly.py \
      --ats-dir market_data/raw/ats/finra \
      --out-dir HoneyDew/data/outputs \
      --tier-mode T2 \
      --exclude-etf \
      --lookback 12 \
      --min-history 6 \
      --min-venues 3 \
      --min-weekly-shares 50000 \
      --venue-alpha 0.35 \
      --verbose

Outputs
  • step1_candidates_<LATEST>_T1.csv
  • step1_candidates_<LATEST>_T2.csv
  • Weekly agg history + archives

Interpretation
  • A name appearing here means institutions are active in its flow.
  • Tier 1 = clean institutional names. Tier 2 = noisier but higher potential rotation plays.

----------------------------------------------------------------------------------------------------
STEP 2 — Liquidity + Volatility Filter (Hard Tradability Gate)
----------------------------------------------------------------------------------------------------
Role
  Convert ATS universe into “tradable universe.” This prevents dead tickers and fake volatility.

Key Filters
  • ADV ≥ 2M
  • ATR% between 1% and 8%
  • Volume persistence 60d ≥ 0.40
  • Latent ADV multiplier helps coiled setups
  • Capability guardrail = avoids dead movers

Commands (T1/T2 identical except the input)
  /usr/local/bin/python3 HoneyDew/scripts/step2_liquidity_vol.py \
    --in-csv step1_candidates_<LATEST>_T?.csv \
    --out-dir HoneyDew/data/outputs \
    --cache-dir HoneyDew/data/cache/ohlcv \
    --max-cache-age-days 1 \
    --min-adv 2000000 \
    --min-atr-pct 0.01 \
    --max-atr-pct 0.08 \
    --latent-adv-mult 0.5 \
    --vol-persist-window 60 \
    --vol-persist-mult 0.6 \
    --min-vol-persist 0.40 \
    --capability-window 60 \
    --min-capability 0.25 \
    --source yahoo \
    --pause-sec 0 \
    --verbose

Outputs
  • step2_metrics_<stem>.csv
  • step2_tradable_<stem>.csv

Interpretation
  • A name surviving Step 2 is a valid swing vehicle.
  • This is where 60 percent of garbage dies. The rest moves on.

----------------------------------------------------------------------------------------------------
STEP 3 — VWAP Behavior + Structural Context (Compression Logic)
----------------------------------------------------------------------------------------------------
Role
  Assign structure and context to tradable names:
    • compression_score
    • absorption_count
    • VWAP behavior
    • Lanes (A_EXPANDED, MID, B_LATENT)

Critical Understanding
  • Step 3 does NOT generate trades.
  • It builds the radar. Step 5 will decide entries.

Commands
/usr/local/bin/python3 HoneyDew/scripts/step3_vwap_behavior.py \
  --in-csv step2_tradable_<stem>.csv \
  --out-dir HoneyDew/data/outputs \
  --lookback-days 180 \
  --asof-date YYYY-MM-DD \
  --cache-dir HoneyDew/data/cache/ohlcv \
  --cache-fresh-days 4 \
  --refresh-buffer-bdays 10 \
  --rank-mode lanes \
  --pause-sec 0 \
  --verbose \
  --show-top 25

Note: The --asof-date should match your intended evaluation date (live: today) and also controls which date is displayed as last_date.

Temporal Buffer
  • --refresh-buffer-bdays 10
      When refreshing OHLCV, only pulls the most recent 10 business days instead of re-downloading the entire lookback.
      Impact: Faster daily runs and lower probability of Yahoo rate limiting.

Outputs
  • step3_metrics_<stem>.csv
  • step3_ranked_<stem>.csv

Interpretation of Lanes
  • B_LATENT = compressed, potential future expansion
  • MID = neutral, may rotate into strength or collapse
  • A_EXPANDED = late move, often avoid for fresh entries

Manual Review Guidelines
  • High compression_score
  • absorption_count ≥ 1
  • ATR% in sweet spot
  • VWAP distance not extreme
  This is where conviction is built.

----------------------------------------------------------------------------------------------------
STEP 4 — Market Regime (Macro Tilt)
----------------------------------------------------------------------------------------------------
Role
  Determine macro bias (BULL, BEAR, NEUTRAL). Controls directional aggressiveness.

Command
  /usr/local/bin/python3 HoneyDew/scripts/step4_market_regime.py \
    --out-dir HoneyDew/data/outputs \
    --lookback-days 365 \
    --pause-sec 0 \
    --verbose

Rules
  • BULL → allow more longs, shorts only if A+
  • BEAR → favor shorts, longs only if A+
  • NEUTRAL → reduce size everywhere

----------------------------------------------------------------------------------------------------
STEP 5 — Entry Trigger + Execution Filter (Timing Engine)
----------------------------------------------------------------------------------------------------
Role
  Convert Step 3 context into actual actionable entries. Strict filtering removes noise and chases.

Command
/usr/local/bin/python3 HoneyDew/scripts/step5_entry_trigger.py \
  --in-csv step3_ranked_<stem>.csv \
  --out-dir HoneyDew/data/outputs \
  --asof-date YYYY-MM-DD \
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
  --cache-dir HoneyDew/data/cache/ohlcv \
  --verbose \
  --show-top 50

Definitions
  Entry Regime
    • LATENT = watchlist, not yet ready
    • BREAKOUT = structural expansion detected

  Entry Signal
    • 1 = valid trade today
    • 0 = skip

Sensitivity and Anchor Settings
  • --vwap-pin-pct 0.003
      Tightness filter for VWAP pinning. Requires price to be within 0.3 percent of anchored VWAP to be considered pinned or compressed.
      Loosening increases signal count but degrades quality.

  • --anomaly-anchor-pre-bdays and --anomaly-anchor-post-bdays
      Temporal link between delayed ATS data and today’s price action.
      The anchored VWAP and behavior tests are computed using an anchor window around the ATS anomaly week.
      This is the core alignment mechanism that connects 2 to 4 week delayed flow to current execution.

Why a BREAKOUT can be skipped
  • breakout_range_too_wide
  • no_break (already happened)
  • no_acceptance
  • no_tight_range
  • no_vol_expansion
  • not_near_edge

Interpretation
  Step 5 is intentionally strict. Fewer signals = better signals.

Output Files
  • step5_entry_<stem>.csv
  • step5_signals_<stem>.csv

Actionable (Live) Trades
  • Actionable trades come from Step 5, not Step 6.
  • Filter rows where last_date == asof_date, entry_signal == 1, and (for long-only) entry_direction == LONG and accept_long == 1.
  • watch_direction / watch_signal are informational only.

----------------------------------------------------------------------------------------------------
STEP 6 — Risk, Invalidations, Exits (Trade Engine)
----------------------------------------------------------------------------------------------------
Role
  Convert valid signals into fully simulated trades including:
    • Position sizing
    • Hard stops
    • Range invalidation
    • VWAP acceptance
    • Trailing stops
    • Time stops
    • Dead-move rejection
    • Output P&L and R statistics

Command Template
  /usr/local/bin/python3 HoneyDew/scripts/step6_risk_invalidation.py \
    --in-csv step5_signals_<stem>.csv \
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
    --tag <TAG> \
    --verbose \
    --allow-long {0/1} \
    --allow-short {0/1} \
    --allow-latent {0/1} \
    --allow-breakout {0/1} \

Key Exit Types
  • stop_loss
  • range_break_fail
  • vwap_accept_X
  • trailing_stop_lock_YR
  • time_stop_XX
  • dead_exit

Exit Parameters Worth Highlighting
  • --dead-bars 5 and --dead-vol-mult 0.7
      Inactivity exit. If price stalls and volume drops below 70 percent of average for 5 bars, the trade exits to avoid opportunity cost.

  • --trail-lock-r 0.75
      Capital protection rule. After trailing is active, lock at least 0.75R once the trade has achieved the trail start threshold.

Filtering Logic
  Optional flags:
    --allow-long {0/1}
    --allow-short {0/1}
    --allow-latent {0/1}
    --allow-breakout {0/1}

Live Deployment Recommendation
  Best performing configuration:
    • allow-long = 1
    • allow-short = 0
    • allow-breakout = 1
    • allow-latent = 0

  Alternative preset: Mixed mode (longs and shorts)
    • allow-long = 1
    • allow-short = 1
    • allow-breakout = 1
    • allow-latent = 1

Example (LIVE_MIXED):
  /usr/local/bin/python3 HoneyDew/scripts/step6_risk_invalidation.py \
    --in-csv step5_signals_<stem>.csv \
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
    --verbose \
    --allow-long 1 \
    --allow-short 1 \
    --allow-latent 1 \
    --allow-breakout 1 \

Example (LIVE_BREAKOUT_LONG):
  /usr/local/bin/python3 HoneyDew/scripts/step6_risk_invalidation.py \
    --in-csv step5_signals_<stem>.csv \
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
    --verbose \
    --allow-long 1 \
    --allow-short 0 \
    --allow-latent 0 \
    --allow-breakout 1 \

Interpretation
  Step 6 is where edge manifests. You will immediately see:
    • Win rate
    • Mean R
    • Distribution shape
    • Which exit types dominate
  This is the final output of the entire system.

  Note: Step 6 simulates outcomes over the prior scan-days window; it is for evaluation and risk rules, while live execution uses Step 5’s actionable rows.

----------------------------------------------------------------------------------------------------
STEP 7 — Rank + Allocate (Trade Sheet Builder)
----------------------------------------------------------------------------------------------------
Role
  Convert Step 5 signals into a practical trade sheet and orders list.
  This step applies market regime sizing, per-trade risk budgeting, and minimum diversification rules.

Command Template
  /usr/local/bin/python3 HoneyDew/scripts/step7_rank_allocator.py \
    --in-csv step5_signals_<stem>.csv \
    --out-dir HoneyDew/data/outputs \
    --risk-dollars 50 \
    --side BOTH \
    --min-trades 3 \
    --fill-min-trades-from WATCH \
    --fill-risk-mult 0.25 \
    --include-tier0 \
    --regime-csv HoneyDew/data/outputs/step4.csv \
    --asof-date YYYY-MM-DD \
    --verbose

Key Parameters
  • --regime-csv
      Uses Step 4 market regime output to apply a market risk multiplier that scales per-trade risk budget.

  • --include-tier0
      Allows filling from lower-conviction buckets when you do not have enough high-conviction trades.

  • --fill-risk-mult 0.25
      Safety valve. Filled trades are sized at 25 percent of the normal position so diversification does not introduce dumb risk.

Outputs
  • step7_trade_sheet_<asof>_<tier>.csv
  • step7_orders_<asof>_<tier>.csv

Interpretation
  Step 7 can change what is actually tradable now due to slippage caps and readiness checks.
  It does not change the Step 5 watch_score math. It applies execution realism.

----------------------------------------------------------------------------------------------------
STEP 8 — Trade Management (Live Exits and Updates)
----------------------------------------------------------------------------------------------------
Role
  Apply daily trade management rules to open positions and generate exit actions.
  This step is where you translate the model’s exit framework into day-to-day execution.

Command Template
  /usr/local/bin/python3 HoneyDew/scripts/step8_trade_manager.py \
    --in-trade-sheet HoneyDew/data/outputs/step7_trade_sheet_<asof>_<tier>.csv \
    --out-dir HoneyDew/data/outputs \
    --cache-dir HoneyDew/data/cache/ohlcv \
    --asof-date YYYY-MM-DD \
    --verbose

Outputs
  • step8_actions_<asof>_<tier>.csv
  • step8_positions_<asof>_<tier>.csv

Interpretation
  Step 8 should be treated as the operational layer. It does not generate new signals.
  It manages entries already selected in Step 7 and maintains exit discipline.

----------------------------------------------------------------------------------------------------
END OF RUNBOOK
----------------------------------------------------------------------------------------------------
