# HoneyDew v6 Regime8 Long Block Plan

Date: 2026-03-10  
Status: Research validated, implementation pending

## Scope
- This note documents the validated rule candidate:
  - In `NEUTRAL_VIX_DN`, allow only long system `N1`
  - Block all other long systems in that bucket
- This is based on stitched research signals from:
  - `/Users/bhimmishra/code_with_bhim/QuantModels/research/models/HoneyDew/20260310_merged/v6_system_gate_combined_stitched.csv`

## Regime8 Definition Used
- `regime8 = step04__regime + "_" + (step04__vix_close >= step04__vix_sma ? "VIX_UP" : "VIX_DN")`
- Win definition used in this audit: direction-adjusted `5d_pnl > 0.0005` (5 bps)
  - LONG: `pnl5 = 5d_ret`
  - SHORT: `pnl5 = -5d_ret`

## OUTSIDE_DOC Window Used
- `signal_date < 2025-12-04` OR `signal_date > 2026-02-25`
- Rows in OUTSIDE_DOC sample: `N=492`

## OUTSIDE_DOC Regime8 Results (All Signals)
- `NEUTRAL_VIX_UP`: N=191, WR=52.36%, Avg=+2.31%
- `NEUTRAL_VIX_DN`: N=167, WR=30.54%, Avg=-3.23%
- `BULL_VIX_UP`: N=74, WR=41.89%, Avg=-1.43%
- `BULL_VIX_DN`: N=60, WR=43.33%, Avg=-0.85%

File: `/Users/bhimmishra/code_with_bhim/QuantModels/research/models/HoneyDew/20260310_merged/outside_doc_regime8_overall_stats.csv`

## NEUTRAL_VIX_DN System Breakdown
- `N1`: N=15, WR=60.00%, Avg=+5.37%, MaxW=+26.13%, MaxL=-16.22%
- `N4`: N=34, WR=11.76%, Avg=-5.02%
- `S1`: N=30, WR=36.67%, Avg=-2.67%
- `S2`: N=28, WR=28.57%, Avg=-7.07%
- `S4`: N=27, WR=48.15%, Avg=+2.75% (still sub-50 WR)
- `N2`: N=15, WR=26.67%, Avg=-6.90%

Conclusion: only `N1` is robust enough in `NEUTRAL_VIX_DN` within this test.

Files:
- `/Users/bhimmishra/code_with_bhim/QuantModels/research/models/HoneyDew/20260310_merged/outside_doc_neutral_vix_dn_system_stats.csv`
- `/Users/bhimmishra/code_with_bhim/QuantModels/research/models/HoneyDew/20260310_merged/outside_doc_neutral_vix_dn_N1_trades.csv`

## N1 Cross-Bucket Check (OUTSIDE_DOC)
- `NEUTRAL_VIX_DN`: N=15, WR=60.00%, Avg=+5.37%
- `NEUTRAL_VIX_UP`: N=15, WR=60.00%, Avg=+9.58%

`N1` does not collapse in its other active bucket.

File: `/Users/bhimmishra/code_with_bhim/QuantModels/research/models/HoneyDew/20260310_merged/outside_doc_neutral_vix_dn_good_systems_cross_regime.csv`

## Proposed Future Implementation (Long Side)
- Add a long-side gate condition:
  - If `regime8 == NEUTRAL_VIX_DN` and `v6_system_id != N1`, then block
- Keep all other current logic unchanged

## Short Side Status
- This specific regime8 allowlist decision (`only N1 in NEUTRAL_VIX_DN`) is a long-side finding.
- A separate short-only regime8 audit is still pending before adding short-side regime blocks.

## Validation Artifacts
- `/Users/bhimmishra/code_with_bhim/QuantModels/research/models/HoneyDew/20260310_merged/regime8_overall_stats.csv`
- `/Users/bhimmishra/code_with_bhim/QuantModels/research/models/HoneyDew/20260310_merged/regime8_system_stats.csv`
- `/Users/bhimmishra/code_with_bhim/QuantModels/research/models/HoneyDew/20260310_merged/outside_doc_regime8_overall_stats.csv`
- `/Users/bhimmishra/code_with_bhim/QuantModels/research/models/HoneyDew/20260310_merged/outside_doc_regime8_system_stats.csv`
