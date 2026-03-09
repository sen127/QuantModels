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
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import math
import os
import sys
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import requests

import numpy as np
import pandas as pd

try:
    import yaml  # type: ignore
except Exception:
    yaml = None

try:
    import yfinance as yf
except Exception as e:
    raise SystemExit("Missing dependency yfinance. Install with: pip install yfinance\n" + str(e))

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
    from utilities.alpha_vantage import fetch_daily as av_fetch_daily
except Exception:
    av_fetch_daily = None
try:
    from utilities.tiingo import fetch_daily as tiingo_fetch_daily
except Exception:
    tiingo_fetch_daily = None
try:
    from utilities.data_access.ohlcv_daily import get_ohlcv_daily
except Exception:
    get_ohlcv_daily = None
try:
    from utilities.data_access.ohlcv_snapshot import read_ohlcv_snapshot
except Exception:
    read_ohlcv_snapshot = None

if load_env is not None:
    load_env()


def fetch_alphavantage_daily(
    ticker: str,
    start: str | None = None,
    end: str | None = None,
    session: requests.Session | None = None,
) -> pd.DataFrame:
    if av_fetch_daily is None:
        raise RuntimeError("alpha_vantage helper missing")
    df = av_fetch_daily(str(ticker).strip().upper(), outputsize="full")
    col_map = {
        "open": "open",
        "high": "high",
        "low": "low",
        "close": "close",
        "volume": "volume",
    }
    df = df.rename(columns={k: v for k, v in col_map.items() if k in df.columns})
    df = df.reset_index().rename(columns={"index": "date"})
    df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.normalize()
    df = df.dropna(subset=["date"]).sort_values("date").reset_index(drop=True)
    need = {"date", "open", "high", "low", "close", "volume"}
    if not need.issubset(set(df.columns)):
        raise ValueError(f"Alpha Vantage missing fields. Columns: {list(df.columns)}")
    if start:
        df = df[df["date"] >= pd.to_datetime(start)]
    if end:
        df = df[df["date"] < pd.to_datetime(end)]
    return df[["date", "open", "high", "low", "close", "volume"]].copy()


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

    # Minimal fallback parse
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.lower().startswith("tiingo_api_key") and ":" in s:
            return s.split(":", 1)[1].strip().strip('"').strip("'")
    return None


def fetch_tiingo_daily(
    ticker: str,
    api_key: str,
    start: str | None = None,
    end: str | None = None,
    session: requests.Session | None = None,
) -> pd.DataFrame:
    """Fetch daily OHLCV from Tiingo EOD endpoint.

    Returns normalized columns: date, open, high, low, close, volume.
    """
    if tiingo_fetch_daily is None:
        raise RuntimeError("utilities.tiingo helper missing")
    
    df = tiingo_fetch_daily(
        ticker,
        start_date=start,
        end_date=end,
        token=api_key
    )
    
    if df.empty:
        raise ValueError("Tiingo returned no data")

    # utilities.tiingo returns: date, open, high, low, close, volume
    col_map = {
        "date": "date",
        "open": "open",
        "high": "high",
        "low": "low",
        "close": "close",
        "volume": "volume",
    }
    df = df.rename(columns={k: v for k, v in col_map.items() if k in df.columns})
    
    need = {"date", "open", "high", "low", "close", "volume"}
    if not need.issubset(set(df.columns)):
        raise ValueError(f"Tiingo missing required fields. Columns: {list(df.columns)}")

    df = df[["date", "open", "high", "low", "close", "volume"]].copy()
    df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.normalize()
    df = df.dropna(subset=["date"]).sort_values("date").reset_index(drop=True)
    return df


def parse_args() -> argparse.Namespace:
    default_workers = max(1, int(os.getenv("QM_WORKERS", "4")))
    ap = argparse.ArgumentParser(description="Step 3: VWAP behavior + pattern scoring")
    ap.add_argument("--in-csv", type=str, required=True, help="Step2 tradable CSV")
    ap.add_argument("--out-dir", type=str, required=True)

    ap.add_argument(
        "--source",
        type=str,
        default="alphavantage",
        choices=["alphavantage", "yahoo"],
        help="OHLCV source (alphavantage primary, yahoo fallback).",
    )
    ap.add_argument(
        "--config-yaml",
        type=str,
        default="",
        help="Optional path to config.yaml (defaults to HoneyDew/config/config.yaml) used to load Tiingo API key.",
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
    ap.add_argument("--workers", type=int, default=default_workers, help="Parallel ticker workers.")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--ohlcv-snapshot-parquet", type=str, default="", help="Optional immutable OHLCV snapshot parquet/csv to reuse for this run.")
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


def _write_cache_meta(cache_dir: Path, ticker: str, source: str) -> None:
    safe = str(ticker).replace("/", "_").replace("^", "_").replace(":", "_")
    meta_path = cache_dir / f"ohlcv_{safe}.meta.json"
    payload = {
        "ticker": ticker,
        "source": source,
        "updated_at_utc": pd.Timestamp.now(tz="UTC").isoformat(),
    }
    try:
        meta_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except Exception:
        pass


def _cache_paths(cache_dir: Path, ticker: str) -> tuple[Path, Path]:
    safe = str(ticker).replace("/", "_").replace("^", "_").replace(":", "_")
    parquet_path = cache_dir / f"ohlcv_{safe}.parquet"
    csv_path = cache_dir / f"ohlcv_{safe}.csv"
    return parquet_path, csv_path


def _read_cache_file(path: Path) -> Optional[pd.DataFrame]:
    try:
        if path.suffix.lower() in {".parquet", ".pq"}:
            return pd.read_parquet(path)
        return pd.read_csv(path)
    except Exception:
        return None


def _write_cache_file(df: pd.DataFrame, cache_dir: Path, ticker: str) -> None:
    parquet_path, csv_path = _cache_paths(cache_dir, ticker)
    try:
        df.to_parquet(parquet_path, index=False, compression="zstd")
        return
    except Exception:
        try:
            df.to_csv(csv_path, index=False)
        except Exception:
            pass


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
    lookback_days: int,
    cache_dir: Optional[Path] = None,
    cache_fresh_days: int = 4,
    refresh_buffer_bdays: int = 10,
) -> Optional[pd.DataFrame]:
    """Download daily OHLCV from Yahoo.

    If cache_dir is provided, cache raw downloads (parquet preferred) keyed by symbol+period.
    Note: as-of truncation is handled separately in `_apply_asof`.
    """

    if lookback_days <= 120:
        period = "6mo"
    elif lookback_days <= 400:
        period = "1y"
    elif lookback_days <= 800:
        period = "2y"
    else:
        period = "5y"

    cache_path: Optional[Path] = None
    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache_path = _cache_paths(cache_dir, symbol)[0]

    cached: Optional[pd.DataFrame] = None
    if cache_path is not None:
        parquet_path, csv_path = _cache_paths(cache_dir, symbol)
        try:
            dfc = None
            if parquet_path.exists():
                dfc = _read_cache_file(parquet_path)
            if dfc is None and csv_path.exists():
                dfc = _read_cache_file(csv_path)
            cached = _normalize_cache_df(dfc) if dfc is not None else None
            if cached is not None and _cache_is_fresh(cached, cache_fresh_days):
                return cached

            # Cache exists but is stale: refresh incrementally instead of full redownload.
            if cached is not None and not cached.empty and "date" in cached.columns:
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

                            if cache_dir is not None:
                                _write_cache_file(merged[["date", "open", "high", "low", "close", "volume"]], cache_dir, symbol)
                                _write_cache_meta(cache_dir, symbol, "yahoo")

                            return merged
        except Exception:
            cached = None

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

    if cache_dir is not None:
        # Always write the normalized df with standard columns
        _write_cache_file(df[["date", "open", "high", "low", "close", "volume"]], cache_dir, symbol)
        _write_cache_meta(cache_dir, symbol, "yahoo")

    return df


def _download_tiingo_daily(
    ticker: str,
    lookback_days: int,
    api_key: str,
    cache_dir: Optional[Path] = None,
    cache_fresh_days: int = 4,
    refresh_buffer_bdays: int = 10,
    session: requests.Session | None = None,
) -> Optional[pd.DataFrame]:
    """Download daily OHLCV from Tiingo with cache + incremental refresh.

    Cache format matches the standard: date, open, high, low, close, volume.
    """

    # We still map lookback_days into a cache key period for file naming.
    if lookback_days <= 120:
        period = "6mo"
    elif lookback_days <= 400:
        period = "1y"
    elif lookback_days <= 800:
        period = "2y"
    else:
        period = "5y"

    cache_path: Optional[Path] = None
    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache_path = _cache_paths(cache_dir, ticker)[0]

    cached: Optional[pd.DataFrame] = None
    if cache_path is not None:
        parquet_path, csv_path = _cache_paths(cache_dir, ticker)
        try:
            dfc = None
            if parquet_path.exists():
                dfc = _read_cache_file(parquet_path)
            if dfc is None and csv_path.exists():
                dfc = _read_cache_file(csv_path)
            cached = _normalize_cache_df(dfc) if dfc is not None else None
            if cached is not None and _cache_is_fresh(cached, cache_fresh_days):
                return cached

            if cached is not None and not cached.empty and "date" in cached.columns:
                maxd = pd.to_datetime(cached["date"], errors="coerce").dt.normalize().max()
                if pd.notna(maxd):
                    buf = int(refresh_buffer_bdays) if refresh_buffer_bdays is not None else 10
                    try:
                        start = (maxd - pd.offsets.BDay(buf)).date()
                    except Exception:
                        start = (maxd - pd.Timedelta(days=14)).date()
                    end = (pd.Timestamp.now(tz="UTC").normalize() + pd.Timedelta(days=1)).date()

                    df_new = fetch_tiingo_daily(
                        ticker=ticker,
                        api_key=api_key,
                        start=str(start),
                        end=str(end),
                        session=session,
                    )
                    if df_new is not None and not df_new.empty:
                        merged = pd.concat([cached, df_new], ignore_index=True)
                        merged["date"] = pd.to_datetime(merged["date"], errors="coerce").dt.normalize()
                        merged = merged.dropna(subset=["date"]).sort_values("date")
                        merged = merged.drop_duplicates(subset=["date"], keep="last").reset_index(drop=True)

                        if len(merged) > 2600:
                            merged = merged.tail(2600).copy()

                        if cache_dir is not None:
                            _write_cache_file(merged[["date", "open", "high", "low", "close", "volume"]], cache_dir, ticker)
                            _write_cache_meta(cache_dir, ticker, "tiingo")

                        return merged
        except Exception:
            cached = None

    # Full download
    try:
        today = pd.Timestamp.now(tz="UTC").normalize()
        start_dt = (today - pd.Timedelta(days=int(lookback_days) + 10)).date().isoformat()
        end_dt = today.date().isoformat()
        df = fetch_tiingo_daily(
            ticker=ticker,
            api_key=api_key,
            start=start_dt,
            end=end_dt,
            session=session,
        )
    except Exception:
        return cached

    if df is None or df.empty:
        return cached

    if len(df) > 2600:
        df = df.tail(2600).copy()

    if cache_dir is not None:
        _write_cache_file(df[["date", "open", "high", "low", "close", "volume"]], cache_dir, ticker)
        _write_cache_meta(cache_dir, ticker, "tiingo")

    return df


def _download_alphavantage_daily(
    ticker: str,
    lookback_days: int,
    cache_dir: Optional[Path] = None,
    cache_fresh_days: int = 4,
    refresh_buffer_bdays: int = 10,
) -> Optional[pd.DataFrame]:
    """Download daily OHLCV from Alpha Vantage with cache.

    Cache format matches the standard: date, open, high, low, close, volume.
    """
    cache_path: Optional[Path] = None
    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache_path = _cache_paths(cache_dir, ticker)[0]

    cached: Optional[pd.DataFrame] = None
    if cache_path is not None:
        parquet_path, csv_path = _cache_paths(cache_dir, ticker)
        try:
            dfc = None
            if parquet_path.exists():
                dfc = _read_cache_file(parquet_path)
            if dfc is None and csv_path.exists():
                dfc = _read_cache_file(csv_path)
            cached = _normalize_cache_df(dfc) if dfc is not None else None
            if cached is not None and _cache_is_fresh(cached, cache_fresh_days):
                return cached
        except Exception:
            cached = None

    # Full download (Alpha Vantage supports full outputsize)
    try:
        today = pd.Timestamp.now(tz="UTC").normalize()
        start_dt = (today - pd.Timedelta(days=int(lookback_days) + 10)).date().isoformat()
        end_dt = today.date().isoformat()
        df = fetch_alphavantage_daily(
            ticker=ticker,
            start=start_dt,
            end=end_dt,
        )
    except Exception:
        return cached

    if df is None or df.empty:
        return cached

    if len(df) > 2600:
        df = df.tail(2600).copy()

    if cache_dir is not None:
        _write_cache_file(df[["date", "open", "high", "low", "close", "volume"]], cache_dir, ticker)
        _write_cache_meta(cache_dir, ticker, "alphavantage")

    return df


def _download_ohlcv_daily(
    ticker: str,
    source: str,
    lookback_days: int,
    cache_dir: Optional[Path],
    cache_fresh_days: int,
    refresh_buffer_bdays: int,
    tiingo_api_key: str | None,
    session: requests.Session | None = None,
) -> Optional[pd.DataFrame]:
    """Dispatch downloader for daily OHLCV.

    If source is tiingo and download fails, fall back to yahoo.
    """
    if source == "alphavantage":
        try:
            return _download_alphavantage_daily(
                ticker=ticker,
                lookback_days=lookback_days,
                cache_dir=cache_dir,
                cache_fresh_days=cache_fresh_days,
                refresh_buffer_bdays=refresh_buffer_bdays,
            )
        except Exception:
            # fallback to tiingo -> yahoo
            try:
                return _download_tiingo_daily(
                    ticker=ticker,
                    lookback_days=lookback_days,
                    api_key=tiingo_api_key,
                    cache_dir=cache_dir,
                    cache_fresh_days=cache_fresh_days,
                    refresh_buffer_bdays=refresh_buffer_bdays,
                    session=session,
                )
            except Exception:
                return _download_yahoo_daily(
                    _to_yahoo_symbol(ticker),
                    lookback_days,
                    cache_dir=cache_dir,
                    cache_fresh_days=cache_fresh_days,
                    refresh_buffer_bdays=refresh_buffer_bdays,
                )
    if source == "tiingo":
        try:
            return _download_tiingo_daily(
                ticker=ticker,
                lookback_days=lookback_days,
                api_key=tiingo_api_key,
                cache_dir=cache_dir,
                cache_fresh_days=cache_fresh_days,
                refresh_buffer_bdays=refresh_buffer_bdays,
                session=session,
            )
        except Exception:
            # Fallback to Yahoo
            return _download_yahoo_daily(
                _to_yahoo_symbol(ticker),
                lookback_days,
                cache_dir=cache_dir,
                cache_fresh_days=cache_fresh_days,
                refresh_buffer_bdays=refresh_buffer_bdays,
            )

    # yahoo
    return _download_yahoo_daily(
        _to_yahoo_symbol(ticker),
        lookback_days,
        cache_dir=cache_dir,
        cache_fresh_days=cache_fresh_days,
        refresh_buffer_bdays=refresh_buffer_bdays,
    )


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


def _bias_label_from_dist(dist_pct: float, deadband_pct: float = 0.003) -> str:
    """Map AVWAP distance to bias label with an optional neutral deadband."""
    if dist_pct is None or not np.isfinite(dist_pct):
        return "NEUTRAL"
    if dist_pct >= float(deadband_pct):
        return "BULL"
    if dist_pct <= -float(deadband_pct):
        return "BEAR"
    return "NEUTRAL"


def _short_bias_from_recent_anchor(
    df: pd.DataFrame,
    anomaly_anchor_date: Optional[pd.Timestamp],
    rolling_bars: int = 60,
) -> tuple[str, float, str, str]:
    """Compute short-horizon AVWAP bias with anomaly-date precedence, then rolling bars fallback."""
    dist = float("nan")
    anchor_date = ""
    anchor_type = ""

    if anomaly_anchor_date is not None:
        d_anom = _anchored_vwap_dist_pct_from_date(df, anomaly_anchor_date)
        if np.isfinite(d_anom):
            dist = float(d_anom)
            anchor_date = str(pd.to_datetime(anomaly_anchor_date).date())
            anchor_type = "anomaly_avwap"

    if not np.isfinite(dist):
        d = df.copy()
        d["date"] = pd.to_datetime(d["date"], errors="coerce").dt.normalize()
        d = d.dropna(subset=["date"]).sort_values("date").reset_index(drop=True)
        if not d.empty:
            anchor_idx = max(0, int(len(d) - int(rolling_bars)))
            anchor_dt = pd.to_datetime(d["date"].iloc[anchor_idx], errors="coerce")
            d_roll = _anchored_vwap_dist_pct_from_date(d, anchor_dt)
            if np.isfinite(d_roll):
                dist = float(d_roll)
                anchor_date = str(pd.to_datetime(anchor_dt).date())
                anchor_type = "rolling_60b_avwap"

    if not np.isfinite(dist):
        return "NEUTRAL", float("nan"), "", ""

    return _bias_label_from_dist(dist, deadband_pct=0.003), float(dist), anchor_date, anchor_type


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
    # Compression is intentionally de-emphasized: it has weak standalone signal quality.
    return float(100.0 * (0.10 * comp + 0.40 * vp + 0.20 * ab + 0.30 * tr) * (0.50 + 0.50 * rp))


def _latent_tier(latent_score: float) -> int:
    if math.isnan(latent_score):
        return 1
    if latent_score >= 25.0:
        return 3
    if latent_score >= 16.7:
        return 2
    return 1


STEP3_COLUMNS = [
    "ticker", "yahoo_symbol", "last_date", "first_date", "px_last", "px_first",
    "range_high", "range_low", "range_pct", "anchored_vwap", "vwap_dist_pct",
    "ret_20d", "ret_60d", "travel_60d", "vol_persist_60d", "lane", "latent_ok",
    "adv", "atr_pct", "compression_score", "absorption_count",
    "bias_long", "bias_short",
    "bias_long_avwap_dist_pct", "bias_short_avwap_dist_pct",
    "bias_short_anchor_date", "bias_short_anchor_type",
    "bias_avwap_dist_pct", "behavior_bias",
    "pattern_score", "latent_score", "latent_tier", "rank_score",
    "ret60_good", "ret60_strong", "volpersist_good", "volpersist_strong",
]


def main() -> int:
    args = parse_args()

    config_path = Path(args.config_yaml).expanduser().resolve() if str(args.config_yaml).strip() else _default_config_yaml()
    tiingo_key: str | None = None
    if args.source == "tiingo":
        tiingo_key = _load_tiingo_api_key(config_path)
        if not tiingo_key:
            if args.verbose:
                print(f"WARN: Tiingo selected but API key not found in config: {config_path}. Falling back to Yahoo.")
            # Keep running with Yahoo fallback
            args.source = "yahoo"

    in_csv = Path(args.in_csv)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    cache_dir = Path(args.cache_dir) if args.cache_dir else None
    if args.verbose and args.asof_date:
        print(f"As-of date: {args.asof_date}")
    if args.verbose and cache_dir is not None:
        print(f"Cache dir: {cache_dir}")

    inp = pd.read_csv(in_csv)

    if "issueSymbolIdentifier" in inp.columns:
        tickers = inp["issueSymbolIdentifier"].astype(str).tolist()
    elif "ticker" in inp.columns:
        tickers = inp["ticker"].astype(str).tolist()
    else:
        raise SystemExit(f"Input CSV missing ticker column. Columns: {list(inp.columns)}")

    tickers = [_clean_ticker(t) for t in tickers if str(t).strip()]
    uniq_tickers = sorted(set(tickers))

    if get_ohlcv_daily is None and not str(args.ohlcv_snapshot_parquet).strip():
        raise SystemExit("Shared OHLCV accessor unavailable: utilities.data_access.ohlcv_daily.get_ohlcv_daily")

    end_date = pd.to_datetime(args.asof_date).date() if args.asof_date else pd.Timestamp.now(tz="UTC").date()
    start_date = (pd.Timestamp(end_date) - pd.Timedelta(days=int(args.lookback_days) + 10)).date()
    snapshot_path = str(args.ohlcv_snapshot_parquet).strip()
    if snapshot_path:
        if read_ohlcv_snapshot is None:
            raise SystemExit("OHLCV snapshot helper unavailable: utilities.data_access.ohlcv_snapshot.read_ohlcv_snapshot")
        ohlcv_all = read_ohlcv_snapshot(snapshot_path, tickers=uniq_tickers)
        missing = sorted(set(uniq_tickers) - set(ohlcv_all["ticker"].astype(str).str.upper().tolist()))
        if missing:
            if args.verbose:
                print(f"WARN: shared OHLCV snapshot missing {len(missing)} tickers; example={missing[:10]}")
    else:
        ohlcv_all = get_ohlcv_daily(
            uniq_tickers,
            start_date=start_date,
            end_date=end_date,
            provider_preference=args.source,
            source_order_override=["cache", "db", "vendor"],
        )
    ohlcv_map: Dict[str, pd.DataFrame] = {}
    if ohlcv_all is not None and not ohlcv_all.empty:
        for t, grp in ohlcv_all.groupby("ticker", sort=False):
            d = grp[["date", "open", "high", "low", "close", "volume"]].copy()
            d["date"] = pd.to_datetime(d["date"], errors="coerce").dt.normalize()
            d = d.dropna(subset=["date"]).sort_values("date").reset_index(drop=True)
            ohlcv_map[str(t).upper()] = d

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

    def _process_ticker(t: str) -> tuple[Dict[str, object] | None, Tuple[str, str] | None]:
        sym = _to_yahoo_symbol(t)
        try:
            df = ohlcv_map.get(str(t).upper())
            if df is None or df.empty:
                raise ValueError("No OHLCV rows loaded")
            df = df.copy()
            df = _apply_asof(df, args.asof_date)
            if df is None or df.empty:
                raise ValueError("No OHLCV rows after as-of truncation")
            df = df[df["date"] >= pd.Timestamp(start_date)].copy()
            if df is None or df.empty:
                raise ValueError("No OHLCV rows after start-date truncation")
            min_rows = max(
                int(args.adv_window),
                int(args.atr_window),
                int(args.travel_window),
                int(args.compression_window),
                int(args.absorption_window),
            ) + 5
            if df is None or df.empty or len(df) < min_rows:
                raise ValueError("Insufficient OHLCV history")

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
            anomaly_vwap_dist = (
                _anchored_vwap_dist_pct_from_date(df, anomaly_week_end)
                if anomaly_week_end is not None
                else float("nan")
            )
            anomaly_anchor_date_used = "" if anomaly_week_end is None else str(pd.to_datetime(anomaly_week_end).date())
            bias_long_dist = vwap_dist
            bias_long = "NEUTRAL"
            if not math.isnan(bias_long_dist):
                # Preserve legacy long-bias behavior for backward compatibility.
                bias_long = "BULL" if bias_long_dist >= 0 else "BEAR"
            (
                bias_short,
                bias_short_dist,
                bias_short_anchor_date,
                bias_short_anchor_type,
            ) = _short_bias_from_recent_anchor(df, anomaly_week_end, rolling_bars=60)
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
            latent_tier = _latent_tier(latent_score)
            ret60_good = int((not math.isnan(ret_60d)) and (ret_60d < 0.174))
            ret60_strong = int((not math.isnan(ret_60d)) and (ret_60d < 0.0))
            volpersist_good = int((not math.isnan(vol_persist)) and (vol_persist >= 0.75))
            volpersist_strong = int((not math.isnan(vol_persist)) and (vol_persist >= 0.85))

            row = {
                "ticker": t,
                "yahoo_symbol": sym,
                "bars": int(len(df)),
                "last_date": str(pd.to_datetime(df["date"].iloc[-1]).date()),
                "first_date": str(pd.to_datetime(df["date"].iloc[0]).date()),
                "asof_date_used": args.asof_date if args.asof_date else "",
                "bias_anchor_date": bias_anchor_date,
                "bias_anchor_type": bias_anchor_type,
                "bias_long": bias_long,
                "bias_short": bias_short,
                "bias_long_avwap_dist_pct": bias_long_dist,
                "bias_short_avwap_dist_pct": bias_short_dist,
                "bias_short_anchor_date": bias_short_anchor_date,
                "bias_short_anchor_type": bias_short_anchor_type,
                "bias_avwap_dist_pct": bias_long_dist,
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
                "behavior_bias": bias_long,
                "pattern_score": score,
                "latent_score": latent_score,
                "latent_tier": latent_tier,
                "rank_score": rank_score,
                "ret60_good": ret60_good,
                "ret60_strong": ret60_strong,
                "volpersist_good": volpersist_good,
                "volpersist_strong": volpersist_strong,
            }
            if args.pause_sec and args.pause_sec > 0:
                time.sleep(args.pause_sec)
            return row, None
        except Exception as e:
            return None, (t, f"{type(e).__name__}: {e}")

    workers = max(1, int(args.workers))
    if workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = {ex.submit(_process_ticker, t): t for t in tickers}
            for fut in as_completed(futures):
                row, fail = fut.result()
                if row is not None:
                    rows.append(row)
                if fail is not None:
                    failures.append(fail)
    else:
        for t in tickers:
            row, fail = _process_ticker(t)
            if row is not None:
                rows.append(row)
            if fail is not None:
                failures.append(fail)

    if args.verbose and failures:
        for t, msg in failures[:25]:
            sym = _to_yahoo_symbol(t)
            print(f"FAIL {t} ({args.source}) -> {sym}: {msg}")

    if rows:
        out = pd.DataFrame(rows)
    else:
        out = pd.DataFrame(columns=STEP3_COLUMNS)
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
        sort_cols = ["pattern_score", "latent_score", "adv"]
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
                "latent_tier",
                "pattern_score",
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
            "latent_tier",
            "rank_score",
            "pattern_score",
            "ret_60d",
            "travel_60d",
            "vol_persist_60d",
            "adv",
            "atr_pct",
            "vwap_dist_pct",
            "bias_long",
            "bias_short",
            "bias_long_avwap_dist_pct",
            "bias_short_avwap_dist_pct",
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
