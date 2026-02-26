# 06 Risk + Invalidation (Step 6)

## Objective
Convert Step 5 daily signals into a standardized trade simulation so we can:
- size positions from account risk
- apply invalidation exits (do not use fixed % stops as primary logic)
- apply a hard time stop
- compute PnL and R multiples per signal_date
- produce a trade ledger for Step 7 ranking and system evaluation

This step is for backtesting and research. It is not execution code.

## What this step assumes
- Step 5 already decided direction and produced a per day signal (`signal_date`) for each ticker.
- Step 6 treats each row as an independent trade attempt (one trade per ticker per signal_date).
- OHLCV is sourced from the local cache (`data/cache/ohlcv`).

## Inputs
### Required
- Step 5 signals CSV: `data/outputs/step5_signals_*.csv`
- OHLCV cache directory: `data/cache/ohlcv`
- Output directory: `data/outputs`

### Command line arguments
Account sizing:
- `--account-size` (example: 10000)
- `--risk-pct` (fraction of account risked per trade, example: 0.005 for 0.5%)

Exit logic:
- `--max-hold-days` (default research setting: 10 to 14)
- `--vwap-accept-bars` (integer bars, typical: 2)
- `--range-fail-days` (integer days, typical: 2 to 4)
- `--range-fail-buffer-atr` (ATR multiple buffer, typical: 0.10 to 0.35)

Optional guardrails:
- `--hard-stop-pct` (absolute hard stop, last resort)
- `--take-profit-r` (optional take profit at +R multiple)

Tagging:
- `--tag` (freeform label, example: T1 or T2)

## Key columns consumed from Step 5
Minimum expected fields:
- `ticker`, `yahoo_symbol`
- `signal_date` (backtest date for this trade attempt)
- `entry_direction` (LONG or SHORT)
- `entry_signal` (1 means take trade attempt, 0 means ignore)
- `long_trigger`, `short_trigger`
- `range_high`, `range_low` (may be NaN for LATENT regime)
- `anchored_vwap`, `vwap_dist_pct`, `vwap_unpinned`
- acceptance flags: `accept_long`, `accept_short`

Notes:
- In backtesting mode (`--scan-days > 1` in Step 5), the signals file will contain repeated tickers across multiple `signal_date` values. This is expected.

## Trade construction
### 1) Eligibility
A row is evaluated as a trade only if:
- `entry_signal == 1`
- `entry_direction` is LONG or SHORT
- required OHLCV bars exist for `signal_date` through the evaluation horizon

Rows with `entry_signal == 0` should be carried forward as non-trades or filtered out depending on the research question.

### 2) Entry price and entry day
Current research default:
- Entry is assumed at `close` on `signal_date`.

Alternative fill assumptions (not implemented unless stated):
- Next day open fill
- Trigger fill (break above long_trigger or below short_trigger intraday)

If you change the fill assumption, you must version the output and note it in `docs/changes`.

### 3) Risk dollars
- `risk_dollars = account_size * risk_pct`

Example:
- account_size = 10,000 and risk_pct = 0.005 gives $50 risk per trade.

### 4) Stop distance (the critical piece)
Step 6 should compute a stop distance in price units.

Conceptual intent:
- Stop should reflect structural invalidation, not a fixed percent.
- Stop must never be near zero.

Current implementation uses structure derived from Step 5 context:
- for BREAKOUT trades: range and acceptance context
- for LATENT trades: anchored VWAP context and recent volatility

Risk failure mode we already observed:
- if stop distance becomes extremely small, position size explodes and R becomes nonsensical.

Required safeguard (must be implemented in code for stability):
- ATR floor on stop distance
  - `stop_distance = max(stop_distance, atr * risk_floor_mult)`

If the code does not yet include `risk_floor_mult`, do not trust extreme R outputs.

### 5) Position size
- `shares = risk_dollars / stop_distance`

Recommended additional caps (research guardrails):
- Notional cap: `shares * entry_price <= account_size * max_notional_pct`
- Liquidity cap: `shares <= ADV_shares * adv_cap_pct`

These caps prevent unrealistic fills in microcaps.

## Exit rules
Step 6 exits a trade on the earliest condition that occurs after entry.

### A) Time stop
- Exit after `max_hold_days` bars.
- Reason label: `time_stop_<N>`

Interpretation:
- This enforces the system holding window (2 to 10 days target, hard max 10 to 14).

### B) VWAP acceptance against position
- Uses anchored VWAP series for the trade.
- Trigger when price demonstrates acceptance on the wrong side for `vwap_accept_bars` consecutive bars.

Direction:
- LONG: exit if closes are below VWAP for k consecutive bars
- SHORT: exit if closes are above VWAP for k consecutive bars

Reason label:
- `vwap_accept_<k>`

### C) Range break failure
Applies primarily to BREAKOUT regime.

Intent:
- If we break and cannot hold or follow through quickly, exit.

Rule:
- After entry, if within `range_fail_days` the trade does not maintain direction and price returns into the broken structure beyond a buffer, exit.

Buffer:
- `buffer = ATR * range_fail_buffer_atr`

Reason label:
- `range_break_fail`

### D) Optional hard stop
- If `hard_stop_pct` is provided, force exit when adverse move exceeds that percent from entry.
- This is a safety net, not the primary invalidation.

### E) Optional take profit
- If `take_profit_r` is provided, exit when R reaches that threshold.

## PnL and R multiple
- `pnl = shares * (exit_price - entry_price)` for LONG
- `pnl = shares * (entry_price - exit_price)` for SHORT

- `R = pnl / risk_dollars`

## Outputs
### Trade ledger
- `data/outputs/step6_trades_*.csv`

Recommended columns in the trade ledger:
- identifiers: ticker, yahoo_symbol, signal_date, tag
- entry: entry_date, entry_price, direction, shares, risk_dollars, stop_distance
- exit: exit_date, exit_price, exit_reason
- performance: pnl, R
- context passthrough: lane, entry_regime, behavior_bias, range_high, range_low, anchored_vwap

### Console summary
- number of rows read
- number of trades evaluated
- exit reason counts
- R distribution percentiles
- win rate (R > 0)

## Sanity checks to run every time
1) Confirm OHLCV rows do not extend past as-of backtest window.
2) Check for stop_distance near 0 and any gigantic share counts.
3) Investigate any R less than -10 or greater than +10.
4) Compare results with and without hard stop enabled.

## Current known issue
If you see output like:
- extremely negative mean R
- extremely large negative min R (example: -39999)

That almost always indicates stop_distance became too small for some trades.
Fix in code:
- enforce ATR floor on stop_distance
- add position caps (notional and liquidity)

## Example run
```bash
/usr/local/bin/python3 HoneyDew/scripts/step6_risk_invalidation.py \
  --in-csv HoneyDew/data/outputs/step5_signals_step3_ranked_step2_tradable_step1_candidates_2025-06-16_T2.csv \
  --out-dir HoneyDew/data/outputs \
  --cache-dir HoneyDew/data/cache/ohlcv \
  --tag T2 \
  --account-size 10000 \
  --risk-pct 0.005 \
  --max-hold-days 14 \
  --vwap-accept-bars 2 \
  --range-fail-days 3 \
  --range-fail-buffer-atr 0.25 \
  --verbose
```

## Parameter defaults we are using right now (backtest baseline)
- account_size: 10,000 (for research)
- risk_pct: 0.005 (0.5%)
- max_hold_days: 14
- vwap_accept_bars: 2
- range_fail_days: 3
- range_fail_buffer_atr: 0.25

If we change any of these, record it in `docs/changes/06_risk_invalidation_changes.md`.
