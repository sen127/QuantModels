"""Refillable Options EOD access helpers."""

from __future__ import annotations

from datetime import date, datetime
from typing import Optional, Sequence

import duckdb
import pandas as pd

from utilities.config import SERVING_DB_PATH
from utilities.db_guard import verify_serving_db


def _connect_db() -> duckdb.DuckDBPyConnection:
    verify_serving_db(SERVING_DB_PATH)
    return duckdb.connect(SERVING_DB_PATH)


def _ensure_date(v: date | datetime | str | pd.Timestamp) -> date:
    ts = pd.to_datetime(v, errors="coerce")
    if pd.isna(ts):
        raise ValueError(f"invalid date value: {v!r}")
    return ts.date()


def _normalize_ticker(t: str) -> str:
    return str(t).strip().upper()


def get_options_eod(
    tickers: Sequence[str],
    start_date: date | datetime | str | pd.Timestamp,
    end_date: date | datetime | str | pd.Timestamp,
) -> pd.DataFrame:
    """Read canonical options EOD aggregates from DuckDB default view."""
    start_d = _ensure_date(start_date)
    end_d = _ensure_date(end_date)
    if end_d < start_d:
        return pd.DataFrame()

    ticker_list = sorted({_normalize_ticker(t) for t in tickers if str(t).strip()})
    if not ticker_list:
        return pd.DataFrame()

    placeholders = ",".join(["?"] * len(ticker_list))
    q = f"""
        SELECT
            UPPER(i.ticker) AS ticker,
            e.session_date,
            e.instrument_id,
            e.net_gex,
            e.call_wall,
            e.put_wall,
            e.gamma_strength,
            e.iv_mean,
            e.vanna_index,
            e.dex_index,
            e.total_call_oi,
            e.total_put_oi,
            e.total_call_vol,
            e.total_put_vol,
            e.net_gamma_proxy,
            e.is_gap
        FROM md_options_eod_daily_default e
        JOIN dim_instrument i
          ON i.instrument_id = e.instrument_id
        WHERE UPPER(i.ticker) IN ({placeholders})
          AND e.session_date BETWEEN ? AND ?
        ORDER BY ticker, e.session_date
    """
    params = list(ticker_list) + [start_d, end_d]
    with _connect_db() as con:
        df = con.execute(q, params).fetchdf()
    if df.empty:
        return df
    df["ticker"] = df["ticker"].astype(str).str.upper()
    df["session_date"] = pd.to_datetime(df["session_date"], errors="coerce").dt.date
    return df


def rebuild_options_eod_from_contract_snapshots(
    session_dates: Optional[Sequence[date | datetime | str | pd.Timestamp]] = None,
) -> int:
    """Refill EOD aggregates from canonical contract snapshots (idempotent upsert)."""
    with _connect_db() as con:
        date_filter = ""
        params: list[object] = []
        if session_dates:
            days = sorted({_ensure_date(d) for d in session_dates})
            placeholders = ",".join(["?"] * len(days))
            date_filter = f"WHERE session_date IN ({placeholders})"
            params.extend(days)

        agg_q = f"""
            SELECT
                instrument_id,
                session_date,
                SUM(CASE WHEN UPPER(cp) = 'C' THEN open_interest ELSE 0 END) AS total_call_oi,
                SUM(CASE WHEN UPPER(cp) = 'P' THEN open_interest ELSE 0 END) AS total_put_oi,
                SUM(CASE WHEN UPPER(cp) = 'C' THEN volume ELSE 0 END) AS total_call_vol,
                SUM(CASE WHEN UPPER(cp) = 'P' THEN volume ELSE 0 END) AS total_put_vol,
                AVG(iv) AS iv_mean,
                SUM(gamma * 100 * open_interest) AS net_gamma_proxy,
                SUM(gamma * 100 * open_interest) AS net_gex,
                SUM(ABS(gamma) * 100 * open_interest) AS gamma_strength
            FROM md_options_contract_snapshot
            {date_filter}
            GROUP BY 1, 2
        """
        agg = con.execute(agg_q, params).fetchdf()
        if agg.empty:
            return 0

        con.register("tmp_options_eod_rebuild", agg)
        con.execute(
            """
            INSERT INTO md_options_eod_daily (
                instrument_id, session_date,
                total_call_oi, total_put_oi, total_call_vol, total_put_vol,
                iv_mean, net_gamma_proxy, net_gex, gamma_strength
            )
            SELECT
                instrument_id, session_date,
                total_call_oi, total_put_oi, total_call_vol, total_put_vol,
                iv_mean, net_gamma_proxy, net_gex, gamma_strength
            FROM tmp_options_eod_rebuild
            ON CONFLICT (instrument_id, session_date) DO UPDATE SET
                total_call_oi = EXCLUDED.total_call_oi,
                total_put_oi = EXCLUDED.total_put_oi,
                total_call_vol = EXCLUDED.total_call_vol,
                total_put_vol = EXCLUDED.total_put_vol,
                iv_mean = EXCLUDED.iv_mean,
                net_gamma_proxy = EXCLUDED.net_gamma_proxy,
                net_gex = EXCLUDED.net_gex,
                gamma_strength = EXCLUDED.gamma_strength
            """
        )
        return int(len(agg))

