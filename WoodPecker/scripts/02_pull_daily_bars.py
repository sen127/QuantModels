#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
V2 ULTRA Daily Bars Puller
Supports --provider alphavantage|yahoo|tiingo (default alphavantage)
Supports --mode snapshot|full and CLI flags
730-day history + 90-day warm refresh (full mode)
90-day lookback (snapshot mode)
10 threads + retry + exponential backoff
Incremental updates + resume support
"""

import os
import sys
import time
import json
import yaml
import pandas as pd
import numpy as np
import argparse
import threading
from pathlib import Path
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests
from tqdm import tqdm

# Load repo .env if present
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
    from utilities.provider_workers import default_workers_for_provider, normalize_provider_workers
except Exception:
    default_workers_for_provider = None
    normalize_provider_workers = None

if load_env is not None:
    load_env()


def _tiingo_rate_limit() -> None:
    pass # utility handles it

# -----------------------------------------------------------------------------
# CONFIG PATHS
# -----------------------------------------------------------------------------
ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "config" / "config.yaml"
UNIVERSE_PATH = ROOT / "data" / "processed" / "universe" / "universe_candidates.parquet"
OUT_DIR = ROOT.parent / "market_data" / "raw" / "ohlcv_daily" / "tiingo" / "by_ticker"
CACHE_LAST = ROOT / "data" / "cache" / "02_last_completed.json"
ERROR_LOG = ROOT / "logs" / "error" / "02_pull_daily_bars_failed.txt"
MANUAL_EXCLUDE_PATH = ROOT / "config" / "manual_exclude.txt"
SNAPSHOT_METRICS_CSV = ROOT / "data" / "processed" / "universe" / "snapshot_metrics.csv"
SNAPSHOT_METRICS_OUT_CSV = ROOT / "data" / "outputs" / "snapshot_metrics.csv"

# -----------------------------------------------------------------------------
# CONSTANTS
# -----------------------------------------------------------------------------
DEFAULT_FULL_HISTORY_DAYS = 730
DEFAULT_FULL_WARM_REFRESH_DAYS = 90
DEFAULT_SNAPSHOT_LOOKBACK_DAYS = 90
DEFAULT_THREADS = 10
DEFAULT_MAX_RETRIES = 5
DEFAULT_MIN_ROWS = 5
DEFAULT_STALE_DAYS = 60
USER_AGENT = "WoodPeckerQuant/2.0"
YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{}"
YAHOO_INTERVAL = "1d"
REQUIRED_COLS = ["date", "open", "high", "low", "close", "volume"]

STATUS_OK = "ok"
STATUS_UP_TO_DATE = "up_to_date"
STATUS_NO_DATA = "no_data"
STATUS_TOO_FEW_ROWS = "too_few_rows"
STATUS_STALE = "stale"
STATUS_ERROR = "error"

CLASS_MAP = {
    "BRK.B": "BRK-B",
    "BRK.A": "BRK-A",
    "BF.B": "BF-B",
    "BF.A": "BF-A",
}


def normalize_api_ticker(t: str) -> str:
    t = (t or "").strip().upper()
    return CLASS_MAP.get(t, t)

# -----------------------------------------------------------------------------
# HELPERS
# -----------------------------------------------------------------------------
def load_config():
    if not CONFIG_PATH.exists():
        raise RuntimeError(f"Missing config file: {CONFIG_PATH}")
    with open(CONFIG_PATH, "r") as f:
        return yaml.safe_load(f)


def load_universe():
    if not UNIVERSE_PATH.exists():
        raise RuntimeError(f"Universe not found: {UNIVERSE_PATH}")
    return pd.read_parquet(UNIVERSE_PATH)


def load_resume_map():
    if CACHE_LAST.exists():
        try:
            with open(CACHE_LAST, "r") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_resume_map(state: dict):
    CACHE_LAST.parent.mkdir(parents=True, exist_ok=True)
    with open(CACHE_LAST, "w") as f:
        json.dump(state, f)


def log_error(msg: str):
    ERROR_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(ERROR_LOG, "a") as f:
        f.write(f"[{datetime.now(timezone.utc).isoformat()}] {msg}\n")


def load_manual_exclude() -> set:
    if not MANUAL_EXCLUDE_PATH.exists():
        return set()
    entries = set()
    with open(MANUAL_EXCLUDE_PATH, "r") as f:
        for line in f:
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            entries.add(s.upper())
    return entries


def append_manual_exclude(ticker: str, exclude_set: set, lock: threading.Lock):
    t = (ticker or "").strip().upper()
    if not t:
        return
    with lock:
        if t in exclude_set:
            return
        MANUAL_EXCLUDE_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(MANUAL_EXCLUDE_PATH, "a") as f:
            f.write(f"{t}\n")
        exclude_set.add(t)


def fetch_tiingo(ticker: str, token: str, start_date: str, end_date: str, max_retries: int):
    if tiingo_fetch_daily is None:
        raise RuntimeError("utilities.tiingo helper missing")
    
    df = tiingo_fetch_daily(
        ticker,
        start_date=start_date,
        end_date=end_date,
        token=token,
        max_retries=max_retries
    )
    
    if df.empty:
        return []
        
    # WoodPecker logic expects records. utilities.tiingo returns: date, open, high, low, close, volume, adj_close...
    return df.to_dict(orient="records")


# -----------------------------------------------------------------------------
# Yahoo Fetch Helper
# -----------------------------------------------------------------------------

def fetch_yahoo(ticker: str, start_date: str, end_date: str, max_retries: int):
    """Fetch daily bars from Yahoo Finance chart endpoint.

    Returns a list of dicts compatible with normalize_df():
    {date, adjOpen, adjHigh, adjLow, adjClose, adjVolume}

    Notes:
    - Yahoo uses epoch seconds timestamps.
    - We request adjusted close when available; OHLC are unadjusted.
    - This is best-effort for US tickers. Non-US symbols may require suffixes.
    """
    api_ticker = normalize_api_ticker(ticker)
    url = YAHOO_CHART_URL.format(api_ticker)

    # Yahoo range query: prefer explicit period1/period2 to match our window.
    # Use end_date + 1 day to make the end inclusive.
    start_dt = pd.to_datetime(start_date, utc=True, errors="coerce")
    end_dt = pd.to_datetime(end_date, utc=True, errors="coerce")
    if pd.isna(start_dt) or pd.isna(end_dt):
        raise RuntimeError(f"yahoo_bad_dates start={start_date} end={end_date}")
    period1 = int(start_dt.timestamp())
    period2 = int((end_dt + pd.Timedelta(days=1)).timestamp())

    params = {
        "interval": YAHOO_INTERVAL,
        "events": "div,splits",
        "includeAdjustedClose": "true",
        "period1": str(period1),
        "period2": str(period2),
    }
    headers = {"User-Agent": USER_AGENT}

    last_status = None
    last_body_head = ""
    last_exc = None

    for attempt in range(max_retries):
        try:
            _tiingo_rate_limit()
            r = requests.get(url, params=params, headers=headers, timeout=30)
            last_status = r.status_code
            try:
                last_body_head = (r.text or "")[:200]
            except Exception:
                last_body_head = ""

            if r.status_code == 429:
                ra = r.headers.get("Retry-After")
                if ra:
                    try:
                        sleep_s = max(1, int(float(ra)))
                    except Exception:
                        sleep_s = min(120, 2 ** attempt)
                else:
                    sleep_s = min(120, 2 ** attempt)
                time.sleep(sleep_s)
                continue

            if 500 <= r.status_code < 600:
                time.sleep(min(120, 2 ** attempt))
                continue

            r.raise_for_status()
            payload = r.json()

            chart = (payload or {}).get("chart", {})
            if chart.get("error") is not None:
                # Symbol not found or unsupported.
                return []

            result = (chart.get("result") or [])
            if not result:
                return []

            res0 = result[0]
            ts = res0.get("timestamp") or []
            ind = ((res0.get("indicators") or {}).get("quote") or [{}])[0]
            adj = ((res0.get("indicators") or {}).get("adjclose") or [{}])[0]

            opens = ind.get("open") or []
            highs = ind.get("high") or []
            lows = ind.get("low") or []
            closes = ind.get("close") or []
            vols = ind.get("volume") or []
            adjcl = adj.get("adjclose") or []

            rows = []
            n = len(ts)
            for i in range(n):
                if i >= len(opens) or i >= len(highs) or i >= len(lows) or i >= len(closes) or i >= len(vols):
                    continue
                if opens[i] is None or highs[i] is None or lows[i] is None or closes[i] is None or vols[i] is None:
                    continue
                # Use adjusted close if present, else close.
                aclose = closes[i]
                if i < len(adjcl) and adjcl[i] is not None:
                    aclose = adjcl[i]
                rows.append(
                    {
                        "date": datetime.fromtimestamp(int(ts[i]), tz=timezone.utc).isoformat(),
                        "adjOpen": opens[i],
                        "adjHigh": highs[i],
                        "adjLow": lows[i],
                        "adjClose": aclose,
                        "adjVolume": vols[i],
                    }
                )
            return rows

        except Exception as e:
            last_exc = e
            if attempt == max_retries - 1:
                raise RuntimeError(
                    f"yahoo_request_failed ticker={ticker} status={last_status} body_head={last_body_head} err={type(e).__name__}:{e}"
                )
            time.sleep(min(120, 2 ** attempt))

    raise RuntimeError(
        f"yahoo_request_failed_exhausted ticker={ticker} status={last_status} body_head={last_body_head} err={type(last_exc).__name__ if last_exc else 'None'}"
    )


def fetch_alphavantage(ticker: str, start_date: str, end_date: str) -> list:
    if av_fetch_daily is None:
        raise RuntimeError("alpha_vantage helper missing")
    df = av_fetch_daily(normalize_api_ticker(ticker), outputsize="full")
    df = df.rename(
        columns={
            "open": "open",
            "high": "high",
            "low": "low",
            "close": "close",
            "volume": "volume",
        }
    )
    df = df.reset_index().rename(columns={"index": "date"})
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    if start_date:
        df = df[df["date"] >= pd.to_datetime(start_date)]
    if end_date:
        df = df[df["date"] < pd.to_datetime(end_date)]
    df = df.dropna(subset=["date"]).sort_values("date")
    return df[["date", "open", "high", "low", "close", "volume"]].to_dict(orient="records")


def tiingo_has_any_history(ticker: str, token: str, max_retries: int) -> bool:
    if tiingo_fetch_daily is None:
        raise RuntimeError("utilities.tiingo helper missing")
    
    # Check if any history exists by requesting a small window
    try:
        df = tiingo_fetch_daily(ticker, token=token, max_retries=max_retries)
        return not df.empty
    except Exception:
        return False


# -----------------------------------------------------------------------------
# Provider Selection Helper
# -----------------------------------------------------------------------------

def fetch_bars(provider: str, ticker: str, token: str, start_date: str, end_date: str, max_retries: int):
    provider = (provider or "alphavantage").strip().lower()
    if provider == "alphavantage":
        try:
            return fetch_alphavantage(ticker, start_date, end_date)
        except Exception:
            # fallback to tiingo -> yahoo
            if token:
                try:
                    return fetch_tiingo(ticker, token, start_date, end_date, max_retries=max_retries)
                except Exception:
                    return fetch_yahoo(ticker, start_date, end_date, max_retries=max_retries)
            return fetch_yahoo(ticker, start_date, end_date, max_retries=max_retries)
    if provider == "tiingo":
        return fetch_tiingo(ticker, token, start_date, end_date, max_retries=max_retries)
    if provider == "yahoo":
        return fetch_yahoo(ticker, start_date, end_date, max_retries=max_retries)
    raise RuntimeError(f"unknown_provider: {provider}")


def normalize_df(data: list):
    if not data:
        return pd.DataFrame()
    df = pd.DataFrame(data)

    # Use adjusted prices only
    rename_map = {
        "adjOpen": "open",
        "adjHigh": "high",
        "adjLow": "low",
        "adjClose": "close",
        "adjVolume": "volume",
    }
    for k, v in rename_map.items():
        if k in df:
            df[v] = df[k]

    # Keep only required columns
    df = df[[c for c in REQUIRED_COLS if c in df.columns]].copy()

    if set(REQUIRED_COLS) - set(df.columns):
        return pd.DataFrame()

    df["date"] = pd.to_datetime(df["date"], errors="coerce")

    # Enforce numeric types robustly
    for col in ["open", "high", "low", "close", "volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    # Clean
    df = df.dropna()
    df = df[df["volume"] > 0]
    df = df[df["close"] > 0]

    df = df.sort_values("date").drop_duplicates("date")
    return df.reset_index(drop=True)


def merge_incremental(existing: pd.DataFrame, new: pd.DataFrame):
    if existing is None or existing.empty:
        return new
    if new is None or new.empty:
        return existing
    df = pd.concat([existing, new], ignore_index=True)
    df = df.drop_duplicates("date").sort_values("date")
    return df.reset_index(drop=True)


def clean_required_df(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()
    if set(REQUIRED_COLS) - set(df.columns):
        return pd.DataFrame()
    df = df[REQUIRED_COLS].copy()
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    for col in ["open", "high", "low", "close", "volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna().sort_values("date").drop_duplicates("date").reset_index(drop=True)
    df = df[df["close"] > 0]
    df = df[df["volume"] >= 0]
    return df.reset_index(drop=True)


def compute_metrics(df: pd.DataFrame) -> dict:
    if df is None or df.empty:
        return {
            "ticker": "",
            "last_date": "",
            "last_close": float("nan"),
            "median_dollar_volume_20d": float("nan"),
            "rows": 0,
        }
    df = df.sort_values("date")
    last_date = df["date"].max()
    last_date_str = last_date.isoformat() if pd.notnull(last_date) else ""
    last_close = float(df.loc[df["date"] == last_date, "close"].iloc[0]) if "close" in df and not df.loc[df["date"] == last_date, "close"].empty else float("nan")

    if "close" in df and "volume" in df:
        df = df.assign(dollar_volume=df["close"] * df["volume"])
        median_dv = float(df["dollar_volume"].tail(20).median())
    else:
        median_dv = float("nan")

    return {
        "ticker": df["ticker"].iloc[0] if "ticker" in df.columns else "",
        "last_date": last_date_str,
        "last_close": last_close,
        "median_dollar_volume_20d": median_dv,
        "rows": len(df),
    }


# -----------------------------------------------------------------------------
# PER-TICKER PROCESSOR
# -----------------------------------------------------------------------------
def process_ticker(
    ticker: str,
    provider: str,
    token: str,
    out_dir: Path,
    history_days: int,
    warm_refresh_days: int,
    max_retries: int,
    small_gap_days: int,
    big_gap_days: int,
    repair_lookback_days: int,
    partial_refresh_days: int,
    min_rows: int,
    snapshot_mode: bool,
    stale_days: int,
    manual_exclude_set: set,
    manual_exclude_lock: threading.Lock,
):
    out_file = out_dir / f"{ticker}.parquet"

    today = datetime.now(timezone.utc).date()
    start_hist = today - timedelta(days=history_days)
    start_warm = today - timedelta(days=warm_refresh_days)

    # Load existing
    existing = None
    last_date = None
    existing_rows = 0
    if out_file.exists():
        try:
            existing = pd.read_parquet(out_file)
            if existing is None or len(existing.columns) == 0 or (set(REQUIRED_COLS) - set(existing.columns)):
                out_file.unlink(missing_ok=True)
                existing = None
                last_date = None
            else:
                existing = clean_required_df(existing)
                if not existing.empty:
                    last_date = existing["date"].max().date()
                    existing_rows = len(existing)
                else:
                    existing = None
                    last_date = None
        except Exception:
            # Corrupted/invalid parquet -> delete and treat as first-time download
            try:
                out_file.unlink(missing_ok=True)
            except Exception:
                pass
            existing = None
            last_date = None
            existing_rows = 0

    if snapshot_mode and existing is not None and last_date is not None:
        if last_date >= (today - timedelta(days=1)) and existing_rows >= min_rows:
            metrics = compute_metrics(existing)
            metrics["ticker"] = ticker
            return ticker, STATUS_UP_TO_DATE, metrics

    # Decide fetch window
    if last_date is None:
        # First-time download
        fetch_start = start_hist
    else:
        missing_days = (today - last_date).days

        if missing_days <= 0:
            # Up-to-date. Optional small repair refresh if requested.
            if partial_refresh_days and partial_refresh_days > 0:
                fetch_start = today - timedelta(days=partial_refresh_days)
            else:
                metrics = compute_metrics(existing)
                metrics["ticker"] = ticker
                return ticker, STATUS_UP_TO_DATE, metrics

        elif missing_days <= small_gap_days:
            # Fetch only the missing days
            fetch_start = last_date + timedelta(days=1)

        elif missing_days > big_gap_days:
            # Stale file (or long gap) -> repair by fetching a larger recent window
            fetch_start = today - timedelta(days=repair_lookback_days)

        else:
            # Moderate gap -> use warm refresh window (bounded)
            fetch_start = min(last_date + timedelta(days=1), start_warm)

    # Clamp fetch_start to not exceed the desired history window for first-time
    if fetch_start < start_hist:
        fetch_start = start_hist

    try:
        data = fetch_bars(provider, ticker, token, fetch_start.isoformat(), today.isoformat(), max_retries=max_retries)
        if isinstance(data, list) and len(data) == 0:
            # windowed call returned []
            metrics = {
                "ticker": ticker,
                "last_date": "",
                "last_close": float("nan"),
                "median_dollar_volume_20d": float("nan"),
                "rows": 0,
            }

            if (provider or "tiingo").strip().lower() != "tiingo":
                # For non-Tiingo providers we do not auto-exclude; treat as no_data.
                log_error(f"{ticker}: no_data")
                return ticker, STATUS_NO_DATA, metrics

            try:
                has_hist = tiingo_has_any_history(ticker, token, max_retries=max_retries)
            except RuntimeError as e:
                if str(e) == "rate_limited_429_exhausted":
                    log_error(f"{ticker}: rate_limited_429_exhausted")
                    return ticker, STATUS_ERROR, metrics
                raise

            if not has_hist:
                log_error(f"{ticker}: no_data")
                append_manual_exclude(ticker, manual_exclude_set, manual_exclude_lock)
                return ticker, STATUS_NO_DATA, metrics

            log_error(f"{ticker}: stale")
            return ticker, STATUS_STALE, metrics
        df_new = normalize_df(data)
        if df_new is None or df_new.empty:
            log_error(f"{ticker}: no_data")
            metrics = {
                "ticker": ticker,
                "last_date": "",
                "last_close": float("nan"),
                "median_dollar_volume_20d": float("nan"),
                "rows": 0,
            }
            return ticker, STATUS_NO_DATA, metrics

        df_final = merge_incremental(existing, df_new)
        if df_final is None or df_final.empty:
            log_error(f"{ticker}: no_data")
            metrics = {
                "ticker": ticker,
                "last_date": "",
                "last_close": float("nan"),
                "median_dollar_volume_20d": float("nan"),
                "rows": 0,
            }
            return ticker, STATUS_NO_DATA, metrics

        df_final = clean_required_df(df_final)

        if df_final is None or df_final.empty:
            log_error(f"{ticker}: no_data")
            metrics = {
                "ticker": ticker,
                "last_date": "",
                "last_close": float("nan"),
                "median_dollar_volume_20d": float("nan"),
                "rows": 0,
            }
            return ticker, STATUS_NO_DATA, metrics

        if len(df_final) < min_rows:
            log_error(f"{ticker}: too_few_rows")
            metrics = {
                "ticker": ticker,
                "last_date": "",
                "last_close": float("nan"),
                "median_dollar_volume_20d": float("nan"),
                "rows": 0,
            }
            return ticker, STATUS_TOO_FEW_ROWS, metrics

        last_date = df_final["date"].max().date()
        if last_date < (today - timedelta(days=stale_days)):
            log_error(f"{ticker}: stale")
            metrics = compute_metrics(df_final)
            metrics["ticker"] = ticker
            return ticker, STATUS_STALE, metrics

        out_dir.mkdir(parents=True, exist_ok=True)
        tmp_file = out_file.with_suffix(".parquet.tmp")
        df_final.to_parquet(tmp_file, index=False)
        try:
            with open(tmp_file, "rb") as f:
                os.fsync(f.fileno())
        except Exception:
            pass
        tmp_file.replace(out_file)

        metrics = compute_metrics(df_final)
        metrics["ticker"] = ticker
        return ticker, STATUS_OK, metrics
    except Exception as e:
        log_error(f"{ticker}: error: {type(e).__name__}: {e}")
        metrics = {
            "ticker": ticker,
            "last_date": "",
            "last_close": float("nan"),
            "median_dollar_volume_20d": float("nan"),
            "rows": 0,
        }
        return ticker, STATUS_ERROR, metrics

# -----------------------------------------------------------------------------
# MAIN
# -----------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description="V2 ULTRA Daily Bars Puller with snapshot/full modes")
    default_threads = DEFAULT_THREADS
    if default_workers_for_provider is not None:
        default_threads = default_workers_for_provider("alphavantage", fallback=DEFAULT_THREADS)
    parser.add_argument("--mode", choices=["snapshot", "full"], default="full", help="Mode of operation")
    parser.add_argument("--universe", type=Path, default=UNIVERSE_PATH, help="Universe file path (parquet or csv)")
    parser.add_argument("--out-dir", type=Path, default=OUT_DIR, help="Output directory for OHLCV data")
    parser.add_argument("--threads", type=int, default=default_threads, help="Number of threads")
    parser.add_argument("--max-retries", type=int, default=DEFAULT_MAX_RETRIES, help="Max retries for HTTP requests")
    parser.add_argument("--history-days", type=int, default=None, help="Override history days")
    parser.add_argument("--warm-refresh-days", type=int, default=None, help="Override warm refresh days")
    parser.add_argument("--snapshot-lookback-days", type=int, default=DEFAULT_SNAPSHOT_LOOKBACK_DAYS, help="Lookback days for snapshot mode")
    parser.add_argument("--write-snapshot-metrics", action="store_true", default=None, help="Write snapshot metrics CSVs (default True for snapshot mode, False for full mode)")
    parser.add_argument("--small-gap-days", type=int, default=5, help="If missing days <= this, fetch only missing days")
    parser.add_argument("--big-gap-days", type=int, default=60, help="If missing days > this, run repair fetch window")
    parser.add_argument("--repair-lookback-days", type=int, default=400, help="Days to fetch in repair mode when data is stale/corrupted")
    parser.add_argument("--partial-refresh-days", type=int, default=0, help="Optional: refetch last N days even if up-to-date (0 disables)")
    parser.add_argument("--retry-no-data", action="store_true", help="Retry tickers previously marked no_data/too_few_rows")
    parser.add_argument("--provider", choices=["alphavantage", "tiingo", "yahoo"], default="alphavantage", help="Data provider for daily bars")

    args = parser.parse_args()
    if normalize_provider_workers is not None:
        args.threads, worker_note = normalize_provider_workers(args.provider, args.threads, option_name="--threads")
        if worker_note:
            print(worker_note)

    cfg = load_config()
    from utilities.tiingo import get_token
    token = get_token() if not cfg.get("api_keys", {}).get("tiingo", "") else cfg.get("api_keys", {}).get("tiingo", "")
    if not token:
        raise RuntimeError("Tiingo API token missing in config.yaml")
    min_rows = int(cfg.get("data_quality", {}).get("min_rows_daily_bars", DEFAULT_MIN_ROWS))
    stale_days = int(cfg.get("data_quality", {}).get("stale_days", DEFAULT_STALE_DAYS))

    # Load universe
    if not args.universe.exists():
        raise RuntimeError(f"Universe file not found: {args.universe}")
    suffix = args.universe.suffix.lower()
    if suffix == ".parquet":
        universe = pd.read_parquet(args.universe)
    elif suffix == ".csv":
        universe = pd.read_csv(args.universe)
    else:
        raise RuntimeError(f"Unsupported universe file format: {args.universe}")

    tickers = sorted(universe["ticker"].unique())

    # Determine history and warm refresh days
    if args.mode == "snapshot":
        history_days = args.history_days if args.history_days is not None else args.snapshot_lookback_days
        warm_refresh_days = args.warm_refresh_days if args.warm_refresh_days is not None else args.snapshot_lookback_days
        write_metrics = True if args.write_snapshot_metrics is None else args.write_snapshot_metrics
    else:
        history_days = args.history_days if args.history_days is not None else DEFAULT_FULL_HISTORY_DAYS
        warm_refresh_days = args.warm_refresh_days if args.warm_refresh_days is not None else DEFAULT_FULL_WARM_REFRESH_DAYS
        write_metrics = False if args.write_snapshot_metrics is None else args.write_snapshot_metrics

    out_dir = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    resume_state = load_resume_map()
    for k, v in list(resume_state.items()):
        if v == "up-to-date":
            resume_state[k] = STATUS_UP_TO_DATE
    manual_exclude_set = load_manual_exclude()
    manual_exclude_lock = threading.Lock()

    pending = []
    for t in tickers:
        st = resume_state.get(t)
        p = out_dir / f"{t}.parquet"
        if not p.exists():
            pending.append(t)
            continue
        if st in {STATUS_OK, STATUS_UP_TO_DATE, STATUS_STALE}:
            continue
        if st in {STATUS_NO_DATA, STATUS_TOO_FEW_ROWS} and not args.retry_no_data:
            continue
        pending.append(t)

    metrics_list = []
    save_counter = 0
    run_counts = {
        STATUS_OK: 0,
        STATUS_UP_TO_DATE: 0,
        STATUS_NO_DATA: 0,
        STATUS_TOO_FEW_ROWS: 0,
        STATUS_STALE: 0,
        STATUS_ERROR: 0,
    }

    if not pending:
        save_resume_map(resume_state)
        print("No pending tickers to process.")
        print("Summary")
        print(f"  total_tickers: {len(tickers)}")
        print("  requested: 0")
        print(f"  skipped_up_to_date: {run_counts[STATUS_UP_TO_DATE]}")
        print(f"  ok_written: {run_counts[STATUS_OK]}")
        print(f"  no_data: {run_counts[STATUS_NO_DATA]}")
        print(f"  too_few_rows: {run_counts[STATUS_TOO_FEW_ROWS]}")
        print(f"  stale: {run_counts[STATUS_STALE]}")
        print(f"  errors: {run_counts[STATUS_ERROR]}")
        return

    print(f"Processing {len(pending)} tickers with {args.threads} threads in {args.mode} mode...")

    with ThreadPoolExecutor(max_workers=args.threads) as ex:
        futures = {
            ex.submit(
                process_ticker,
                t,
                args.provider,
                token,
                out_dir,
                history_days,
                warm_refresh_days,
                args.max_retries,
                args.small_gap_days,
                args.big_gap_days,
                args.repair_lookback_days,
                args.partial_refresh_days,
                min_rows,
                args.mode == "snapshot",
                stale_days,
                manual_exclude_set,
                manual_exclude_lock,
            ): t
            for t in pending
        }
        for fut in tqdm(as_completed(futures), total=len(futures)):
            ticker, status, metrics = fut.result()
            resume_state[ticker] = status
            metrics_list.append(metrics)
            if status in run_counts:
                run_counts[status] += 1
            save_counter += 1
            if save_counter % 100 == 0:
                save_resume_map(resume_state)

    save_resume_map(resume_state)

    if args.mode == "snapshot" and write_metrics:
        SNAPSHOT_METRICS_CSV.parent.mkdir(parents=True, exist_ok=True)
        SNAPSHOT_METRICS_OUT_CSV.parent.mkdir(parents=True, exist_ok=True)

        df_metrics = pd.DataFrame(metrics_list)
        df_metrics.to_csv(SNAPSHOT_METRICS_CSV, index=False)
        df_metrics.to_csv(SNAPSHOT_METRICS_OUT_CSV, index=False)

        count_ok = sum(1 for m in metrics_list if resume_state.get(m.get("ticker","")) == STATUS_OK)
        count_error = sum(1 for m in metrics_list if resume_state.get(m.get("ticker","")) == STATUS_ERROR)
        print(f"Snapshot metrics written: {len(metrics_list)} tickers processed, {count_ok} ok, {count_error} error")
        print(f"Metrics saved to:\n  {SNAPSHOT_METRICS_CSV}\n  {SNAPSHOT_METRICS_OUT_CSV}")

    print("Summary")
    print(f"  total_tickers: {len(tickers)}")
    print(f"  requested: {len(pending)}")
    print(f"  skipped_up_to_date: {run_counts[STATUS_UP_TO_DATE]}")
    print(f"  ok_written: {run_counts[STATUS_OK]}")
    print(f"  no_data: {run_counts[STATUS_NO_DATA]}")
    print(f"  too_few_rows: {run_counts[STATUS_TOO_FEW_ROWS]}")
    print(f"  stale: {run_counts[STATUS_STALE]}")
    print(f"  errors: {run_counts[STATUS_ERROR]}")

    print("Done. Updated resume map saved.")


def debug_one(ticker, provider="tiingo"):
    from datetime import date, timedelta
    today = date.today()
    start = (today - timedelta(days=120)).isoformat()
    end = today.isoformat()

    print("Testing:", ticker)
    provider = (provider or "tiingo").strip().lower()

    if provider == "tiingo":
        if tiingo_fetch_daily is None:
            print("utilities.tiingo missing")
            return
        
        try:
            df = tiingo_fetch_daily(ticker, start_date=start, end_date=end)
            print("Tiingo rows:", len(df))
            if not df.empty:
                print("Body head:", df.head(2).to_dict(orient="records"))
            else:
                has_hist = tiingo_has_any_history(ticker, None, max_retries=2)
                if not has_hist:
                    print("→ Windowed [] AND full-history [] => writing to manual_exclude")
                    manual_exclude_set = load_manual_exclude()
                    from threading import Lock
                    append_manual_exclude(ticker, manual_exclude_set, Lock())
                    print("manual_exclude updated")
                else:
                    print("→ Windowed [] but full-history has data => stale/inactive, NOT excluded")
        except Exception as e:
            print("Tiingo error:", e)
        return

    # Yahoo debug
    try:
        rows = fetch_yahoo(ticker, start, end, max_retries=2)
        print("Yahoo rows:", len(rows))
        print("Body head:", str(rows[:2])[:200])
    except Exception as e:
        print("Yahoo error:", type(e).__name__, str(e)[:200])


if __name__ == "__main__":
    main()
