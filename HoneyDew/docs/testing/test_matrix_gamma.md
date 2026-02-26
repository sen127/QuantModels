# Gamma Test Matrix (What We Test)

## 1) Core Experiment Axes

### Universe Axis
- Full Step5B date universe.
- Long-only subset (`side == 1`).
- Optional filtered universes (mid-cap, liquidity-only, etc.).

### Data Quality Axis
- Strict gamma-core valid only.
- Gamma placeholders included for coverage accounting.
- Step97 status-constrained subsets (`ok` only vs all requested).

### Signal/Gate Axis
- Baseline Step5B (no gamma gate).
- Step99 gamma-gated cohort.
- Relaxed vs strict gating thresholds.

### Horizon/Outcome Axis
- Holding horizon D1..D15.
- Peak return definitions:
  - `peak > 0%`
  - `peak > 2%`
- Net return after fee assumptions.

### Segmentation Axis
- Market-cap buckets (e.g., 2B-10B mid-cap cohort).
- Gamma regime buckets (`RANGE`, `TREND`, `PINNING`, `LOW_GAMMA`, `MISSING`).
- Liquidity buckets (spread/OI concentration thresholds).

## 2) Standard Test Families

### Family A: Coverage/Leakage Tests
Questions:
- Are rows disappearing across Step97->98->99->102?
- Are failures correctly attributed by reason?

Outputs:
- reason counts by date
- reason x layer crosstabs
- threshold pass/fail tables

### Family B: Topology Stability Tests
Questions:
- Are wall fields and regime fields stable/non-null on valid chains?
- Does fallback logic reduce null propagation?

Outputs:
- core missing-field diagnostics
- null-rate snapshots by field and date

### Family C: Gate Uplift Tests
Questions:
- Does gamma gate improve return magnitude and hit rate vs baseline?
- Is uplift robust after fees and sample constraints?

Outputs:
- baseline vs gated comparison tables
- confidence interval summaries

### Family D: Segment Profitability Tests
Questions:
- Which segment(s) clear fee hurdle with stable win-rate?
- Are findings reproducible across windows?

Outputs:
- segment-level win rate / median return tables
- stability summaries by date window

### Family E: Gravity Phase Timeline Tests
Questions:
- Does each signal retain a full `day_idx=0..H` path without silent drops?
- Do gamma joins (Step99 primary, Step98 fallback) preserve explicit missing reasons?
- Do gravity pressure features remain numerically valid under partial gamma coverage?

Outputs:
- `gravity_phase_panel_20d.parquet`
- `gravity_signal_summary.csv`
- `gravity_avg_paths_long.csv`
- `gravity_avg_paths_short.csv`
- `gravity_sanity_failures.csv`
- `event_day_deltas.csv`

Core checks:
- One row per `(signal_id, day_idx)` for all `day_idx in [0, H]`.
- `gamma_source` in `{step99, step98, missing}` with non-empty `gamma_reason`.
- No wall forward-fill across dates.
- Sanity bounds: masses in `[0,1]`, probabilities in `[0,1]`, attraction non-negative.

## 3) Pass/Fail Logic

Minimum quality before strategy claims:
- Coverage thresholds must pass.
- Failure reasons must be explicit (no ambiguous no_snapshot collapse).
- Gated cohort must show consistent edge vs baseline in defined metric.
- Segment claim must include sample size and confidence interval.

## 4) Current Practical Workflow

For each backfill date:
1. Step97 two-pass fetch.
2. Status ledger summary and gate check.
3. Step98 feature generation (with placeholders for parity accounting).
4. Step99 full-universe backfill run.
5. Step102 panel build.
6. Diagnostics and threshold enforcement.
7. Metric evaluation and segment review.
