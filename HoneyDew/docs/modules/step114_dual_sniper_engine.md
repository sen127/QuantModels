# Step114 Decision Book (Sniper v1)

## 1) Objective
Operate a two-sided options-structure strategy every 15 minutes, while keeping execution mode configurable (`LONG_ONLY`, `SHORT_ONLY`, `BOTH`).

## 2) Locked v1 Operating Contract
- Signal cadence: every 15 minutes.
- Confirmation: 2 consecutive windows (30 minutes) before entry.
- Rolling ticker/signal window: 20 business days.
- Max hold: 20 business days.
- Portfolio: 5 slots, `$10,000` per slot (`$50,000` target full allocation).
- Day-5 kill: if `REDD < 0` at business day 5 or later, force exit.

## 3) Two-Sided Score Formulas
`LONG_score = 0.25*gex + 0.18*flow + 0.20*trend + 0.22*up_clearance + 0.15*gravity_boost`

`SHORT_score = 0.35*gex + 0.25*flow + 0.10*trend + 0.20*down_clearance + 0.10*gravity_boost`

Entry thresholds:
- Long: `LONG_score >= 0.58`
- Short: `SHORT_score >= 0.64`

## 4) Component Definitions
- `gex`: gamma strength + normalized GEX magnitude + directional gamma alignment.
- `flow`: sigmoid transform of `flow_z_ticker` (or `flow_z` fallback), side-adjusted.
- `trend`: sigmoid transform of `trend_slope_z`, adjusted by `trend_state`.
- `up_clearance`: normalized `dist_to_call_wall_atr`.
- `down_clearance`: normalized `dist_to_put_wall_atr`.
- `gravity_boost`: uses `pressure_eff_z`, `W_atr`, `align_flag` when available; neutral fallback when missing.

## 5) Hard Gates (must pass)
- `gamma_core_valid == 1`
- Not placeholder (`is_placeholder != 1`)
- `median_spread_pct <= 3.0`
- `pin_risk != 1`
- `dist_flag != 1`
- Sniper timing reversal gate (side-specific):
  - Long: near lower wall + positive intraday slope + VWAP support
  - Short: near upper wall + negative intraday slope + VWAP rejection
- Sufficient side clearance
- `channel_width_pct <= 0.41` (structural width control)
- `gex_component >= 0.40`
- Step99 quality floor: `gate_score >= 0.45` (if available)

## 6) Signal State Machine
- `REJECTED`: failed gates/threshold.
- `WATCH`: passed but confirmation count `< 2`.
- `CONFIRMED`: passed and confirmation count `>= 2`.

## 7) Entry/Exit Logic
Entries:
- Only from `CONFIRMED` rows.
- Execution mode controls which side is tradable; both sides are always generated.

Exits:
- `kill_day5_redd_negative`
- `peak_reversal` (trailing drawdown from post-entry peak)
- `time_stop_20`
- `side_flip` (opposite side confirmed and stronger)
- `replace_upgrade` (better-ranked candidate replaces weakest open position)

## 8) REDD Definition
`REDD` = net return since entry at current mark after costs.

- Long net return = `(mark/entry - 1) - long_fixed_cost`
- Short net return = `(entry/mark - 1) - short_fixed_cost - short_borrow_per_bday*age_bdays`

v1 costs:
- `long_fixed_cost = 0.0025`
- `short_fixed_cost = 0.0060`
- `short_borrow_per_bday = 0.00015`

## 9) Opportunity-Cost Control
When full (`5` positions):
- Replace weakest eligible position only if new confirmed candidate beats it by at least `replace_margin`.
- Side flip allowed if opposite confirmed side is stronger.

## 10) Data Retention Policy
- Live selection window: 20 business days.
- Archive retention: keep full tape/history for analytics and AI training (no deletion by strategy engine).

## 11) Files Produced by Step114
Root: `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/data/live/step114`

- `state/active_positions.csv`
- `state/pending_confirmations.csv`
- `signals/latest_candidates.csv`
- `signals/latest_actions.csv`
- `tape/decision_tape.csv`
- `ledger/entries.csv`
- `ledger/exits.csv`
- `ledger/run_summary.csv`
- `reports/latest_summary.json`
- `reports/config_active.json`

## 12) What Is Decision vs Enrichment
Decision layer (used now):
- Options structure/GEX, flow, trend, clearance, gravity boost/change, kill rules.

Enrichment layer (stored, not hard-gated by default):
- Beta, market cap, short float, RSI, rel vol, SMA200, SMA200 slope, sentiment/fundamental features when present.
- Step114 fills `beta`, `market_cap`, `short_pct_float` from `step5b_enriched_history.parquet` when missing in Step99.
- Step114 also guarantees enrichment columns exist in tape even when null (`rsi_14`, `rel_vol_20`, `sma200`, `sma200_slope`, `sentiment_score`).
