from __future__ import annotations

import datetime as dt
import io
import os
from typing import Any, Iterable, Optional

import pandas as pd

from utilities.alpha_vantage import fetch_raw as av_fetch_raw
from utilities.postgres import connect_postgres, postgres_available, query_postgres_df_readonly

try:
    from psycopg2.extras import execute_values
except Exception:  # pragma: no cover
    execute_values = None


def _safe_sql_ident(name: str, default: str) -> str:
    s = str(name or "").strip()
    if s and s.replace("_", "").isalnum() and s[0].isalpha():
        return s
    return default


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


def _to_date(v: Any) -> Optional[dt.date]:
    ts = pd.to_datetime(v, errors="coerce")
    if pd.isna(ts):
        return None
    return pd.Timestamp(ts).date()


def _query_db_rows(
    tickers: list[str],
    *,
    asof_date: dt.date,
    min_signal_date: dt.date,
    table_name: str,
) -> pd.DataFrame:
    cols = ["ticker", "report_date", "source"]
    if not tickers or query_postgres_df_readonly is None or not postgres_available():
        return pd.DataFrame(columns=cols)
    table = _safe_sql_ident(table_name, "av_earnings_calendar_daily")
    q = f"""
        SELECT
            ticker,
            report_date,
            source
        FROM public.{table}
        WHERE ticker = ANY(%s)
          AND report_date >= %s
          AND first_seen_asof <= %s
          AND last_seen_asof >= %s
        ORDER BY ticker, report_date
    """
    try:
        got = query_postgres_df_readonly(q, params=[tickers, min_signal_date, asof_date, asof_date])
    except Exception:
        return pd.DataFrame(columns=cols)
    if got is None or got.empty:
        return pd.DataFrame(columns=cols)
    out = got.copy()
    out["ticker"] = out["ticker"].astype(str).str.upper().str.strip()
    out["report_date"] = pd.to_datetime(out["report_date"], errors="coerce").dt.normalize()
    out["source"] = out.get("source", "").astype(str)
    out = out.dropna(subset=["ticker", "report_date"])
    out = out.drop_duplicates(subset=["ticker", "report_date"], keep="first")
    return out[cols].sort_values(["ticker", "report_date"]).reset_index(drop=True)


def _fetch_calendar_from_av(horizon: str) -> pd.DataFrame:
    if av_fetch_raw is None:
        return pd.DataFrame(columns=["ticker", "report_date", "fiscal_date_ending", "company_name", "estimate", "currency", "time_of_day", "source"])
    raw = av_fetch_raw("EARNINGS_CALENDAR", {"horizon": horizon}, datatype="csv")
    df = pd.read_csv(io.StringIO(str(raw)))
    if df is None or df.empty:
        return pd.DataFrame(columns=["ticker", "report_date", "fiscal_date_ending", "company_name", "estimate", "currency", "time_of_day", "source"])
    out = pd.DataFrame()
    out["ticker"] = df.get("symbol", pd.Series(dtype=object)).astype(str).str.upper().str.strip()
    out["report_date"] = pd.to_datetime(df.get("reportDate"), errors="coerce").dt.normalize()
    out["fiscal_date_ending"] = pd.to_datetime(df.get("fiscalDateEnding"), errors="coerce").dt.normalize()
    out["company_name"] = df.get("name", pd.Series(dtype=object)).astype(str).str.strip().replace({"": None})
    out["estimate"] = pd.to_numeric(df.get("estimate"), errors="coerce")
    out["currency"] = df.get("currency", pd.Series(dtype=object)).astype(str).str.strip().replace({"": None})
    out["time_of_day"] = df.get("timeOfTheDay", pd.Series(dtype=object)).astype(str).str.strip().replace({"": None})
    out["source"] = "alphavantage"
    out = out[out["ticker"].ne("") & out["report_date"].notna()].copy()
    out = out.drop_duplicates(subset=["ticker", "report_date"], keep="last")
    return out.sort_values(["ticker", "report_date"]).reset_index(drop=True)


def _upsert_rows(df: pd.DataFrame, *, asof_date: dt.date, table_name: str) -> None:
    if df is None or df.empty or execute_values is None or not postgres_available():
        return
    table = _safe_sql_ident(table_name, "av_earnings_calendar_daily")
    rows: list[tuple[Any, ...]] = []
    for rec in df.to_dict(orient="records"):
        rows.append(
            (
                rec.get("ticker"),
                _to_date(rec.get("report_date")),
                _to_date(rec.get("fiscal_date_ending")),
                rec.get("company_name"),
                rec.get("estimate"),
                rec.get("currency"),
                rec.get("time_of_day"),
                asof_date,
                asof_date,
                str(rec.get("source") or "alphavantage"),
            )
        )
    if not rows:
        return
    with connect_postgres() as con:
        with con.cursor() as cur:
            execute_values(
                cur,
                f"""
                INSERT INTO public.{table} (
                  ticker, report_date, fiscal_date_ending, company_name,
                  estimate, currency, time_of_day,
                  first_seen_asof, last_seen_asof, source
                ) VALUES %s
                ON CONFLICT (ticker, report_date) DO UPDATE SET
                  fiscal_date_ending = COALESCE(EXCLUDED.fiscal_date_ending, public.{table}.fiscal_date_ending),
                  company_name = COALESCE(EXCLUDED.company_name, public.{table}.company_name),
                  estimate = COALESCE(EXCLUDED.estimate, public.{table}.estimate),
                  currency = COALESCE(EXCLUDED.currency, public.{table}.currency),
                  time_of_day = COALESCE(EXCLUDED.time_of_day, public.{table}.time_of_day),
                  last_seen_asof = GREATEST(public.{table}.last_seen_asof, EXCLUDED.last_seen_asof),
                  source = EXCLUDED.source,
                  is_active = TRUE,
                  pulled_at = CURRENT_TIMESTAMP
                """,
                rows,
                page_size=1000,
            )
        con.commit()


def get_earnings_calendar_rows(
    tickers: Iterable[str],
    *,
    asof_date: object,
    min_signal_date: object,
    table_name: str = "av_earnings_calendar_daily",
    allow_vendor: Optional[bool] = None,
    horizon: Optional[str] = None,
) -> pd.DataFrame:
    req = _norm_tickers(tickers)
    cols = ["ticker", "report_date", "source"]
    if not req:
        return pd.DataFrame(columns=cols)

    asof_dt = _to_date(asof_date) or dt.date.today()
    min_dt = _to_date(min_signal_date) or asof_dt
    allow_vendor_flag = allow_vendor
    if allow_vendor_flag is None:
        raw = str(os.getenv("HD_EARNINGS_ALLOW_VENDOR", "1")).strip().lower()
        allow_vendor_flag = raw in {"1", "true", "yes", "y", "on"}
    horizon_eff = str(horizon or os.getenv("HD_EARNINGS_HORIZON", "12month")).strip() or "12month"

    db_rows = _query_db_rows(req, asof_date=asof_dt, min_signal_date=min_dt, table_name=table_name)
    covered = set(db_rows["ticker"].astype(str).tolist()) if not db_rows.empty else set()
    missing = [t for t in req if t not in covered]
    if not missing or not allow_vendor_flag:
        return db_rows

    try:
        vendor = _fetch_calendar_from_av(horizon_eff)
    except Exception:
        return db_rows
    if vendor.empty:
        return db_rows

    vendor = vendor[vendor["ticker"].isin(req)].copy()
    vendor = vendor[vendor["report_date"].dt.date >= min_dt].copy()
    if vendor.empty:
        return db_rows

    try:
        _upsert_rows(vendor, asof_date=asof_dt, table_name=table_name)
    except Exception:
        pass

    if db_rows.empty:
        return vendor[cols].drop_duplicates(subset=["ticker", "report_date"], keep="first").sort_values(["ticker", "report_date"]).reset_index(drop=True)

    merged = pd.concat([db_rows[cols], vendor[cols]], ignore_index=True)
    merged = merged.drop_duplicates(subset=["ticker", "report_date"], keep="first")
    return merged.sort_values(["ticker", "report_date"]).reset_index(drop=True)
