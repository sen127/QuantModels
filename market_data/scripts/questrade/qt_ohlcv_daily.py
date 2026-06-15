#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pandas as pd
from pandas.tseries.offsets import BDay
from psycopg2.extras import execute_values

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utilities.env_loader import load_env
from utilities.postgres import connect_postgres
from utilities.questrade_client import qt_get_candles, qt_get_symbols_by_names


DEFAULT_TICKERS_FILE = ROOT / "market_data" / "processed" / "tickers" / "ticker_universe.txt"
DEFAULT_STATUS_TABLE = "av_ohlcv_ticker_status"
DEFAULT_SYMBOL_TABLE = "qt_symbol_master"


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


def _ensure_tables(conn, status_table: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS public.av_ohlcv_daily (
              ticker TEXT NOT NULL,
              session_date DATE NOT NULL,
              open NUMERIC,
              high NUMERIC,
              low NUMERIC,
              close NUMERIC,
              adj_close NUMERIC,
              volume BIGINT,
              dividend_amount NUMERIC,
              split_coefficient NUMERIC,
              last_refreshed DATE,
              output_size TEXT,
              time_zone TEXT,
              pulled_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
              PRIMARY KEY (ticker, session_date)
            );
            """
        )
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS public.{status_table} (
              ticker TEXT PRIMARY KEY,
              status TEXT NOT NULL,
              last_success DATE,
              last_attempt TIMESTAMP,
              last_error TEXT,
              updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        cur.execute(
            f"""
            ALTER TABLE public.{status_table}
            DROP CONSTRAINT IF EXISTS {status_table}_status_check;
            """
        )
        cur.execute(
            f"""
            ALTER TABLE public.{status_table}
            ADD CONSTRAINT {status_table}_status_check
            CHECK (status IN ('ok','no_data','invalid_symbol','rate_limited','timeout','network_error','server_error','parse_error'));
            """
        )
    conn.commit()


def _query_symbol_ids(conn, table: str, tickers: list[str]) -> dict[str, int]:
    if not tickers:
        return {}
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT ticker, symbol_id
                FROM public.{table}
                WHERE ticker = ANY(%s)
                  AND symbol_id IS NOT NULL
                """,
                (tickers,),
            )
            rows = cur.fetchall()
    except Exception:
        return {}
    out: dict[str, int] = {}
    for ticker, symbol_id in rows:
        try:
            out[str(ticker).upper().strip()] = int(symbol_id)
        except Exception:
            continue
    return out


def _resolve_symbol_ids(tickers: list[str], batch_size: int) -> dict[str, int]:
    out: dict[str, int] = {}
    for i in range(0, len(tickers), max(1, int(batch_size))):
        batch = tickers[i:i + max(1, int(batch_size))]
        payload = qt_get_symbols_by_names(batch, timeout=30)
        for rec in payload:
            sym = str(rec.get("symbol", "") or "").strip().upper()
            sid = pd.to_numeric(rec.get("symbolId"), errors="coerce")
            if sym and pd.notna(sid):
                out[sym] = int(sid)
    return out


def _session_window(asof_date: dt.date, repair_bdays: int) -> tuple[str, str]:
    start_dt = (pd.Timestamp(asof_date) - BDay(max(2, int(repair_bdays)))).date()
    start_txt = f"{start_dt.isoformat()}T09:30:00-04:00"
    end_txt = f"{asof_date.isoformat()}T23:59:59-04:00"
    return start_txt, end_txt


def _parse_candles(ticker: str, candles: list[dict]) -> pd.DataFrame:
    rows: list[tuple] = []
    for rec in candles:
        start = pd.to_datetime(rec.get("start"), errors="coerce")
        if pd.isna(start):
            continue
        rows.append(
            (
                str(ticker).upper().strip(),
                start.date(),
                pd.to_numeric(rec.get("open"), errors="coerce"),
                pd.to_numeric(rec.get("high"), errors="coerce"),
                pd.to_numeric(rec.get("low"), errors="coerce"),
                pd.to_numeric(rec.get("close"), errors="coerce"),
                pd.to_numeric(rec.get("volume"), errors="coerce"),
            )
        )
    if not rows:
        return pd.DataFrame(columns=["ticker", "session_date", "open", "high", "low", "close", "volume"])
    out = pd.DataFrame(rows, columns=["ticker", "session_date", "open", "high", "low", "close", "volume"])
    for c in ["open", "high", "low", "close", "volume"]:
        out[c] = pd.to_numeric(out[c], errors="coerce")
    out = out.dropna(subset=["ticker", "session_date", "open", "high", "low", "close", "volume"])
    out = out.sort_values(["ticker", "session_date"]).drop_duplicates(subset=["ticker", "session_date"], keep="last")
    return out.reset_index(drop=True)


def _upsert_ohlcv(conn, df: pd.DataFrame) -> int:
    if df is None or df.empty:
        return 0
    rows: list[tuple] = []
    for r in df.itertuples(index=False):
        rows.append(
            (
                str(r.ticker).upper(),
                r.session_date,
                float(r.open),
                float(r.high),
                float(r.low),
                float(r.close),
                float(r.close),
                int(max(0, round(float(r.volume)))),
                0.0,
                1.0,
                r.session_date,
                "qt_daily",
                "US/Eastern",
            )
        )
    with conn.cursor() as cur:
        execute_values(
            cur,
            """
            INSERT INTO public.av_ohlcv_daily (
              ticker, session_date, open, high, low, close,
              adj_close, volume, dividend_amount, split_coefficient,
              last_refreshed, output_size, time_zone
            ) VALUES %s
            ON CONFLICT (ticker, session_date) DO UPDATE SET
              open = EXCLUDED.open,
              high = EXCLUDED.high,
              low = EXCLUDED.low,
              close = EXCLUDED.close,
              adj_close = EXCLUDED.adj_close,
              volume = EXCLUDED.volume,
              dividend_amount = EXCLUDED.dividend_amount,
              split_coefficient = EXCLUDED.split_coefficient,
              last_refreshed = EXCLUDED.last_refreshed,
              output_size = EXCLUDED.output_size,
              time_zone = EXCLUDED.time_zone,
              pulled_at = CURRENT_TIMESTAMP
            """,
            rows,
            page_size=500,
        )
    conn.commit()
    return len(rows)


def _upsert_status(conn, table: str, rows: list[tuple]) -> int:
    if not rows:
        return 0
    with conn.cursor() as cur:
        execute_values(
            cur,
            f"""
            INSERT INTO public.{table}(ticker, status, last_success, last_attempt, last_error, updated_at)
            VALUES %s
            ON CONFLICT (ticker) DO UPDATE SET
                status = EXCLUDED.status,
                last_success = COALESCE(EXCLUDED.last_success, public.{table}.last_success),
                last_attempt = EXCLUDED.last_attempt,
                last_error = EXCLUDED.last_error,
                updated_at = EXCLUDED.updated_at
            """,
            rows,
            page_size=500,
        )
    conn.commit()
    return len(rows)


def _classify_error(exc: Exception) -> str:
    msg = str(exc or "").lower()
    if "401" in msg or "403" in msg:
        return "network_error"
    if "429" in msg or "rate" in msg:
        return "rate_limited"
    if "timeout" in msg:
        return "timeout"
    if "50" in msg:
        return "server_error"
    return "parse_error"


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Fetch nightly Questrade daily OHLCV and upsert into av_ohlcv_daily.")
    ap.add_argument("--tickers-file", default=str(DEFAULT_TICKERS_FILE))
    ap.add_argument("--status-table", default=DEFAULT_STATUS_TABLE)
    ap.add_argument("--symbol-table", default=DEFAULT_SYMBOL_TABLE)
    ap.add_argument("--symbol-batch-size", type=int, default=int(os.getenv("QT_SYMBOL_BATCH_SIZE", "100")))
    ap.add_argument("--workers", type=int, default=int(os.getenv("QM_WORKERS", "8")))
    ap.add_argument("--repair-bdays", type=int, default=int(os.getenv("QT_OHLCV_REPAIR_BDAYS", "5")))
    ap.add_argument("--asof-date", default="")
    return ap.parse_args()


def main() -> int:
    load_env()
    args = parse_args()
    tickers = _read_tickers(Path(args.tickers_file))
    if not tickers:
        raise SystemExit(f"No tickers loaded from {args.tickers_file}")

    asof_date = pd.to_datetime(args.asof_date or dt.date.today(), errors="coerce")
    if pd.isna(asof_date):
        raise SystemExit(f"Invalid asof-date: {args.asof_date}")
    asof_day = pd.Timestamp(asof_date).date()

    with connect_postgres() as conn:
        _ensure_tables(conn, args.status_table)
        symbol_map = _query_symbol_ids(conn, args.symbol_table, tickers)

    missing = [t for t in tickers if t not in symbol_map]
    if missing:
        symbol_map.update(_resolve_symbol_ids(missing, args.symbol_batch_size))

    start_txt, end_txt = _session_window(asof_day, args.repair_bdays)
    frames: list[pd.DataFrame] = []
    status_rows: list[tuple] = []
    now_ts = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)

    def _fetch_one(ticker: str, symbol_id: int) -> tuple[str, pd.DataFrame, str, dt.date | None, str | None]:
        try:
            candles = qt_get_candles(
                symbol_id,
                start_time=start_txt,
                end_time=end_txt,
                interval="OneDay",
                timeout=30,
            )
            df = _parse_candles(ticker, candles)
            if df.empty:
                return ticker, df, "no_data", None, "empty_candles"
            last_success = pd.to_datetime(df["session_date"], errors="coerce").dropna().max()
            ok_date = None if pd.isna(last_success) else pd.Timestamp(last_success).date()
            return ticker, df, "ok", ok_date, None
        except Exception as exc:
            return ticker, pd.DataFrame(), _classify_error(exc), None, str(exc)[:500]

    with ThreadPoolExecutor(max_workers=max(1, int(args.workers))) as ex:
        future_map = {}
        for ticker in tickers:
            symbol_id = symbol_map.get(ticker)
            if symbol_id is None:
                status_rows.append((ticker, "invalid_symbol", None, now_ts, "symbol_id_not_found", now_ts))
                continue
            future_map[ex.submit(_fetch_one, ticker, symbol_id)] = ticker
        for fut in as_completed(future_map):
            ticker, df, status, last_success, last_error = fut.result()
            if not df.empty:
                frames.append(df)
            status_rows.append((ticker, status, last_success, now_ts, last_error, now_ts))

    all_rows = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(
        columns=["ticker", "session_date", "open", "high", "low", "close", "volume"]
    )

    with connect_postgres() as conn:
        upserted = _upsert_ohlcv(conn, all_rows)
        _upsert_status(conn, args.status_table, status_rows)

    ok_count = sum(1 for _, status, *_ in status_rows if status == "ok")
    fail_count = len(status_rows) - ok_count
    print(
        f"[qt_ohlcv_daily] universe={len(tickers)} resolved={len(symbol_map)} ok={ok_count} "
        f"fail={fail_count} rows_upserted={upserted} asof={asof_day}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
