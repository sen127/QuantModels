# HoneyDew Test Methodology

## 1) Test Categories

### A. Data Integrity and Coverage Tests
Goal: verify we have usable upstream data and classify failures correctly.

What is tested:
- Step97 raw fetch status per ticker-date.
- Step97 processed options write success.
- Step98 feature row coverage vs Step5B universe.
- Step99 snapshot ticker presence and core-field presence.
- Step102 eligibility reason attribution.

Primary outputs:
- `reason_counts.csv`
- `step99_layer_diagnostics.csv`
- `coverage_thresholds.csv`
- `status_<YYYY-MM-DD>.parquet`

### B. Feature Correctness Tests (Gamma Topology)
Goal: ensure gamma features are computed consistently and safely.

What is tested:
- Core fields non-null checks (`net_gex`, wall strengths, `gamma_regime`).
- Wall fallback behavior when directional sign is sparse.
- Spot sourcing consistency and `spot_source` traceability.
- Liquidity metrics consistency (`median_spread_pct`, `oi_concentration`).
- Placeholder behavior (`missing_chain` rows must be explicit, never dropped).

### C. Gating/Decision Logic Tests
Goal: ensure Step99 decisioning is reproducible and audit-ready.

What is tested:
- `has_features` and `gamma_core_valid` logic.
- Intraday merge does not overwrite core gamma fields.
- `decision` distribution (`TRADE_NOW`, `WAIT`, `SKIP`) and reasons.
- Coverage CSV existence for each run.

### D. Backtest Evaluation Tests
Goal: measure strategy quality and stability after data/feature integrity is validated.

What is tested:
- Win-rate by holding horizon (e.g., D1..D15).
- Target-hit rates (e.g., peak > 0%, peak > 2%).
- Median/mean returns net of fees.
- Confidence intervals (Wilson lower bound where applicable).
- Cohort segmentation (market-cap, regime, liquidity buckets).

### E. Gravity Phase Tests (Step110 -> Step111 -> Step112)
Goal: build and validate a 20-business-day per-signal timeline that combines returns and gamma floor/ceiling dynamics without silent row loss.

What is tested:
- Fixed timeline completeness: every signal has `day_idx = 0..H` rows (`H=20` default).
- Gamma source priority and attribution:
  - Step99 snapshot by date/ticker
  - Step98 fallback by date/ticker
  - explicit missing with `gamma_source=missing` and non-empty `gamma_reason`
- Gravity feature sanity:
  - masses (`M_c`, `M_p`) in `[0, 1]`
  - distances non-negative
  - attraction terms non-negative
  - `p_up` in `[0, 1]`
  - invalid wall ordering flagged (`wall_order_invalid`)
- Event labeling correctness:
  - `is_mfe_day`, `is_mdd_day`, `is_peak_day`
  - `post_peak_dd_3`, `post_peak_dd_5`
- Predictive dataset quality:
  - next-day target generation
  - regime one-hot encoding in regression
  - cross-sectional `pressure_eff_z` (same-date z-score) availability

Primary outputs:
- `gravity_phase_panel_20d.parquet`
- `gravity_signal_summary.csv`
- `gravity_avg_paths_long.csv`
- `gravity_avg_paths_short.csv`
- `gravity_regression_daily.csv`
- `gravity_regression_event.csv`
- `gravity_sanity_failures.csv`
- `event_day_deltas.csv`
- `regression/regression_metrics.json`

## 2) Standard Failure Taxonomy

Expected reason buckets include:
- `eligible`
- `missing_chain`
- `missing_from_step98`
- `core_null`
- `core_columns_missing`
- `ticker_missing_in_snap`
- `no_step99_snap` / `no_step99_dir`
- `liquidity:*`

Expected Step97 status buckets include:
- `ok`
- `rate_limited`
- `rate_limited_final`
- `no_data`
- `schema_error`
- `http_error`

Gravity-specific flags/reasons include:
- `gamma_source in {step99, step98, missing}`
- `gamma_reason` explicit for all rows (for example `ok`, `core_null`, `no_snapshot`, `no_price_day`)
- `wall_order_invalid`
- `pressure_missing`

## 3) Hard Invariants

Pipeline quality gates currently target:
- `missing_from_step98_rate == 0`
- `core_null_rate <= 0.05`
- `ticker_missing_in_snap_rate <= 0.02`
- `spot_missing_rate <= 0.02`
- `eligible_rate` non-decreasing vs baseline when enforced.

Gravity phase quality gates target:
- Timeline completeness:
  - `rows_per_signal == H+1` for all signals included in Step110 output.
- Join safety:
  - no silent gamma drops; missing gamma must be explicit (`gamma_source=missing`).
- Sanity:
  - `gravity_sanity_failures` under 1% of gamma-available rows.
- Research signal strength:
  - monotonic separation check on pressure buckets (descriptive).
  - walk-forward predictive quality target (when enabled) around `AUC > 0.55` with stable calibration.

## 4) Run Sequence

Recommended execution order:
1. Step97 fetch (two-pass with resume + rerun-status).
2. Step97 status gate check.
3. Step98 feature generation.
4. Step99 gate snapshot.
5. Step102 maturity panel rebuild.
6. Diagnostics generation and threshold checks.
7. Backtest metric evaluation.

Gravity phase execution order:
1. Run Step110 panel builder (returns + gamma joins + gravity features):
   - `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/scripts/step110_build_gravity_phase_panel.py`
2. Run Step111 plots and aggregates:
   - `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/scripts/step111_gravity_plots_and_metrics.py`
3. Run Step112 regressions and event separation:
   - `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/scripts/step112_gravity_regression.py`
4. Review outputs in:
   - `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/data/backtests/reports/gravity_phase/`

## 5) Gravity Feature Policy

Feature conventions:
- Returns:
  - LONG favorable return: `(P_t / P_0) - 1`
  - SHORT favorable return: `(P_0 / P_t) - 1`
- Epsilon:
  - `epsilon = max(0.002 * spot_used, 0.1 * ATR20)` (default behavior via configured fractions)
- Attraction:
  - `A_c = M_c / (d_c + epsilon)^alpha`
  - `A_p = M_p / (d_p + epsilon)^alpha`
- Pressure:
  - `pressure_raw = A_c - A_p`
  - `pressure_eff = pressure_raw / (R_norm^gamma)` where `R_norm` prefers ADV, then market cap fallback.

Missing-data policy:
- Never drop timeline rows due to missing gamma.
- Never forward-fill walls across dates.
- Missing values remain `NaN` with explicit flags/reasons.

## 6) Plot/Regression Standards

Step111 required plots:
- Return paths (LONG/SHORT, cohorts).
- Pressure paths (LONG/SHORT, cohorts).
- MFE-aligned pressure plot (`days_to_mfe`).
- Predictive scatter (`pressure_eff` vs next-day favorable return).

Step112 required model behavior:
- Logit + OLS include:
  - `pressure_eff`
  - cross-sectional `pressure_eff_z`
  - `W_atr`
  - `align_flag`
  - one-hot `gamma_regime`
- Event-separation report compares pressure at MFE vs MDD.

## 7) Interpretation Rule

Never interpret backtest alpha until data coverage and diagnostic thresholds pass.

If diagnostics fail, treat conclusions as non-actionable and fix upstream layers first.
