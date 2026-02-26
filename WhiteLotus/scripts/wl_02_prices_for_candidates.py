#!/usr/bin/env python3
"""
WhiteLotus - wl_02_prices_for_candidates.py

Step 2: Price & Tradability Filter
"The Gatekeeper"

Goal:
Enrich the 'Features' list (from wl_01) with Price, Volatility, and Event data.
Apply "Hard Gates" to reject untradable names.

Inputs:
- data/processed/features/features_YYYY-MM-DD.parquet

Outputs:
- data/processed/features/tradable_YYYY-MM-DD.csv
- data/processed/features/rejected_YYYY-MM-DD.csv

Free API Used:
- yfinance (Yahoo Finance) for OHLCV and Earnings Dates.

HINT: Did you run wl_01_options_features.py?
"""

import argparse
import sys
import datetime as dt
from pathlib import Path
import time
import warnings
import re

try:
    import pandas as pd
    import numpy as np
    import yfinance as yf
except ImportError:
    print("ERROR: libraries missing. Run: pip install pandas yfinance numpy pyarrow", file=sys.stderr)
    raise

# Suppress pandas FutureWarnings from yfinance
warnings.simplefilter(action='ignore', category=FutureWarning)

# -----------------------------------------------------------------------------
# Configuration
# -----------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
INPUT_DIR = DATA_DIR / "processed" / "features"
OUTPUT_DIR = DATA_DIR / "processed" / "features"

# HARD GATES (Defaults, override via CLI)
DEFAULT_MIN_DOLLAR_VOLUME = 5_000_000   # $5M/day minimum liquidity
DEFAULT_EARNINGS_BUFFER_DAYS = 5        # Reject if earnings is within X calendar days
DEFAULT_MIN_PRICE = 5.0                 # No penny stocks
DEFAULT_PRICE_PERIOD = "1y"             # price history window for indicators
DEFAULT_ATR_PERIOD = 14
DEFAULT_RSI_PERIOD = 14
DEFAULT_ADV_DAYS = 20                   # average daily volume lookback

DEFAULT_MIN_ATR_PCT = 0.012           # 1.2% ATR/price minimum (volatility gate)

# -----------------------------------------------------------------------------
# ETF/Index/Non-equity Heuristics
# -----------------------------------------------------------------------------

# Known ETF/ETN/index proxies where Yahoo earnings/fundamentals often 404.
# We treat these as non-equities for the earnings gate.
ETF_ALLOWLIST = {
    # broad
    "SPY","QQQ","IWM","DIA","RSP","EEM","EFA","EWZ","EWY","ARKK",
    # rates/credit
    "TLT","IEF","HYG","LQD","SHY","TIP",
    # commodities
    "GLD","SLV","GDX","USO",
    # sectors
    "XLB","XLE","XLF","XLI","XLK","XLU","XBI","SMH","IGV","KRE",
    # leveraged/vol
    "SOXL","SQQQ","TQQQ","TMF","UVXY",
}

def is_non_equity_like(t: str) -> bool:
    """Heuristic non-equity detector to avoid Yahoo earnings 404 spam."""
    tt = str(t).upper().strip()
    if tt in ETF_ALLOWLIST:
        return True
    # Indices, futures, crypto style tickers on Yahoo
    if tt.startswith("^"):
        return True
    if tt.endswith("=F") or tt.endswith("=X") or tt.endswith("-USD"):
        return True
    return False

# -----------------------------------------------------------------------------
# Helpers
# -----------------------------------------------------------------------------

def calculate_atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Computes Average True Range (ATR) manually to avoid 'pandas_ta' dependency."""
    high = df['High']
    low = df['Low']
    close = df['Close']
    prev_close = close.shift(1)

    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()

    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    # Wilder's Smoothing
    atr = tr.ewm(alpha=1/period, adjust=False).mean()
    return atr

def calculate_rsi(series: pd.Series, period: int = 14) -> pd.Series:
    """Computes RSI manually."""
    delta = series.diff()
    gain = (delta.where(delta > 0, 0)).ewm(alpha=1/period, adjust=False).mean()
    loss = (-delta.where(delta < 0, 0)).ewm(alpha=1/period, adjust=False).mean()
    rs = gain / loss
    return 100 - (100 / (1 + rs))

def get_earnings_date_safe(ticker_obj) -> str:
    """Safely fetch the next earnings date from yfinance.

    Returns 'YYYY-MM-DD' or 'N/A'.
    """
    try:
        now = pd.Timestamp.now(tz=None)

        # Method A: calendar (varies a lot)
        cal = getattr(ticker_obj, "calendar", None)
        if cal is not None and hasattr(cal, "empty") and (not cal.empty):
            if "Earnings Date" in cal.columns:
                v = cal["Earnings Date"].dropna().values
                if len(v) > 0:
                    dts = pd.to_datetime(v, errors="coerce")
                    dts = dts[dts.notna()]
                    dts = dts[dts >= now]
                    if len(dts) > 0:
                        return str(pd.Timestamp(dts[0]).date())

        # Method B: earnings_dates (df indexed by date)
        ed = getattr(ticker_obj, "earnings_dates", None)
        if ed is not None and hasattr(ed, "empty") and (not ed.empty):
            idx = pd.to_datetime(ed.index, errors="coerce")
            idx = idx[idx.notna()]
            future = idx[idx >= now]
            if len(future) > 0:
                return str(pd.Timestamp(future[0]).date())

    except KeyboardInterrupt:
        raise
    except Exception:
        return "N/A"

    return "N/A"

def yahoo_symbol(t: str) -> str:
    """Map common symbols to Yahoo Finance format."""
    t = str(t).upper().strip()

    # Questrade sometimes uses '.' for class shares; Yahoo uses '-'
    if re.search(r"\.[A-Z]$", t):
        t = t.replace(".", "-")

    # Common special cases that still appear with dots
    t = t.replace("BRK.B", "BRK-B").replace("BRK.A", "BRK-A")

    return t

def parse_date_from_filename(fname: str) -> dt.date or None:
    """Parse date from filename pattern features_YYYY-MM-DD.parquet or .csv"""
    # Regex to extract date
    m = re.search(r'features_(\d{4}-\d{2}-\d{2})\.(parquet|csv)$', fname)
    if m:
        try:
            return dt.datetime.strptime(m.group(1), "%Y-%m-%d").date()
        except Exception:
            return None
    return None

# -----------------------------------------------------------------------------
# Main Logic
# -----------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="WhiteLotus Step 2: Price & Tradability")
    parser.add_argument("--date", default="today", help="YYYY-MM-DD or 'today'")
    parser.add_argument("--use-latest", action="store_true", help="If set and the features file for --date is missing, use the most recent features_*.parquet or features_*.csv in the input directory")

    # gates
    parser.add_argument("--min-dollar-volume", type=float, default=DEFAULT_MIN_DOLLAR_VOLUME, help="Minimum avg dollar volume (ADV$) over --adv-days")
    parser.add_argument("--min-price", type=float, default=DEFAULT_MIN_PRICE, help="Minimum underlying price")
    parser.add_argument("--min-atr-pct", type=float, default=DEFAULT_MIN_ATR_PCT, help="Minimum ATR percent (ATR/price) over --atr-period")
    parser.add_argument("--earnings-buffer-days", type=int, default=DEFAULT_EARNINGS_BUFFER_DAYS, help="Reject if earnings is within this many calendar days")
    parser.add_argument("--strict-earnings", action="store_true", help="If set, reject tickers where earnings date is unknown (N/A)")

    # data/compute
    parser.add_argument("--price-period", default=DEFAULT_PRICE_PERIOD, help="yfinance period to pull (e.g., 6mo, 1y, 2y)")
    parser.add_argument("--adv-days", type=int, default=DEFAULT_ADV_DAYS, help="Lookback days for ADV$")
    parser.add_argument("--atr-period", type=int, default=DEFAULT_ATR_PERIOD, help="ATR period")
    parser.add_argument("--rsi-period", type=int, default=DEFAULT_RSI_PERIOD, help="RSI period")
    parser.add_argument("--skip-earnings", action="store_true", help="Skip earnings lookup entirely (faster)")
    parser.add_argument("--earnings-sleep", type=float, default=0.15, help="Sleep between yfinance earnings lookups")

    args = parser.parse_args()

    # 1. Resolve Date & Load Input
    date_str = dt.date.today().isoformat() if args.date == "today" else args.date
    run_date = dt.datetime.strptime(date_str, "%Y-%m-%d").date()
    input_file = INPUT_DIR / f"features_{date_str}.parquet"

    if not input_file.exists():
        # Try CSV fallback
        input_file_csv = INPUT_DIR / f"features_{date_str}.csv"
        if input_file_csv.exists():
            input_file = input_file_csv
        else:
            if args.use_latest:
                # Search for latest features_*.parquet and features_*.csv
                parquet_files = list(INPUT_DIR.glob("features_*.parquet"))
                csv_files = list(INPUT_DIR.glob("features_*.csv"))

                # Build dict date -> file for parquet and csv separately
                parquet_map = {}
                for pf in parquet_files:
                    d = parse_date_from_filename(pf.name)
                    if d:
                        parquet_map[d] = pf
                csv_map = {}
                for cf in csv_files:
                    d = parse_date_from_filename(cf.name)
                    if d:
                        csv_map[d] = cf

                # Get all dates available
                all_dates = set(parquet_map.keys()) | set(csv_map.keys())
                if all_dates:
                    latest_date = max(all_dates)
                    # Prefer parquet if exists for latest_date
                    if latest_date in parquet_map:
                        input_file = parquet_map[latest_date]
                    else:
                        input_file = csv_map[latest_date]
                    date_str = latest_date.isoformat()
                    print(f"[wl_02] Using latest available features file: {input_file.name}")
                else:
                    print(f"[wl_02] ERROR: Features file not found: {input_file}", file=sys.stderr)
                    print(f"[wl_02] HINT: Did you run wl_01_options_features.py?", file=sys.stderr)
                    return 1
            else:
                print(f"[wl_02] ERROR: Features file not found: {input_file}", file=sys.stderr)
                print(f"[wl_02] HINT: Did you run wl_01_options_features.py?", file=sys.stderr)
                return 1

    print(f"[wl_02] Loading candidates from: {input_file.name}")
    try:
        if input_file.suffix == '.parquet':
            df_in = pd.read_parquet(input_file)
        else:
            df_in = pd.read_csv(input_file)
    except Exception as e:
        print(f"[wl_02] Error reading file: {e}", file=sys.stderr)
        return 1

    df_in["ticker"] = df_in["ticker"].astype(str).str.upper()
    tickers = sorted(df_in["ticker"].dropna().unique().tolist())

    # Map ticker -> quote_type (EQUITY vs ETF/ETN/INDEX/etc.) if present
    if "quote_type" in df_in.columns:
        qt_map = (
            df_in[["ticker", "quote_type"]]
            .dropna(subset=["ticker"]) 
            .drop_duplicates(subset=["ticker"])
            .set_index("ticker")["quote_type"]
            .astype(str)
            .str.upper()
            .to_dict()
        )
    else:
        qt_map = {t: "EQUITY" for t in tickers}

    # Build mapping to Yahoo symbols
    t_to_y = {t: yahoo_symbol(t) for t in tickers}
    y_symbols = [t_to_y[t] for t in tickers]

    print(f"[wl_02] Found {len(tickers)} candidates to check.")

    # 2. Bulk Download Price History (Fast)
    # yfinance is faster when you download all tickers in one string
    print(f"[wl_02] Downloading OHLCV for {len(tickers)} tickers via yfinance...")
    
    # We download period from CLI arg to be safe for SMA etc.
    try:
        data = yf.download(
            y_symbols,
            period=str(args.price_period),
            group_by="ticker",
            progress=True,
            auto_adjust=True,
            threads=True,
        )
    except Exception as e:
        print(f"[wl_02] Critical yfinance error: {e}", file=sys.stderr)
        return 1

    # 3. Process Tickers Loop
    results = []
    
    print("[wl_02] Computing technicals and checking earnings...")
    
    # Pre-fetch earnings is hard to bulk, so we loop (slow but free)
    # Optimization: Only fetch earnings for tickers that pass liquidity check first? 
    # No, let's do it right.
    
    processed_count = 0
    
    for t in tickers:
        try:
            y = t_to_y[t]
            # Handle single-ticker result vs multi-ticker result in yf structure
            if isinstance(getattr(data, "columns", None), pd.MultiIndex):
                # MultiIndex columns: (ticker, field)
                if y not in data.columns.get_level_values(0):
                    continue
                df_t = data.xs(y, axis=1, level=0, drop_level=True)
            else:
                # Single ticker dataframe
                df_t = data

            # Drop NaNs
            if "Close" not in df_t.columns:
                continue
            df_t = df_t.dropna(subset=["Close"])

            if df_t.empty or len(df_t) < 20:
                # Not enough data
                continue

            # --- A. Technicals ---
            curr_price = df_t['Close'].iloc[-1]

            adv_days = int(args.adv_days)
            vol_series = df_t["Volume"] if "Volume" in df_t.columns else pd.Series(index=df_t.index, data=np.nan)

            # Robust liquidity: use MEDIAN dollar volume to avoid one-day pump artifacts
            dv_series = (df_t["Close"] * vol_series).tail(adv_days)
            dv_series = pd.to_numeric(dv_series, errors="coerce").dropna()

            dollar_vol_median = float(dv_series.median()) if len(dv_series) else 0.0
            dollar_vol_mean = float(dv_series.mean()) if len(dv_series) else 0.0

            atr = float(calculate_atr(df_t, int(args.atr_period)).iloc[-1])
            rsi = float(calculate_rsi(df_t["Close"], int(args.rsi_period)).iloc[-1])

            atr_pct = (float(atr) / float(curr_price)) if float(curr_price) > 0 else np.nan

            # Range/lane features (cheap, useful context for scoring)
            lookback_63 = min(63, len(df_t))
            win_63 = df_t.tail(lookback_63)
            hi_63 = float(win_63["High"].max())
            lo_63 = float(win_63["Low"].min())
            denom = (hi_63 - lo_63)
            lane_pos_63 = (float(curr_price) - lo_63) / denom if denom > 0 else np.nan
            range_pct_63 = denom / float(curr_price) if float(curr_price) > 0 else np.nan

            # Distance from recent extremes (20d)
            lookback_20 = min(20, len(df_t))
            win_20 = df_t.tail(lookback_20)
            hi_20 = float(win_20["High"].max())
            lo_20 = float(win_20["Low"].min())
            dist_from_20d_high_pct = (float(curr_price) - hi_20) / float(curr_price) if float(curr_price) > 0 else np.nan
            dist_from_20d_low_pct = (float(curr_price) - lo_20) / float(curr_price) if float(curr_price) > 0 else np.nan

            sma_50 = float(df_t["Close"].rolling(50).mean().iloc[-1]) if len(df_t) >= 50 else float("nan")
            sma_200 = float(df_t["Close"].rolling(200).mean().iloc[-1]) if len(df_t) >= 200 else float("nan")

            trend = "NEUTRAL"
            if curr_price > sma_50 > sma_200:
                trend = "UP"
            elif curr_price < sma_50 < sma_200:
                trend = "DOWN"

            # --- B. Earnings Check ---
            next_earn = "N/A"
            days_to_earn = 999
            earnings_note = ""

            quote_type = str(qt_map.get(t, "EQUITY")).upper()

            prelim_pass_price = float(curr_price) >= float(args.min_price)
            prelim_pass_liq = float(dollar_vol_median) >= float(args.min_dollar_volume)
            prelim_pass_atr = (pd.notna(atr_pct) and (float(atr_pct) >= float(args.min_atr_pct)))

            # Strong non-equity bypass: use input quote_type when available, plus a ticker heuristic allowlist.
            non_equity = (quote_type != "EQUITY") or is_non_equity_like(t)
            if non_equity:
                quote_type = "ETF" if quote_type == "EQUITY" else quote_type
                earnings_note = "BYPASS_NON_EQUITY"
                next_earn = "N/A"
                days_to_earn = 999
            elif (not args.skip_earnings) and prelim_pass_price and prelim_pass_liq and prelim_pass_atr:
                try:
                    ticker_obj = yf.Ticker(y)
                    next_earn = get_earnings_date_safe(ticker_obj)
                    if args.earnings_sleep:
                        time.sleep(float(args.earnings_sleep))

                    if next_earn != "N/A":
                        earn_dt = dt.datetime.strptime(next_earn, "%Y-%m-%d").date()
                        days_to_earn = (earn_dt - run_date).days
                    else:
                        earnings_note = "EARNINGS_UNKNOWN"
                except KeyboardInterrupt:
                    raise
                except Exception:
                    next_earn = "N/A"
                    days_to_earn = 999
                    earnings_note = "EARNINGS_LOOKUP_ERROR"

            # --- C. Build Row ---
            results.append({
                "ticker": t,
                "price": round(float(curr_price), 2),
                "atr_14": round(float(atr), 4),
                "atr_pct_14": round(float(atr_pct), 6) if pd.notna(atr_pct) else np.nan,
                "rsi_14": round(float(rsi), 2),
                "trend": trend,
                "quote_type": quote_type,
                "dollar_vol_med": round(float(dollar_vol_median), 0),
                "dollar_vol_mean": round(float(dollar_vol_mean), 0),
                "lane_pos_63": round(float(lane_pos_63), 6) if pd.notna(lane_pos_63) else np.nan,
                "range_pct_63": round(float(range_pct_63), 6) if pd.notna(range_pct_63) else np.nan,
                "dist_from_20d_high_pct": round(float(dist_from_20d_high_pct), 6) if pd.notna(dist_from_20d_high_pct) else np.nan,
                "dist_from_20d_low_pct": round(float(dist_from_20d_low_pct), 6) if pd.notna(dist_from_20d_low_pct) else np.nan,
                "next_earnings": next_earn,
                "days_to_earnings": int(days_to_earn),
                "earnings_note": earnings_note,
                "prelim_pass_price": bool(prelim_pass_price),
                "prelim_pass_liquidity": bool(prelim_pass_liq),
                "prelim_pass_atr": bool(prelim_pass_atr),
            })

            processed_count += 1
            if processed_count % 10 == 0:
                print(f"       Processed {processed_count}/{len(tickers)}...", end='\r')

        except Exception as e:
            # Ticker might be delisted or data error
            continue

    print(f"\n[wl_02] Technicals done. Merging with options data...")

    # 4. Merge & Filter
    df_prices = pd.DataFrame(results)
    
    if df_prices.empty:
        print("[wl_02] No price data found. Check internet connection.", file=sys.stderr)
        return 1

    # Merge Step 01 (Options) with Step 02 (Price)
    df_merged = pd.merge(df_in, df_prices, on='ticker', how='inner')

    # Apply HARD GATES
    df_merged['pass_liquidity'] = df_merged['dollar_vol_med'] >= float(args.min_dollar_volume)
    df_merged['pass_atr'] = df_merged['atr_pct_14'] >= float(args.min_atr_pct)
    df_merged['pass_price'] = df_merged['price'] >= float(args.min_price)

    buf = int(args.earnings_buffer_days)

    # Earnings gate:
    # - Non-equities (ETF/ETN/INDEX/etc.) bypass earnings
    # - Equities must have earnings farther than buffer, or already passed
    # - Unknown earnings only pass when not strict
    is_equity = df_merged.get("quote_type", "EQUITY").astype(str).str.upper().eq("EQUITY")
    equity_pass = (
        (df_merged["days_to_earnings"] > buf)
        | (df_merged["days_to_earnings"] < 0)
        | ((df_merged["next_earnings"] == "N/A") & (not args.strict_earnings))
    )
    df_merged["pass_earnings"] = (~is_equity) | equity_pass

    # Master Filter
    df_tradable = df_merged[
        df_merged['pass_liquidity'] &
        df_merged['pass_atr'] &
        df_merged['pass_price'] &
        df_merged['pass_earnings']
    ].copy()

    df_rejected = df_merged[
        ~(df_merged['pass_liquidity'] & df_merged['pass_atr'] & df_merged['pass_price'] & df_merged['pass_earnings'])
    ].copy()

    # 5. Save
    out_tradable = OUTPUT_DIR / f"tradable_{date_str}.csv"
    out_rejected = OUTPUT_DIR / f"rejected_{date_str}.csv"

    df_tradable.to_csv(out_tradable, index=False)
    df_rejected.to_csv(out_rejected, index=False)

    print(f"[wl_02] Done.")
    print(f"         Tradable Candidates: {len(df_tradable)} (Saved to {out_tradable})")
    print(f"         Rejected:            {len(df_rejected)} (Saved to {out_rejected})")
    print(f"         Gates: min_price={args.min_price}, min_dollar_volume={args.min_dollar_volume}, min_atr_pct={args.min_atr_pct}, earnings_buffer_days={args.earnings_buffer_days}, strict_earnings={bool(args.strict_earnings)}")
    print(f"         Data:  price_period={args.price_period}, adv_days={args.adv_days}, atr_period={args.atr_period}, rsi_period={args.rsi_period}, skip_earnings={bool(args.skip_earnings)}")
    print(f"         Note: ETFs/ETNs/indices bypass earnings gate; strict_earnings applies to equities only.")

    # Show top tradable candidates (prefer flow columns if present)
    if not df_tradable.empty:
        print("\n--- TOP TRADABLE CANDIDATES ---")
        preferred_sort = "fresh_flow_vol" if "fresh_flow_vol" in df_tradable.columns else "dollar_vol_med"
        preferred_cols = [
            "ticker",
            "price",
            "trend",
            "days_to_earnings",
            "dollar_vol_med",
        ]
        # add optional columns if they exist
        for c in ["fresh_flow_vol", "dist_to_call_wall_pct", "prefilter_score", "atr_pct_14"]:
            if c in df_tradable.columns and c not in preferred_cols:
                preferred_cols.append(c)

        show = df_tradable.sort_values(preferred_sort, ascending=False)[preferred_cols].head(10)
        print(show.to_string(index=False))

    return 0

if __name__ == "__main__":
    sys.exit(main())
