# HoneyDew V5 Signal Filter Spec and Notes

## Scope
This document captures the V5 signal-filter logic implemented on top of:

- `research/models/HoneyDew/20260302_02/hd_parameter_analysis_with_industry.csv`

It also summarizes experiments run for cooldown and threshold tuning, and records the currently selected configuration.

---

## Current Selected Config (Final for now)

- Direction run mode: `LONG`
- Cooldown window: `30` calendar days
- First-signal quality threshold: `4d_ret >= 0.07` (7%)
- Conflict resolution rule:
  - If `step05__final_direction` and `step05__legacy_direction` conflict, and legacy is `SHORT`, V5 resolves to `SHORT` (legacy wins in that case).

This is currently treated as the best practical balance of quality vs coverage in local tests.

---

## V5 Logic (Implemented)

### 1) Direction normalization
Direction is normalized from:

- `step05__final_direction`
- `step05__legacy_direction`

Normalization mapping:

- `LONG`, `L`, `BUY` -> `LONG`
- `SHORT`, `S`, `SELL` -> `SHORT`

Resolution order:

1. If only one side is available, use that side.
2. If both sides agree, use that direction.
3. If both sides conflict:
   - If legacy direction is `SHORT`, resolve to `SHORT`.
   - Else resolve to final direction.

### 2) Direction filtering for run
For the selected run, only rows where resolved `v5_direction == LONG` are evaluated.

### 3) First-signal permanent block rule (per ticker)
For each ticker (sorted by `signal_date`, then `signal_key`):

1. Take the first eligible signal.
2. If first signal `4d_ret < 0.07` (or missing), permanently block ticker.
3. If first signal `4d_ret >= 0.07`, allow signal and continue.

### 4) Cooldown rule (per ticker)
After each allowed signal:

- Block same ticker for the next `30` calendar days.
- Next signal allowed only when `signal_date >= last_allowed_signal_date + 30 days`.

---

## Main Script

- `research/models/HoneyDew/hd_v5_signal_filter.py`

Key args used in final run:

```bash
python3 research/models/HoneyDew/hd_v5_signal_filter.py \
  --input research/models/HoneyDew/20260302_02/hd_parameter_analysis_with_industry.csv \
  --cooldown-days 30 \
  --perf-threshold 0.07 \
  --direction LONG
```

---

## Current Core Output Files (30d + 7%)

Located under:

- `research/models/HoneyDew/20260302_02/v5/`

Files:

1. `hd_parameter_analysis_with_industry_v5_signals.csv`
2. `hd_parameter_analysis_with_industry_v5_permanent_blocklist.csv`
3. `hd_parameter_analysis_with_industry_v5_cooldown_blocked.csv`
4. `hd_parameter_analysis_with_industry_v5_cooldown_windows.csv`

Snapshot counts from latest confirmed run:

- Allowed signals: `391`
- Permanent blocked tickers: `1570`
- Blocked rows (cooldown/permanent): `12616`
- Cooldown windows rows: `391`

---

## Experiments Run

## A) Cooldown sweep (fixed threshold 7%)
Tested cooldowns: `20`, `25`, `30`, `35` days.

Generated folders:

- `v5/cd20`
- `v5/cd25`
- `v5/cd35`
- baseline 30d in root `v5/` outputs

Observed directionally:

- `20d`: more trades, lower win quality, worse drawdown.
- `25d`: between 20d and 30d, still weaker than 30d.
- `30d`: best balance.
- `35d`: higher selectivity and some avg-return lift, but less stable on some drawdown views.

Decision: keep `30d`.

## B) Threshold sweep (fixed cooldown 30d)
Tested thresholds: `5%`, `6%`, `7%`, `8%`, `10%`.

Generated folders:

- `v5/thr05_cd30`
- `v5/thr06_cd30`
- `v5/thr07_cd30`
- `v5/thr08_cd30`
- `v5/thr10_cd30`

Observed directionally:

- Higher threshold -> fewer trades, higher average quality.
- `8%` improved win/avg metrics but dropped too many good signals vs 7%.
- `7%` retained better opportunity while still keeping strong quality.

Decision: keep `7%`.

---

## Notes on 7% vs 8% (important)

Moving from 7% to 8%:

- `391 -> 314` signals (removed `77`, added `0`, since 8% is a strict subset).
- Removed set included some bad trades, but also many decent/good trades.
- So 8% is more selective, but cuts opportunity materially.

This is why 7% was retained as the practical choice.

---

## Notes on Legacy-SHORT Conflict Rule

Net change seen after enabling rule:

- Prior output count approximation: `400`
- New output count: `391`
- Net: `-9`

This net shift is not pure deletions; it involved:

- Some signals removed
- Some replacement signals added due to changed per-ticker sequence/cooldown path

---

## Research Caveat

Current V5 rule uses first-signal forward return (`4d_ret`) to gate future eligibility. This is valid for research/filter design, but when moving to live production, ensure decision timing is causal and uses only information available at decision time.

---

## Practical Next Steps (if revisited)

1. Keep `30d + 7%` as base.
2. Improve downside by optional secondary filters that minimize coverage loss (evaluate out-of-sample).
3. Test causal/live-safe implementation path explicitly before productionizing.

