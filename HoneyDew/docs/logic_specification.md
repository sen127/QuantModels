# HoneyDew Logic Specification (Prod v6)

Last reviewed: 2026-03-18  
Primary source of truth: code in `HoneyDew/scripts/` (especially `run_all.sh`, `step4_market_regime.py`, `step5_entry_trigger.py`, `step5_v6e_system10_gate.py`, `step7_rank_allocator.py`).

## 1) Orchestration Overview
HoneyDew runs in two execution blocks:
1. Core nightly block (signal generation and sizing)
2. Sniper intraday block (options-aware execution validation)

`run_all.sh` default runtime profile (prod v6):
1. `RUN_CORE_BLOCK=1`
2. `RUN_STEP5_V6_GATE=1`
3. `RUN_STEP5_V6_DYNAMIC_PRIORITY=1`
4. `RUN_STEP5_V6_AUX_OUTPUTS=0`
5. `RUN_STEP5_SIGNALS_SIDECAR=0`
6. `RUN_CORE_MINIMAL_OUTPUTS=1`
7. `RUN_STEP6=0`
8. `RUN_STEP7=1`
9. `RUN_COMBINED_SIGNAL_LEDGER=0`
10. `RUN_SNIPER_BLOCK=1`

## 2) Core Pipeline (Nightly)

### Step 1: ATS anomaly ingestion
Script: `step1_ats_anomaly.py`

Purpose:
1. Build ATS anomaly candidates from FINRA ATS weekly data.
2. Keep both candidate and weekly history views.

Output shape:
1. Candidate list by tier (T1/T2)
2. Weekly aggregation history

### Step 2: Tradability filter
Script: `step2_liquidity_vol.py`

Purpose:
1. Filter candidates on liquidity/volatility/capability constraints.
2. Keep only names tradable under production constraints.

### Step 3: Price-structure and lane classification
Script: `step3_vwap_behavior.py`

Purpose:
1. Build AVWAP/compression/behavior features.
2. Assign lane context used by downstream entry logic (`B_LATENT`, `MID`, `A_EXPANDED`).

### Step 4: Market regime model
Script: `step4_market_regime.py`

Current regime model is deterministic points-based (not HMM/Markov in prod):
1. Trend points from SPY relative to SMA fast/slow and SMA fast vs slow
2. Volatility points from VIX level and VIX-vs-SMA relation
3. Risk-on points from IWM/SPY and HYG/TLT trend
4. Macro stress penalty when VIX is high and credit is weak

Labeling:
1. `BULL` if `total_points >= 2`
2. `BEAR` if `total_points <= -1`
3. `NEUTRAL` otherwise

Sizing output:
1. `regime_score` normalized to 0..100
2. `risk_mult` from score buckets
3. `is_peak_bull` when `regime == BULL` and score >= 90

### Step 5: Entry trigger and base direction
Script: `step5_entry_trigger.py`

Purpose:
1. Build entry/watch/research rows with full feature snapshot.
2. Apply direction model (default in prod is `factor_v4_tight`).
3. Emit the canonical Step5 entry table.

Important notes:
1. Step5 always appends the universe ledger to `HoneyDew/data/signals/step5_universe_history.parquet`.
2. Sidecar `step5_signals_*` outputs are disabled in prod by default.

### Step 5 v6 gate: System selection layer
Script: `step5_v6e_system10_gate.py`

Purpose:
1. Map Step5 rows to v6 long/short system rules.
2. Assign `v6_system_id`, `v6_priority`, stop cap, and system priors.
3. Emit a single combined v6 table used by Step7.

Current prod configuration:
1. Long rules loaded from v6.1 + v6.2 + v6.3 catalogs
2. Short suite set by `STEP5_V6_SHORT_SUITE` (prod default: `v6.3hybrid` via `run_all.sh`)
3. Dynamic priority overrides loaded from `config/v6_dynamic_priority.json`

### Step 5b enrichment
Script: `step5b_enrich_universe.py`

Purpose:
1. Enrich step5 universe history with metadata used by downstream components.
2. Maintain:
   - `step5b_enriched_history.parquet`
   - `step5b_enriched_recent30d.parquet`

### Step 7: Rank allocator and order sheet
Script: `step7_rank_allocator.py`

Purpose:
1. Convert v6-gated signals into trade-sheet/orders with risk sizing.
2. Apply policy/readiness checks.

Sizing stack:
1. Base risk budget from `equity` and `risk-pct`
2. Kelly prior by signal class
3. Regime multiplier and class multiplier
4. Hard cap by per-position risk budget

Nightly Step7 defaults in `run_all.sh`:
1. Slippage cap disabled (`STEP7_NIGHTLY_DISABLE_SLIPPAGE_CAP=1`)
2. VWAP gate disabled (`STEP7_NIGHTLY_DISABLE_VWAP_GATE=1`)
3. Blocked output disabled (`--no-blocked-output`)

## 3) Sniper Intraday Block

### Step 97: Options fetch universe
Script: `step97_hd_download_options.py`

Current prod behavior:
1. Build rolling 10-business-day ticker set from Step5b history.
2. Write one stable file (in-place refresh):
   - `HoneyDew/data/signals/step97_intraday_tickers.parquet`
   - `HoneyDew/data/signals/step97_intraday_tickers.txt`

### Step 98: Options topology scan
Script: `step98_hd_options_scan.py`

Purpose:
1. Compute options feature topology from Step97 chains.
2. Output features used by Step99.

### Step 99: Gamma gate
Script: `step99_gamma_gate.py`

Purpose:
1. Apply options gate logic to intraday setup state.
2. Produce latest snapshot for execution engine.

### Step 114: Dual sniper engine
Script: `step114_dual_sniper_engine.py`

Purpose:
1. Final intraday action engine using Step99 snapshot and live state.
2. Write actions/candidates/state under `data/live/step114`.

## 4) Active Storage Layout (Prod)

### `HoneyDew/data/tape` (active)
Append-only recorded step artifacts used for reproducibility/research replay.

Typical core files (tier-suffixed in current prod run_all):
1. `step01_candidates_T1.parquet`
2. `step01_candidates_T2.parquet`
3. `step01_history_T1.parquet`
4. `step01_history_T2.parquet`
5. `step02_T1.parquet`
6. `step02_T2.parquet`
7. `step03_T1.parquet`
8. `step03_T2.parquet`
9. `step04.parquet`
10. `step05_T1.parquet`
11. `step05_T2.parquet`
12. `step05_v6_T1.parquet`
13. `step05_v6_T2.parquet`
14. Optional when `RUN_STEP5_V6_AUX_OUTPUTS=1`: `step05_v6_blocked_T*.parquet`, `step05_v6_decisions_T*.parquet`

### `HoneyDew/data/signals` (active)
1. `step5_universe_history.parquet`
2. `step5b_enriched_history.parquet`
3. `step5b_enriched_recent30d.parquet`
4. `step97_intraday_tickers.parquet`
5. `step97_intraday_tickers.txt`

Deprecated/stale areas:
1. `HoneyDew/data/v5_gate` is legacy v5 state and not part of active v6 orchestration.
2. `active_signals_combined.*` is only generated when `RUN_COMBINED_SIGNAL_LEDGER=1`.

## 5) Regime Semantics Used Downstream
Step7 derives `v6_regime8` from Step4 + VIX state:
1. `PEAK_BULL_VIX_UP`
2. `PEAK_BULL_VIX_DN`
3. `BULL_VIX_UP`
4. `BULL_VIX_DN`
5. `NEUTRAL_VIX_UP`
6. `NEUTRAL_VIX_DN`
7. `BEAR_VIX_UP`
8. `BEAR_VIX_DN`

This 8-state label is used for reporting and policy logic, while `market_regime` and `risk_mult` remain the primary execution inputs.

## 6) What Is Not Part of Prod Logic
1. Markov/HMM regime switching models are not currently in production Step4.
2. v5 cooldown/block tapes are not consumed by v6 runtime.
3. Step6 is optional and disabled by default in the nightly prod path.

## 7) Audit Checklist for Parity
For any production refactor, parity must hold on:
1. Same Step5 v6 signal keys
2. Same `v6_system_id` assignment
3. Same `v6_priority` source and value (given same dynamic JSON)
4. Same Step7 readiness outcomes (unless a gate is explicitly toggled)
5. Same order rows and risk budgets within float tolerance
