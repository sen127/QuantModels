#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Iterable, Sequence
from zoneinfo import ZoneInfo

import pandas as pd
from psycopg2.extras import execute_values

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utilities.env_loader import load_env
from utilities.postgres import connect_postgres
from utilities.questrade_client import qt_get_symbols_by_names


DEFAULT_TICKERS_FILE = ROOT / "market_data" / "processed" / "tickers" / "ticker_universe.txt"
DEFAULT_TABLE = "qt_symbol_master"
LOCAL_TZ = ZoneInfo("America/Toronto")


def _read_tickers(path: Path) -> list[str]:
    if not path.exists():
        raise FileNotFoundError(f"Tickers file not found: {path}")

    if path.suffix.lower() == ".parquet":
        df = pd.read_parquet(path)
        for col in ("ticker", "tic", "symbol"):
            if col in df.columns:
                vals = df[col]
                return vals.dropna().astype(str).str.strip().str.upper().drop_duplicates().tolist()
        raise ValueError(f"Ticker parquet missing ticker column: {path}")

    if path.suffix.lower() == ".csv":
        df = pd.read_csv(path)
        for col in ("ticker", "tic", "symbol"):
            if col in df.columns:
                vals = df[col]
                return vals.dropna().astype(str).str.strip().str.upper().drop_duplicates().tolist()
        if len(df.columns) >= 1:
            vals = df.iloc[:, 0]
            return vals.dropna().astype(str).str.strip().str.upper().drop_duplicates().tolist()
        return []

    out: list[str] = []
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        s = raw.strip()
        if s and not s.startswith("#"):
            out.append(s.upper())
    return list(dict.fromkeys(out))


def _batched(items: Sequence[str], size: int) -> Iterable[list[str]]:
    step = max(1, int(size))
    for i in range(0, len(items), step):
        yield list(items[i:i + step])


def _ensure_table(conn, table: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS public.{table} (
              ticker TEXT PRIMARY KEY,
              symbol_id BIGINT,
              market_cap DOUBLE PRECISION,
              shares_outstanding DOUBLE PRECISION,
              average_vol_20d DOUBLE PRECISION,
              average_vol_3m DOUBLE PRECISION,
              eps DOUBLE PRECISION,
              pe DOUBLE PRECISION,
              dividend DOUBLE PRECISION,
              dividend_yield DOUBLE PRECISION,
              ex_date DATE,
              sector TEXT,
              industry_group TEXT,
              industry_subgroup TEXT,
              description TEXT,
              listing_exchange TEXT,
              security_type TEXT,
              currency TEXT,
              has_options BOOLEAN,
              is_tradable BOOLEAN,
              is_quotable BOOLEAN,
              asof_date DATE,
              pulled_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
    conn.commit()


def _coerce_row(rec: dict) -> tuple:
    ex_date = pd.to_datetime(rec.get("exDate"), errors="coerce")
    asof_date = pd.Timestamp.now(tz=LOCAL_TZ).date()
    return (
        str(rec.get("symbol", "") or "").strip().upper(),
        int(rec.get("symbolId")) if pd.notna(pd.to_numeric(rec.get("symbolId"), errors="coerce")) else None,
        pd.to_numeric(rec.get("marketCap"), errors="coerce"),
        pd.to_numeric(rec.get("outstandingShares"), errors="coerce"),
        pd.to_numeric(rec.get("averageVol20Days"), errors="coerce"),
        pd.to_numeric(rec.get("averageVol3Months"), errors="coerce"),
        pd.to_numeric(rec.get("eps"), errors="coerce"),
        pd.to_numeric(rec.get("pe"), errors="coerce"),
        pd.to_numeric(rec.get("dividend"), errors="coerce"),
        pd.to_numeric(rec.get("yield"), errors="coerce"),
        None if pd.isna(ex_date) else ex_date.date(),
        str(rec.get("industrySector", "") or "").strip() or None,
        str(rec.get("industryGroup", "") or "").strip() or None,
        str(rec.get("industrySubgroup", "") or "").strip() or None,
        str(rec.get("description", "") or "").strip() or None,
        str(rec.get("listingExchange", "") or "").strip() or None,
        str(rec.get("securityType", "") or "").strip() or None,
        str(rec.get("currency", "") or "").strip() or None,
        bool(rec.get("hasOptions")) if rec.get("hasOptions") is not None else None,
        bool(rec.get("isTradable")) if rec.get("isTradable") is not None else None,
        bool(rec.get("isQuotable")) if rec.get("isQuotable") is not None else None,
        asof_date,
    )


def _upsert_rows(conn, table: str, rows: list[tuple]) -> int:
    if not rows:
        return 0
    with conn.cursor() as cur:
        execute_values(
            cur,
            f"""
            INSERT INTO public.{table} (
              ticker, symbol_id, market_cap, shares_outstanding,
              average_vol_20d, average_vol_3m, eps, pe,
              dividend, dividend_yield, ex_date,
              sector, industry_group, industry_subgroup,
              description, listing_exchange, security_type, currency,
              has_options, is_tradable, is_quotable, asof_date
            ) VALUES %s
            ON CONFLICT (ticker) DO UPDATE SET
              symbol_id = EXCLUDED.symbol_id,
              market_cap = EXCLUDED.market_cap,
              shares_outstanding = EXCLUDED.shares_outstanding,
              average_vol_20d = EXCLUDED.average_vol_20d,
              average_vol_3m = EXCLUDED.average_vol_3m,
              eps = EXCLUDED.eps,
              pe = EXCLUDED.pe,
              dividend = EXCLUDED.dividend,
              dividend_yield = EXCLUDED.dividend_yield,
              ex_date = EXCLUDED.ex_date,
              sector = EXCLUDED.sector,
              industry_group = EXCLUDED.industry_group,
              industry_subgroup = EXCLUDED.industry_subgroup,
              description = EXCLUDED.description,
              listing_exchange = EXCLUDED.listing_exchange,
              security_type = EXCLUDED.security_type,
              currency = EXCLUDED.currency,
              has_options = EXCLUDED.has_options,
              is_tradable = EXCLUDED.is_tradable,
              is_quotable = EXCLUDED.is_quotable,
              asof_date = EXCLUDED.asof_date,
              pulled_at = CURRENT_TIMESTAMP
            """,
            rows,
            page_size=500,
        )
    conn.commit()
    return len(rows)


def _prune_missing(conn, table: str, current_tickers: Sequence[str]) -> int:
    if not current_tickers:
        return 0
    with conn.cursor() as cur:
        cur.execute(f"DELETE FROM public.{table} WHERE ticker <> ALL(%s)", (list(current_tickers),))
        n = int(cur.rowcount or 0)
    conn.commit()
    return n


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Fetch Questrade symbol detail snapshot and upsert into Postgres.")
    ap.add_argument("--tickers-file", default=str(DEFAULT_TICKERS_FILE))
    ap.add_argument("--table", default=DEFAULT_TABLE)
    ap.add_argument("--batch-size", type=int, default=int(os.getenv("QT_SYMBOL_BATCH_SIZE", "100")))
    ap.add_argument("--prune-missing", action="store_true", help="Delete rows for tickers not present in this run universe.")
    return ap.parse_args()


def main() -> int:
    load_env()
    args = parse_args()
    tickers = _read_tickers(Path(args.tickers_file))
    if not tickers:
        raise SystemExit(f"No tickers loaded from {args.tickers_file}")

    total_found = 0
    total_missing = 0
    rows: list[tuple] = []

    for batch in _batched(tickers, args.batch_size):
        payload = qt_get_symbols_by_names(batch, timeout=30)
        found_map: dict[str, dict] = {}
        for rec in payload:
            sym = str(rec.get("symbol", "") or "").strip().upper()
            if sym and sym not in found_map:
                found_map[sym] = rec
        for ticker in batch:
            rec = found_map.get(ticker)
            if rec is None:
                total_missing += 1
                continue
            rows.append(_coerce_row(rec))
            total_found += 1

    with connect_postgres() as conn:
        _ensure_table(conn, args.table)
        upserted = _upsert_rows(conn, args.table, rows)
        pruned = _prune_missing(conn, args.table, tickers) if args.prune_missing else 0

    print(
        f"[qt_symbol_master] universe={len(tickers)} found={total_found} "
        f"missing={total_missing} upserted={upserted} pruned={pruned} table=public.{args.table}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
