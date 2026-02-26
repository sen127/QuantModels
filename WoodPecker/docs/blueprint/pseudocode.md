====================================================
UNIFIED PSEUDOCODE BLUEPRINT
(For your final WoodPecker + HoneyDew system)

Everything is modular. Every module feeds the next.
You can translate this directly into Python files.

====================================================
0. GLOBAL STRUCTURE

main.py
load config
run universe builder
run daily bars puller
run fundamentals puller
run feature builder
run woodpecker selector
run intraday puller
run honeydew engine
run hybrid controller
run logger and exporter

====================================================
	1.	SCRIPT: 01_build_universe.py
====================================================

function build_universe():
load raw daily ohlcv
load fundamentals

for each ticker:
	if price < min_price: continue
	if avg_dollar_volume < min_dollar_volume: continue
	if market_cap < min_market_cap: continue
	if is_OTC or is_ADR: continue

write universe.parquet
write universe.csv

return

====================================================
2. SCRIPT: 02_pull_daily_bars.py

function pull_daily_bars():
for each ticker in universe:
data = api.get_daily_ohlcv(ticker)
save to data/raw/ohlcv/{ticker}.parquet

return

====================================================
3. SCRIPT: 03_pull_fundamentals.py

function pull_fundamentals():
for each ticker in universe:
f = api.get_fundamentals(ticker)
ins = api.get_insider_trades(ticker)
save f → data/raw/fundamentals/{ticker}.parquet
save ins → data/raw/insider/{ticker}.parquet

return

====================================================
4. SCRIPT: 04_build_features.py

function compute_features():
for each ticker:
load daily bars
load fundamentals
load insider data

	# VCP
	atr_pct = ATR(5) / close
	contraction = std(10d volume) / std(60d volume)
	base_range = (20d_high - 20d_low) / close
	volume_dryup = avg(10d_vol) / avg(50d_vol)

	# PEAD
	eps_surprise_pct = (eps_actual - eps_est) / eps_est
	rvol_earn = vol_on_earn_day / avg_vol_50
	gap_pct = (open_after_earn - close_before) / close_before

	# Trend
	sma20, sma50, sma150, sma200 = compute_SMAs()
	roc65 = ROC(65)
	monthly_trend = monthly_close > monthly_10_MA
	sma200_slope = derivative(sma200)

	# RS
	rs_rank = percentile_rank(last_12_month_returns)

	# Dilution
	runway = cash / burn_rate
	offerings = check_recent_offerings()
	yoy_dilution = shares_outstanding_today - shares_last_year

	# Insider
	cluster = count_recent_buys(<= max_days)
	ceo_flag = is_ceo_buyer
	size_salary = buy_size / salary
	size_float = buy_size / float_shares
	recentness = weight_recent_days()

	write to features.parquet

# Breadth
breadth = compute_breadth_indicators()
write breadth.parquet

# Liquidity
liq = compute_liquidity_metrics()
write liquidity.parquet

# Correlations
corr_matrix = rolling_corr_45d()
write corr_matrix.parquet

return

====================================================
5. SCRIPT: 05_woodpecker_select.py

function woodpecker_select():
load features
load breadth
load liquidity
load config

for each ticker:

	# Hard risk shields
	if breadth.below_40: continue
	if liquidity_fail: continue
	if days_to_earnings <= blocker: continue
	if dilution.runway < 6: apply heavy penalty

	# Score engines
	score_pead = score_PEAD()
	score_trend = score_Trend()
	score_vcp = score_VCP()
	score_ins = score_Insider()
	score_dil = score_Dilution()

	woodpecker_score = score_pead + score_trend + score_vcp + score_ins - score_dil_penalty

	if woodpecker_score >= 70:
		keep ticker

write woodpecker_watchlist.parquet
write human readable csv

return

====================================================
6. SCRIPT: 06_pull_intraday.py

function pull_intraday():
for each ticker in woodpecker_watchlist:
data = api.get_intraday_1m(ticker)
save → data/raw/intraday/{ticker}.parquet

return

====================================================
7. SCRIPT: 07_honeydew_score.py

function honeydew_score():
load intraday bars
load breadth
load VIX

if breadth < 40: disable signals
if VIX > threshold: disable signals

for each ticker:
	# timing features
	vwap_reclaim = price crosses above intraday VWAP
	volume_burst = vol_last_3m > 2 * avg_30m_vol
	spread_compress = spread_1m < avg_spread * 0.7
	micro_pullback = check_small_retrace()
	ema_stack = ema20 > ema50
	retest = breakout_retest_detected()

	score = weighted_sum(vwap_reclaim, volume_burst, pullback, ema_stack, retest)

	assign Tiers:
		A: score >= 85
		B: 70–84
		C: 55–69

save honeydew_scores.parquet
save csv

return

====================================================
8. SCRIPT: 08_hybrid_controller.py

function hybrid_controller():
load woodpecker list
load honeydew scores
load correlation matrix
load earnings dates

for each ticker in woodpecker_list:

	if days_to_earnings <= 3:
		continue

	if correlation_with_existing_positions > max_corr and cluster full:
		continue

	if honeydew tier in [A, B]:
		entry = intraday_price
		stop = min(7 percent, 2.5 * ATR14)
		size = account_equity * risk_per_trade / stop
		record entry

	else if 7 days passed and daily breakout triggered:
		entry = daily_breakout_price
		stop same logic
		size same logic
		record entry

write trade_plan.csv
write plan.parquet

return

====================================================
9. SCRIPT: 09_backtest.py

function backtest():
load all data

for each day in history:
	run woodpecker selector logic
	run honeydew timing (simulate intraday)
	apply breadth, liquidity, dilution, earnings filters
	apply correlation rules
	enter positions when conditions met
	exit positions by:
		stop
		trailing high
		take-profit rule (optional)
		breakdown below previous swing low

compute:
	CAGR
	max drawdown
	profit factor
	hit rate
	sharpe
	exposure
	worst month
	best month

save:
	equity_curve.png
	trades.csv
	report.html

return

====================================================