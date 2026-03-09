from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import requests
from io import StringIO

try:
    from pandas_datareader import data as pdr
except Exception:  # optional dependency
    pdr = None

try:
    import yaml  # type: ignore
except Exception:
    yaml = None

try:
    import yfinance as yf
except Exception:  # optional dependency
    yf = None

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
) -> pd.DataFrame:
    if av_fetch_daily is None:
        raise RuntimeError("alpha_vantage helper missing")
    df = av_fetch_daily(str(ticker).strip().upper(), outputsize="full")
    # Normalize columns to HoneyDew schema
    col_map = {
        "open": "Open",
        "high": "High",
        "low": "Low",
        "close": "Close",
        "volume": "Volume",
    }
    df = df.rename(columns={k: v for k, v in col_map.items() if k in df.columns})
    df = df.reset_index().rename(columns={"index": "Date"})
    if "Date" not in df.columns:
        raise ValueError("Alpha Vantage missing Date column")
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce").dt.normalize()
    df = df.dropna(subset=["Date"]).sort_values("Date").reset_index(drop=True)
    need = {"Date", "Open", "High", "Low", "Close", "Volume"}
    if not need.issubset(set(df.columns)):
        raise ValueError(f"Alpha Vantage missing required fields. Columns: {list(df.columns)}")
    if start:
        df = df[df["Date"] >= pd.to_datetime(start)]
    if end:
        df = df[df["Date"] < pd.to_datetime(end)]
    return df[["Date", "Open", "High", "Low", "Close", "Volume"]].copy()


@dataclass
class Params:
    in_csv: Path
    out_dir: Path
    lookback_days: int
    adv_window: int
    atr_window: int
    min_adv: float
    min_atr_pct: float
    max_atr_pct: float
    max_range_eff: float
    pause_sec: float
    latent_adv_mult: float
    vol_persist_window: int
    vol_persist_mult: float
    min_vol_persist: float
    capability_window: int
    min_capability: float
    min_adv_usd: float


def stooq_symbol(us_ticker: str) -> str:
    # FINRA symbols are uppercase like BRK.B; Stooq uses dash for classes like BRK-B.US
    t = us_ticker.strip().upper()
    t = t.replace(".", "-")
    return f"{t}.US".lower()


def fetch_stooq_daily_csv(symbol: str, session: requests.Session) -> pd.DataFrame:
    """Fetch daily OHLCV from Stooq.

    If Stooq returns an HTML/rate-limit page or a non-standard payload, raise a ValueError
    with a short snippet for diagnosis. If pandas-datareader is installed, fall back to it.
    """
    url = f"https://stooq.com/q/d/l/?s={symbol}&i=d"
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36",
        "Accept": "text/csv,text/plain,*/*",
    }

    r = session.get(url, headers=headers, timeout=20)
    text = (r.text or "").strip()

    if r.status_code != 200:
        raise ValueError(f"HTTP {r.status_code} from Stooq")

    # Detect obvious HTML / bot-block pages
    if text[:1] == "<" or "<html" in text[:200].lower():
        snippet = text[:200].replace("\n", " ")
        raise ValueError(f"Stooq returned HTML (blocked/rate-limited). Snippet: {snippet}")

    # Parse CSV
    try:
        df = pd.read_csv(StringIO(text))
    except Exception as e:
        snippet = text[:200].replace("\n", " ")
        raise ValueError(f"CSV parse failed: {type(e).__name__}. Snippet: {snippet}")

    # Expected columns: Date, Open, High, Low, Close, Volume
    if "Date" not in df.columns:
        # Fallback if available
        if pdr is not None:
            try:
                d = pdr.DataReader(symbol, "stooq")
                d = d.reset_index()
                if "Date" in d.columns:
                    d["Date"] = pd.to_datetime(d["Date"])
                    d = d.sort_values("Date").reset_index(drop=True)
                    return d
            except Exception:
                pass

        snippet = text[:200].replace("\n", " ")
        raise ValueError(f"Unexpected Stooq response format. Snippet: {snippet}")

    df["Date"] = pd.to_datetime(df["Date"])
    df = df.sort_values("Date").reset_index(drop=True)
    return df


def fetch_yahoo_daily(symbol: str, period: str = "2y", start: str | None = None, end: str | None = None) -> pd.DataFrame:
    """Fetch daily OHLCV from Yahoo Finance via yfinance.

    Returns a DataFrame with columns: Date, Open, High, Low, Close, Volume.

    Notes:
    - yfinance can return MultiIndex columns in some versions.
    - the index name can be None (reset_index -> column named 'index').
    - columns can vary in casing; normalize defensively.
    """
    if yf is None:
        raise ValueError("yfinance not installed")

    t = symbol
    # Our pipeline uses stooq symbols like "aapl.us". Yahoo wants "AAPL".
    if t.endswith(".us"):
        t = t[:-3].upper()

    dl_kwargs = dict(
        tickers=t,
        interval="1d",
        auto_adjust=False,
        progress=False,
        threads=False,
    )
    # If start/end are provided, prefer range download (supports incremental refresh).
    if start is not None:
        dl_kwargs["start"] = start
        # yfinance end is exclusive; pass through if provided
        if end is not None:
            dl_kwargs["end"] = end
    else:
        dl_kwargs["period"] = period

    df = yf.download(**dl_kwargs)
    if df is None or len(df) == 0:
        raise ValueError("Yahoo returned no data")

    # Some yfinance versions return MultiIndex columns: ("Open", "AAPL")
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [c[0] for c in df.columns]

    df = df.reset_index()

    # Normalize the date column name
    if "Date" not in df.columns:
        if "Datetime" in df.columns:
            df = df.rename(columns={"Datetime": "Date"})
        elif "index" in df.columns:
            df = df.rename(columns={"index": "Date"})

    # Normalize OHLCV column names (case/space insensitive)
    rename_map: dict[str, str] = {}
    for c in list(df.columns):
        key = str(c).strip().lower().replace(" ", "")
        if key == "open":
            rename_map[c] = "Open"
        elif key == "high":
            rename_map[c] = "High"
        elif key == "low":
            rename_map[c] = "Low"
        elif key == "close":
            rename_map[c] = "Close"
        elif key == "volume":
            rename_map[c] = "Volume"

    if rename_map:
        df = df.rename(columns=rename_map)

    need = {"Date", "Open", "High", "Low", "Close", "Volume"}
    if not need.issubset(set(df.columns)):
        # Helpful error for debugging
        cols = ", ".join(map(str, df.columns))
        raise ValueError(f"Yahoo returned unexpected format. Columns: {cols}")

    df["Date"] = pd.to_datetime(df["Date"])
    df = df.sort_values("Date").reset_index(drop=True)
    return df[["Date", "Open", "High", "Low", "Close", "Volume"]]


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


def fetch_tiingo_daily(
    ticker: str,
    api_key: str,
    start: str | None = None,
    end: str | None = None,
    session: requests.Session | None = None,
) -> pd.DataFrame:
    """Fetch daily OHLCV from Tiingo EOD endpoint.

    Returns DataFrame with columns: Date, Open, High, Low, Close, Volume.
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
        "date": "Date",
        "open": "Open",
        "high": "High",
        "low": "Low",
        "close": "Close",
        "volume": "Volume",
    }
    df = df.rename(columns={k: v for k, v in col_map.items() if k in df.columns})
    
    need = {"Date", "Open", "High", "Low", "Close", "Volume"}
    if not need.issubset(set(df.columns)):
        raise ValueError(f"Tiingo missing required fields. Columns: {list(df.columns)}")

    df = df[["Date", "Open", "High", "Low", "Close", "Volume"]].copy()
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce").dt.normalize()
    df = df.dropna(subset=["Date"]).sort_values("Date").reset_index(drop=True)
    return df


def _safe_sym(ticker: str) -> str:
    return ticker.strip().upper().replace("/", "_").replace("^", "_").replace(":", "_")


def _cache_paths(cache_dir: Path, ticker: str) -> tuple[Path, Path]:
    safe = _safe_sym(ticker)
    parquet_path = cache_dir / f"ohlcv_{safe}.parquet"
    csv_path = cache_dir / f"ohlcv_{safe}.csv"
    return parquet_path, csv_path


def _cache_candidates(cache_dir: Path, ticker: str) -> list[Path]:
    """Return possible cached OHLCV paths for a ticker (prefer parquet)."""
    parquet_path, csv_path = _cache_paths(cache_dir, ticker)
    out: list[Path] = []
    if parquet_path.exists():
        out.append(parquet_path)
    if csv_path.exists():
        out.append(csv_path)
    return out


def _write_cache_meta(cache_dir: Path, ticker: str, source: str) -> None:
    safe = _safe_sym(ticker)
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


def _read_cached_ohlcv(path: Path) -> pd.DataFrame:
    if path.suffix.lower() in {".parquet", ".pq"}:
        df = pd.read_parquet(path)
    else:
        df = pd.read_csv(path)
    # Support both Date/Open/... and date/open/... formats
    if "date" in df.columns and "Date" not in df.columns:
        df = df.rename(columns={"date": "Date"})
    if "open" in df.columns and "Open" not in df.columns:
        df = df.rename(columns={"open": "Open", "high": "High", "low": "Low", "close": "Close", "volume": "Volume"})
    if "Date" in df.columns:
        df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    df = df.dropna(subset=["Date"]).sort_values("Date").reset_index(drop=True)
    # Keep only standard columns if present
    keep = [c for c in ["Date", "Open", "High", "Low", "Close", "Volume"] if c in df.columns]
    return df[keep].dropna().copy() if keep else df


def _write_ohlcv_cache(df: pd.DataFrame, cache_dir: Path, ticker: str) -> None:
    parquet_path, csv_path = _cache_paths(cache_dir, ticker)
    try:
        df.to_parquet(parquet_path, index=False, compression="zstd")
        return
    except Exception:
        try:
            df.to_csv(csv_path, index=False)
        except Exception:
            pass


def _is_cache_fresh(df: pd.DataFrame, max_age_days: int) -> bool:
    if df is None or df.empty or "Date" not in df.columns:
        return False
    maxd = pd.to_datetime(df["Date"]).max()
    if pd.isna(maxd):
        return False
    # Use UTC midnight for stability
    today = pd.Timestamp.now(tz="UTC").normalize()
    age_days = (today - pd.Timestamp(maxd).normalize()).days
    return age_days <= int(max_age_days)


def _central_ohlcv_paths(ticker: str) -> list[Path]:
    root = Path(__file__).resolve().parents[2]
    fname = str(ticker).strip().upper().replace(".", "-").replace("/", "-")
    canonical = root / "market_data" / "raw" / "ohlcv_daily" / "tiingo" / "by_ticker" / f"{fname}.parquet"
    return [canonical]


def _ticker_universe_path() -> Path:
    root = Path(__file__).resolve().parents[2]
    return root / "market_data" / "processed" / "tickers" / "ticker_universe.txt"


def _append_tickers_to_universe(tickers: list[str]) -> None:
    path = _ticker_universe_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    existing: set[str] = set()
    if path.exists():
        try:
            existing = {t.strip().upper() for t in path.read_text().splitlines() if t.strip()}
        except Exception:
            existing = set()
    new_items = [t for t in tickers if t and t.upper() not in existing]
    if not new_items:
        return
    with path.open("a", encoding="utf-8") as f:
        for t in sorted(set(new_items)):
            f.write(t.upper() + "\n")


def fetch_ohlcv_with_cache(
    ticker: str,
    source: str,
    lookback_days: int,
    cache_dir: Path | None,
    max_cache_age_days: int,
    refresh_buffer_bdays: int,
    tiingo_api_key: str | None,
    session: requests.Session,
    verbose: bool = False,
) -> pd.DataFrame:
    """Fetch OHLCV with optional caching.

    If cache_dir is provided and cached data is fresh (<= max_cache_age_days), reuse it.
    Otherwise do an incremental refresh from (last_cached_date - refresh_buffer_bdays) to today and merge/dedupe into cache.
    """
    # Read-only: prefer central market_data OHLCV if fresh
    try:
        for central_path in _central_ohlcv_paths(ticker):
            if not central_path.exists():
                continue
            dfc = _read_cached_ohlcv(central_path)
            if _is_cache_fresh(dfc, max_cache_age_days):
                if verbose:
                    print(f"OHLCV {ticker}: using central market_data ({central_path})")
                return dfc
    except Exception:
        pass

    cached_path: Path | None = None
    dfc: pd.DataFrame | None = None
    if cache_dir is not None:
        cands = _cache_candidates(cache_dir, ticker)
        for cand in cands:
            try:
                dfc = _read_cached_ohlcv(cand)
                cached_path = cand
                if _is_cache_fresh(dfc, max_cache_age_days):
                    if verbose:
                        print(f"OHLCV {ticker}: using HoneyDew cache ({cached_path})")
                    return dfc
                break
            except Exception:
                dfc = None

    # If we have stale cached data, do an incremental refresh instead of re-downloading the full history.
    if dfc is not None and not dfc.empty:
        try:
            last_dt = pd.to_datetime(dfc["Date"]).max()
            if pd.notna(last_dt):
                # Use a business-day buffer to handle revisions, missing bars, and corporate actions.
                buf = int(refresh_buffer_bdays)
                start_dt = (pd.Timestamp(last_dt).normalize() - pd.tseries.offsets.BDay(buf)).date().isoformat()
                # End is exclusive in yfinance; use tomorrow UTC date for a clean inclusive-today range.
                end_dt = (pd.Timestamp.now(tz="UTC").normalize() + pd.Timedelta(days=1)).date().isoformat()

                used_source = source
                if source == "alphavantage":
                    try:
                        df_new = fetch_alphavantage_daily(ticker, start=start_dt, end=end_dt)
                    except Exception:
                        # fallback to tiingo -> yahoo
                        try:
                            used_source = "tiingo"
                            df_new = fetch_tiingo_daily(ticker, api_key=tiingo_api_key, start=start_dt, end=end_dt, session=session)
                        except Exception:
                            used_source = "yahoo"
                            df_new = fetch_yahoo_daily(stooq_symbol(ticker), start=start_dt, end=end_dt)
                elif source == "tiingo":
                    try:
                        used_source = "tiingo"
                        df_new = fetch_tiingo_daily(ticker, api_key=tiingo_api_key, start=start_dt, end=end_dt, session=session)
                    except Exception:
                        used_source = "yahoo"
                        df_new = fetch_yahoo_daily(stooq_symbol(ticker), start=start_dt, end=end_dt)
                else:
                    # Prefer Yahoo for incremental refresh stability.
                    df_new = fetch_yahoo_daily(stooq_symbol(ticker), start=start_dt, end=end_dt)

                # Merge, dedupe, and keep last observation per Date
                merged = pd.concat([dfc, df_new], ignore_index=True)
                merged["Date"] = pd.to_datetime(merged["Date"], errors="coerce")
                merged = merged.dropna(subset=["Date"]).sort_values("Date")
                merged = merged.drop_duplicates(subset=["Date"], keep="last").reset_index(drop=True)

                # Overwrite cache (canonical filename)
                if cache_dir is not None:
                    _write_ohlcv_cache(merged, cache_dir, ticker)
                    _write_cache_meta(cache_dir, ticker, used_source)
                if verbose:
                    print(f"OHLCV {ticker}: refreshed {used_source} into HoneyDew cache")

                return merged
        except Exception:
            # If incremental refresh fails for any reason, fall back to full download below.
            pass

    # Download (prefer Yahoo for cache stability even if source is stooq)
    used_source = source
    if source == "alphavantage":
        try:
            today = pd.Timestamp.now(tz="UTC").normalize()
            start_dt = (today - pd.Timedelta(days=int(lookback_days) + 10)).date().isoformat()
            end_dt = today.date().isoformat()
            df = fetch_alphavantage_daily(ticker, start=start_dt, end=end_dt)
        except Exception:
            try:
                used_source = "tiingo"
                today = pd.Timestamp.now(tz="UTC").normalize()
                start_dt = (today - pd.Timedelta(days=int(lookback_days) + 10)).date().isoformat()
                end_dt = today.date().isoformat()
                df = fetch_tiingo_daily(
                    ticker,
                    api_key=tiingo_api_key,
                    start=start_dt,
                    end=end_dt,
                    session=session,
                )
            except Exception:
                used_source = "yahoo"
                df = fetch_yahoo_daily(stooq_symbol(ticker), period="2y")
    elif source == "tiingo":
        try:
            today = pd.Timestamp.now(tz="UTC").normalize()
            start_dt = (today - pd.Timedelta(days=int(lookback_days) + 10)).date().isoformat()
            end_dt = today.date().isoformat()
            df = fetch_tiingo_daily(
                ticker,
                api_key=tiingo_api_key,
                start=start_dt,
                end=end_dt,
                session=session,
            )
        except Exception:
            used_source = "yahoo"
            df = fetch_yahoo_daily(stooq_symbol(ticker), period="2y")
    elif source == "yahoo":
        df = fetch_yahoo_daily(stooq_symbol(ticker), period="2y")
    else:
        # Stooq can rate-limit; fall back to Yahoo
        try:
            df = fetch_stooq_daily_csv(stooq_symbol(ticker), session)
        except Exception:
            used_source = "yahoo"
            df = fetch_yahoo_daily(stooq_symbol(ticker), period="2y")

    # Overwrite cache if enabled
    if cache_dir is not None:
        _write_ohlcv_cache(df, cache_dir, ticker)
        _write_cache_meta(cache_dir, ticker, used_source)
    if verbose:
        print(f"OHLCV {ticker}: downloaded {used_source} into HoneyDew cache")

    return df


def true_range(high, low, prev_close):
    return np.maximum(high - low, np.maximum(np.abs(high - prev_close), np.abs(low - prev_close)))


def compute_metrics(df: pd.DataFrame, adv_window: int, atr_window: int, capability_window: int, vol_persist_window: int, vol_persist_mult: float) -> dict:
    df = df.copy()
    df["prev_close"] = df["Close"].shift(1)
    df["tr"] = true_range(df["High"].values, df["Low"].values, df["prev_close"].values)
    df["atr"] = df["tr"].rolling(atr_window).mean()

    adv = df["Volume"].rolling(adv_window).mean().iloc[-1]
    df["dollar_vol"] = df["Close"] * df["Volume"]
    adv_usd = df["dollar_vol"].rolling(adv_window).mean().iloc[-1]
    last_close = df["Close"].iloc[-1]
    atr = df["atr"].iloc[-1]
    atr_pct = float(atr / last_close) if (pd.notna(atr) and last_close > 0) else np.nan

    # Range efficiency proxy (dimensionless): average daily range as % of price.
    # The prior version used (range / shares ADV), which has awkward units and can over-filter.
    daily_range = (df["High"] - df["Low"]).rolling(adv_window).mean().iloc[-1]
    range_eff = float(daily_range / last_close) if (pd.notna(daily_range) and last_close and last_close > 0) else np.nan

    # Capability over last capability_window rows
    w = int(capability_window)
    tail = df.tail(w)
    hi = float(tail["High"].max())
    lo = float(tail["Low"].min())
    capability = float((hi - lo) / last_close) if last_close > 0 else np.nan

    # Volume persistence over last vol_persist_window rows
    vw = int(vol_persist_window)
    v_tail = df.tail(vw)
    thresh = float(adv * vol_persist_mult)
    vol_persist_60d = float((v_tail["Volume"] >= thresh).mean()) if (pd.notna(adv) and adv > 0 and len(v_tail) > 0) else np.nan

    return {
        "adv": float(adv) if pd.notna(adv) else np.nan,
        "adv_usd": float(adv_usd) if pd.notna(adv_usd) else np.nan,
        "atr_pct": float(atr_pct) if pd.notna(atr_pct) else np.nan,
        "range_eff": float(range_eff) if pd.notna(range_eff) else np.nan,
        "last_close": float(last_close),
        "last_date": df["Date"].iloc[-1].date().isoformat(),
        "capability": capability,
        "vol_persist_60d": vol_persist_60d,
    }


def main() -> int:
    default_workers = max(1, int(os.getenv("QM_WORKERS", "4")))
    ap = argparse.ArgumentParser()
    ap.add_argument("--in-csv", required=True, type=str)
    ap.add_argument("--out-dir", required=True, type=str)
    ap.add_argument(
        "--cache-dir",
        type=str,
        default="",
        help="Optional OHLCV cache directory. If set, per-ticker Yahoo/Stooq OHLCV is reused when fresh and only refreshed when stale.",
    )
    ap.add_argument(
        "--write-legacy-ohlcv-raw",
        action="store_true",
        help="Also write per-ticker OHLCV files to legacy location (deprecated; now consolidated into market_data).",
    )
    ap.add_argument(
        "--max-cache-age-days",
        type=int,
        default=1,
        help="Max age (in days) of cached OHLCV allowed before forcing refresh. Default 1 keeps cache as close to live as possible.",
    )
    ap.add_argument(
        "--refresh-buffer-bdays",
        type=int,
        default=10,
        help="When cached OHLCV is stale, refresh only from (last_cached_date - this many business days) to today and merge/dedupe. Default 10.",
    )

    ap.add_argument("--lookback-days", type=int, default=120)
    ap.add_argument("--adv-window", type=int, default=20)
    ap.add_argument("--atr-window", type=int, default=14)

    ap.add_argument("--min-adv", type=float, default=2_000_000)     # liquidity floor
    ap.add_argument("--min-adv-usd", type=float, default=1_000_000, help="Minimum average daily dollar volume")
    ap.add_argument("--min-atr-pct", type=float, default=0.01)      # 1% ATR floor
    ap.add_argument("--max-atr-pct", type=float, default=0.08)      # 8% ATR cap
    ap.add_argument("--max-range-eff", type=float, default=0.25)    # avg daily range <= 25% of price (very permissive)

    ap.add_argument(
        "--disable-eff-filter",
        action="store_true",
        help="Disable the range-efficiency filter (pass_eff=True). Useful for diagnosing over-filtering.",
    )

    ap.add_argument("--pause-sec", type=float, default=0.25)        # be polite to host
    ap.add_argument(
        "--source",
        type=str,
        default="alphavantage",
        choices=["alphavantage", "yahoo"],
        help="OHLCV source: alphavantage primary with yahoo fallback.",
    )
    ap.add_argument(
        "--config-yaml",
        type=str,
        default="",
        help="Optional path to config.yaml (defaults to HoneyDew/config/config.yaml) used to load Tiingo API key.",
    )
    ap.add_argument("--verbose", action="store_true")

    ap.add_argument("--latent-adv-mult", type=float, default=0.5, help="Allow ADV >= min_adv * latent_adv_mult if vol persistence also passes.")
    ap.add_argument("--vol-persist-window", type=int, default=60, help="Window (days) for volume persistence check.")
    ap.add_argument("--vol-persist-mult", type=float, default=0.6, help="Volume persistence threshold as a multiple of ADV.")
    ap.add_argument("--min-vol-persist", type=float, default=0.40, help="Minimum fraction of days in vol_persist_window where Volume >= ADV * vol_persist_mult.")
    ap.add_argument("--capability-window", type=int, default=60, help="Window (days) to estimate move capability via (high-low)/close.")
    ap.add_argument("--min-capability", type=float, default=0.25, help="Minimum capability over capability-window to avoid dead movers.")
    ap.add_argument("--asof-date", type=str, help="Simulate run as of YYYY-MM-DD")
    ap.add_argument("--ohlcv-snapshot-parquet", type=str, default="", help="Optional immutable OHLCV snapshot parquet/csv to reuse for this run.")
    ap.add_argument(
        "--workers",
        type=int,
        default=default_workers,
        help="Parallel ticker workers for OHLCV fetch + metric compute.",
    )

    args = ap.parse_args()

    p = Params(
        in_csv=Path(args.in_csv).expanduser().resolve(),
        out_dir=Path(args.out_dir).expanduser().resolve(),
        lookback_days=args.lookback_days,
        adv_window=args.adv_window,
        atr_window=args.atr_window,
        min_adv=args.min_adv,
        min_atr_pct=args.min_atr_pct,
        max_atr_pct=args.max_atr_pct,
        max_range_eff=args.max_range_eff,
        pause_sec=args.pause_sec,
        latent_adv_mult=args.latent_adv_mult,
        vol_persist_window=args.vol_persist_window,
        vol_persist_mult=args.vol_persist_mult,
        min_vol_persist=args.min_vol_persist,
        capability_window=args.capability_window,
        min_capability=args.min_capability,
        min_adv_usd=args.min_adv_usd,
    )

    cache_dir = Path(args.cache_dir).expanduser().resolve() if str(args.cache_dir).strip() else None
    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)

    p.out_dir.mkdir(parents=True, exist_ok=True)
    ohlcv_dir: Path | None = None
    if args.write_legacy_ohlcv_raw:
        ohlcv_dir = p.out_dir.parent / "raw" / "ohlcv_raw"
        ohlcv_dir.mkdir(parents=True, exist_ok=True)
    elif args.verbose:
        print("INFO: legacy ohlcv_raw writes disabled (using cache/market_data only).")

    candidates = pd.read_csv(p.in_csv)
    if "issueSymbolIdentifier" not in candidates.columns:
        raise ValueError("Input CSV missing issueSymbolIdentifier")

    tickers = sorted(set(candidates["issueSymbolIdentifier"].astype(str).str.upper().str.strip()))
    # Keep central ticker universe in sync (read-only for OHLCV, but append new tickers here)
    _append_tickers_to_universe(tickers)
    rows = []
    failures: list[tuple[str, str]] = []

    if get_ohlcv_daily is None and not str(args.ohlcv_snapshot_parquet).strip():
        raise SystemExit("Shared OHLCV accessor unavailable: utilities.data_access.ohlcv_daily.get_ohlcv_daily")

    end_date = pd.to_datetime(args.asof_date).date() if args.asof_date else pd.Timestamp.now(tz="UTC").date()
    start_date = (pd.Timestamp(end_date) - pd.Timedelta(days=int(p.lookback_days) + 10)).date()
    provider_pref = args.source
    snapshot_path = str(args.ohlcv_snapshot_parquet).strip()
    if snapshot_path:
        if read_ohlcv_snapshot is None:
            raise SystemExit("OHLCV snapshot helper unavailable: utilities.data_access.ohlcv_snapshot.read_ohlcv_snapshot")
        ohlcv_all = read_ohlcv_snapshot(snapshot_path, tickers=tickers)
        missing = sorted(set(tickers) - set(ohlcv_all["ticker"].astype(str).str.upper().tolist()))
        if missing:
            if args.verbose:
                print(f"WARN: shared OHLCV snapshot missing {len(missing)} tickers; example={missing[:10]}")
    else:
        ohlcv_all = get_ohlcv_daily(
            tickers,
            start_date=start_date,
            end_date=end_date,
            provider_preference=provider_pref,
            source_order_override=["cache", "db", "vendor"],
        )
    ohlcv_map: dict[str, pd.DataFrame] = {}
    if ohlcv_all is not None and not ohlcv_all.empty:
        for t, grp in ohlcv_all.groupby("ticker", sort=False):
            d = grp[["date", "open", "high", "low", "close", "volume"]].copy()
            d = d.rename(
                columns={
                    "date": "Date",
                    "open": "Open",
                    "high": "High",
                    "low": "Low",
                    "close": "Close",
                    "volume": "Volume",
                }
            )
            d["Date"] = pd.to_datetime(d["Date"], errors="coerce").dt.normalize()
            d = d.dropna(subset=["Date"]).sort_values("Date").reset_index(drop=True)
            ohlcv_map[str(t).upper()] = d

    def _process_ticker(t: str) -> tuple[str, dict | None, str | None]:
        sym = stooq_symbol(t)
        try:
            df = ohlcv_map.get(str(t).upper())
            if df is None or df.empty:
                return t, None, "no_ohlcv_data"
            df = df.copy()

            # Backtest: filter by asof-date
            if args.asof_date:
                asof = pd.to_datetime(args.asof_date).normalize()
                df = df[df["Date"] <= asof].copy()
                if df.empty:
                    return t, None, f"no_data_before_asof({asof.date().isoformat()})"

            # Keep last N days only (speed + enough for ADV/ATR)
            # Recalculate lookback anchor based on (simulated) 'now'
            now_anchor = pd.to_datetime(args.asof_date).normalize() if args.asof_date else df["Date"].max()
            df = df[df["Date"] >= (now_anchor - pd.Timedelta(days=p.lookback_days))].copy()

            min_rows = max(p.adv_window, p.atr_window) + 5
            if len(df) < min_rows:
                return t, None, "insufficient_history"

            metrics = compute_metrics(
                df,
                p.adv_window,
                p.atr_window,
                p.capability_window,
                p.vol_persist_window,
                p.vol_persist_mult,
            )
            metrics["ticker"] = t
            metrics["stooq_symbol"] = sym

            # Legacy compatibility sink (disabled by default).
            if ohlcv_dir is not None:
                try:
                    df.to_parquet(ohlcv_dir / f"{t}.parquet", index=False, compression="zstd")
                except Exception:
                    df.to_csv(ohlcv_dir / f"{t}.csv", index=False)

            if p.pause_sec > 0:
                time.sleep(p.pause_sec)
            return t, metrics, None
        except Exception as e:
            return t, None, f"{type(e).__name__}: {e}"

    workers = max(1, int(args.workers))
    if workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = {ex.submit(_process_ticker, t): t for t in tickers}
            for i, fut in enumerate(as_completed(futures), 1):
                t = futures[fut]
                try:
                    ticker, metrics, err = fut.result()
                except Exception as e:
                    ticker, metrics, err = t, None, f"{type(e).__name__}: {e}"
                if metrics is not None:
                    rows.append(metrics)
                    if args.verbose and cache_dir is not None and i <= 30:
                        try:
                            maxd = pd.to_datetime(metrics["last_date"]).date().isoformat()
                            print(f"OHLCV {ticker}: max_date={maxd} (cache_dir={cache_dir})")
                        except Exception:
                            pass
                else:
                    failures.append((ticker, err or "unknown"))
    else:
        for i, t in enumerate(tickers, 1):
            ticker, metrics, err = _process_ticker(t)
            if metrics is not None:
                rows.append(metrics)
                if args.verbose and cache_dir is not None and i <= 30:
                    try:
                        maxd = pd.to_datetime(metrics["last_date"]).date().isoformat()
                        print(f"OHLCV {ticker}: max_date={maxd} (cache_dir={cache_dir})")
                    except Exception:
                        pass
            else:
                failures.append((ticker, err or "unknown"))

    out = pd.DataFrame(rows)

    # Ensure downstream-required columns exist even if output is empty.
    # Step 3 expects at least a ticker-like column in the input CSV.
    for col in ["ticker", "stooq_symbol", "capability", "vol_persist_60d"]:
        if col not in out.columns:
            out[col] = np.nan

    # Output paths
    out_path_all = p.out_dir / f"step2_metrics_{p.in_csv.stem}.csv"
    out_path_pass = p.out_dir / f"step2_tradable_{p.in_csv.stem}.csv"

    # If nothing downloaded, write empty outputs with correct schema and exit cleanly
    if out.empty:
        # Enforce schema for downstream steps
        for col in ["ticker", "stooq_symbol", "adv", "atr_pct", "range_eff", "capability", "vol_persist_60d"]:
            if col not in out.columns:
                out[col] = pd.Series(dtype='object')
        
        out.to_csv(out_path_all, index=False)
        out.to_csv(out_path_pass, index=False)
        print(f"Universe: {len(tickers)} tickers")
        print(f"No OHLCV data returned for this run (source={args.source}).")
        print("Likely causes: rate limit, network issue, or symbol mapping mismatch.")
        print(f"Metrics written: {out_path_all}")
        print(f"Tradable written: {out_path_pass}")
        if failures and args.verbose:
            print("Example failures:")
            for t, msg in failures[:10]:
                print(f"  {t}: {msg}")
        return 0

    # Apply Step 2 filters with tiered liquidity and capability floor
    out["pass_adv_main"] = out["adv_usd"] >= p.min_adv_usd
    out["pass_adv_latent"] = (out["adv_usd"] >= (p.min_adv_usd * p.latent_adv_mult)) & (out["vol_persist_60d"] >= p.min_vol_persist)
    out["pass_adv"] = out["pass_adv_main"] | out["pass_adv_latent"]

    out["pass_atr"] = out["atr_pct"].between(p.min_atr_pct, p.max_atr_pct, inclusive="both")
    if args.disable_eff_filter:
        out["pass_eff"] = True
    else:
        out["pass_eff"] = out["range_eff"] <= p.max_range_eff
    out["pass_capability"] = out["capability"] >= p.min_capability

    out["step2_pass"] = out["pass_adv"] & out["pass_atr"] & out["pass_eff"] & out["pass_capability"]
    tradable = out[out["step2_pass"]].copy()

    out.to_csv(out_path_all, index=False)
    tradable.to_csv(out_path_pass, index=False)

    print(f"Universe: {len(tickers)} tickers")
    print(f"Metrics written: {out_path_all}")
    print(f"Tradable written: {out_path_pass}")
    print(f"Pass ADV (main): {int(out['pass_adv_main'].sum())}")
    print(f"Pass ADV (latent): {int(out['pass_adv_latent'].sum())}")
    print(f"Pass ATR: {int(out['pass_atr'].sum())}")
    print(f"Pass Efficiency: {int(out['pass_eff'].sum())}")
    print(f"Pass Capability: {int(out['pass_capability'].sum())}")
    print(f"Tradable count: {len(tradable)}")
    if failures and args.verbose:
        print("Example failures:")
        for t, msg in failures[:10]:
            print(f"  {t}: {msg}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
