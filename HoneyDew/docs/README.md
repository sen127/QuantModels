# HoneyDew System Overview

HoneyDew is a systematic swing trading engine designed to identify institutional activity, filter for high‑quality setups, confirm price direction, manage risk precisely, and generate fully evaluated R‑based trade outcomes.

This README provides a complete high‑level overview of the system, what it needs, what it produces, and how the pipeline flows.

---

## Testing Docs
- `docs/testing/README.md` - entry point for testing documentation.
- `docs/testing/test_methodology.md` - what types of tests we run and pass/fail logic.
- `docs/testing/test_matrix_gamma.md` - gamma combinations/cohorts/horizons tested.
- `docs/testing/artifacts_index.md` - where diagnostics and manifests are stored.
- `docs/data_structure.md` - canonical data/script storage model (authoritative).
- `../../docs/changelog/2026/` - canonical combined changelog for all model changes.
- `docs/decision_book_sniper_v1.md` - executive rulebook for Step114 two-sided sniper logic.
- `docs/step114_operator_runbook.md` - operational guide for running and interpreting Step114 outputs.

---

## 1. What HoneyDew Does in One Sentence
HoneyDew finds where big money is active, filters for high‑probability structures, waits for price confirmation, sizes risk intelligently, and outputs ranked, risk‑evaluated swing trades.

---

## 2. Full Pipeline Architecture (8 Steps)

### Step 1: Institutional Flow Detection (ATS anomalies)
Purpose  
Identify stocks with unusual institutional behavior using weekly FINRA ATS data.

What we measure  
- Unusual ATS volume relative to history  
- Number of active venues  
- Trade size anomalies  
- Patterns hinting at accumulation or distribution  

Output  
A shortlist of stocks worth watching. No direction yet.

---

### Step 2: Tradability Filter (liquidity + volatility sanity)
Purpose  
Remove garbage names that cannot be traded reliably.

What we filter out  
- Illiquid names  
- Low volume  
- Erratic behavior  
- Excessive spreads  
- Volume–range inconsistency  

Output  
Only stocks that can be traded cleanly.

---

### Step 3: Price Structure & Bias (compression + VWAP)
Purpose  
Understand the current structural setup.

We measure  
- Range compression  
- Volume behavior during compression  
- Anchored VWAP position  
- Evidence of absorption (buyers or sellers)  

Output  
- Bull bias  
- Bear bias  
- Neutral (skip)

Still no entry.

---

### Step 4: Market Regime Alignment
Purpose  
Avoid fighting the broader market.

We check  
- S&P 500 short‑term trend  
- Market breadth  
- Volatility proxy  

Effect  
- Bullish setups only when market is neutral or bullish  
- Bearish setups only when market is neutral or bearish  

This adjusts confidence, not signals.

---

### Step 5: Entry Trigger (breakout acceptance)
Purpose  
Only enter after price confirms the intended direction.

Requirements  
- Break above or below compressed range  
- Acceptance beyond that level  
- Volume expansion  
- VWAP no longer pinning price  

Output  
- entry_signal = 1  
- Direction = LONG or SHORT  
- Or skip  

This is the first decision point.

---

### Step 6: Risk & Invalidation Engine
Purpose  
Simulate the entire trade and define  
- Invalidation  
- Time‑based failure  
- Position size  
- Exit reason  
- R‑multiple outcome  

Invalidation checks  
- Range break failure  
- VWAP acceptance against position  
- Hard stop percent (optional)  
- Max hold days  

Output  
A complete trade record with R‑based results.

---

### Step 7: Ranking Engine
Purpose  
Select only the highest‑quality opportunities.

Rank factors  
- Compression quality  
- Volume structure  
- Breakout cleanliness  
- ATR expansion potential  
- Strength of ATS anomaly  

Output  
Rank‑ordered trade list.

---

### Step 8: Exit Logic (profit realization)
Purpose  
Define how trades win.

Rules  
- Take profits around +1.5R to +2.5R  
- Optional extension if structure remains strong  
- Exit immediately on invalidation  
- Hard time stop at 10–14 days  

---

## 3. Inputs Required by HoneyDew

### Mandatory data  
- **FINRA ATS weekly CSVs**  
- **Daily OHLCV candles** from Yahoo Finance  
- **Anchored VWAP calculations**  
- **Computed range compression and volume metrics**

### Input file format  
All steps consume and output CSVs linked through the pipeline.

---

## 4. Outputs Produced

### Final deliverables  
- `step6_trades_*.csv` containing  
  - entry price  
  - exit price  
  - R multiple  
  - exit reason  
  - direction  
  - position size  
  - timestamps  

These represent simulated trades based on the confirmed signals.

---

## 5. How to Run the Pipeline

Example (manual per‑step execution):

```
python scripts/step1_ats.py ...
python scripts/step2_tradable.py ...
python scripts/step3_price_structure.py ...
python scripts/step4_market_regime.py ...
python scripts/step5_entry_signal.py ...
python scripts/step6_risk_invalidation.py ...
```

Or run the full chain via your own wrapper script.

---

## 6. Repository Structure

```
HoneyDew/
  ├─ scripts/                # All pipeline steps
  │    └─ research/backtests # Physical location for step100-step113 research scripts
  ├─ data/
  │    ├─ outputs            # Dated human-readable run outputs (no latest aliases by default)
  │    ├─ tape               # Append-only per-step parquet machine tape
  │    ├─ signals            # Canonical strategy ledgers (step5/5b/7)
  │    ├─ gates/step99       # Intraday gate parquet snapshots/tape (machine source for step114)
  │    ├─ live/step114       # Active live state only
  │    ├─ backtests          # All backtest/replay/research artifacts
  ├─ docs/
  │    ├─ README.md          # This file
  │    ├─ data_structure.md  # Canonical folder and naming rules
  │    ├─ modules/           # Detailed technical docs by step
  │    ├─ changes/           # Change logs for each step
  └─ ...
```

---

## 7. Design Principles

- Never predict direction. React to price.  
- Use institutional footprints to prioritize attention.  
- Keep filters strict to avoid noise.  
- Entries must be confirmed on structure and volume.  
- Risk is fixed per trade using R‑multiples.  
- Every trade must have invalidation and time stops.  
- No discretionary overrides.

---

## 8. Limitations

- ATS data is weekly and cannot reveal intraday flow  
- Breakouts can fail in choppy macro regimes  
- Slippage and real fills may differ from backtests  
- System is not optimized for microcaps or illiquid assets  

---

## 9. Example Trade (illustrative)

```
Ticker: MP  
Setup: compressed range + volume build  
Trigger: breakout with VWAP unpinned  
Entry: 29.96  
Exit: 32.50  
R multiple: +2.1R  
Exit reason: target hit  
```

---

This README provides a full descriptive overview. Technical details, formulas, and decision rules are located in the `/docs/modules` directory.
