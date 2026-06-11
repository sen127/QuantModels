#!/usr/bin/env python3
"""STEP 4: Market regime filter (don’t fight the tape)

Goal
- Produce a simple, robust market regime label for the current run date.
- Use free public data only.

Inputs (default)
- SPY daily OHLCV (proxy for US equity tape)
- Optional: VIX (volatility proxy)

Outputs
- step4_market_regime_<asof>.csv (single-row CSV)
  Includes: regime label, regime_score (0-100), risk_mult (position sizing multiplier)

Regime logic (v2)
- Trend score from SPY vs short/medium SMAs
- Vol score from VIX level and its short MA (if available)
- Risk-on score from simple cross-asset/breadth proxies (optional):
  - Small-caps vs large (IWM/SPY ratio trend)
  - Credit vs duration (HYG/TLT ratio trend)
- Final regime label: BULL / NEUTRAL / BEAR
- regime_score: normalized 0..100 for easy thresholds
- risk_mult: recommended sizing multiplier derived from regime_score

Notes
- Intentionally simple and deterministic. Free public data only.
- Use Step 7 to apply risk_mult (sizing), not Step 5 to change signals.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd
import requests

try:
    import yaml  # type: ignore
except Exception:
    yaml = None

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
try:
    from utilities.env_loader import load_env
except Exception:
    load_env = None
try:
    from utilities.rate_limiter import limiter_from_env
except Exception:
    limiter_from_env = None
try:
    from utilities.alpha_vantage import fetch_daily as av_fetch_daily, fetch_news_sentiment as av_fetch_news
except Exception:
    av_fetch_daily = None
    av_fetch_news = None
try:
    from utilities.tiingo import fetch_daily as tiingo_fetch_daily
except Exception:
    tiingo_fetch_daily = None
try:
    from utilities.data_access.market_index_daily import get_market_index_series
except Exception:
    get_market_index_series = None

if load_env is not None:
    load_env()


def _tiingo_rate_limit() -> None:
    pass # utility handles it


def _alphavantage_download(symbol: str, lookback_days: int, pause_sec: float, verbose: bool) -> pd.DataFrame:
    if av_fetch_daily is None:
        raise RuntimeError("alpha_vantage helper missing")
    df = av_fetch_daily(str(symbol).strip().upper(), outputsize="full")
    df = df.rename(
        columns={
            "open": "Open",
            "high": "High",
            "low": "Low",
            "close": "Close",
            "adjusted_close": "Adj Close",
            "volume": "Volume",
        }
    )
    df = df.reset_index().rename(columns={"index": "Date"})
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    df = df.dropna(subset=["Date"]).sort_values("Date").set_index("Date")
    keep = [c for c in ["Open", "High", "Low", "Close", "Adj Close", "Volume"] if c in df.columns]
    df = df[keep].copy()
    df = df.tail(int(lookback_days) + 50)
    if pause_sec and pause_sec > 0:
        time.sleep(pause_sec)
    if df.empty:
        raise ValueError(f"No data returned for symbol {symbol}")
    return df


@dataclass
class Params:
    out_dir: Path
    lookback_days: int
    source: str
    source_order: list[str]
    config_yaml: str
    pause_sec: float
    verbose: bool

    spy_symbol: str
    vix_symbol: str

    sma_fast: int
    sma_slow: int
    vix_sma: int

    vix_high: float
    vix_low: float

    asof_date: str
    max_stale_bdays: int

    # Optional extra proxies (risk-on / breadth)
    iwm_symbol: str
    tlt_symbol: str
    hyg_symbol: str

    ratio_sma: int

    # Risk multiplier thresholds (score-based)
    score_bull: float
    score_neutral: float
    score_caution: float

    # Caching controls
    cache_dir: Path
    cache_fresh_bdays: int

    tickers: str = ""


def parse_args() -> Params:
    ap = argparse.ArgumentParser()

    ap.add_argument("--out-dir", type=str, required=True)
    ap.add_argument("--tickers", type=str, default="", help="Comma-separated tickers for news sentiment.")
    ap.add_argument("--cache-dir", type=str, default="", help="Deprecated (filesystem market index cache disabled).")
    ap.add_argument("--cache-fresh-bdays", type=int, default=1, help="Reuse cached market proxy data if it is within this many business days of the reference date.")
    ap.add_argument("--lookback-days", type=int, default=365)

    ap.add_argument(
        "--asof-date",
        type=str,
        default="",
        help="If set (YYYY-MM-DD), compute regime using data up to and including this date.",
    )
    ap.add_argument(
        "--max-stale-bdays",
        type=int,
        default=1,
        help="Warn if market data is older than this many business days (LIVE: vs today, BACKTEST: vs asof-date).",
    )

    ap.add_argument(
        "--source",
        type=str,
        default="alphavantage",
        choices=["alphavantage", "yahoo"],
        help="Data source for market proxies (primary alphavantage).",
    )
    ap.add_argument(
        "--config-yaml",
        type=str,
        default="",
        help="Optional path to config.yaml (defaults to HoneyDew/config/config.yaml) used to load Tiingo API key.",
    )
    ap.add_argument(
        "--source-order",
        type=str,
        default="cache,db,vendor",
        help="Comma-separated source order for shared accessor: cache,db,vendor",
    )
    ap.add_argument("--pause-sec", type=float, default=0.0)
    ap.add_argument("--verbose", action="store_true")

    ap.add_argument("--spy", type=str, default="SPY")
    ap.add_argument("--vix", type=str, default="^VIX")

    ap.add_argument("--iwm", type=str, default="IWM", help="Small-cap proxy (risk-on).")
    ap.add_argument("--tlt", type=str, default="TLT", help="Duration proxy (risk-off).")
    ap.add_argument("--hyg", type=str, default="HYG", help="Credit proxy (risk-on).")

    ap.add_argument("--sma-fast", type=int, default=20)
    ap.add_argument("--sma-slow", type=int, default=50)
    ap.add_argument("--vix-sma", type=int, default=20)

    ap.add_argument("--ratio-sma", type=int, default=50, help="SMA window for ratio trends (IWM/SPY, HYG/TLT).")

    # crude but effective boundaries; tune later
    ap.add_argument("--vix-low", type=float, default=16.0)
    ap.add_argument("--vix-high", type=float, default=22.0)

    ap.add_argument("--score-bull", type=float, default=70.0, help="Score threshold for bullish sizing.")
    ap.add_argument("--score-neutral", type=float, default=50.0, help="Score threshold for normal sizing.")
    ap.add_argument("--score-caution", type=float, default=35.0, help="Score threshold for reduced sizing.")

    args = ap.parse_args()
    src_order_raw = [x.strip().lower() for x in str(args.source_order).split(",") if x.strip()]
    src_order = [x for x in src_order_raw if x in {"cache", "db", "vendor"}]
    if not src_order:
        src_order = ["cache", "db", "vendor"]

    return Params(
        out_dir=Path(args.out_dir),
        lookback_days=int(args.lookback_days),
        source=str(args.source),
        source_order=src_order,
        config_yaml=str(args.config_yaml),
        pause_sec=float(args.pause_sec),
        verbose=bool(args.verbose),
        spy_symbol=str(args.spy),
        vix_symbol=str(args.vix),
        sma_fast=int(args.sma_fast),
        sma_slow=int(args.sma_slow),
        vix_sma=int(args.vix_sma),
        vix_high=float(args.vix_high),
        vix_low=float(args.vix_low),
        asof_date=str(args.asof_date).strip(),
        max_stale_bdays=int(args.max_stale_bdays),
        iwm_symbol=str(args.iwm),
        tlt_symbol=str(args.tlt),
        hyg_symbol=str(args.hyg),
        ratio_sma=int(args.ratio_sma),
        score_bull=float(args.score_bull),
        score_neutral=float(args.score_neutral),
        score_caution=float(args.score_caution),
        cache_dir=Path(args.cache_dir) if str(args.cache_dir).strip() else Path(),
        cache_fresh_bdays=int(args.cache_fresh_bdays),
        tickers=str(args.tickers).strip(),
    )
def _to_naive_utc(ts: pd.Timestamp) -> pd.Timestamp:
    """Return tz-naive timestamp normalized to date, using UTC basis if tz-aware."""
    t = pd.to_datetime(ts)
    if getattr(t, "tzinfo", None) is not None:
        # Convert to UTC then drop tz
        t = t.tz_convert("UTC").tz_localize(None)
    return t.normalize()


def _normalize_yf_index(df: pd.DataFrame) -> pd.DataFrame:
    """Ensure yfinance data has tz-naive DatetimeIndex."""
    if df is None or df.empty:
        return df
    d = df.copy()
    idx = pd.to_datetime(d.index)
    # If tz-aware, convert to UTC and drop tz
    if getattr(idx, "tz", None) is not None:
        idx = idx.tz_convert("UTC").tz_localize(None)
    d.index = idx
    return d


def _market_cache_paths(cache_dir: Path, symbol: str) -> tuple[Path, Path]:
    safe = symbol.replace("^", "").replace("/", "_")
    parquet_path = cache_dir / f"ohlcv_{safe}.parquet"
    csv_path = cache_dir / f"ohlcv_{safe}.csv"
    return parquet_path, csv_path


def _read_market_cache(path: Path) -> pd.DataFrame:
    if path.suffix.lower() in {".parquet", ".pq"}:
        df = pd.read_parquet(path)
    else:
        df = pd.read_csv(path)
    if "date" not in df.columns:
        raise ValueError("cache missing 'date' column")
    df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values("date").set_index("date")
    return df


def _write_market_cache(path: Path, df: pd.DataFrame) -> None:
    out = df.copy()
    out = _normalize_yf_index(out)
    out = out.reset_index().rename(columns={"index": "date"})
    # yfinance index name is usually 'Date'; handle both
    if "Date" in out.columns and "date" not in out.columns:
        out = out.rename(columns={"Date": "date"})
    if "date" not in out.columns:
        # fallback
        out = out.rename(columns={out.columns[0]: "date"})
    if path.suffix.lower() in {".parquet", ".pq"}:
        try:
            out.to_parquet(path, index=False, compression="zstd")
            return
        except Exception:
            fallback = path.with_suffix(".csv")
            out.to_csv(fallback, index=False)
    else:
        out.to_csv(path, index=False)


def _write_market_meta(cache_dir: Path, symbol: str, source: str) -> None:
    safe = symbol.replace("^", "").replace("/", "_")
    meta_path = cache_dir / f"ohlcv_{safe}.meta.json"
    payload = {
        "symbol": symbol,
        "source": source,
        "updated_at_utc": pd.Timestamp.now(tz="UTC").isoformat(),
    }
    try:
        meta_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except Exception:
        pass


def _default_config_yaml() -> Path:
    # scripts/ -> HoneyDew/ ; config/config.yaml
    return Path(__file__).resolve().parents[1] / "config" / "config.yaml"


def _load_tiingo_api_key(config_path: Path) -> str | None:
    """Load Tiingo API key from HoneyDew config YAML.

    Supported shapes:
      - tiingo: { api_key: "..." }
      - tiingo_api_key: "..."
      - tiingo: { token: "..." }

    Returns None if file missing or key not found.
    """
    try:
        from utilities.tiingo import get_token
        env_key = get_token()
        if env_key:
            return env_key
    except Exception:
        pass

    try:
        if not config_path.exists():
            return None
        text = config_path.read_text(encoding="utf-8")
    except Exception:
        return None

    if yaml is not None:
        try:
            obj = yaml.safe_load(text) or {}
            if isinstance(obj, dict):
                t = obj.get("tiingo")
                if isinstance(t, dict):
                    v = t.get("api_key") or t.get("token")
                    if isinstance(v, str) and v.strip():
                        return v.strip()
                v2 = obj.get("tiingo_api_key")
                if isinstance(v2, str) and v2.strip():
                    return v2.strip()
        except Exception:
            pass

    # Minimal fallback parse (handles top-level or nested tiingo: api_key)
    lines = text.splitlines()
    in_tiingo = False
    tiingo_indent = None
    for line in lines:
        raw = line.rstrip("\n")
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if s.lower().startswith("tiingo_api_key") and ":" in s:
            return s.split(":", 1)[1].strip().strip('"').strip("'")
        if s.lower().startswith("tiingo:") and s.endswith(":"):
            in_tiingo = True
            tiingo_indent = len(raw) - len(raw.lstrip(" "))
            continue
        if in_tiingo:
            indent = len(raw) - len(raw.lstrip(" "))
            if tiingo_indent is not None and indent <= tiingo_indent:
                in_tiingo = False
                tiingo_indent = None
                continue
            if ":" in s:
                key, val = s.split(":", 1)
                key = key.strip().lower()
                if key in {"api_key", "token"}:
                    v = val.strip().strip('"').strip("'")
                    if v:
                        return v
    return None


def _tiingo_download(symbol: str, lookback_days: int, pause_sec: float, verbose: bool, api_key: str) -> pd.DataFrame:
    """Download daily OHLCV via Tiingo.

    Returns dataframe with columns: Open, High, Low, Close, Adj Close, Volume
    Index is tz-naive DatetimeIndex.
    """
    if tiingo_fetch_daily is None:
        raise RuntimeError("utilities.tiingo helper missing")

    # Match Step 3 style period buckets and translate to a start date.
    if lookback_days <= 120:
        days = 200
    elif lookback_days <= 400:
        days = 450
    elif lookback_days <= 800:
        days = 900
    else:
        days = 2000

    end_dt = (pd.Timestamp.now(tz="UTC").normalize() + pd.Timedelta(days=1)).date().isoformat()
    start_dt = (pd.Timestamp.now(tz="UTC").normalize() - pd.Timedelta(days=days)).date().isoformat()

    if verbose:
        print(f"Downloading {symbol} from Tiingo (start={start_dt})")

    df = tiingo_fetch_daily(
        symbol,
        start_date=start_dt,
        end_date=end_dt,
        token=api_key
    )
    
    if df.empty:
        raise ValueError(f"No data returned for symbol {symbol}")

    # utilities.tiingo returns: date, open, high, low, close, volume, adj_close...
    col_map = {
        "open": "Open",
        "high": "High",
        "low": "Low",
        "close": "Close",
        "adj_close": "Adj Close",
        "volume": "Volume",
    }
    df = df.rename(columns={k: v for k, v in col_map.items() if k in df.columns})

    # Some tickers may not include Adj Close; backfill with Close
    if "Adj Close" not in df.columns and "Close" in df.columns:
        df["Adj Close"] = df["Close"]

    need = ["Open", "High", "Low", "Close", "Adj Close", "Volume"]
    missing = [c for c in need if c not in df.columns]
    if missing:
        raise ValueError(f"Tiingo missing required fields {missing}. Columns: {list(df.columns)}")

    df["Date"] = pd.to_datetime(df["date"], errors="coerce")
    df = df.dropna(subset=["Date"]).sort_values("Date")
    df = df.set_index("Date")
    df = _normalize_yf_index(df)

    # Keep only last N trading days, with padding
    df = df.tail(int(lookback_days) + 50)

    if pause_sec and pause_sec > 0:
        time.sleep(pause_sec)

    return df[["Open", "High", "Low", "Close", "Adj Close", "Volume"]]


def _yahoo_download(symbol: str, lookback_days: int, pause_sec: float, verbose: bool) -> pd.DataFrame:
    """Download daily OHLCV via yfinance.

    Returns dataframe with columns: Open, High, Low, Close, Adj Close, Volume
    Index is DatetimeIndex.
    """
    import time

    try:
        import yfinance as yf
    except ImportError as e:
        raise ImportError(
            "yfinance is required for step4. Install with: pip install yfinance"
        ) from e

    # Match Step 3 style period buckets
    if lookback_days <= 120:
        period = "6mo"
    elif lookback_days <= 400:
        period = "1y"
    elif lookback_days <= 800:
        period = "2y"
    else:
        period = "5y"

    if verbose:
        print(f"Downloading {symbol} from Yahoo (period={period})")

    df = yf.download(
        tickers=symbol,
        period=period,
        interval="1d",
        auto_adjust=False,
        progress=False,
        threads=False,
    )

    df = _normalize_yf_index(df)

    if pause_sec and pause_sec > 0:
        time.sleep(pause_sec)

    if df is None or df.empty:
        raise ValueError(f"No data returned for symbol {symbol}")

    # Normalize columns for single symbol
    if isinstance(df.columns, pd.MultiIndex):
        # yfinance can return multiindex for multiple symbols; we request one
        df.columns = [c[0] for c in df.columns]

    keep = [c for c in ["Open", "High", "Low", "Close", "Adj Close", "Volume"] if c in df.columns]
    df = df[keep].copy()

    # Keep only last N trading days, with padding
    df = df.tail(int(lookback_days) + 50)

    return df


def load_market_proxy(
    symbol: str,
    lookback_days: int,
    pause_sec: float,
    verbose: bool,
    cache_dir: Path,
    cache_fresh_bdays: int,
    ref_dt: pd.Timestamp,
    source: str = "yahoo",
    tiingo_api_key: str | None = None,
) -> pd.DataFrame:
    """Load market proxy data with optional caching.

    Supports source in {alphavantage, yahoo, tiingo}. If Alpha Vantage/Tiingo fails, falls back to Yahoo.

    If cache_dir is provided, reuse cached data when it is fresh within cache_fresh_bdays business days
    relative to ref_dt. Otherwise download and overwrite cache.
    """

    # Determine period name (must match _yahoo_download)
    if lookback_days <= 120:
        period = "6mo"
    elif lookback_days <= 400:
        period = "1y"
    elif lookback_days <= 800:
        period = "2y"
    else:
        period = "5y"

    # Helper for actual download with fallback
    def _download_with_fallback() -> tuple[pd.DataFrame, str]:
        if source == "alphavantage":
            try:
                return _alphavantage_download(symbol, lookback_days, pause_sec, verbose), "alphavantage"
            except Exception as e:
                if verbose:
                    print(f"Alpha Vantage download failed for {symbol}, falling back to Yahoo: {type(e).__name__}: {e}")
                return _yahoo_download(symbol, lookback_days, pause_sec, verbose), "yahoo"
        if source == "tiingo":
            try:
                return _tiingo_download(symbol, lookback_days, pause_sec, verbose, api_key=tiingo_api_key), "tiingo"
            except Exception as e:
                if verbose:
                    print(f"Tiingo download failed for {symbol}, falling back to Yahoo: {type(e).__name__}: {e}")
                return _yahoo_download(symbol, lookback_days, pause_sec, verbose), "yahoo"
        return _yahoo_download(symbol, lookback_days, pause_sec, verbose), "yahoo"

    if cache_dir and str(cache_dir):
        parquet_path, csv_path = _market_cache_paths(cache_dir, symbol)
        cache_path = parquet_path if parquet_path.exists() else (csv_path if csv_path.exists() else parquet_path)
        if parquet_path.exists() or csv_path.exists():
            for cand in [parquet_path, csv_path]:
                if not cand.exists():
                    continue
                try:
                    cached = _read_market_cache(cand)
                    cached = _normalize_yf_index(cached)
                    last_dt = _to_naive_utc(pd.to_datetime(cached.index.max()))
                    stale_bdays = business_days_between(last_dt, _to_naive_utc(ref_dt))
                    if stale_bdays <= int(cache_fresh_bdays):
                        if verbose:
                            print(f"Cache hit for {symbol}: {cand} (stale_bdays={stale_bdays})")
                        return cached.tail(int(lookback_days) + 50)
                    else:
                        if verbose:
                            print(f"Cache stale for {symbol}: {cand} (stale_bdays={stale_bdays}), re-downloading")
                        break
                except Exception as e:
                    if verbose:
                        print(f"Cache read failed for {symbol} at {cand}, re-downloading: {type(e).__name__}: {e}")

        # Cache miss or stale
        df, used_source = _download_with_fallback()
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            _write_market_cache(cache_path, df)
            _write_market_meta(cache_dir, symbol, used_source)
            if verbose:
                print(f"Cache wrote for {symbol}: {cache_path}")
        except Exception as e:
            if verbose:
                print(f"Cache write failed for {symbol}: {type(e).__name__}: {e}")
        return df

    # No caching configured
    df, _ = _download_with_fallback()
    return df


def apply_asof_market(df: pd.DataFrame, asof_date: str) -> pd.DataFrame:
    """Filter market proxy dataframe to index <= asof_date (YYYY-MM-DD)."""
    if df is None or df.empty or not asof_date:
        return df
    try:
        a = pd.to_datetime(asof_date).normalize()
    except Exception:
        raise ValueError(f"Invalid --asof-date '{asof_date}'. Expected YYYY-MM-DD")
    d = df.copy()
    # df index is DatetimeIndex from yfinance
    d = _normalize_yf_index(d)
    d = d[d.index <= a].copy()
    return d


# Helper: business days between two dates
def business_days_between(d1: pd.Timestamp, d2: pd.Timestamp) -> int:
    """Number of business days between two dates (0 if same day)."""
    d1 = _to_naive_utc(d1)
    d2 = _to_naive_utc(d2)
    if d2 < d1:
        d1, d2 = d2, d1
    bdays = pd.bdate_range(d1, d2)
    return max(0, len(bdays) - 1)


def compute_regime(
    spy: pd.DataFrame,
    vix: Optional[pd.DataFrame],
    extras: Optional[dict[str, pd.DataFrame]],
    p: Params,
) -> dict:
    """Compute market regime metrics and label."""

    spy = spy.copy()
    spy = spy.dropna(subset=["Close"])

    spy_close = spy["Close"].astype(float)
    spy_ret_1d = spy_close.pct_change()

    sma_fast = spy_close.rolling(p.sma_fast).mean()
    sma_slow = spy_close.rolling(p.sma_slow).mean()

    last_date = spy_close.index.max()
    last_close = float(spy_close.loc[last_date])
    last_sma_fast = float(sma_fast.loc[last_date]) if not np.isnan(sma_fast.loc[last_date]) else np.nan
    last_sma_slow = float(sma_slow.loc[last_date]) if not np.isnan(sma_slow.loc[last_date]) else np.nan

    # Trend score
    trend_points = 0
    if np.isfinite(last_sma_fast) and last_close > last_sma_fast:
        trend_points += 1
    if np.isfinite(last_sma_slow) and last_close > last_sma_slow:
        trend_points += 1
    if np.isfinite(last_sma_fast) and np.isfinite(last_sma_slow) and last_sma_fast > last_sma_slow:
        trend_points += 1

    # Simple realized volatility proxy (SPY)
    vol20 = float(spy_ret_1d.rolling(20).std().iloc[-1]) if len(spy_ret_1d) >= 25 else np.nan

    # Volatility score from VIX if available
    vix_last = np.nan
    vix_ma = np.nan
    vol_points = 0
    vix_term_inverted = 0

    if vix is not None and not vix.empty and "Close" in vix.columns:
        vix = vix.dropna(subset=["Close"]).copy()
        if not vix.empty:
            vix_last = float(vix["Close"].iloc[-1])
            vix_ma = float(vix["Close"].rolling(p.vix_sma).mean().iloc[-1])

            # High vol is bearish; low vol is bullish
            if np.isfinite(vix_last):
                if vix_last <= p.vix_low:
                    vol_points += 1
                elif vix_last >= p.vix_high:
                    vol_points -= 1

            # VIX term structure proxy (VX1/VX2 unavailable): treat VIX > VIX SMA*1.05 as inversion
            if np.isfinite(vix_last) and np.isfinite(vix_ma):
                vix_term_inverted = int(vix_last > vix_ma * 1.05)
                if vix_term_inverted:
                    vol_points -= 1

    # Risk-on / breadth proxies (optional)
    riskon_points = 0
    iwm_spy_ratio_last = np.nan
    iwm_spy_ratio_sma = np.nan
    hyg_tlt_ratio_last = np.nan
    hyg_tlt_ratio_sma = np.nan
    macro_stress = 0

    if extras:
        # Small-caps vs large: IWM/SPY ratio above its SMA is bullish
        try:
            iwm = extras.get("IWM")
            if iwm is not None and not iwm.empty and "Close" in iwm.columns:
                iwm_close = iwm["Close"].astype(float)
                # Align on dates with SPY
                r = (iwm_close / spy_close).dropna()
                if len(r) >= max(10, p.ratio_sma + 5):
                    iwm_spy_ratio_last = float(r.iloc[-1])
                    iwm_spy_ratio_sma = float(r.rolling(p.ratio_sma).mean().iloc[-1])
                    if np.isfinite(iwm_spy_ratio_last) and np.isfinite(iwm_spy_ratio_sma):
                        if iwm_spy_ratio_last > iwm_spy_ratio_sma:
                            riskon_points += 1
                        else:
                            riskon_points -= 1
        except Exception:
            pass

        # Credit vs duration: HYG/TLT ratio above its SMA is bullish
        try:
            hyg = extras.get("HYG")
            tlt = extras.get("TLT")
            if hyg is not None and tlt is not None and (not hyg.empty) and (not tlt.empty):
                if ("Close" in hyg.columns) and ("Close" in tlt.columns):
                    hyg_close = hyg["Close"].astype(float)
                    tlt_close = tlt["Close"].astype(float)
                    rr = (hyg_close / tlt_close).dropna()
                    if len(rr) >= max(10, p.ratio_sma + 5):
                        hyg_tlt_ratio_last = float(rr.iloc[-1])
                        hyg_tlt_ratio_sma = float(rr.rolling(p.ratio_sma).mean().iloc[-1])
                        if np.isfinite(hyg_tlt_ratio_last) and np.isfinite(hyg_tlt_ratio_sma):
                            if hyg_tlt_ratio_last > hyg_tlt_ratio_sma:
                                riskon_points += 1
                            else:
                                riskon_points -= 1
        except Exception:
            pass

    # Macro stress flag: high VIX and weak credit
    if np.isfinite(vix_last) and np.isfinite(hyg_tlt_ratio_last) and np.isfinite(hyg_tlt_ratio_sma):
        if vix_last >= p.vix_high and (hyg_tlt_ratio_last < hyg_tlt_ratio_sma):
            macro_stress = 1

    # Combine
    total_points = trend_points + vol_points + riskon_points
    if macro_stress:
        total_points -= 1

    if total_points >= 2:
        regime = "BULL"
    elif total_points <= -1:
        regime = "BEAR"
    else:
        regime = "NEUTRAL"

    # Normalize to 0..100 for sizing logic.
    # With current point system, a realistic range is closer to [-4, +6]:
    # - trend_points: 0..3
    # - vol_points:   -2..+1
    # - riskon_points:-2..+2
    pts_min, pts_max = -4.0, 6.0
    score = (float(total_points) - pts_min) / (pts_max - pts_min) * 100.0
    regime_score = float(np.clip(score, 0.0, 100.0))

    # Recommended sizing multiplier
    if regime_score >= p.score_bull:
        risk_mult = 1.25
    elif regime_score >= p.score_neutral:
        risk_mult = 1.00
    elif regime_score >= p.score_caution:
        risk_mult = 0.50
    else:
        risk_mult = 0.00

    # Metadata for downstream execution logic. Keep Step 4 advisory-only.
    is_peak_bull = int(regime == "BULL" and regime_score >= 90.0)
    if is_peak_bull == 1:
        regime_bucket = "PEAK_BULL"
    elif regime == "BULL":
        regime_bucket = "BULL"
    elif regime == "BEAR":
        regime_bucket = "BEAR"
    else:
        regime_bucket = "NEUTRAL"

    return {
        "asof": last_date.strftime("%Y-%m-%d"),
        "spy_close": round(last_close, 6),
        "spy_sma_fast": round(last_sma_fast, 6) if np.isfinite(last_sma_fast) else np.nan,
        "spy_sma_slow": round(last_sma_slow, 6) if np.isfinite(last_sma_slow) else np.nan,
        "trend_points": int(trend_points),
        "vix_close": round(vix_last, 6) if np.isfinite(vix_last) else np.nan,
        "vix_sma": round(vix_ma, 6) if np.isfinite(vix_ma) else np.nan,
        "vol_points": int(vol_points),
        "spy_realized_vol20": round(vol20, 8) if np.isfinite(vol20) else np.nan,
        "riskon_points": int(riskon_points),
        "iwm_spy_ratio": round(iwm_spy_ratio_last, 6) if np.isfinite(iwm_spy_ratio_last) else np.nan,
        "iwm_spy_ratio_sma": round(iwm_spy_ratio_sma, 6) if np.isfinite(iwm_spy_ratio_sma) else np.nan,
        "hyg_tlt_ratio": round(hyg_tlt_ratio_last, 6) if np.isfinite(hyg_tlt_ratio_last) else np.nan,
        "hyg_tlt_ratio_sma": round(hyg_tlt_ratio_sma, 6) if np.isfinite(hyg_tlt_ratio_sma) else np.nan,
        "total_points": int(total_points),
        "regime": regime,
        "regime_bucket": regime_bucket,
        "regime_score": round(regime_score, 3),
        "risk_mult": float(risk_mult),
        "is_peak_bull": is_peak_bull,
        "vix_term_inverted": int(vix_term_inverted),
        "macro_stress": int(macro_stress),
    }


# New helper for regime narrative
def build_regime_narrative(out: dict, p: Params) -> str:
    """Deterministic, human-readable explanation for the regime output."""
    lines: list[str] = []

    # Trend
    tp = int(out.get("trend_points", 0))
    if tp >= 3:
        lines.append("Uptrend confirmed: SPY above SMA fast and slow; SMA fast above SMA slow.")
    elif tp == 2:
        lines.append("Trend positive but not perfect: 2 of 3 trend checks passed.")
    elif tp == 1:
        lines.append("Trend mixed: only 1 of 3 trend checks passed.")
    else:
        lines.append("Trend weak: SPY not confirming above key SMAs.")

    # Volatility (VIX)
    vix = out.get("vix_close")
    vix_ma = out.get("vix_sma")
    if np.isfinite(vix) and np.isfinite(vix_ma):
        if float(vix) <= float(p.vix_low) and float(vix) > float(vix_ma):
            lines.append("Volatility low but rising: supportive, but watch for risk-off spikes.")
        elif float(vix) <= float(p.vix_low):
            lines.append("Volatility supportive: VIX is low.")
        elif float(vix) >= float(p.vix_high):
            lines.append("Volatility elevated: environment is riskier.")
        elif float(vix) > float(vix_ma):
            lines.append("Volatility rising vs its average: mild caution.")
        else:
            lines.append("Volatility neutral.")
    else:
        lines.append("Volatility proxy unavailable or missing (VIX not used).")

    # Risk-on proxies
    rp = int(out.get("riskon_points", 0))
    if rp >= 2:
        lines.append("Risk-on confirmed: small caps and credit both leading.")
    elif rp == 1:
        lines.append("Risk-on mildly positive: one risk-on proxy supports.")
    elif rp == 0:
        lines.append("Risk-on mixed: proxies not clearly supportive.")
    else:
        lines.append("Risk-off warning: proxies suggest defensive tape.")

    # VIX term structure inversion
    if out.get("vix_term_inverted", 0) == 1:
        lines.append("VIX elevated vs its average (proxy for term-structure inversion): systemic risk elevated.")
    # Macro stress flag
    if out.get("macro_stress", 0) == 1:
        lines.append("Macro stress flag active: high volatility combined with weak credit.")

    # Sizing
    rm = float(out.get("risk_mult", 1.0))
    lines.append(f"Sizing: risk_mult {rm:.2f}. Apply this to your base per-trade risk.")

    return " ".join(lines)


def main() -> int:
    p = parse_args()
    p.out_dir.mkdir(parents=True, exist_ok=True)

    # Reference date used for cache freshness and staleness checks
    mode = "LIVE" if not p.asof_date else "BACKTEST"
    ref_dt = pd.Timestamp.now(tz="UTC") if mode == "LIVE" else pd.to_datetime(p.asof_date)
    ref_dt = _to_naive_utc(ref_dt)

    # Default cache dir recommendation if not provided
    if (not str(p.cache_dir)) or (str(p.cache_dir) == "."):
        p.cache_dir = Path()  # disabled

    end_date = ref_dt.date()
    start_date = (pd.Timestamp(end_date) - pd.Timedelta(days=int(p.lookback_days) + 60)).date()
    spy = pd.DataFrame()
    vix: Optional[pd.DataFrame] = None
    extras: dict[str, pd.DataFrame] = {}

    if get_market_index_series is None:
        raise SystemExit("Shared market index accessor unavailable: utilities.data_access.market_index_daily.get_market_index_series")

    symbols = [
        str(p.spy_symbol).upper(),
        str(p.vix_symbol).upper(),
        str(p.iwm_symbol).upper(),
        str(p.tlt_symbol).upper(),
        str(p.hyg_symbol).upper(),
    ]
    series_map = get_market_index_series(
        symbols=symbols,
        start_date=start_date,
        end_date=end_date,
        provider_preference=p.source,
        source_order_override=p.source_order,
    )
    spy = series_map.get(str(p.spy_symbol).upper(), pd.DataFrame())
    vix_df = series_map.get(str(p.vix_symbol).upper(), pd.DataFrame())
    vix = vix_df if vix_df is not None and not vix_df.empty else None
    for key, sym in [("IWM", p.iwm_symbol), ("TLT", p.tlt_symbol), ("HYG", p.hyg_symbol)]:
        dfx = series_map.get(str(sym).upper(), pd.DataFrame())
        if dfx is not None and not dfx.empty:
            extras[key] = dfx
    if p.verbose:
        print(
            "Loaded market indices via shared accessor: "
            f"SPY={len(spy)} VIX={0 if vix is None else len(vix)} "
            f"IWM={len(extras.get('IWM', pd.DataFrame()))} "
            f"TLT={len(extras.get('TLT', pd.DataFrame()))} "
            f"HYG={len(extras.get('HYG', pd.DataFrame()))}"
        )

    spy = apply_asof_market(spy, p.asof_date)
    if vix is not None:
        vix = apply_asof_market(vix, p.asof_date)
    for key in list(extras.keys()):
        extras[key] = apply_asof_market(extras[key], p.asof_date)

    if spy is None or spy.empty or "Close" not in spy.columns:
        raise ValueError("No SPY rows available after applying --asof-date")

    last_dt = _to_naive_utc(pd.to_datetime(spy.index.max()))
    # ref_dt already computed and normalized above

    stale_bdays = business_days_between(last_dt, ref_dt)
    is_stale = int(stale_bdays > int(p.max_stale_bdays))

    if p.verbose:
        print(f"Mode: {mode}")
        print(f"Last market date: {last_dt.date().isoformat()}")
        print(f"Reference date:   {ref_dt.date().isoformat()}")
        print(f"Stale bdays:      {stale_bdays} (max {p.max_stale_bdays})")
        if is_stale:
            print("WARNING: Market regime data is stale for this run.")

    # Ensure all indices are tz-naive before compute
    spy = _normalize_yf_index(spy)
    if vix is not None:
        vix = _normalize_yf_index(vix)
    if extras:
        for k in list(extras.keys()):
            extras[k] = _normalize_yf_index(extras[k])

    out = compute_regime(spy=spy, vix=vix, extras=extras, p=p)
    out["narrative"] = build_regime_narrative(out, p)

    # Attach run metadata
    out["mode"] = mode
    out["requested_asof"] = p.asof_date if p.asof_date else ""
    out["stale_bdays"] = int(stale_bdays)
    out["is_stale"] = int(is_stale)
    out["cache_dir"] = str(p.cache_dir) if str(p.cache_dir) else ""
    out["cache_fresh_bdays"] = int(p.cache_fresh_bdays)

    asof = out["asof"]
    if mode == "LIVE":
        asof = ref_dt.date().isoformat()
    
    out_path = p.out_dir / f"step4_market_regime_{asof}.csv"
    pd.DataFrame([out]).to_csv(out_path, index=False)

    # --- News Sentiment Extension ---
    if p.tickers and av_fetch_news:
        if p.verbose:
            print(f"Fetching news sentiment for: {p.tickers}")
        try:
            feed = av_fetch_news(tickers=p.tickers, limit=50)
            if feed:
                news_path = p.out_dir / f"step4_news_sentiment_{asof}.csv"
                # Flatten the feed slightly for CSV storage
                flat_feed = []
                for item in feed:
                    flat_feed.append({
                        "title": item.get("title"),
                        "url": item.get("url"),
                        "time_published": item.get("time_published"),
                        "overall_sentiment_score": item.get("overall_sentiment_score"),
                        "overall_sentiment_label": item.get("overall_sentiment_label"),
                        "ticker_sentiment": json.dumps(item.get("ticker_sentiment", []))
                    })
                pd.DataFrame(flat_feed).to_csv(news_path, index=False)
                if p.verbose:
                    print(f"Wrote news sentiment: {news_path}")
        except Exception as e:
            if p.verbose:
                print(f"News sentiment fetch failed: {e}")

    if p.verbose:
        print("Market regime summary:")
        for k, v in out.items():
            print(f"  {k}: {v}")
        print(f"Wrote: {out_path}")
    else:
        print(f"Regime: {out['regime']} (score={out.get('regime_score')}, risk_mult={out.get('risk_mult')}) (asof {asof})")
        print(f"Wrote: {out_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
