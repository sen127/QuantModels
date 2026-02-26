                    config/config.yaml
                           |
                           v
                 [00_init_environment]
                           |
                           v
                   [01_build_universe]
      inputs: data/raw/ohlcv_daily, data/raw/fundamentals (if available)
      output: data/processed/universe/universe.parquet
              data/outputs/universe.csv
                           |
                           v
                   [02_pull_daily_bars]  (Tiingo EOD)
      output: data/raw/ohlcv_daily/{ticker}.parquet   [oai_citation:3‡tiingo.com](https://www.tiingo.com/documentation/end-of-day?utm_source=chatgpt.com)
                           |
                           v
                 [03_pull_fundamentals]  (Tiingo Fundamentals)
      output: data/raw/fundamentals/{ticker}.parquet  [oai_citation:4‡tiingo.com](https://www.tiingo.com/documentation/fundamentals?utm_source=chatgpt.com)
                           |
                           +----------------------+
                           |                      |
                           v                      v
                [03b_pull_corp_actions]      [03c_pull_insiders]
                (splits, dividends)          (SEC Form 4 EDGAR)
      output: data/raw/macro/corp_actions/   output: data/raw/insider/{ticker}.json
              splits.parquet, div.parquet           (cluster buy features)
       [oai_citation:5‡tiingo.com](https://www.tiingo.com/documentation/corporate-actions/splits?utm_source=chatgpt.com)
                           |
                           v
                   [04_build_features]
      reads:
        raw daily bars + fundamentals + corp actions + insiders
      writes:
        data/processed/features/features_core.parquet
        data/processed/features/features_dilution.parquet
        data/processed/features/features_insider.parquet
        data/processed/breadth/breadth.parquet
        data/processed/liquidity/liquidity.parquet
        data/processed/correlations/corr_matrix.parquet
                           |
                           v
                 [05_woodpecker_select]
      reads: processed features + breadth + liquidity + earnings dates
      writes:
        data/outputs/signals_daily/woodpecker_watchlist.csv
        data/signals/woodpecker_watchlist.parquet
                           |
                           v
                 [06_pull_intraday] (Tiingo IEX 1m)
      reads: woodpecker_watchlist
      writes: data/raw/intraday_1m/{ticker}.parquet   [oai_citation:6‡tiingo.com](https://www.tiingo.com/blog/iex-cloud-alternatives/?utm_source=chatgpt.com)
                           |
                           v
                 [07_honeydew_score]
      reads: intraday_1m + breadth + vix
      writes:
        data/outputs/honeydew_intraday/YYYYMMDD_honeydew.csv
        data/signals/honeydew_scores.parquet
                           |
                           v
               [08_hybrid_controller]
      reads: woodpecker_watchlist + honeydew_scores + corr_matrix + earnings blocker
      writes:
        data/outputs/trade_plans/YYYYMMDD_tradeplan.csv
        data/signals/trade_plan.parquet
        data/trades/trade_plans/YYYYMMDD_plan.json
                           |
                           v
                    [09_backtest]
      reads: historical daily + corp actions + fundamentals + (optional intraday simulation)
      writes:
        data/backtests/runs/{ts}/trades.csv
        data/backtests/runs/{ts}/equity_curve.png
        data/backtests/reports/{ts}_report.html