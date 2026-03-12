#!/usr/bin/env python3
"""Pull Alpha Vantage EARNINGS_CALENDAR and upsert into one lean Postgres table.

Design goals:
- Single API call per run (EARNINGS_CALENDAR)
- Single canonical table keyed by (ticker, report_date)
- No extra indexes beyond primary key
- Track visibility drift via first_seen_asof / last_seen_asof / is_active
"""

from __future__ import annotations

import argparse
import datetime as dt
import io
import os
import sys
from pathlib import Path
from typing import Any, Iterable, List, Optional, Sequence, Tuple

import pandas as pd
import psycopg2
from psycopg2.extras import execute_values

# Add project root to path
ROOT_DIR = Path(__file__).resolve().parents[3]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from utilities.alpha_vantage import fetch_raw
from utilities.env_loader import load_env


DEFAULT_TABLE = "av_earnings_calendar_daily"


def _connect() -> psycopg2.extensions.connection:
    return psycopg2.connect(
        host=os.environ["PGHOST"],
        port=int(os.environ.get("PGPORT", "5432")),
        dbname=os.environ["PGDATABASE"],
        user=os.environ["PGUSER"],
        password=os.environ["PGPASSWORD"],
    )


def _norm_ticker(v: Any) -> str:
    return str(v or "").strip().upper()


def _to_date(v: Any) -> Optional[dt.date]:
    ts = pd.to_datetime(v, errors="coerce")
    if pd.isna(ts):
        return None
    return pd.Timestamp(ts).date()


def _clean_text(v: Any) -> Optional[str]:
    s = str(v or "").strip()
    return s if s else None


def _to_numeric(v: Any) -> Optional[float]:
    x = pd.to_numeric(v, errors="coerce")
    if pd.isna(x):
        return None
    return float(x)


def _ensure_table(conn: psycopg2.extensions.connection, table: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS public.{table} (
              ticker             TEXT        NOT NULL,
              report_date        DATE        NOT NULL,
              fiscal_date_ending DATE,
              company_name       TEXT,
              estimate           NUMERIC(18,6),
              currency           TEXT,
              time_of_day        TEXT,
              first_seen_asof    DATE        NOT NULL,
              last_seen_asof     DATE        NOT NULL,
              source             TEXT        NOT NULL,
              is_active          BOOLEAN     NOT NULL DEFAULT TRUE,
              pulled_at          TIMESTAMP   NOT NULL DEFAULT CURRENT_TIMESTAMP,
              PRIMARY KEY (ticker, report_date)
            );
            """
        )
    conn.commit()


def _fetch_calendar(horizon: str) -> pd.DataFrame:
    raw = fetch_raw("EARNINGS_CALENDAR", {"horizon": horizon}, datatype="csv")
    df = pd.read_csv(io.StringIO(str(raw)))
    if df.empty:
        return pd.DataFrame(
            columns=[
                "ticker",
                "report_date",
                "fiscal_date_ending",
                "company_name",
                "estimate",
                "currency",
                "time_of_day",
            ]
        )

    if "symbol" not in df.columns or "reportDate" not in df.columns:
        raise RuntimeError(
            f"Unexpected EARNINGS_CALENDAR schema. Columns found: {list(df.columns)}"
        )

    out = pd.DataFrame()
    out["ticker"] = df["symbol"].map(_norm_ticker)
    out["report_date"] = df["reportDate"].map(_to_date)
    out["fiscal_date_ending"] = df.get("fiscalDateEnding", pd.Series(index=df.index)).map(_to_date)
    out["company_name"] = df.get("name", pd.Series(index=df.index)).map(_clean_text)
    out["estimate"] = df.get("estimate", pd.Series(index=df.index)).map(_to_numeric)
    out["currency"] = df.get("currency", pd.Series(index=df.index)).map(_clean_text)
    out["time_of_day"] = df.get("timeOfTheDay", pd.Series(index=df.index)).map(_clean_text)

    out = out[
        out["ticker"].astype(str).str.len().gt(0) & out["report_date"].notna()
    ].copy()
    if out.empty:
        return out

    out = out.drop_duplicates(subset=["ticker", "report_date"], keep="last")
    out = out.sort_values(["ticker", "report_date"], ascending=[True, True]).reset_index(drop=True)
    return out


def _to_rows(
    df: pd.DataFrame,
    asof_date: dt.date,
    source: str,
) -> List[Tuple[Any, ...]]:
    rows: List[Tuple[Any, ...]] = []
    for rec in df.to_dict(orient="records"):
        rows.append(
            (
                rec.get("ticker"),
                rec.get("report_date"),
                rec.get("fiscal_date_ending"),
                rec.get("company_name"),
                rec.get("estimate"),
                rec.get("currency"),
                rec.get("time_of_day"),
                asof_date,  # first_seen_asof
                asof_date,  # last_seen_asof
                source,
            )
        )
    return rows


def _upsert_rows(
    conn: psycopg2.extensions.connection,
    table: str,
    rows: Sequence[Tuple[Any, ...]],
) -> int:
    if not rows:
        return 0
    with conn.cursor() as cur:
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
    conn.commit()
    return int(len(rows))


def _deactivate_stale_future(
    conn: psycopg2.extensions.connection,
    table: str,
    asof_date: dt.date,
    stale_days: int,
) -> int:
    cutoff = asof_date - dt.timedelta(days=max(0, int(stale_days)))
    with conn.cursor() as cur:
        cur.execute(
            f"""
            UPDATE public.{table}
               SET is_active = FALSE,
                   pulled_at = CURRENT_TIMESTAMP
             WHERE report_date >= %s
               AND last_seen_asof < %s
               AND is_active = TRUE
            """,
            (asof_date, cutoff),
        )
        n = int(cur.rowcount or 0)
    conn.commit()
    return n


def _count_active(conn: psycopg2.extensions.connection, table: str, asof_date: dt.date) -> int:
    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT COUNT(*)
              FROM public.{table}
             WHERE is_active = TRUE
               AND report_date >= %s
            """,
            (asof_date,),
        )
        row = cur.fetchone()
    return int(row[0] if row else 0)


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="Fetch Alpha Vantage EARNINGS_CALENDAR and upsert into public.av_earnings_calendar_daily."
    )
    ap.add_argument("--horizon", choices=["3month", "6month", "12month"], default="12month")
    ap.add_argument("--table", default=DEFAULT_TABLE)
    ap.add_argument("--asof-date", default="", help="YYYY-MM-DD (default: today)")
    ap.add_argument(
        "--stale-days",
        type=int,
        default=14,
        help="Mark future rows inactive when last_seen_asof < asof_date - stale_days.",
    )
    ap.add_argument(
        "--no-deactivate-stale",
        action="store_true",
        help="Skip stale deactivation pass.",
    )
    return ap.parse_args()


def main() -> int:
    args = parse_args()
    load_env()

    asof_date = (
        pd.Timestamp(args.asof_date).date()
        if str(args.asof_date).strip()
        else dt.date.today()
    )
    source = f"alphavantage:EARNINGS_CALENDAR:{args.horizon}"

    cal = _fetch_calendar(args.horizon)
    rows = _to_rows(cal, asof_date=asof_date, source=source)

    with _connect() as conn:
        _ensure_table(conn, args.table)
        upserted = _upsert_rows(conn, args.table, rows)
        deactivated = 0
        if not bool(args.no_deactivate_stale):
            deactivated = _deactivate_stale_future(
                conn,
                args.table,
                asof_date=asof_date,
                stale_days=int(args.stale_days),
            )
        active_future = _count_active(conn, args.table, asof_date=asof_date)

    print(
        f"[earnings_calendar] table=public.{args.table} asof={asof_date} "
        f"horizon={args.horizon} fetched={len(cal)} upserted={upserted} "
        f"deactivated={deactivated} active_future={active_future}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
