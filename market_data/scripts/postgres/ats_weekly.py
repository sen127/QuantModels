#!/usr/bin/env python3
"""
Load FINRA ATS weekly parquet files into Postgres.

Expected filenames:
  ATS_T1_YYYY-MM-DD.parquet
  ATS_T2_YYYY-MM-DD.parquet

Required columns inside parquet:
  tierDescription, issueSymbolIdentifier, issueName, marketParticipantName, MPID,
  totalWeeklyShareQuantity, totalWeeklyTradeCount, lastUpdateDate

Target table (recommended):
  public.ats_weekly
"""

from __future__ import annotations

import argparse
import os
import re
import time
import datetime as dt
import json
from pathlib import Path

import pandas as pd
import psycopg2
import requests
from psycopg2.extras import execute_values
from collections import OrderedDict


FILENAME_RE = re.compile(r"^ATS_(T1|T2)_(\d{4}-\d{2}-\d{2})\.parquet$", re.IGNORECASE)

REQUIRED_COLS = [
    "tierDescription",
    "issueSymbolIdentifier",
    "issueName",
    "marketParticipantName",
    "MPID",
    "totalWeeklyShareQuantity",
    "totalWeeklyTradeCount",
    "lastUpdateDate",
]

# Parquet -> DB column mapping (lowercase, no quoted identifiers)
COLMAP = {
    "tierDescription": "tierdescription",
    "issueSymbolIdentifier": "issuesymbolidentifier",
    "issueName": "issuename",
    "marketParticipantName": "marketparticipantname",
    "MPID": "mpid",
    "totalWeeklyShareQuantity": "totalweeklysharequantity",
    "totalWeeklyTradeCount": "totalweeklytradecount",
    "lastUpdateDate": "lastupdatedate",
}

API_URL = "https://api.finra.org/data/group/otcMarket/name/weeklySummary"
ATS_FIELDS = [
    "tierDescription",
    "issueSymbolIdentifier",
    "issueName",
    "marketParticipantName",
    "MPID",
    "totalWeeklyShareQuantity",
    "totalWeeklyTradeCount",
    "lastUpdateDate",
]


def load_dotenv(env_file: Path) -> None:
    if not env_file.exists():
        return
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        os.environ.setdefault(k, v)


def parse_file_meta(p: Path) -> tuple[str, str]:
    m = FILENAME_RE.match(p.name)
    if not m:
        raise ValueError(f"Bad ATS filename: {p.name}")
    tier_file = m.group(1).upper()  # T1 / T2
    week = m.group(2)              # YYYY-MM-DD
    return week, tier_file


def monday_of_week(d: dt.date) -> dt.date:
    return d - dt.timedelta(days=d.weekday())


def last_n_mondays(n: int, end_date: dt.date | None = None) -> list[dt.date]:
    end_date = end_date or dt.date.today()
    end_monday = monday_of_week(end_date)
    return [end_monday - dt.timedelta(days=7 * i) for i in range(n)]


def latest_released_week(tier: str, as_of: dt.date | None = None) -> dt.date:
    """
    Return the latest FINRA-published ATS week for a tier.

    FINRA publishes weekly ATS transparency with a lag measured from the
    trading week start date to the initial publication Monday:
    - T1: 3 weeks after weekStartDate
    - T2: 5 weeks after weekStartDate

    Examples observed from live FINRA responses:
    - T1 weekStartDate 2026-05-11 -> initialPublishedDate 2026-06-01
    - T2 weekStartDate 2026-04-27 -> initialPublishedDate 2026-06-01
    """
    as_of = as_of or dt.date.today()
    publish_lag_days = {"T1": 21, "T2": 35}[str(tier).upper().strip()]
    return monday_of_week(as_of - dt.timedelta(days=publish_lag_days))


def released_weeks_for_tier(tier: str, n: int, as_of: dt.date | None = None) -> list[dt.date]:
    latest = latest_released_week(tier=tier, as_of=as_of)
    return [latest - dt.timedelta(days=7 * i) for i in reversed(range(max(1, int(n))))]


def connect():
    return psycopg2.connect(
        host=os.environ["PGHOST"],
        port=int(os.environ.get("PGPORT", "5432")),
        dbname=os.environ["PGDATABASE"],
        user=os.environ["PGUSER"],
        password=os.environ["PGPASSWORD"],
    )


def fetch_week(tier: str, week_start: str, pause: float = 0.25, limit: int = 5000) -> list[dict]:
    rows: list[dict] = []
    offset = 0
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        **(
            {"Authorization": f"Bearer {os.environ['FINRA_BEARER_TOKEN']}"}
            if os.environ.get("FINRA_BEARER_TOKEN")
            else {}
        ),
        "User-Agent": "QuantModels/ATS-weekly-sync",
    }

    while True:
        payload = {
            "compareFilters": [
                {"compareType": "EQUAL", "fieldName": "tierIdentifier", "fieldValue": tier},
                {"compareType": "EQUAL", "fieldName": "summaryTypeCode", "fieldValue": "ATS_W_SMBL_FIRM"},
                {"compareType": "EQUAL", "fieldName": "weekStartDate", "fieldValue": week_start},
            ],
            "limit": limit,
            "offset": offset,
        }

        r = requests.post(API_URL, headers=headers, json=payload, timeout=60)
        if r.status_code == 204:
            break
        if r.status_code == 400:
            try:
                msg = str((r.json() or {}).get("message", ""))
            except Exception:
                msg = ""
            if "Offset of" in msg and "larger than the number of records" in msg:
                break
            raise RuntimeError(
                f"HTTP 400 from FINRA for tier={tier} week={week_start}. Body={r.text[:2000]}"
            )

        r.raise_for_status()
        text = r.text or ""
        if not text.strip():
            break
        try:
            batch = r.json() or []
        except json.JSONDecodeError as e:
            raise RuntimeError(
                f"Non-JSON FINRA response for tier={tier} week={week_start}: "
                f"status={r.status_code} content_type={r.headers.get('content-type')} "
                f"body={text[:500]!r}"
            ) from e
        if not batch:
            break

        rows.extend(batch)
        returned = len(batch)
        if returned < limit:
            break
        offset += returned
        time.sleep(pause)

    return rows


def write_parquet(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    norm_rows: list[dict] = []
    for r in rows:
        rr = dict(r)
        mpid = rr.get("MPID") or rr.get("marketParticipantIdentifier") or rr.get("mpid")
        norm_rows.append(
            {
                "tierDescription": rr.get("tierDescription"),
                "issueSymbolIdentifier": rr.get("issueSymbolIdentifier"),
                "issueName": rr.get("issueName"),
                "marketParticipantName": rr.get("marketParticipantName"),
                "MPID": mpid,
                "totalWeeklyShareQuantity": rr.get("totalWeeklyShareQuantity"),
                "totalWeeklyTradeCount": rr.get("totalWeeklyTradeCount"),
                "lastUpdateDate": rr.get("lastUpdateDate"),
            }
        )

    df = pd.DataFrame(norm_rows)
    if df.empty:
        df = pd.DataFrame(columns=ATS_FIELDS)
    else:
        for col in ATS_FIELDS:
            if col not in df.columns:
                df[col] = pd.NA
        df = df[ATS_FIELDS].copy()
        df = df.sort_values(
            ["tierDescription", "issueSymbolIdentifier", "issueName", "marketParticipantName", "MPID"],
            kind="mergesort",
        )
    df.to_parquet(path, index=False, compression="zstd")


def rows_to_df(rows: list[dict], week_str: str, tier: str, source_file: str = "finra_api") -> pd.DataFrame:
    norm_rows: list[dict] = []
    for r in rows:
        rr = dict(r)
        mpid = rr.get("MPID") or rr.get("marketParticipantIdentifier") or rr.get("mpid")
        norm_rows.append(
            {
                "tierDescription": rr.get("tierDescription"),
                "issueSymbolIdentifier": rr.get("issueSymbolIdentifier"),
                "issueName": rr.get("issueName"),
                "marketParticipantName": rr.get("marketParticipantName"),
                "MPID": mpid,
                "totalWeeklyShareQuantity": rr.get("totalWeeklyShareQuantity"),
                "totalWeeklyTradeCount": rr.get("totalWeeklyTradeCount"),
                "lastUpdateDate": rr.get("lastUpdateDate"),
            }
        )

    df = pd.DataFrame(norm_rows)
    if df.empty:
        df = pd.DataFrame(columns=REQUIRED_COLS)

    missing = [c for c in REQUIRED_COLS if c not in df.columns]
    if missing:
        for c in missing:
            df[c] = pd.NA
    df = df[REQUIRED_COLS].copy().rename(columns=COLMAP)

    df["week"] = pd.to_datetime(week_str).date()
    df["tier"] = str(tier).upper().strip()
    df["source_file"] = str(source_file)

    df["issuesymbolidentifier"] = df["issuesymbolidentifier"].astype(str).str.upper().str.strip()
    df["mpid"] = df["mpid"].astype(str).str.upper().str.strip()
    df["totalweeklysharequantity"] = pd.to_numeric(df["totalweeklysharequantity"], errors="coerce")
    df["totalweeklytradecount"] = pd.to_numeric(df["totalweeklytradecount"], errors="coerce")
    df["lastupdatedate"] = pd.to_datetime(df["lastupdatedate"], errors="coerce").dt.date
    df["totalweeklysharequantity"] = df["totalweeklysharequantity"].round().astype("Int64")
    df["totalweeklytradecount"] = df["totalweeklytradecount"].round().astype("Int64")

    df = df[df["issuesymbolidentifier"].notna() & (df["issuesymbolidentifier"].astype(str).str.len() > 0)]
    df = df[df["mpid"].notna() & (df["mpid"].astype(str).str.len() > 0)]
    df = df.drop_duplicates(
        subset=["tier", "week", "issuesymbolidentifier", "mpid"],
        keep="last",
    )
    return df


def ensure_table(conn) -> None:
    # Canonical lowercase schema (matches README and existing production table).
    ddl = """
    CREATE TABLE IF NOT EXISTS public.ats_weekly (
      tier TEXT NOT NULL,                      -- T1 / T2
      week DATE NOT NULL,                      -- from filename (ATS_T1_YYYY-MM-DD)
      tierdescription TEXT,
      issuesymbolidentifier TEXT,
      issuename TEXT,
      marketparticipantname TEXT,
      mpid TEXT,
      totalweeklysharequantity BIGINT,
      totalweeklytradecount BIGINT,
      lastupdatedate DATE,
      source_file TEXT NOT NULL,
      pulled_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
      PRIMARY KEY (tier, week, issuesymbolidentifier, mpid)
    );
    """
    try:
        with conn.cursor() as cur:
            cur.execute(ddl)
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_ats_weekly_week_symbol
                ON public.ats_weekly (week, issuesymbolidentifier);
                """
            )
        conn.commit()
    except psycopg2.errors.InsufficientPrivilege:
        conn.rollback()
        # If we cannot create objects, verify the table exists and continue.
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT 1
                    FROM information_schema.tables
                    WHERE table_schema = 'public' AND table_name = 'ats_weekly'
                    LIMIT 1
                    """
                )
                row = cur.fetchone()
            if row:
                return
        except Exception:
            pass
        raise RuntimeError(
            "Permission denied creating public.ats_weekly and table not found. "
            "Ask for CREATE privileges or pre-create the table."
        )


def load_one_file(p: Path) -> pd.DataFrame:
    week_str, tier_file = parse_file_meta(p)
    df = pd.read_parquet(p)

    missing = [c for c in REQUIRED_COLS if c not in df.columns]
    if missing:
        raise ValueError(f"{p.name} missing cols: {missing}")

    df = df[REQUIRED_COLS].copy()

    # Rename parquet columns to DB columns (lowercase)
    df = df.rename(columns=COLMAP)

    # week_str is a single YYYY-MM-DD value from the filename.
    df["week"] = pd.to_datetime(week_str).date()
    df["tier"] = tier_file
    df["source_file"] = p.name

    # normalize
    df["issuesymbolidentifier"] = df["issuesymbolidentifier"].astype(str).str.upper().str.strip()
    df["mpid"] = df["mpid"].astype(str).str.upper().str.strip()

    df["totalweeklysharequantity"] = pd.to_numeric(df["totalweeklysharequantity"], errors="coerce")
    df["totalweeklytradecount"] = pd.to_numeric(df["totalweeklytradecount"], errors="coerce")
    df["lastupdatedate"] = pd.to_datetime(df["lastupdatedate"], errors="coerce").dt.date
    df["totalweeklysharequantity"] = df["totalweeklysharequantity"].round().astype("Int64")
    df["totalweeklytradecount"] = df["totalweeklytradecount"].round().astype("Int64")

    df = df[df["issuesymbolidentifier"].notna() & (df["issuesymbolidentifier"].astype(str).str.len() > 0)]
    df = df[df["mpid"].notna() & (df["mpid"].astype(str).str.len() > 0)]

    # FINRA sometimes includes duplicate (tier, week, symbol, mpid) rows inside a single file.
    # Postgres cannot upsert duplicate keys within the same INSERT .. VALUES statement.
    # Keep the last occurrence (after normalization) to make the upsert deterministic.
    df = df.drop_duplicates(
        subset=["tier", "week", "issuesymbolidentifier", "mpid"],
        keep="last",
    )

    return df


def _none_if_na(v):
    return None if pd.isna(v) else v


def week_tier_exists(conn, week: str, tier: str) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT 1
            FROM public.ats_weekly
            WHERE week = %s AND tier = %s
            LIMIT 1
            """,
            [week, tier],
        )
        row = cur.fetchone()
    return row is not None


def upsert_df(conn, df: pd.DataFrame) -> int:
    insert_sql = """
    INSERT INTO public.ats_weekly (
      tier, week, tierdescription, issuesymbolidentifier, issuename,
      marketparticipantname, mpid, totalweeklysharequantity,
      totalweeklytradecount, lastupdatedate, source_file
    )
    VALUES %s
    ON CONFLICT (tier, week, issuesymbolidentifier, mpid)
    DO UPDATE SET
      tierdescription = EXCLUDED.tierdescription,
      issuename = EXCLUDED.issuename,
      marketparticipantname = EXCLUDED.marketparticipantname,
      totalweeklysharequantity = EXCLUDED.totalweeklysharequantity,
      totalweeklytradecount = EXCLUDED.totalweeklytradecount,
      lastupdatedate = EXCLUDED.lastupdatedate,
      source_file = EXCLUDED.source_file,
      pulled_at = CURRENT_TIMESTAMP;
    """

    # Build rows and *guarantee* uniqueness of the upsert key within this single execute_values call.
    # Even if a FINRA file contains duplicates, Postgres cannot handle duplicate ON CONFLICT keys
    # inside the same INSERT statement.
    keyed: "OrderedDict[tuple, list]" = OrderedDict()

    for r in df.itertuples(index=False):
        tier = _none_if_na(getattr(r, "tier", None))
        week = getattr(r, "week", None)
        sym = _none_if_na(getattr(r, "issuesymbolidentifier", None))
        mpid = _none_if_na(getattr(r, "mpid", None))

        key = (tier, week, sym, mpid)

        row = [
            tier,
            week,
            _none_if_na(getattr(r, "tierdescription", None)),
            sym,
            _none_if_na(getattr(r, "issuename", None)),
            _none_if_na(getattr(r, "marketparticipantname", None)),
            mpid,
            int(getattr(r, "totalweeklysharequantity"))
            if pd.notna(getattr(r, "totalweeklysharequantity", None))
            else None,
            int(getattr(r, "totalweeklytradecount"))
            if pd.notna(getattr(r, "totalweeklytradecount", None))
            else None,
            _none_if_na(getattr(r, "lastupdatedate", None)),
            _none_if_na(getattr(r, "source_file", None)),
        ]

        # Keep the last occurrence for any duplicate key.
        keyed[key] = row

    rows = list(keyed.values())
    if len(rows) != len(df):
        print(f"Deduped ATS rows inside file: {len(df)} -> {len(rows)}")

    with conn.cursor() as cur:
        execute_values(cur, insert_sql, rows, page_size=5000)
    conn.commit()
    return len(rows)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env-file", type=str, default="", help="Path to .env (default: QuantModels/.env)")
    ap.add_argument("--weeks", type=int, default=8, help="Lookback window in weeks for missing ATS checks.")
    ap.add_argument("--pause", type=float, default=0.25, help="Pause between FINRA paginated requests.")
    ap.add_argument(
        "--overwrite-existing",
        action="store_true",
        help="If set, upsert even when rows for (tier,week) already exist. Default is missing-only.",
    )
    args = ap.parse_args()

    root = Path(__file__).resolve().parents[3]  # QuantModels/
    env_path = Path(args.env_file).expanduser().resolve() if args.env_file else (root / ".env")
    load_dotenv(env_path)

    conn = connect()
    try:
        ensure_table(conn)
        total_rows = 0
        as_of = dt.date.today()
        tier_weeks = {tier: released_weeks_for_tier(tier, args.weeks, as_of=as_of) for tier in ("T1", "T2")}
        for tier in ("T1", "T2"):
            latest_week = tier_weeks[tier][-1].isoformat()
            print(f"{tier}: latest expected FINRA-published week as of {as_of.isoformat()} is {latest_week}")
        for tier in ("T1", "T2"):
            for week_date in tier_weeks[tier]:
                week = week_date.isoformat()
                if not bool(args.overwrite_existing) and week_tier_exists(conn, week, tier):
                    print(f"ATS_{tier}_{week}: skip existing week+tier ({week}, {tier})")
                    continue
                try:
                    rows = fetch_week(tier=tier, week_start=week, pause=float(args.pause))
                    if not rows:
                        print(f"ATS_{tier}_{week}: no data from FINRA")
                        continue
                    df = rows_to_df(rows, week_str=week, tier=tier, source_file=f"FINRA_API_{tier}_{week}")
                    if df.empty:
                        print(f"ATS_{tier}_{week}: parsed 0 usable rows")
                        continue
                    n = upsert_df(conn, df)
                    total_rows += n
                    print(f"ATS_{tier}_{week}: upserted {n} rows (fetched={len(rows)})")
                except Exception as e:
                    print(f"ATS_{tier}_{week}: fetch error: {e}")

        print(f"Done. Total rows upserted: {total_rows}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
