# 02 Tradability Filter (Step 2: liquidity + volatility sanity)

## Objective
Remove names that are not realistically tradable for a 2 to 10 day swing system.
This step is strictly about execution feasibility and volatility sanity.
No direction is assigned here.

## Inputs
- Step 1 candidates (ATS anomaly list)
- Daily OHLCV (cached under `HoneyDew/data/cache/ohlcv/`)
- Tier mode (T1, T2)
- As-of date (for backtests and reproducibility)

## Outputs
- Step 2 tradable candidates CSV
- Output is a subset of Step 1 plus added liquidity/volatility columns
- Still no entries, no confirmed direction

## Core logic
This step applies hard filters to avoid two failure modes:
- **Dead liquidity**: you cannot enter/exit without large slippage.
- **Untradeable chaos**: realized volatility is too high for the hold window and stop/invalidation model.

### Filters applied
1) Liquidity floor
- Use average daily dollar volume and/or share volume over a lookback window.
- Reject if below the minimum threshold.

2) Volatility sanity
- Use ATR% (ATR divided by price) over a lookback window.
- Reject if above the max threshold.

3) Price sanity (optional)
- Reject penny/low-price names if the model is not designed for them.
- Reject names with extreme single-day gaps if we cannot size them safely.

## Parameters (must match code)
**Do not guess. Copy these from the Step 2 script `argparse` section.**

### Required CLI args
- `--in-csv`: Step 1 candidates input
- `--out-dir`: output directory
- `--asof-date`: evaluation date
- `--cache-dir`: OHLCV cache
- `--tag`: run tag (T1/T2)

### Threshold args (fill from code)
Record the exact defaults and what we currently use.

| Parameter | Meaning | Default in code | Current chosen value | Notes |
|---|---|---:|---:|---|
| `min_adv_shares` | Min average daily share volume | TO_CONFIRM | TO_CONFIRM | Lookback: TO_CONFIRM |
| `min_adv_dollars` | Min average daily dollar volume | TO_CONFIRM | TO_CONFIRM | Prefer dollars for comparability |
| `atr_lookback` | ATR lookback length | TO_CONFIRM | TO_CONFIRM | Typical: 14 |
| `max_atr_pct` | Max ATR% allowed | TO_CONFIRM | TO_CONFIRM | Reject “too noisy” |
| `min_price` | Min last close price | TO_CONFIRM | TO_CONFIRM | Optional |
| `max_gap_pct` | Max single-day gap% allowed | TO_CONFIRM | TO_CONFIRM | Optional |

## Calculations (definition-level)
All formulas below must match the implementation.

### Average Daily Volume (ADV)
- `adv_shares = mean(volume, lookback)`
- `adv_dollars = mean(close * volume, lookback)`

### ATR and ATR%
- `true_range = max(high-low, abs(high-prev_close), abs(low-prev_close))`
- `atr = mean(true_range, atr_lookback)`
- `atr_pct = atr / close`

### Gap%
- `gap_pct = abs(open - prev_close) / prev_close`

## Output schema (CSV contract)
Document the exact output columns produced by Step 2.

### Minimum required columns
- `ticker`
- `yahoo_symbol`
- `ok` (True if passed Step 2)

### Liquidity / volatility columns (confirm from output)
- `adv_shares`
- `adv_dollars`
- `atr`
- `atr_pct`
- `last_close`
- `last_volume`

### Failure reason
- `why` should contain semicolon-delimited reasons, for example:
  - `illiquid_adv`
  - `too_volatile_atr`
  - `below_min_price`
  - `gap_too_large`

## Rationale for thresholds (short, practical)
Fill these after the thresholds are confirmed.

- Liquidity floor: prevents slippage and inability to exit.
- ATR% cap: keeps the system aligned with the planned hold window and invalidation logic.
- Min price (if used): reduces microstructure noise and prevents distorted ATR%.
- Gap cap (if used): prevents overnight risk dominating the trade.

## Backtest vs live behavior
- Backtest: Step 2 should evaluate using data up to `--asof-date`.
- Live: Step 2 evaluates using the latest available bar.
- If the script supports multiple windows or scan-days, document how it affects row counts.

## Implementation references
- Script: `HoneyDew/scripts/step2_tradability_filter.py` (CONFIRM PATH)
- Data cache: `HoneyDew/data/cache/ohlcv/`

## Change log
Any change to thresholds must be recorded in:
- `HoneyDew/docs/changes/02_tradability_filter.md`
