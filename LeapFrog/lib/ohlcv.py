"""LeapFrog daily OHLCV access via shared cache -> db -> vendor flow."""

from __future__ import annotations

import datetime as dt
import os
from typing import Optional

import numpy as np
import pandas as pd

try:
    from utilities.data_access.ohlcv_daily import get_ohlcv_daily
except Exception:  # pragma: no cover
    get_ohlcv_daily = None


VALID_SOURCES = {"shared", "file"}
DEFAULT_SOURCE = "shared"
DEFAULT_MIN_COVERAGE = 1.0
DEFAULT_HISTORY_DAYS = 3650
DEFAULT_CACHE_DIR = "LeapFrog/data/cache/ohlcv_daily"

REQUIRED_COLS = {
    "date",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "prev_close",
    "atr_14",
    "vol_20d",
    "adv_usd_20d",
}


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None:
        return float(default)
    try:
        return float(str(raw).strip())
    except Exception:
        return float(default)


def _normalize_source(source: Optional[str]) -> str:
    raw = str(source or os.environ.get("QM_LEAPFROG_OHLCV_SOURCE", DEFAULT_SOURCE)).strip().lower()
    if not raw:
        raw = DEFAULT_SOURCE
    if raw not in VALID_SOURCES:
        raise ValueError(f"Unsupported QM_LEAPFROG_OHLCV_SOURCE={raw!r}.")
    # Historical "file" mode now aliases to the shared flow.
    return "shared"


def _source_order() -> str:
    raw = str(
        os.environ.get(
            "QM_LEAPFROG_OHLCV_SOURCE_ORDER",
            os.environ.get("QM_SOURCE_ORDER", "cache,db,vendor"),
        )
    ).strip()
    return raw or "cache,db,vendor"


def _provider_preference() -> str:
    raw = str(os.environ.get("QM_LEAPFROG_OHLCV_PROVIDER", "alphavantage")).strip().lower()
    return raw or "alphavantage"


def _ensure_cache_dir_env() -> None:
    os.environ.setdefault("QM_LEAPFROG_OHLCV_CACHE_DIR", DEFAULT_CACHE_DIR)


def _coerce_date(value: object) -> Optional[pd.Timestamp]:
    if value is None:
        return None
    txt = str(value).strip()
    if not txt:
        return None
    ts = pd.to_datetime(txt, errors="coerce")
    if pd.isna(ts):
        return None
    return ts.normalize()


def _normalize_common(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()
    out = df.copy()
    if "date" not in out.columns and "session_date" in out.columns:
        out = out.rename(columns={"session_date": "date"})
    if "date" in out.columns:
        out["date"] = pd.to_datetime(out["date"], errors="coerce").dt.normalize()
    for c in ["open", "high", "low", "close", "volume", "adj_close"]:
        if c in out.columns:
            out[c] = pd.to_numeric(out[c], errors="coerce")
    return out


def _ensure_required_columns(df: pd.DataFrame, ticker: str) -> None:
    if df is None:
        raise ValueError(f"Missing OHLCV frame for {ticker}")
    missing = REQUIRED_COLS - set(df.columns)
    if missing:
        raise ValueError(f"Missing OHLCV columns for {ticker}: {sorted(missing)}")


def _compute_derived(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out = out.sort_values("date").reset_index(drop=True)
    out["prev_close"] = out["close"].shift(1)
    out["dollar_volume"] = out["close"] * out["volume"]

    tr1 = (out["high"] - out["low"]).abs()
    tr2 = (out["high"] - out["prev_close"]).abs()
    tr3 = (out["low"] - out["prev_close"]).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    out["atr_14"] = tr.rolling(window=14, min_periods=14).mean()

    ret = np.log(out["close"] / out["prev_close"])
    out["vol_20d"] = ret.rolling(window=20, min_periods=20).std()
    out["adv_usd_20d"] = out["dollar_volume"].rolling(window=20, min_periods=20).mean()
    return out


def _read_history_shared(ticker: str, start_ts: pd.Timestamp, end_ts: pd.Timestamp) -> pd.DataFrame:
    if get_ohlcv_daily is None:
        raise RuntimeError("utilities.data_access.ohlcv_daily.get_ohlcv_daily unavailable")
    _ensure_cache_dir_env()

    raw = get_ohlcv_daily(
        [str(ticker).strip().upper()],
        start_ts.date(),
        end_ts.date(),
        provider_preference=_provider_preference(),
        source_order_override=_source_order(),
        allow_db_writes=False,
    )
    if raw is None or raw.empty:
        return pd.DataFrame()

    out = raw.copy()
    out = out[out["ticker"].astype(str).str.upper().eq(str(ticker).strip().upper())]
    if out.empty:
        return pd.DataFrame()
    out = out[["date", "open", "high", "low", "close", "volume"]].copy()
    out = _normalize_common(out)
    out["adj_close"] = out["close"]
    out = out.dropna(subset=["date", "open", "high", "low", "close", "volume"])
    if out.empty:
        return pd.DataFrame()
    out = _compute_derived(out)
    return out


def _expected_trading_dates(start_ts: pd.Timestamp, end_ts: pd.Timestamp) -> set[dt.date]:
    if end_ts < start_ts:
        return set()
    bdays = pd.bdate_range(start=start_ts, end=end_ts)
    return {x.date() for x in bdays}


def _coverage_ratio(
    df: pd.DataFrame,
    start_ts: pd.Timestamp,
    end_ts: pd.Timestamp,
    reference_dates: Optional[set[dt.date]] = None,
) -> tuple[float, int, int]:
    if df is None or df.empty or "date" not in df.columns:
        return 0.0, 0, len(reference_dates or set())
    actual_dates = set(pd.to_datetime(df["date"], errors="coerce").dropna().dt.date.tolist())
    expected = set(reference_dates) if reference_dates is not None else _expected_trading_dates(start_ts, end_ts)
    if not expected:
        return 1.0, len(actual_dates), 0
    covered = len(actual_dates & expected)
    return (float(covered) / float(len(expected))), covered, len(expected)


def _resolve_window(
    ticker: str,
    start_date: str | None,
    end_date: str | None,
) -> tuple[pd.Timestamp, pd.Timestamp]:
    start_ts = _coerce_date(start_date)
    end_ts = _coerce_date(end_date)

    today = pd.Timestamp(dt.date.today()).normalize()
    if end_ts is None:
        end_ts = today
    if start_ts is None:
        start_ts = end_ts - pd.Timedelta(days=DEFAULT_HISTORY_DAYS)
    if end_ts < start_ts:
        raise ValueError(f"Invalid OHLCV date window: start={start_ts.date()} end={end_ts.date()}")
    return start_ts, end_ts


def load_ticker_history(
    ticker: str,
    start_date: str | None = None,
    end_date: str | None = None,
    source_override: str | None = None,
    min_bars: int | None = None,
):
    _normalize_source(source_override)
    start_ts, end_ts = _resolve_window(ticker, start_date, end_date)

    df = _read_history_shared(ticker, start_ts, end_ts)

    # V2 validation: use min_bars if provided, otherwise check for an empty frame.
    if min_bars is not None:
        found_bars = 0 if df is None else len(df)
        if found_bars < min_bars:
            raise ValueError(
                f"OHLCV below min_bars for {ticker}: found {found_bars}, required {min_bars}"
            )
    elif df is None or df.empty:
        raise FileNotFoundError(
            f"No OHLCV rows in shared flow for {ticker} between {start_ts.date()} and {end_ts.date()}"
        )

    _ensure_required_columns(df, ticker)
    return df


def available_dates_for_history(sample_ticker: str = "AAPL") -> list[str]:
    df = load_ticker_history(sample_ticker)
    if df is None or df.empty or "date" not in df.columns:
        return []
    return sorted(df["date"].unique())


def get_row_on_or_before(df, trade_date):
    if df is None or len(df) == 0:
        return None
    ts = _coerce_date(trade_date)
    if ts is None:
        return None
    d = df.copy()
    d["date"] = pd.to_datetime(d["date"], errors="coerce").dt.normalize()
    d = d[d["date"] <= ts].sort_values("date")
    if len(d) == 0:
        return None
    return d.iloc[-1]
