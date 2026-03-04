# HoneyDew_QuantAnalysis_V4.docx Validation (Codex)

Source reviewed:
- `/Users/bhimmishra/Downloads/HoneyDew_QuantAnalysis_V4.docx`
- Dataset used for validation: `research/models/HoneyDew/20260302_02/hd_parameter_analysis_with_sma.csv`
- Validation window used by doc: `2026-01-02` to `2026-03-02`

## 1) What Claude got right (validated)

1. Signal counts are accurate for the stated window:
- LONG signals: `3,917` (effective), resolved 5d N used in table is `3,159`
- SHORT signals: `4,395` (effective), resolved 5d N used in table is `3,746`

2. 5d performance claims match almost exactly:
- LONG 5d mean: `+1.388%` (doc `+1.39%`)
- LONG 5d win: `56.82%` (doc `56.8%`)
- SHORT stock 5d mean: `-1.002%` => short PnL `+1.002%` (doc `+1.00%`)
- SHORT 5d short-PnL win: `56.59%` (doc `56.6%`)

3. Bad-rate claim is accurate:
- LONG bad rate (5d <= 0): `43.18%`
- SHORT bad rate for short-PnL (5d stock >= 0): `43.41%`
- This is effectively the doc’s `42.6%` framing.

4. Missed opportunity counts are accurate:
- SKIP with 5d > +5%: `10,723` (doc `10,723`)
- SKIP with 5d < -5%: `11,201` (doc `11,199`, negligible drift)
- SKIP with 5d > +7%: `7,673` (matches)

5. `factor_v3_range_too_wide` as major blocker is valid:
- In SKIP rows with 5d > +7%, rows containing `range_too_wide` in `factor_v3_why`: `2,510` (doc `2,508`)

6. SHORT expected-return bug is real:
- SHORT `expected_return_used` mean: `-0.00151` (about `-0.15%`, effectively near zero)
- SHORT `rr_expected` mean: `0.0228`
- LONG `expected_return_used` mean: `+0.0640`, `rr_expected` mean: `1.143`

7. Short z-score separation is strongly validated:
- Good shorts (stock down at 5d): mean z = `-0.0829`
- Bad shorts (stock up at 5d): mean z = `+0.0994`
- Strong sign split in the direction Claude described.

## 2) What needs modification / caution

1. Some quoted separator means are slightly off but directionally correct:
- Example: short z split in doc (`+0.101` vs `-0.137`) vs current run (`+0.099` vs `-0.083`).
- Conclusion still valid (positive z is bad for shorts), but exact thresholds should be recalibrated on current run.

2. `factor_v3_p0_breakout_long_bull_suppressed` count differs:
- Doc: `1,075`
- Current file count: `1,186`
- Likely due to date/selection differences.

3. Proposed hard policies (Top-20/Top-20, fixed short expected return -5%) are plausible but not yet out-of-sample validated.
- Should be treated as implementation candidates, not guaranteed improvements.

## 3) Recommendation status (my validation)

1. **ACCEPT**
- Short expected-return recalibration is required.
- z-score must be a major short gate signal.
- Range filter is too rigid and likely suppresses many large winners.

2. **MODIFY**
- Use percentile + z-score jointly for shorts (not only one hard z threshold), then validate out-of-sample.
- Replace blanket fixed caps (`Top 20`) with portfolio-cap and quality-rank based dynamic cap.
- Do not deploy all structural changes at once; stage with walk-forward checks.

3. **REJECT AS-IS**
- Any claim that these changes will *guarantee* >60%/>63% win rates without walk-forward confirmation.

## 4) Additional note from SMA validation

SMA additions helped identify better long buckets, but no robust 90% win-rate bucket at meaningful N.
Best stable improvement found:
- Class in `{LONG_ELITE, COVERAGE_PREMIUM_A, COVERAGE_PREMIUM_B}`
- `quality_score >= 7`
- `atr_pct > 0.0366`
- `close_vs_sma_20` in `[-3%, +3%]`
- `close_vs_sma_200 > 0`

This improved 4d/5d rates materially vs baseline, but still below 90% on robust sample.
