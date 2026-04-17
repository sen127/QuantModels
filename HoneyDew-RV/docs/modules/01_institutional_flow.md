# 01 Institutional Flow (Step 1: ATS anomaly detection)

## Objective
Detect unusual institutional activity using weekly FINRA ATS data. This step finds attention worthy names. It does not predict direction.

## Why this exists
ATS is the best cheap proxy we have for institutional flow. The goal is to identify names where institutions are unusually active, then let price action decide direction in later steps.

## Inputs
- Weekly FINRA ATS CSVs (by week, by ticker, by venue)
- Optional universe constraints (tier mode like T1, T2)

## Output
- Step 1 candidates CSV: tickers plus ATS anomaly features
- No LONG/SHORT here

## Core logic
We flag tickers where ATS activity is abnormal versus the ticker’s own recent history.

### What we measure
- ATS weekly volume versus its own history (z-score, percentile, or both)
- Venue breadth: number of ATS venues active in the week
  - single venue is weaker
  - multiple venues is stronger
- Average trade size proxy: weekly_shares / weekly_trade_count
  - large can imply block-style flow
  - many small can imply algo accumulation

## Parameters and thresholds (must match the code)
This section is the key missing piece. The source of truth is the Step 1 script. Do not freehand numbers here.

### CLI parameters
Fill these from the Step 1 script `argparse` block.
- `--in-dir` (ATS raw folder)
- `--out-dir`
- `--asof-date` or `--week` (if used)
- `--lookback-weeks`
- `--min-venues`
- `--min-ats-volume` (if used)
- `--zscore-threshold` or `--percentile-threshold` (if used)
- `--tier` (T1, T2) and what it changes

### Default values
Document the actual defaults from code.
- lookback window: TODO from script
- anomaly threshold: TODO from script
- minimum venue count: TODO from script

### Rationale for ranges
For each threshold above, add one line:
- what risk it controls (false positives, noise, illiquidity)
- why that number is not arbitrary (empirical backtest, common microstructure practice, or conservative constraint)

## Backtesting notes
- Step 1 is time indexed by ATS week. Downstream steps use an as-of date for price context.
- If you backtest by date, you must ensure ATS weeks used are strictly prior to or equal to the as-of date.

## Known limitations
- ATS tells you who is active, not what direction wins.
- Venue breadth is a heuristic.
- ATS data is delayed and aggregated; you will not see intraday intent.

## Related docs
- Change log: `HoneyDew/docs/changes/01_institutional_flow.md` (add every threshold change here with date and reason)
