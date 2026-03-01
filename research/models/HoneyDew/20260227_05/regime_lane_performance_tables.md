# HoneyDew Regime/Lane Performance Tables (Run: 20260227_05)

Source file:
- `/Users/bhimmishra/code_with_bhim/QuantModels/research/models/HoneyDew/20260227_05/hd_parameter_analysis.csv`

Notes:
- PnL is side-adjusted for combined/short tables (`LONG: +ret`, `SHORT: -ret`).
- LONG-only table uses raw long `5d_ret`.
- `maxDD%` is drawdown on cumulative per-signal path in chronological signal order.
- BEAR has no realized rows in this sample.

## Table 1: Combined (Lane Filter + Regime)

| bucket | regime | n | win% | avg% | total% | best5d% | worst5d% | maxDD% |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| BASE | BULL | 68 | 50.00 | 2.40 | 163.0 | 48.0 | -10.0 | -10.0 |
| BASE | NEUTRAL | 154 | 62.99 | 2.96 | 456.0 | 33.0 | -10.0 | -17.0 |
| BASE | BEAR | 0 | 0.00 | 0.00 | 0.0 | 0.0 | 0.0 | 0.0 |
| B_LATENT | BULL | 51 | 56.86 | 3.45 | 176.0 | 48.0 | -10.0 | -10.0 |
| B_LATENT | NEUTRAL | 101 | 73.27 | 4.52 | 457.0 | 33.0 | -10.0 | -17.0 |
| B_LATENT | BEAR | 0 | 0.00 | 0.00 | 0.0 | 0.0 | 0.0 | 0.0 |
| A_EXPANDED | BULL | 10 | 50.00 | -0.10 | -1.0 | 6.0 | -7.0 | -8.0 |
| A_EXPANDED | NEUTRAL | 33 | 45.45 | 0.27 | 9.0 | 18.0 | -10.0 | -19.0 |
| A_EXPANDED | BEAR | 0 | 0.00 | 0.00 | 0.0 | 0.0 | 0.0 | 0.0 |
| MID | BULL | 21 | 38.10 | -0.00 | -0.0 | 6.0 | -4.0 | -10.0 |
| MID | NEUTRAL | 58 | 37.93 | -0.55 | -32.0 | 8.0 | -10.0 | -49.0 |
| MID | BEAR | 0 | 0.00 | 0.00 | 0.0 | 0.0 | 0.0 | 0.0 |

## Table 2: LONG-only (Lane + Regime)

| bucket | regime | n | win% | avg% | total% | best5d% | worst5d% | maxDD% |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| BASE_LONG | BULL | 61 | 49.18 | 2.57 | 157.0 | 48.0 | -10.0 | -10.0 |
| BASE_LONG | NEUTRAL | 135 | 66.67 | 3.46 | 467.0 | 33.0 | -9.0 | -16.0 |
| BASE_LONG | BEAR | 0 | 0.00 | 0.00 | 0.0 | 0.0 | 0.0 | 0.0 |
| B_LATENT_LONG | BULL | 44 | 56.82 | 3.86 | 170.0 | 48.0 | -10.0 | -10.0 |
| B_LATENT_LONG | NEUTRAL | 82 | 81.71 | 5.71 | 468.0 | 33.0 | -7.0 | -7.0 |
| B_LATENT_LONG | BEAR | 0 | 0.00 | 0.00 | 0.0 | 0.0 | 0.0 | 0.0 |
| A_EXPANDED_LONG | BULL | 3 | 33.33 | -2.33 | -7.0 | 1.0 | -7.0 | -7.0 |
| A_EXPANDED_LONG | NEUTRAL | 14 | 57.14 | 1.43 | 20.0 | 18.0 | -9.0 | -9.0 |
| A_EXPANDED_LONG | BEAR | 0 | 0.00 | 0.00 | 0.0 | 0.0 | 0.0 | 0.0 |
| MID_LONG | BULL | 14 | 28.57 | -0.43 | -6.0 | 4.0 | -4.0 | -12.0 |
| MID_LONG | NEUTRAL | 39 | 38.46 | -0.54 | -21.0 | 7.0 | -7.0 | -39.0 |
| MID_LONG | BEAR | 0 | 0.00 | 0.00 | 0.0 | 0.0 | 0.0 | 0.0 |

## Table 3: SHORT-only (Regime)

| bucket | regime | n | win% | avg% | total% | best5d% | worst5d% | maxDD% |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| BASE_SHORT | BULL | 7 | 57.14 | 0.86 | 6.0 | 6.0 | -4.0 | -4.0 |
| BASE_SHORT | NEUTRAL | 19 | 36.84 | -0.58 | -11.0 | 8.0 | -10.0 | -21.0 |
| BASE_SHORT | BEAR | 0 | 0.00 | 0.00 | 0.0 | 0.0 | 0.0 | 0.0 |
