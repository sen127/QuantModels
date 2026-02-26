"""Shared accessor for market index daily OHLCV series."""

from __future__ import annotations

from datetime import date, datetime
from typing import Optional, Sequence

import pandas as pd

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
        source_order_override=source_order_override,
    )
    by_ticker: dict[str, pd.DataFrame] = {}
    if all_rows is not None and not all_rows.empty:
        for t, grp in all_rows.groupby("ticker", sort=False):
            by_ticker[str(t).upper()] = grp.reset_index(drop=True)

    out: dict[str, pd.DataFrame] = {}
    for s in req_symbols:
        picked: pd.DataFrame | None = None
        for cand in _symbol_candidates(s):
            cand_df = by_ticker.get(cand)
            if cand_df is None or cand_df.empty:
                continue
            picked = cand_df
            break
        out[s] = _to_step4_frame(picked if picked is not None else pd.DataFrame())
    return out

