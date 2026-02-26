#!/usr/bin/env python3
"""HoneyDew Step 98 - Intraday Gamma Topology + Flow Engine.

Builds ticker-level intraday options topology features from DB-first snapshots
with safe file fallback in auto mode.

Outputs (per run):
- HoneyDew/data/processed/options_features/alphavantage/<YYYY-MM-DD>/features_<YYYY-MM-DD>_<HHMM>.parquet
- HoneyDew/data/processed/options_features/alphavantage/<YYYY-MM-DD>/walls_<YYYY-MM-DD>_<HHMM>.parquet
- HoneyDew/data/processed/options_features/alphavantage/<YYYY-MM-DD>/ladder_<YYYY-MM-DD>_<HHMM>.parquet
- HoneyDew/data/processed/options_features/alphavantage/<YYYY-MM-DD>/profile_<YYYY-MM-DD>_<HHMM>.parquet
- HoneyDew/data/processed/options_features/alphavantage/<YYYY-MM-DD>/profile_expiry_<YYYY-MM-DD>_<HHMM>.parquet
- HoneyDew/data/processed/options_features/alphavantage/<YYYY-MM-DD>/tape_<YYYY-MM-DD>_parts/part_*.parquet (append-only parts)
- HoneyDew/data/processed/options_features/alphavantage/<YYYY-MM-DD>/tape_<YYYY-MM-DD>.parquet (latest snapshot view)
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

try:
    from utilities.data_access.options_snapshot import (
        get_options_snapshot_frame,
        get_previous_options_snapshot_frame,
    )
except Exception:
    get_options_snapshot_frame = None
    get_previous_options_snapshot_frame = None

try:
    from utilities.data_access.ohlcv_daily import get_ohlcv_daily
except Exception:
    get_ohlcv_daily = None

try:
    from utilities.data_access.ohlcv_intraday import get_ohlcv_intraday_15m
except Exception:
    get_ohlcv_intraday_15m = None

from hd_pipeline import (
    STEP97_SNAPSHOT_REQUIRED,
    STEP98_FEATURES_REQUIRED,
    atomic_write_parquet,
    validate_table,
)

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
SIGNALS_DIR = DATA_DIR / "signals"

FEATURES_ROOT = DATA_DIR / "processed" / "options_features" / "alphavantage"
OPTIONS_FILES_ROOT = ROOT_DIR / "market_data" / "processed" / "options" / "alphavantage"


_SNAPSHOT_RE = re.compile(r"^options_(\d{4}-\d{2}-\d{2})_(\d{4})\.(parquet|csv)$")
SCHEMA_VERSION = "step98.v2"
SOURCE_PROVIDER = "alphavantage"
DEFAULT_STEP5B_HISTORY = SIGNALS_DIR / "step5b_enriched_history.parquet"


def _asof_date(value: str) -> str:
    if str(value).lower() == "today":
        return dt.date.today().isoformat()
    return dt.date.fromisoformat(str(value)).isoformat()


def _pick_first(df: pd.DataFrame, names: List[str]) -> Optional[str]:
    for name in names:
        if name in df.columns:
            return name
    return None


def _parse_hhmm(path: Path) -> Optional[str]:
    m = _SNAPSHOT_RE.match(path.name)
    if not m:
        return None
    return str(m.group(2))


def _list_file_snapshots(asof_date: str) -> List[Tuple[str, Path]]:
    day_dir = OPTIONS_FILES_ROOT / asof_date
    if not day_dir.exists():
        return []

    best_by_hhmm: Dict[str, Path] = {}
    for p in day_dir.glob(f"options_{asof_date}_*.*"):
        m = _SNAPSHOT_RE.match(p.name)
        if not m:
            continue
        if p.suffix.lower() not in {".parquet", ".csv"}:
            continue
        if p.suffix.lower() == ".parquet" and p.stat().st_size <= 1024:
            continue
        hhmm = str(m.group(2))
        prev = best_by_hhmm.get(hhmm)
        if prev is None:
            best_by_hhmm[hhmm] = p
            continue
        prev_is_parquet = prev.suffix.lower() == ".parquet"
        cur_is_parquet = p.suffix.lower() == ".parquet"
        if cur_is_parquet and not prev_is_parquet:
            best_by_hhmm[hhmm] = p
            continue
        if cur_is_parquet == prev_is_parquet and p.stat().st_size > prev.stat().st_size:
            best_by_hhmm[hhmm] = p

    return sorted(best_by_hhmm.items(), key=lambda kv: kv[0])


def _discover_snapshot(asof_date: str, asof_hhmm: str, explicit: str) -> Path:
    explicit_path = str(explicit or "").strip()
    if explicit_path and explicit_path.lower() != "auto":
        p = Path(explicit_path)
        if p.exists():
            return p
        raise FileNotFoundError(f"explicit snapshot not found: {p}")

    snaps = _list_file_snapshots(asof_date)
    if not snaps:
        raise FileNotFoundError(f"no file snapshots found under: {OPTIONS_FILES_ROOT / asof_date}")

    req = str(asof_hhmm or "auto").strip().lower()
    if req == "auto":
        return snaps[-1][1]

    target = req.zfill(4)
    for hhmm, p in snaps:
        if hhmm == target:
            return p

    prior = [(hhmm, p) for hhmm, p in snaps if hhmm <= target]
    if prior:
        return prior[-1][1]
    return snaps[-1][1]


def _discover_prev_snapshot(current_snapshot: Path, asof_date: str, hhmm: str) -> Optional[Path]:
    snaps = _list_file_snapshots(asof_date)
    if not snaps:
        return None
    cur_hhmm = str(hhmm or _parse_hhmm(current_snapshot) or "").zfill(4)
    if not cur_hhmm:
        return None
    prior = [(s_hhmm, p) for s_hhmm, p in snaps if s_hhmm < cur_hhmm]
    if not prior:
        return None
    return prior[-1][1]


def _load_snapshot_from_db(asof_date: str, asof_hhmm: str) -> Tuple[pd.DataFrame, str, Optional[pd.Timestamp], str]:
    if get_options_snapshot_frame is None:
        return pd.DataFrame(), "", None, "accessor_unavailable"

    try:
        df, meta = get_options_snapshot_frame(
            asof_date,
            snapshot_hhmm=str(asof_hhmm),
            provider_used="ALPHAVANTAGE",
        )
    except Exception:
        return pd.DataFrame(), "", None, "error"

    if df is None or df.empty:
        return pd.DataFrame(), "", None, str((meta or {}).get("source") or "none")

    hhmm = str((meta or {}).get("snapshot_hhmm") or "").zfill(4)
    ts = pd.to_datetime((meta or {}).get("snapshot_ts"), errors="coerce")
    if pd.isna(ts) and "asof_ts" in df.columns:
        ts = pd.to_datetime(df["asof_ts"], errors="coerce").dropna().max()
    ts_out = None if pd.isna(ts) else ts
    return df, hhmm, ts_out, str((meta or {}).get("source") or "contract_table")


def _load_snapshot_from_file(
    asof_date: str,
    asof_hhmm: str,
    explicit: str,
) -> Tuple[pd.DataFrame, str, Optional[pd.Timestamp], Optional[Path]]:
    try:
        snap_path = _discover_snapshot(asof_date, asof_hhmm, explicit)
    except Exception:
        return pd.DataFrame(), "", None, None

    try:
        df = _read_df(snap_path)
    except Exception:
        return pd.DataFrame(), "", None, None

    hhmm = str(_parse_hhmm(snap_path) or "").zfill(4)
    ts = pd.NaT
    if "asof_ts" in df.columns:
        ts = pd.to_datetime(df["asof_ts"], errors="coerce").dropna().max()
    if pd.isna(ts):
        try:
            ts = pd.Timestamp(f"{asof_date} {hhmm[:2]}:{hhmm[2:]}:00")
        except Exception:
            ts = pd.NaT
    ts_out = None if pd.isna(ts) else ts
    return df, hhmm, ts_out, snap_path


def _load_prev_snapshot_from_db(asof_date: str, current_snapshot_ts: object) -> Optional[pd.DataFrame]:
    if get_previous_options_snapshot_frame is None:
        return None
    ts = pd.to_datetime(current_snapshot_ts, errors="coerce")
    if pd.isna(ts):
        return None

    try:
        prev_df, _ = get_previous_options_snapshot_frame(asof_date, ts)
    except Exception:
        return None
    if prev_df is None or prev_df.empty:
        return None
    return prev_df


def _load_prev_snapshot_from_file(asof_date: str, current_snapshot: Path, hhmm: str) -> Optional[pd.DataFrame]:
    prev_path = _discover_prev_snapshot(current_snapshot, asof_date, hhmm)
    if prev_path is None:
        return None
    try:
        return _read_df(prev_path)
    except Exception:
        return None


def _intraday_cutoff_ts(asof_date: str, hhmm: str, fallback_ts: object) -> pd.Timestamp:
    hh = str(hhmm or "").zfill(4)
    try:
        h = int(hh[:2])
        m = int(hh[2:])
        if 0 <= h <= 23 and 0 <= m <= 59:
            return pd.Timestamp(dt.datetime.combine(dt.date.fromisoformat(asof_date), dt.time(hour=h, minute=m)))
    except Exception:
        pass
    return pd.to_datetime(fallback_ts, errors="coerce")


def _discover_intraday(asof_date: str, interval: str, explicit: str, provider: str = "auto") -> Optional[Path]:
    return None


def _read_df(path: Path) -> pd.DataFrame:
    if path.suffix.lower() == ".parquet":
        return pd.read_parquet(path)
    if path.suffix.lower() == ".csv":
        return pd.read_csv(path)
    raise ValueError(f"unsupported file type: {path}")


def _unique_ticker_count(df: pd.DataFrame) -> int:
    if df is None or df.empty:
        return 0
    c = "ticker" if "ticker" in df.columns else _pick_first(df, ["symbol", "underlying", "underlying_symbol"])
    if not c:
        return 0
    s = df[c].astype(str).str.upper().str.strip()
    s = s[s.ne("") & s.ne("NAN") & s.ne("NONE")]
    return int(s.nunique())


def _snapshot_ticker_count(path: Path) -> int:
    if not path.exists():
        return 0
    try:
        if path.suffix.lower() == ".parquet":
            df = pd.read_parquet(path, columns=["ticker"])
        elif path.suffix.lower() == ".csv":
            df = pd.read_csv(path, usecols=["ticker"])
        else:
            return 0
    except Exception:
        try:
            df = _read_df(path)
        except Exception:
            return 0
    return _unique_ticker_count(df)


def _cp_norm(x: object) -> str:
    s = str(x or "").strip().upper()
    if s in {"C", "CALL"}:
        return "C"
    if s in {"P", "PUT"}:
        return "P"
    return ""


def _normalize_snapshot(df: pd.DataFrame, asof_date: str, asof_ts: str) -> pd.DataFrame:
    if df.empty:
        return df

    out = df.copy()

    # Canonical columns.
    if "ticker" not in out.columns:
        c = _pick_first(out, ["symbol", "underlying", "underlying_symbol"])
        out["ticker"] = out[c] if c else ""
    out["ticker"] = out["ticker"].astype(str).str.upper().str.strip()

    c_contract = _pick_first(out, ["contractID", "contractId", "contract_id"])
    out["contractID"] = out[c_contract] if c_contract else ""

    c_exp = _pick_first(out, ["expiry", "expiration", "expiration_date", "expiryDate"])
    out["expiry"] = out[c_exp] if c_exp else ""

    c_cp = _pick_first(out, ["cp", "type", "option_type"])
    out["cp"] = (out[c_cp] if c_cp else "").map(_cp_norm)

    c_oi = _pick_first(out, ["open_interest", "openInterest", "oi"])
    out["open_interest"] = out[c_oi] if c_oi else 0.0

    c_iv = _pick_first(out, ["iv", "implied_volatility", "volatility"])
    out["iv"] = out[c_iv] if c_iv else np.nan

    c_mark = _pick_first(out, ["mark", "mid"])
    out["mark"] = out[c_mark] if c_mark else np.nan

    # Strict numeric coercion
    numeric_cols = [
        "strike", "bid", "ask", "mark", "last", "volume",
        "open_interest", "iv", "delta", "gamma", "theta", "vega", "rho",
        "spot", "multiplier"
    ]
    for col in numeric_cols:
        if col not in out.columns:
            out[col] = np.nan
        out[col] = pd.to_numeric(out[col], errors="coerce")

    # Professional-grade fix: do NOT drop missing gamma or OI. Flag them instead.
    out["gamma"] = pd.to_numeric(out["gamma"], errors="coerce")
    out["open_interest"] = pd.to_numeric(out["open_interest"], errors="coerce")

    out["flag_missing_gamma"] = out["gamma"].isna()
    out["flag_missing_oi"] = out["open_interest"].isna()
    out["flag_missing_bid_ask"] = out["bid"].isna() | out["ask"].isna() | (
        (out["bid"].fillna(0.0) <= 0.0) & (out["ask"].fillna(0.0) <= 0.0)
    )
    out["flag_bad_strike"] = out["strike"].isna() | (pd.to_numeric(out["strike"], errors="coerce") <= 0.0)
    out["_expiry_dt"] = pd.to_datetime(out["expiry"], errors="coerce")
    out["flag_bad_expiry"] = out["_expiry_dt"].isna()

    # Fill missing values conservatively
    out["gamma"] = out["gamma"].fillna(0.0)
    out["open_interest"] = out["open_interest"].fillna(0.0)

    out["multiplier"] = out["multiplier"].fillna(100.0)

    if "asof_date" not in out.columns:
        out["asof_date"] = asof_date
    else:
        out["asof_date"] = out["asof_date"].fillna(asof_date).astype(str)

    if "asof_ts" not in out.columns:
        out["asof_ts"] = asof_ts
    else:
        out["asof_ts"] = out["asof_ts"].fillna(asof_ts).astype(str)

    # Optional quote helpers.
    out["mid"] = pd.to_numeric(out.get("mark"), errors="coerce")
    need_mid = out["mid"].isna()
    out.loc[need_mid, "mid"] = ((out["bid"] + out["ask"]) / 2.0)[need_mid]
    out["spread"] = out["ask"] - out["bid"]

    # Quality flags.
    out["ok_greeks"] = (
        out["gamma"].notna() & out["delta"].notna() & out["iv"].notna()
    )
    out["ok_oi"] = out["open_interest"].fillna(0.0) > 0.0
    out["ok_quote"] = (out["bid"].fillna(0.0) > 0.0) & (out["ask"].fillna(0.0) > 0.0)

    out["contractID"] = out["contractID"].astype(str).str.strip()
    fallback_key = (
        out["ticker"].astype(str)
        + "|"
        + out["expiry"].astype(str)
        + "|"
        + out["cp"].astype(str)
        + "|"
        + out["strike"].fillna(-1).astype(str)
    )
    out.loc[out["contractID"].eq("") | out["contractID"].eq("None"), "contractID"] = fallback_key

    # Canonical deterministic ordering so DB/file sources aggregate identically.
    sort_cols = [c for c in ["ticker", "expiry", "cp", "strike", "contractID"] if c in out.columns]
    if sort_cols:
        out = out.sort_values(sort_cols, kind="mergesort", na_position="last").reset_index(drop=True)

    return out


def _load_intraday_context_df(df: pd.DataFrame, bars: int, deadzone: float = 0.20) -> pd.DataFrame:
    if df is None or df.empty or "ticker" not in df.columns:
        return pd.DataFrame(columns=["ticker", "px_last", "vwap_last", "trend_state", "trend_slope", "trend_slope_z"])

    ts_col = _pick_first(df, ["ts", "timestamp", "datetime", "date"])
    close_col = _pick_first(df, ["close", "Close"])
    vwap_col = _pick_first(df, ["vwap", "VWAP"])
    if ts_col is None or close_col is None:
        return pd.DataFrame(columns=["ticker", "px_last", "vwap_last", "trend_state", "trend_slope", "trend_slope_z"])

    out = df.copy()
    out["ticker"] = out["ticker"].astype(str).str.upper().str.strip()
    out["ts"] = pd.to_datetime(out[ts_col], errors="coerce")
    out["close"] = pd.to_numeric(out[close_col], errors="coerce")
    out["vwap"] = pd.to_numeric(out[vwap_col], errors="coerce") if vwap_col else np.nan
    out = out.dropna(subset=["ticker", "ts", "close"])

    rows: List[Dict[str, object]] = []
    for ticker, g in out.groupby("ticker"):
        g = g.sort_values("ts")
        tail = g.tail(max(3, int(bars)))
        y = tail["close"].to_numpy(dtype=float)
        if len(y) < 3 or not np.isfinite(y).all():
            state = "FLAT"
            slope = 0.0
            slope_z = 0.0
            px_last = float(y[-1]) if len(y) else np.nan
        else:
            # Use log-price slope, normalized by recent return volatility
            y_log = np.log(np.maximum(y, 1e-9))
            x = np.arange(len(y_log), dtype=float)
            slope = float(np.polyfit(x, y_log, 1)[0])

            rets = np.diff(y_log)
            rstd = float(np.nanstd(rets)) if len(rets) >= 2 else 0.0
            denom = rstd if np.isfinite(rstd) and rstd > 0 else 1e-9
            slope_z = float(slope / denom)

            px_last = float(y[-1])
            vwap_last = float(pd.to_numeric(tail["vwap"], errors="coerce").iloc[-1]) if "vwap" in tail.columns else np.nan
            if not np.isfinite(vwap_last):
                vwap_last = float(np.nanmean(y))

            # Dead-zone prevents flip-flopping
            dz = float(deadzone)
            if slope_z > dz and px_last >= vwap_last:
                state = "UP"
            elif slope_z < -dz and px_last <= vwap_last:
                state = "DOWN"
            else:
                state = "FLAT"

        vwap_last = float(pd.to_numeric(tail["vwap"], errors="coerce").iloc[-1]) if "vwap" in tail.columns else np.nan
        if not np.isfinite(vwap_last):
            vwap_last = float(np.nanmean(y)) if len(y) else np.nan

        rows.append(
            {
                "ticker": ticker,
                "px_last": px_last,
                "vwap_last": vwap_last,
                "trend_state": state,
                "trend_slope": slope,
                "trend_slope_z": slope_z,
            }
        )

    return pd.DataFrame(rows)


def _load_daily_spot(ticker: str, daily_root: Path) -> Optional[float]:
    """Try to load the last available close from daily files (parquet or csv)."""
    safe_ticker = str(ticker).strip().upper().replace("/", "-").replace(".", "-")

    def _spot_from_df(df: pd.DataFrame) -> Optional[float]:
        if df.empty:
            return None
        col = _pick_first(df, ["adj_close", "adjusted_close", "close", "Close"])
        if not col:
            return None
        date_col = _pick_first(df, ["date", "Date", "timestamp"])
        if date_col:
            df = df.copy()
            df["_dt"] = pd.to_datetime(df[date_col], errors="coerce")
            df = df.sort_values("_dt")
        val = df[col].iloc[-1]
        if np.isfinite(val) and val > 0:
            return float(val)
        return None

    # Common per-ticker layout: <daily_root>/<ticker>.(parquet|csv)
    candidates = [
        daily_root / f"{safe_ticker}.parquet",
        daily_root / f"{safe_ticker}.csv",
        daily_root / "by_ticker" / f"{safe_ticker}.parquet",
        daily_root / "by_ticker" / f"{safe_ticker}.csv",
        daily_root / f"{str(ticker).strip().upper()}.parquet",
        daily_root / f"{str(ticker).strip().upper()}.csv",
    ]

    for p in candidates:
        if not p.exists():
            continue
        try:
            df = _read_df(p)
        except Exception:
            continue
        val = _spot_from_df(df)
        if val is not None:
            return val

    # Root-level daily files (single file for all tickers)
    for p in [
        daily_root / "ohlcv_daily.parquet",
        daily_root / "ohlcv_daily.csv",
        daily_root / "daily_ohlcv.parquet",
        daily_root / "daily_ohlcv.csv",
    ]:
        if not p.exists():
            continue
        try:
            df = _read_df(p)
        except Exception:
            continue
        if "ticker" in df.columns:
            df = df[df["ticker"].astype(str).str.upper().eq(str(ticker).strip().upper())]
        val = _spot_from_df(df)
        if val is not None:
            return val

    # Date-partitioned layout: <daily_root>/<YYYY-MM-DD>/ohlcv_daily.(parquet|csv)
    try:
        date_dirs = [
            d for d in daily_root.iterdir()
            if d.is_dir() and re.match(r"^\d{4}-\d{2}-\d{2}$", d.name)
        ]
    except Exception:
        date_dirs = []
    for d in sorted(date_dirs, reverse=True)[:5]:
        for fname in ["ohlcv_daily.parquet", "ohlcv_daily.csv", "daily_ohlcv.parquet", "daily_ohlcv.csv"]:
            p = d / fname
            if not p.exists():
                continue
            try:
                df = _read_df(p)
            except Exception:
                continue
            if "ticker" in df.columns:
                df = df[df["ticker"].astype(str).str.upper().eq(str(ticker).strip().upper())]
            val = _spot_from_df(df)
            if val is not None:
                return val

    return None


def _normalize_daily_frame(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    date_col = _pick_first(df, ["date", "Date", "timestamp", "ts", "datetime"])
    high_col = _pick_first(df, ["high", "High"])
    low_col = _pick_first(df, ["low", "Low"])
    close_col = _pick_first(df, ["adj_close", "adjusted_close", "close", "Close"])
    if date_col is None or high_col is None or low_col is None or close_col is None:
        return pd.DataFrame()
    # Build explicit canonical frame to avoid duplicate-column collisions (e.g. close + adj_close).
    out = pd.DataFrame(
        {
            "date": df[date_col],
            "high": df[high_col],
            "low": df[low_col],
            "close": df[close_col],
        }
    )
    out["date"] = pd.to_datetime(out["date"], errors="coerce").dt.date
    for c in ["high", "low", "close"]:
        out[c] = pd.to_numeric(out[c], errors="coerce")
    out = out.dropna(subset=["date", "high", "low", "close"])
    return out.sort_values("date")


def _load_daily_frame(ticker: str, daily_root: Path) -> pd.DataFrame:
    safe_ticker = str(ticker).strip().upper().replace("/", "-").replace(".", "-")
    candidates = [
        daily_root / f"{safe_ticker}.parquet",
        daily_root / f"{safe_ticker}.csv",
        daily_root / "by_ticker" / f"{safe_ticker}.parquet",
        daily_root / "by_ticker" / f"{safe_ticker}.csv",
        daily_root / f"{str(ticker).strip().upper()}.parquet",
        daily_root / f"{str(ticker).strip().upper()}.csv",
    ]

    for p in candidates:
        if not p.exists():
            continue
        try:
            df = _read_df(p)
        except Exception:
            continue
        if "ticker" in df.columns:
            df = df[df["ticker"].astype(str).str.upper().eq(str(ticker).strip().upper())]
        out = _normalize_daily_frame(df)
        if not out.empty:
            return out

    # Root-level daily files (single file for all tickers)
    for p in [
        daily_root / "ohlcv_daily.parquet",
        daily_root / "ohlcv_daily.csv",
        daily_root / "daily_ohlcv.parquet",
        daily_root / "daily_ohlcv.csv",
    ]:
        if not p.exists():
            continue
        try:
            df = _read_df(p)
        except Exception:
            continue
        if "ticker" in df.columns:
            df = df[df["ticker"].astype(str).str.upper().eq(str(ticker).strip().upper())]
        out = _normalize_daily_frame(df)
        if not out.empty:
            return out

    try:
        date_dirs = [
            d for d in daily_root.iterdir()
            if d.is_dir() and re.match(r"^\d{4}-\d{2}-\d{2}$", d.name)
        ]
    except Exception:
        date_dirs = []
    for d in sorted(date_dirs, reverse=True)[:5]:
        for fname in ["ohlcv_daily.parquet", "ohlcv_daily.csv", "daily_ohlcv.parquet", "daily_ohlcv.csv"]:
            p = d / fname
            if not p.exists():
                continue
            try:
                df = _read_df(p)
            except Exception:
                continue
            if "ticker" in df.columns:
                df = df[df["ticker"].astype(str).str.upper().eq(str(ticker).strip().upper())]
            out = _normalize_daily_frame(df)
            if not out.empty:
                return out

    return pd.DataFrame()


def _atr_vol_20d(daily_df: pd.DataFrame, window: int = 20) -> Tuple[float, float]:
    if daily_df.empty:
        return np.nan, np.nan
    df = daily_df.copy()
    df = df.dropna(subset=["high", "low", "close"])
    if len(df) < 5:
        return np.nan, np.nan
    close = df["close"].astype(float).to_numpy()
    high = df["high"].astype(float).to_numpy()
    low = df["low"].astype(float).to_numpy()

    prev_close = np.roll(close, 1)
    prev_close[0] = close[0]
    tr = np.maximum(high - low, np.maximum(np.abs(high - prev_close), np.abs(low - prev_close)))
    if len(tr) < window:
        atr = np.nanmean(tr)
    else:
        atr = np.nanmean(tr[-window:])

    rets = pd.Series(close).pct_change().to_numpy()
    rets = rets[np.isfinite(rets)]
    if len(rets) < 5:
        vol = np.nan
    else:
        vol = float(np.nanstd(rets[-window:])) if len(rets) >= window else float(np.nanstd(rets))

    return float(atr) if np.isfinite(atr) else np.nan, float(vol) if np.isfinite(vol) else np.nan


def _load_step5b_tickers_for_date(step5b_path: Path, asof_date: str) -> List[str]:
    if not step5b_path.exists():
        return []
    try:
        df = _read_df(step5b_path)
    except Exception:
        return []
    if df.empty or "ticker" not in df.columns:
        return []

    date_col = None
    for c in ["signal_date", "asof_date"]:
        if c in df.columns:
            date_col = c
            break
    if date_col is None:
        return []

    asof_d = dt.date.fromisoformat(asof_date)
    d = pd.to_datetime(df[date_col], errors="coerce").dt.date
    df = df[d == asof_d].copy()
    if df.empty:
        return []

    if ("entry_signal" in df.columns) or ("watch_signal" in df.columns):
        m = pd.Series([False] * len(df), index=df.index)
        if "entry_signal" in df.columns:
            m = m | (pd.to_numeric(df["entry_signal"], errors="coerce").fillna(0) == 1)
        if "watch_signal" in df.columns:
            m = m | (pd.to_numeric(df["watch_signal"], errors="coerce").fillna(0) == 1)
        if bool(m.any()):
            df = df[m].copy()

    df["ticker"] = df["ticker"].astype(str).str.upper().str.strip()
    df = df[df["ticker"].ne("")]
    return sorted(df["ticker"].dropna().unique().tolist())


def _placeholder_feature_row(
    ticker: str,
    asof_date: str,
    hhmm: str,
    asof_ts: str,
    build_id: str,
    daily_df: pd.DataFrame,
    trend_info: Dict[str, object],
) -> Dict[str, object]:
    spot = np.nan
    if not daily_df.empty and "close" in daily_df.columns:
        c = pd.to_numeric(daily_df["close"], errors="coerce").dropna()
        if len(c):
            spot = float(c.iloc[-1])
    spot_valid = bool(np.isfinite(spot) and spot > 0)
    atr_20d, vol_20d = _atr_vol_20d(daily_df, window=20) if not daily_df.empty else (np.nan, np.nan)

    px_last = float(pd.to_numeric(trend_info.get("px_last"), errors="coerce")) if trend_info else np.nan
    if not np.isfinite(px_last):
        px_last = spot

    trend_state = str((trend_info or {}).get("trend_state", "FLAT"))
    trend_slope = float(pd.to_numeric((trend_info or {}).get("trend_slope", 0.0), errors="coerce"))
    trend_slope_z = float(pd.to_numeric((trend_info or {}).get("trend_slope_z", 0.0), errors="coerce"))

    return {
        "asof_date": asof_date,
        "asof_hhmm": hhmm,
        "asof_ts": asof_ts,
        "schema_version": SCHEMA_VERSION,
        "source_provider": SOURCE_PROVIDER,
        "build_id": build_id,
        "ticker": ticker,
        "spot": float(spot) if np.isfinite(spot) else np.nan,
        "spot_source": "daily_close" if spot_valid else "missing",
        "spot_valid": int(spot_valid),
        "px_last": float(px_last) if np.isfinite(px_last) else np.nan,
        "trend_state": trend_state,
        "trend_slope": trend_slope if np.isfinite(trend_slope) else 0.0,
        "trend_slope_z": trend_slope_z if np.isfinite(trend_slope_z) else 0.0,
        "net_gex": 0.0,
        "gross_gex": 0.0,
        "gamma_bias": "NEUTRAL",
        "gamma_regime": "MISSING",
        "gamma_strength": 0.0,
        "call_wall": np.nan,
        "put_wall": np.nan,
        "call_wall_strength": np.nan,
        "put_wall_strength": np.nan,
        "pocket_up": np.nan,
        "pocket_dn": np.nan,
        "pocket_gamma_diff": np.nan,
        "pocket_gamma_med": np.nan,
        "zone_in_pocket": 0,
        "zone_in_gamma": 0,
        "dist_to_call_wall_pct": np.nan,
        "dist_to_put_wall_pct": np.nan,
        "dist_to_call_wall_atr": np.nan,
        "dist_to_put_wall_atr": np.nan,
        "pocket_up_atr": np.nan,
        "pocket_dn_atr": np.nan,
        "pocket_strength_atr": np.nan,
        "atr_20d": float(atr_20d) if np.isfinite(atr_20d) else np.nan,
        "vol_20d": float(vol_20d) if np.isfinite(vol_20d) else np.nan,
        "gamma_mass": 0.0,
        "median_spread_pct": np.nan,
        "oi_concentration": 1.0,
        "flow_imbalance": 0.0,
        "oi_imbalance": 0.0,
        "fresh_flow": 0.0,
        "fresh_call_oi": 0.0,
        "fresh_put_oi": 0.0,
        "call_vol": 0.0,
        "put_vol": 0.0,
        "call_oi": 0.0,
        "put_oi": 0.0,
        "gamma_core_valid": 0,
        "gamma_reason": "missing_chain",
        "n_contracts_raw": 0,
        "n_contracts_valid": 0,
        "n_missing_oi": 0,
        "n_missing_gamma": 0,
        "n_missing_bid_ask": 0,
        "n_bad_strike": 0,
        "n_bad_expiry": 0,
        "oi_zero_flag": 1,
        "is_placeholder": 1,
        "placeholder_reason": "missing_chain",
    }


def _spot_map_with_source(
    df: pd.DataFrame,
    intraday_ctx: pd.DataFrame,
    daily_map: Optional[Dict[str, pd.DataFrame]] = None,
) -> Dict[str, Tuple[float, str]]:
    out: Dict[str, Tuple[float, str]] = {}

    # Priority 1: Intraday Last Close.
    if not intraday_ctx.empty:
        px_map = intraday_ctx.set_index("ticker")["px_last"].to_dict()
        for t, px in px_map.items():
            px_v = float(pd.to_numeric(px, errors="coerce"))
            if np.isfinite(px_v) and px_v > 0:
                out[t] = (px_v, "intraday_px_last")

    tickers = df["ticker"].astype(str).str.upper().unique().tolist()

    # Priority 2: Underlying/spot supplied in options payload.
    if "spot" in df.columns:
        missing = [t for t in tickers if t not in out]
        if missing:
            spot_df = df[df["ticker"].isin(missing)][["ticker", "spot"]].copy()
            spot_df["spot"] = pd.to_numeric(spot_df["spot"], errors="coerce")
            spot_df = spot_df[(spot_df["spot"] > 0) & spot_df["spot"].notna()]
            if not spot_df.empty:
                opts_spot = spot_df.groupby("ticker")["spot"].median().to_dict()
                for t, val in opts_spot.items():
                    out[t] = (float(val), "options_underlying")

    # Priority 3: Daily close fallback (last resort only).
    missing = [t for t in tickers if t not in out]
    if missing and daily_map:
        for t in missing:
            d = daily_map.get(str(t).upper())
            if d is None or d.empty or "close" not in d.columns:
                continue
            close_vals = pd.to_numeric(d["close"], errors="coerce").dropna()
            if close_vals.empty:
                continue
            px = float(close_vals.iloc[-1])
            if np.isfinite(px) and px > 0:
                out[t] = (px, "daily_close")

    # Optional (disabled by default): use options contract "last" median as spot.
    # This is often option premium (not underlying), so keep behind an explicit flag.
    allow_options_last = str(os.getenv("QM_STEP98_ALLOW_OPTIONS_LAST_SPOT", "0")).strip().lower() in {
        "1", "true", "yes", "on"
    }
    if allow_options_last and "last" in df.columns:
        missing = [t for t in tickers if t not in out]
        if missing:
            last_df = df[df["ticker"].isin(missing)][["ticker", "last"]].copy()
            last_df["last"] = pd.to_numeric(last_df["last"], errors="coerce")
            last_df = last_df[(last_df["last"] > 0) & last_df["last"].notna()]
            if not last_df.empty:
                last_map = last_df.groupby("ticker")["last"].median().to_dict()
                for t, val in last_map.items():
                    out[t] = (float(val), "options_last_median")

    return out


def _contract_key(df: pd.DataFrame) -> pd.Series:
    return (
        df["ticker"].astype(str)
        + "|"
        + df["contractID"].astype(str)
    )


def _add_oi_delta(cur: pd.DataFrame, prev: Optional[pd.DataFrame]) -> pd.DataFrame:
    out = cur.copy()
    out["contract_key"] = _contract_key(out)
    out["open_interest_prev"] = np.nan
    if prev is None or prev.empty:
        out["d_oi"] = np.nan
        return out

    p = prev.copy()
    p["contract_key"] = _contract_key(p)
    p["open_interest_prev"] = pd.to_numeric(p.get("open_interest"), errors="coerce")
    prev_map = p.drop_duplicates(["contract_key"], keep="last").set_index("contract_key")["open_interest_prev"]
    out["open_interest_prev"] = out["contract_key"].map(prev_map)
    out["d_oi"] = pd.to_numeric(out.get("open_interest"), errors="coerce") - pd.to_numeric(out.get("open_interest_prev"), errors="coerce")
    return out


def _wall_level(df: pd.DataFrame, value_col: str, mode: str) -> Tuple[float, float]:
    if df.empty or value_col not in df.columns:
        return np.nan, 0.0
    values = pd.to_numeric(df[value_col], errors="coerce")
    if values.isna().all():
        return np.nan, 0.0

    if mode == "max":
        # Find max value (e.g. largest positive GEX)
        # Filter for positive if strictly looking for positive wall? 
        # User said: call_wall = strike of max(gex_signed_sum where gex_signed_sum > 0)
        valid = values[values > 0]
        if valid.empty:
            return np.nan, 0.0
        idx = valid.idxmax()
    elif mode == "min":
        # Find min value (e.g. largest negative GEX)
        # User said: put_wall = strike of min(gex_signed_sum where gex_signed_sum < 0)
        valid = values[values < 0]
        if valid.empty:
            return np.nan, 0.0
        idx = valid.idxmin()
    else:
        raise ValueError(mode)

    strike = float(pd.to_numeric(df.loc[idx, "strike"], errors="coerce"))
    val = float(values.loc[idx])
    denom = float(values.abs().sum()) + 1e-12
    strength = abs(val) / denom
    return strike, strength


def _pockets(profile: pd.DataFrame, spot: float, q: float) -> Tuple[float, float, float, float]:
    # Pockets: Low gamma zones.
    # User: "define 'low gamma zone' as strikes where gex_abs_sum < pct_threshold * median(gex_abs_sum_nonzero)"
    # Pocket boundaries are nearest boundaries around spot.
    
    g = profile[["strike", "gex_abs_sum"]].copy()
    g["strike"] = pd.to_numeric(g["strike"], errors="coerce")
    g["gex_abs_sum"] = pd.to_numeric(g["gex_abs_sum"], errors="coerce").fillna(0.0)
    g = g.dropna(subset=["strike"]).sort_values("strike")
    
    if g.empty:
        return np.nan, np.nan, np.nan, np.nan

    nonzero = g[g["gex_abs_sum"] > 1e-9]
    if nonzero.empty:
        return np.nan, np.nan, np.nan, np.nan
        
    med = float(nonzero["gex_abs_sum"].median())
    threshold = float(q) * med
    
    # Identify pocket strikes
    pocket_strikes = g[g["gex_abs_sum"] < threshold]["strike"].values
    
    # Find nearest pocket strikes around spot
    if len(pocket_strikes) == 0:
        return np.nan, np.nan, np.nan, med
        
    # Pocket UP: nearest pocket strike > spot
    ups = pocket_strikes[pocket_strikes > spot]
    pocket_up = ups.min() if len(ups) > 0 else np.nan
    
    # Pocket DOWN: nearest pocket strike < spot
    dns = pocket_strikes[pocket_strikes < spot]
    pocket_dn = dns.max() if len(dns) > 0 else np.nan

    pocket_up_gex = np.nan
    pocket_dn_gex = np.nan
    if np.isfinite(pocket_up):
        pocket_up_gex = float(
            pd.to_numeric(g[g["strike"].eq(pocket_up)]["gex_abs_sum"], errors="coerce").mean()
        )
    if np.isfinite(pocket_dn):
        pocket_dn_gex = float(
            pd.to_numeric(g[g["strike"].eq(pocket_dn)]["gex_abs_sum"], errors="coerce").mean()
        )

    pocket_avg = np.nanmean([pocket_up_gex, pocket_dn_gex])
    gamma_diff = float(med - pocket_avg) if np.isfinite(pocket_avg) else np.nan

    return float(pocket_up), float(pocket_dn), gamma_diff, float(med)


def _pin_risk(spot: float, call_wall: float, put_wall: float, pin_pct: float) -> bool:
    # User: "1 if abs(spot - nearest_dominant_strike)/spot < threshold"
    # Dominant strikes: call_wall, put_wall
    if not np.isfinite(spot) or spot <= 0:
        return False
        
    targets = [call_wall, put_wall]
    valid_targets = [t for t in targets if np.isfinite(t) and t > 0]
    
    if not valid_targets:
        return False
        
    dists = [abs(spot - t) / spot for t in valid_targets]
    return min(dists) < float(pin_pct)


def _determine_bias(spot: float, call_wall: float, put_wall: float, net_gex: float) -> str:
    # User:
    # If spot < call_wall and net_gex positive: bias UP
    # If spot > put_wall and net_gex negative: bias DOWN
    # Else NEUTRAL
    
    if not np.isfinite(spot):
        return "NEUTRAL"

    if np.isfinite(call_wall) and spot < call_wall and net_gex > 0:
        return "UP"
    if np.isfinite(put_wall) and spot > put_wall and net_gex < 0:
        return "DOWN"
        
    return "NEUTRAL"


def _determine_regime(spot: float, call_wall: float, put_wall: float, net_gex: float, gross_gex: float, pocket_up: float, pocket_dn: float, pin_pct: float) -> str:
    # User examples:
    # PINNING: spot near dominant wall and high gross_gex
    # POCKET: spot inside pocket zone (low abs gex)
    # TREND: net_gex strong + spot far from walls.
    
    if not np.isfinite(gross_gex) or gross_gex <= 1e-9:
        return "LOW_GAMMA"

    is_pinned = _pin_risk(spot, call_wall, put_wall, pin_pct)
    
    # "High" gross GEX? We'll assume pinned check is dominant.
    if is_pinned:
        return "PINNING"
        
    # Pocket check: if spot is between pocket boundaries and no other dominance?
    # Actually, simpler: if distance to pocket boundaries is small? 
    # Or just check if bias is neutral and spot is surrounded by pockets.
    # For now, let's stick to simple rules.
    
    # Trend: Net GEX strong magnitude.
    bias = _determine_bias(spot, call_wall, put_wall, net_gex)
    if bias in ["UP", "DOWN"]:
        return "TREND"
    
    # If not pinned and not trending, maybe Pocket or Range.
    # If spot is between pocket_dn and pocket_up, it's in a pocket zone?
    if np.isfinite(pocket_up) and np.isfinite(pocket_dn):
        if pocket_dn < spot < pocket_up:
            return "POCKET"
        
    return "RANGE" 


def _clip(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    if not np.isfinite(x):
        return 0.0
    return float(max(lo, min(hi, x)))


def _is_valid_regime(value: object) -> bool:
    if value is None:
        return False
    s = str(value).strip().upper()
    return s not in {"", "NAN", "NONE", "MISSING", "NULL"}


def _append_tape(tape_path: Path, snap: pd.DataFrame) -> None:
    tape_path.parent.mkdir(parents=True, exist_ok=True)
    out = snap.copy()

    # Deduplicate within this snapshot before writing immutable tape part.
    if "asof_ts" in out.columns and "ticker" in out.columns:
        out["_asof_dt"] = pd.to_datetime(out["asof_ts"], errors="coerce")
        out = out.drop_duplicates(subset=["asof_ts", "ticker"], keep="last")
        out = out.sort_values(["ticker", "_asof_dt"]).drop(columns=["_asof_dt"], errors="ignore")
    else:
        keys = [k for k in ["asof_date", "asof_hhmm", "ticker"] if k in out.columns]
        if keys:
            out = out.drop_duplicates(subset=keys, keep="last")
        out = out.sort_values([c for c in ["asof_date", "asof_hhmm", "ticker"] if c in out.columns])

    asof_date = str(out.get("asof_date", pd.Series([dt.date.today().isoformat()])).iloc[0]) if len(out) else dt.date.today().isoformat()
    asof_hhmm = str(out.get("asof_hhmm", pd.Series([dt.datetime.now().strftime("%H%M")])).iloc[0]).zfill(4) if len(out) else dt.datetime.now().strftime("%H%M")
    build_id = str(out.get("build_id", pd.Series([dt.datetime.now().strftime("%Y%m%d%H%M%S")])).iloc[0]) if len(out) else dt.datetime.now().strftime("%Y%m%d%H%M%S")
    safe_build = re.sub(r"[^A-Za-z0-9_.-]+", "_", build_id)

    parts_dir = tape_path.parent / f"{tape_path.stem}_parts"
    parts_dir.mkdir(parents=True, exist_ok=True)
    part_path = parts_dir / f"part_{asof_date}_{asof_hhmm}_{safe_build}.parquet"
    atomic_write_parquet(out, part_path, index=False)

    # Backward-compatible latest snapshot view (small overwrite, not full history rewrite).
    atomic_write_parquet(out, tape_path, index=False)


def main() -> int:
    ap = argparse.ArgumentParser(description="HoneyDew Step98 intraday gamma topology")
    ap.add_argument("--asof-date", default="today", help="YYYY-MM-DD or today")
    ap.add_argument("--asof-hhmm", default="auto", help="HHMM snapshot id (default: latest)")
    ap.add_argument(
        "--snapshot-source",
        default="auto",
        choices=["auto", "db"],
        help="Input source for options snapshot. auto=Postgres first with optional file fallback, db=Postgres only.",
    )
    ap.add_argument("--options-snapshot", default="auto", help="Deprecated. Filesystem snapshots are disabled.")
    ap.add_argument("--intraday-file", default="auto", help="Deprecated. Filesystem intraday files are disabled.")
    ap.add_argument("--intraday-interval", default="15min", help="Interval used in intraday filename")
    ap.add_argument(
        "--intraday-provider",
        default="auto",
        help="Deprecated. Intraday context is read from Postgres.",
    )
    ap.add_argument("--step5b-history", default=str(DEFAULT_STEP5B_HISTORY), help="Path to Step5B history parquet/csv")
    ap.add_argument(
        "--include-step5b-placeholders",
        action="store_true",
        help="Add placeholder feature rows for Step5B tickers missing in options snapshot for asof_date.",
    )
    ap.add_argument("--daily-root", default="auto", help="Deprecated. Daily context is read from Postgres.")
    ap.add_argument("--trend-bars", type=int, default=8, help="Bars used for trend slope")
    ap.add_argument("--trend-deadzone", type=float, default=0.20, help="Slope-z deadzone for trend_state")
    ap.add_argument("--ladder-k", type=int, default=3, help="Number of up/down ladder levels (for logging)")
    ap.add_argument("--pin-pct", type=float, default=0.01, help="Pin-risk threshold as spot fraction (1%%)")
    ap.add_argument("--pocket-quantile", type=float, default=0.20, help="Quantile for low gamma pockets (bottom 20%%)")
    ap.add_argument("--write-walls", action="store_true", default=True)
    ap.add_argument("--no-write-walls", dest="write_walls", action="store_false")
    ap.add_argument("--write-ladder", action="store_true", default=True)
    ap.add_argument("--no-write-ladder", dest="write_ladder", action="store_false")
    ap.add_argument("--write-profile", action="store_true", default=True)
    ap.add_argument("--no-write-profile", dest="write_profile", action="store_false")
    ap.add_argument("--write-expiry-profile", action="store_true", default=True)
    ap.add_argument("--no-write-expiry-profile", dest="write_expiry_profile", action="store_false")
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="Resolve snapshot source (Postgres) and exit without computing/writing outputs.",
    )
    args = ap.parse_args()

    asof_date = _asof_date(args.asof_date)
    snapshot_source = str(args.snapshot_source or "auto").strip().lower()
    snapshot_input = str(args.options_snapshot or "auto")
    force_file_source = str(os.getenv("QM_STEP98_FORCE_FILE_SOURCE", "0")).strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    intraday_provider = str(args.intraday_provider or "auto").strip().lower()
    if intraday_provider not in {"", "auto", "alphavantage"}:
        print(
            f"[step98] intraday-provider={intraday_provider} is unsupported for 15m; forcing alphavantage",
            file=sys.stderr,
        )
    auto_file_first = str(os.getenv("QM_STEP98_AUTO_FILE_FIRST", "0")).strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }

    if snapshot_source not in {"auto", "db"}:
        print(f"[step98] unsupported snapshot-source={snapshot_source}", file=sys.stderr)
        return 2

    snapshot_origin = "db"
    snapshot_db_ts: Optional[pd.Timestamp] = None
    snapshot_file_path: Optional[Path] = None
    snapshot_raw = pd.DataFrame()
    hhmm_db = ""

    if snapshot_source == "auto":
        tried_file_first = bool(force_file_source or auto_file_first)
        if tried_file_first:
            file_raw, file_hhmm, file_ts, file_path = _load_snapshot_from_file(
                asof_date=asof_date,
                asof_hhmm=str(args.asof_hhmm),
                explicit=snapshot_input,
            )
            if file_raw is not None and not file_raw.empty and file_path is not None:
                snapshot_raw = file_raw
                hhmm_db = file_hhmm
                snapshot_db_ts = file_ts
                snapshot_file_path = file_path
                snapshot_origin = f"file:{file_path.name}"

        if snapshot_raw is None or snapshot_raw.empty:
            snapshot_raw, hhmm_db, snapshot_db_ts, db_origin = _load_snapshot_from_db(
                asof_date,
                str(args.asof_hhmm),
            )
            snapshot_origin = f"db:{db_origin}"
    else:
        snapshot_raw, hhmm_db, snapshot_db_ts, db_origin = _load_snapshot_from_db(
            asof_date,
            str(args.asof_hhmm),
        )
        snapshot_origin = f"db:{db_origin}"

    if snapshot_raw is None or snapshot_raw.empty:
        if snapshot_source == "auto":
            print(
                f"[step98] no snapshot found for {asof_date} hhmm={str(args.asof_hhmm)} "
                f"(checked file under {OPTIONS_FILES_ROOT / asof_date} and DB)",
                file=sys.stderr,
            )
            return 2
        print(
            f"[step98] no DB snapshot found for {asof_date} hhmm={str(args.asof_hhmm)}",
            file=sys.stderr,
        )
        return 2

    if snapshot_db_ts is None and "asof_ts" in snapshot_raw.columns:
        ts_series = pd.to_datetime(snapshot_raw["asof_ts"], errors="coerce").dropna()
        if not ts_series.empty:
            snapshot_db_ts = ts_series.max()
    if snapshot_db_ts is None:
        snapshot_db_ts = pd.Timestamp(dt.datetime.combine(dt.date.fromisoformat(asof_date), dt.time(23, 59)))
    hhmm = ""
    hhmm = str(hhmm_db or "").zfill(4)

    if not hhmm:
        hhmm = str(args.asof_hhmm).zfill(4) if str(args.asof_hhmm).lower() != "auto" else dt.datetime.now().strftime("%H%M")
    hhmm = str(hhmm).zfill(4)

    if snapshot_raw.empty:
        print(f"[step98] empty snapshot source={snapshot_origin}", file=sys.stderr)
        return 2

    if bool(args.dry_run):
        intraday_rows = 0
        intraday_end_ts = _intraday_cutoff_ts(asof_date, hhmm, snapshot_db_ts)
        if get_ohlcv_intraday_15m is not None:
            start_ts = pd.Timestamp(dt.datetime.combine(dt.date.fromisoformat(asof_date), dt.time(0, 0)))
            intraday_df = get_ohlcv_intraday_15m(
                tickers=sorted(snapshot_raw["ticker"].astype(str).str.upper().str.strip().unique().tolist()),
                start_ts=start_ts,
                end_ts=intraday_end_ts,
            )
            intraday_rows = int(len(intraday_df))
        print(
            f"[step98][dry-run] snapshot_source={snapshot_source} selected={snapshot_origin} "
            f"rows={len(snapshot_raw)} tickers={_unique_ticker_count(snapshot_raw)} hhmm={hhmm}"
        )
        print(f"[step98][dry-run] snapshot_ts={snapshot_db_ts}")
        print(f"[step98][dry-run] intraday_rows={intraday_rows}")
        return 0

    asof_ts = dt.datetime.now().replace(second=0, microsecond=0).isoformat()
    build_id = f"{asof_date}_{hhmm}_{dt.datetime.now().strftime('%Y%m%d%H%M%S')}"
    opt = _normalize_snapshot(snapshot_raw, asof_date=asof_date, asof_ts=asof_ts)
    opt = opt[opt["ticker"].astype(str).ne("")]
    if opt.empty:
        print("[step98] no option rows after normalization", file=sys.stderr)
        return 2
    validate_table(opt, STEP97_SNAPSHOT_REQUIRED, "step98_input_snapshot", min_rows=1)

    tickers_in_snapshot = sorted(opt["ticker"].astype(str).str.upper().str.strip().unique().tolist())
    intraday_source = "db"
    intraday_raw = pd.DataFrame()
    intraday_end_ts = _intraday_cutoff_ts(asof_date, hhmm, snapshot_db_ts)
    if get_ohlcv_intraday_15m is not None and tickers_in_snapshot:
        start_ts = pd.Timestamp(dt.datetime.combine(dt.date.fromisoformat(asof_date), dt.time(0, 0)))
        intraday_raw = get_ohlcv_intraday_15m(
            tickers=tickers_in_snapshot,
            start_ts=start_ts,
            end_ts=intraday_end_ts,
        )
    intraday_ctx = _load_intraday_context_df(intraday_raw, bars=int(args.trend_bars), deadzone=float(args.trend_deadzone))

    daily_cache: Dict[str, pd.DataFrame] = {}
    if get_ohlcv_daily is not None and tickers_in_snapshot:
        daily_start = (pd.Timestamp(asof_date) - pd.Timedelta(days=120)).date()
        daily_end = pd.Timestamp(asof_date).date()
        daily_all = get_ohlcv_daily(
            tickers=tickers_in_snapshot,
            start_date=daily_start,
            end_date=daily_end,
            source_order_override=["cache", "db", "vendor"],
        )
        if daily_all is not None and not daily_all.empty:
            for t, grp in daily_all.groupby("ticker", sort=False):
                d = grp[["date", "high", "low", "close"]].copy()
                d["date"] = pd.to_datetime(d["date"], errors="coerce").dt.date
                for c in ["high", "low", "close"]:
                    d[c] = pd.to_numeric(d[c], errors="coerce")
                d = d.dropna(subset=["date", "high", "low", "close"]).sort_values("date")
                daily_cache[str(t).upper()] = d.reset_index(drop=True)

    spot_map = _spot_map_with_source(opt, intraday_ctx, daily_map=daily_cache)
    opt["spot_used"] = opt["ticker"].map(lambda t: spot_map.get(str(t).upper().strip(), (np.nan, "missing"))[0])
    opt["spot_source"] = opt["ticker"].map(lambda t: spot_map.get(str(t).upper().strip(), (np.nan, "missing"))[1])
    opt["spot_used"] = pd.to_numeric(opt["spot_used"], errors="coerce")
    opt["spot_valid"] = opt["spot_used"].notna() & (opt["spot_used"] > 0)
    
    # Previous snapshot for d_oi / fresh flow.
    prev_opt = None
    prev_df = None
    if snapshot_origin.startswith("db:"):
        prev_df = _load_prev_snapshot_from_db(asof_date=asof_date, current_snapshot_ts=snapshot_db_ts)
    elif snapshot_file_path is not None:
        prev_df = _load_prev_snapshot_from_file(asof_date=asof_date, current_snapshot=snapshot_file_path, hhmm=hhmm)
    if prev_df is not None and not prev_df.empty:
        try:
            prev_opt = _normalize_snapshot(prev_df, asof_date=asof_date, asof_ts=asof_ts)
        except Exception:
            prev_opt = None

    opt = _add_oi_delta(opt, prev_opt)

    # Contract-level GEX.
    cp_sign = np.where(opt["cp"].eq("C"), 1.0, np.where(opt["cp"].eq("P"), -1.0, 0.0))
    gamma = pd.to_numeric(opt["gamma"], errors="coerce").fillna(0.0)
    oi = pd.to_numeric(opt["open_interest"], errors="coerce").fillna(0.0)
    mult = pd.to_numeric(opt["multiplier"], errors="coerce").fillna(100.0)
    spot = pd.to_numeric(opt["spot_used"], errors="coerce").fillna(0.0)

    # User Formula: sign * gamma * open_interest * multiplier * spot^2 * 0.01
    opt["gex"] = cp_sign * gamma * oi * mult * (spot ** 2) * 0.01
    opt["abs_gex"] = opt["gex"].abs()
    
    # Additional columns for strike aggregation.
    opt["call_gex"] = np.where(opt["cp"].eq("C"), opt["gex"], 0.0)
    opt["put_gex"] = np.where(opt["cp"].eq("P"), opt["gex"], 0.0)

    by_exp_strike = (
        opt.groupby(["ticker", "expiry", "strike"], as_index=False)
        .agg(
            gex_signed_sum=("gex", "sum"),
            gex_abs_sum=("abs_gex", "sum"),
            oi_sum=("open_interest", "sum"),
            vol_sum=("volume", "sum"),
            call_gex_sum=("call_gex", "sum"),
            put_gex_sum=("put_gex", "sum"),
        )
    )

    by_strike = (
        opt.groupby(["ticker", "strike"], as_index=False)
        .agg(
            gex_signed_sum=("gex", "sum"),
            gex_abs_sum=("abs_gex", "sum"),
            oi_sum=("open_interest", "sum"),
            vol_sum=("volume", "sum"),
            call_gex_sum=("call_gex", "sum"),
            put_gex_sum=("put_gex", "sum"),
        )
    )

    # Stamp snapshot metadata
    for prof in [by_strike, by_exp_strike]:
        prof["asof_date"] = asof_date
        prof["asof_hhmm"] = hhmm
        prof["asof_ts"] = asof_ts
        prof["schema_version"] = SCHEMA_VERSION
        prof["source_provider"] = SOURCE_PROVIDER
        prof["build_id"] = build_id

    trend_map = {}
    if not intraday_ctx.empty:
        trend_map = intraday_ctx.set_index("ticker").to_dict("index")

    rows: List[Dict[str, object]] = []
    walls_rows: List[Dict[str, object]] = []
    
    # Process each ticker
    for ticker, g in opt.groupby("ticker"):
        g = g.copy()
        spot_t = float(pd.to_numeric(g["spot_used"], errors="coerce").median())
        spot_source = str(g.get("spot_source", pd.Series(["missing"])).astype(str).mode().iloc[0] if "spot_source" in g.columns else "missing")
        spot_valid = bool(np.isfinite(spot_t) and spot_t > 0)

        # Contract-level diagnostics used for coverage accounting.
        n_contracts_raw = int(len(g))
        n_missing_oi = int(pd.to_numeric(g.get("flag_missing_oi"), errors="coerce").fillna(0).astype(int).sum()) if "flag_missing_oi" in g.columns else 0
        n_missing_gamma = int(pd.to_numeric(g.get("flag_missing_gamma"), errors="coerce").fillna(0).astype(int).sum()) if "flag_missing_gamma" in g.columns else 0
        n_missing_bid_ask = int(pd.to_numeric(g.get("flag_missing_bid_ask"), errors="coerce").fillna(0).astype(int).sum()) if "flag_missing_bid_ask" in g.columns else 0
        n_bad_strike = int(pd.to_numeric(g.get("flag_bad_strike"), errors="coerce").fillna(0).astype(int).sum()) if "flag_bad_strike" in g.columns else 0
        n_bad_expiry = int(pd.to_numeric(g.get("flag_bad_expiry"), errors="coerce").fillna(0).astype(int).sum()) if "flag_bad_expiry" in g.columns else 0
        n_contracts_valid = int(
            (
                ~pd.to_numeric(g.get("flag_bad_strike"), errors="coerce").fillna(0).astype(bool)
                & ~pd.to_numeric(g.get("flag_bad_expiry"), errors="coerce").fillna(0).astype(bool)
            ).sum()
        )

        strike_prof = by_strike[by_strike["ticker"].eq(ticker)].copy()

        # Walls
        call_wall, call_wall_str = _wall_level(strike_prof, "gex_signed_sum", mode="max")
        put_wall, put_wall_str = _wall_level(strike_prof, "gex_signed_sum", mode="min")

        # Fallback: use absolute GEX if signed walls missing
        if not np.isfinite(call_wall):
            idx = strike_prof["gex_abs_sum"].idxmax()
            call_wall = float(strike_prof.loc[idx, "strike"])
            call_wall_str = float(strike_prof.loc[idx, "gex_abs_sum"] / (strike_prof["gex_abs_sum"].abs().sum() + 1e-12))

        if not np.isfinite(put_wall):
            idx = strike_prof["gex_abs_sum"].idxmax()
            put_wall = float(strike_prof.loc[idx, "strike"])
            put_wall_str = float(strike_prof.loc[idx, "gex_abs_sum"] / (strike_prof["gex_abs_sum"].abs().sum() + 1e-12))
        
        # Pockets
        pocket_up, pocket_dn, pocket_gamma_diff, pocket_med = _pockets(
            strike_prof,
            spot=spot_t,
            q=float(args.pocket_quantile),
        )

        net_gex = float(pd.to_numeric(g["gex"], errors="coerce").sum())
        gross_gex = float(pd.to_numeric(g["abs_gex"], errors="coerce").sum())

        call_vol = float(pd.to_numeric(g[g["cp"].eq("C")]["volume"], errors="coerce").sum())
        put_vol = float(pd.to_numeric(g[g["cp"].eq("P")]["volume"], errors="coerce").sum())
        call_oi = float(pd.to_numeric(g[g["cp"].eq("C")]["open_interest"], errors="coerce").sum())
        put_oi = float(pd.to_numeric(g[g["cp"].eq("P")]["open_interest"], errors="coerce").sum())

        flow_imbalance = (call_vol - put_vol) / (call_vol + put_vol + 1e-9)
        oi_imbalance = (call_oi - put_oi) / (call_oi + put_oi + 1e-9)
        
        # Liquidity Metrics
        # median_spread_pct = median((ask-bid)/mid)
        # oi_concentration = top5_oi / total_oi
        valid_quotes = g[(g["bid"] > 0) | (g["ask"] > 0)]
        median_spread_pct = 0.0
        if not valid_quotes.empty:
            median_spread_pct = float(((valid_quotes["spread"] / valid_quotes["mid"]).median()))
        
        total_oi = float(g["open_interest"].sum())
        top5_oi = float(g.nlargest(5, "open_interest")["open_interest"].sum())
        oi_zero_flag = int(total_oi <= 0)
        oi_concentration = top5_oi / total_oi if total_oi > 0 else 1.0

        d_oi = pd.to_numeric(g.get("d_oi"), errors="coerce")
        fresh_call_oi = float(d_oi[g["cp"].eq("C")].clip(lower=0).sum()) if d_oi is not None else 0.0
        fresh_put_oi = float(d_oi[g["cp"].eq("P")].clip(lower=0).sum()) if d_oi is not None else 0.0
        fresh_flow = (fresh_call_oi - fresh_put_oi) / (fresh_call_oi + fresh_put_oi + 1e-9)

        # Regime & Bias
        gamma_bias = _determine_bias(spot_t, call_wall, put_wall, net_gex)
        gamma_regime = _determine_regime(spot_t, call_wall, put_wall, net_gex, gross_gex, pocket_up, pocket_dn, float(args.pin_pct))
        if not spot_valid:
            gamma_regime = "MISSING"
        
        # Distances
        dist_call_pct = (call_wall - spot_t) / spot_t if np.isfinite(call_wall) else np.nan
        dist_put_pct = (spot_t - put_wall) / spot_t if np.isfinite(put_wall) else np.nan

        daily_df = daily_cache.get(ticker)
        if daily_df is None:
            daily_df = pd.DataFrame()
            daily_cache[ticker] = daily_df

        atr_20d, vol_20d = _atr_vol_20d(daily_df, window=20) if not daily_df.empty else (np.nan, np.nan)
        atr_20d = float(atr_20d) if np.isfinite(atr_20d) and atr_20d > 0 else np.nan

        dist_call_atr = (call_wall - spot_t) / atr_20d if np.isfinite(call_wall) and np.isfinite(atr_20d) else np.nan
        dist_put_atr = (spot_t - put_wall) / atr_20d if np.isfinite(put_wall) and np.isfinite(atr_20d) else np.nan
        pocket_up_atr = (pocket_up - spot_t) / atr_20d if np.isfinite(pocket_up) and np.isfinite(atr_20d) else np.nan
        pocket_dn_atr = (spot_t - pocket_dn) / atr_20d if np.isfinite(pocket_dn) and np.isfinite(atr_20d) else np.nan
        pocket_strength_atr = (pocket_gamma_diff / atr_20d) if np.isfinite(pocket_gamma_diff) and np.isfinite(atr_20d) else np.nan

        zone_in_pocket = int(np.isfinite(pocket_up) and np.isfinite(pocket_dn) and (pocket_dn < spot_t < pocket_up))
        zone_in_gamma = int(np.isfinite(call_wall) and np.isfinite(put_wall) and (put_wall < spot_t < call_wall))

        gamma_mass = float(
            pd.to_numeric(g["gamma"], errors="coerce").abs().fillna(0.0).mul(
                pd.to_numeric(g["open_interest"], errors="coerce").fillna(0.0)
            ).sum()
        )
        gamma_strength = abs(net_gex) / gross_gex if np.isfinite(gross_gex) and gross_gex > 0 else 0.0

        core_reasons: List[str] = []
        if not spot_valid:
            core_reasons.append("spot_missing")
        if not np.isfinite(net_gex):
            core_reasons.append("net_gex_missing")
        if not np.isfinite(call_wall_str):
            core_reasons.append("call_wall_strength_missing")
        if not np.isfinite(put_wall_str):
            core_reasons.append("put_wall_strength_missing")
        if not _is_valid_regime(gamma_regime):
            core_reasons.append("gamma_regime_missing")
        gamma_core_valid = int(len(core_reasons) == 0)
        gamma_reason = "ok" if gamma_core_valid == 1 else ",".join(core_reasons)

        trend_info = trend_map.get(ticker, {})
        px_last = float(trend_info.get("px_last", spot_t))
        trend_state = str(trend_info.get("trend_state", "FLAT"))
        trend_slope = float(trend_info.get("trend_slope", 0.0))
        trend_slope_z = float(trend_info.get("trend_slope_z", 0.0))
        
        rows.append(
            {
                "asof_date": asof_date,
                "asof_hhmm": hhmm,
                "asof_ts": asof_ts,
                "schema_version": SCHEMA_VERSION,
                "source_provider": SOURCE_PROVIDER,
                "build_id": build_id,
                "ticker": ticker,
                "spot": spot_t,
                "spot_source": spot_source,
                "spot_valid": int(spot_valid),
                "px_last": px_last,
                "trend_state": trend_state,
                "trend_slope": trend_slope,
                "trend_slope_z": trend_slope_z,
                "net_gex": net_gex,
                "gross_gex": gross_gex,
                "gamma_bias": gamma_bias,
                "gamma_regime": gamma_regime,
                "gamma_strength": gamma_strength,
                "call_wall": call_wall,
                "put_wall": put_wall,
                "call_wall_strength": call_wall_str,
                "put_wall_strength": put_wall_str,
                "pocket_up": pocket_up,
                "pocket_dn": pocket_dn,
                "pocket_gamma_diff": pocket_gamma_diff,
                "pocket_gamma_med": pocket_med,
                "zone_in_pocket": zone_in_pocket,
                "zone_in_gamma": zone_in_gamma,
                "dist_to_call_wall_pct": dist_call_pct,
                "dist_to_put_wall_pct": dist_put_pct,
                "dist_to_call_wall_atr": dist_call_atr,
                "dist_to_put_wall_atr": dist_put_atr,
                "pocket_up_atr": pocket_up_atr,
                "pocket_dn_atr": pocket_dn_atr,
                "pocket_strength_atr": pocket_strength_atr,
                "atr_20d": atr_20d,
                "vol_20d": vol_20d,
                "gamma_mass": gamma_mass,
                "median_spread_pct": median_spread_pct,
                "oi_concentration": oi_concentration,
                "flow_imbalance": _clip(flow_imbalance),
                "oi_imbalance": _clip(oi_imbalance),
                "fresh_flow": _clip(fresh_flow),
                "fresh_call_oi": fresh_call_oi,
                "fresh_put_oi": fresh_put_oi,
                "call_vol": call_vol,
                "put_vol": put_vol,
                "call_oi": call_oi,
                "put_oi": put_oi,
                "gamma_core_valid": gamma_core_valid,
                "gamma_reason": gamma_reason,
                "n_contracts_raw": n_contracts_raw,
                "n_contracts_valid": n_contracts_valid,
                "n_missing_oi": n_missing_oi,
                "n_missing_gamma": n_missing_gamma,
                "n_missing_bid_ask": n_missing_bid_ask,
                "n_bad_strike": n_bad_strike,
                "n_bad_expiry": n_bad_expiry,
                "oi_zero_flag": oi_zero_flag,
                "is_placeholder": 0,
                "placeholder_reason": "",
            }
        )

        walls_rows.append(
            {
                "asof_date": asof_date,
                "asof_hhmm": hhmm,
                "asof_ts": asof_ts,
                "schema_version": SCHEMA_VERSION,
                "source_provider": SOURCE_PROVIDER,
                "build_id": build_id,
                "ticker": ticker,
                "call_wall": call_wall,
                "put_wall": put_wall,
                "call_wall_strength": call_wall_str,
                "put_wall_strength": put_wall_str,
            }
        )

    placeholder_count = 0
    if bool(args.include_step5b_placeholders):
        step5b_tickers = _load_step5b_tickers_for_date(Path(args.step5b_history), asof_date=asof_date)
        existing_tickers = {str(r.get("ticker") or "").upper().strip() for r in rows}
        missing_tickers = sorted(set(step5b_tickers) - existing_tickers)

        for ticker in missing_tickers:
            daily_df = daily_cache.get(ticker)
            if daily_df is None:
                daily_df = pd.DataFrame()
                daily_cache[ticker] = daily_df

            trend_info = trend_map.get(ticker, {})
            rows.append(
                _placeholder_feature_row(
                    ticker=ticker,
                    asof_date=asof_date,
                    hhmm=hhmm,
                    asof_ts=asof_ts,
                    build_id=build_id,
                    daily_df=daily_df,
                    trend_info=trend_info,
                )
            )
            walls_rows.append(
                {
                    "asof_date": asof_date,
                    "asof_hhmm": hhmm,
                    "asof_ts": asof_ts,
                    "schema_version": SCHEMA_VERSION,
                    "source_provider": SOURCE_PROVIDER,
                    "build_id": build_id,
                    "ticker": ticker,
                    "call_wall": np.nan,
                    "put_wall": np.nan,
                    "call_wall_strength": np.nan,
                    "put_wall_strength": np.nan,
                }
            )

        placeholder_count = len(missing_tickers)

    day_dir = FEATURES_ROOT / asof_date
    day_dir.mkdir(parents=True, exist_ok=True)

    features_path = day_dir / f"features_{asof_date}_{hhmm}.parquet"
    walls_path = day_dir / f"walls_{asof_date}_{hhmm}.parquet"
    ladder_path = day_dir / f"ladder_{asof_date}_{hhmm}.parquet"
    tape_path = day_dir / f"tape_{asof_date}.parquet"
    profile_path = day_dir / f"profile_{asof_date}_{hhmm}.parquet"
    profile_exp_path = day_dir / f"profile_expiry_{asof_date}_{hhmm}.parquet"

    if not rows:
        # Emit empty entry for each ticker to preserve pipeline continuity
        print("[step98] no features produced; writing empty safe placeholder", file=sys.stderr)
        features = pd.DataFrame([{
            "asof_date": asof_date,
            "asof_hhmm": hhmm,
            "asof_ts": asof_ts,
            "schema_version": SCHEMA_VERSION,
            "source_provider": SOURCE_PROVIDER,
            "build_id": build_id,
            "ticker": "UNKNOWN",
            "net_gex": np.nan,
            "call_wall": np.nan,
            "put_wall": np.nan,
            "call_wall_strength": 0.0,
            "put_wall_strength": 0.0,
            "gamma_regime": "MISSING",
            "gamma_core_valid": 0,
            "gamma_reason": "empty_chain",
        }])
        validate_table(features, STEP98_FEATURES_REQUIRED, "step98_features_output", min_rows=1)
        atomic_write_parquet(features, features_path, index=False)
        return 0

    features = pd.DataFrame(rows)
    for c, v in [
        ("schema_version", SCHEMA_VERSION),
        ("source_provider", SOURCE_PROVIDER),
        ("build_id", build_id),
    ]:
        if c not in features.columns:
            features[c] = v

    # Volatility tag (cross-sectional buckets)
    if "vol_20d" in features.columns and not features["vol_20d"].isna().all():
        v = pd.to_numeric(features["vol_20d"], errors="coerce")
        q1 = float(v.quantile(0.33))
        q2 = float(v.quantile(0.66))
        def _vol_tag(x: float) -> str:
            if not np.isfinite(x):
                return "UNKNOWN"
            if x <= q1:
                return "LOW"
            if x <= q2:
                return "MID"
            return "HIGH"
        features["vol_tag_20d"] = v.apply(_vol_tag)
    else:
        features["vol_tag_20d"] = "UNKNOWN"

    # Market regime tag (gamma regime + trend + vol)
    def _market_regime(row: pd.Series) -> str:
        gamma_regime = str(row.get("gamma_regime") or "RANGE").upper()
        trend_state = str(row.get("trend_state") or "FLAT").upper()
        vol_tag = str(row.get("vol_tag_20d") or "UNKNOWN").upper()
        in_pocket = int(pd.to_numeric(row.get("zone_in_pocket"), errors="coerce") or 0) == 1

        if gamma_regime == "PINNING":
            return "PINNING"
        if gamma_regime == "POCKET" or in_pocket:
            return "POCKET"
        if gamma_regime == "TREND" and trend_state in {"UP", "DOWN"}:
            return "TRENDING"
        if vol_tag == "HIGH" and trend_state == "FLAT":
            return "VOLATILE_RANGE"
        return "RANGE"

    features["market_regime"] = features.apply(_market_regime, axis=1)

    validate_table(features, STEP98_FEATURES_REQUIRED, "step98_features_output", min_rows=1)
    atomic_write_parquet(features, features_path, index=False)

    if args.write_walls:
        atomic_write_parquet(pd.DataFrame(walls_rows), walls_path, index=False)

    if args.write_profile:
        atomic_write_parquet(by_strike, profile_path, index=False)
    if args.write_expiry_profile:
        atomic_write_parquet(by_exp_strike, profile_exp_path, index=False)

    _append_tape(tape_path, features)

    print(f"[step98] options snapshot: Postgres av_options_chain_snapshot {asof_date} {hhmm} ({snapshot_origin})")
    print(f"[step98] intraday source: {intraday_source} rows={len(intraday_raw)}")
    print(f"[step98] features:        {features_path} ({len(features)} tickers)")
    if placeholder_count > 0:
        print(f"[step98] placeholders:    {placeholder_count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
