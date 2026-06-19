#!/usr/bin/env python3
"""
HoneyDew Step 97 - Download Options (Alpha Vantage / Questrade)

Downloads option-chain snapshots (volume + OI + greeks/IV if available)
and stores:
- raw JSON under market_data/raw/options/<source>/...
- normalized dataset under market_data/processed/options/<source>/...
- manifest JSON under market_data/processed/options/<source>/...

Inputs:
- rolling ticker list from Step 5B history (default)
- OR a custom tickers file (txt/csv/parquet)
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import random
import re
import sys
import time
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
import numpy as np

try:
    import pandas as pd
except ImportError:
    print("ERROR: pandas is required. Run: pip install pandas pyarrow requests", file=sys.stderr)
    raise

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
try:
    from utilities.env_loader import load_env, require_env, set_env
except Exception:
    load_env = None
try:
    from utilities.rate_limiter import limiter_from_env
except Exception:
    limiter_from_env = None
try:
    # Core Alpha Vantage client (handles API key + RPM limiter via utilities.rate_limiter)
    from utilities.alpha_vantage import fetch_raw, contract_id_to_symbol_id
except Exception:
    fetch_raw = None
    contract_id_to_symbol_id = None
try:
    from utilities.provider_workers import default_workers_for_provider, normalize_provider_workers
except Exception:
    default_workers_for_provider = None
    normalize_provider_workers = None
try:
    from utilities.data_access.options_snapshot import (
        ensure_options_snapshot_status_table,
        is_options_snapshot_captured,
        persist_options_snapshot_frame,
        read_options_snapshot_status_map,
        upsert_options_snapshot_status_rows,
    )
except Exception:
    ensure_options_snapshot_status_table = None
    is_options_snapshot_captured = None
    persist_options_snapshot_frame = None
    read_options_snapshot_status_map = None
    upsert_options_snapshot_status_rows = None

# Optional helper: some repos include extract_options_rows; Step97 has a defensive fallback.
try:
    from utilities.alpha_vantage import extract_options_rows
except Exception:
    extract_options_rows = None

from utilities.failure_registry import FailureRegistry
from utilities.postgres import postgres_available, query_postgres_df
from hd_pipeline import (
    STEP97_SNAPSHOT_REQUIRED,
    atomic_write_csv,
    atomic_write_json,
    atomic_write_parquet,
    atomic_write_parquet_with_csv_fallback,
    atomic_write_text,
    parquet_columns,
    require_columns,
)

if load_env is not None:
    load_env()


REPO_ROOT = Path(__file__).resolve().parents[2]
ROOT = Path(__file__).resolve().parents[1]  # HoneyDew/
DATA_DIR = ROOT / "data"
SIGNALS_DIR = DATA_DIR / "signals"
MARKET_DATA_DIR = REPO_ROOT / "market_data"

DEFAULT_TICKERS_FILE = SIGNALS_DIR / "step97_rolling_tickers_10d.parquet"
RAW_DIR = MARKET_DATA_DIR / "raw" / "options" / "questrade"
PROCESSED_DIR = MARKET_DATA_DIR / "processed" / "options" / "questrade"
STATUS_SUBDIR = "_fetch_status"
STATUS_COLS = [
    "asof_date",
    "ticker",
    "status",
    "attempts",
    "last_error_type",
    "last_error_message",
    "first_ts",
    "last_ts",
    "http_code",
    "provider",
]
FETCH_STATUS_ENUM = {
    "ok",
    "rate_limited",
    "rate_limited_final",
    "no_data",
    "schema_error",
    "http_error",
}
DB_STATUS_ALLOWED = {
    "ok",
    "no_data",
    "invalid_symbol",
    "rate_limited",
    "timeout",
    "network_error",
    "server_error",
    "parse_error",
}
RATE_LIMIT_PATTERNS = [
    "burst pattern",
    "thank you for using alpha vantage",
    "api call frequency",
    "no more than 10 requests per second",
    "rate limit",
]


def _configure_source_dirs(source: str) -> None:
    global RAW_DIR, PROCESSED_DIR
    if source == "alphavantage":
        # Keep vendor raw/processed centralized under market_data.
        suffix = "alphavantage"
        RAW_DIR = MARKET_DATA_DIR / "raw" / "options" / suffix
        PROCESSED_DIR = MARKET_DATA_DIR / "processed" / "options" / suffix
        return

    suffix = "questrade"
    RAW_DIR = MARKET_DATA_DIR / "raw" / "options" / suffix
    PROCESSED_DIR = MARKET_DATA_DIR / "processed" / "options" / suffix


LOGIN_URL = "https://login.questrade.com/oauth2/token"
ALPHA_VANTAGE_URL = "https://www.alphavantage.co/query"


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def _to_int_or_default(value: Any, default: int = 0) -> int:
    v = pd.to_numeric(value, errors="coerce")
    if pd.notna(v):
        return int(v)
    return int(default)


def _to_int_or_none(value: Any) -> Optional[int]:
    v = pd.to_numeric(value, errors="coerce")
    if pd.notna(v):
        return int(v)
    return None


def _status_path_for_date(asof_date: str) -> Path:
    return PROCESSED_DIR / STATUS_SUBDIR / f"status_{asof_date}.parquet"


def _parse_rerun_statuses(raw: str) -> set[str]:
    if not raw:
        return set()
    out = set()
    for part in str(raw).split(","):
        s = part.strip().lower()
        if not s:
            continue
        if s not in FETCH_STATUS_ENUM:
            raise ValueError(
                f"Invalid status '{s}' in --rerun-status. Allowed: {sorted(FETCH_STATUS_ENUM)}"
            )
        out.add(s)
    return out


def _parse_db_statuses(raw: str, allowed: set[str]) -> set[str]:
    if not raw:
        return set()
    out: set[str] = set()
    for part in str(raw).split(","):
        s = part.strip().lower()
        if not s:
            continue
        if s not in allowed:
            raise ValueError(f"Invalid DB status '{s}'. Allowed: {sorted(allowed)}")
        out.add(s)
    return out


def _safe_table_name(table: str) -> str:
    t = str(table or "").strip()
    if not t:
        raise ValueError("table name is required")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", t):
        raise ValueError(f"invalid table name: {table!r}")
    return t


def _load_latest_ti_for_tickers(
    tickers: List[str],
    *,
    asof_date: str,
    table: str,
) -> pd.DataFrame:
    """Read latest <= asof_date technical-indicator row per ticker from Postgres."""
    if not tickers or not postgres_available():
        return pd.DataFrame()
    table_name = _safe_table_name(table)
    names = sorted({str(t).strip().upper() for t in tickers if str(t).strip()})
    if not names:
        return pd.DataFrame()

    query = f"""
        WITH ranked AS (
          SELECT
            ticker::text AS ticker,
            session_date,
            sma_20,
            sma_50,
            sma_200,
            rsi_14,
            ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY session_date DESC) AS rn
          FROM public.{table_name}
          WHERE ticker = ANY(%s)
            AND session_date <= %s
        )
        SELECT ticker, session_date, sma_20, sma_50, sma_200, rsi_14
        FROM ranked
        WHERE rn = 1
    """
    params: List[Any] = [list(names), str(asof_date)]
    try:
        out = query_postgres_df(query, params=params)
    except Exception:
        return pd.DataFrame()
    if out is None or out.empty:
        return pd.DataFrame()
    out["ticker"] = out["ticker"].astype(str).str.upper().str.strip()
    for c in ["sma_20", "sma_50", "sma_200", "rsi_14"]:
        out[c] = pd.to_numeric(out[c], errors="coerce")
    return out


def _apply_daily_ti_filter(
    df: pd.DataFrame,
    *,
    asof_date: str,
    ti_table: str,
) -> pd.DataFrame:
    """Apply one-time daily trend filter on deduped rolling universe.

    Rules (using percent distance from close to SMAs):
      SHORT: SMA200<0 and SMA50<0 and RSI in [25,40] and SMA20>-25
      LONG : SMA200>0 and SMA50>0 and RSI in [45,80] and SMA20<35
    """
    if df is None or df.empty:
        return pd.DataFrame(columns=df.columns if df is not None else [])

    out = df.copy()
    close_col = None
    for c in ["last_close", "step05__last_close", "close"]:
        if c in out.columns:
            close_col = c
            break
    if close_col is None:
        print("[step97] WARN: TI filter skipped; close column not found in rolling source.")
        return out

    out[close_col] = pd.to_numeric(out[close_col], errors="coerce")
    ti = _load_latest_ti_for_tickers(
        out["ticker"].astype(str).str.upper().str.strip().tolist(),
        asof_date=asof_date,
        table=ti_table,
    )
    if ti.empty:
        print(f"[step97] WARN: TI filter skipped; no rows found in public.{ti_table} for <= {asof_date}.")
        return out

    out["ticker"] = out["ticker"].astype(str).str.upper().str.strip()
    out = out.merge(ti, on="ticker", how="left")
    out = out[out[close_col].notna()].copy()
    if out.empty:
        return out

    close_v = pd.to_numeric(out[close_col], errors="coerce")
    sma20_v = pd.to_numeric(out["sma_20"], errors="coerce")
    sma50_v = pd.to_numeric(out["sma_50"], errors="coerce")
    sma200_v = pd.to_numeric(out["sma_200"], errors="coerce")
    rsi_v = pd.to_numeric(out["rsi_14"], errors="coerce")

    sma20_rel = ((close_v - sma20_v) / sma20_v.replace(0, np.nan)) * 100.0
    sma50_rel = ((close_v - sma50_v) / sma50_v.replace(0, np.nan)) * 100.0
    sma200_rel = ((close_v - sma200_v) / sma200_v.replace(0, np.nan)) * 100.0

    short_ok = (
        sma200_rel.lt(0.0)
        & sma50_rel.lt(0.0)
        & rsi_v.ge(25.0)
        & rsi_v.le(40.0)
        & sma20_rel.gt(-25.0)
    )
    long_ok = (
        sma200_rel.gt(0.0)
        & sma50_rel.gt(0.0)
        & rsi_v.ge(45.0)
        & rsi_v.le(80.0)
        & sma20_rel.lt(35.0)
    )
    keep = (short_ok | long_ok).fillna(False)
    filtered = out.loc[keep].copy()

    before_n = int(len(out))
    after_n = int(len(filtered))
    print(f"[step97] TI daily filter ({asof_date}) kept {after_n}/{before_n} tickers from rolling list.")
    return filtered


def _fetch_status_to_db_status(update: Dict[str, Any]) -> Tuple[str, Optional[str]]:
    """Map Step97 fetch status values to canonical AV status-table values."""
    status = str(update.get("status") or "").strip().lower()
    err_type = str(update.get("last_error_type") or "").strip().lower()
    err_msg = str(update.get("last_error_message") or "").strip()
    err_msg_low = err_msg.lower()
    http_code = _to_int_or_none(update.get("http_code"))

    if status == "ok":
        return "ok", None
    if status == "no_data":
        return "no_data", (err_msg or "no_data")
    if status in {"rate_limited", "rate_limited_final"}:
        return "rate_limited", (err_msg or "rate_limited")
    if status == "schema_error":
        return "parse_error", (err_msg or "schema_error")
    if status == "http_error":
        if http_code == 429 or "rate limit" in err_msg_low:
            return "rate_limited", (err_msg or "HTTP 429")
        if err_type in {"timeout", "readtimeout", "connecttimeout"} or "timeout" in err_msg_low:
            return "timeout", (err_msg or "timeout")
        if err_type in {"connectionerror", "proxyerror", "sslerror"} or "network" in err_msg_low:
            return "network_error", (err_msg or "network_error")
        if "invalid api call" in err_msg_low or "invalid symbol" in err_msg_low:
            return "invalid_symbol", (err_msg or "invalid_symbol")
        if http_code is not None and int(http_code) >= 500:
            return "server_error", (err_msg or f"HTTP {http_code}")
        if http_code is not None and 400 <= int(http_code) < 500:
            if "invalid" in err_msg_low and "symbol" in err_msg_low:
                return "invalid_symbol", (err_msg or "invalid_symbol")
            return "server_error", (err_msg or f"HTTP {http_code}")
        return "server_error", (err_msg or "http_error")
    return "server_error", (err_msg or status or "server_error")


def _load_status_state(path: Path, asof_date: str, provider: str) -> Dict[str, Dict[str, Any]]:
    state: Dict[str, Dict[str, Any]] = {}
    if path.exists():
        try:
            df = pd.read_parquet(path)
        except Exception:
            df = pd.DataFrame(columns=STATUS_COLS)
    else:
        df = pd.DataFrame(columns=STATUS_COLS)

    for c in STATUS_COLS:
        if c not in df.columns:
            df[c] = np.nan

    if len(df):
        df["ticker"] = df["ticker"].astype(str).str.upper().str.strip()
        df = df[df["ticker"].ne("")]
    for _, r in df.iterrows():
        t = str(r.get("ticker") or "").upper().strip()
        if not t:
            continue
        state[t] = {
            "asof_date": str(r.get("asof_date") or asof_date),
            "ticker": t,
            "status": str(r.get("status") or "").strip().lower(),
            "attempts": _to_int_or_default(r.get("attempts"), default=0),
            "last_error_type": str(r.get("last_error_type") or ""),
            "last_error_message": str(r.get("last_error_message") or ""),
            "first_ts": str(r.get("first_ts") or ""),
            "last_ts": str(r.get("last_ts") or ""),
            "http_code": _to_int_or_none(r.get("http_code")),
            "provider": str(r.get("provider") or provider),
        }
    return state


def _save_status_state(path: Path, state: Dict[str, Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [state[k] for k in sorted(state.keys())]
    out = pd.DataFrame(rows, columns=STATUS_COLS)
    atomic_write_parquet(out, path, index=False)


def _status_monitor_dir() -> Path:
    return PROCESSED_DIR / STATUS_SUBDIR / "monitor"


def _write_status_monitor_snapshots(
    *,
    status_state: Dict[str, Dict[str, Any]],
    asof_date: str,
    hhmm: str,
    snapshot_ts: str,
    resume_skipped_rows: List[Dict[str, Any]],
) -> Dict[str, Optional[Path]]:
    monitor_dir = _status_monitor_dir()
    monitor_dir.mkdir(parents=True, exist_ok=True)

    non_ok_rows: List[Dict[str, Any]] = []
    for t in sorted(status_state.keys()):
        rec = status_state.get(t, {})
        status = str(rec.get("status") or "").strip().lower()
        if not status or status == "ok":
            continue
        non_ok_rows.append(
            {
                "asof_date": asof_date,
                "asof_hhmm": str(hhmm).zfill(4),
                "asof_ts": snapshot_ts,
                "ticker": t,
                "status": status,
                "attempts": _to_int_or_default(rec.get("attempts"), default=0),
                "last_error_type": str(rec.get("last_error_type") or ""),
                "last_error_message": str(rec.get("last_error_message") or ""),
                "http_code": _to_int_or_none(rec.get("http_code")),
                "first_ts": str(rec.get("first_ts") or ""),
                "last_ts": str(rec.get("last_ts") or ""),
                "provider": str(rec.get("provider") or "alphavantage"),
            }
        )

    non_ok_df = pd.DataFrame(non_ok_rows)
    non_ok_csv = monitor_dir / f"non_ok_{asof_date}_{str(hhmm).zfill(4)}.csv"
    atomic_write_csv(non_ok_df, non_ok_csv, index=False)

    non_ok_daily = monitor_dir / f"non_ok_daily_{asof_date}.parquet"
    if not non_ok_df.empty:
        if non_ok_daily.exists():
            try:
                prev = pd.read_parquet(non_ok_daily)
            except Exception:
                prev = pd.DataFrame()
            merged = pd.concat([prev, non_ok_df], ignore_index=True)
            dedupe_cols = [c for c in ["asof_date", "asof_hhmm", "ticker", "status"] if c in merged.columns]
            if dedupe_cols:
                merged = merged.drop_duplicates(subset=dedupe_cols, keep="last")
            atomic_write_parquet(merged, non_ok_daily, index=False)
        else:
            atomic_write_parquet(non_ok_df, non_ok_daily, index=False)

    skipped_df = pd.DataFrame(resume_skipped_rows)
    skipped_csv = monitor_dir / f"resume_skipped_{asof_date}_{str(hhmm).zfill(4)}.csv"
    atomic_write_csv(skipped_df, skipped_csv, index=False)

    skipped_daily = monitor_dir / f"resume_skipped_daily_{asof_date}.parquet"
    if not skipped_df.empty:
        if skipped_daily.exists():
            try:
                prev = pd.read_parquet(skipped_daily)
            except Exception:
                prev = pd.DataFrame()
            merged = pd.concat([prev, skipped_df], ignore_index=True)
            dedupe_cols = [c for c in ["asof_date", "asof_hhmm", "ticker", "skip_reason"] if c in merged.columns]
            if dedupe_cols:
                merged = merged.drop_duplicates(subset=dedupe_cols, keep="last")
            atomic_write_parquet(merged, skipped_daily, index=False)
        else:
            atomic_write_parquet(skipped_df, skipped_daily, index=False)

    return {
        "monitor_dir": monitor_dir,
        "non_ok_csv": non_ok_csv,
        "non_ok_daily": non_ok_daily,
        "resume_skipped_csv": skipped_csv,
        "resume_skipped_daily": skipped_daily,
    }


def _should_run_from_status(
    ticker: str,
    state: Dict[str, Dict[str, Any]],
    resume: bool,
    rerun_statuses: set[str],
) -> bool:
    if not resume:
        return True
    rec = state.get(ticker)
    if rec is None:
        return True
    cur = str(rec.get("status") or "").strip().lower()
    if rerun_statuses:
        return cur in rerun_statuses
    return cur != "ok"


def _merge_status_update(
    prev: Optional[Dict[str, Any]],
    update: Dict[str, Any],
    asof_date: str,
    provider: str,
) -> Dict[str, Any]:
    now_iso = str(update.get("last_ts") or _utc_now_iso())
    attempts_add = _to_int_or_default(update.get("attempts"), default=0)
    prev_attempts = _to_int_or_default((prev or {}).get("attempts"), default=0)
    first_ts_prev = str((prev or {}).get("first_ts") or "")

    out = {
        "asof_date": asof_date,
        "ticker": str(update.get("ticker") or (prev or {}).get("ticker") or "").upper().strip(),
        "status": str(update.get("status") or "").strip().lower(),
        "attempts": prev_attempts + max(1, attempts_add),
        "last_error_type": str(update.get("last_error_type") or ""),
        "last_error_message": str(update.get("last_error_message") or ""),
        "first_ts": first_ts_prev or now_iso,
        "last_ts": now_iso,
        "http_code": _to_int_or_none(update.get("http_code")),
        "provider": provider,
    }
    if out["status"] == "ok":
        out["last_error_type"] = ""
        out["last_error_message"] = ""
        out["http_code"] = None
    return out


def _av_api_key() -> str:
    key = os.environ.get("ALPHA_VANTAGE_API_KEY", "").strip()
    if not key:
        key = os.environ.get("ALPHAVANTAGE_API_KEY", "").strip()
    if not key:
        raise RuntimeError("ALPHA_VANTAGE_API_KEY missing")
    return key


def _is_rate_limited_text(text: str) -> bool:
    s = str(text or "").strip().lower()
    if not s:
        return False
    return any(p in s for p in RATE_LIMIT_PATTERNS)


def _classify_av_payload(raw: Dict[str, Any], rows: List[Dict[str, Any]]) -> Tuple[str, str]:
    if not isinstance(raw, dict):
        return "schema_error", "response_not_dict"

    info = str(raw.get("Information") or raw.get("Note") or "").strip()
    if info:
        if _is_rate_limited_text(info):
            return "rate_limited", info
        return "schema_error", info

    err_msg = str(raw.get("Error Message") or "").strip()
    if err_msg:
        return "schema_error", err_msg

    msg = str(raw.get("message") or "").strip()
    msg_low = msg.lower()
    if msg and ("no data for symbol" in msg_low or "no data" in msg_low):
        return "no_data", msg

    if isinstance(raw.get("data"), list) and len(raw.get("data") or []) == 0:
        return "no_data", (msg or "empty_data_list")

    if rows and len(rows) > 0:
        return "ok", ""

    has_any_shape = any(k in raw for k in ["data", "options", "contracts", "optionChain", "chain"])
    if has_any_shape:
        return "no_data", (msg or "empty_chain_rows")
    return "schema_error", f"unexpected_shape_keys={list(raw.keys())[:12]}"


def _backoff_sleep_seconds(
    attempt: int,
    base_seconds: float,
    cap_seconds: float,
) -> float:
    expo = max(0.0, float(base_seconds)) * (2.0 ** max(0, attempt - 1))
    jitter = random.uniform(0.6, 1.4)
    return min(float(cap_seconds), expo * jitter)


@dataclass
class AVFetchOutcome:
    status: str
    attempts: int
    rows: List[Dict[str, Any]]
    raw: Optional[Dict[str, Any]]
    http_code: Optional[int]
    last_error_type: str
    last_error_message: str


def _fetch_av_with_retry(
    ticker: str,
    historical: bool,
    hist_date: Optional[str],
    api_key: str,
    limiter: Optional[Any],
    inflight_sem: Optional[threading.BoundedSemaphore],
    timeout_seconds: float,
    max_attempts: int,
    backoff_base_seconds: float,
    sleep_cap_seconds: float,
) -> AVFetchOutcome:
    function = "HISTORICAL_OPTIONS" if historical else "REALTIME_OPTIONS"
    params: Dict[str, str] = {"function": function, "symbol": ticker, "apikey": api_key}
    if historical:
        if hist_date:
            params["date"] = str(hist_date)
    else:
        params["require_greeks"] = "true"

    attempts = 0
    last_http_code: Optional[int] = None
    last_error_type = ""
    last_error_message = ""

    for attempt in range(1, int(max_attempts) + 1):
        attempts = attempt
        raw: Optional[Dict[str, Any]] = None
        rows: List[Dict[str, Any]] = []
        try:
            if limiter is not None:
                limiter.acquire()
            if inflight_sem is not None:
                inflight_sem.acquire()
            try:
                r = requests.get(ALPHA_VANTAGE_URL, params=params, timeout=float(timeout_seconds))
            finally:
                if inflight_sem is not None:
                    inflight_sem.release()
            last_http_code = int(r.status_code)
            if r.status_code != 200:
                last_error_type = "http_error"
                body = (r.text or "").strip()
                last_error_message = (body[:500] if body else f"http_{r.status_code}")
                if attempt < int(max_attempts):
                    time.sleep(
                        _backoff_sleep_seconds(
                            attempt=attempt,
                            base_seconds=backoff_base_seconds,
                            cap_seconds=sleep_cap_seconds,
                        )
                    )
                    continue
                return AVFetchOutcome(
                    status="http_error",
                    attempts=attempts,
                    rows=[],
                    raw=None,
                    http_code=last_http_code,
                    last_error_type=last_error_type,
                    last_error_message=last_error_message,
                )

            try:
                raw = r.json()
            except Exception as e:
                last_error_type = "schema_error"
                last_error_message = f"json_decode_error:{type(e).__name__}"
                if attempt < int(max_attempts):
                    time.sleep(
                        _backoff_sleep_seconds(
                            attempt=attempt,
                            base_seconds=backoff_base_seconds,
                            cap_seconds=sleep_cap_seconds,
                        )
                    )
                    continue
                return AVFetchOutcome(
                    status="schema_error",
                    attempts=attempts,
                    rows=[],
                    raw=None,
                    http_code=last_http_code,
                    last_error_type=last_error_type,
                    last_error_message=last_error_message,
                )

            rows = _extract_av_rows(raw)
            status, status_msg = _classify_av_payload(raw, rows)
            if status == "rate_limited":
                last_error_type = "rate_limited"
                last_error_message = status_msg
                if attempt < int(max_attempts):
                    sleep_for = _backoff_sleep_seconds(
                        attempt=attempt,
                        base_seconds=backoff_base_seconds,
                        cap_seconds=sleep_cap_seconds,
                    )
                    print(
                        f"[alphavantage] WARN {ticker}: rate_limited attempt {attempt}/{max_attempts}. Sleep {sleep_for:.1f}s.",
                        file=sys.stderr,
                    )
                    time.sleep(sleep_for)
                    continue
                return AVFetchOutcome(
                    status="rate_limited_final",
                    attempts=attempts,
                    rows=[],
                    raw=raw,
                    http_code=last_http_code,
                    last_error_type=last_error_type,
                    last_error_message=last_error_message,
                )

            if status == "ok":
                return AVFetchOutcome(
                    status="ok",
                    attempts=attempts,
                    rows=rows,
                    raw=raw,
                    http_code=last_http_code,
                    last_error_type="",
                    last_error_message="",
                )

            return AVFetchOutcome(
                status=status,
                attempts=attempts,
                rows=[],
                raw=raw,
                http_code=last_http_code,
                last_error_type=status,
                last_error_message=status_msg,
            )

        except requests.RequestException as e:
            last_http_code = int(getattr(getattr(e, "response", None), "status_code", 0) or 0) or None
            last_error_type = "http_error"
            msg = str(e).strip()
            last_error_message = msg[:500] if msg else type(e).__name__
            if attempt < int(max_attempts):
                time.sleep(
                    _backoff_sleep_seconds(
                        attempt=attempt,
                        base_seconds=backoff_base_seconds,
                        cap_seconds=sleep_cap_seconds,
                    )
                )
                continue
            return AVFetchOutcome(
                status="http_error",
                attempts=attempts,
                rows=[],
                raw=None,
                http_code=last_http_code,
                last_error_type=last_error_type,
                last_error_message=last_error_message,
            )

    return AVFetchOutcome(
        status="http_error",
        attempts=max(1, int(max_attempts)),
        rows=[],
        raw=None,
        http_code=last_http_code,
        last_error_type=(last_error_type or "http_error"),
        last_error_message=(last_error_message or "max_attempts_exhausted"),
    )


def _qt_rate_limit() -> None:
    if limiter_from_env is None:
        return
    limiter = limiter_from_env("questrade")
    if limiter is not None:
        limiter.acquire()


def today_str() -> str:
    return dt.date.today().isoformat()


def _parse_date_from_filename(name: str) -> Optional[dt.date]:
    for prefix in ("options_", "manifest_"):
        if name.startswith(prefix):
            try:
                date_part = name[len(prefix):].split(".", 1)[0]
                return dt.date.fromisoformat(date_part)
            except Exception:
                return None
    return None


def existing_processed_dates() -> List[dt.date]:
    if not PROCESSED_DIR.exists():
        return []
    dates: List[dt.date] = []
    for p in PROCESSED_DIR.iterdir():
        if not p.is_file():
            continue
        d = _parse_date_from_filename(p.name)
        if d is not None:
            dates.append(d)
    return sorted(list(set(dates)))


def iter_dates(start: dt.date, end: dt.date) -> List[dt.date]:
    if end < start:
        return []
    out = []
    cur = start
    while cur <= end:
        out.append(cur)
        cur = cur + dt.timedelta(days=1)
    return out


def _processed_path_for_date(d: dt.date) -> Path:
    return PROCESSED_DIR / f"options_{d.isoformat()}.parquet"


def _manifest_path_for_date(d: dt.date) -> Path:
    return PROCESSED_DIR / f"manifest_{d.isoformat()}.json"


def iso_for_qt_expiry(date_str_or_iso: str) -> str:
    # Questrade returns expiryDate as full ISO with offset. We just pass through if it already looks like ISO.
    if "T" in date_str_or_iso:
        return date_str_or_iso
    return f"{date_str_or_iso}T00:00:00.000000-05:00"


def read_tickers(path: Path) -> List[str]:
    if not path.exists():
        raise FileNotFoundError(f"Tickers file not found: {path}")

    # Parquet/CSV with ticker column
    if path.suffix.lower() in {".parquet", ".csv"}:
        df = pd.read_parquet(path) if path.suffix.lower() == ".parquet" else pd.read_csv(path)
        col = None
        for c in ["ticker", "symbol", "tic"]:
            if c in df.columns:
                col = c
                break
        if col is None:
            raise ValueError(f"No ticker column found in {path}")
        tickers = (
            df[col]
            .dropna()
            .astype(str)
            .str.strip()
            .str.upper()
            .tolist()
        )
        return sorted(list(dict.fromkeys(tickers)))

    # Text file
    tickers = []
    for line in path.read_text().splitlines():
        t = line.strip().upper()
        if not t or t.startswith("#"):
            continue
        tickers.append(t)
    return sorted(list(dict.fromkeys(tickers)))


def _coerce_date(s: pd.Series) -> pd.Series:
    return pd.to_datetime(s, errors="coerce").dt.date


def _load_live_overlay_tickers() -> List[str]:
    """Return tickers that must stay inside the live Sniper monitoring surface.

    This keeps current Step114 actives, live actions, and watch/confirmed names
    from aging out of the Step97->99 refresh loop when they fall outside the
    rolling Step5B lookback window.
    """
    live_root = ROOT / "data" / "live" / "step114"
    sources = [
        (live_root / "state" / "active_positions.csv", None),
        (live_root / "signals" / "latest_actions.csv", None),
        (live_root / "signals" / "latest_candidates.csv", {"WATCH", "CONFIRMED"}),
    ]
    tickers: List[str] = []
    for path, allowed_states in sources:
        if not path.exists():
            continue
        try:
            df = pd.read_csv(path)
        except Exception:
            continue
        if df.empty or "ticker" not in df.columns:
            continue
        if allowed_states is not None and "signal_state" in df.columns:
            state = df["signal_state"].astype(str).str.upper().str.strip()
            df = df[state.isin(set(allowed_states))]
        vals = (
            df["ticker"]
            .dropna()
            .astype(str)
            .str.strip()
            .str.upper()
            .tolist()
        )
        tickers.extend([t for t in vals if t])
    return sorted(list(dict.fromkeys(tickers)))


def build_rolling_tickers(
    step5b_path: Path,
    out_path: Path,
    lookback_bdays: int = 10,
    min_action_tier: int = 2,
    min_watch_score: Optional[float] = None,
    top_n: int = 200,
    use_entry_signal: bool = True,
    use_watch_signal: bool = True,
    asof_date: Optional[str] = None,
    use_ti_filter: bool = False,
    ti_table: str = "av_technical_indicators_daily",
    include_live_overlay: bool = True,
) -> List[str]:
    """Build rolling ticker list from Step 5B history.

    Logic mirrors the Step99 rolling prefilter:
    - Keep only last N distinct signal days.
    - Keep entry/watch signals (based on CLI toggles).
    - Enforce action_tier.
    - Optional watch_score threshold.
    - De-dup to latest row per ticker.
    - Limit to top_n by watch_score when available.
    """
    if not step5b_path.exists():
        raise FileNotFoundError(f"Step5B history not found: {step5b_path}")

    cols = parquet_columns(step5b_path)
    read_cols: List[str] = []
    if cols:
        date_col = "signal_date" if "signal_date" in cols else ("asof_date" if "asof_date" in cols else None)
        if date_col is None:
            raise ValueError("Step5B history missing 'signal_date' or 'asof_date'")
        read_cols = [
            c
            for c in [
                "ticker",
                date_col,
                "entry_signal",
                "watch_signal",
                "action_tier",
                "watch_score",
                "last_close",
                "step05__last_close",
                "close",
            ]
            if c in cols
        ]
        df = pd.read_parquet(step5b_path, columns=read_cols)
    else:
        # Fallback for environments where parquet schema introspection fails.
        df = pd.read_parquet(step5b_path)
        date_col = "signal_date" if "signal_date" in df.columns else ("asof_date" if "asof_date" in df.columns else None)
        read_cols = [
            c
            for c in [
                "ticker",
                date_col,
                "entry_signal",
                "watch_signal",
                "action_tier",
                "watch_score",
                "last_close",
                "step05__last_close",
                "close",
            ]
            if c
        ]

    if "ticker" not in df.columns:
        raise ValueError("Step5B history missing 'ticker' column")
    if date_col is None:
        raise ValueError("Step5B history missing 'signal_date' or 'asof_date'")

    df["signal_date"] = _coerce_date(df[date_col])
    df = df[df["signal_date"].notna()]

    # Pick last N unique dates
    unique_dates = sorted({d for d in df["signal_date"].tolist() if d})
    if not unique_dates:
        return []
    last_dates = set(unique_dates[-int(lookback_bdays):])
    min_keep_date = min(last_dates)

    # Try parquet predicate pushdown on date for large histories.
    if cols and date_col in cols and read_cols:
        try:
            pushed = pd.read_parquet(
                step5b_path,
                columns=read_cols,
                filters=[(date_col, ">=", pd.Timestamp(min_keep_date))],
            )
            pushed["signal_date"] = _coerce_date(pushed[date_col])
            pushed = pushed[pushed["signal_date"].notna()]
            if not pushed.empty:
                df = pushed
        except Exception:
            pass

    df = df[df["signal_date"].isin(last_dates)]

    # Signal filter: (entry_signal==1) OR (watch_signal==1), subject to CLI toggles.
    entry_mask = pd.Series([False] * len(df), index=df.index)
    watch_mask = pd.Series([False] * len(df), index=df.index)
    if use_entry_signal and "entry_signal" in df.columns:
        entry_mask = pd.to_numeric(df["entry_signal"], errors="coerce").fillna(0) == 1
    if use_watch_signal and "watch_signal" in df.columns:
        watch_mask = pd.to_numeric(df["watch_signal"], errors="coerce").fillna(0) == 1

    if use_entry_signal and use_watch_signal:
        signal_mask = entry_mask | watch_mask
    elif use_entry_signal:
        signal_mask = entry_mask
    elif use_watch_signal:
        signal_mask = watch_mask
    else:
        signal_mask = pd.Series([True] * len(df), index=df.index)

    if "action_tier" in df.columns:
        tier_mask = pd.to_numeric(df["action_tier"], errors="coerce").fillna(-1) >= float(min_action_tier)
        signal_mask = signal_mask & tier_mask

    if min_watch_score is not None and "watch_score" in df.columns:
        ws = pd.to_numeric(df["watch_score"], errors="coerce")
        signal_mask = signal_mask & (ws >= float(min_watch_score))

    df = df[signal_mask]
    if df.empty:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_parquet(pd.DataFrame({"ticker": []}), out_path, index=False)
        atomic_write_text("", out_path.with_suffix(".txt"))
        return []

    # Latest per ticker in rolling window.
    if "watch_score" not in df.columns:
        df["watch_score"] = np.nan
    df["watch_score"] = pd.to_numeric(df["watch_score"], errors="coerce")
    df["_signal_ts"] = pd.to_datetime(df["signal_date"], errors="coerce")
    df = df.sort_values(
        by=["ticker", "_signal_ts", "watch_score"],
        ascending=[True, True, True],
    ).drop_duplicates(["ticker"], keep="last")

    if bool(use_ti_filter):
        eff_asof = str(asof_date or dt.date.today().isoformat())
        df = _apply_daily_ti_filter(df, asof_date=eff_asof, ti_table=str(ti_table))
        if df.empty:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_parquet(pd.DataFrame({"ticker": []}), out_path, index=False)
            atomic_write_text("", out_path.with_suffix(".txt"))
            return []

    # Top-N by watch_score when available; otherwise by recency.
    if top_n and top_n > 0:
        df = df.sort_values(
            by=["watch_score", "_signal_ts"],
            ascending=[False, False],
        ).head(int(top_n))

    tickers = (
        df["ticker"]
        .dropna()
        .astype(str)
        .str.strip()
        .str.upper()
        .tolist()
    )
    tickers = sorted(list(dict.fromkeys(tickers)))

    if include_live_overlay:
        overlay = _load_live_overlay_tickers()
        if overlay:
            base = list(tickers)
            tickers = list(dict.fromkeys(base + overlay))
            extras = sorted(set(tickers) - set(base))
            if extras:
                print(
                    f"[step97] Added {len(extras)} live overlay tickers from Step114 state/actions/candidates: "
                    + ",".join(extras[:20])
                    + ("..." if len(extras) > 20 else "")
                )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_parquet(pd.DataFrame({"ticker": tickers}), out_path, index=False)
    txt_path = out_path.with_suffix(".txt")
    atomic_write_text("\n".join(tickers) + "\n", txt_path)
    return tickers


@dataclass
class QuestradeSession:
    api_server: str
    access_token: str
    refresh_token: str
    expires_in: int


def load_refresh_token() -> str:
    from utilities.questrade_state import load_questrade_state
    load_questrade_state()
    return require_env("QT_REFRESH_TOKEN")


def save_refresh_token(token: str) -> None:
    from utilities.questrade_state import persist_questrade_state
    persist_questrade_state({"QT_REFRESH_TOKEN": token.strip()})


def redeem_refresh_token(refresh_token: str) -> QuestradeSession:
    # Retry schedule on failure: immediate -> wait 5 min -> wait 10 min -> fail
    waits = [0, 300, 600]
    last_err: Optional[Exception] = None
    for i, wait_s in enumerate(waits, start=1):
        if wait_s:
            print(f"[questrade] WARN: token exchange failed. Waiting {wait_s}s before retry {i}/{len(waits)}")
            time.sleep(wait_s)
        try:
            _qt_rate_limit()
            r = requests.get(
                LOGIN_URL,
                params={"grant_type": "refresh_token", "refresh_token": refresh_token},
                timeout=30,
            )
        except Exception as e:
            last_err = e
            continue

        if r.status_code == 200:
            j = r.json()
            return QuestradeSession(
                api_server=j["api_server"].rstrip("/") + "/",
                access_token=j["access_token"],
                refresh_token=j["refresh_token"],
                expires_in=int(j.get("expires_in", 0)),
            )

        last_err = RuntimeError(f"Questrade token exchange failed: {r.status_code} {r.text.strip()}")
        if i < len(waits):
            continue

    raise RuntimeError(str(last_err) if last_err else "Questrade token exchange failed")


def qt_headers(access_token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"}


def qt_get(s: requests.Session, base: str, path: str, token: str, params: Optional[dict] = None) -> dict:
    url = base.rstrip("/") + "/v1/" + path.lstrip("/")
    _qt_rate_limit()
    r = s.get(url, headers=qt_headers(token), params=params, timeout=30)
    r.raise_for_status()
    return r.json()


def qt_post(s: requests.Session, base: str, path: str, token: str, payload: dict) -> dict:
    url = base.rstrip("/") + "/v1/" + path.lstrip("/")
    _qt_rate_limit()
    r = s.post(url, headers=qt_headers(token), data=json.dumps(payload), timeout=60)
    r.raise_for_status()
    return r.json()


def qt_symbol_search(s: requests.Session, base: str, token: str, ticker: str) -> Optional[int]:
    # docs: GET symbols/search with prefix
    j = qt_get(s, base, "symbols/search", token, params={"prefix": ticker})
    results = j.get("symbols", []) or j.get("results", []) or []
    # pick exact match first
    exact = [x for x in results if str(x.get("symbol", "")).upper() == ticker]
    pick = exact[0] if exact else (results[0] if results else None)
    if not pick:
        return None
    return int(pick["symbolId"])


def qt_underlying_quote(s: requests.Session, base: str, token: str, symbol_id: int) -> Optional[float]:
    j = qt_get(s, base, f"markets/quotes/{symbol_id}", token)
    quotes = j.get("quotes") or j.get("quote") or []
    if isinstance(quotes, dict):
        quotes = [quotes]
    if not quotes:
        return None
    q = quotes[0]
    # lastTradePrice is best, fallback to bid/ask mid
    last = q.get("lastTradePrice")
    if last is not None:
        try:
            return float(last)
        except Exception:
            pass
    bid = q.get("bidPrice")
    ask = q.get("askPrice")
    if bid is not None and ask is not None:
        try:
            return (float(bid) + float(ask)) / 2.0
        except Exception:
            pass
    return None


def qt_option_chain(s: requests.Session, base: str, token: str, underlying_id: int) -> List[dict]:
    j = qt_get(s, base, f"symbols/{underlying_id}/options", token)
    # Questrade returns `optionChain` for this endpoint.
    chain = j.get("optionChain")
    if chain is None:
        # backward/defensive fallbacks
        chain = j.get("options") or j.get("symbols")
    return chain or []


def flatten_chain(chain: List[dict], ticker: str) -> Tuple[List[str], Dict[int, Dict[str, Any]]]:
    """
    Returns:
    - expiries list (ISO strings)
    - map: option_symbol_id -> {expiry, strike, cp, optionRoot}
    """
    expiries: List[str] = []
    opt_map: Dict[int, Dict[str, Any]] = {}

    for exp_block in chain:
        expiry = exp_block.get("expiryDate")
        if not expiry:
            continue
        expiries.append(expiry)
        roots = exp_block.get("chainPerRoot") or []
        for root_block in roots:
            root = root_block.get("root") or root_block.get("optionRoot") or ticker
            multiplier = root_block.get("multiplier")
            try:
                multiplier = float(multiplier) if multiplier is not None else 100.0
            except Exception:
                multiplier = 100.0
            strikes = root_block.get("chainPerStrikePrice") or []
            for st in strikes:
                strike = st.get("strikePrice")
                call_id = st.get("callSymbolId")
                put_id = st.get("putSymbolId")
                if strike is None:
                    continue
                if call_id:
                    opt_map[int(call_id)] = {
                        "ticker": ticker,
                        "expiry": expiry,
                        "strike": float(strike),
                        "cp": "C",
                        "optionRoot": root,
                        "symbolId": int(call_id),
                        "multiplier": multiplier,
                    }
                if put_id:
                    opt_map[int(put_id)] = {
                        "ticker": ticker,
                        "expiry": expiry,
                        "strike": float(strike),
                        "cp": "P",
                        "optionRoot": root,
                        "symbolId": int(put_id),
                        "multiplier": multiplier,
                    }

    expiries = sorted(list(dict.fromkeys(expiries)))
    return expiries, opt_map


def chunk_list(xs: List[Any], n: int) -> List[List[Any]]:
    return [xs[i : i + n] for i in range(0, len(xs), n)]


def build_filters_for_expiry(
    underlying_id: int,
    expiry_iso: str,
    spot: Optional[float],
    pct_band: float,
    use_band: bool = True,
) -> List[dict]:
    """Build Questrade option quote filters for a given expiry.

    Notes:
    - Questrade expects minStrikePrice/maxStrikePrice (camelCase).
    - Some symbols reject banded requests; caller may retry with use_band=False.
    """
    filt: List[dict] = []
    mn: Optional[float] = None
    mx: Optional[float] = None

    if use_band and spot and spot > 0:
        mn = max(0.01, spot * (1.0 - pct_band))
        mx = spot * (1.0 + pct_band)

    for opt_type in ["Call", "Put"]:
        d: Dict[str, Any] = {
            "optionType": opt_type,
            "underlyingId": underlying_id,
            "expiryDate": expiry_iso,
        }
        if mn is not None and mx is not None:
            d["minStrikePrice"] = mn
            d["maxStrikePrice"] = mx
        filt.append(d)

    return filt


def fetch_option_quotes(
    s: requests.Session,
    base: str,
    token: str,
    filters: List[dict],
    max_filters_per_post: int,
    sleep_s: float,
) -> List[dict]:
    out: List[dict] = []
    for filt_chunk in chunk_list(filters, max_filters_per_post):
        payload = {"filters": filt_chunk}
        j = qt_post(s, base, "markets/quotes/options", token, payload)
        quotes = j.get("optionQuotes") or j.get("quotes") or []
        if isinstance(quotes, dict):
            quotes = [quotes]
        out.extend(quotes)
        if sleep_s > 0:
            time.sleep(sleep_s)
    return out


def normalize_quotes(quotes: List[dict], opt_map: Dict[int, Dict[str, Any]], asof_date: str) -> pd.DataFrame:
    rows = []
    for q in quotes:
        sid = q.get("symbolId")
        if sid is None:
            continue
        sid = int(sid)
        meta = opt_map.get(sid)
        if not meta:
            # sometimes symbolId can be missing from map due to strike band mismatch or chain differences
            continue
        rows.append(
            {
                "date": asof_date,
                "ticker": meta["ticker"],
                "expiry": meta["expiry"],
                "strike": meta["strike"],
                "cp": meta["cp"],
                "symbolId": sid,
                "multiplier": meta.get("multiplier", 100.0),
                "bid": q.get("bidPrice"),
                "ask": q.get("askPrice"),
                "last": q.get("lastTradePrice"),
                "volume": q.get("volume"),
                "openInterest": q.get("openInterest"),
                "iv": q.get("volatility"),
                "volatility": q.get("volatility"),
                "delta": q.get("delta"),
                "gamma": q.get("gamma"),
                "gex": None,
                "gex_abs": None,
                "gex_signed": None,
                "theta": q.get("theta"),
                "vega": q.get("vega"),
                "rho": q.get("rho"),
                "delay": q.get("delay"),
            }
        )
    df = pd.DataFrame(rows)
    if not df.empty:
        # Compute simple contract-level GEX proxy using only data we have.
        # Note: This is NOT dollar-GEX (which needs spot^2 and rate assumptions). This is an OI-weighted gamma proxy.
        if "multiplier" not in df.columns:
            df["multiplier"] = 100.0
        df["multiplier"] = pd.to_numeric(df["multiplier"], errors="coerce").fillna(100.0).astype(float)
        df["openInterest"] = pd.to_numeric(df.get("openInterest"), errors="coerce")
        df["gamma"] = pd.to_numeric(df.get("gamma"), errors="coerce")

        gex = df["gamma"] * df["openInterest"] * df["multiplier"]
        df["gex"] = gex
        df["gex_abs"] = gex.abs()
        # Calls positive, puts negative (common convention for strike-level aggregation)
        df["gex_signed"] = gex.where(df["cp"].astype(str).str.upper().eq("C"), -gex)
        if "volatility" not in df.columns and "iv" in df.columns:
            df["volatility"] = df["iv"]
        # enforce dtypes lightly
        for c in ["bid", "ask", "last", "strike", "iv", "volatility", "delta", "gamma", "theta", "vega", "rho"]:
            if c in df.columns:
                df[c] = pd.to_numeric(df[c], errors="coerce")
        for c in ["volume", "openInterest", "symbolId", "delay"]:
            if c in df.columns:
                df[c] = pd.to_numeric(df[c], errors="coerce").astype("Int64")
    return df


def _av_cp(value: Any) -> str:
    s = str(value or "").strip().upper()
    if s in {"CALL", "C"}:
        return "C"
    if s in {"PUT", "P"}:
        return "P"
    return s[:1] if s else ""


def _extract_av_rows(raw: Dict[str, Any]) -> List[Dict[str, Any]]:
    if extract_options_rows is not None:
        try:
            rows = extract_options_rows(raw)
            return rows if isinstance(rows, list) else []
        except Exception:
            pass
    rows = raw.get("data")
    if isinstance(rows, list):
        return rows
    for k in ["options", "option_chain", "realtime_options", "historical_options", "chains", "contracts", "option"]:
        v = raw.get(k)
        if isinstance(v, list):
            return v
    return []


def normalize_av_quotes(
    rows: List[dict],
    asof_date: str,
    asof_ts: Optional[str] = None,
    ticker_override: Optional[str] = None,
) -> pd.DataFrame:
    asof_ts_use = asof_ts or dt.datetime.utcnow().replace(microsecond=0).isoformat()
    out_rows: List[Dict[str, Any]] = []
    for r in rows:
        contract_id = r.get("contractID") or r.get("contractId") or r.get("contract_id")
        symbol_id = contract_id_to_symbol_id(contract_id) if (contract_id_to_symbol_id and contract_id) else 0
        ticker_val = str(ticker_override or r.get("symbol") or "").strip().upper()
        cp = _av_cp(r.get("type") or r.get("option_type") or r.get("cp"))
        open_interest = r.get("open_interest")
        if open_interest is None:
            open_interest = r.get("openInterest")
        iv = r.get("implied_volatility")
        if iv is None:
            iv = r.get("iv")
        spot = r.get("underlying_price")
        if spot is None:
            spot = r.get("spot")
        out_rows.append(
            {
                "date": asof_date,
                "asof_date": asof_date,
                "asof_ts": asof_ts_use,
                "ticker": ticker_val,
                "contractID": contract_id,
                "contractId": contract_id,
                "expiry": r.get("expiration") or r.get("expiry") or r.get("expiration_date"),
                "strike": r.get("strike"),
                "cp": cp,
                "symbolId": symbol_id,
                "multiplier": 100.0,
                "bid": r.get("bid"),
                "bid_size": r.get("bid_size"),
                "ask": r.get("ask"),
                "ask_size": r.get("ask_size"),
                "last": r.get("last"),
                "mark": r.get("mark"),
                "volume": r.get("volume"),
                "open_interest": open_interest,
                "openInterest": open_interest,
                "iv": iv,
                "volatility": iv,
                "delta": r.get("delta"),
                "gamma": r.get("gamma"),
                "gex": None,
                "gex_abs": None,
                "gex_signed": None,
                "theta": r.get("theta"),
                "vega": r.get("vega"),
                "rho": r.get("rho"),
                "delay": None,
                "spot": spot,
            }
        )
    df = pd.DataFrame(out_rows)
    if not df.empty:
        df["multiplier"] = pd.to_numeric(df.get("multiplier"), errors="coerce").fillna(100.0).astype(float)
        for c in [
            "bid",
            "ask",
            "last",
            "mark",
            "strike",
            "iv",
            "volatility",
            "delta",
            "gamma",
            "theta",
            "vega",
            "rho",
            "spot",
        ]:
            if c in df.columns:
                df[c] = pd.to_numeric(df[c], errors="coerce")
        for c in ["volume", "open_interest", "openInterest", "symbolId", "bid_size", "ask_size"]:
            if c in df.columns:
                df[c] = pd.to_numeric(df[c], errors="coerce").astype("Int64")

        df["open_interest"] = pd.to_numeric(df.get("open_interest"), errors="coerce")
        df["openInterest"] = df["open_interest"]
        df["gamma"] = pd.to_numeric(df.get("gamma"), errors="coerce")
        gex = df["gamma"] * df["open_interest"] * df["multiplier"]
        df["gex"] = gex
        df["gex_abs"] = gex.abs()
        df["gex_signed"] = gex.where(df["cp"].astype(str).str.upper().eq("C"), -gex)

        # Step98 data quality flags.
        df["mid"] = pd.to_numeric(df.get("mark"), errors="coerce")
        need_mid = df["mid"].isna()
        bid = pd.to_numeric(df.get("bid"), errors="coerce")
        ask = pd.to_numeric(df.get("ask"), errors="coerce")
        df.loc[need_mid, "mid"] = ((bid + ask) / 2.0)[need_mid]
        df["spread"] = ask - bid
        df["ok_greeks"] = (
            pd.to_numeric(df.get("gamma"), errors="coerce").notna()
            & pd.to_numeric(df.get("delta"), errors="coerce").notna()
            & pd.to_numeric(df.get("iv"), errors="coerce").notna()
        )
        df["ok_oi"] = pd.to_numeric(df.get("open_interest"), errors="coerce").fillna(0.0) > 0
        df["ok_quote"] = (bid > 0.0) & (ask > 0.0)
    return df


def main() -> int:
    p = argparse.ArgumentParser()
    default_workers = int(os.getenv("QM_WORKERS", "4"))
    if default_workers_for_provider is not None:
        default_workers = default_workers_for_provider("alphavantage", fallback=default_workers)
    p.add_argument("--source", default="alphavantage", choices=["alphavantage", "questrade"])
    p.add_argument(
        "--historical",
        action="store_true",
        help="Alpha Vantage only: use HISTORICAL_OPTIONS instead of realtime",
    )
    p.add_argument(
        "--tickers-file",
        default=str(DEFAULT_TICKERS_FILE),
        help="Path to a ticker list (txt/csv/parquet). Default: HoneyDew/data/signals/step97_rolling_tickers_10d.parquet",
    )
    p.add_argument(
        "--build-rolling",
        action="store_true",
        help="Build rolling ticker list from Step5B history before download",
    )
    p.add_argument(
        "--build-rolling-only",
        action="store_true",
        help="Build rolling ticker list and exit without fetching options.",
    )
    p.add_argument(
        "--step5b-history",
        default=str(SIGNALS_DIR / "step5b_enriched_history.parquet"),
        help="Path to Step5B history parquet",
    )
    p.add_argument(
        "--rolling-out",
        default=str(SIGNALS_DIR / "step97_rolling_tickers_10d.parquet"),
        help="Output path for rolling tickers parquet",
    )
    p.add_argument("--rolling-bdays", type=int, default=10, help="Lookback business days for rolling tickers")
    p.add_argument(
        "--no-live-overlay",
        dest="include_live_overlay",
        action="store_false",
        default=True,
        help="Do not force current Step114 active/actions/watch names into the Step97 rolling universe.",
    )
    p.add_argument(
        "--use-ti-filter",
        action="store_true",
        default=False,
        help="Apply one-time daily SMA/RSI filter using Postgres technical indicators while building rolling list.",
    )
    p.add_argument(
        "--ti-table",
        default="av_technical_indicators_daily",
        help="Technical indicator table (public schema) used by --use-ti-filter.",
    )
    p.add_argument("--min-action-tier", type=int, default=2, help="Minimum action_tier to include")
    p.add_argument("--min-watch-score", type=float, default=None, help="Optional watch_score floor for rolling tickers")
    p.add_argument("--top-n", type=int, default=200, help="Maximum tickers from rolling filter")
    p.add_argument("--use-entry-signal", action="store_true", default=True, help="Require entry_signal == 1")
    p.add_argument("--no-entry-signal", dest="use_entry_signal", action="store_false", help="Ignore entry_signal")
    p.add_argument("--use-watch-signal", action="store_true", default=True, help="Allow watch_signal == 1")
    p.add_argument("--no-watch-signal", dest="use_watch_signal", action="store_false", help="Ignore watch_signal")
    p.add_argument("--date", default="today", help="YYYY-MM-DD or 'today'")
    p.add_argument("--asof-hhmm", default="auto", help="Snapshot time bucket HHMM (default: now)")
    p.add_argument(
        "--refresh-days",
        type=int,
        default=0,
        help="Deprecated (Questrade is live-only). Kept for compatibility; ignored.",
    )
    p.add_argument("--max-expiries", type=int, default=8)
    p.add_argument("--pct-band", type=float, default=0.60, help="Strike band around spot, eg 0.60 = +/-60%%")
    p.add_argument("--max-filters-per-post", type=int, default=20)
    p.add_argument("--sleep", type=float, default=0.25, help="Sleep between POSTs to be polite")
    p.add_argument("--workers", type=int, default=default_workers, help="Parallel workers for ticker processing")
    p.add_argument("--raw", action="store_true", default=True, help="Also write raw JSON per ticker (default ON)")
    p.add_argument("--no-raw", dest="raw", action="store_false", help="Disable raw JSON writes")
    p.add_argument(
        "--raw-layout",
        default="date",
        choices=["date"],
        help="Raw JSON layout (canonical): .../raw/options/<source>/<YYYY-MM-DD>/<TICKER>.json",
    )
    p.add_argument(
        "--overwrite-raw",
        action="store_true",
        default=True,
        help="Overwrite existing raw JSON file for the same ticker/date if it already exists",
    )
    p.add_argument("--no-overwrite-raw", dest="overwrite_raw", action="store_false", help="Disable raw JSON overwrite")
    p.add_argument("--rate-limit-sleep-s", type=float, default=60.0, help="Sleep on HTTP 429 before retry (seconds)")
    p.add_argument("--rate-limit-retries", type=int, default=2, help="Retries on HTTP 429")
    p.add_argument("--max-attempts", type=int, default=10, help="Max attempts per ticker-date for Alpha Vantage fetch")
    p.add_argument(
        "--backoff-base-seconds",
        type=float,
        default=2.0,
        help="Base sleep seconds for exponential backoff (rate_limited/http_error)",
    )
    p.add_argument(
        "--sleep-cap-seconds",
        type=float,
        default=120.0,
        help="Maximum sleep seconds for retry backoff",
    )
    p.add_argument(
        "--requests-per-minute",
        type=int,
        default=0,
        help="Override shared Alpha Vantage RPM limiter (0 uses env defaults)",
    )
    p.add_argument(
        "--max-inflight",
        type=int,
        default=1,
        help="Max concurrent in-flight Alpha Vantage HTTP requests within this process",
    )
    p.add_argument("--resume", action="store_true", default=True, help="Resume mode: skip rows based on status ledger (default ON)")
    p.add_argument("--no-resume", dest="resume", action="store_false", help="Disable resume and refetch all tickers")
    p.add_argument(
        "--rerun-status",
        default="",
        help="Comma-separated status values to rerun in resume mode, e.g. rate_limited_final,no_data,schema_error",
    )
    p.add_argument(
        "--snapshot-status-table",
        default="av_options_snapshot_ticker_status",
        help="Postgres status table (public schema) for Step97 snapshot fetch status.",
    )
    p.add_argument(
        "--use-db-status",
        action="store_true",
        default=True,
        help="Use Postgres snapshot status table to skip persistent non-optionable tickers (default ON).",
    )
    p.add_argument(
        "--no-db-status",
        dest="use_db_status",
        action="store_false",
        help="Disable Postgres snapshot status skip logic.",
    )
    p.add_argument(
        "--db-skip-status",
        default="no_data,invalid_symbol",
        help="Comma-separated DB statuses to skip when --use-db-status is ON.",
    )
    p.add_argument(
        "--db-rerun-status",
        default="",
        help="Optional comma-separated DB statuses to force rerun (overrides --db-skip-status).",
    )
    p.add_argument(
        "--append",
        dest="append",
        action="store_true",
        default=True,
        help="Append/merge into existing processed daily file (default: ON). Dedupe by date,ticker,expiry,cp,strike,symbolId",
    )
    p.add_argument(
        "--no-append",
        dest="append",
        action="store_false",
        help="Disable append/merge and overwrite the processed daily file",
    )
    p.add_argument(
        "--write-db",
        dest="write_db",
        action="store_true",
        default=True,
        help="Persist processed snapshot rows into Postgres options tables (default: ON).",
    )
    p.add_argument(
        "--no-write-db",
        dest="write_db",
        action="store_false",
        help="Disable Postgres persistence and only write filesystem artifacts.",
    )
    p.add_argument(
        "--ignore-failure-registry",
        action="store_true",
        help="Ignore failure registry and retry all",
    )
    self_args = p.parse_args()
    try:
        rerun_statuses = _parse_rerun_statuses(self_args.rerun_status)
    except ValueError as e:
        print(f"[step97] {e}", file=sys.stderr)
        return 2
    try:
        db_skip_statuses = _parse_db_statuses(self_args.db_skip_status, DB_STATUS_ALLOWED)
        db_rerun_statuses = _parse_db_statuses(self_args.db_rerun_status, DB_STATUS_ALLOWED)
    except ValueError as e:
        print(f"[step97] {e}", file=sys.stderr)
        return 2

    asof = today_str() if self_args.date == "today" else self_args.date
    # Disable resume if we are fetching 'today' (intraday mode)
    if self_args.date == "today":
        self_args.resume = False
        print("[step97] Intraday mode detected ('today'). Disabling resume to ensure fresh data.")
    
    hist_date = None if self_args.date == "today" else asof
    now_local = dt.datetime.now()
    snapshot_hhmm = now_local.strftime("%H%M") if str(self_args.asof_hhmm).lower() == "auto" else str(self_args.asof_hhmm).zfill(4)
    snapshot_ts = now_local.replace(second=0, microsecond=0).isoformat()

    default_tick_file = Path(DEFAULT_TICKERS_FILE)
    tick_file = Path(self_args.tickers_file)

    if self_args.build_rolling:
        tickers = build_rolling_tickers(
            step5b_path=Path(self_args.step5b_history),
            out_path=Path(self_args.rolling_out),
            lookback_bdays=int(self_args.rolling_bdays),
            min_action_tier=int(self_args.min_action_tier),
            min_watch_score=self_args.min_watch_score,
            top_n=int(self_args.top_n),
            use_entry_signal=bool(self_args.use_entry_signal),
            use_watch_signal=bool(self_args.use_watch_signal),
            asof_date=asof,
            use_ti_filter=bool(self_args.use_ti_filter),
            ti_table=str(self_args.ti_table),
            include_live_overlay=bool(self_args.include_live_overlay),
        )
        if not tickers:
            print("[step97] No tickers after rolling filter.", file=sys.stderr)
            return 2
        tick_file = Path(self_args.rolling_out)
        if bool(self_args.build_rolling_only):
            print(f"[step97] Built rolling ticker list only: {tick_file} (tickers={len(tickers)})")
            return 0
    else:
        tickers = read_tickers(tick_file)
        if not tickers:
            print(f"No tickers found in tickers file: {tick_file}", file=sys.stderr)
            return 2

    _configure_source_dirs(self_args.source)

    av_api_key = ""
    av_limiter = None
    av_inflight_sem: Optional[threading.BoundedSemaphore] = None

    if self_args.source == "questrade":
        refresh = load_refresh_token()
        qt = redeem_refresh_token(refresh)
        save_refresh_token(qt.refresh_token)  # keep it fresh for next run

        base = qt.api_server
        token = qt.access_token
    else:
        try:
            av_api_key = _av_api_key()
        except Exception as e:
            print(f"[alphavantage] ERROR: {e}", file=sys.stderr)
            return 2
        if limiter_from_env is not None:
            try:
                av_limiter = limiter_from_env(
                    "alphavantage",
                    rpm=(int(self_args.requests_per_minute) if int(self_args.requests_per_minute or 0) > 0 else 0),
                )
            except Exception:
                av_limiter = None
        av_inflight_sem = threading.BoundedSemaphore(max(1, int(self_args.max_inflight or 1)))
        rpm_mode = int(self_args.requests_per_minute or 0)
        if rpm_mode > 0:
            print(f"[alphavantage] Rate limiter: rpm={rpm_mode}, max_inflight={int(self_args.max_inflight or 1)}")
        else:
            print(
                f"[alphavantage] Rate limiter: rpm=env/default, max_inflight={int(self_args.max_inflight or 1)}"
            )

    if normalize_provider_workers is not None:
        self_args.workers, worker_note = normalize_provider_workers(self_args.source, self_args.workers, option_name="--workers")
        if worker_note:
            print(worker_note)

    # Fetch a single-date snapshot.
    asof_date = dt.date.fromisoformat(asof)
    dates_to_fetch = [asof_date]

    if self_args.source == "questrade" and _processed_path_for_date(asof_date).exists():
        print(f"[{self_args.source}] NOTE: processed file exists for date; will append/merge if enabled.")

    # Thread-local sessions for parallel runs
    _tls = threading.local()

    def _session() -> requests.Session:
        s = getattr(_tls, "session", None)
        if s is None:
            s = requests.Session()
            _tls.session = s
        return s

    for d in dates_to_fetch:
        asof = d.isoformat()

        if self_args.source == "alphavantage":
            RAW_DAY_DIR = RAW_DIR / asof / snapshot_hhmm
            PROCESSED_DAY_DIR = PROCESSED_DIR / asof
            RAW_DAY_DIR.mkdir(parents=True, exist_ok=True)
            PROCESSED_DAY_DIR.mkdir(parents=True, exist_ok=True)
            candidate_out_path = PROCESSED_DAY_DIR / f"options_{asof}_{snapshot_hhmm}.parquet"
        else:
            # Canonical raw layout: date-partitioned.
            RAW_DAY_DIR = RAW_DIR / asof
            RAW_DAY_DIR.mkdir(parents=True, exist_ok=True)
            PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
            candidate_out_path = PROCESSED_DIR / f"options_{asof}.parquet"

        # DB-first short-circuit: if this snapshot is already captured and a processed
        # artifact exists, skip redundant vendor calls.
        if (
            bool(self_args.write_db)
            and self_args.source == "alphavantage"
            and is_options_snapshot_captured is not None
        ):
            try:
                already = is_options_snapshot_captured(
                    asof,
                    snapshot_hhmm,
                    provider_used="AV",
                    min_captured_tickers=int(len(tickers)),
                )
            except Exception:
                already = False
            if already and (candidate_out_path.exists() or candidate_out_path.with_suffix(".csv").exists()):
                print(
                    f"[{self_args.source}] SKIP {asof} {str(snapshot_hhmm).zfill(4)} "
                    f"(already captured in DB + processed artifact exists)"
                )
                continue

        all_frames = []
        failed = []
        lock = threading.Lock()

        # capture args for inner retry helper
        args_rate_limit_sleep_s = self_args.rate_limit_sleep_s
        args_rate_limit_retries = int(self_args.rate_limit_retries or 0)

        def _with_429_retry(fn, *args, **kwargs):
            for i in range(args_rate_limit_retries + 1):
                try:
                    return fn(*args, **kwargs)
                except requests.HTTPError as e:
                    status = getattr(e.response, "status_code", None)
                    if status == 429 and i < args_rate_limit_retries:
                        sleep_for = args_rate_limit_sleep_s * (i + 1)
                        print(
                            f"[{self_args.source}] WARN: rate limit hit (http_429). Sleep {sleep_for:.0f}s then retry {i+1}/{args_rate_limit_retries}",
                            file=sys.stderr,
                        )
                        time.sleep(sleep_for)
                        continue
                    raise
                except RuntimeError as e:
                    # Alpha Vantage rate limiting comes back as HTTP 200 with a 'Note' field.
                    msg = str(e).lower()
                    if ("rate_limited" in msg or "alphavantage_rate_limited" in msg) and i < args_rate_limit_retries:
                        sleep_for = args_rate_limit_sleep_s * (i + 1)
                        print(
                            f"[{self_args.source}] WARN: rate limited (alphavantage_note). Sleep {sleep_for:.0f}s then retry {i+1}/{args_rate_limit_retries}",
                            file=sys.stderr,
                        )
                        time.sleep(sleep_for)
                        continue
                    raise

        def _process_ticker(t: str) -> Tuple[Optional["pd.DataFrame"], Optional[dict], Optional[Dict[str, Any]]]:
            s = _session()
            try:
                if self_args.source == "questrade":
                    uid = _with_429_retry(qt_symbol_search, s, base, token, t)
                    if uid is None:
                        return (
                            None,
                            {"ticker": t, "error": "symbol_search_not_found"},
                            None,
                        )

                    spot = _with_429_retry(qt_underlying_quote, s, base, token, uid)
                    chain = _with_429_retry(qt_option_chain, s, base, token, uid)
                    expiries, opt_map = flatten_chain(chain, t)
                    expiries = expiries[: max(0, self_args.max_expiries)]

                    if not expiries or not opt_map:
                        return (
                            None,
                            {"ticker": t, "error": "not_optionable_or_no_chain"},
                            None,
                        )

                    filters: List[dict] = []
                    for ex in expiries:
                        filters.extend(build_filters_for_expiry(uid, ex, spot, self_args.pct_band, use_band=True))

                    try:
                        quotes = _with_429_retry(
                            fetch_option_quotes, s, base, token, filters, self_args.max_filters_per_post, self_args.sleep
                        )
                    except requests.HTTPError as e:
                        if getattr(e.response, "status_code", None) == 400:
                            # Retry once without strike band in case the API rejects min/max for this symbol.
                            filters2: List[dict] = []
                            for ex in expiries:
                                filters2.extend(build_filters_for_expiry(uid, ex, spot, self_args.pct_band, use_band=False))
                            quotes = _with_429_retry(
                                fetch_option_quotes, s, base, token, filters2, self_args.max_filters_per_post, self_args.sleep
                            )
                        else:
                            raise

                    if self_args.raw:
                        raw_path = RAW_DAY_DIR / f"{t}.json"

                        if raw_path.exists() and not self_args.overwrite_raw:
                            pass
                        else:
                            raw_path.write_text(
                                json.dumps({"ticker": t, "spot": spot, "quotes": quotes}, indent=2)
                            )

                    df = normalize_quotes(quotes, opt_map, asof)
                    if df.empty:
                        return (
                            None,
                            {"ticker": t, "error": "no_quotes_after_normalize"},
                            None,
                        )

                    df["spot"] = spot
                    print(f"[questrade] OK {t}: rows={len(df)} expiries={len(expiries)} spot={spot}")
                    return df, None, None

                # Alpha Vantage: strict status classification + retry + status ledger support.
                outcome = _fetch_av_with_retry(
                    ticker=t,
                    historical=bool(self_args.historical),
                    hist_date=hist_date,
                    api_key=av_api_key,
                    limiter=av_limiter,
                    inflight_sem=av_inflight_sem,
                    timeout_seconds=30.0,
                    max_attempts=max(1, int(self_args.max_attempts)),
                    backoff_base_seconds=max(0.1, float(self_args.backoff_base_seconds)),
                    sleep_cap_seconds=max(1.0, float(self_args.sleep_cap_seconds)),
                )
                status_update: Dict[str, Any] = {
                    "ticker": t,
                    "status": str(outcome.status),
                    "attempts": int(outcome.attempts),
                    "last_error_type": str(outcome.last_error_type or ""),
                    "last_error_message": str(outcome.last_error_message or ""),
                    "last_ts": _utc_now_iso(),
                    "http_code": outcome.http_code,
                }

                raw_chain_path = RAW_DAY_DIR / f"chain_{t}.json"
                raw_err_path = RAW_DAY_DIR / f"error_{t}.json"

                if outcome.status != "ok":
                    if self_args.raw:
                        err_payload = {
                            "ticker": t,
                            "asof_date": asof,
                            "asof_ts": snapshot_ts,
                            "provider": "alphavantage",
                            "status": outcome.status,
                            "attempts": int(outcome.attempts),
                            "http_code": outcome.http_code,
                            "error_type": outcome.last_error_type,
                            "error_message": outcome.last_error_message,
                            "raw_keys": (list((outcome.raw or {}).keys())[:20] if isinstance(outcome.raw, dict) else []),
                        }
                        if raw_err_path.exists() and not self_args.overwrite_raw:
                            pass
                        else:
                            raw_err_path.write_text(json.dumps(err_payload, indent=2))
                    # Never retain a stale chain file when latest fetch is non-ok.
                    if self_args.overwrite_raw and raw_chain_path.exists():
                        try:
                            raw_chain_path.unlink()
                        except Exception:
                            pass
                    err = {
                        "ticker": t,
                        "error": outcome.status,
                        "status": outcome.status,
                        "attempts": int(outcome.attempts),
                        "http_code": outcome.http_code,
                        "message": outcome.last_error_message,
                    }
                    return None, err, status_update

                # status == ok
                raw = outcome.raw or {}
                rows = outcome.rows or []
                if self_args.raw:
                    if raw_chain_path.exists() and not self_args.overwrite_raw:
                        pass
                    else:
                        raw_chain_path.write_text(json.dumps(raw, indent=2))
                    # Clear stale error artifact for current ticker snapshot.
                    if self_args.overwrite_raw and raw_err_path.exists():
                        try:
                            raw_err_path.unlink()
                        except Exception:
                            pass

                df = normalize_av_quotes(rows, asof, asof_ts=snapshot_ts, ticker_override=t)
                if df.empty:
                    status_update["status"] = "schema_error"
                    status_update["last_error_type"] = "schema_error"
                    status_update["last_error_message"] = "no_quotes_after_normalize"
                    status_update["http_code"] = outcome.http_code
                    err = {
                        "ticker": t,
                        "error": "schema_error",
                        "status": "schema_error",
                        "attempts": int(outcome.attempts),
                        "http_code": outcome.http_code,
                        "message": "no_quotes_after_normalize",
                    }
                    if self_args.raw:
                        err_payload = {
                            "ticker": t,
                            "asof_date": asof,
                            "asof_ts": snapshot_ts,
                            "provider": "alphavantage",
                            "status": "schema_error",
                            "attempts": int(outcome.attempts),
                            "http_code": outcome.http_code,
                            "error_type": "schema_error",
                            "error_message": "no_quotes_after_normalize",
                            "raw_keys": list(raw.keys())[:20],
                        }
                        raw_err_path.write_text(json.dumps(err_payload, indent=2))
                    return None, err, status_update

                print(f"[alphavantage] OK {t}: rows={len(df)} attempts={outcome.attempts}")
                return df, None, status_update

            except requests.HTTPError as e:
                code = getattr(e.response, "status_code", None)
                body = ""
                try:
                    body = (e.response.text or "").strip()[:500]
                except Exception:
                    body = ""
                print(f"[{self_args.source}] ERROR {t}: http_{code} {body}", file=sys.stderr)
                status_update = None
                if self_args.source == "alphavantage":
                    status_update = {
                        "ticker": t,
                        "status": "http_error",
                        "attempts": 1,
                        "last_error_type": "http_error",
                        "last_error_message": body,
                        "last_ts": _utc_now_iso(),
                        "http_code": code,
                    }
                return None, {"ticker": t, "error": f"http_{code}", "body": body}, status_update
            except Exception as e:
                print(f"[{self_args.source}] ERROR {t}: {e}", file=sys.stderr)
                status_update = None
                if self_args.source == "alphavantage":
                    status_update = {
                        "ticker": t,
                        "status": "http_error",
                        "attempts": 1,
                        "last_error_type": type(e).__name__,
                        "last_error_message": str(e)[:500],
                        "last_ts": _utc_now_iso(),
                        "http_code": None,
                    }
                return None, {"ticker": t, "error": str(e)}, status_update

        status_path = _status_path_for_date(asof)
        status_state: Dict[str, Dict[str, Any]] = {}
        db_status_state: Dict[str, Dict[str, Any]] = {}
        db_status_rows: List[Tuple[str, str, Optional[dt.date], Optional[str]]] = []
        db_status_written = 0
        db_status_error = ""
        if self_args.source == "alphavantage":
            status_state = _load_status_state(status_path, asof_date=asof, provider=self_args.source)
            if bool(self_args.write_db):
                if ensure_options_snapshot_status_table is None:
                    db_status_error = "options_snapshot_status_accessor_unavailable"
                    print(f"[{self_args.source}] WARN: DB status ensure skipped ({db_status_error})", file=sys.stderr)
                else:
                    try:
                        ensure_options_snapshot_status_table(table=str(self_args.snapshot_status_table))
                    except Exception as e:
                        db_status_error = str(e)
                        print(f"[{self_args.source}] WARN: DB status ensure failed: {e}", file=sys.stderr)
            if bool(self_args.use_db_status) and bool(self_args.write_db):
                if read_options_snapshot_status_map is None:
                    if not db_status_error:
                        db_status_error = "options_snapshot_status_accessor_unavailable"
                    print(f"[{self_args.source}] WARN: DB status read skipped ({db_status_error})", file=sys.stderr)
                else:
                    try:
                        db_status_state = read_options_snapshot_status_map(
                            tickers=tickers,
                            table=str(self_args.snapshot_status_table),
                        )
                    except Exception as e:
                        db_status_error = str(e)
                        print(f"[{self_args.source}] WARN: DB status read failed: {e}", file=sys.stderr)

        registry: Optional[FailureRegistry] = None
        if self_args.source != "alphavantage":
            registry = FailureRegistry("options")

        # Filter tickers based on status ledger (alpha) or failure registry (questrade)
        active_tickers = []
        resume_skipped_rows: List[Dict[str, Any]] = []
        for t in tickers:
            if self_args.source == "alphavantage":
                if bool(self_args.use_db_status):
                    prev_db = db_status_state.get(t, {})
                    db_cur_status = str(prev_db.get("status") or "").strip().lower()
                    if db_cur_status:
                        should_run_db = True
                        if db_rerun_statuses:
                            should_run_db = db_cur_status in db_rerun_statuses
                        elif db_skip_statuses:
                            should_run_db = db_cur_status not in db_skip_statuses
                        if not should_run_db:
                            print(f"[{self_args.source}] SKIP {t} (db_status={db_cur_status})")
                            resume_skipped_rows.append(
                                {
                                    "asof_date": asof,
                                    "asof_hhmm": str(snapshot_hhmm).zfill(4),
                                    "asof_ts": snapshot_ts,
                                    "ticker": t,
                                    "status": db_cur_status,
                                    "skip_reason": f"db_status:{db_cur_status}",
                                    "attempts": 0,
                                    "last_error_type": "",
                                    "last_error_message": str(prev_db.get("last_error") or ""),
                                    "http_code": None,
                                    "first_ts": "",
                                    "last_ts": str(prev_db.get("last_attempt") or ""),
                                    "provider": self_args.source,
                                }
                            )
                            continue
                if not _should_run_from_status(
                    ticker=t,
                    state=status_state,
                    resume=bool(self_args.resume),
                    rerun_statuses=rerun_statuses,
                ):
                    prev = status_state.get(t, {})
                    print(f"[{self_args.source}] SKIP {t} (status={prev.get('status', '')})")
                    cur_status = str(prev.get("status") or "").strip().lower()
                    if rerun_statuses:
                        skip_reason = f"resume_not_in_rerun_status:{cur_status}"
                    else:
                        skip_reason = f"resume_status:{cur_status or 'unknown'}"
                    resume_skipped_rows.append(
                        {
                            "asof_date": asof,
                            "asof_hhmm": str(snapshot_hhmm).zfill(4),
                            "asof_ts": snapshot_ts,
                            "ticker": t,
                            "status": cur_status,
                            "skip_reason": skip_reason,
                            "attempts": _to_int_or_default(prev.get("attempts"), default=0),
                            "last_error_type": str(prev.get("last_error_type") or ""),
                            "last_error_message": str(prev.get("last_error_message") or ""),
                            "http_code": _to_int_or_none(prev.get("http_code")),
                            "first_ts": str(prev.get("first_ts") or ""),
                            "last_ts": str(prev.get("last_ts") or ""),
                            "provider": str(prev.get("provider") or self_args.source),
                        }
                    )
                    continue
            else:
                if registry is not None and registry.should_skip(t, force_retry=self_args.ignore_failure_registry):
                    print(f"[{self_args.source}] SKIP {t} (Registry)")
                    continue
            active_tickers.append(t)

        if self_args.workers and self_args.workers > 1:
            with ThreadPoolExecutor(max_workers=int(self_args.workers)) as ex:
                futures = {ex.submit(_process_ticker, t): t for t in active_tickers}
                for f in as_completed(futures):
                    df, err, status_update = f.result()
                    ticker = futures[f]
                    if self_args.source == "alphavantage" and status_update is not None:
                        with lock:
                            prev = status_state.get(ticker)
                            status_state[ticker] = _merge_status_update(
                                prev=prev,
                                update=status_update,
                                asof_date=asof,
                                provider=self_args.source,
                            )
                            db_status, db_last_error = _fetch_status_to_db_status(status_update)
                            db_status_rows.append(
                                (
                                    str(ticker).strip().upper(),
                                    db_status,
                                    (dt.date.fromisoformat(asof) if db_status == "ok" else None),
                                    db_last_error,
                                )
                            )
                    if df is not None:
                        with lock:
                            all_frames.append(df)
                        if registry is not None:
                            registry.mark_success(ticker)
                    if err is not None:
                        with lock:
                            failed.append(err)
                        if registry is not None:
                            registry.record_failure(ticker, "OPTIONS_FAIL", err.get("error", "unknown"))
        else:
            for t in active_tickers:
                df, err, status_update = _process_ticker(t)
                if self_args.source == "alphavantage" and status_update is not None:
                    prev = status_state.get(t)
                    status_state[t] = _merge_status_update(
                        prev=prev,
                        update=status_update,
                        asof_date=asof,
                        provider=self_args.source,
                    )
                    db_status, db_last_error = _fetch_status_to_db_status(status_update)
                    db_status_rows.append(
                        (
                            str(t).strip().upper(),
                            db_status,
                            (dt.date.fromisoformat(asof) if db_status == "ok" else None),
                            db_last_error,
                        )
                    )
                if df is not None:
                    all_frames.append(df)
                    if registry is not None:
                        registry.mark_success(t)
                if err is not None:
                    failed.append(err)
                    if registry is not None:
                        registry.record_failure(t, "OPTIONS_FAIL", err.get("error", "unknown"))

        if registry is not None:
            registry.save()
        if self_args.source == "alphavantage":
            _save_status_state(status_path, status_state)
            if bool(self_args.write_db):
                if upsert_options_snapshot_status_rows is None:
                    if not db_status_error:
                        db_status_error = "options_snapshot_status_accessor_unavailable"
                    print(f"[{self_args.source}] WARN: DB status write skipped ({db_status_error})", file=sys.stderr)
                elif db_status_rows:
                    try:
                        db_status_written = int(
                            upsert_options_snapshot_status_rows(
                            db_status_rows,
                            table=str(self_args.snapshot_status_table),
                        )
                        )
                    except Exception as e:
                        db_status_error = str(e)
                        print(f"[{self_args.source}] WARN: DB status write failed: {e}", file=sys.stderr)
            monitor_paths = _write_status_monitor_snapshots(
                status_state=status_state,
                asof_date=asof,
                hhmm=snapshot_hhmm,
                snapshot_ts=snapshot_ts,
                resume_skipped_rows=resume_skipped_rows,
            )
        else:
            monitor_paths = {}

        if self_args.source == "alphavantage":
            out_path = PROCESSED_DAY_DIR / f"options_{asof}_{snapshot_hhmm}.parquet"
            manifest_path = PROCESSED_DAY_DIR / f"manifest_{asof}_{snapshot_hhmm}.json"
        else:
            out_path = PROCESSED_DIR / f"options_{asof}.parquet"
            manifest_path = PROCESSED_DIR / f"manifest_{asof}.json"

        # --- Helpers for daily merge/write ---
        def _read_existing_daily(path: Path) -> "pd.DataFrame":
            """Read existing daily processed file (parquet or csv). Returns empty df if not found/readable."""
            if not path.exists():
                return pd.DataFrame()
            try:
                if path.suffix.lower() == ".parquet":
                    return pd.read_parquet(path)
                if path.suffix.lower() == ".csv":
                    return pd.read_csv(path)
                return pd.DataFrame()
            except Exception:
                # If parquet read fails, try csv sibling
                try:
                    csv_path = path.with_suffix(".csv")
                    if csv_path.exists():
                        return pd.read_csv(csv_path)
                except Exception:
                    pass
                return pd.DataFrame()

        def _dedupe(df: "pd.DataFrame") -> "pd.DataFrame":
            if df.empty:
                return df
            if self_args.source == "alphavantage":
                key = ["asof_date", "ticker", "contractID", "expiry", "cp", "strike"]
            else:
                key = ["date", "ticker", "expiry", "cp", "strike", "symbolId"]
            for k in key:
                if k not in df.columns:
                    return df
            return df.drop_duplicates(subset=key, keep="last")

        def _write_df(df: "pd.DataFrame", parquet_path: Path) -> Path:
            """Write parquet if possible, else fall back to CSV."""
            written = atomic_write_parquet_with_csv_fallback(df, parquet_path, index=False)
            if written.suffix.lower() != ".parquet":
                print(
                    f"[{self_args.source}] WARN: parquet write failed. Wrote CSV instead: {written}",
                    file=sys.stderr,
                )
            return written

        # Build the daily dataframe
        new_df = pd.concat(all_frames, ignore_index=True) if all_frames else pd.DataFrame()

        if self_args.source == "alphavantage":
            # Intraday AV mode: one immutable snapshot file per HHMM.
            out = _dedupe(new_df)
        # Append/merge into existing daily file if requested.
        elif self_args.append and not new_df.empty:
            existing = _read_existing_daily(out_path)
            if existing.empty:
                existing = _read_existing_daily(out_path.with_suffix(".csv"))
            if not existing.empty:
                out = pd.concat([existing, new_df], ignore_index=True)
                out = _dedupe(out)
            else:
                out = _dedupe(new_df)
        else:
            out = _dedupe(new_df)

        if not out.empty:
            require_columns(out, STEP97_SNAPSHOT_REQUIRED, "step97_snapshot_output")

        written_path = _write_df(out, out_path)
        rows = int(len(out)) if not out.empty else 0

        # --- Canonical DB persistence (append-only intraday snapshot path) ---
        db_persist_stats: Dict[str, Any] | None = None
        db_persist_error = ""
        if bool(self_args.write_db):
            if persist_options_snapshot_frame is None:
                db_persist_error = "options_snapshot_accessor_unavailable"
                print(f"[{self_args.source}] WARN: DB write skipped ({db_persist_error})", file=sys.stderr)
            elif out is None or out.empty:
                db_persist_stats = {"raw_rows": 0, "contract_rows": 0, "gex_rows": 0, "captured_tickers": 0}
            else:
                try:
                    provider_used = "AV" if self_args.source == "alphavantage" else "QT"
                    hhmm_for_plan = str(snapshot_hhmm).zfill(4) if self_args.source == "alphavantage" else "1600"
                    db_persist_stats = persist_options_snapshot_frame(
                        out,
                        provider_used=provider_used,
                        source_ref=str(written_path),
                        run_id=f"step97:{asof}:{hhmm_for_plan}:{self_args.source}",
                        expected_tickers=int(len(active_tickers)),
                        failed_tickers=int(len(failed)),
                        snapshot_hhmm=hhmm_for_plan,
                    )
                    print(
                        f"[{self_args.source}] DB persisted:"
                        f" raw={db_persist_stats.get('raw_rows', 0)}"
                        f" contract={db_persist_stats.get('contract_rows', 0)}"
                        f" gex={db_persist_stats.get('gex_rows', 0)}"
                    )
                except Exception as e:
                    db_persist_error = str(e)
                    print(f"[{self_args.source}] WARN: DB write failed: {e}", file=sys.stderr)

        # --- Optional: strike-level GEX wall summary ---
        gex_written_path: Optional[Path] = None
        if (not out.empty) and ("gex_signed" in out.columns):
            try:
                g = out.copy()
                # Handle both naming conventions
                if "openInterest" not in g.columns and "open_interest" in g.columns:
                    g["openInterest"] = g["open_interest"]

                g["gex_signed"] = pd.to_numeric(g["gex_signed"], errors="coerce")
                g["gex_abs"] = pd.to_numeric(g.get("gex_abs"), errors="coerce")
                g["strike"] = pd.to_numeric(g.get("strike"), errors="coerce")
                g["openInterest"] = pd.to_numeric(g.get("openInterest"), errors="coerce")
                g["volume"] = pd.to_numeric(g.get("volume"), errors="coerce")

                g = g.dropna(subset=["gex_signed", "strike"]) 

                gex_by_strike = (
                    g.groupby(["date", "ticker", "expiry", "strike"], as_index=False)
                    .agg(
                        gex_signed_sum=("gex_signed", "sum"),
                        gex_abs_sum=("gex_abs", "sum"),
                        oi_sum=("openInterest", "sum"),
                        vol_sum=("volume", "sum"),
                    )
                )

                if self_args.source == "alphavantage":
                    gex_path = PROCESSED_DAY_DIR / f"gex_{asof}_{snapshot_hhmm}.parquet"
                else:
                    gex_path = PROCESSED_DIR / f"gex_{asof}.parquet"

                gex_written_path = _write_df(gex_by_strike, gex_path)
            except Exception as e:
                print(f"[{self_args.source}] WARN: failed to write GEX summary for {asof}: {e}", file=sys.stderr)

        # --- Manifest ---
        tickers_source = f"tickers_file:{str(Path(tick_file).resolve())}"
        dedupe_key = (
            ["asof_date", "ticker", "contractID", "expiry", "cp", "strike"]
            if self_args.source == "alphavantage"
            else ["date", "ticker", "expiry", "cp", "strike", "symbolId"]
        )

        manifest = {
            "date": asof,
            "hhmm": snapshot_hhmm if self_args.source == "alphavantage" else None,
            "asof_ts": snapshot_ts if self_args.source == "alphavantage" else None,
            "source": self_args.source,
            "append": (False if self_args.source == "alphavantage" else bool(self_args.append)),
            "dedupe_key": dedupe_key,
            "tickers_source": tickers_source,
            "tickers_requested": tickers,
            "rows_written": rows,
            "output_file": str(written_path),
            "gex_file": (str(gex_written_path) if gex_written_path else None),
            "failed": failed,
            "db_write_enabled": bool(self_args.write_db),
            "db_persist_stats": db_persist_stats,
            "db_persist_error": db_persist_error or None,
            "db_status_table": (str(self_args.snapshot_status_table) if self_args.source == "alphavantage" else None),
            "db_status_enabled": (bool(self_args.use_db_status) if self_args.source == "alphavantage" else None),
            "db_status_skip_statuses": (sorted(list(db_skip_statuses)) if self_args.source == "alphavantage" else None),
            "db_status_rerun_statuses": (sorted(list(db_rerun_statuses)) if self_args.source == "alphavantage" else None),
            "db_status_rows_written": (int(db_status_written) if self_args.source == "alphavantage" else None),
            "db_status_error": (db_status_error or None) if self_args.source == "alphavantage" else None,
            "note": (
                "Intraday snapshot (one file per HHMM)."
                if self_args.source == "alphavantage"
                else "History is created by daily snapshots."
            ),
        }
        if self_args.source == "alphavantage":
            status_counts: Dict[str, int] = {}
            for t in tickers:
                rec = status_state.get(str(t).upper().strip())
                if rec is None:
                    continue
                s = str(rec.get("status") or "").strip().lower()
                if not s:
                    continue
                status_counts[s] = int(status_counts.get(s, 0)) + 1
            manifest["status_file"] = str(status_path)
            manifest["status_counts"] = status_counts
            manifest["non_ok_count"] = int(sum(v for k, v in status_counts.items() if str(k).lower() != "ok"))
            manifest["resume_skipped_count"] = int(len(resume_skipped_rows))
            manifest["resume"] = bool(self_args.resume)
            manifest["rerun_status"] = sorted(list(rerun_statuses))
            manifest["requests_per_minute"] = int(self_args.requests_per_minute or 0)
            manifest["max_inflight"] = int(self_args.max_inflight or 1)
            manifest["max_attempts"] = int(self_args.max_attempts or 1)
            manifest["non_ok_snapshot_csv"] = str(monitor_paths.get("non_ok_csv")) if monitor_paths.get("non_ok_csv") else None
            manifest["non_ok_daily_parquet"] = str(monitor_paths.get("non_ok_daily")) if monitor_paths.get("non_ok_daily") else None
            manifest["resume_skipped_snapshot_csv"] = (
                str(monitor_paths.get("resume_skipped_csv")) if monitor_paths.get("resume_skipped_csv") else None
            )
            manifest["resume_skipped_daily_parquet"] = (
                str(monitor_paths.get("resume_skipped_daily")) if monitor_paths.get("resume_skipped_daily") else None
            )
        atomic_write_json(manifest, manifest_path, indent=2)

        print(f"[{self_args.source}] Done {asof}. rows={rows} failed={len(failed)}")
        print(f"[{self_args.source}] Output: {written_path}")
        if gex_written_path is not None:
            print(f"[{self_args.source}] GEX: {gex_written_path}")
        if self_args.source == "alphavantage":
            print(f"[{self_args.source}] Status: {status_path}")
            if monitor_paths:
                print(f"[{self_args.source}] Non-OK monitor: {monitor_paths.get('non_ok_csv')}")
                print(f"[{self_args.source}] Resume-skip monitor: {monitor_paths.get('resume_skipped_csv')}")
        print(f"[{self_args.source}] Manifest: {manifest_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
