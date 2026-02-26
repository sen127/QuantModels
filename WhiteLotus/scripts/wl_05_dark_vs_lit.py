#!/usr/bin/env python3
"""
WhiteLotus - wl_05_dark_vs_lit.py

Step 5: Money Flow & Accumulation (The Dark Pool Proxy)
"The X-Ray"

Goal:
Detect "Stealth Accumulation" and "Distribution" using Volume-Price Analysis (VPA).
This acts as a proxy for Dark Pool activity by identifying when volume disagrees with price.

Core Logic (Free Data):
1. VWAP Distance (20d): Close vs volume-weighted price.
2. OBV vs Price Divergence (10d slopes): stealth accumulation/distribution.
3. Chaikin AD Line (10d slope): accumulation proxy.
4. Force Index (13): volume-weighted momentum proxy.
5. Buy/Sell Pressure (20d): up-volume vs down-volume ratio.

Inputs:
- data/processed/features/tradable_plus_vol_YYYY-MM-DD.csv (Step 4 Output)
  (Or fallback to tradable_YYYY-MM-DD.csv)

Outputs:
- data/processed/features/money_flow_YYYY-MM-DD.parquet
- data/processed/features/tradable_full_YYYY-MM-DD.csv (Merged Step 2+4+5)
"""

import argparse
import sys
import datetime as dt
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
# Money Flow Math
# -----------------------------------------------------------------------------

def compute_money_flow(df: pd.DataFrame, *, min_bars: int = 90) -> pd.Series:
    """Compute accumulation / distribution proxies for a single ticker.

    Uses only daily OHLCV (free data). Returns robust, cross-ticker comparable features.

    Key ideas:
      - VWAP distance: closes above volume-weighted price suggest demand
      - OBV slope vs price slope: divergence flags stealth accumulation/distribution
      - Chaikin AD line slope: another VPA accumulation proxy
      - Force Index: volume-weighted momentum proxy
      - Buy/Sell pressure: up-volume vs down-volume ratio

    Notes:
      - Works on auto-adjusted data too.
      - Requires a reasonable history window for stability.
    """

    if df is None or df.empty:
        return pd.Series(dtype="float64")

    d = df.copy()

    # Normalize column names coming from different sources
    col_map = {c: c.title() for c in d.columns}
    d = d.rename(columns=col_map)

    required = {"High", "Low", "Close", "Volume"}
    if not required.issubset(set(d.columns)):
        return pd.Series(dtype="float64")

    # Ensure chronological order
    try:
        if isinstance(d.index, pd.DatetimeIndex):
            d = d.sort_index()
        elif "Date" in d.columns:
            d["Date"] = pd.to_datetime(d["Date"], errors="coerce")
            d = d.dropna(subset=["Date"]).sort_values("Date").set_index("Date")
    except Exception:
        pass

    d = d.dropna(subset=["Close", "High", "Low", "Volume"])
    if len(d) < min_bars:
        return pd.Series(dtype="float64")

    close = d["Close"].astype(float)
    high = d["High"].astype(float)
    low = d["Low"].astype(float)
    vol = d["Volume"].astype(float).clip(lower=0)

    # Typical price and rolling VWAP
    tp = (high + low + close) / 3.0
    vp = tp * vol
    vwap_20 = vp.rolling(20).sum() / vol.rolling(20).sum().replace(0, np.nan)
    curr_vwap = float(vwap_20.iloc[-1]) if pd.notna(vwap_20.iloc[-1]) else float(tp.iloc[-1])
    curr_close = float(close.iloc[-1])
    vwap_dist_pct = (curr_close - curr_vwap) / (curr_vwap if curr_vwap != 0 else 1.0)

    # OBV
    obv = (np.sign(close.diff()) * vol).fillna(0.0).cumsum()

    # Chaikin Accumulation/Distribution Line (ADL)
    # Money Flow Multiplier and Money Flow Volume
    hl_range = (high - low).replace(0, np.nan)
    mfm = ((close - low) - (high - close)) / hl_range
    mfv = (mfm.fillna(0.0) * vol)
    adl = mfv.cumsum()

    # Force Index (13)
    force_13 = (close.diff() * vol).rolling(13).mean()

    def _slope(series: pd.Series, n: int) -> float:
        y = series.tail(n)
        if len(y) < n:
            return 0.0
        x = np.arange(n, dtype=float)
        # Stable polyfit; handle all-NaN
        if np.isnan(y.values).all():
            return 0.0
        return float(np.polyfit(x, y.values.astype(float), 1)[0])

    # Slopes
    obv_slope_10 = _slope(obv, 10)
    adl_slope_10 = _slope(adl, 10)
    price_slope_10 = _slope(close, 10)

    # Normalize slopes to be comparable across tickers
    vol_20_med = float(vol.rolling(20).median().iloc[-1]) if pd.notna(vol.rolling(20).median().iloc[-1]) else float(vol.tail(20).median())
    vol_20_med = vol_20_med if vol_20_med > 0 else 1.0

    obv_slope_norm = obv_slope_10 / vol_20_med
    adl_slope_norm = adl_slope_10 / vol_20_med

    price_slope_norm = price_slope_10 / (curr_close if curr_close != 0 else 1.0)

    # Buy/Sell pressure (20d)
    diff = close.diff()
    up_vol = vol.where(diff > 0, 0.0).rolling(20).sum().iloc[-1]
    down_vol = vol.where(diff < 0, 0.0).rolling(20).sum().iloc[-1]
    buy_pressure_ratio = float(up_vol) / (float(down_vol) + 1.0)

    # Force Index sign as a momentum + volume confirmation
    force_13_last = float(force_13.iloc[-1]) if pd.notna(force_13.iloc[-1]) else 0.0
    force_13_norm = force_13_last / (vol_20_med if vol_20_med != 0 else 1.0)

    # NOTE: We do NOT set accumulation/distribution flags here.
    # Flags are computed cross-sectionally (percentiles) in main().

    return pd.Series(
        {
            "vwap_dist_pct": round(vwap_dist_pct, 6),
            "obv_slope_norm_10": round(obv_slope_norm, 4),
            "adl_slope_norm_10": round(adl_slope_norm, 4),
            "force_13_norm": round(force_13_norm, 4),
            "buy_pressure_20": round(buy_pressure_ratio, 3),
            "price_slope_norm_10": round(price_slope_norm, 6),
        }
    )

def _as_date_str(date_arg: str) -> str:
    if date_arg == "today":
        return dt.date.today().isoformat()
    return date_arg

def _load_cached_history(cache_dir: Path, ticker: str, period: str) -> pd.DataFrame | None:
    """Load cached OHLCV for ticker if present.

    Step 4 caches files like: {ticker}__{period}.parquet
    We also accept any {ticker}__*.parquet and choose the newest by mtime.
    """
    try:
        files = list(cache_dir.glob(f"{ticker}__{period}.parquet"))
        if not files:
            files = list(cache_dir.glob(f"{ticker}__*.parquet"))
        if not files:
            return None
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return pd.read_parquet(files[0])
    except Exception:
        return None

def _download_history_yf(tickers: list[str], *, period: str, threads: bool) -> dict[str, pd.DataFrame]:
    """Download OHLCV and return a dict[ticker -> DataFrame] with standard columns."""
    if not tickers:
        return {}

    data = yf.download(
        tickers,
        period=period,
        group_by="ticker",
        progress=True,
        auto_adjust=True,
        threads=bool(threads),
    )

    out: dict[str, pd.DataFrame] = {}

    # Single ticker: yfinance returns a flat DF
    if isinstance(data.columns, pd.Index) and "Close" in data.columns:
        out[tickers[0]] = data.dropna(how="all")
        return out

    # Multi ticker: MultiIndex columns
    if isinstance(data.columns, pd.MultiIndex):
        top = list(data.columns.levels[0])
        for t in tickers:
            if t not in top:
                continue
            sub = data[t].dropna(how="all")
            if not sub.empty:
                out[t] = sub

    return out

# -----------------------------------------------------------------------------
# Main Execution
# -----------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="WhiteLotus Step 5: Money Flow (Dark Pool Proxy)")
    parser.add_argument("--date", default="today", help="YYYY-MM-DD or 'today'")
    parser.add_argument("--period", default="1y", help="yfinance period, e.g. 6mo, 1y, 2y")
    parser.add_argument("--min-bars", type=int, default=90, help="Minimum daily bars needed per ticker")
    parser.add_argument("--flat-pct", type=float, default=0.50, help="Percent of tickers considered 'flat' by abs(price_slope_norm_10). Default 0.50")
    parser.add_argument("--acc-obv-top", type=float, default=0.80, help="Accumulation: OBV percentile threshold (0-1). Default 0.80")
    parser.add_argument("--acc-adl-top", type=float, default=0.75, help="Accumulation: ADL percentile threshold (0-1). Default 0.75")
    parser.add_argument("--acc-buy-top", type=float, default=0.60, help="Accumulation: buy_pressure percentile threshold (0-1). Default 0.60")
    parser.add_argument("--acc-force-top", type=float, default=0.60, help="Accumulation: force percentile threshold (0-1). Default 0.60")
    parser.add_argument("--dist-obv-bot", type=float, default=0.20, help="Distribution: OBV percentile threshold (0-1). Default 0.20")
    parser.add_argument("--dist-adl-bot", type=float, default=0.25, help="Distribution: ADL percentile threshold (0-1). Default 0.25")
    parser.add_argument("--dist-buy-bot", type=float, default=0.40, help="Distribution: buy_pressure percentile threshold (0-1). Default 0.40")
    parser.add_argument("--dist-force-bot", type=float, default=0.40, help="Distribution: force percentile threshold (0-1). Default 0.40")
    parser.add_argument("--acc-score-top", type=float, default=0.90, help="Accumulation: money_flow_score percentile threshold (0-1). Default 0.90")
    parser.add_argument("--dist-score-bot", type=float, default=0.10, help="Distribution: money_flow_score percentile threshold (0-1). Default 0.10")
    parser.add_argument("--min-acc", type=int, default=2, help="If --auto-relax is set, target at least this many accumulation flags. Default 2")
    parser.add_argument("--min-dist", type=int, default=2, help="If --auto-relax is set, target at least this many distribution flags. Default 2")
    parser.add_argument("--auto-relax", action="store_true", help="Auto-relax percentile thresholds if flags are too few (keeps score columns stable)")
    parser.add_argument("--cache-dir", default=str(CACHE_DIR), help="Cache directory to reuse Step 4 data")
    parser.add_argument("--use-cache", action="store_true", help="Reuse cached OHLCV from Step 4")
    parser.add_argument("--no-cache", dest="use_cache", action="store_false", help="Disable cache reuse")
    parser.set_defaults(use_cache=True)
    parser.add_argument("--threads", action="store_true", help="Enable threaded yfinance download")
    parser.add_argument("--save-cache", action="store_true", help="Save downloaded OHLCV to cache (Step 4 compatible)")
    args = parser.parse_args()

    date_str = _as_date_str(args.date)

    # Input: Try to load 'tradable_plus_vol' (Step 4 output). 
    # If missing, fall back to 'tradable' (Step 2).
    input_file = INPUT_DIR / f"tradable_plus_vol_{date_str}.csv"
    if not input_file.exists():
        input_file = INPUT_DIR / f"tradable_{date_str}.csv"
        if not input_file.exists():
            print(f"[wl_05] ERROR: No tradable input file found for {date_str}.", file=sys.stderr)
            return 1
    
    print(f"[wl_05] Loading candidates: {input_file.name}")
    df_in = pd.read_csv(input_file)
    tickers = [str(t).strip().upper() for t in df_in["ticker"].tolist() if str(t).strip()]
    tickers = sorted(list(dict.fromkeys(tickers)))

    if not tickers:
        print("[wl_05] No tickers found.", file=sys.stderr)
        return 0

    cache_dir = Path(args.cache_dir)
    results = []

    print("[wl_05] Analyzing Money Flow & Accumulation...")
    
    # We need history. Ideally, Step 4 already cached it.
    # If using cache, we process 1 by 1.
    
    processed_count = 0
    missing_data_tickers = []

    for t in tickers:
        df_t = None
        if args.use_cache:
            df_t = _load_cached_history(cache_dir, t, period=str(args.period))
        
        if df_t is None:
            missing_data_tickers.append(t)
            continue
            
        if "Close" not in df_t.columns: continue
        
        mf_stats = compute_money_flow(df_t, min_bars=int(args.min_bars))
        if mf_stats.empty: continue
        
        row = mf_stats.to_dict()
        row['ticker'] = t
        results.append(row)
        
        processed_count += 1
        if processed_count % 25 == 0:
            print(f"       Analyzed {processed_count}/{len(tickers)}...", end='\r')

    # Handle missing data (download fallback)
    if missing_data_tickers:
        print(f"\n[wl_05] Downloading missing history for {len(missing_data_tickers)} tickers...")
        try:
            bulk = _download_history_yf(missing_data_tickers, period=str(args.period), threads=bool(args.threads))
            for t in missing_data_tickers:
                sub = bulk.get(t)
                if sub is None or sub.empty:
                    continue

                sub = sub.dropna(subset=["Close"], how="any")

                # Optionally cache it for future runs
                if args.save_cache:
                    try:
                        cache_dir.mkdir(parents=True, exist_ok=True)
                        cache_path = cache_dir / f"{t}__{str(args.period)}.parquet"
                        sub.to_parquet(cache_path)
                    except Exception:
                        pass

                mf_stats = compute_money_flow(sub, min_bars=int(args.min_bars))
                if not mf_stats.empty:
                    row = mf_stats.to_dict()
                    row["ticker"] = t
                    results.append(row)
        except Exception as e:
            print(f"[wl_05] Download failed: {e}")

    # Output
    df_mf = pd.DataFrame(results)

    # ---------------------------------------------------------------------
    # Cross-sectional ranking (percentiles) + score + flags
    # ---------------------------------------------------------------------
    if not df_mf.empty:
        core_cols = [
            "price_slope_norm_10",
            "obv_slope_norm_10",
            "adl_slope_norm_10",
            "buy_pressure_20",
            "force_13_norm",
            "vwap_dist_pct",
        ]
        for c in core_cols:
            if c not in df_mf.columns:
                df_mf[c] = np.nan

        # Flatness: lowest abs slope = flattest. Convert to a 0..1 percentile where 1 = flattest.
        abs_slope = df_mf["price_slope_norm_10"].abs()
        p_abs = abs_slope.rank(pct=True, method="average")
        df_mf["p_flat"] = (1.0 - p_abs).clip(0.0, 1.0)

        # Directional percentiles: higher = stronger buying, lower = stronger selling
        df_mf["p_obv"] = df_mf["obv_slope_norm_10"].rank(pct=True, method="average")
        df_mf["p_adl"] = df_mf["adl_slope_norm_10"].rank(pct=True, method="average")
        df_mf["p_buy"] = df_mf["buy_pressure_20"].rank(pct=True, method="average")
        df_mf["p_force"] = df_mf["force_13_norm"].rank(pct=True, method="average")

        # VWAP percentile (optional context)
        df_mf["p_vwap"] = df_mf["vwap_dist_pct"].rank(pct=True, method="average")

        # Continuous score: mean of key percentiles. Fill NaNs with 0.5 so a missing component is neutral.
        df_mf["money_flow_score"] = (
            df_mf[["p_obv", "p_adl", "p_buy", "p_force"]].fillna(0.5).mean(axis=1)
        ).clip(0.0, 1.0)

        # Composite score percentile
        df_mf["p_mf"] = df_mf["money_flow_score"].rank(pct=True, method="average")

        # Flat threshold: top (flat_pct) of p_flat are considered flat.
        flat_thresh = (1.0 - float(args.flat_pct))
        flat_ok = df_mf["p_flat"] >= flat_thresh

        # Only set flags when all required raw features are present.
        req_ok = df_mf[["price_slope_norm_10", "obv_slope_norm_10", "adl_slope_norm_10", "buy_pressure_20", "force_13_norm"]].notna().all(axis=1)

        # Accumulation: either strict component agreement OR very high composite score, always requiring flat-ish price
        strict_acc = (
            (df_mf["p_obv"] >= float(args.acc_obv_top))
            & (df_mf["p_adl"] >= float(args.acc_adl_top))
            & (df_mf["p_buy"] >= float(args.acc_buy_top))
            & (df_mf["p_force"] >= float(args.acc_force_top))
        )
        score_acc = df_mf["p_mf"] >= float(args.acc_score_top)

        df_mf["is_accumulation"] = (
            req_ok
            & flat_ok
            & (strict_acc | score_acc)
        ).astype(int)

        # Distribution: either strict component agreement OR very low composite score, always requiring flat-ish price
        strict_dist = (
            (df_mf["p_obv"] <= float(args.dist_obv_bot))
            & (df_mf["p_adl"] <= float(args.dist_adl_bot))
            & (df_mf["p_buy"] <= float(args.dist_buy_bot))
            & (df_mf["p_force"] <= float(args.dist_force_bot))
        )
        score_dist = df_mf["p_mf"] <= float(args.dist_score_bot)

        df_mf["is_distribution"] = (
            req_ok
            & flat_ok
            & (strict_dist | score_dist)
        ).astype(int)

        if bool(args.auto_relax):
            def _count_flags():
                return int((df_mf.get("is_accumulation", 0) == 1).sum()), int((df_mf.get("is_distribution", 0) == 1).sum())

            n_acc, n_dist = _count_flags()
            if (n_acc < int(args.min_acc)) or (n_dist < int(args.min_dist)):
                # Iteratively relax, but keep hard bounds so we don't flood the sheet.
                acc_obv = float(args.acc_obv_top)
                acc_adl = float(args.acc_adl_top)
                acc_buy = float(args.acc_buy_top)
                acc_force = float(args.acc_force_top)
                acc_score = float(args.acc_score_top)

                dist_obv = float(args.dist_obv_bot)
                dist_adl = float(args.dist_adl_bot)
                dist_buy = float(args.dist_buy_bot)
                dist_force = float(args.dist_force_bot)
                dist_score = float(args.dist_score_bot)

                flat_pct = float(args.flat_pct)

                for _ in range(10):
                    if (n_acc >= int(args.min_acc)) and (n_dist >= int(args.min_dist)):
                        break

                    # Relax flatness requirement a bit (include more names)
                    flat_pct = min(0.80, flat_pct + 0.05)
                    flat_thresh = (1.0 - float(flat_pct))
                    flat_ok = df_mf["p_flat"] >= flat_thresh

                    # Relax accumulation thresholds (allow slightly weaker agreement)
                    acc_obv = max(0.60, acc_obv - 0.05)
                    acc_adl = max(0.60, acc_adl - 0.05)
                    acc_buy = max(0.50, acc_buy - 0.05)
                    acc_force = max(0.50, acc_force - 0.05)
                    acc_score = max(0.80, acc_score - 0.02)

                    # Relax distribution thresholds (allow slightly weaker agreement)
                    dist_obv = min(0.40, dist_obv + 0.05)
                    dist_adl = min(0.40, dist_adl + 0.05)
                    dist_buy = min(0.50, dist_buy + 0.05)
                    dist_force = min(0.50, dist_force + 0.05)
                    dist_score = min(0.20, dist_score + 0.02)

                    strict_acc = (
                        (df_mf["p_obv"] >= acc_obv)
                        & (df_mf["p_adl"] >= acc_adl)
                        & (df_mf["p_buy"] >= acc_buy)
                        & (df_mf["p_force"] >= acc_force)
                    )
                    score_acc = df_mf["p_mf"] >= acc_score

                    strict_dist = (
                        (df_mf["p_obv"] <= dist_obv)
                        & (df_mf["p_adl"] <= dist_adl)
                        & (df_mf["p_buy"] <= dist_buy)
                        & (df_mf["p_force"] <= dist_force)
                    )
                    score_dist = df_mf["p_mf"] <= dist_score

                    df_mf["is_accumulation"] = (req_ok & flat_ok & (strict_acc | score_acc)).astype(int)
                    df_mf["is_distribution"] = (req_ok & flat_ok & (strict_dist | score_dist)).astype(int)

                    n_acc, n_dist = _count_flags()

                if (n_acc < int(args.min_acc)) or (n_dist < int(args.min_dist)):
                    print(f"[wl_05] Note: auto-relax could not reach targets (acc={n_acc}, dist={n_dist}).")
                else:
                    print(f"[wl_05] Auto-relax applied: flat_pct={flat_pct:.2f} acc_obv>={acc_obv:.2f} acc_adl>={acc_adl:.2f} acc_buy>={acc_buy:.2f} acc_force>={acc_force:.2f} acc_score>={acc_score:.2f} | dist_obv<={dist_obv:.2f} dist_adl<={dist_adl:.2f} dist_buy<={dist_buy:.2f} dist_force<={dist_force:.2f} dist_score<={dist_score:.2f}")

    out_file = OUTPUT_DIR / f"money_flow_{date_str}.parquet"
    merged_out = OUTPUT_DIR / f"tradable_full_{date_str}.csv" # The Final Master File

    if not df_mf.empty:
        n_acc = int((df_mf.get("is_accumulation", 0) == 1).sum())
        n_dist = int((df_mf.get("is_distribution", 0) == 1).sum())
        print(f"\n[wl_05] Success. Computed Money Flow for {len(df_mf)} tickers. acc={n_acc} dist={n_dist}")
        
        df_mf.to_parquet(out_file, index=False)
        
        # Merge everything (Step 2 + 4 + 5)
        try:
            df_final = df_in.merge(df_mf, on="ticker", how="left")
            df_final.to_csv(merged_out, index=False)
            print(f"        Saved Master File: {merged_out}")
        except Exception:
            pass
            
        # Highlight Accumulation and Distribution
        acc = df_mf[df_mf.get("is_accumulation", 0) == 1].sort_values("money_flow_score", ascending=False)
        if not acc.empty:
            print("\n--- DETECTED STEALTH ACCUMULATION (percentile rules) ---")
            cols = ["ticker", "money_flow_score", "p_mf", "p_flat", "p_obv", "p_adl", "p_buy", "p_force", "vwap_dist_pct"]
            cols = [c for c in cols if c in acc.columns]
            print(acc[cols].head(10).to_string(index=False))

        dist = df_mf[df_mf.get("is_distribution", 0) == 1].sort_values("money_flow_score", ascending=True)
        if not dist.empty:
            print("\n--- DETECTED DISTRIBUTION (percentile rules) ---")
            cols = ["ticker", "money_flow_score", "p_mf", "p_flat", "p_obv", "p_adl", "p_buy", "p_force", "vwap_dist_pct"]
            cols = [c for c in cols if c in dist.columns]
            print(dist[cols].head(10).to_string(index=False))

    else:
        print("[wl_05] No money flow features computed.")

    return 0

if __name__ == "__main__":
    sys.exit(main())
