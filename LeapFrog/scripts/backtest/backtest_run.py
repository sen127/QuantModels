"""LeapFrog Backtest Driver & Evaluator
Runs isolated backtest pipeline and computes core metrics + statistical layer.
Optimized for large datasets.
"""

import argparse
import os
import json
import pandas as pd
import numpy as np
from datetime import datetime, timezone, timedelta
from pathlib import Path
from importlib import import_module
import sys
import math
from scipy import stats

# Add root to path
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from LeapFrog.lib import io_utils, logging_utils, event_id, ticker_resolver, event_classify, ohlcv, signal_rules, date_utils
from utilities.data_access.events_canonical import get_leapfrog_step00_events_db

# Cache for OHLCV
OHLCV_CACHE = {}

def get_ohlcv(ticker):
    if ticker in OHLCV_CACHE:
        return OHLCV_CACHE[ticker]
    try:
        df = ohlcv.load_ticker_history(ticker)
        if df is not None:
            df = df.sort_values("date")
            OHLCV_CACHE[ticker] = df
        return df
    except:
        OHLCV_CACHE[ticker] = None
        return None

def simulate_trade(ticker, entry_date, entry_level, stop_level, target1, time_stop=5):
    df = get_ohlcv(ticker)
    if df is None or df.empty:
        return None
    
    if entry_date not in df['date'].values:
        return None
        
    entry_idx = df.index[df['date'] == entry_date][0]
    risk = stop_level - entry_level
    if risk <= 0: return None

    subset = df.loc[entry_idx:].head(time_stop + 1)
    
    for i, row in subset.iterrows():
        # Check stop hit
        if row['high'] >= stop_level:
            return {"exit_price": stop_level, "exit_date": row['date'], "reason": "STOP", "r_multiple": -1.0}
        
        # Check target hit
        if row['low'] <= target1:
            return {"exit_price": target1, "exit_date": row['date'], "reason": "TARGET", "r_multiple": 1.0}
    
    # Time stop
    last_row = subset.iloc[-1]
    exit_price = last_row['close']
    r_mult = (entry_level - exit_price) / risk
    return {"exit_price": exit_price, "exit_date": last_row['date'], "reason": "TIME", "r_multiple": r_mult}

def run_evaluation(signals_df, log):
    if signals_df is None or signals_df.empty:
        return {}

    total_sigs = len(signals_df)
    results = []
    print(f"Evaluating {total_sigs} signals...")
    for i, sig in enumerate(signals_df.to_dict(orient='records')):
        if i % 250 == 0: print(f"  Progress: {i}/{total_sigs}")
        sim = simulate_trade(
            sig['ticker'], sig['entry_date'], sig['entry_level'], sig['stop_level'], sig['target1']
        )
        if sim:
            results.append({**sig, **sim})
            
    if not results:
        return {}
        
    res_df = pd.DataFrame(results).dropna(subset=['r_multiple'])
    total = len(res_df)
    if total == 0: return {}
    
    # Core Metrics
    hit_rate = len(res_df[res_df['reason'] == 'TARGET']) / total if total > 0 else 0
    avg_r = res_df['r_multiple'].mean()
    med_r = res_df['r_multiple'].median()
    
    win_avg = res_df[res_df['r_multiple'] > 0]['r_multiple'].mean()
    loss_avg = abs(res_df[res_df['r_multiple'] < 0]['r_multiple'].mean())
    wl_ratio = win_avg / loss_avg if loss_avg > 0 else 0
    
    res_df = res_df.sort_values('announce_date')
    res_df['cum_r'] = res_df['r_multiple'].cumsum()
    res_df['peak'] = res_df['cum_r'].cummax()
    res_df['drawdown'] = res_df['peak'] - res_df['cum_r']
    max_dd = res_df['drawdown'].max()
    
    # Significance
    t_stat, p_val = stats.ttest_1samp(res_df['r_multiple'], 0)
    
    # Bootstrap CI
    boot_means = []
    for _ in range(1000):
        boot_means.append(np.random.choice(res_df['r_multiple'], size=total, replace=True).mean())
    ci_low, ci_high = np.percentile(boot_means, [2.5, 97.5])
    
    # Liquidity buckets
    if 'adv_usd' in res_df.columns:
        res_df['liquidity_bucket'] = pd.qcut(res_df['adv_usd'], 5, labels=['Q1', 'Q2', 'Q3', 'Q4', 'Q5'], duplicates='drop')
        strat_liq = res_df.groupby('liquidity_bucket', observed=True)['r_multiple'].mean().to_dict()
    else:
        strat_liq = {}

    metrics = {
        "count": total, "hit_rate": round(hit_rate, 4), "avg_r": round(avg_r, 4), "median_r": round(med_r, 4),
        "wl_ratio": round(wl_ratio, 4), "max_dd": round(max_dd, 4), "p_value": round(p_val, 4),
        "ci_95": (round(ci_low, 4), round(ci_high, 4))
    }
    
    strat_type = res_df.groupby('event_type')['r_multiple'].mean().to_dict()
    strat_conf = res_df.groupby('confidence')['r_multiple'].mean().to_dict()
    
    return {
        "metrics": metrics, 
        "stratified_type": strat_type, 
        "stratified_conf": strat_conf, 
        "stratified_liq": strat_liq,
        "detailed_results": res_df
    }

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", type=str, default="2025-11-10")
    parser.add_argument("--end", type=str, default="2026-02-08")
    parser.add_argument("--run-name", type=str)
    args = parser.parse_args()

    run_id = args.run_name or f"backtest_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    log = logging_utils.get_logger(f"LeapFrog/data/backtests/runs/{run_id}.log")
    
    print(f"Starting Backtest: {run_id}")
    start_dt = datetime.strptime(args.start, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    end_dt = datetime.strptime(args.end, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    
    # BT00 - Ingest from canonical DB layer (no raw filesystem dependency).
    print("BT00: Ingesting from canonical events DB...")
    lookback_days = max(1, int((end_dt.date() - start_dt.date()).days) + 2)
    raw_df = get_leapfrog_step00_events_db(
        lookback_days=lookback_days,
        start_ts=start_dt,
        end_ts=end_dt,
    )
    raw_df['event_time'] = pd.to_datetime(raw_df['event_time_utc'], errors='coerce')
    raw_df = raw_df[(raw_df['event_time'] >= start_dt) & (raw_df['event_time'] <= end_dt)]
    
    # BT01 - Normalize
    print(f"BT01: Normalizing {len(raw_df)} events...")
    norm_mod = import_module("LeapFrog.scripts.01_event_normalize")
    df = raw_df.copy()
    for i, (idx, row) in enumerate(df.iterrows()):
        if i % 1000 == 0: print(f"  Progress: {i}/{len(df)}")
        ticker = norm_mod.normalize_ticker(str(row.get('ticker_raw', '')))
        df.at[idx, 'ticker'] = ticker
        if ticker:
            cik = ticker_resolver.resolve_cik_from_ticker(ticker)
            if cik: df.at[idx, 'cik'] = cik
    io_utils.write_backtest_artifacts(df, "step01", run_id)
    
    # BT03 - Classify
    print("BT03: Classifying...")
    table_rows = []
    for _, r in df.iterrows():
        if not r['ticker']: continue
        res = event_classify.classify_event(str(r.get('headline','')), str(r.get('body_text','')), "")
        ts = pd.to_datetime(r['event_time_utc'])
        announce_date = date_utils.nyse_trade_date(ts)
        table_rows.append({
            "event_id": r['event_id'], "ticker": r['ticker'], "announce_date": announce_date,
            "event_type": res['event_type'], "confidence": res['confidence'],
            "offering_usd": res['offering_usd'], "offering_price": res['terms']['offering_price']
        })
    table_df = pd.DataFrame(table_rows)
    io_utils.write_backtest_artifacts(table_df, "step03", run_id)
    
    # BT04 - Signals
    print(f"BT04: Generating signals for {len(table_df)} events...")
    signals = []
    for i, r in enumerate(table_df.to_dict(orient='records')):
        if i % 1000 == 0: print(f"  Progress: {i}/{len(table_df)}")
        if r['event_type'] not in ["FOLLOW_ON_UNDERWRITTEN", "REGISTERED_DIRECT", "PIPE_PRIVATE_PLACEMENT"]:
            continue
        try:
            df_t = get_ohlcv(r['ticker'])
            if df_t is None: continue
            day0 = ohlcv.get_row_on_or_before(df_t, r['announce_date'])
            if day0 is None: continue
            
            pos = df_t.index.get_loc(day0.name)
            if pos + 1 >= len(df_t): continue
            day1 = df_t.iloc[pos + 1]
            
            if not (5 <= float(day0['close']) <= 200): continue
            adv_usd = float(day0.get('adv_usd_20d', 0))
            if adv_usd < 1_000_000: continue
            
            atr = float(day0.get('atr_14', 0))
            entry_level = float(day1['low'])
            stop_level = max(float(day0['high']), float(day1['high'])) + 0.5 * atr
            risk = stop_level - entry_level
            if risk <= 0: continue
            
            signals.append({
                "ticker": r['ticker'], "event_id": r['event_id'], "announce_date": r['announce_date'],
                "entry_date": day1['date'], "entry_level": entry_level, "stop_level": stop_level,
                "target1": entry_level - risk, "event_type": r['event_type'], "confidence": r['confidence'],
                "adv_usd": adv_usd
            })
        except: continue
        
    signals_df = pd.DataFrame(signals)
    io_utils.write_backtest_artifacts(signals_df, "step04", run_id)
    
    # BT05 - Evaluate
    print("BT05: Evaluating...")
    eval_res = run_evaluation(signals_df, log)
    
    if eval_res:
        print("\n=== BACKTEST RESULTS ===")
        for k, v in eval_res['metrics'].items(): print(f"{k:10}: {v}")
        print("\nBy Event Type (Avg R):")
        for k, v in eval_res['stratified_type'].items(): print(f"  {k:25}: {v:.4f}")
        print("\nBy Liquidity Bucket (Avg R):")
        for k, v in eval_res['stratified_liq'].items(): print(f"  {k:5}: {v:.4f}")
        
        report_path = f"LeapFrog/data/backtests/reports/final_{run_id}.json"
        def _clean(v):
            if hasattr(v, 'item'): return v.item()
            if isinstance(v, dict): return {k: _clean(val) for k, val in v.items()}
            if isinstance(v, (list, tuple)): return [_clean(val) for val in v]
            return v
        with open(report_path, "w") as f:
            json.dump({
                "metrics": _clean(eval_res['metrics']), 
                "stratified_type": _clean(eval_res['stratified_type']), 
                "stratified_conf": _clean(eval_res['stratified_conf']),
                "stratified_liq": _clean(eval_res['stratified_liq'])
            }, f, indent=2)
        eval_res['detailed_results'].to_csv(f"LeapFrog/data/backtests/reports/detailed_{run_id}.csv")
        print(f"\nReports saved to {report_path} and CSV.")

if __name__ == "__main__":
    main()
