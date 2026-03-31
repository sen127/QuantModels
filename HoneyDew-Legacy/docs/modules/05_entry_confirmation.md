# 05 Entry Confirmation (Step 5: trigger + watchlist)

## Objective
Convert bias into a trade only when price confirms.
This is the first step that can produce entry_signal = 1.

## Inputs
- Step 3 ranked candidates CSV
- OHLCV cache: `data/cache/ohlcv`
- `--asof-date` (required)
- `--scan-days` (backtesting mode)
  - emits per-day signals across the prior N days ending at as-of
- Optional: `--enable-watchlist`

## Two regimes produced
1) BREAKOUT
- Defined range (range_high, range_low)
- Trigger requires an actual break of the range

2) LATENT
- Coiled candidates (often B_LATENT) that can trigger without a classic range break
- Think: sleeping setups where direction is biased but not exploded yet

## What Step 5 checks (conceptually)
- Tight range present (compression)
- Break event (broke_up or broke_dn) when applicable
- Acceptance condition (accept_long or accept_short)
- Volume expansion (relative to vol_ma)
- VWAP not pinning price (vwap_unpinned)
- Bias alignment (behavior_bias should not conflict with direction)

## Outputs
1) Entry table
- `step5_entry_*.csv`
- One row per ticker for the as-of day evaluation

2) Backtest signals table (scan-days)
- `step5_signals_*.csv`
- Multiple rows per ticker, one per signal_date in the scan window
- This is expected and correct for backtesting

3) Watchlist file (if enabled)
- `step5_watchlist_*.csv`
- Only includes rows where watch_signal = 1
- If `watch_direction = SKIP`, it is NOT on the watchlist

## Interpreting key columns
- behavior_bias: BULL / BEAR context from Step 3
- entry_direction: LONG / SHORT / SKIP
- entry_signal: 1 means valid entry trigger
- watch_direction: WATCH_LONG / WATCH_SHORT / SKIP
- watch_signal: 1 means add to watchlist
- why: semicolon-separated kill reasons when skipped

## Common skip reasons (why)
Examples seen in outputs:
- no_tight_range
- no_break
- not_near_edge
- no_vol_expansion
- no_vol_build
- no_acceptance
- vwap_pinned
- bias_conflict (when enabled)

## Backtesting note
If you see "multiple entries for same ticker" in step5_signals, that is correct because scan-days emits per-day signals.


# 05 Entry Confirmation (Step 5)

## Purpose
Turn Step 3 bias into an actionable decision.
- `entry_signal = 1` only when price confirms direction.
- Otherwise produce `why` kill reasons and optional watchlist candidates.

This step is designed for both:
- **As-of evaluation** (one row per ticker).
- **Backtest scan** (many rows per ticker across `signal_date`).

## Inputs
### Required
- Ranked candidates from Step 3
  - Example: `data/outputs/step3_ranked_*.csv`
- Daily OHLCV cache
  - `data/cache/ohlcv/yahoo_<TICKER>_1y_1d.csv`
- `--asof-date` (YYYY-MM-DD)
- `--cache-dir`
- `--out-dir`

### Optional
- `--scan-days N`
  - Backtesting mode.
  - Emits one evaluation per day for each ticker across the window ending at `asof-date`.
- `--enable-watchlist`
  - Produces `step5_watchlist_*.csv`.

## Outputs
### 1) Entry table (as-of snapshot)
- File: `step5_entry_<...>.csv`
- Rows: 1 per ticker.
- Meaning: what the setup looks like exactly on `asof-date`.

### 2) Signals table (backtest scan)
- File: `step5_signals_<...>.csv`
- Rows: multiple per ticker.
- Key column: `signal_date`.
- Meaning: the same Step 5 rules applied day-by-day across the scan window.

This is why you can see multiple rows for the same ticker in backtests.

### 3) Watchlist table (optional)
- File: `step5_watchlist_<...>.csv`
- Rows: subset where `watch_signal = 1`.
- If `watch_direction = SKIP`, it does not appear in the watchlist.

## Concepts and regimes
Step 5 outputs **two structural regimes**. This is not market regime, it is setup regime.

### A) BREAKOUT
We have a defined range and we want a break plus confirmation.
- Uses `range_high`, `range_low`, `range_pct`.
- Break flags: `broke_up`, `broke_dn`.

### B) LATENT
Coiled, biased names without a clean, classic range.
- Most common lane: `B_LATENT`.
- Treat as “sleeping setups” that can resolve quickly.
- Still require confirmation constraints like acceptance and VWAP behavior.

## What Step 5 computes
Step 5 is a decision layer built from measurable checks.

### Range and structure
- `range_high`, `range_low`
  - Only meaningful for BREAKOUT.
- `range_pct`
  - `(range_high - range_low) / range_low`.

### Triggers
- `long_trigger`
  - Price level that defines a long confirmation.
- `short_trigger`
  - Price level that defines a short confirmation.

### Volume
- `vol_ma`
  - Rolling average volume (window is set in code).
- `vol_expansion`
  - 1 when current volume qualifies as expanded vs `vol_ma`.
- `no_vol_build`
  - Used when the pre-break volume pattern is not constructive.

### Anchored VWAP
- `avwap_anchor_date`
  - The anchor date used for AVWAP.
- `anchored_vwap`
  - AVWAP value on `signal_date`.
- `vwap_dist_pct`
  - Distance from AVWAP.
- `vwap_unpinned`
  - 1 when price is not pinned to VWAP (allows motion).

### Acceptance
Acceptance is the “do we hold above or below the key level” confirmation.
- `accept_long = 1` implies acceptance above the relevant breakout or trigger level.
- `accept_short = 1` implies acceptance below the relevant breakdown or trigger level.

## Decision logic
Step 5 produces 2 separate decisions.

### 1) Entry decision
- `entry_direction` in {`LONG`, `SHORT`, `SKIP`}
- `entry_signal` in {0, 1}

The system attempts to choose a direction only when:
- Direction aligns with Step 3 bias (`behavior_bias`) unless explicitly allowed.
- Confirmation conditions pass (break, acceptance, volume, VWAP unpinned).

Entry rules, simplified:
- LONG entry allowed when:
  - `behavior_bias == BULL`
  - and either:
    - BREAKOUT: `broke_up == 1`
    - LATENT: latent confirmation gate passes (see watch logic and why reasons)
  - and `accept_long == 1`
  - and `vwap_unpinned == 1`
  - and volume gate passes (`vol_expansion == 1` where required)

- SHORT entry allowed when:
  - `behavior_bias == BEAR`
  - and either:
    - BREAKOUT: `broke_dn == 1`
    - LATENT: latent confirmation gate passes
  - and `accept_short == 1`
  - and `vwap_unpinned == 1`
  - and volume gate passes

If any required gate fails, `entry_signal = 0` and reasons are appended into `why`.

### 2) Watch decision
- `watch_direction` in {`WATCH_LONG`, `WATCH_SHORT`, `SKIP`}
- `watch_signal` in {0, 1}

Watchlist is for names that are close, but not triggered.
Typical cases:
- LATENT names that are biased and coiled but missing 1 confirmation gate.
- BREAKOUT names near trigger levels but missing the break or acceptance.

Important:
- Watchlist is not “anything interesting”. It is “nearly triggered under our rules”.

## Interpreting the output columns
- `entry_regime`: `BREAKOUT` or `LATENT`.
- `lane`: Step 3 lane, common values: `A_EXPANDED`, `MID`, `B_LATENT`.
- `latent_ok`: 1 means it qualifies as a valid latent candidate.
- `behavior_bias`: bias from Step 3, `BULL` or `BEAR`.
- `entry_direction`: final decision direction.
- `entry_signal`: 1 means enter on that `signal_date`.
- `watch_direction`: watch action.
- `watch_signal`: 1 means add to watchlist.

## Kill reasons (`why`)
`why` is a semicolon separated list of failed gates.
Common reasons:
- `no_tight_range`
- `no_break`
- `not_near_edge`
- `no_vol_expansion`
- `no_vol_build`
- `no_acceptance`
- `vwap_pinned`
- `bias_conflict`
- `low_compression`

Debug rule:
- If `entry_signal = 0`, the “truth” is in `why`.
- Do not eyeball the row without reading `why`.

## Backtesting expectations and data integrity
- In `step5_signals_*.csv`, seeing multiple rows per ticker is correct.
  - One row per `signal_date`.
- Every evaluation must only use data at or before `signal_date`.
  - No future bars.
- Cache files can contain newer data than the as-of window.
  - Step 5 must slice `df[df.date <= signal_date]` before computing.

## Known schema note
Backtest signal files include per-day rows (`signal_date`).
As-of entry files are per ticker (single evaluation).
We may later simplify redundant columns for production clarity.

## Parameters
This doc describes the logic.
The exact numeric thresholds live in code.
When stable, document them here as a table:
- Tight range definition
- Near edge threshold
- Volume expansion threshold
- Acceptance rule details
- VWAP pin and unpin logic

(Placeholders to fill after final tuning.)