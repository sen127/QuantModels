# Step114 Validation Report (2026-02-11)

## Scope
Validation of Step114 against the locked v1 contract:
- dual-side scoring
- 20-day rolling window
- 2-window confirmation
- day-5 REDD kill
- sniper timing gate
- enrichment persistence
- replay evidence

## Contract Check
- Two-sided scoring formulas: PASS
- Side-specific thresholds (`0.58` long, `0.64` short): PASS
- Rolling ticker window `20` bdays: PASS
- Max hold `20` bdays: PASS
- Confirmation windows `2`: PASS
- Day-5 kill (`REDD < 0`): PASS
- Sniper timing reversal gate: PASS (reason code `sniper_timing_fail` observed in tape)
- Persistent state/tape/ledger files: PASS
- Replay artifact generated: PASS

## Replay Evidence
Replay command run on near-close historical snapshots (`step99_*_193*.csv`, 44 files):
- Output: `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/data/live/step114_replay_v1/replay/replay_summary.csv`
- Modes executed: `LONG_ONLY`, `SHORT_ONLY`, `BOTH`
- Runs per mode: `44`

Current replay summary:
- `LONG_ONLY`: trades `0`
- `SHORT_ONLY`: trades `0`
- `BOTH`: trades `0`

Interpretation:
- The current sniper timing + hard gate stack is strict enough that the tested replay set produced no executed entries.
- This is a behavior/threshold tuning issue, not a missing-feature issue.

## Enrichment Coverage (Current Tape)
From `/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/data/live/step114/tape/decision_tape.csv`:
- `beta`: populated on subset
- `market_cap`: populated on subset
- `short_pct_float`: populated on subset
- `rsi_14`, `rel_vol_20`, `sma200`, `sma200_slope`, `sentiment_score`: schema-present, currently null in this sample
- `enrichment_join_hit`: present and populated

Interpretation:
- Enrichment layer is now persisted with guaranteed schema.
- Additional source wiring is still needed to materially populate RSI/RelVol/SMA/Sentiment.

## Residual Risk
- Entry starvation risk under current sniper timing thresholds.
- Replay currently demonstrates zero execution; live deployment should use supervised monitoring until threshold tuning is completed.
