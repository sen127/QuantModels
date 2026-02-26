WhiteLotus: exactly how to use the WRDS downloads (and what updates daily)

What you already downloaded and where it fits
	1.	OptionMetrics IvyDB US (Option Prices)

	•	Used in: wl_01 and wl_06
	•	Purpose: real OI/volume/greeks history to build stable anomalies and your direction engine inputs

	2.	IvyDB US Securities Prices

	•	Used in: wl_02
	•	Purpose: underlying OHLCV, ATR, tradability, structure filters

	3.	TRACE BTDS Daily Trade Summary + TRACE Master

	•	Used in: wl_03
	•	Purpose: credit stress proxy to modulate risk regime (not to pick direction)

	4.	Compustat Short Interest (ends 2024)

	•	Used in: wl_08 backtest only, and optional static feature in wl_06
	•	Reality: It will be stale for live unless you find a newer source. Treat it as research/backtest feature.

	5.	Zero Coupon Yield Curve (if you download it)

	•	Used in: wl_03
	•	But better: use FRED going forward (because you need daily updates)

What must update daily for WhiteLotus
	•	Options chain today: from your live provider (Questrade or whatever you already use for WL). WRDS will not update daily for you once access ends.
	•	Underlying OHLCV: Yahoo is fine.
	•	Earnings dates: lightweight public endpoint. Hard filter in wl_02.
	•	Rates curve: FRED. Tiny.

How WRDS data stays useful after access ends
	•	WRDS = your history backbone (for percentiles, z-scores, stability).
	•	Live APIs = your daily incremental data.
	•	You do not need WRDS access daily if you have:
	•	last 1 year (already) of IvyDB option history
	•	daily options snapshot feed going forward
WhiteLotus plan
	•	wl_01: anomalies from live options feed + WRDS history percentiles
	•	wl_02: price filters from Yahoo/your OHLCV cache
	•	wl_03: regime = SPY/VIX/HYG/LQD (public) + optional TRACE stress overlay
	•	wl_04: vol structure from your OHLCV (rv5 vs rv20 etc)
	•	wl_06: scoring uses options features heavily, with regime multiplier
	•	wl_07: signals
	•	wl_08: backtest uses WRDS history (plus short interest if you want)

0. Mental model (important)

You are building two layers:
	1.	Structural layer (slow, historical, WRDS-heavy)
→ defines regime, pressure, asymmetry
	2.	Execution layer (fast, daily, API-driven)
→ defines timing, entries, exits

The rule (non negotiable)

We only add a feature or dataset if it passes all 3:
	1.	improves forward performance meaningfully (not noise)
	2.	low operational burden (data, compute, maintenance)
	3.	clear causal story (not curve fit)

If it fails, we drop it.

What we do now


White Lotus (options + credit)
	•	uses ONLY what you already downloaded + lightweight public endpoints
	•	goal: stable direction + high quality setups
	•	no extra vendors unless proven

“Quant-level” implementation plan for White Lotus (minimal, high edge)

Data used
	•	OptionMetrics IvyDB: option prices + greeks + OI + volume
	•	IvyDB Securities Prices: underlying OHLCV for the same universe
	•	TRACE BTDS Daily Trade Summary + Master file: credit stress proxy (issuer level)
	•	Compustat Short Interest (ends 2024): optional backtest feature only, NOT required for live
	•	Public (daily): earnings calendar + risk-free yields (FRED)

Pipeline
	1.	Normalize OptionMetrics schema to your internal columns (one-time)
	2.	Daily update (live):
	•	options: Questrade options chain snapshot OR your existing feed
	•	underlying OHLCV: Yahoo/Questrade (daily close is enough)
	•	yields: FRED (tiny)
	•	earnings next date: lightweight endpoint
	3.	Feature build (WL):
	•	NDF, GEX, PCR, walls, IV structure
	•	credit stress: TRACE aggregated (weekly is enough)
	4.	Scoring + signals as you already do

Key point about “not spoiling”
	•	We do NOT feed WL into Honeydew now.
	•	We do NOT merge models now.
	•	We first prove WL alone produces better hit-rate / R-multiple than baseline.

OptionMetrics
	•	wrds_ivydb_options.csv
	•	wrds_ivydb_security_prices.csv

TRACE
	•	wrds_trace_btds_daily.csv
	•	wrds_trace_master_corp.csv

Compustat
	•	wrds_short_interest_monthly.csv

data/
├── wrds/
│   ├── options/
│   │   ├── wrds_ivydb_options.csv
│   │   ├── wrds_ivydb_security_prices.csv
│   ├── credit/
│   │   ├── wrds_trace_btds_daily.csv
│   │   └── wrds_trace_master_corp.csv
│   └── equity/
│       └── wrds_short_interest_monthly.csv


You can block earnings trades with a free API.

You do NOT need the giant IBES dataset for this.
Too big, too complex, and you lose WRDS access anyway in 24 hours.

Instead:
	•	Use Yahoo or Polygon free endpoints
	•	Fetch next earnings date daily
	•	Block trades if today +/- 2 days is an earnings date

This solves the problem 100 percent without downloading IBES.

Example

You check:if |today - next_earnings_date| <= 2:
    skip trade