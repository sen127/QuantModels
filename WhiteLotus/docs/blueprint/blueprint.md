# WhiteLotus — Institutional Flow Intelligence Model

WhiteLotus is a standalone quantitative model designed to detect early institutional positioning through options anomalies, cross‑asset divergences, and volatility structure signals. It complements but does not overlap with HoneyDew. WhiteLotus focuses on *pre‑price* information that appears before major moves.

## Core Objective
Identify when large players (funds, banks, corporates) are quietly building positions before:
- acquisitions
- restructurings
- index inclusions
- capital raises
- regulatory events
- major partnership or contract announcements

### Explicit Exclusions
- scheduled earnings events (handled as a hard filter)
- known calendar-driven volatility (non-informational)

WhiteLotus extracts signals from footprints that cannot be hidden:
- sudden OI jumps without price movement
- deep ITM accumulation
- unusual options volume
- cross-asset divergence (equity vs credit)
- vol regime stress

## Pipeline Overview
WhiteLotus consists of eight sequential steps:

### 1. Options Anomaly Scan (wl_01)
Pull daily options chains and detect:
- OI shocks (calls, puts)
- volume shocks
- OI vs volume anomalies
- deep ITM structures
- concentration near spot walls

Output: `data/processed/candidates/`

### 2. Price + Tradability Filter (wl_02)
For candidates only:
- OHLCV
- ATR
- dollar volume filters
- basic sanity checks
- earnings proximity filter (reject if earnings within 5 trading days)
- flag earnings-related candidates explicitly

### 3. Cross‑Asset Divergence (wl_03)
Use SPY, VIX, HYG, LQD to compute:
- macro risk regime classification (risk-on / risk-off / panic)
- regime-based position size multiplier (not a binary trade filter)

### 4. Volatility Structure (wl_04)
Detect:
- vol expansion (rv5 vs rv20)
- vol‑of‑vol stress
- optional IV/skew features

### 5. Dark vs Lit Divergence (wl_05, optional)
If non‑ATS data exists:
- premium/discount prints
- dark accumulation patterns

### 6. Scoring + Direction Engine (wl_06)
Combine:
- options (60 percent weight)
- cross‑asset (20 percent)
- vol structure (20 percent)

Outputs:
- FlowAnomalyScore
- Direction
- Confidence
- Reason codes

Macro regime affects position sizing, not signal validity.

### 7. Trade Signals (wl_07)
Signal types:
- positioning breakout
- positioning reversal
- vol event setup

Outputs:
- entry
- stop (ATR-based)
- targets
- time stop
- invalidation

### 8. Backtest (wl_08)
Reconstruct candidate sets historically and evaluate:
- expectancy (avg R)
- win rate
- drawdown
- regime performance

## Directory Layout
```
WhiteLotus/
├── config/
├── data/
│   ├── raw/
│   │   └── proxies/
│   ├── processed/
│   │   ├── candidates/
│   │   └── features/
│   ├── backtests/
│   ├── results/
│   ├── archive/
│   └── cache/
├── ../market_data/
│   ├── raw/options/<vendor>/<YYYY-MM-DD>/<TICKER>.json
│   └── processed/options/<vendor>/options_<YYYY-MM-DD>.parquet
├── docs/
│   ├── modules/
│   └── changes/
├── scripts/
│   ├── wl_01_options_scan.py
│   ├── wl_02_prices_for_candidates.py
│   ├── wl_03_cross_asset_pull.py
│   ├── wl_04_vol_structure.py
│   ├── wl_05_dark_vs_lit.py
│   ├── wl_06_score.py
│   ├── wl_07_signals.py
│   ├── wl_08_backtest.py
│   └── wl_10_run_daily.py
├── README.md
├── system_overview.md
└── research_notes.md
```

## Philosophy
WhiteLotus uses *informational* signals.  
HoneyDew uses *structural* signals.  
They must stay independent and uncorrelated.  
Scheduled events are noise; only unexpected positioning carries edge.

## Next Steps
- create `config/config.yml`
- implement wl_01_options_scan.py
- add utilities for options providers

---

WhiteLotus is designed to be simple, modular, and brutally honest. The goal is clean intelligence before price moves.
