"""Shared accessor for market index daily OHLCV series."""

from __future__ import annotations

from datetime import date, datetime
from typing import Optional, Sequence

import pandas as pd

from utilities.data_policy import normalize_source_order
from utilities.data_access.ohlcv_daily import get_ohlcv_daily


def _normalize_symbol(symbol: str) -> str:
    return str(symbol).strip().upper()


def _symbol_candidates(symbol: str) -> list[str]:
    s = _normalize_symbol(symbol)
    out = [s]
    if s.startswith("^") and len(s) > 1:
        out.append(s[1:])
    elif s in {"VIX", "SPX"}:
        out.append("^" + s)
    deduped: list[str] = []
    seen: set[str] = set()
    for item in out:
        if item in seen:
            continue
        seen.add(item)
        deduped.append(item)
    return deduped


def _to_step4_frame(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Adj Close", "Volume"])
    d = df.copy()
    d["date"] = pd.to_datetime(d["date"], errors="coerce").dt.normalize()
    d = d.dropna(subset=["date"])
    d = d.rename(
        columns={
            "open": "Open",
            "high": "High",
            "low": "Low",
            "close": "Close",
            "volume": "Volume",
        }
    )
    if "Adj Close" not in d.columns:
        d["Adj Close"] = pd.to_numeric(d.get("Close"), errors="coerce")
    keep = [c for c in ["Open", "High", "Low", "Close", "Adj Close", "Volume"] if c in d.columns]
    d = d[["date"] + keep].sort_values("date").drop_duplicates(subset=["date"], keep="last")
    d = d.set_index("date")
    return d


def _to_date(v: date | datetime | str | pd.Timestamp) -> date:
    ts = pd.to_datetime(v, errors="coerce")
    if pd.isna(ts):
        raise ValueError(f"invalid date value: {v!r}")
    return ts.date()


def _latest_expected_business_day(end_date: date | datetime | str | pd.Timestamp) -> pd.Timestamp:
    end_d = pd.Timestamp(_to_date(end_date))
    return pd.bdate_range(end=end_d, periods=1)[0].normalize()


def _raw_max_date(df: pd.DataFrame) -> pd.Timestamp | None:
    if df is None or df.empty or "date" not in df.columns:
        return None
    d = pd.to_datetime(df["date"], errors="coerce").dropna()
    if d.empty:
        return None
    return d.max().normalize()


def _business_day_gap(last_dt: pd.Timestamp | None, ref_dt: pd.Timestamp) -> int:
    if last_dt is None:
        return 10**9
    last_n = pd.to_datetime(last_dt, errors="coerce")
    if pd.isna(last_n):
        return 10**9
    last_n = last_n.normalize()
    ref_n = pd.to_datetime(ref_dt, errors="coerce").normalize()
    if last_n >= ref_n:
        return 0
    return max(0, len(pd.bdate_range(start=last_n, end=ref_n)) - 1)


def _merge_raw_frames(frames: Sequence[pd.DataFrame], ticker: str) -> pd.DataFrame:
    parts = [f for f in frames if f is not None and not f.empty]
    if not parts:
        return pd.DataFrame(columns=["ticker", "date", "open", "high", "low", "close", "volume"])
    d = pd.concat(parts, ignore_index=True)
    d["date"] = pd.to_datetime(d["date"], errors="coerce").dt.normalize()
    d = d.dropna(subset=["date"])
    d["ticker"] = _normalize_symbol(ticker)
    for col in ["open", "high", "low", "close", "volume"]:
        d[col] = pd.to_numeric(d[col], errors="coerce")
    d = d.dropna(subset=["open", "high", "low", "close", "volume"])
    d = d.sort_values("date").drop_duplicates(subset=["date"], keep="last")
    return d[["ticker", "date", "open", "high", "low", "close", "volume"]].reset_index(drop=True)


def _vendor_refresh_frame(
    ticker: str,
    start_date: date | datetime | str | pd.Timestamp,
    end_date: date | datetime | str | pd.Timestamp,
    provider_preference: Optional[str],
) -> pd.DataFrame:
    fresh = get_ohlcv_daily(
        [_normalize_symbol(ticker)],
        start_date=start_date,
        end_date=end_date,
        provider_preference=provider_preference,
        source_order_override=["vendor"],
        allow_db_writes=False,
    )
    if fresh is None or fresh.empty:
        return pd.DataFrame(columns=["ticker", "date", "open", "high", "low", "close", "volume"])
    out = fresh.copy()
    out["ticker"] = out["ticker"].astype(str).str.upper().str.strip()
    out = out[out["ticker"] == _normalize_symbol(ticker)].copy()
    return out.reset_index(drop=True)


def get_market_index_series(
    symbols: Sequence[str],
    start_date: date | datetime | str | pd.Timestamp,
    end_date: date | datetime | str | pd.Timestamp,
    provider_preference: Optional[str] = None,
    source_order_override: Optional[Sequence[str] | str] = None,
) -> dict[str, pd.DataFrame]:
    """Fetch market index series via shared daily OHLCV accessor."""
    req_symbols = [_normalize_symbol(s) for s in symbols if str(s).strip()]
    if not req_symbols:
        return {}
    source_order = normalize_source_order(source_order_override)
    vendor_enabled = "vendor" in source_order
    expected_last = _latest_expected_business_day(end_date)
    refresh_window_start = max(
        _to_date(start_date),
        (expected_last - pd.Timedelta(days=220)).date(),
    )

    union_symbols: list[str] = []
    seen: set[str] = set()
    for s in req_symbols:
        for cand in _symbol_candidates(s):
            if cand in seen:
                continue
            seen.add(cand)
            union_symbols.append(cand)

    all_rows = get_ohlcv_daily(
        union_symbols,
        start_date=start_date,
        end_date=end_date,
        provider_preference=provider_preference,
        source_order_override=source_order,
        allow_db_writes=False,
    )
    by_ticker: dict[str, pd.DataFrame] = {}
    if all_rows is not None and not all_rows.empty:
        for t, grp in all_rows.groupby("ticker", sort=False):
            by_ticker[str(t).upper()] = grp.reset_index(drop=True)
    vendor_cache: dict[str, pd.DataFrame] = {}

    out: dict[str, pd.DataFrame] = {}
    for s in req_symbols:
        picked = pd.DataFrame()
        picked_gap = 10**9
        for cand in _symbol_candidates(s):
            cand_df = by_ticker.get(cand)
            if cand_df is None or cand_df.empty:
                continue
            cand_gap = _business_day_gap(_raw_max_date(cand_df), expected_last)
            if picked.empty or cand_gap < picked_gap:
                picked = cand_df
                picked_gap = cand_gap

        if vendor_enabled and picked_gap > 1:
            for cand in _symbol_candidates(s):
                if cand not in vendor_cache:
                    try:
                        vendor_cache[cand] = _vendor_refresh_frame(
                            cand,
                            start_date=refresh_window_start,
                            end_date=end_date,
                            provider_preference=provider_preference,
                        )
                    except Exception:
                        vendor_cache[cand] = pd.DataFrame()
                merged = _merge_raw_frames([by_ticker.get(cand, pd.DataFrame()), vendor_cache[cand]], cand)
                merged_gap = _business_day_gap(_raw_max_date(merged), expected_last)
                if picked.empty or merged_gap < picked_gap:
                    picked = merged
                    picked_gap = merged_gap

        out[s] = _to_step4_frame(picked)
    return out
