# 04 Market Regime (Step 4: do not fight the tape)

## Objective
Step 4 classifies the broad market environment so we do **not** take single-name setups that are structurally fighting the tape.

- This step is **not** a signal generator.
- It is a **gating / confidence / sizing** layer applied to Step 5 (and optionally Step 6 risk sizing).

## Inputs
- As-of date (backtest anchor)
- Market proxies (free public):
  - Trend proxy: **SPY** (or SPX proxy)
  - Volatility proxy: **VIX** (or a volatility ETF proxy)
  - Breadth proxy (optional): advancers/decliners or a simple market breadth series

## Core outputs
- `regime_label`: `BULL` | `NEUTRAL` | `BEAR`
- `trend_state`: `UP` | `FLAT` | `DOWN`
- `vol_state`: `LOW` | `NORMAL` | `ELEVATED`
- `breadth_state` (optional): `STRONG` | `MIXED` | `WEAK`
- `regime_score` (optional): numeric composite used for sizing

## Definition of the regime
We keep Step 4 intentionally simple and robust using only public data.

### 1) Trend state (SPY)
Compute a short trend condition using one of these (pick one and standardize):
- **MA method**: SPY close relative to a short moving average (ex: 20-day SMA/EMA)
- **VWAP method**: SPY close relative to anchored VWAP (anchor = recent swing low/high or a fixed lookback)

Suggested mapping:
- `UP` if close is meaningfully above the trend reference
- `DOWN` if close is meaningfully below the trend reference
- `FLAT` otherwise

### 2) Volatility state (VIX)
Classify volatility using either:
- VIX level buckets (example thresholds), or
- VIX relative to its own recent average/percentile

Suggested mapping:
- `LOW`: volatility supportive
- `NORMAL`: acceptable
- `ELEVATED`: caution (expect whipsaws and wider stop requirements)

### 3) Breadth state (optional)
If breadth is available, compute a simple daily breadth proxy:
- `advancers / decliners` ratio, or
- `% of stocks above a short MA` proxy

Suggested mapping:
- `STRONG` if breadth supports risk-on
- `WEAK` if breadth supports risk-off
- `MIXED` otherwise

### 4) Final regime label
Combine the states into a stable label:
- `BULL` when trend is `UP` and volatility is not `ELEVATED` (and breadth not `WEAK` if used)
- `BEAR` when trend is `DOWN` and volatility is `ELEVATED` or breadth is `WEAK`
- `NEUTRAL` otherwise

## How Step 4 is applied downstream
Step 4 should influence **whether** we trade and **how much** risk we allocate.

### Direction gate (hard rule)
- If `regime_label == BULL`: allow **LONG**, restrict **SHORT** to best-in-class only
- If `regime_label == BEAR`: allow **SHORT**, restrict **LONG** to best-in-class only
- If `regime_label == NEUTRAL`: allow both, but prefer the cleanest structures

### Risk scaling (soft rule)
Step 6 uses account-risk sizing. Step 4 can scale the risk budget per trade.
Example scaling (illustrative):
- Base risk per trade = `risk_pct`
- Apply multiplier:
  - `BULL` and trade is LONG → `1.0x`
  - `BULL` and trade is SHORT → `0.5x` or `0.0x`
  - `BEAR` and trade is SHORT → `1.0x`
  - `BEAR` and trade is LONG → `0.5x` or `0.0x`
  - `NEUTRAL` → `0.75x` to `1.0x` depending on vol_state

## Parameters (TO_CONFIRM)
Replace these placeholders with the actual defaults from the Step 4 script once wired.
- `trend_lookback_days`: (ex: 20)
- `trend_buffer_pct`: (ex: 0.25% to avoid noise)
- `vix_lookback_days`: (ex: 20)
- `vix_elevated_threshold`: (ex: 20 or percentile-based)
- `breadth_enabled`: true/false
- `breadth_lookback_days`: (ex: 5)

## Output files
- `HoneyDew/data/outputs/step4_market_regime_<asof>_<tag>.csv`
  - one row per as-of date (or per day if scanning), containing the fields above

## Backtest integrity rules
- Step 4 must only use data **<= as-of date**.
- If Step 5 scans multiple days, Step 4 should be computed **per signal_date**, not just once.

## Validation checklist
- [ ] Regime label is stable (does not flip daily without a market reason)
- [ ] Long trades perform better in `BULL` than `BEAR` (directional sanity)
- [ ] Short trades perform better in `BEAR` than `BULL` (directional sanity)
- [ ] Risk scaling improves drawdowns without killing expectancy

## Notes
- If Step 4 is not yet enforced in Step 5 decisions, treat this as a reporting layer.
- When moving to live, compute Step 4 daily before scanning single names.
