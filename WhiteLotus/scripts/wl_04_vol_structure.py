#!/usr/bin/env python3
"""
WhiteLotus - wl_04_vol_structure.py

Step 4: Volatility Structure (Realized Vol)
"The Seismograph"

Goal
Compute realized-volatility regime features from OHLCV history to detect:
- Compression ("squeeze" setups)
- Expansion ("breakout"/"moving now")
- Tail risk (gap/1-day shock)

Inputs
- data/processed/features/tradable_YYYY-MM-DD.csv (output of wl_02)

Outputs
- data/processed/features/vol_features_YYYY-MM-DD.parquet
- data/processed/features/tradable_plus_vol_YYYY-MM-DD.csv (tradable merged with vol features)

Notes
- Free-data friendly: realized vol only (no IV surface required)
- Uses yfinance and supports caching to reduce repeated downloads
"""

import argparse
import sys
import datetime as dt
import json
import time
from pathlib import Path
import warnings
import numpy as np

try:
    import pandas as pd
    import yfinance as yf
except ImportError:
    print("ERROR: libraries missing. Run: pip install pandas yfinance numpy pyarrow", file=sys.stderr)
    raise

warnings.simplefilter(action='ignore', category=FutureWarning)

# -----------------------------------------------------------------------------
# Configuration
# -----------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
INPUT_DIR = DATA_DIR / "processed" / "features"
OUTPUT_DIR = DATA_DIR / "processed" / "features"
CACHE_DIR = ROOT.parent / "market_data" / "raw" / "ohlcv_daily" / "yfinance" / "by_ticker"

# -----------------------------------------------------------------------------
# Volatility Logic
# -----------------------------------------------------------------------------

def compute_vol_metrics(df: pd.DataFrame) -> pd.Series:
    """Compute realized-volatility structure for a single ticker.

    Requirements: df has a 'Close' column, sorted by date ascending.
    Returns a Series with numeric fields or an empty Series if insufficient data.
    """
    if df is None or df.empty or "Close" not in df.columns:
        return pd.Series(dtype="float64")

    df2 = df[["Close"]].copy()
    df2 = df2.dropna(subset=["Close"])
    if len(df2) < 60:
        return pd.Series(dtype="float64")

    # Log returns
    close = df2["Close"].astype("float64")
    log_ret = np.log(close / close.shift(1))

    # Realized vol (annualized)
    rv5 = log_ret.rolling(5).std() * np.sqrt(252)
    rv20 = log_ret.rolling(20).std() * np.sqrt(252)
    rv60 = log_ret.rolling(60).std() * np.sqrt(252)

    curr_rv5 = float(rv5.iloc[-1]) if np.isfinite(rv5.iloc[-1]) else np.nan
    curr_rv20 = float(rv20.iloc[-1]) if np.isfinite(rv20.iloc[-1]) else np.nan
    curr_rv60 = float(rv60.iloc[-1]) if np.isfinite(rv60.iloc[-1]) else np.nan

    if not np.isfinite(curr_rv20) or curr_rv20 <= 0:
        return pd.Series(dtype="float64")

    # Expansion ratio: fast vol vs slow vol
    rv_expansion_ratio = float(curr_rv5 / curr_rv20) if (np.isfinite(curr_rv5) and curr_rv20 > 1e-12) else np.nan

    # Percentile of today's RV20 within a recent lookback window.
    # Use rank-based percentile to handle ties and avoid pathological 0/100 from strict comparisons.
    recent_rv20_all = rv20.dropna()
    lookback = int(min(252, len(recent_rv20_all)))
    recent_rv20 = recent_rv20_all.tail(lookback) if lookback > 0 else pd.Series(dtype="float64")

    if recent_rv20.empty or not np.isfinite(curr_rv20):
        rv_percentile = np.nan
        rv20_low_126 = np.nan
        rv20_high_126 = np.nan
    else:
        # pct=True gives 0..1; multiply to 0..100
        rv_percentile = float(recent_rv20.rank(pct=True).iloc[-1] * 100.0)
        rv20_low_126 = float(recent_rv20.min()) if np.isfinite(recent_rv20.min()) else np.nan
        rv20_high_126 = float(recent_rv20.max()) if np.isfinite(recent_rv20.max()) else np.nan

    # Gap / tail risk: worst 1-day return (simple) over last 20 days
    simple_ret = close.pct_change()
    worst_1d_ret_20 = float(simple_ret.tail(20).min()) if len(simple_ret) >= 20 else float(simple_ret.min())

    # Vol-of-vol: variability of RV5 over last 20 days
    vov = rv5.rolling(20).std().iloc[-1]
    vol_of_vol = float(vov) if np.isfinite(vov) else np.nan

    return pd.Series({
        "rv5": curr_rv5,
        "rv20": curr_rv20,
        "rv60": curr_rv60,
        "rv_expansion": rv_expansion_ratio,
        "rv_percentile": rv_percentile,
        "rv20_low_126": rv20_low_126,
        "rv20_high_126": rv20_high_126,
        "gap_risk_20d": worst_1d_ret_20,
        "vol_of_vol": vol_of_vol,
    })

def _as_date_str(date_arg: str) -> str:
    if date_arg == "today":
        return dt.date.today().isoformat()
    return date_arg


def _load_cached_history(cache_dir: Path, ticker: str, period: str) -> pd.DataFrame | None:
    """Load cached OHLCV parquet for a ticker if present."""
    try:
        f = cache_dir / f"{ticker}__{period}.parquet"
        if f.exists():
            return pd.read_parquet(f)
    except Exception:
        return None
    return None


def _save_cached_history(cache_dir: Path, ticker: str, period: str, df: pd.DataFrame) -> None:
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        f = cache_dir / f"{ticker}__{period}.parquet"
        df.to_parquet(f, index=True)
    except Exception:
        return


def _download_history_yf(tickers: list[str], period: str, threads: bool = True) -> pd.DataFrame:
    """Download OHLCV history via yfinance. Returns the raw yfinance dataframe."""
    return yf.download(
        tickers,
        period=period,
        group_by="ticker",
        progress=True,
        auto_adjust=True,
        threads=threads,
    )

def _extract_from_bulk(data: pd.DataFrame, ticker: str, n_tickers: int) -> pd.DataFrame | None:
    """Extract one ticker's OHLCV frame from yfinance bulk download output."""
    if data is None:
        return None

    # Single-ticker case: yfinance often returns a normal OHLCV dataframe.
    if n_tickers == 1:
        return data if isinstance(data, pd.DataFrame) else None

    # Multi-ticker case: yfinance returns columns as a MultiIndex with level 0 = ticker.
    cols = getattr(data, "columns", None)
    if cols is None:
        return None

    try:
        if hasattr(cols, "levels") and len(cols.levels) >= 1:
            if ticker in cols.levels[0]:
                return data[ticker]
    except Exception:
        pass

    # Fallback: try xs by level 0
    try:
        if hasattr(cols, "names"):
            return data.xs(ticker, axis=1, level=0, drop_level=True)
    except Exception:
        return None

    return None


def _download_history_one(ticker: str, period: str, threads: bool = True) -> pd.DataFrame | None:
    """Reliable single-ticker fallback using yf.Ticker().history."""
    try:
        h = yf.Ticker(ticker).history(period=period, auto_adjust=True)
        if isinstance(h, pd.DataFrame) and (not h.empty):
            return h
    except Exception:
        return None
    return None

# -----------------------------------------------------------------------------
# Main Execution
# -----------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="WhiteLotus Step 4: Vol Structure (Realized Vol)")
    parser.add_argument("--date", default="today", help="YYYY-MM-DD or 'today'")
    parser.add_argument("--period", default="1y", help="yfinance period (default: 1y)")
    parser.add_argument("--cache-dir", default=str(CACHE_DIR), help="Cache directory for per-ticker OHLCV (parquet)")
    parser.add_argument("--use-cache", action="store_true", help="Use cached OHLCV when available")
    parser.add_argument("--save-cache", action="store_true", help="Save downloaded OHLCV to cache")
    parser.add_argument("--squeeze-pct", type=float, default=10.0, help="RV20 percentile below which we flag a squeeze")
    parser.add_argument("--explosion-ratio", type=float, default=1.2, help="RV5/RV20 above which we flag expansion")
    parser.add_argument("--min-history", type=int, default=60, help="Minimum rows of OHLCV required")
    parser.add_argument("--threads", action="store_true", help="Enable threaded download in yfinance")
    args = parser.parse_args()

    date_str = _as_date_str(args.date)
    
    # Input: We typically run this on the 'Tradable' list (Output of Step 2)
    # because we don't want to waste compute on rejected tickers.
    input_file = INPUT_DIR / f"tradable_{date_str}.csv"
    
    if not input_file.exists():
        print(f"[wl_04] Tradable file not found: {input_file}", file=sys.stderr)
        print(f"[wl_04] HINT: Run wl_02 first.", file=sys.stderr)
        return 1
        
    print(f"[wl_04] Loading tradable candidates: {input_file.name}")
    df_in = pd.read_csv(input_file)
    tickers = [str(t).strip().upper() for t in df_in["ticker"].tolist() if str(t).strip()]
    tickers = sorted(list(dict.fromkeys(tickers)))
    
    if not tickers:
        print("[wl_04] No tradable tickers found.", file=sys.stderr)
        return 0

    cache_dir = Path(args.cache_dir)

    # Bulk download where possible, but allow cache for repeatability.
    print(f"[wl_04] Fetching history for {len(tickers)} tickers (period={args.period})...")

    data = None
    if not args.use_cache:
        try:
            data = _download_history_yf(tickers, period=args.period, threads=bool(args.threads))
        except Exception as e:
            print(f"[wl_04] Download error: {e}", file=sys.stderr)
            return 1

    results = []
    failed = []
    
    print("[wl_04] Computing Volatility Structure...")
    processed_count = 0
    
    for t in tickers:
        try:
            df_t = None
            proxy_used = ""

            if args.use_cache:
                df_t = _load_cached_history(cache_dir, t, args.period)

            if df_t is None:
                # First try bulk extract (fast)
                df_t = _extract_from_bulk(data, t, len(tickers))

            if df_t is None or (isinstance(df_t, pd.DataFrame) and df_t.empty):
                # Reliable single-ticker fallback
                df_t = _download_history_one(t, args.period, threads=bool(args.threads))

            # Last resort: proxy for known problematic share-class tickers
            if (df_t is None or df_t.empty) and t == "GOOGL":
                df_t = _download_history_one("GOOG", args.period, threads=bool(args.threads))
                if df_t is not None and not df_t.empty:
                    proxy_used = "GOOG"

            if df_t is None or df_t.empty:
                failed.append(t)
                continue

            # Normalize to DataFrame
            if isinstance(df_t, pd.Series):
                df_t = df_t.to_frame()

            if "Close" not in df_t.columns:
                failed.append(t)
                continue

            df_t = df_t.dropna(subset=["Close"])
            if len(df_t) < int(args.min_history):
                continue

            if args.save_cache:
                _save_cached_history(cache_dir, t, args.period, df_t)

            vol_stats = compute_vol_metrics(df_t)
            if vol_stats.empty:
                continue

            row = {k: (float(v) if (v is not None and np.isfinite(v)) else np.nan) for k, v in vol_stats.to_dict().items()}
            row["ticker"] = t
            row["vol_proxy_ticker"] = proxy_used

            # Regime flags
            rp = row.get("rv_percentile", np.nan)
            rr = row.get("rv_expansion", np.nan)
            row["is_squeeze"] = 1 if (np.isfinite(rp) and rp < float(args.squeeze_pct)) else 0
            row["is_exploding"] = 1 if (np.isfinite(rr) and rr > float(args.explosion_ratio)) else 0

            results.append(row)

            processed_count += 1
            if processed_count % 25 == 0:
                print(f"       Analyzed {processed_count}/{len(tickers)}...", end="\r")

        except Exception:
            continue

    df_vol = pd.DataFrame(results)
    out_file = OUTPUT_DIR / f"vol_features_{date_str}.parquet"
    merged_out = OUTPUT_DIR / f"tradable_plus_vol_{date_str}.csv"

    if not df_vol.empty:
        df_vol.to_parquet(out_file, index=False)
        print(f"\n[wl_04] Success. Computed features for {len(df_vol)} tickers.")
        print(f"        Saved to: {out_file}")

        # Merge back into tradable for wl_06 convenience
        try:
            df_merge = df_in.merge(df_vol, on="ticker", how="left")
            df_merge.to_csv(merged_out, index=False)
            print(f"        Saved merged: {merged_out}")
        except Exception:
            pass

        if failed:
            print(f"\n[wl_04] Note: {len(failed)} tickers had no usable OHLCV and were skipped (e.g., {failed[:5]}).")
        
        # Show top squeezes
        squeezes = df_vol[df_vol["is_squeeze"] == 1]
        if not squeezes.empty:
            print("\n--- TOP VOLATILITY SQUEEZES (Compression) ---")
            view = squeezes[["ticker", "rv5", "rv20", "rv_expansion", "rv_percentile", "gap_risk_20d"]].copy()
            view["rv5"] = (view["rv5"] * 100.0).round(2)
            view["rv20"] = (view["rv20"] * 100.0).round(2)
            view["rv_expansion"] = view["rv_expansion"].round(3)
            view["gap_risk_20d"] = (view["gap_risk_20d"] * 100.0).round(2)
            print(view.sort_values(["rv_percentile", "rv_expansion"]).head(5).to_string(index=False))
            
        # Show top explosions
        booms = df_vol[df_vol["is_exploding"] == 1]
        if not booms.empty:
            print("\n--- TOP VOLATILITY EXPANSIONS (Moving Now) ---")
            view = booms[["ticker", "rv5", "rv20", "rv_expansion", "rv_percentile", "gap_risk_20d"]].copy()
            view["rv5"] = (view["rv5"] * 100.0).round(2)
            view["rv20"] = (view["rv20"] * 100.0).round(2)
            view["rv_expansion"] = view["rv_expansion"].round(3)
            view["gap_risk_20d"] = (view["gap_risk_20d"] * 100.0).round(2)
            print(view.sort_values("rv_expansion", ascending=False).head(5).to_string(index=False))

    else:
        print("[wl_04] No vol features computed.")

    return 0

if __name__ == "__main__":
    sys.exit(main())
