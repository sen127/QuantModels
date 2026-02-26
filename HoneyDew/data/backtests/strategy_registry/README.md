# HoneyDew Strategy Registry

Permanent research log for maturity-based strategy validation.

- Total logged rows: 24
- Latest run rows: 6

## Latest Run Snapshot

| run_id            | run_ts                     | strategy_name      | phase   | oos_date   | filter_desc                          |   n_total |   n_matured |   win_rate |   mean_ret_2d |   median_ret_2d |   ci_low |   ci_high | status    |   dates |   tickers |
|:------------------|:---------------------------|:-------------------|:--------|:-----------|:-------------------------------------|----------:|------------:|-----------:|--------------:|----------------:|---------:|----------:|:----------|--------:|----------:|
| PIT_VALIDATION_01 | 2026-02-09T05:34:30.061075 | Short_Large_Cap    | FULL    |            | Lane=B_LATENT, Mcap=>10B, Side=SHORT |        20 |          19 |   0.789474 |     0.0419812 |      0.0432745  | 0.566653 |  0.914925 | CANDIDATE |       3 |        16 |
| PIT_VALIDATION_01 | 2026-02-09T05:34:30.061075 | B_LATENT_SHORT     | FULL    |            | Lane=B_LATENT, Side=SHORT            |       211 |         208 |   0.769231 |     0.03688   |      0.0280093  | 0.707402 |  0.821295 | VALIDATED |       6 |       199 |
| PIT_VALIDATION_01 | 2026-02-09T05:34:30.061075 | B_LATENT_Clean     | FULL    |            | Lane=B_LATENT, Mcap!=2B-10B          |       217 |         215 |   0.665116 |     0.0249945 |      0.0202222  | 0.599621 |  0.724815 | VALIDATED |       6 |       205 |
| PIT_VALIDATION_01 | 2026-02-09T05:34:30.061075 | B_LATENT_High_RVOL | FULL    |            | Lane=B_LATENT, RVOL > 1.5            |        28 |          27 |   0.62963  |     0.0124314 |      0.00529927 | 0.442289 |  0.784677 | CANDIDATE |       2 |        27 |
| PIT_VALIDATION_01 | 2026-02-09T05:34:30.061075 | B_LATENT_Low_Beta  | FULL    |            | Lane=B_LATENT, Beta_60d < 1.0        |        63 |          62 |   0.532258 |     0.001171  |      0.00297787 | 0.409838 |  0.650914 | CANDIDATE |       5 |        61 |
| PIT_VALIDATION_01 | 2026-02-09T05:34:30.061075 | B_LATENT_LONG      | FULL    |            | Lane=B_LATENT, Side=LONG             |        67 |          66 |   0.257576 |    -0.0322161 |     -0.0363249  | 0.167487 |  0.374333 | REJECTED  |       6 |        63 |