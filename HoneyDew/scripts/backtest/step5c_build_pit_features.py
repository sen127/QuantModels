#!/usr/bin/env python3
"""
Step 5c: Build PIT (Point-In-Time) Feature Store
- Reads daily OHLCV from DuckDB warehouse accessors.
- Calculates rolling factors (Beta, Idio Vol, RVOL, Z-score, etc.).
 - Outputs per-ticker parquet feature files under the configured output root.
"""

import argparse
import os
import sys
from pathlib import Path
import numpy as np
import pandas as pd
from scipy import stats
from concurrent.futures import ProcessPoolExecutor, as_completed
import datetime as dt
import duckdb

# Ensure repo root is in path
ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from utilities.config import SERVING_DB_PATH
from utilities.data_access.fundamentals import get_latest_fundamentals
from utilities.data_access.ohlcv_daily import get_ohlcv_daily
from utilities.failure_registry import FailureRegistry

DEFAULT_OHLCV_ROOT = "db"
DEFAULT_OUT_ROOT = ROOT_DIR / "market_data" / "processed" / "pit_features"
MARKET_TICKER = "SPY"

def calculate_rolling_beta(ticker_rets, market_rets, window):
    """Calculate rolling beta and idiosyncratic vol."""
    if len(ticker_rets) < window:
        return np.full(len(ticker_rets), np.nan), np.full(len(ticker_rets), np.nan)
    
    betas = np.full(len(ticker_rets), np.nan)
    idio_vols = np.full(len(ticker_rets), np.nan)
    
    # We use a sliding window view for efficiency if possible, 
    # but for simplicity and robustness we'll use a loop or rolling apply.
    # Note: For many tickers/dates, this is the bottleneck.
    
    for i in range(window, len(ticker_rets) + 1):
        y = ticker_rets[i-window:i]
        x = market_rets[i-window:i]
        
        # Check for NaNs
        mask = ~np.isnan(x) & ~np.isnan(y)
        if mask.sum() < window * 0.8: # Require 80% data
            continue
            
        slope, intercept, r_value, p_value, std_err = stats.linregress(x[mask], y[mask])
        betas[i-1] = slope
        
        # Idiosyncratic vol (std of residuals)
        residuals = y[mask] - (slope * x[mask] + intercept)
        idio_vols[i-1] = np.std(residuals)
        
    return betas, idio_vols

def _safe_float(val):
    try:
        if val is None or str(val).lower() in ["none", "nan", ""]:
            return np.nan
        return float(val)
    except:
        return np.nan

def _fetch_ohlcv_frame(ticker: str, start_date: dt.date, end_date: dt.date) -> pd.DataFrame:
    raw = get_ohlcv_daily(
        [ticker],
        start_date=start_date,
        end_date=end_date,
        source_order_override=["db"],
    )
    if raw is None or raw.empty:
        return pd.DataFrame()
    df = raw.copy()
    df["ticker"] = df["ticker"].astype(str).str.upper().str.strip()
    df = df[df["ticker"].eq(str(ticker).upper().strip())]
    if df.empty:
        return pd.DataFrame()
    keep = ["date", "open", "high", "low", "close", "volume"]
    df = df[keep].copy()
    df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.tz_localize(None).dt.normalize()
    for c in ["open", "high", "low", "close", "volume"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna(subset=["date", "open", "high", "low", "close", "volume"])
    return df.sort_values("date").drop_duplicates(subset=["date"], keep="last").reset_index(drop=True)


def process_ticker(ticker, market_df, out_root, start_date, end_date, fundamentals_lookup):
    try:
        df = _fetch_ohlcv_frame(str(ticker), start_date=start_date, end_date=end_date)
        if df.empty:
            return ticker, "Missing OHLCV"

        # Schema Validation
        required_cols = {"date", "open", "high", "low", "close", "volume"}
        missing_cols = required_cols - set(df.columns)
        if missing_cols:
            return ticker, f"Schema Failure: Missing {missing_cols}"
        
        # Join with market data (ensure market_df["date"] is also naive)
        df = df.merge(market_df[["date", "mkt_log_ret"]], on="date", how="left")
        
        # Log returns
        df["log_ret"] = np.log(df["close"] / df["close"].shift(1))
        
        # 1. Rolling Beta and Idiosyncratic Vol
        for w in [60, 126, 252]:
            beta, idio = calculate_rolling_beta(df["log_ret"].values, df["mkt_log_ret"].values, w)
            df[f"beta_{w}d"] = beta
            if w == 60:
                df["idio_vol_60d"] = idio
                
        # 2. RVOL (vol_t / mean(vol_{t-20:t-1}))
        df["vol_avg_20d"] = df["volume"].shift(1).rolling(20).mean()
        df["rvol_20d"] = df["volume"] / df["vol_avg_20d"]
        
        # 3. Volume Z-score (Shifted mean/std to avoid lookahead on the current bar)
        df["vol_mean_prev_20d"] = df["volume"].shift(1).rolling(20).mean()
        df["vol_std_prev_20d"] = df["volume"].shift(1).rolling(20).std()
        df["vol_zscore_20d"] = (df["volume"] - df["vol_mean_prev_20d"]) / df["vol_std_prev_20d"]
        
        # 4. ATR / NATR regime
        # tr already exists in some scripts, but we'll recompute for safety
        df["prev_close"] = df["close"].shift(1)
        tr = np.maximum(df["high"] - df["low"], 
                        np.maximum(np.abs(df["high"] - df["prev_close"]), 
                                   np.abs(df["low"] - df["prev_close"])))
        df["atr_14"] = tr.rolling(14).mean()
        df["natr_14"] = df["atr_14"] / df["close"]
        
        # 5. Gap Stats
        df["gap_pct"] = (df["open"] / df["prev_close"]) - 1.0
        
        # 6. Trend Slope (20d)
        # We'll use a simplified slope: (close - close_n) / close_n / n
        df["slope_20d"] = (df["close"] / df["close"].shift(20) - 1.0) / 20.0
        
        # 7. Rolling Skew/Kurtosis
        df["skew_60d"] = df["log_ret"].rolling(60).skew()
        df["kurt_60d"] = df["log_ret"].rolling(60).kurt()
        
        # 8. Drawdown State
        df["max_20d"] = df["close"].rolling(20).max()
        df["drawdown_20d"] = (df["close"] / df["max_20d"]) - 1.0
        
        # 9. Market-relative return (5d)
        df["ret_5d"] = df["log_ret"].rolling(5).sum()
        df["mkt_ret_5d"] = df["mkt_log_ret"].rolling(5).sum()
        df["mkt_rel_ret_5d"] = df["ret_5d"] - df["mkt_ret_5d"]
        
        # 10. Lagged fundamentals (30-day reporting lag) from DB.
        for c in ["meta_short_pct_float", "meta_market_cap", "meta_float_shares"]:
            df[c] = np.nan

        f_row = fundamentals_lookup.get(str(ticker).upper(), {})
        knowledge_ts = pd.to_datetime(f_row.get("knowledge_ts"), errors="coerce")
        if pd.notna(knowledge_ts):
            fetch_date = knowledge_ts.tz_localize(None) if knowledge_ts.tzinfo is not None else knowledge_ts
            fetch_date = fetch_date.normalize()
        else:
            fetch_date = None

        df["meta_market_cap"] = _safe_float(f_row.get("market_cap"))
        df["meta_float_shares"] = _safe_float(f_row.get("float_shares"))
        df["meta_short_pct_float"] = np.nan
        if fetch_date is not None:
            mask_too_early = df["date"] < (fetch_date + pd.Timedelta(days=30))
            df.loc[mask_too_early, ["meta_short_pct_float", "meta_market_cap", "meta_float_shares"]] = np.nan

        # 11. PIT Metadata
        df["feature_date"] = df["date"]
        df["available_at"] = df["date"] + pd.Timedelta(hours=20)
        
        # Select output columns
        out_cols = [
            "date", "feature_date", "available_at",
            "beta_60d", "beta_126d", "beta_252d", "idio_vol_60d",
            "rvol_20d", "vol_zscore_20d", "natr_14", "gap_pct", "slope_20d",
            "skew_60d", "kurt_60d", "drawdown_20d", "mkt_rel_ret_5d"
        ]
        for c in ["meta_short_pct_float", "meta_market_cap", "meta_float_shares"]:
            if c in df.columns:
                out_cols.append(c)
        
        # Ensure directory exists
        out_path = out_root / f"{ticker.replace('.', '-')}.parquet"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        
        df[out_cols].to_parquet(out_path, index=False)
        return ticker, "OK"
        
    except Exception as e:
        return ticker, str(e)

def main():
    default_workers = max(1, int(os.getenv("QM_WORKERS", "4")))
    parser = argparse.ArgumentParser()
    parser.add_argument("--ohlcv-root", default=str(DEFAULT_OHLCV_ROOT), help="Deprecated legacy OHLCV root argument (ignored; DB is used).")
    parser.add_argument("--out-root", default=str(DEFAULT_OUT_ROOT))
    parser.add_argument("--workers", type=int, default=default_workers)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--ticker", help="Process single ticker")
    parser.add_argument("--force-retry", action="store_true", help="Ignore failure registry and retry all")
    args = parser.parse_args()
    _ = args.ohlcv_root
    out_root = Path(args.out_root)
    out_root.mkdir(parents=True, exist_ok=True)

    end_date = dt.date.today()
    start_date = end_date - dt.timedelta(days=365 * 7)

    # 1. Load Market Data
    market_df = _fetch_ohlcv_frame(MARKET_TICKER, start_date=start_date, end_date=end_date)
    if market_df.empty:
        print(f"ERROR: Market ticker {MARKET_TICKER} not found in DB accessor")
        return 1
    market_df = market_df.sort_values("date").reset_index(drop=True)
    market_df["mkt_log_ret"] = np.log(market_df["close"] / market_df["close"].shift(1))

    # 2. Identify Tickers
    if args.ticker:
        tickers = [str(args.ticker).upper().strip()]
    else:
        # Load from universe file if present; otherwise use DB-backed ticker universe.
        univ_path = ROOT_DIR / "market_data" / "processed" / "tickers" / "ticker_universe.txt"
        if univ_path.exists():
            tickers = [t.strip().upper() for t in univ_path.read_text().splitlines() if t.strip()]
        else:
            con = duckdb.connect(SERVING_DB_PATH, read_only=True)
            try:
                rows = con.execute(
                    """
                    SELECT DISTINCT UPPER(di.ticker) AS ticker
                    FROM md_ohlcv_daily_default o
                    JOIN dim_instrument di ON di.instrument_id = o.instrument_id
                    WHERE di.ticker IS NOT NULL AND UPPER(di.ticker) <> ?
                    ORDER BY 1
                    """,
                    [MARKET_TICKER],
                ).fetchdf()
            finally:
                con.close()
            tickers = rows["ticker"].dropna().astype(str).str.upper().tolist() if rows is not None and not rows.empty else []

    if args.limit > 0:
        tickers = tickers[:args.limit]

    print(f"Processing {len(tickers)} tickers...")

    success = 0
    fail = 0

    registry = FailureRegistry("pit_features")
    active_tickers = []
    for t in tickers:
        if registry.should_skip(t, force_retry=args.force_retry):
            fail += 1
            continue
        active_tickers.append(t)

    fundamentals_df = get_latest_fundamentals(active_tickers, asof_date=end_date)
    fundamentals_lookup = {}
    if fundamentals_df is not None and not fundamentals_df.empty:
        f = fundamentals_df.copy()
        f["ticker"] = f["ticker"].astype(str).str.upper().str.strip()
        fundamentals_lookup = {
            str(r["ticker"]): {
                "market_cap": r.get("market_cap"),
                "float_shares": r.get("float_shares"),
                "knowledge_ts": r.get("knowledge_ts"),
            }
            for _, r in f.iterrows()
        }

    print(f"Active tickers after registry filter: {len(active_tickers)}")

    with ProcessPoolExecutor(max_workers=args.workers) as executor:
        futures = {
            executor.submit(
                process_ticker,
                t,
                market_df,
                out_root,
                start_date,
                end_date,
                fundamentals_lookup,
            ): t
            for t in active_tickers
        }
        
        for fut in as_completed(futures):
            ticker, status = fut.result()
            if status == "OK":
                success += 1
                registry.mark_success(ticker)
            else:
                fail += 1
                print(f"FAIL {ticker}: {status}")
                # Record failure
                is_perm = "Schema Failure" in status
                registry.record_failure(ticker, "PIT_PROCESS_ERROR", status, is_permanent=is_perm)
    
    registry.save()
    print(f"Done. Success: {success}, Fail: {fail}")
    return 0

if __name__ == "__main__":
    main()
