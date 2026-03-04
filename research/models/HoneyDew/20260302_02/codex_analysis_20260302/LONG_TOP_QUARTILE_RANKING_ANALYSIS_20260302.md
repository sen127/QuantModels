# LONG Top-Quartile Ranking Analysis (Codex)

Source:
- `research/models/HoneyDew/20260302_02/hd_parameter_analysis_with_sma.csv`

Universe:
- LONG entries (all): `5,436`
- LONG resolved 4d: `4,879`
- 4d top-quartile threshold (Q75): `4.0820%`
- Baseline 4d win: `54.83%`
- Baseline 4d avg return: `+1.12%`

## What The Data Proved

1. Top performers are a **mix** of classes, not a single tier.
2. By composition of top-quartile 4d winners:
- `COVERAGE_PREMIUM_A`: `42.30%`
- `COVERAGE`: `39.02%`
- `SKIP_TIER_A`: `6.48%`
- `SKIP_TIER_C`: `5.57%`
- `LONG_ELITE`: `3.69%`
- `COVERAGE_PREMIUM_B`: `2.46%`
- `SKIP_TIER_B`: `0.49%`
3. By **quality rate** (top-quartile hit-rate within class), best classes are:
- `SKIP_TIER_B`: `37.50%` (tiny N)
- `LONG_ELITE`: `35.16%`
- `COVERAGE_PREMIUM_B`: `32.26%`

Interpretation:
- Coverage classes dominate **count** of winners.
- Elite/precision classes dominate **hit-rate** of winners.

## Best Feature Signals (Univariate Lift)

Strongest individual separators for top-quartile LONG outcomes:
1. `close_vs_sma_20 <= -0.03`
- 4d win: `63.88%`, avg: `+2.65%`
- top-quartile rate: `36.12%` (`1.44x` baseline lift)
2. `quality_score >= 9`
- 4d win: `60.93%`, avg: `+2.25%`
- top-quartile rate: `34.88%` (`1.40x` lift)
3. `close_vs_sma_20 <= 0`
- 4d win: `63.26%`, avg: `+2.54%`
- top-quartile rate: `33.40%` (`1.34x` lift)
4. `atr_pct >= 0.05`
- top-quartile rate: `32.05%` (`1.28x` lift)

## Multi-Factor Rules That Actually Held Up

Validation split:
- Train: before `2026-02-01`
- Test: `2026-02-01` to `2026-02-27`

Best robust rule (decent sample, stable):
1. `class in {LONG_ELITE, COVERAGE_PREMIUM_A, COVERAGE_PREMIUM_B}`
2. `vol_persist_60d >= 0.75`
3. `ATS percentile <= 0.583`
4. `close_vs_sma_20 in [-0.03, +0.03]`
5. `watch_score <= 82`

Performance:
- Train: N=`233`, 4d win=`62.66%`, avg 4d=`+2.65%`
- Test: N=`41`, 4d win=`70.73%`, avg 4d=`+3.25%`
- Test 5d: win=`65.85%`, avg 5d=`+3.46%`

## 90% Win-Rate Feasibility Check

I tested:
1. Brute-force rule search with 2-5 factor combos.
2. Train/test validated filters.
3. ML probability ranking ceiling (`RandomForest`) and top-quantile picks.

Result:
- No rule achieved `>=90%` 4d win in test with even modest sample (`test_n >= 5`).
- Best test regions:
  - Rule search: around `70%` to `73%` 4d win with `N ~30-40`.
  - ML top 2% probability bucket: `82.86%` 4d win with `N=35`.
- So robust `>90%` LONG-only is **not supported** by this sample.

## Practical LONG Ranking Plan

Use two-stage ranking (not hard single-tier blocking):

Stage A: Candidate emphasis
1. Boost classes: `LONG_ELITE`, `COVERAGE_PREMIUM_A`, `COVERAGE_PREMIUM_B`
2. Boost if `close_vs_sma_20` is pullback (`<=0`, especially around `[-3%, +3%]`)
3. Boost if `atr_pct > 0.0366`
4. Boost if `quality_score >= 7`
5. Boost if `ret_60d < 0.174`
6. Penalize very high `watch_score` (in this run, `watch_score > 82` underperformed)

Stage B: Daily selection
1. Rank by blended score from the above.
2. Take top `K` longs/day (capacity-based), then monitor realized by day-hold.
3. Track hold optimization by class separately (4d vs 5d).

## Key Output Files

1. `long_class_mix_top_quartile.csv`
2. `long_top_quartile_class_composition.csv`
3. `long_univariate_lift_top_quartile.csv`
4. `long_multifactor_rule_search.csv`
5. `long_best_rules_robust.csv`
6. `long_topk_daily_simulation.csv`
7. `long_ml_rank_ceiling.csv`
