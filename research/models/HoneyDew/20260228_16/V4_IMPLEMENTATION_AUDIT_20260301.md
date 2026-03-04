# V4 Implementation Audit (Post Step5/Step7 Upgrade)

Date: 2026-03-01  
Source of truth: `hd_parameter_analysis.csv`

Update: 2026-03-02  
Step7 position caps were updated to split books:
- LONG cap: 5
- SHORT cap: 2
- Global cap disabled in orchestrator (`--max-positions 0`) so side caps govern.

## What Was Implemented

1. Step5 class/tag layer (non-blocking policy intent)
- `LONG_ELITE`, `SKIP_TIER_A/B/C`, `COVERAGE`, `SHORT_PREMIUM`, `SHORT_STD` already present.
- Added `COVERAGE_PREMIUM_A` and `COVERAGE_PREMIUM_B` tags.
- Added premium coverage flags: `is_coverage_premium`, `coverage_premium_tier`.
- Converted skips remain Step5-owned (`entry_direction_effective=LONG`, `entry_signal_effective=1` for skip tiers).

2. Step7 allocator sizing/risk controls
- Added Kelly-based sizing with class priors (`f*`, quarter-Kelly deploy, clip).
- Preserved hard per-position risk cap and portfolio risk cap.
- Added Kelly/risk fields to trade sheet:
  - `kelly_f_star`, `kelly_fraction`, `kelly_dollar_raw`,
  - `position_risk_cap_dollars`, `alloc_risk_budget_dollars`.

3. Step7 core lifecycle
- Class hold exits already enforced by `target_hold_bdays` (maturity exits active).
- Added replacement logic with guards:
  - min age, min RR edge, min quality edge,
  - same-side only,
  - protected `LONG_ELITE` replacement policy,
  - reason code: `REP_ELITE_UPGRADE`.
- Carried class/risk/kelly fields into active state.

4. Email/report visibility (core)
- Added core metrics in automated report:
  - class/book/quality,
  - hold progress and planned exit date,
  - Kelly fraction and allocated risk dollars.

5. Orchestrator alignment
- `run_all.sh` Step7 switched to:
  - `equity=50000`, `risk_pct=0.0075`,
  - split caps: `max_long_positions=5`, `max_short_positions=2`,
  - `max_positions=0` (legacy global cap disabled),
  - `portfolio_risk_pct=0.04`,
  - removed forced min-trade watch fills.
- Intraday Step7 core now reads `step5_entry_*` inputs.
- Backfill passes Step1 + Step4 context into Step5 (`--step1-csv`, `--step4-csv`).

## Data Recheck: Short `ret_60d` Filter and ADV Review

Short sample (model shorts, entry_signal=1) is weak and small on resolved horizons.

1. Short baseline
- 4d short win rate: `45.71%` (`16/35`).
- Mean 4d return: `+1.05%` (price up; bad for short).

2. `ret_60d` for shorts
- Correlation vs short alpha (`-return`):
  - 4d: `-0.288` (N=35), 5d: `-0.330` (N=29).
- Not stable enough to hard-gate, especially after regime/class gating.

3. `step02__adv_usd` for shorts
- Correlation vs short alpha:
  - 4d: `+0.191` (N=35), 5d: `+0.274` (N=29).
- Direction is weak/moderate with low N; unsuitable as hard gate now.

4. `SHORT_PREMIUM` subset remains tiny
- Resolved 4d N=4, win `100%` (tiny sample).
- Keep premium short executable but do not add extra hard filters from `ret_60d` or ADV yet.

Decision: keep `ret_60d` and `adv_usd` as diagnostics/ranking context for shorts, not hard gating.

## Current Gaps (Still Open)

1. Add-on logic (day 1/2 only, same class, capped to 1.5x) not yet implemented.
2. Blocked-candidate section in email for Step7-core-specific gate reasons not yet added.
3. Dedicated Step7 config file was not introduced (using Step5 config + Step7 script defaults).

## Notes

1. Step5 remains primarily a tagging/scoring layer for the new class system.
2. Lane/regime hard policy is enforced in Step7, not as new Step5 hard drops.
3. Hold windows currently encoded by class (including coverage premium and skip tiers).
