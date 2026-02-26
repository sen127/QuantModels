# 03 Price Structure (Step 3)

## Objective
Convert the **tradable** institutional candidates (Step 2 output) into a **directional bias** (BULL / BEAR / NEUTRAL) by reading price structure.

This step answers: **What is price doing around value and range?**

- Output is a **bias + lane + metrics**.
- **No entry signals** are generated here.

---

## Inputs
### Required
- Step 2 output CSV (tradable candidates)
- Daily OHLCV cache: `HoneyDew/data/cache/ohlcv/*.csv`
- `--asof-date` (hard requirement for backtesting integrity)

### Recommended
- `--lookback-days` (example used previously: 180)
- `--compression-window` (typical: 5–10 trading days)
- `--avwap-anchor-mode` (how we choose the anchored VWAP anchor date)

---

## Core concepts and what we compute

### 1) Compression (range tightening)
**Goal:** detect a coiled range where price is compressing.

**Definition (daily bars):**
- For a window of `W` bars ending at `asof_date`:
  - `range_high = max(high[t-W+1..t])`
  - `range_low  = min(low[t-W+1..t])`
  - `range_pct  = (range_high - range_low) / max(1e-9, range_low)`

**Interpretation:**
- Lower `range_pct` = tighter structure.
- Compression is a prerequisite for the Step 5 trigger.

**Outputs:**
- `range_high`, `range_low`, `range_pct`
- `compression_score` (see below)

### 2) Volume behavior during compression (absorption vs drift)
**Goal:** detect accumulation/absorption behavior.

We look for situations where **volume builds** while **range stays tight**.

**Common features:**
- `vol_ma` = moving average of volume over `V` bars (example: 20)
- `vol_build` = slope or % change of volume over the compression window
- `vol_persist_60d` = fraction of days in last 60 sessions with volume >= vol_ma (persistence proxy)

**Interpretation:**
- Rising / persistent volume + tight range supports absorption.

### 3) Anchored VWAP behavior (value reference)
**Goal:** decide whether price is being **defended above** VWAP (bullish) or **capped below** VWAP (bearish).

**Anchored VWAP (AVWAP):**
For anchor date `t0` and current date `t`:
- `anchored_vwap = sum(typical_price_i * volume_i) / sum(volume_i)` for i in [t0..t]
- `typical_price = (high + low + close) / 3`

**Distance from VWAP:**
- `vwap_dist_pct = (close - anchored_vwap) / max(1e-9, anchored_vwap)`

**Pinning / unpinning proxy:**
- `vwap_unpinned = 1` when price is not repeatedly closing on VWAP within a tight band.
- If the script uses a threshold band (e.g., within X%), document it here.

**Interpretation:**
- `close > AVWAP` and holding = bullish context.
- `close < AVWAP` and failing = bearish context.

### 4) Bias assignment (BULL / BEAR / NEUTRAL)
**Goal:** produce a directional bias that later steps can confirm.

**Inputs used (typical):**
- AVWAP relationship (above / below)
- AVWAP slope or stability (if computed)
- Compression status
- Volume behavior
- Break attempts or rejections (if computed)

**Bias rules (v1, conceptual):**
- **BULL** when:
  - price is above AVWAP (or reclaims and holds), AND
  - compression exists or structure is clean, AND
  - volume behavior does not contradict (no heavy distribution signals)

- **BEAR** when:
  - price is below AVWAP (or rejects), AND
  - compression exists or structure is clean, AND
  - volume behavior supports distribution / rejection

- **NEUTRAL / SKIP** when:
  - VWAP signals conflict, OR
  - structure is too messy/expanded, OR
  - compression is weak and volume is not supportive

### 5) Lane assignment (quality bucket)
**Goal:** categorize setup quality and maturity to support ranking and watchlist.

We currently use lanes like:
- `B_LATENT`  = compressed/coiled, not yet breaking (highest watch value)
- `MID`       = mixed structure or less clean
- `A_EXPANDED`= already extended or moved (late)

**Lane rules (v1, conceptual):**
- `B_LATENT` if compression is strong and price is not extended.
- `A_EXPANDED` if price has already expanded meaningfully relative to range/ATR.
- `MID` otherwise.

---

## Parameters
This table must match the script’s argparse defaults.

| Parameter | Meaning | Typical / Default | Notes |
|---|---:|---:|---|
| `asof_date` | Backtest cut-off | required | **Must slice OHLCV <= asof_date** |
| `lookback_days` | history window used | TO_CONFIRM | used for AVWAP anchor search, persistence, etc |
| `compression_window` | bars used for range compression | TO_CONFIRM | usually 5–10 |
| `vol_ma_window` | volume MA window | TO_CONFIRM | usually 20 |
| `vwap_pin_band_pct` | how close is “pinned” | TO_CONFIRM | defines `vwap_unpinned` |
| `lane_thresholds` | thresholds for latent/expanded | TO_CONFIRM | based on range_pct, ATR%, extension |

**Action item:** copy real values from the Step 3 script’s CLI into this table.

---

## Output files
- `step3_metrics_*.csv`
  - Row-per-ticker with computed features
- `step3_ranked_*.csv`
  - Step 2 tickers + Step 3 features + `behavior_bias` + `lane`

---

## Output schema contract (must stay stable)
### Required columns produced by Step 3
- `ticker`, `yahoo_symbol`
- `last_date` (should equal `asof_date` if data exists)
- `first_date` (start of usable history after slicing)
- Range/compression: `range_high`, `range_low`, `range_pct`, `compression_score`
- Volume: `vol_ma`, `last_volume`, `vol_build`, `vol_persist_60d` (if present)
- AVWAP: `avwap_anchor_date`, `anchored_vwap`, `vwap_dist_pct`, `vwap_unpinned`
- Bias + lane: `behavior_bias` (BULL/BEAR/NEUTRAL), `lane`

### Required “why” reasoning (if present)
If we emit `why`, it should be a semicolon-separated list like:
- `low_compression`
- `bias_conflict`
- `vwap_pinned`
- `too_extended`

---

## Backtesting integrity rules (non-negotiable)
1) **Hard slice OHLCV to `date <= asof_date`** before any calculation.
2) Any rolling window must be computed on the sliced data.
3) If cache contains future dates, they must be ignored.

---

## Validation checklist
- For a known ticker, verify `last_date == asof_date`.
- Confirm `range_high/low` match the last `compression_window` bars.
- Confirm AVWAP anchor date is <= asof_date.
- Spot-check that `behavior_bias` matches the VWAP relationship and recent structure.

---

## Change log
Track changes in: `HoneyDew/docs/changes/03_price_structure_changes.md`
