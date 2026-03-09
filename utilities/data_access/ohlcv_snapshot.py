from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Iterable, Sequence

import pandas as pd

from utilities.data_access.ohlcv_daily import get_ohlcv_daily

_CANONICAL_COLUMNS = ["ticker", "date", "open", "high", "low", "close", "volume"]


def _ensure_path(path: str | Path) -> Path:
    return Path(path).expanduser().resolve()


def _normalize_snapshot_df(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=_CANONICAL_COLUMNS)
    out = df.copy()
    for col in _CANONICAL_COLUMNS:
        if col not in out.columns:
            out[col] = pd.NA
    out = out[_CANONICAL_COLUMNS].copy()
    out["ticker"] = out["ticker"].astype(str).str.upper().str.strip()
    out["date"] = pd.to_datetime(out["date"], errors="coerce").dt.normalize()
    for col in ["open", "high", "low", "close", "volume"]:
        out[col] = pd.to_numeric(out[col], errors="coerce")
    out = out.dropna(subset=["ticker", "date"])
    out = out[out["ticker"].ne("")].copy()
    out = out.sort_values(["ticker", "date"], kind="mergesort").drop_duplicates(
        subset=["ticker", "date"], keep="last"
    )
    return out.reset_index(drop=True)


def read_ohlcv_snapshot(path: str | Path, tickers: Iterable[str] | None = None) -> pd.DataFrame:
    snapshot_path = _ensure_path(path)
    if not snapshot_path.exists():
        raise FileNotFoundError(str(snapshot_path))
    if snapshot_path.suffix.lower() == ".parquet":
        raw = pd.read_parquet(snapshot_path)
    elif snapshot_path.suffix.lower() == ".csv":
        raw = pd.read_csv(snapshot_path)
    else:
        raise ValueError(f"Unsupported snapshot format: {snapshot_path.suffix}")
    out = _normalize_snapshot_df(raw)
    if tickers is None:
        return out
    wanted = {str(t).upper().strip() for t in tickers if str(t).strip()}
    if not wanted:
        return pd.DataFrame(columns=_CANONICAL_COLUMNS)
    return out[out["ticker"].isin(wanted)].reset_index(drop=True)


def write_ohlcv_snapshot(
    df: pd.DataFrame,
    out_path: str | Path,
    metadata: dict[str, object] | None = None,
) -> Path:
    snapshot_path = _ensure_path(out_path)
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    out = _normalize_snapshot_df(df)
    if snapshot_path.suffix.lower() == ".parquet":
        out.to_parquet(snapshot_path, index=False)
    elif snapshot_path.suffix.lower() == ".csv":
        out.to_csv(snapshot_path, index=False)
    else:
        raise ValueError(f"Unsupported snapshot format: {snapshot_path.suffix}")
    if metadata is not None:
        meta_path = snapshot_path.with_suffix(snapshot_path.suffix + ".meta.json")
        meta_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    return snapshot_path


def build_ohlcv_snapshot(
    tickers: Sequence[str],
    start_date: date | datetime | str | pd.Timestamp,
    end_date: date | datetime | str | pd.Timestamp,
    out_path: str | Path,
    provider_preference: str = "alphavantage",
    source_order_override: Sequence[str] | str | None = None,
    allow_db_writes: bool = True,
) -> Path:
    ticker_list = sorted({str(t).upper().strip() for t in tickers if str(t).strip()})
    df = get_ohlcv_daily(
        ticker_list,
        start_date=start_date,
        end_date=end_date,
        provider_preference=provider_preference,
        source_order_override=source_order_override,
        allow_db_writes=allow_db_writes,
    )
    metadata = {
        "tickers": len(ticker_list),
        "start_date": str(pd.to_datetime(start_date).date()),
        "end_date": str(pd.to_datetime(end_date).date()),
        "provider_preference": str(provider_preference),
        "source_order_override": list(source_order_override)
        if isinstance(source_order_override, (list, tuple))
        else str(source_order_override or ""),
    }
    return write_ohlcv_snapshot(df, out_path=out_path, metadata=metadata)

