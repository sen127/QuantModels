HoneyDew Runbook (v2 Updated)

Purpose
  This runbook defines every step of the HoneyDew pipeline. It explains:
    • What each step does
    • Why it exists
    • How to run it
    • Key parameters
    • What to expect from outputs
  The goal is to give full operational clarity without overlong explanations.

----------------------------------------------------------------------------------------------------
STEP 1 — ATS ANOMALY (Institutional Activity Filter)
----------------------------------------------------------------------------------------------------
Role
  Identify stocks with abnormal ATS participation (Tier 1 or Tier 2). This is the institutional
  activity filter that seeds all downstream logic.

Notes
  • FINRA reporting delays are normal. T1 and T2 may have different <LATEST> weeks.
  • This step does not determine trades. It only creates the universe.

Commands
  Tier 1:
    /usr/local/bin/python3 HoneyDew/scripts/step1_ats_anomaly.py \
      --ats-dir HoneyDew/data/ats_raw \
      --out-dir HoneyDew/data/outputs \
      --tier-mode T1 --verbose

  Tier 2:
    /usr/local/bin/python3 HoneyDew/scripts/step1_ats_anomaly.py \
      --ats-dir HoneyDew/data/ats_raw \
      --out-dir HoneyDew/data/outputs \
      --tier-mode T2 --verbose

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
    --pause-sec 0 \
    --verbose \
    --show-top 25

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
    --cache-dir HoneyDew/data/cache/ohlcv \
    --verbose

Definitions
  Entry Regime
    • LATENT = watchlist, not yet ready
    • BREAKOUT = structural expansion detected

  Entry Signal
    • 1 = valid trade today
    • 0 = skip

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
    --verbose

Key Exit Types
  • stop_loss
  • range_break_fail
  • vwap_accept_X
  • trailing_stop_lock_YR
  • time_stop_XX
  • dead_exit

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

Outputs
  • step6_trades_<stem>_<TAG>.csv
  • Full P&L summary printed in console

Interpretation
  Step 6 is where edge manifests. You will immediately see:
    • Win rate
    • Mean R
    • Distribution shape
    • Which exit types dominate
  This is the final output of the entire system.

----------------------------------------------------------------------------------------------------
END OF RUNBOOK
----------------------------------------------------------------------------------------------------
