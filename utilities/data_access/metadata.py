"""DuckDB-first security metadata accessor for enrichment workflows."""

from __future__ import annotations

import datetime as dt
from typing import Iterable, Optional

import duckdb
import numpy as np
import pandas as pd

from utilities.config import SERVING_DB_PATH
from utilities.db_guard import verify_serving_db, connect_db


_OUT_COLS = [
    "ticker",
    "_fetched_at",
    "source",
    "marketCap",
    "floatShares",
    "beta",
    "heldPercentInstitutions",
    "heldPercentInsiders",
    "sector",
    "industry",
    "roe",
    "operMargin",
    "debtToEquity",
    "salesYoY",
    "epsYoY",
    "shortPercentOfFloat",
    "shortRatio",
]


def _connect_db() -> duckdb.DuckDBPyConnection:
    return connect_db(SERVING_DB_PATH, read_only=True)


def _norm_tickers(tickers: Iterable[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for t in tickers:
        tok = str(t or "").strip().upper()
        if not tok or tok in seen:
            continue
        seen.add(tok)
        out.append(tok)
    return out


def _to_date(asof_date: object) -> dt.date:
    if asof_date is None:
        return dt.date.today()
    try:
        d = pd.to_datetime(asof_date, errors="coerce").date()
    except Exception:
        d = None
    return d if d is not None else dt.date.today()


def _empty(tickers: list[str]) -> pd.DataFrame:
    base = pd.DataFrame({"ticker": tickers})
    for c in _OUT_COLS:
        if c not in base.columns:
            base[c] = np.nan
    base["source"] = "none"
    base["_fetched_at"] = pd.Timestamp.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    return base[_OUT_COLS]


def get_security_metadata(
    tickers: Iterable[str],
    *,
    asof_date: object = None,
) -> pd.DataFrame:
    """Return enrichment-friendly metadata rows keyed by ticker.

    Source priority:
    1) md_snapshot_context (latest context <= asof_date)
    2) md_fundamentals (latest knowledge <= asof_date)
    """
    req = _norm_tickers(tickers)
    if not req:
        return _empty([])
    asof = _to_date(asof_date)

    con = _connect_db()
    try:
        ph = ",".join(["?"] * len(req))
        params: list[object] = list(req) + [asof]

        q_ctx = f"""
            WITH ranked AS (
                SELECT
                    UPPER(di.ticker) AS ticker,
                    c.market_cap,
                    c.float_shares,
                    c.beta,
                    c.inst_own_pct,
                    c.snapshot_ts,
                    ROW_NUMBER() OVER (
                        PARTITION BY UPPER(di.ticker)
                        ORDER BY
                            COALESCE(c.price_asof_session_date, CAST(c.snapshot_ts AS DATE)) DESC,
                            c.snapshot_ts DESC
                    ) AS rn
                FROM md_snapshot_context c
                JOIN dim_instrument di
                  ON di.instrument_id = c.instrument_id
                WHERE UPPER(di.ticker) IN ({ph})
                  AND COALESCE(c.price_asof_session_date, CAST(c.snapshot_ts AS DATE)) <= ?
            )
            SELECT ticker, market_cap, float_shares, beta, inst_own_pct, snapshot_ts
            FROM ranked
            WHERE rn = 1
        """
        ctx = con.execute(q_ctx, params).fetchdf()

        q_fund = f"""
            WITH ranked AS (
                SELECT
                    UPPER(di.ticker) AS ticker,
                    f.market_cap,
                    f.float_shares,
                    f.beta,
                    f.inst_own_pct,
                    f.knowledge_ts,
                    ROW_NUMBER() OVER (
                        PARTITION BY UPPER(di.ticker)
                        ORDER BY f.knowledge_ts DESC
                    ) AS rn
                FROM md_fundamentals f
                JOIN dim_instrument di
                  ON di.instrument_id = f.instrument_id
                WHERE UPPER(di.ticker) IN ({ph})
                  AND CAST(f.knowledge_ts AS DATE) <= ?
            )
            SELECT ticker, market_cap, float_shares, beta, inst_own_pct, knowledge_ts
            FROM ranked
            WHERE rn = 1
        """
        fund = con.execute(q_fund, params).fetchdf()
    finally:
        con.close()

    base = pd.DataFrame({"ticker": req})
    if ctx is None or ctx.empty:
        ctx = pd.DataFrame(columns=["ticker", "market_cap", "float_shares", "beta", "inst_own_pct", "snapshot_ts"])
    if fund is None or fund.empty:
        fund = pd.DataFrame(columns=["ticker", "market_cap", "float_shares", "beta", "inst_own_pct", "knowledge_ts"])

    merged = base.merge(ctx, on="ticker", how="left", suffixes=("", "_ctx")).merge(
        fund,
        on="ticker",
        how="left",
        suffixes=("_ctx", "_fund"),
    )

    out = pd.DataFrame({"ticker": merged["ticker"].astype(str).str.upper()})
    out["marketCap"] = pd.to_numeric(merged["market_cap_ctx"], errors="coerce").combine_first(
        pd.to_numeric(merged["market_cap_fund"], errors="coerce")
    )
    out["floatShares"] = pd.to_numeric(merged["float_shares_ctx"], errors="coerce").combine_first(
        pd.to_numeric(merged["float_shares_fund"], errors="coerce")
    )
    out["beta"] = pd.to_numeric(merged["beta_ctx"], errors="coerce").combine_first(
        pd.to_numeric(merged["beta_fund"], errors="coerce")
    )
    out["heldPercentInstitutions"] = pd.to_numeric(
        merged["inst_own_pct_ctx"], errors="coerce"
    ).combine_first(pd.to_numeric(merged["inst_own_pct_fund"], errors="coerce"))

    # Not currently available in warehouse tables; leave as null for fallback sources.
    out["heldPercentInsiders"] = np.nan
    out["sector"] = np.nan
    out["industry"] = np.nan
    out["roe"] = np.nan
    out["operMargin"] = np.nan
    out["debtToEquity"] = np.nan
    out["salesYoY"] = np.nan
    out["epsYoY"] = np.nan
    out["shortPercentOfFloat"] = np.nan
    out["shortRatio"] = np.nan

    source = np.where(
        merged["snapshot_ts"].notna(),
        "duckdb_snapshot_context",
        np.where(merged["knowledge_ts"].notna(), "duckdb_fundamentals", "none"),
    )
    out["source"] = source
    out["_fetched_at"] = pd.Timestamp.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")

    for c in _OUT_COLS:
        if c not in out.columns:
            out[c] = np.nan
    return out[_OUT_COLS]

