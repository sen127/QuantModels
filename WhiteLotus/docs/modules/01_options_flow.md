

# Module 01 — Options Flow (wl_01_options_scan.py)

## Purpose
Detect unusual institutional positioning using options market footprints. This module is the gatekeeper for WhiteLotus. It outputs a daily list of anomalous tickers plus feature evidence and a preliminary direction hint.

This module is NOT a trade engine. It only answers:
- “Is options positioning abnormal?”
- “Is the imbalance bullish, bearish, or mixed?”
- “Is the activity persistent enough to matter?”

## Inputs

### Required (MVP)
Daily options chain aggregates per ticker:
- `date` (YYYY-MM-DD)
- `ticker`
- `expiry`
- `strike`
- `cp` (C or P)
- `oi` (open interest)
- `volume`

### Strongly recommended (improves signal quality)
- `option_price` or `premium_usd` (trade premium)
- `iv` (implied volatility) per option or per strike/expiry
- `delta` (or fields to compute delta)
- underlying `spot` (close price) for the ticker

If you do not have spot in the options dataset, wl_01 will fetch spot closes for the same dates (lightweight pull).

## Outputs
Write one daily candidates file:
- `data/processed/candidates/candidates_<date>.parquet`

Columns:
- `date`
- `ticker`
- `options_anomaly_score` (0–100)
- `direction_hint` (BULL, BEAR, MIXED)
- `persistence_score` (0–100)
- `reason_codes` (pipe-separated tags)
- `key_metrics` (JSON string with main z-scores and counts)
- `quality_flags` (pipe-separated)

Also write the daily feature table:
- `data/processed/features/options_features_<date>.parquet`

## Core logic (MVP)

### 1) Normalize and bucket the chain
For each ticker/date:
- Remove rows with missing `oi` and `volume`
- Bucket expiries:
  - `front`: 0–14 calendar days
  - `mid`: 15–45 days
  - `back`: 46–120 days
  - Ignore >120 days for v1 unless you have strong reasons
- Bucket moneyness (needs `spot`):
  - Calls:
    - Deep ITM: strike <= 0.90 * spot
    - Near: 0.90–1.05 * spot
    - OTM: strike > 1.05 * spot
  - Puts:
    - Deep ITM: strike >= 1.10 * spot
    - Near: 0.95–1.10 * spot
    - OTM: strike < 0.95 * spot

If delta is available, prefer delta-based buckets:
- Deep ITM call: delta >= 0.80
- Deep ITM put: delta <= -0.80

### 2) Compute daily aggregates
For each ticker/date compute:
- `call_oi_total`, `put_oi_total`
- `call_vol_total`, `put_vol_total`
- `call_oi_front/mid/back`, `put_oi_front/mid/back`
- `call_vol_front/mid/back`, `put_vol_front/mid/back`
- Wall proxies (near-spot concentration):
  - `call_oi_near_share = call_oi_near / call_oi_total`
  - `put_oi_near_share = put_oi_near / put_oi_total`
- Deep ITM concentration:
  - `call_oi_deep_itm_share = call_oi_deep_itm / call_oi_total`
  - `put_oi_deep_itm_share = put_oi_deep_itm / put_oi_total`

Optional (if premium is available):
- `call_premium_usd_total`, `put_premium_usd_total`
- premium totals by expiry bucket and moneyness bucket

### 3) Compute shocks (requires history)
We compute z-scores vs rolling history per ticker.
Defaults:
- lookback `N = 20` trading days
- z-score clipping to `[-5, +5]`

Key shocks:
- OI shock:
  - If you have ΔOI: use `delta_oi = oi_today - oi_prev_day` aggregated by cp
  - Otherwise approximate: treat `oi_today` level as the signal (weaker)
  - `call_oi_shock_z`, `put_oi_shock_z`
- Volume shock:
  - `call_vol_shock_z`, `put_vol_shock_z`
- Positioning vs trading ratio:
  - `call_pos_ratio = delta_call_oi / (call_vol_total + 1)`
  - `put_pos_ratio = delta_put_oi / (put_vol_total + 1)`
  - z-score each: `call_pos_ratio_z`, `put_pos_ratio_z`

Wall and deep ITM shifts:
- z-score the concentration shares:
  - `call_wall_z = zscore(call_oi_near_share)`
  - `put_wall_z = zscore(put_oi_near_share)`
  - `call_deep_itm_z = zscore(call_oi_deep_itm_share)`
  - `put_deep_itm_z = zscore(put_oi_deep_itm_share)`

Term structure pressure:
- `call_front_back = (call_oi_front + 1) / (call_oi_back + 1)`
- `put_front_back = (put_oi_front + 1) / (put_oi_back + 1)`
- z-score each

Optional (if IV exists):
- `skew = iv_put_otm - iv_call_otm` using 25-delta proxies if possible
- `skew_change = skew_today - skew_prev`
- `iv_rank` or `iv_percentile` over 252 trading days if history exists

### 4) Direction hint (not a trade signal)
Compute a direction score:
- `dir_score = (call_oi_shock_z + call_vol_shock_z + call_pos_ratio_z + call_deep_itm_z) - (put_oi_shock_z + put_vol_shock_z + put_pos_ratio_z + put_deep_itm_z)`

Rules:
- if `dir_score >= +2.0`: `direction_hint = BULL`
- if `dir_score <= -2.0`: `direction_hint = BEAR`
- else `direction_hint = MIXED`

If skew_change is available, it can adjust direction:
- rising skew (puts richer) supports BEAR
- falling skew supports BULL

### 5) Options anomaly score (0–100)
Compute sub-scores (each mapped to 0–100 via percentile of historical z-scores):
- `oi_score` from abs(call_oi_shock_z) and abs(put_oi_shock_z)
- `vol_score` from abs(call_vol_shock_z) and abs(put_vol_shock_z)
- `pos_score` from abs(call_pos_ratio_z) and abs(put_pos_ratio_z)
- `structure_score` from abs(wall_z) and abs(deep_itm_z) and abs(front_back_z)

Starting weights (v1):
- 35% OI
- 25% Volume
- 25% Positioning ratio
- 15% Structure

`options_anomaly_score = weighted_sum(subscores)`

### 6) Persistence score (0–100)
Purpose: avoid one-day noise.

Compute:
- Count how many of the last 3 trading days had `options_anomaly_score >= 75`
- Map 0/1/2/3 to 0/40/70/100

Also compute:
- `persistence_5d = count(score>=75 in last 5 days)` for reporting only

### 7) Candidate selection (gate)
Default selection rules:
- Keep tickers where:
  - `options_anomaly_score >= 75` OR
  - (`options_anomaly_score >= 65` AND `persistence_score >= 70`)
- Cap output to top 200 by score
- Drop candidates with missing spot or extreme data gaps

## Quality flags (to avoid garbage)
Add these flags in output when triggered:
- `NO_SPOT` spot missing
- `NO_HISTORY` fewer than 20 days of history
- `LOW_OPTIONS_LIQ` extremely low options volume
- `WIDE_STRIKE_GAPS` chain is sparse
- `SINGLE_EXPIRY` only one expiry active (usually weak)
- `DATA_SPIKE` suspicious one-day explosion likely due to data issue

Candidates with severe flags can be dropped or downweighted.

## Reason codes (make output explainable)
Attach reason tags when conditions are met:
- `OI_SHOCK_CALL`, `OI_SHOCK_PUT`
- `VOL_SHOCK_CALL`, `VOL_SHOCK_PUT`
- `POS_RATIO_CALL`, `POS_RATIO_PUT`
- `CALL_WALL`, `PUT_WALL`
- `DEEP_ITM_CALL`, `DEEP_ITM_PUT`
- `FRONT_BACK_PRESSURE`
- `SKEW_SHIFT` (if available)

## Integration with later steps
This module outputs tickers only. Next steps:
- wl_02 pulls OHLCV/ATR for these tickers
- wl_03 computes credit and cross-asset divergence for these tickers
- wl_04 computes volatility structure for these tickers
- wl_06 combines scores into final ranking and confidence
- wl_07 turns that into trade sheets

## Minimal config parameters (to be moved into config.yml)
- `LOOKBACK_DAYS = 20`
- `Z_CLIP = 5`
- `CANDIDATE_MAX = 200`
- `SCORE_THRESHOLD_STRONG = 75`
- `SCORE_THRESHOLD_WEAK = 65`
- `PERSISTENCE_THRESHOLD = 70`
- `EXPIRY_BUCKETS = [(0,14),(15,45),(46,120)]`
- `MONEYNESS_BANDS_CALL = [(0,0.90),(0.90,1.05),(1.05,999)]`
- `MONEYNESS_BANDS_PUT = [(0,0.95),(0.95,1.10),(1.10,999)]`

## Acceptance criteria (done means done)
- Produces candidates daily in < 60 seconds for your universe size (after data load)
- Candidates count is stable (not 0 and not 200 every day)
- Reason codes make sense when spot-checking
- Historical backfill produces consistent scoring (no NaN explosions)