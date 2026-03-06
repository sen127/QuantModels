# HoneyDew V6E System10 (18 Systems) - Locked Spec

## Purpose
This document locks the exact reproducible specification for the 18-system V6E portfolio validated on:

- `/Users/bhimmishra/code_with_bhim/QuantModels/research/models/HoneyDew/20260304_08/v6/ema_slope_accel/final_only_ema10_s5_theta025_rsi_deriv_w3/hd_parameter_analysis_live_v6e_annotated.csv`

It also defines the safest implementation path into live without losing the validated behavior.

## Executive Decision
Implement V6E as a **post-Step5 gate** on top of current `factor_v4_tight` output, not by rewriting Step5 core logic.

Reason:
- Preserves current production Step1-5 behavior.
- Enables exact A/B comparison against existing V5 and raw V4 outputs.
- Minimizes regression surface and rollback risk.

## Locked Repro Contract
All validation numbers in this doc assume the exact contract below.

1. Base universe:
- `5d_ret` is non-null
- `step05__final_direction == LONG`

2. Regime/lane source:
- `step04__regime`
- `step04__is_peak_bull`
- `step05__lane`

3. BULL scope for original systems S5-S9:
- Legacy behavior: `BULL` includes `PEAK_BULL` rows.

4. Raw factor usage (no absolute transform):
- `step05__sma20_dist` raw
- `step05__vwap_dist_pct` raw

5. Derived factors:
- `tstat` for S10F:
  - built from `t_ret, t_minus_1_ret, ..., t_minus_5_ret` (6 bars)
  - formula: `mean / (std / sqrt(6))`
  - std uses `ddof=0`
- `mom_5d` for S10G:
  - `sum(t_ret ... t_minus_5_ret)` (6-bar sum)

6. Validation win threshold:
- Winner if `5d_ret > 0.0005` (5 bps)

## Factor Map
- `sma20` -> `step05__sma20_dist`
- `sma200s` -> `step05__sma200_slope_20d`
- `atr` -> `v6e_atr14`
- `vwap_dist` -> `step05__vwap_dist_pct`
- `ret_20d` -> `step05__ret_20d`
- `ats_z` -> `step05__step01_history__z_score`
- `ats_zslope` -> `ats_z_slope_4w`
- `rsi14` -> `v6e_rsi14`
- `accel` -> `v6e_rsi_accel`
- `slope` -> `v6e_rsi_slope`

## 18 Systems (AND within system, OR across systems)

| System | Scope | Conditions |
|---|---|---|
| S1 | NEUTRAL + B_LATENT | `atr<0.30` and `accel<-3.0` and `rsi14<50` |
| S2 | NEUTRAL + B_LATENT | `sma200s>0.004` and `sma20<0.03` and `ats_z<-0.5` |
| S3 | NEUTRAL + B_LATENT | `atr<0.30` and `sma200s>0.003` and `rsi14<50` |
| S4 | NEUTRAL + A_EXPANDED | `rsi14<60` and `ats_z<0.5` and `ret_20d<0.18` |
| S5 | BULL + A_EXPANDED | `atr<0.80` and `vwap_dist<0.03` and `accel<1.5` |
| S6 | BULL + A_EXPANDED | `atr<0.80` and `vwap_dist<0.03` and `ats_z<1.0` |
| S7 | BULL + B_LATENT | `sma200s>0.003` and `sma20<0.02` and `ret_20d<0.05` |
| S8 | BULL + B_LATENT | `sma200s>0.003` and `sma20<0.02` and `ats_z<-0.5` |
| S9 | BULL + B_LATENT | `sma200s>0.004` and `sma20<0.05` and `accel<-3.0` |
| S10A | BULL+PB + B_LATENT | `sma20<0.015` and `sma200s>0.003` and `atr<0.30` |
| S10B | BULL+PB + B_LATENT | `sma20<0.02` and `sma200s>0.004` and `accel<-1.5` |
| S10C | PB only + B_LATENT | `sma20<0.015` and `ats_z<0.5` and `ats_zslope>0.5` |
| S10D | PB only + B_LATENT | `sma20<0.02` and `sma200s>0.003` and `ret_20d<0.05` |
| S10E | PB only + B_LATENT | `sma20<0.015` and `sma200s>0.002` and `atr<0.80` |
| S10F | Any regime + B_LATENT | `tstat<-1.5` and `slope<-1.0` and `sma200s>0.002` |
| S10G | Any regime + B_LATENT | `mom_5d<-0.03` and `sma20<0.03` and `sma200s>0.004` |
| S10H | Any regime + B_LATENT | `accel<-3.0` and `rsi14<48` and `atr<0.30` |
| S10I | Any regime + B_LATENT | `slope<-0.5` and `sma200s>0.004` and `ats_zslope>1.0` |

## Revalidated Portfolio Outcome (Locked Contract)
- Total selected: `184`
- WR (`5d_ret > 0.0005`): `89.6739%` (165 winners / 19 losers)
- Avg 5d return: `+6.6840%`
- Winner avg: `+7.9886%`
- Loser avg: `-4.6453%`
- Max win: `+44.04%`
- Max loss: `-12.11%`

## Recommended Production Path

### Branching
1. Keep this research branch as evidence.
2. Start implementation from `main` to avoid carrying old V5 live wiring drift.
3. Cherry-pick only commits required for V6E implementation.

### Pipeline Integration
Add one new post-Step5 gate script:
- `HoneyDew/scripts/step5_v6e_system10_gate.py`

Input:
- Step5 output CSV (`step5_entry_*.csv`)

Responsibilities:
1. Keep only long candidates from Step5 final direction.
2. Enrich missing factors (`rsi14`, `rsi_slope`, `rsi_accel`, ATR, `t_ret...t_minus_5_ret`) from daily OHLCV at signal date.
3. Compute `tstat` and `mom_5d` with the locked formulas.
4. Apply 18 systems (OR of AND rules).
5. Emit:
- combined pass file (`*_v6e.csv`)
- optional per-system tags column
- blocked file (`*_v6e_blocked.csv`)

### Orchestrator Wiring
- `run_all.sh`:
  - add `RUN_STEP5_V6E_GATE=0/1`
  - when on, route Step7 input to `*_v6e.csv`
- `scripts/tools/run_backfill.py`:
  - add `--step5-v6e-gate` (bool)
  - add `--step5-v6e-reset-state` only if any stateful behavior is later introduced

### Safety Rollout
1. Shadow mode (no trading impact): produce both `step5` and `step5_v6e` for 2 weeks.
2. Daily parity check against locked spec fields and counts.
3. Switch Step7 input to V6E only after parity is stable.
4. Keep one-command rollback to raw Step5.

## Acceptance Tests Before Go-Live
1. Backfill parity test over reference window must match:
- Selected `N=184`
- WR around `89.67%` under 5 bps winner definition.

2. Per-system parity:
- S1..S10I counts and WR must match locked table behavior.

3. Runtime contract:
- If any required factor missing, row is blocked with explicit reason.

4. Determinism:
- Re-running same date range yields identical selected signal keys.

## Why This Is the Best Course
- Keeps proven V4 trigger engine unchanged.
- Adds V6E as an explicit deterministic overlay.
- Preserves reproducibility and avoids hidden interactions from older V5 live changes.
- Provides controlled rollback path at orchestration level.
