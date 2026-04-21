#!/usr/bin/env python3
"""Step 3: VWAP / pattern intelligence

Input: Step 2 tradable CSV (from step2_liquidity_vol.py)
Output:
  - step3_metrics_<in_stem>.csv  (per-ticker features)
  - step3_ranked_<in_stem>.csv   (sorted by pattern_score)

Data source: Yahoo via yfinance.

This is intentionally daily only. Anchored VWAP is approximated from daily typical price.

Optional arguments:
  --asof-date: If set, truncate OHLCV to this date for backtests (prevents lookahead).
  --cache-dir: Optional cache directory for downloaded OHLCV (CSV). If present, reuse cached data.
  --refresh-buffer-bdays: When refreshing stale cache, re-download only a small buffered window instead of full history.
"""

from __future__ import annotations

import argparse
import math
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

try:
    import yfinance as yf
except Exception as e:
    yf = None

try:
    from utilities.data_access.ohlcv_daily import get_ohlcv_daily
except Exception:
    get_ohlcv_daily = None


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Step 3: VWAP behavior + pattern scoring")
    ap.add_argument("--in-csv", type=str, required=True, help="Step2 tradable CSV")
    ap.add_argument("--out-dir", type=str, required=True)

    ap.add_argument(
        "--source",
        type=str,
        default="alphavantage",
        choices=["alphavantage", "yahoo"],
        help="OHLCV source preference (alphavantage via shared accessor, yahoo fallback optional).",
    )
    ap.add_argument("--lookback-days", type=int, default=180, help="Calendar-day lookback (mapped to a safe yfinance period)")
    ap.add_argument("--atr-window", type=int, default=14)
    ap.add_argument("--adv-window", type=int, default=20)
    ap.add_argument("--compression-window", type=int, default=10)
    ap.add_argument("--absorption-window", type=int, default=20)

    ap.add_argument(
        "--asof-date",
        type=str,
        default=None,
        help="If set (YYYY-MM-DD), truncate OHLCV to this date for backtests (prevents lookahead).",
    )
    ap.add_argument(
        "--cache-dir",
        type=str,
        default=None,
        help="Optional cache directory for downloaded OHLCV (CSV). If present, reuse cached data.",
    )

    ap.add_argument(
        "--cache-fresh-days",
        type=int,
        default=4,
        help="If cache exists but its max(date) is older than this many calendar days, re-download and refresh the cache.",
    )
    ap.add_argument(
        "--refresh-buffer-bdays",
        type=int,
        default=10,
        help="When refreshing a stale cached OHLCV file, re-download starting this many business days before the cache max(date) (buffer for splits/missing bars).",
    )

    ap.add_argument(
        "--anchor",
        type=str,
        default="latest",
        choices=["latest", "none"],
        help="Anchor AVWAP from the first bar in the sample (latest) or disable (none).",
    )

    ap.add_argument("--pause-sec", type=float, default=0.0)
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument(
        "--show-top",
        type=int,
        default=20,
        help="Print the top N rows (with key computed metrics) to the terminal.",
    )

    ap.add_argument("--lane-a-ret60-min", type=float, default=0.35, help="Lane A if 60d return >= this (already expanded)")
    ap.add_argument("--lane-b-ret60-max", type=float, default=0.25, help="Lane B if abs(60d return) <= this (latent / not expanded)")
    ap.add_argument("--min-travel-60d", type=float, default=0.15, help="Capability floor: (high60-low60)/last_close must be >= this")
    ap.add_argument(
        "--min-vol-persist",
        type=float,
        default=0.25,
        help="Liquidity persistence floor: share of last 60 bars with vol >= 0.7*ADV must be >= this",
    )
    ap.add_argument("--travel-window", type=int, default=60, help="Window (bars) for travel + persistence stats")

    ap.add_argument(
        "--rank-mode",
        type=str,
        default="lanes",
        choices=["lanes", "pattern"],
        help="Ranking mode: 'lanes' groups by Lane B/Mid/Lane A then ranks within; 'pattern' keeps legacy pattern_score ranking.",
    )
    ap.add_argument(
        "--lane-mid-max-ret60",
        type=float,
        default=0.60,
        help="Optional guard: if 60d return exceeds this but is below lane-a-ret60-min, treat as MID not B_LATENT.",
    )
    ap.add_argument(
        "--lane-b-ret60-min",
        type=float,
        default=-0.25,
        help="Lane B lower bound for 60d return (defaults to -lane-b-ret60-max).",
    )
    ap.add_argument("--workers", type=int, default=1, help="Parallel workers for per-ticker OHLCV fetch + feature computation.")
    ap.add_argument(
        "--source-order",
        type=str,
        default="cache,db,vendor",
        help="Shared accessor source order (comma list): cache,db,vendor",
    )

    return ap.parse_args()


def _clean_ticker(t: str) -> str:
    t = str(t).strip()
    if t.startswith("$"):
        t = t[1:]
    return t


def _to_yahoo_symbol(ticker: str) -> str:
    # Preferred shares often come like BAC$N in ATS; Yahoo expects BAC-N.
    t = _clean_ticker(ticker)
    if "$" in t:
        t = t.replace("$", "-")
    return t


def _parse_source_order(raw: str) -> list[str]:
    parts = [x.strip().lower() for x in str(raw).split(",") if x.strip()]
    allowed = [x for x in parts if x in {"cache", "db", "vendor"}]
    if not allowed:
        return ["cache", "db", "vendor"]
    return allowed



def _apply_asof(df: pd.DataFrame, asof_date: Optional[str]) -> pd.DataFrame:
    """Truncate OHLCV to asof_date (inclusive) to avoid lookahead in backtests.

    Also normalizes + sorts by date to ensure deterministic window calculations.
    """
    if df is None or df.empty:
        return df

    d = df.copy()
    if "date" not in d.columns:
        return df

    d["date"] = pd.to_datetime(d["date"], errors="coerce").dt.normalize()
    d = d.dropna(subset=["date"]).sort_values("date").reset_index(drop=True)

    if not asof_date:
        return d

    try:
        asof = pd.to_datetime(asof_date).normalize()
    except Exception:
        return d

    d = d[d["date"] <= asof].copy()
    d = d.sort_values("date").reset_index(drop=True)
    return d


def _normalize_cache_df(dfc: pd.DataFrame) -> Optional[pd.DataFrame]:
    """Validate and normalize a cached OHLCV frame to the standard columns."""
    try:
        if dfc is None or dfc.empty:
            return None
        if "date" in dfc.columns:
            dfc["date"] = pd.to_datetime(dfc["date"], errors="coerce").dt.normalize()
        needed = {"date", "open", "high", "low", "close", "volume"}
        if not needed.issubset(set(dfc.columns)):
            return None
        dfc = dfc.dropna(subset=["date"]).sort_values("date").reset_index(drop=True)
        if dfc.empty:
            return None
        return dfc[["date", "open", "high", "low", "close", "volume"]].dropna().copy()
    except Exception:
        return None


def _cache_is_fresh(dfc: pd.DataFrame, fresh_days: int) -> bool:
    """Return True if max(date) in cached df is within fresh_days of today (UTC)."""
    if dfc is None or dfc.empty or "date" not in dfc.columns:
        return False
    try:
        maxd = pd.to_datetime(dfc["date"], errors="coerce").dt.normalize().max()
        if pd.isna(maxd):
            return False
        today = pd.Timestamp.now(tz="UTC").normalize()
        return (today - maxd).days <= int(fresh_days)
    except Exception:
        return False


def _download_yahoo_daily(
    symbol: str,
    source: str,
    lookback_days: int,
    cache_dir: Optional[Path] = None,
    cache_fresh_days: int = 4,
    refresh_buffer_bdays: int = 10,
    ticker_hint: Optional[str] = None,
    source_order: Optional[list[str]] = None,
) -> Optional[pd.DataFrame]:
    """Download daily OHLCV with shared accessor first.

    If cache_dir is provided, cache raw downloads to CSV keyed by symbol+period.
    Note: as-of truncation is handled separately in `_apply_asof`.
    """
    source_norm = str(source).strip().lower()

    # Preferred path: shared cache -> Postgres -> vendor.
    if get_ohlcv_daily is not None:
        try:
            candidates = []
            if ticker_hint is not None and str(ticker_hint).strip():
                candidates.append(str(ticker_hint).strip().upper())
            s = str(symbol).strip().upper()
            if s:
                candidates.append(s)
                candidates.append(s.replace("-", "."))
                if s.endswith(".US"):
                    candidates.append(s[:-3])
            # dedupe while preserving order
            dedup = []
            seen = set()
            for c in candidates:
                if c and c not in seen:
                    seen.add(c)
                    dedup.append(c)
            end_d = pd.Timestamp.now(tz="UTC").date()
            start_d = (pd.Timestamp(end_d) - pd.Timedelta(days=max(int(lookback_days), 365))).date()
            for tkr in dedup:
                got = get_ohlcv_daily(
                    [tkr],
                    start_d,
                    end_d,
                    provider_preference=("alphavantage" if source_norm == "alphavantage" else "yahoo"),
                    source_order_override=(source_order if source_order else ["cache", "db", "vendor"]),
                    allow_db_writes=False,
                )
                if got is None or got.empty:
                    continue
                g = got.copy()
                g["ticker"] = g["ticker"].astype(str).str.upper().str.strip()
                g = g[g["ticker"] == str(tkr).strip().upper()].copy()
                if g.empty:
                    continue
                g = g.rename(
                    columns={
                        "date": "date",
                        "open": "open",
                        "high": "high",
                        "low": "low",
                        "close": "close",
                        "volume": "volume",
                    }
                )
                g["date"] = pd.to_datetime(g["date"], errors="coerce").dt.normalize()
                g = g.dropna(subset=["date"]).sort_values("date").drop_duplicates(subset=["date"], keep="last")
                g = g[["date", "open", "high", "low", "close", "volume"]].dropna().copy()
                if not g.empty:
                    return g
        except Exception:
            pass

    if lookback_days <= 120:
        period = "6mo"
    elif lookback_days <= 400:
        period = "1y"
    elif lookback_days <= 800:
        period = "2y"
    else:
        period = "5y"

    cache_path: Optional[Path] = None
    cache_provider = "av" if source_norm == "alphavantage" else "yahoo"
    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
        safe_sym = symbol.replace("/", "_").replace("^", "_").replace(":", "_")
        cache_path = cache_dir / f"{cache_provider}_{safe_sym}_{period}_1d.csv"

    cached: Optional[pd.DataFrame] = None
    if cache_path is not None and cache_path.exists():
        try:
            dfc = pd.read_csv(cache_path)
            cached = _normalize_cache_df(dfc)
            if cached is not None and _cache_is_fresh(cached, cache_fresh_days):
                return cached

            # Cache exists but is stale: refresh incrementally instead of full redownload.
            if cached is not None and not cached.empty and "date" in cached.columns:
                if source_norm == "alphavantage":
                    return cached
                if yf is None:
                    return cached
                maxd = pd.to_datetime(cached["date"], errors="coerce").dt.normalize().max()
                if pd.notna(maxd):
                    # Re-download from a small buffer before maxd to today.
                    buf = int(refresh_buffer_bdays) if refresh_buffer_bdays is not None else 10
                    try:
                        start = (maxd - pd.offsets.BDay(buf)).date()
                    except Exception:
                        start = (maxd - pd.Timedelta(days=14)).date()
                    end = (pd.Timestamp.now(tz="UTC").normalize() + pd.Timedelta(days=1)).date()

                    df_new = yf.download(
                        symbol,
                        start=str(start),
                        end=str(end),
                        interval="1d",
                        auto_adjust=False,
                        progress=False,
                    )
                    if df_new is not None and not df_new.empty:
                        if isinstance(df_new.columns, pd.MultiIndex):
                            df_new.columns = [c[0] for c in df_new.columns]
                        needed = {"Open", "High", "Low", "Close", "Volume"}
                        if needed.issubset(set(df_new.columns)):
                            df_new = df_new.reset_index().rename(
                                columns={
                                    "Date": "date",
                                    "Open": "open",
                                    "High": "high",
                                    "Low": "low",
                                    "Close": "close",
                                    "Volume": "volume",
                                }
                            )
                            df_new = df_new[["date", "open", "high", "low", "close", "volume"]].dropna().copy()
                            df_new["date"] = pd.to_datetime(df_new["date"], errors="coerce").dt.normalize()
                            df_new = df_new.dropna(subset=["date"]).sort_values("date").reset_index(drop=True)

                            merged = pd.concat([cached, df_new], ignore_index=True)
                            merged["date"] = pd.to_datetime(merged["date"], errors="coerce").dt.normalize()
                            merged = merged.dropna(subset=["date"]).sort_values("date")
                            merged = merged.drop_duplicates(subset=["date"], keep="last").reset_index(drop=True)

                            # Keep a safe upper bound for runtime.
                            if len(merged) > 2600:
                                merged = merged.tail(2600).copy()

                            if cache_path is not None:
                                try:
                                    merged[["date", "open", "high", "low", "close", "volume"]].to_csv(cache_path, index=False)
                                except Exception:
                                    pass

                            return merged
        except Exception:
            cached = None

    if source_norm == "alphavantage":
        return cached
    if yf is None:
        return cached
    df = yf.download(symbol, period=period, interval="1d", auto_adjust=False, progress=False)
    if df is None or df.empty:
        return cached

    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [c[0] for c in df.columns]

    needed = {"Open", "High", "Low", "Close", "Volume"}
    if not needed.issubset(set(df.columns)):
        return None

    df = df.reset_index().rename(
        columns={"Date": "date", "Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "volume"}
    )
    df = df[["date", "open", "high", "low", "close", "volume"]].dropna().copy()

    # Keep a safe upper bound for runtime.
    if len(df) > 2600:
        df = df.tail(2600).copy()

    if cache_path is not None:
        try:
            # Always write the normalized df with standard columns
            df[["date", "open", "high", "low", "close", "volume"]].to_csv(cache_path, index=False)
        except Exception:
            pass

    return df


def _true_range(df: pd.DataFrame) -> pd.Series:
    prev_close = df["close"].shift(1)
    tr1 = df["high"] - df["low"]
    tr2 = (df["high"] - prev_close).abs()
    tr3 = (df["low"] - prev_close).abs()
    return pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)


def _atr_pct(df: pd.DataFrame, window: int) -> float:
    if len(df) < window + 2:
        return float("nan")
    tr = _true_range(df)
    atr = tr.rolling(window).mean().iloc[-1]
    close = df["close"].iloc[-1]
    if close == 0 or pd.isna(atr):
        return float("nan")
    return float(atr / close)


def _adv(df: pd.DataFrame, window: int) -> float:
    if len(df) < window:
        return float("nan")
    return float(df["volume"].tail(window).mean())


def _return_pct(df: pd.DataFrame, bars: int) -> float:
    if df is None or df.empty or len(df) < bars + 1:
        return float("nan")
    a = float(df["close"].iloc[-(bars + 1)])
    b = float(df["close"].iloc[-1])
    if a == 0 or math.isnan(a) or math.isnan(b):
        return float("nan")
    return float((b / a) - 1.0)


def _travel_pct(df: pd.DataFrame, bars: int) -> float:
    if df is None or df.empty or len(df) < bars:
        return float("nan")
    recent = df.tail(bars)
    hi = float(recent["high"].max())
    lo = float(recent["low"].min())
    last = float(df["close"].iloc[-1])
    if last == 0 or math.isnan(hi) or math.isnan(lo) or math.isnan(last):
        return float("nan")
    return float((hi - lo) / last)


def _vol_persistence(df: pd.DataFrame, adv: float, bars: int) -> float:
    if df is None or df.empty or len(df) < bars or math.isnan(adv) or adv <= 0:
        return float("nan")
    recent = df.tail(bars)
    thresh = 0.7 * float(adv)
    ok = (recent["volume"].astype(float) >= thresh).fillna(False)
    return float(ok.mean())


def _anchored_vwap_dist_pct(df: pd.DataFrame, anchor: str) -> float:
    if len(df) < 5 or anchor == "none":
        return float("nan")

    tp = (df["high"] + df["low"] + df["close"]) / 3.0
    v = df["volume"].astype(float)
    num = (tp * v).cumsum()
    den = v.cumsum().replace(0, np.nan)
    avwap = (num / den).iloc[-1]
    last = df["close"].iloc[-1]
    if avwap == 0 or pd.isna(avwap):
        return float("nan")
    return float((last - avwap) / avwap)

# Helper to compute AVWAP distance from an explicit anchor date
def _anchored_vwap_dist_pct_from_date(df: pd.DataFrame, anchor_date: Optional[pd.Timestamp]) -> float:
    if df is None or df.empty or anchor_date is None:
        return float("nan")
    try:
        ad = pd.to_datetime(anchor_date, errors="coerce").normalize()
    except Exception:
        return float("nan")
    if pd.isna(ad):
        return float("nan")

    d = df.copy()
    if "date" not in d.columns:
        return float("nan")
    d["date"] = pd.to_datetime(d["date"], errors="coerce").dt.normalize()
    d = d.dropna(subset=["date"]).sort_values("date").reset_index(drop=True)

    sub = d[d["date"] >= ad].copy()
    if sub.empty or len(sub) < 5:
        return float("nan")

    tp = (sub["high"] + sub["low"] + sub["close"]) / 3.0
    v = sub["volume"].astype(float)
    num = (tp * v).cumsum()
    den = v.cumsum().replace(0, np.nan)
    avwap = (num / den).iloc[-1]
    last = sub["close"].iloc[-1]
    if avwap == 0 or pd.isna(avwap):
        return float("nan")
    return float((last - avwap) / avwap)


def _compression_score(df: pd.DataFrame, window: int, atr_window: int) -> float:
    if len(df) < max(window, atr_window) + 2:
        return float("nan")

    recent = df.tail(window)
    rng = float(recent["high"].max() - recent["low"].min())
    tr = _true_range(df)
    atr = float(tr.rolling(atr_window).mean().iloc[-1])
    if atr <= 0 or math.isnan(atr):
        return float("nan")

    ratio = rng / atr
    score = 100.0 - 30.0 * max(0.0, ratio - 0.5)
    return float(np.clip(score, 0.0, 100.0))


def _absorption_count(df: pd.DataFrame, window: int) -> int:
    if len(df) < window + 2:
        return 0

    recent = df.tail(window).copy()
    rng = (recent["high"] - recent["low"]).replace(0, np.nan)
    vol = recent["volume"].replace(0, np.nan)

    vol_z = (vol - vol.mean()) / (vol.std(ddof=0) + 1e-9)
    rng_z = (rng - rng.mean()) / (rng.std(ddof=0) + 1e-9)

    flags = (vol_z >= 1.5) & (rng_z <= -1.0)
    return int(flags.fillna(False).sum())


def _pattern_score(adv: float, atr_pct: float, compression: float, vwap_dist_pct: float, absorption: int) -> float:
    parts: List[float] = []

    if not math.isnan(adv) and adv > 0:
        liq = np.clip((math.log10(adv) - 5.5) / 2.0, 0.0, 1.0)  # 10^5.5..10^7.5
    else:
        liq = 0.0
    parts.append(35.0 * float(liq))

    if not math.isnan(atr_pct):
        x = float(atr_pct)
        peak, left, right = 0.06, 0.015, 0.12
        if x <= 0:
            atrs = 0.0
        elif x < peak:
            atrs = (x - left) / (peak - left)
        else:
            atrs = (right - x) / (right - peak)
        atrs = float(np.clip(atrs, 0.0, 1.0))
    else:
        atrs = 0.0
    parts.append(25.0 * atrs)

    comp = 0.0 if math.isnan(compression) else float(np.clip(compression / 100.0, 0.0, 1.0))
    parts.append(25.0 * comp)

    if math.isnan(vwap_dist_pct):
        v = 0.0
    else:
        v = 1.0 - min(1.0, abs(float(vwap_dist_pct)) / 0.03)
    parts.append(10.0 * v)

    a = float(np.clip(absorption / 5.0, 0.0, 1.0))
    parts.append(5.0 * a)

    return float(sum(parts))


def _latent_pressure_score(
    ret_60d: float,
    travel_60d: float,
    vol_persist: float,
    compression: float,
    absorption: int,
    lane_b_ret60_max: float,
    min_travel_60d: float,
    min_vol_persist: float,
) -> float:
    """Score 'Lane B' style setups: pressure without price expansion.

    This is intentionally NOT a momentum score. It rewards:
      - compression
      - volume persistence
      - absorption events
      - enough 60d travel to move (capability)
    And it penalizes large absolute 60d returns (already moved / already repriced).
    """

    # Normalize safely
    comp = 0.0 if math.isnan(compression) else float(np.clip(compression / 100.0, 0.0, 1.0))

    if math.isnan(vol_persist):
        vp = 0.0
    else:
        # map min_vol_persist..1.0 -> 0..1
        denom = max(1e-9, 1.0 - float(min_vol_persist))
        vp = float(np.clip((float(vol_persist) - float(min_vol_persist)) / denom, 0.0, 1.0))

    ab = float(np.clip(float(absorption) / 3.0, 0.0, 1.0))

    if math.isnan(travel_60d):
        tr = 0.0
    else:
        # capability: min_travel_60d..1.0 -> 0..1 (cap)
        denom = max(1e-9, 1.0 - float(min_travel_60d))
        tr = float(np.clip((float(travel_60d) - float(min_travel_60d)) / denom, 0.0, 1.0))

    if math.isnan(ret_60d):
        rp = 0.0
    else:
        # penalty: closer to 0 return is better; beyond lane_b_ret60_max gets 0
        rp = 1.0 - float(np.clip(abs(float(ret_60d)) / max(1e-9, float(lane_b_ret60_max)), 0.0, 1.0))

    # Weighted sum (0..100)
    return float(100.0 * (0.35 * comp + 0.30 * vp + 0.20 * ab + 0.15 * tr) * (0.50 + 0.50 * rp))


def main() -> int:
    args = parse_args()

    in_csv = Path(args.in_csv)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    cache_dir = Path(args.cache_dir) if args.cache_dir else None
    source_order = _parse_source_order(args.source_order)
    if args.verbose and args.asof_date:
        print(f"As-of date: {args.asof_date}")
    if args.verbose and cache_dir is not None:
        print(f"Cache dir: {cache_dir}")

    inp = pd.read_csv(in_csv)
    upstream_tcol = "issueSymbolIdentifier" if "issueSymbolIdentifier" in inp.columns else ("ticker" if "ticker" in inp.columns else "")
    upstream_meta = pd.DataFrame()
    if upstream_tcol:
        upstream = inp.copy()
        upstream["ticker"] = upstream[upstream_tcol].astype(str).map(_clean_ticker)
        carry_cols = [
            "week",
            "issueSymbolIdentifier",
            "ats_weekly_shares",
            "ats_weekly_trades",
            "avg_trade_size",
            "venue_count",
            "hist_mean",
            "hist_std_raw",
            "hist_std",
            "ats_conf",
            "ats_tier_used",
            "z_score",
            "percentile",
            "is_z_anomaly",
            "is_pct_anomaly",
            "insti_score",
            "signal_strength",
            "rv_score",
            "rv_long",
            "rv_short",
            "flow_state",
            "direction_bias",
            "part_score",
            "part_slope",
            "adv_usd20_prev",
            "market_cap",
            "atr20_pct",
            "relvol20",
            "relvol63",
            "week_rel_vol12",
            "week_z12",
            "wp4",
            "rank",
            "adv_usd",
            "capability",
            "step2_pass",
            "pass_adv",
            "pass_atr",
            "pass_eff",
            "pass_capability",
        ]
        keep_cols = ["ticker"] + [c for c in carry_cols if c in upstream.columns]
        upstream_meta = upstream[keep_cols].drop_duplicates(subset=["ticker"], keep="first")

    if "issueSymbolIdentifier" in inp.columns:
        tickers = inp["issueSymbolIdentifier"].astype(str).tolist()
    elif "ticker" in inp.columns:
        tickers = inp["ticker"].astype(str).tolist()
    else:
        raise SystemExit(f"Input CSV missing ticker column. Columns: {list(inp.columns)}")

    tickers = [_clean_ticker(t) for t in tickers if str(t).strip()]

    # Optional: if Step 1 provided anomaly week end dates, carry them forward.
    anomaly_map: Dict[str, pd.Timestamp] = {}
    if "anomaly_week_end_date" in inp.columns:
        try:
            tmp = inp[["ticker", "anomaly_week_end_date"]].copy() if "ticker" in inp.columns else inp[["issueSymbolIdentifier", "anomaly_week_end_date"]].copy()
            tcol = "ticker" if "ticker" in tmp.columns else "issueSymbolIdentifier"
            tmp[tcol] = tmp[tcol].astype(str).map(_clean_ticker)
            tmp["anomaly_week_end_date"] = pd.to_datetime(tmp["anomaly_week_end_date"], errors="coerce").dt.normalize()
            tmp = tmp.dropna(subset=[tcol, "anomaly_week_end_date"])
            # If duplicates, keep the most recent anomaly date.
            tmp = tmp.sort_values("anomaly_week_end_date").drop_duplicates(subset=[tcol], keep="last")
            anomaly_map = dict(zip(tmp[tcol].tolist(), tmp["anomaly_week_end_date"].tolist()))
        except Exception:
            anomaly_map = {}

    rows: List[Dict[str, object]] = []
    failures: List[Tuple[str, str]] = []

    if args.verbose:
        print(f"Universe: {len(tickers)} tickers")

    def _process_one(inp: Tuple[int, str]) -> Tuple[Optional[Dict[str, object]], Optional[Tuple[str, str]]]:
        i, t = inp
        sym = _to_yahoo_symbol(t)
        try:
            df = _download_yahoo_daily(
                sym,
                source=args.source,
                lookback_days=args.lookback_days,
                cache_dir=cache_dir,
                cache_fresh_days=int(args.cache_fresh_days),
                refresh_buffer_bdays=int(args.refresh_buffer_bdays),
                ticker_hint=t,
                source_order=source_order,
            )
            df = _apply_asof(df, args.asof_date)
            if args.verbose and args.asof_date and df is not None and not df.empty:
                ld = str(pd.to_datetime(df["date"].iloc[-1]).date())
                if ld > args.asof_date:
                    print(f"WARN {t}: last_date {ld} exceeds asof_date {args.asof_date} (check date parsing)")
            if df is None or df.empty:
                raise ValueError("No OHLCV rows after as-of truncation")

            adv = _adv(df, args.adv_window)
            atr_pct = _atr_pct(df, args.atr_window)

            ret_20d = _return_pct(df, 20)
            ret_60d = _return_pct(df, args.travel_window)
            travel_60d = _travel_pct(df, args.travel_window)
            vol_persist = _vol_persistence(df, adv, args.travel_window)

            # Lane logic
            # Lane A: already expanded (momentum / post-move)
            # Lane B: latent (pressure exists but price has NOT expanded yet)
            lane = "MID"

            lane_b_min = float(args.lane_b_ret60_min)
            if math.isnan(lane_b_min):
                lane_b_min = -float(args.lane_b_ret60_max)

            if (not math.isnan(ret_60d)) and (ret_60d >= args.lane_a_ret60_min):
                lane = "A_EXPANDED"
            elif (not math.isnan(ret_60d)) and (lane_b_min <= ret_60d <= args.lane_b_ret60_max):
                # Guard: if it's already strongly up but not above lane-a-ret60-min, keep it MID
                if ret_60d <= float(args.lane_mid_max_ret60):
                    lane = "B_LATENT"
                else:
                    lane = "MID"
            else:
                lane = "MID"

            # Capability guards for Lane B (filter out dead names)
            pass_travel = (not math.isnan(travel_60d)) and (travel_60d >= args.min_travel_60d)
            pass_persist = (not math.isnan(vol_persist)) and (vol_persist >= args.min_vol_persist)
            latent_ok = bool(lane == "B_LATENT" and pass_travel and pass_persist)

            vwap_dist = _anchored_vwap_dist_pct(df, args.anchor)
            # Explicit bias anchor metadata (prevents silent anchor drift across steps)
            bias_anchor_date = ""
            bias_anchor_type = ""
            if args.anchor != "none" and df is not None and not df.empty and "date" in df.columns:
                bias_anchor_date = str(pd.to_datetime(df["date"].iloc[0]).date())
                bias_anchor_type = "sample_start_avwap"

            # Optional anomaly-anchored AVWAP distance (only if Step 1 provided anomaly_week_end_date)
            anomaly_week_end = anomaly_map.get(t)
            anomaly_vwap_dist = _anchored_vwap_dist_pct_from_date(df, anomaly_week_end) if anomaly_week_end is not None else float("nan")
            anomaly_anchor_date_used = "" if anomaly_week_end is None else str(pd.to_datetime(anomaly_week_end).date())
            compression = _compression_score(df, args.compression_window, args.atr_window)
            absorption = _absorption_count(df, args.absorption_window)
            score = _pattern_score(adv, atr_pct, compression, vwap_dist, absorption)

            latent_score = _latent_pressure_score(
                ret_60d=ret_60d,
                travel_60d=travel_60d,
                vol_persist=vol_persist,
                compression=compression,
                absorption=absorption,
                lane_b_ret60_max=args.lane_b_ret60_max,
                min_travel_60d=args.min_travel_60d,
                min_vol_persist=args.min_vol_persist,
            )

            # Unified rank score depending on lane: Lane B uses latent pressure, others use pattern.
            if lane == "B_LATENT":
                rank_score = 0.75 * latent_score + 0.25 * score
            else:
                rank_score = score

            bias = "NEUTRAL"
            if not math.isnan(vwap_dist):
                bias = "BULL" if vwap_dist >= 0 else "BEAR"

            row = {
                "ticker": t,
                "yahoo_symbol": sym,
                "bars": int(len(df)),
                "last_date": str(pd.to_datetime(df["date"].iloc[-1]).date()),
                "first_date": str(pd.to_datetime(df["date"].iloc[0]).date()),
                "asof_date_used": args.asof_date if args.asof_date else "",
                "bias_anchor_date": bias_anchor_date,
                "bias_anchor_type": bias_anchor_type,
                "bias_avwap_dist_pct": vwap_dist,
                "anomaly_week_end_date": anomaly_anchor_date_used,
                "anomaly_avwap_dist_pct": anomaly_vwap_dist,
                "ret_20d": ret_20d,
                "ret_60d": ret_60d,
                "travel_60d": travel_60d,
                "vol_persist_60d": vol_persist,
                "lane": lane,
                "latent_ok": int(latent_ok),
                "adv": adv,
                "atr_pct": atr_pct,
                "vwap_dist_pct": vwap_dist,
                "compression_score": compression,
                "absorption_count": absorption,
                "behavior_bias": bias,
                "pattern_score": score,
                "latent_score": latent_score,
                "rank_score": rank_score,
            }
            return row, None

        except Exception as e:
            msg = f"{type(e).__name__}: {e}"
            if args.verbose and i <= 25:
                print(f"FAIL {t} -> {sym}: {msg}")
            return None, (t, msg)

        finally:
            if args.pause_sec and args.pause_sec > 0:
                time.sleep(args.pause_sec)

    work = list(enumerate(tickers, start=1))
    workers = max(1, int(args.workers))
    if workers == 1:
        iterator = map(_process_one, work)
    else:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            iterator = ex.map(_process_one, work)
            for row, fail in iterator:
                if row is not None:
                    rows.append(row)
                if fail is not None:
                    failures.append(fail)
        iterator = None

    if iterator is not None:
        for row, fail in iterator:
            if row is not None:
                rows.append(row)
            if fail is not None:
                failures.append(fail)

    out = pd.DataFrame(rows)
    if not out.empty and not upstream_meta.empty:
        out["ticker"] = out["ticker"].astype(str).map(_clean_ticker)
        merge_cols = [c for c in upstream_meta.columns if (c == "ticker") or (c not in out.columns)]
        out = out.merge(upstream_meta[merge_cols], on="ticker", how="left")
    out_path_all = out_dir / f"step3_metrics_{in_csv.stem}.csv"
    out_path_ranked = out_dir / f"step3_ranked_{in_csv.stem}.csv"

    if out.empty:
        out.to_csv(out_path_all, index=False)
        out.to_csv(out_path_ranked, index=False)
        print(f"Universe: {len(tickers)} tickers")
        print("Downloaded: 0 tickers")
        print(f"Metrics written: {out_path_all}")
        print(f"Ranked written:  {out_path_ranked}")
        if failures:
            print("Example failures:")
            for t, msg in failures[:10]:
                print(f"  {t}: {msg}")
        return 0

    # Ranking
    # - rank-mode=pattern: legacy behavior (pattern_score)
    # - rank-mode=lanes: group by Lane B/MID/Lane A, then rank within lane

    if args.rank_mode == "pattern":
        sort_cols = ["pattern_score", "compression_score", "adv"]
        sort_cols = [c for c in sort_cols if c in out.columns]
        out = out.sort_values(sort_cols, ascending=[False, False, False]).reset_index(drop=True)
    else:
        lane_priority = {"B_LATENT": 0, "MID": 1, "A_EXPANDED": 2}
        out["lane_priority"] = out["lane"].map(lane_priority).fillna(1).astype(int)

        # Lane-first ranking:
        # 1) Lane B first, but only elevate those that pass capability (latent_ok)
        # 2) then MID
        # 3) then Lane A
        out = out.sort_values(
            [
                "lane_priority",
                "latent_ok",
                "rank_score",
                "latent_score",
                "pattern_score",
                "compression_score",
                "adv",
            ],
            ascending=[True, False, False, False, False, False, False],
        ).reset_index(drop=True)

    # Write outputs
    out.to_csv(out_path_all, index=False)
    out.to_csv(out_path_ranked, index=False)

    # Also write lane-specific ranked files for easy inspection
    try:
        lane_files = {
            "B_LATENT": out_dir / f"step3_ranked_latent_{in_csv.stem}.csv",
            "MID": out_dir / f"step3_ranked_mid_{in_csv.stem}.csv",
            "A_EXPANDED": out_dir / f"step3_ranked_expanded_{in_csv.stem}.csv",
        }
        for lane, pth in lane_files.items():
            sub = out[out["lane"] == lane].copy()
            if not sub.empty:
                if args.rank_mode == "pattern":
                    sub = sub.sort_values(["pattern_score"], ascending=[False]).reset_index(drop=True)
                else:
                    # within-lane ranking
                    sub = sub.sort_values(
                        ["latent_ok", "rank_score", "latent_score", "pattern_score"],
                        ascending=[False, False, False, False],
                    ).reset_index(drop=True)
            sub.to_csv(pth, index=False)
    except Exception:
        # lane file writing is best-effort
        pass

    # Print a quick sanity table to the terminal so you can spot-check calculations
    n = int(args.show_top) if args.show_top is not None else 0
    if n > 0:
        cols = [
            "ticker",
            "last_date",
            "first_date",
            "lane",
            "latent_ok",
            "latent_score",
            "rank_score",
            "pattern_score",
            "ret_60d",
            "travel_60d",
            "vol_persist_60d",
            "adv",
            "atr_pct",
            "vwap_dist_pct",
            "compression_score",
            "absorption_count",
            "behavior_bias",
        ]
        cols = [c for c in cols if c in out.columns]
        print("\nTop candidates (spot-check):")
        print(out[cols].head(n).to_string(index=False))

    print(f"Universe: {len(tickers)} tickers")
    print(f"Downloaded: {len(out)} tickers")
    print(f"Failures: {len(failures)}")
    print(f"Metrics written: {out_path_all}")
    print(f"Ranked written:  {out_path_ranked}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
