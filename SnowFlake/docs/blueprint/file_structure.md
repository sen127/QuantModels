
scripts/
- 01_ingest_all.py         # pulls OHLCV + events into data/raw
- 02_clean_build.py        # cleans, aligns, builds processed datasets
- 03_feature_store.py      # computes all features into data/processed/features
- 04_score_signals.py      # applies gates + scoring, writes data/signals
- 05_backtest.py           # runs backtest, writes data/backtests + results
- 06_report.py             # generates reports into data/reports
- 07_papertrade.py         # runs daily loop using latest signals
- 08_live_stub.py          # placeholder if you connect broker later
- run_all.ps1 / run_all.sh # optional: runs 01→06 in order

modules/
- io_utils.py              # read/write helpers, caching
- date_utils.py            # trading day alignment
- math_utils.py            # returns, vol, skew, zscores
- plotting_utils.py        # report plots

Script Details:

1. 01_ingest_all.py
	- downloads/loads OHLCV
	- loads catalyst calendar
	- stores raw files

2. 02_clean_build.py
	- aligns events to trading days
	- removes duplicates, fixes missing dates
	- builds one clean panel dataset

3. 03_feature_store.py
	- computes drift, vol expansion, skew, positioning proxies, time-to-event
	- outputs a single features table per ticker-date

4. 04_score_signals.py
	- applies hard gates
	- computes S score
	- writes final trade candidates with entry/exit dates

5. 05_backtest.py
	- simulates entry/exit rules
	- outputs trade log + equity curve + metrics

6. 06_report.py
	- creates PDFs/HTML summaries of:
	- hit rate, expectancy, max DD
	- score bucket performance
	- window performance (t-20→t-3 etc.)


data/processed/ledgers/

A) run_registry.parquet  (one row per full pipeline run)

Columns:
	•	run_id (string, unique)
	•	timestamp_utc
	•	git_commit (optional)
	•	config_hash
	•	universe_size
	•	date_start, date_end
	•	status (success/fail)
	•	notes

B) step_metrics.parquet  (one row per step per run)

Columns:
	•	run_id
	•	step_name (ingest, clean, features, score, backtest, report)
	•	timestamp_utc
	•	input_rows
	•	output_rows
	•	null_rate_pct
	•	duplicates_count
	•	runtime_sec
	•	warnings_count
	•	status

C) data_quality.parquet  (detailed, optional but valuable)

Columns:
	•	run_id
	•	dataset_name (ohlcv, events, panel, features)
	•	field_name
	•	missing_pct
	•	outlier_pct
	•	min, max
	•	checks_passed (bool)

D) backtest_summary.parquet  (one row per run)

Columns:
	•	run_id
	•	trades_n
	•	win_rate
	•	avg_win, avg_loss
	•	expectancy
	•	max_drawdown
	•	sharpe_like (optional)
	•	avg_hold_days
	•	exposure_pct
	•	profit_factor
	•	return_total

E) score_bucket_perf.parquet  (many rows per run)

Columns:
	•	run_id
	•	score_bucket (70–75, 75–80, 80–85, etc.)
	•	trades_n
	•	expectancy
	•	win_rate
	•	avg_return
	•	max_dd_bucket

This tells you if the scoring function is actually monotonic.

⸻

4. CSV outputs you will actually read

Put these in:
	•	data/signals/
	•	data/results/
	•	data/reports/tables/

Signals CSV (daily)

signals_YYYYMMDD.csv
	•	ticker, asof_date, T0_date
	•	entry_date, exit_date
	•	S, D, V, K, P, T
	•	pass_gates (true/false)
	•	risk_pct, position_usd
	•	flags

Trades CSV (per run)

trades_<run_id>.csv
	•	ticker, entry_dt, exit_dt
	•	entry_px, exit_px
	•	pnl_pct, pnl_usd
	•	reason_exit
	•	max_adverse_excursion, max_favorable_excursion

Summary CSV (per run)

summary_<run_id>.csv
	•	the key metrics only (same as backtest_summary.parquet)

⸻

5. How to append to parquet safely (so it never corrupts)

Rules:
	•	Never overwrite ledgers
	•	Append by writing a new small parquet file each run:
	•	data/processed/ledgers/_parts/step_metrics/run_id=XXXX.parquet
	•	Then optionally maintain a “compiled” parquet:
	•	step_metrics.parquet rebuilt occasionally from parts

This avoids parquet append edge cases and keeps it robust.

If you want it even simpler: we can just keep the _parts/ folder and read it as a dataset.

⸻

6. One more important thing: config snapshotting

Every run should save:
	•	data/processed/runs/<run_id>/config_snapshot.yaml
	•	data/processed/runs/<run_id>/manifest.json (file paths + row counts + hashes)

This is how you reproduce a good run later.