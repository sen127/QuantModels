WoodPecker/
├── config/
│   └── config.yaml
│
├── scripts/
│   ├── 00_init_environment.py
│   ├── 01_build_universe.py
│   ├── 02_pull_daily_bars.py
│   ├── 03_pull_fundamentals.py
│   ├── 04_build_features.py
│   ├── 05_woodpecker_select.py
│   ├── 06_pull_intraday.py
│   ├── 07_honeydew_score.py
│   ├── 08_hybrid_controller.py
│   └── 09_backtest.py
│
├── lib/
│   ├── io.py
│   ├── utils.py
│   ├── indicators.py
│   ├── scoring.py
│   ├── filters.py
│   └── data_clients.py
│
├── data/
│   ├── raw/
│   │   ├── ohlcv_daily/
│   │   ├── intraday_1m/
│   │   ├── fundamentals/
│   │   ├── insider/
│   │   └── macro/
│   │
│   ├── processed/
│   │   ├── universe/
│   │   ├── features_core/
│   │   ├── features_insider/
│   │   ├── features_dilution/
│   │   ├── breadth/
│   │   ├── liquidity/
│   │   └── correlations/
│   │
│   ├── outputs/
│   │   ├── signals_daily/
│   │   ├── honeydew_intraday/
│   │   ├── trade_plans/
│   │   └── risk_reports/
│   │
│   ├── archive/
│   │   ├── daily_snapshots/
│   │   ├── backtests/
│   │   └── signals/
│   │
│   ├── trades/
│   │   ├── live_trades/
│   │   └── trade_plans/
│   │
│   ├── results/
│   │   ├── daily_reports/
│   │   └── risk_reports/
│   │
│   └── cache/
│
├── docs/
│   ├── RUNBOOK.md
│   ├── API_NOTES.md
│   ├── PIPELINE.md
│   └── CHANGELOG.md
│
├── logs/
│   ├── error/
│   ├── debug/
│   └── runs/
│
└── README.md