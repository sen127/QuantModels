
====================================================

# **UPDATED QUANT MODEL BLUEPRINT**

### Structured for your final directory layout

====================================================

# **ROOT DIRECTORY**

```
QuantModel/
├── config/
├── docs/
├── logs/
├── modules/
├── scripts/
├── data/
├── backtests/
├── notebooks/
└── README.md
```

====================================================

# **1. MASTER PARAMETER LIST (Updated)**

====================================================

### **Core Alpha Engines**

1. **VCP Engine**
2. **PEAD / SUE Earnings Drift Engine**
3. **Trend Template**
4. **RS Momentum Engine**
5. **Insider Boost Engine**
6. **Dilution Risk Matrix**

### **Mandatory Risk Shields**

7. **Market Breadth Regime Filter**
8. **Liquidity & Slippage Filter**
9. **Earnings Date Blocker**
10. **Correlation Cluster Control**

### **Execution Engines**

11. **WoodPecker Selector**
12. **HoneyDew Timing**
13. **Hybrid Controller**
14. **Backtester**

====================================================

# **2. UPDATED CONFIG STRUCTURE**

Stored under:

```
QuantModel/config/config.yaml
```

### **config.yaml**

```
api_keys:
  polygon: "xxxx"
  fmp: "xxxx"

universe:
  min_price: 5
  min_dollar_volume: 50000000
  min_market_cap: 1000000000

vcp:
  contraction_threshold: 0.70
  base_range_threshold: 0.20
  volume_dryup_factor: 0.60
  breakout_volume_min: 1.5

pead:
  min_eps_surprise_pct: 0.10
  min_rvol: 1.8
  min_gap: 0.03

trend:
  rs_rank_min: 80
  sma200_slope_min: 0.01

insider:
  max_days: 40
  ceo_weight: 3
  director_weight: 1
  size_vs_salary_weight: 2
  size_vs_float_weight: 2

dilution:
  runway_cutoff: 6
  runway_warning: 12

breadth:
  low_threshold: 40
  high_threshold: 60

liquidity:
  max_avg_spread_pct: 0.005
  min_median_trade_size: 5000
  min_spread_stability_pct: 40

earnings_blocker:
  no_entry_days_before: 3

correlation:
  max_corr: 0.70
  max_cluster_positions: 2

risk:
  max_positions: 8
  risk_per_trade: 0.01
  max_sector_exposure: 0.25

macro_filter:
  use_macro: true
  vix_threshold: 22
```

====================================================

# **3. DIRECTORY LAYOUT (FINAL VERSION)**

====================================================

### **data/raw/**

Contains ALL raw API downloads:

```
data/raw/ohlcv/
data/raw/intraday/
data/raw/fundamentals/
data/raw/insider/
data/raw/macro/
```

### **data/processed/**

Your feature engineering outputs:

```
data/processed/universe/
data/processed/features/
data/processed/breadth/
data/processed/liquidity/
data/processed/correlations/
```

Stored as **parquet** for performance.
These are not meant to be manually viewed.

### **data/outputs/**

Human-readable files for daily work:

```
data/outputs/signals_daily/       ← CSV + HTML + PDF
data/outputs/honeydew_intraday/   ← CSV
data/outputs/trade_plans/         ← CSV + JSON
data/outputs/risk_reports/        ← PDF/HTML
```

### **data/archive/**

Daily snapshots + backtests:

```
data/archive/YYYY_MM_DD/
data/archive/old_backtests/
data/archive/old_signals/
```

This prevents bloat.

====================================================

# **4. UPDATED PIPELINE (MODULE-BY-MODULE)**

====================================================

Each script sits in `scripts/`.

I rewrite EVERYTHING so it aligns with the new structure.

---

# **SCRIPT 01: Universe Builder**

`scripts/01_build_universe.py`

Input:

```
data/raw/ohlcv/
data/raw/fundamentals/
```

Output:

```
data/processed/universe/universe.parquet
data/outputs/universe.csv   ← human readable
```

Filters:

* price ≥ 5
* dollar volume ≥ 50M
* market cap ≥ 1B
* exclude OTC/ADR

---

# **SCRIPT 02: Daily Bars Puller**

`scripts/02_pull_daily_bars.py`

Pulls OHLCV → write:

```
data/raw/ohlcv/{ticker}.parquet
```

---

# **SCRIPT 03: Fundamentals Puller**

`scripts/03_pull_fundamentals.py`

Pulls:

* eps actual & estimate
* revenue growth
* cash, burn rate
* shares outstanding
* earnings dates
* insider transactions

Writes:

```
data/raw/fundamentals/
data/raw/insider/
```

---

# **SCRIPT 04: Feature Builder**

`scripts/04_build_features.py`

This is the BIG one.

Computes:

### **VCP**

* ATR%
* contraction ratio
* 20d base range
* volume dry-up factor

### **PEAD**

* eps_surprise_pct
* earnings-day RVOL
* gap percent
* revenue growth

### **Trend**

* SMA20 / 50 / 150 / 200
* RS rank
* SMA200 slope
* 65d ROC
* monthly trend

### **Dilution**

* runway months
* offering count
* YOY dilution
* market cap bucket

### **Insider**

* cluster count
* ceo/cfo weighting
* size vs salary
* size vs float
* recentness weighting

### **Breadth**

* NYSE % above 50MA
* SPX % making highs
* A/D slope

### **Liquidity**

* avg_spread_pct_20d
* median_trade_size
* spread_stability_pct

### **Correlation**

* rolling 45d correlation matrix (stored separately)

Output:

```
data/processed/features/features.parquet
data/processed/breadth/breadth.parquet
data/processed/liquidity/liquidity.parquet
data/processed/correlations/corr_matrix.parquet
```

---

# **SCRIPT 05: WoodPecker Selector**

`scripts/05_woodpecker_select.py`

Scoring:

* PEAD (35)
* Trend (35)
* VCP (20)
* Insider (+20 bonus)
* Dilution (-30 penalty)

Rules:

* breadth < 40 → reject
* liquidity fails → reject
* days_to_earnings ≤ 3 → reject
* dilution risk ≥ 70 → reject

Output:

```
data/outputs/signals_daily/woodpecker_watchlist.csv
signals/woodpecker_watchlist.parquet
```

---

# **SCRIPT 06: Intraday Puller**

`scripts/06_pull_intraday.py`

Writes:

```
data/raw/intraday/{ticker}.parquet
```

---

# **SCRIPT 07: HoneyDew Timing Engine**

`scripts/07_honeydew_score.py`

Intraday features:

* VWAP reclaim
* volume burst
* spread compression
* micro pullback
* 20 EMA > 50 EMA
* breakout retest

Breadth must be > 40
VIX must be < threshold

Output:

```
data/outputs/honeydew_intraday/{date}_honeydew.csv
signals/honeydew_scores.parquet
```

---

# **SCRIPT 08: Hybrid Controller**

`scripts/08_hybrid_controller.py`

### **Entry Logic**

* enter on HoneyDew Tier A/B
* or enter on daily breakout after 7 days

### **Earnings Blocker**

* no entry if days_to_earnings ≤ 3

### **Correlation Control**

* corr(i, j) > 0.70 → cannot hold both
* max 2 correlated positions per cluster

### **Sizing**

1 percent risk
stop = min(7 percent, 2.5 ATR)

Output:

```
data/outputs/trade_plans/{date}_tradeplan.csv
signals/trade_plan.parquet
```

---

# **SCRIPT 09: Backtester**

`scripts/09_backtest.py`

Simulates:

* VCP engine
* PEAD engine
* liquidity filter
* breadth filter
* dilution filter
* insider impact
* correlation clustering
* earnings blocker
* hybrid execution

Outputs:

```
backtests/runs/{timestamp}/equity_curve.png
backtests/runs/{timestamp}/trades.csv
backtests/reports/{timestamp}_report.html
```

====================================================