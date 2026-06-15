"""Shared fundamentals accessors (Postgres read-only with local AV cache fallback)."""

from __future__ import annotations

import datetime as dt
import os
from pathlib import Path
from typing import Iterable, Optional

import pandas as pd

from utilities.postgres import postgres_available, query_postgres_df_readonly

try:
    from utilities.alpha_vantage import fetch_raw as av_fetch_raw
except Exception:  # pragma: no cover
    av_fetch_raw = None


_ROOT = Path(__file__).resolve().parents[2]
_OVERVIEW_CACHE = _ROOT / "LeapFrog" / "data" / "cache" / "fundamentals" / "av_overview.parquet"
_OVERVIEW_COLUMNS = [
    "ticker",
    "asof_date",
    "pulled_at",
    "market_cap",
    "float_shares",
    "beta",
    "inst_own_pct",
    "cik",
]


def _norm_tickers(tickers: Iterable[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for t in tickers:
        tok = str(t or "").strip().upper()
        # Normalize feed suffixes like MSEX-QG / IRD-ND to core ticker.
        if "-" in tok:
            tok = tok.split("-", 1)[0].strip()
        if not tok or tok in seen:
            continue
        seen.add(tok)
        out.append(tok)
    return out


def _to_date(asof_date: object) -> Optional[dt.date]:
    if asof_date is None:
        return None
    try:
        ts = pd.to_datetime(asof_date, errors="coerce")
    except Exception:
        ts = pd.NaT
    if pd.isna(ts):
        return None
    return ts.date()


def _as_float(value: object) -> Optional[float]:
    v = pd.to_numeric(pd.Series([value]), errors="coerce").iloc[0]
    if pd.isna(v):
        return None
    return float(v)


def _empty_overview_df() -> pd.DataFrame:
    return pd.DataFrame(columns=_OVERVIEW_COLUMNS)


def _load_overview_cache() -> pd.DataFrame:
    if not _OVERVIEW_CACHE.exists():
        return _empty_overview_df()
    try:
        d = pd.read_parquet(_OVERVIEW_CACHE)
    except Exception:
        return _empty_overview_df()
    if d is None or d.empty:
        return _empty_overview_df()
    out = d.copy()
    for col in _OVERVIEW_COLUMNS:
        if col not in out.columns:
            out[col] = None
    out["ticker"] = out["ticker"].astype(str).str.upper().str.strip()
    out["asof_date"] = pd.to_datetime(out["asof_date"], errors="coerce").dt.date
    out["pulled_at"] = pd.to_datetime(out["pulled_at"], errors="coerce")
    for col in ["market_cap", "float_shares", "beta", "inst_own_pct"]:
        out[col] = pd.to_numeric(out[col], errors="coerce")
    return out[_OVERVIEW_COLUMNS].copy()


def _upsert_overview_cache(rows: list[dict[str, object]]) -> None:
    if not rows:
        return
    add = pd.DataFrame(rows)
    for col in _OVERVIEW_COLUMNS:
        if col not in add.columns:
            add[col] = None
    add = add[_OVERVIEW_COLUMNS].copy()

    old = _load_overview_cache()
    if old.empty:
        merged = add.copy()
    else:
        # Build from records instead of DataFrame concat to avoid pandas all-NA concat warnings.
        old_records = old[_OVERVIEW_COLUMNS].to_dict(orient="records")
        add_records = add[_OVERVIEW_COLUMNS].to_dict(orient="records")
        merged = pd.DataFrame(old_records + add_records, columns=_OVERVIEW_COLUMNS)
    merged["ticker"] = merged["ticker"].astype(str).str.upper().str.strip()
    merged["asof_date"] = pd.to_datetime(merged["asof_date"], errors="coerce").dt.date
    merged["pulled_at"] = pd.to_datetime(merged["pulled_at"], errors="coerce")
    merged = merged.dropna(subset=["ticker", "asof_date"])
    merged = merged.sort_values(["ticker", "asof_date", "pulled_at"], ascending=[True, False, False], na_position="last")
    merged = merged.drop_duplicates(subset=["ticker", "asof_date"], keep="first")

    _OVERVIEW_CACHE.parent.mkdir(parents=True, exist_ok=True)
    merged.to_parquet(_OVERVIEW_CACHE, index=False)


def _query_overview_db(tickers: list[str], asof: Optional[dt.date]) -> pd.DataFrame:
    if not tickers or not postgres_available():
        return _empty_overview_df()
    where_asof = ""
    params: list[object] = [tickers]
    if asof is not None:
        where_asof = "AND asof_date <= %s"
        params.append(asof)

    parts: list[pd.DataFrame] = []

    q_qt = f"""
        SELECT
            UPPER(ticker) AS ticker,
            asof_date,
            pulled_at,
            market_cap::double precision AS market_cap,
            shares_outstanding::double precision AS float_shares,
            NULL::double precision AS beta,
            NULL::double precision AS inst_own_pct,
            NULL::text AS cik
        FROM qt_symbol_master
        WHERE UPPER(ticker) = ANY(%s)
          {where_asof}
    """
    try:
        qt = query_postgres_df_readonly(q_qt, params=params)
    except Exception:
        qt = _empty_overview_df()
    if qt is not None and not qt.empty:
        parts.append(qt.copy())

    missing = tickers
    if parts:
        hit = set(parts[0]["ticker"].astype(str).str.upper().str.strip().tolist())
        missing = [t for t in tickers if t not in hit]

    if missing:
        av_params: list[object] = [missing]
        av_where_asof = ""
        if asof is not None:
            av_where_asof = "AND asof_date <= %s"
            av_params.append(asof)
        q_av = f"""
            WITH ranked AS (
                SELECT
                    UPPER(ticker) AS ticker,
                    asof_date,
                    pulled_at,
                    "MarketCapitalization"::double precision AS market_cap,
                    COALESCE("SharesFloat"::double precision, "SharesOutstanding"::double precision) AS float_shares,
                    "Beta"::double precision AS beta,
                    "PercentInstitutions"::double precision AS inst_own_pct,
                    NULLIF(TRIM("CIK"), '') AS cik,
                    ROW_NUMBER() OVER (
                        PARTITION BY UPPER(ticker)
                        ORDER BY asof_date DESC NULLS LAST, pulled_at DESC NULLS LAST
                    ) AS rn
                FROM av_company_overview_daily
                WHERE UPPER(ticker) = ANY(%s)
                  {av_where_asof}
            )
            SELECT
                ticker,
                asof_date,
                pulled_at,
                market_cap,
                float_shares,
                beta,
                inst_own_pct,
                cik
            FROM ranked
            WHERE rn = 1
        """
        try:
            av = query_postgres_df_readonly(q_av, params=av_params)
        except Exception:
            av = _empty_overview_df()
        if av is not None and not av.empty:
            parts.append(av.copy())

    if not parts:
        return _empty_overview_df()

    d = pd.concat(parts, ignore_index=True)
    for col in _OVERVIEW_COLUMNS:
        if col not in d.columns:
            d[col] = None
    d["ticker"] = d["ticker"].astype(str).str.upper().str.strip()
    d["asof_date"] = pd.to_datetime(d["asof_date"], errors="coerce").dt.date
    d["pulled_at"] = pd.to_datetime(d["pulled_at"], errors="coerce")
    for col in ["market_cap", "float_shares", "beta", "inst_own_pct"]:
        d[col] = pd.to_numeric(d[col], errors="coerce")
    d = d.sort_values(["ticker", "asof_date", "pulled_at"], ascending=[True, False, False], na_position="last")
    d = d.drop_duplicates(subset=["ticker"], keep="first")
    return d[_OVERVIEW_COLUMNS].copy()


def _rows_from_cache(tickers: list[str], asof: Optional[dt.date]) -> pd.DataFrame:
    cached = _load_overview_cache()
    if cached.empty:
        return _empty_overview_df()
    out = cached[cached["ticker"].isin(tickers)].copy()
    if asof is not None:
        out = out[out["asof_date"] <= asof].copy()
    if out.empty:
        return _empty_overview_df()
    out = out.sort_values(["ticker", "asof_date", "pulled_at"], ascending=[True, False, False], na_position="last")
    out = out.drop_duplicates(subset=["ticker"], keep="first")
    return out[_OVERVIEW_COLUMNS].copy()


def _fetch_overview_from_api(ticker: str) -> Optional[dict[str, object]]:
    if av_fetch_raw is None:
        return None
    try:
        payload = av_fetch_raw("OVERVIEW", {"symbol": str(ticker).strip().upper()})
    except Exception:
        return None
    if not isinstance(payload, dict) or not payload:
        return None

    mc = _as_float(payload.get("MarketCapitalization"))
    if mc is None:
        return None

    asof_guess = pd.to_datetime(payload.get("LatestQuarter"), errors="coerce")
    if pd.isna(asof_guess):
        asof_date = dt.date.today()
    else:
        asof_date = asof_guess.date()

    return {
        "ticker": str(payload.get("Symbol", ticker)).upper().strip(),
        "asof_date": asof_date,
        "pulled_at": pd.Timestamp.utcnow().tz_localize(None),
        "market_cap": mc,
        "float_shares": _as_float(payload.get("SharesFloat") or payload.get("SharesOutstanding")),
        "beta": _as_float(payload.get("Beta")),
        "inst_own_pct": _as_float(payload.get("PercentInstitutions")),
        "cik": str(payload.get("CIK", "") or "").strip() or None,
    }


def _env_api_fallback_enabled() -> bool:
    raw = str(os.getenv("QM_LEAPFROG_FUNDAMENTALS_API_FALLBACK", "1")).strip().lower()
    return raw in {"1", "true", "yes", "y", "on"}


def get_latest_fundamentals(
    tickers: Iterable[str],
    *,
    asof_date: object = None,
) -> pd.DataFrame:
    """Return latest available fundamentals per ticker (DB read-only + local cache/API fallback)."""
    req = _norm_tickers(tickers)
    if not req:
        return pd.DataFrame(
            columns=["ticker", "market_cap", "float_shares", "beta", "inst_own_pct", "knowledge_ts"]
        )
    asof = _to_date(asof_date)

    db_rows = _query_overview_db(req, asof)
    hit = set(db_rows["ticker"].astype(str).str.upper().tolist()) if not db_rows.empty else set()
    missing = [t for t in req if t not in hit]

    cache_rows = _rows_from_cache(missing, asof) if missing else _empty_overview_df()
    hit_cache = set(cache_rows["ticker"].astype(str).str.upper().tolist()) if not cache_rows.empty else set()
    missing_api = [t for t in missing if t not in hit_cache]

    api_rows: list[dict[str, object]] = []
    if missing_api and _env_api_fallback_enabled():
        for ticker in missing_api:
            row = _fetch_overview_from_api(ticker)
            if row is not None:
                api_rows.append(row)
        _upsert_overview_cache(api_rows)

    parts: list[pd.DataFrame] = []
    if not db_rows.empty:
        parts.append(db_rows)
    if not cache_rows.empty:
        parts.append(cache_rows)
    if api_rows:
        parts.append(pd.DataFrame(api_rows)[_OVERVIEW_COLUMNS])
    if not parts:
        return pd.DataFrame(
            columns=["ticker", "market_cap", "float_shares", "beta", "inst_own_pct", "knowledge_ts"]
        )

    if len(parts) == 1:
        out = parts[0].copy()
    else:
        out = pd.concat(parts, ignore_index=True)
    out["ticker"] = out["ticker"].astype(str).str.upper().str.strip()
    out = out[out["ticker"].isin(req)].copy()
    out["asof_date"] = pd.to_datetime(out["asof_date"], errors="coerce")
    out["pulled_at"] = pd.to_datetime(out["pulled_at"], errors="coerce")
    if asof is not None:
        out = out[out["asof_date"].dt.date <= asof].copy()
    out = out.sort_values(["ticker", "asof_date", "pulled_at"], ascending=[True, False, False], na_position="last")
    out = out.drop_duplicates(subset=["ticker"], keep="first")
    out["knowledge_ts"] = out["asof_date"].combine_first(out["pulled_at"])
    out = out[["ticker", "market_cap", "float_shares", "beta", "inst_own_pct", "knowledge_ts"]]
    out["ticker"] = out["ticker"].astype(str).str.upper().str.strip()
    return out.reset_index(drop=True)


def get_market_cap(ticker: str, asof_date: object = None) -> Optional[float]:
    """Return market cap for ticker as of date (latest known <= asof_date)."""
    t = str(ticker or "").strip().upper()
    if not t:
        return None
    df = get_latest_fundamentals([t], asof_date=asof_date)
    if df.empty:
        return None
    v = pd.to_numeric(df.iloc[0].get("market_cap"), errors="coerce")
    if pd.isna(v):
        return None
    return float(v)
