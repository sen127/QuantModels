# 08 Exit Management (Step 8: profit taking and trade management)

## Objective
Systematize exits for winners and losers so results are reproducible.
Exit logic must be deterministic and consistent across backtest and live.

## What Step 8 does
Given an **open trade** (usually created in Step 6 simulation or later live execution), Step 8 evaluates a daily decision:
- **HOLD** (do nothing)
- **REDUCE** (optional partial take-profit)
- **EXIT** (close the position)

Exit decisions are evaluated in a strict priority order to avoid conflicting rules.

## Inputs
Per-trade (from Step 6 output or live state):
- `ticker`
- `direction` (LONG or SHORT)
- `entry_date`
- `entry_price` (assumed fill price)
- `risk_per_share` (the R-unit denominator, must be > 0)
- `range_high`, `range_low` (the compression range used for the break)
- `anchored_vwap` and `avwap_anchor_date` (if used)
- `max_hold_days` (policy)

Daily market data:
- OHLCV bars from the same source used elsewhere (yahoo cache)
- If Step 8 is run in backtest mode, it uses future bars after `entry_date`.

Derived signals (from Step 6 or recomputed here):
- `vwap_accept_against`: VWAP acceptance against the position for k consecutive bars
- `range_break_fail`: break failure within N days of entry

## Outputs
Backtest:
- `exit_date`, `exit_price`
- `exit_reason` (enumerated)
- `pnl`, `R_multiple`

Live:
- daily flags: `hold/reduce/exit` plus reason codes

---

## Core policy
### Exit priority (highest to lowest)
1) **Hard stop** (if enabled)
2) **Invalidation exits** (VWAP acceptance against the trade, range-break failure)
3) **Profit taking** (targets in R)
4) **Time stop** (max holding period)

Rationale: survivability comes first, then correctness, then harvesting.

---

## Parameter specification (v1 defaults)
These parameters should match Step 6 unless explicitly overridden.

| Parameter | Type | Default | Meaning |
|---|---:|---:|---|
| `max_hold_days` | int | 14 | Force exit when holding period reaches this many trading days |
| `hard_stop_pct` | float | 0.00 | Optional absolute stop as % of entry price. 0 disables |
| `vwap_accept_bars` | int | 2 | Consecutive closes on wrong side of AVWAP needed to invalidate |
| `range_fail_days` | int | 3 | Window after entry where break failure is evaluated |
| `range_fail_buffer_atr` | float | 0.25 | Buffer (ATR multiple) allowed before declaring the break failed |
| `take_profit_r` | float | 2.0 | Base take-profit in R units |
| `take_profit_min_r` | float | 1.5 | Lower band of the target zone |
| `take_profit_max_r` | float | 2.5 | Upper band of the target zone |
| `partial_tp_enabled` | bool | false | If true, allow partial at +1R and manage remainder |
| `partial_tp_r` | float | 1.0 | R threshold for partial take-profit |
| `partial_tp_fraction` | float | 0.50 | Portion of position to sell/buy-to-cover on partial |

Notes:
- `risk_per_share` comes from Step 6 sizing logic and must be persisted.
- `ATR` refers to a standard daily ATR (e.g., 14) computed on the same OHLCV series.

---

## Rule definitions
### 1) Hard stop (optional)
Only used if `hard_stop_pct > 0`.

- LONG: stop price = `entry_price * (1 - hard_stop_pct)`
- SHORT: stop price = `entry_price * (1 + hard_stop_pct)`

Trigger condition (conservative backtest fill):
- LONG: if `low <= stop_price` then exit at `stop_price`
- SHORT: if `high >= stop_price` then exit at `stop_price`

### 2) VWAP acceptance against position
Uses `anchored_vwap` series from `avwap_anchor_date`.

- LONG invalidation: close < AVWAP for `vwap_accept_bars` consecutive bars
- SHORT invalidation: close > AVWAP for `vwap_accept_bars` consecutive bars

Exit fill assumption:
- exit at next day open after confirmation bar, or same-day close (choose one and keep consistent)

Recommended default for backtests: **exit at next day open** to avoid look-ahead bias.

### 3) Range break failure (early failure)
This catches false breaks soon after entry.

Inputs:
- `range_high`, `range_low`
- `ATR` on entry date (or latest available)
- `range_fail_days`
- `range_fail_buffer_atr`

Define buffer:
- `buffer = ATR * range_fail_buffer_atr`

Conditions:
- LONG break failure (within `range_fail_days` after entry):
  - if price closes back **below** `range_high - buffer` and fails to reclaim within the window
- SHORT break failure:
  - if price closes back **above** `range_low + buffer` and fails to re-break within the window

Exit fill assumption:
- exit at next day open after failure condition is confirmed.

### 4) Profit taking (systematic)
Base R multiple definition:
- LONG: `R = (exit_price - entry_price) / risk_per_share`
- SHORT: `R = (entry_price - exit_price) / risk_per_share`

Primary target:
- Exit when `R >= take_profit_r`.

Target zone (optional band):
- You may implement band logic as:
  - take-profit if `R` enters `[take_profit_min_r, take_profit_max_r]`
  - prefer exiting closer to `take_profit_r` for simplicity

Partial take-profit (optional, OFF by default):
- If enabled and `R >= partial_tp_r`, close `partial_tp_fraction` of the position.
- Remainder continues to run until invalidation or time stop.

### 5) Time stop
If trade age (trading days) >= `max_hold_days`, exit at next day open.

---

## Decision flow (deterministic)
For each trade, for each day after entry:
1) If hard stop hit (intraday): EXIT reason = `hard_stop`
2) Else if VWAP acceptance against: EXIT reason = `vwap_accept_{k}`
3) Else if range break failure (within window): EXIT reason = `range_break_fail`
4) Else if profit target hit: EXIT reason = `take_profit_{take_profit_r}R`
5) Else if time stop: EXIT reason = `time_stop_{max_hold_days}`
6) Else: HOLD

This priority order must be identical in backtest and live.

---

## Backtest assumptions (must be explicit)
To keep results stable:
- Use **next-day open** for exits triggered by close-based conditions (VWAP acceptance, range failure, time stop, profit target).
- Use **stop price** fill for hard stop intraday triggers.
- Do not mix same-day close fills with next-day open fills unless documented.

---

## Reason codes (enumeration)
- `hard_stop`
- `vwap_accept_2` (or `vwap_accept_{k}`)
- `range_break_fail`
- `take_profit_2.0R` (or configured)
- `time_stop_14` (or configured)

---

## Notes
- Exit rules should stay minimal. Most edge comes from Step 1 + Step 3 + Step 5 quality.
- Step 6 and Step 8 must agree on:
  - how `risk_per_share` is defined
  - exit fill assumptions
  - definition of VWAP acceptance and range failure
