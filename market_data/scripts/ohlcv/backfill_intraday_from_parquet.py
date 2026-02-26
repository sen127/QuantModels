#!/usr/bin/env python3
"""Backfill md_ohlcv_15m_hot from existing intraday parquet snapshots."""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path
from typing import Iterable

import duckdb
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from utilities.config import SERVING_DB_PATH
from utilities.db_guard import verify_serving_db


def _normalize_interval(interval: str) -> str:
    s = str(interval or "15m").strip().lower()
    s = s.replace("min", "m")
    return "15m" if s == "15m" else s


def _resolve_input_path(repo_root: Path, asof_date: str, provider: str, interval: str, explicit: str) -> Path:
    if str(explicit or "").strip():
        p = Path(explicit).expanduser().resolve()
        if not p.exists():
            raise FileNotFoundError(f"input not found: {p}")
        return p

    day = repo_root / "market_data" / "raw" / "ohlcv_intraday" / str(provider).strip().lower() / asof_date
    cands = [
        day / f"ohlcv_{interval}.parquet",
        day / f"ohlcv_{interval.replace('m', 'min')}.parquet",
        day / "ohlcv_15m.parquet",
        day / "ohlcv_15min.parquet",
    ]
    for p in cands:
        if p.exists():
            return p
    raise FileNotFoundError(f"no intraday parquet found under {day}")


def _hash_instrument_id(ticker: str, exchange: str = "US", valid_from: str = "2016-01-01") -> int:
    key = f"{ticker}|{exchange}|{valid_from}"
    return int(hashlib.sha256(key.encode("utf-8")).hexdigest()[:15], 16)


def _lookup_instrument_ids(con: duckdb.DuckDBPyConnection, tickers: Iterable[str]) -> dict[str, int]:
    req = sorted({str(t).strip().upper() for t in tickers if str(t).strip()})
    if not req:
        return {}
    ph = ",".join(["?"] * len(req))
    q = f"""
        WITH ranked AS (
            SELECT
                UPPER(ticker) AS ticker_u,
                instrument_id,
                ROW_NUMBER() OVER (
                    PARTITION BY UPPER(ticker)
                    ORDER BY valid_to DESC NULLS LAST, valid_from DESC NULLS LAST, instrument_id DESC
                ) AS rn
            FROM dim_instrument
            WHERE UPPER(ticker) IN ({ph})
        )
        SELECT ticker_u, instrument_id
        FROM ranked
        WHERE rn = 1
    """
    rows = con.execute(q, req).fetchall()
    return {str(t).upper(): int(iid) for t, iid in rows}


def _ensure_dim_instrument_rows(con: duckdb.DuckDBPyConnection, tickers: list[str], mapping: dict[str, int]) -> dict[str, int]:
    missing = [t for t in tickers if t not in mapping]
    if not missing:
        return mapping
    rows = []
    for t in missing:
        iid = _hash_instrument_id(t)
        rows.append(
            {
                "instrument_id": iid,
                "ticker": t,
                "exchange": "US",
                "asset_class": "EQUITY",
                "is_active": True,
                "valid_from": "2016-01-01",
                "valid_to": "9999-12-31",
            }
        )
        mapping[t] = iid
    tmp = pd.DataFrame(rows)
    con.register("tmp_dim_intraday_backfill", tmp)
    con.execute(
        """
        INSERT INTO dim_instrument (
            instrument_id, ticker, exchange, asset_class, is_active, valid_from, valid_to
        )
        SELECT
            instrument_id, ticker, exchange, asset_class, is_active, CAST(valid_from AS DATE), CAST(valid_to AS DATE)
        FROM tmp_dim_intraday_backfill
        ON CONFLICT (instrument_id) DO NOTHING
        """
    )
    return mapping


def _prepare_rows(df: pd.DataFrame, bar_interval: str, session_type: str, tickers_filter: set[str]) -> pd.DataFrame:
    need = ["ticker", "ts", "open", "high", "low", "close"]
    missing = [c for c in need if c not in df.columns]
    if missing:
        raise ValueError(f"missing required columns: {missing}")

    out = df[need + (["volume"] if "volume" in df.columns else [])].copy()
    out["ticker"] = out["ticker"].astype(str).str.upper().str.strip()
    if tickers_filter:
        out = out[out["ticker"].isin(tickers_filter)].copy()
    out["bar_start_ts"] = pd.to_datetime(out["ts"], errors="coerce").dt.tz_localize(None)
    for c in ["open", "high", "low", "close"]:
        out[c] = pd.to_numeric(out[c], errors="coerce")
    if "volume" not in out.columns:
        out["volume"] = 0
    out["volume"] = pd.to_numeric(out["volume"], errors="coerce").fillna(0).astype("int64")
    out = out.dropna(subset=["ticker", "bar_start_ts", "open", "high", "low", "close"])
    out = out[out["ticker"].ne("")]
    out = out.drop_duplicates(subset=["ticker", "bar_start_ts"], keep="last")
    out["bar_interval"] = bar_interval
    out["adjustment_type"] = "SPLIT_ADJ"
    out["session_type"] = str(session_type).strip().upper() or "REGULAR"
    return out


def _upsert_rows(con: duckdb.DuckDBPyConnection, rows: pd.DataFrame) -> int:
    if rows is None or rows.empty:
        return 0
    con.register("tmp_intraday_backfill", rows)
    before = int(con.execute("SELECT COUNT(*) FROM md_ohlcv_15m_hot").fetchone()[0])
    con.execute(
        """
        INSERT INTO md_ohlcv_15m_hot (
            instrument_id,
            bar_start_ts,
            bar_interval,
            open,
            high,
            low,
            close,
            volume,
            adjustment_type,
            session_type,
            knowledge_ts
        )
        SELECT
            instrument_id,
            bar_start_ts,
            bar_interval,
            open,
            high,
            low,
            close,
            volume,
            adjustment_type,
            session_type,
            CURRENT_TIMESTAMP
        FROM tmp_intraday_backfill
        ON CONFLICT (instrument_id, bar_start_ts, bar_interval, adjustment_type, session_type) DO UPDATE SET
            open = EXCLUDED.open,
            high = EXCLUDED.high,
            low = EXCLUDED.low,
            close = EXCLUDED.close,
            volume = EXCLUDED.volume,
            knowledge_ts = EXCLUDED.knowledge_ts
        """
    )
    after = int(con.execute("SELECT COUNT(*) FROM md_ohlcv_15m_hot").fetchone()[0])
    return max(0, after - before)


def main() -> int:
    ap = argparse.ArgumentParser(description="Backfill md_ohlcv_15m_hot from existing raw intraday parquet.")
    ap.add_argument("--asof-date", required=True, help="YYYY-MM-DD")
    ap.add_argument("--provider", default="tiingo")
    ap.add_argument("--interval", default="15min")
    ap.add_argument("--input-path", default="", help="Optional explicit input parquet path.")
    ap.add_argument("--session-type", default="REGULAR")
    ap.add_argument("--tickers", default="", help="Optional comma-separated ticker filter.")
    ap.add_argument("--execute", action="store_true", help="Apply DB upsert (default is dry-run).")
    args = ap.parse_args()

    repo_root = PROJECT_ROOT
    verify_serving_db(SERVING_DB_PATH)
    bar_interval = _normalize_interval(args.interval)
    tickers_filter = {
        str(t).strip().upper()
        for t in str(args.tickers).split(",")
        if str(t).strip()
    }

    in_path = _resolve_input_path(
        repo_root=repo_root,
        asof_date=str(args.asof_date),
        provider=str(args.provider),
        interval=bar_interval,
        explicit=str(args.input_path),
    )
    df = pd.read_parquet(in_path)
    prepared = _prepare_rows(df, bar_interval=bar_interval, session_type=str(args.session_type), tickers_filter=tickers_filter)
    if prepared.empty:
        print(f"[intraday_backfill] no rows after normalization/filter: {in_path}")
        return 0

    tickers = sorted(prepared["ticker"].dropna().astype(str).str.upper().unique().tolist())
    print(
        f"[intraday_backfill] input={in_path} rows={len(prepared)} tickers={len(tickers)} "
        f"min_ts={prepared['bar_start_ts'].min()} max_ts={prepared['bar_start_ts'].max()}"
    )
    if not args.execute:
        print("[intraday_backfill] dry-run only (pass --execute to upsert).")
        return 0

    con = duckdb.connect(SERVING_DB_PATH)
    try:
        iid_map = _lookup_instrument_ids(con, tickers)
        iid_map = _ensure_dim_instrument_rows(con, tickers, iid_map)
        prepared["instrument_id"] = prepared["ticker"].map(iid_map)
        prepared = prepared[prepared["instrument_id"].notna()].copy()
        prepared["instrument_id"] = prepared["instrument_id"].astype("int64")
        load_df = prepared[
            [
                "instrument_id",
                "bar_start_ts",
                "bar_interval",
                "open",
                "high",
                "low",
                "close",
                "volume",
                "adjustment_type",
                "session_type",
            ]
        ].copy()
        inserted = _upsert_rows(con, load_df)
    finally:
        con.close()

    print(
        f"[intraday_backfill] upsert complete rows={len(load_df)} inserted_new={inserted} "
        f"tickers={load_df['instrument_id'].nunique()}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
