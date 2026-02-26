#!/usr/bin/env python3
"""Pull Alpha Vantage technical indicators (SMA/RSI) and upsert into Postgres.

Status-table behavior is aligned with existing AV scripts:
- status table schema: ticker, status, last_success, last_attempt, last_error, updated_at
- status enum: ok,no_data,invalid_symbol,rate_limited,timeout,network_error,server_error,parse_error
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import queue
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import pandas as pd
import psycopg2
from psycopg2.extras import execute_values
import requests

# market_data/scripts/postgres/av_technical_indicators_daily.py -> parents[3] = repo root
ROOT_DIR = Path(__file__).resolve().parents[3]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from utilities.env_loader import load_env

load_env()

AV_URL = "https://www.alphavantage.co/query"
DEFAULT_TICKERS_FILE = ROOT_DIR / "market_data" / "processed" / "tickers" / "ticker_universe.txt"
DEFAULT_STATUS_TABLE = "av_ohlcv_ticker_status"
DEFAULT_TI_STATUS_TABLE = "av_technical_indicators_ticker_status"
DEFAULT_TABLE = "av_technical_indicators_daily"
DEFAULT_WORKERS = int(os.getenv("AV_WORKERS", "4"))
DEFAULT_TIMEOUT = int(os.getenv("AV_TIMEOUT_SECONDS", "30"))
DEFAULT_RPM = int(os.getenv("AV_RPM", "550"))
DEFAULT_BATCH_SIZE = int(os.getenv("AV_BATCH_SIZE", "100"))

STATUS_ALLOWED = {
    "ok",
    "no_data",
    "invalid_symbol",
    "rate_limited",
    "timeout",
    "network_error",
    "server_error",
    "parse_error",
}


class GlobalRateLimiter:
    def __init__(self, rpm: int):
        self.interval = 60.0 / max(int(rpm), 1)
        self._lock = threading.Lock()
        self._next_ts = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            if now < self._next_ts:
                time.sleep(self._next_ts - now)
                now = time.monotonic()
            self._next_ts = max(self._next_ts, now) + self.interval


def _pg_conn():
    return psycopg2.connect(
        host=os.getenv("PGHOST", "localhost"),
        port=int(os.getenv("PGPORT", "5432")),
        dbname=os.getenv("PGDATABASE", "market_data"),
        user=os.getenv("PGUSER"),
        password=os.getenv("PGPASSWORD"),
    )


def _dedupe_keep_order(items: Iterable[str]) -> List[str]:
    seen = set()
    out: List[str] = []
    for x in items:
        s = str(x or "").strip().upper()
        if not s or s in seen:
            continue
        seen.add(s)
        out.append(s)
    return out


def _read_tickers(path: Path) -> List[str]:
    if not path.exists():
        raise FileNotFoundError(f"Tickers file not found: {path}")

    if path.suffix.lower() in {".parquet", ".pq"}:
        df = pd.read_parquet(path)
    elif path.suffix.lower() == ".csv":
        df = pd.read_csv(path)
    else:
        tickers = []
        for line in path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s and not s.startswith("#"):
                tickers.append(s.upper())
        return _dedupe_keep_order(tickers)

    for col in ("ticker", "tic", "symbol"):
        if col in df.columns:
            vals = (
                df[col]
                .dropna()
                .astype(str)
                .str.strip()
                .str.upper()
                .tolist()
            )
            return _dedupe_keep_order(vals)
    if len(df.columns) >= 1:
        vals = (
            df.iloc[:, 0]
            .dropna()
            .astype(str)
            .str.strip()
            .str.upper()
            .tolist()
        )
        return _dedupe_keep_order(vals)
    return []


def _ensure_indicator_table(conn, table: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS public.{table} (
              ticker TEXT NOT NULL,
              session_date DATE NOT NULL,
              sma_20 NUMERIC,
              sma_50 NUMERIC,
              sma_200 NUMERIC,
              rsi_14 NUMERIC,
              pulled_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
              PRIMARY KEY (ticker, session_date)
            );
            """
        )
    conn.commit()


def _ensure_status_table(conn, table: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS public.{table} (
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
            ALTER TABLE public.{table}
            DROP CONSTRAINT IF EXISTS {table}_status_check;
            """
        )
        cur.execute(
            f"""
            ALTER TABLE public.{table}
            ADD CONSTRAINT {table}_status_check
            CHECK (status IN ('ok','no_data','invalid_symbol','rate_limited','timeout','network_error','server_error','parse_error'));
            """
        )
    conn.commit()


def _select_tickers_from_status(conn, table: str) -> List[str]:
    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT ticker
            FROM public.{table}
            WHERE status = 'ok'
            ORDER BY ticker
            """
        )
        return [str(r[0]).strip().upper() for r in cur.fetchall()]


def _status_of(conn, table: str, ticker: str) -> Optional[str]:
    with conn.cursor() as cur:
        cur.execute(f"SELECT status FROM public.{table} WHERE ticker = %s", (ticker,))
        row = cur.fetchone()
        return str(row[0]).strip().lower() if row and row[0] else None


def _upsert_status(
    conn,
    table: str,
    ticker: str,
    status: str,
    last_success: Optional[dt.date] = None,
    last_error: Optional[str] = None,
) -> None:
    s = str(status or "").strip().lower()
    if s not in STATUS_ALLOWED:
        s = "server_error"
    with conn.cursor() as cur:
        cur.execute(
            f"""
            INSERT INTO public.{table}(ticker, status, last_success, last_attempt, last_error, updated_at)
            VALUES (%s, %s, %s, CURRENT_TIMESTAMP, %s, CURRENT_TIMESTAMP)
            ON CONFLICT (ticker) DO UPDATE
            SET status = EXCLUDED.status,
                last_success = COALESCE(EXCLUDED.last_success, public.{table}.last_success),
                last_attempt = CURRENT_TIMESTAMP,
                last_error = EXCLUDED.last_error,
                updated_at = CURRENT_TIMESTAMP
            """,
            (ticker, s, last_success, (str(last_error)[:2000] if last_error else None)),
        )


def _upsert_indicator_rows(conn, table: str, rows: List[Tuple[Any, ...]]) -> int:
    if not rows:
        return 0
    with conn.cursor() as cur:
        execute_values(
            cur,
            f"""
            INSERT INTO public.{table} (
              ticker, session_date, sma_20, sma_50, sma_200, rsi_14, pulled_at
            ) VALUES %s
            ON CONFLICT (ticker, session_date) DO UPDATE SET
              sma_20 = EXCLUDED.sma_20,
              sma_50 = EXCLUDED.sma_50,
              sma_200 = EXCLUDED.sma_200,
              rsi_14 = EXCLUDED.rsi_14,
              pulled_at = EXCLUDED.pulled_at
            """,
            rows,
            page_size=500,
        )
    return int(len(rows))


def _classify_av_error(payload: Any, status_code: int) -> Tuple[str, str]:
    if status_code == 429:
        return "rate_limited", "HTTP 429"
    if status_code >= 500:
        return "server_error", f"HTTP {status_code}"
    if status_code >= 400:
        return "server_error", f"HTTP {status_code}"
    if not isinstance(payload, dict):
        return "parse_error", "Non-JSON response"

    err = str(payload.get("Error Message") or "").strip()
    if err:
        if "invalid" in err.lower() and "symbol" in err.lower():
            return "invalid_symbol", err
        return "server_error", err

    note = str(payload.get("Note") or payload.get("Information") or "").strip()
    if note:
        n = note.lower()
        if "frequency" in n or "rate" in n or "call" in n:
            return "rate_limited", note
        return "server_error", note
    return "ok", ""


def _api_ticker(ticker: str) -> str:
    return str(ticker or "").strip().upper().replace("/", "-").replace(".", "-")


def _fetch_indicator_series(
    session: requests.Session,
    limiter: GlobalRateLimiter,
    apikey: str,
    ticker: str,
    function: str,
    time_period: int,
    interval: str,
    series_type: str,
    timeout_s: int,
) -> Tuple[str, str, Dict[dt.date, float]]:
    params = {
        "function": function,
        "symbol": _api_ticker(ticker),
        "interval": interval,
        "time_period": str(int(time_period)),
        "series_type": series_type,
        "apikey": apikey,
        "datatype": "json",
    }
    limiter.wait()
    r = session.get(AV_URL, params=params, timeout=int(timeout_s))
    status_code = int(r.status_code)
    try:
        payload = r.json()
    except Exception:
        payload = None

    st, msg = _classify_av_error(payload, status_code)
    if st != "ok":
        return st, msg, {}

    if function == "SMA":
        ta_key = "Technical Analysis: SMA"
        value_key = "SMA"
    elif function == "RSI":
        ta_key = "Technical Analysis: RSI"
        value_key = "RSI"
    else:
        return "parse_error", f"unsupported_indicator:{function}", {}

    raw_series = payload.get(ta_key) if isinstance(payload, dict) else None
    if not isinstance(raw_series, dict) or not raw_series:
        return "no_data", f"missing_{ta_key}", {}

    out: Dict[dt.date, float] = {}
    for ds, vals in raw_series.items():
        d = pd.to_datetime(ds, errors="coerce")
        if pd.isna(d):
            continue
        if not isinstance(vals, dict):
            continue
        v = pd.to_numeric(vals.get(value_key), errors="coerce")
        if pd.isna(v):
            continue
        out[d.date()] = float(v)

    if not out:
        return "no_data", f"empty_{value_key}", {}
    return "ok", "", out


def _pick_session_date(
    asof_date: dt.date,
    sma20: Dict[dt.date, float],
    sma50: Dict[dt.date, float],
    sma200: Dict[dt.date, float],
    rsi14: Dict[dt.date, float],
) -> Optional[dt.date]:
    common = set(sma20.keys()) & set(sma50.keys()) & set(sma200.keys()) & set(rsi14.keys())
    if not common:
        return None
    eligible = sorted([d for d in common if d <= asof_date], reverse=True)
    if eligible:
        return eligible[0]
    return sorted(common, reverse=True)[0]


def _worker_loop(
    worker_name: str,
    q: "queue.Queue[str]",
    limiter: GlobalRateLimiter,
    apikey: str,
    timeout_s: int,
    interval: str,
    series_type: str,
    asof_date: dt.date,
    table: str,
    indicator_status_table: str,
    skip_terminal_status: bool,
    results: Dict[str, int],
    results_lock: threading.Lock,
) -> None:
    _ = worker_name
    session = requests.Session()
    conn = _pg_conn()
    conn.autocommit = False

    while True:
        try:
            ticker = q.get_nowait()
        except queue.Empty:
            break

        status = "server_error"
        msg = ""
        n_rows = 0
        try:
            if skip_terminal_status:
                cur = _status_of(conn, indicator_status_table, ticker)
                if cur in {"no_data", "invalid_symbol"}:
                    status = "skipped"
                    msg = f"skipped ({cur})"
                    with results_lock:
                        results[status] = results.get(status, 0) + 1
                    print(f"  {ticker}: {status} ({msg})")
                    q.task_done()
                    continue

            st20, msg20, sma20 = _fetch_indicator_series(
                session, limiter, apikey, ticker, "SMA", 20, interval, series_type, timeout_s
            )
            if st20 != "ok":
                _upsert_status(conn, indicator_status_table, ticker, st20, None, msg20)
                conn.commit()
                status, msg = st20, msg20
            else:
                st50, msg50, sma50 = _fetch_indicator_series(
                    session, limiter, apikey, ticker, "SMA", 50, interval, series_type, timeout_s
                )
                if st50 != "ok":
                    _upsert_status(conn, indicator_status_table, ticker, st50, None, msg50)
                    conn.commit()
                    status, msg = st50, msg50
                else:
                    st200, msg200, sma200 = _fetch_indicator_series(
                        session, limiter, apikey, ticker, "SMA", 200, interval, series_type, timeout_s
                    )
                    if st200 != "ok":
                        _upsert_status(conn, indicator_status_table, ticker, st200, None, msg200)
                        conn.commit()
                        status, msg = st200, msg200
                    else:
                        st_rsi, msg_rsi, rsi14 = _fetch_indicator_series(
                            session, limiter, apikey, ticker, "RSI", 14, interval, series_type, timeout_s
                        )
                        if st_rsi != "ok":
                            _upsert_status(conn, indicator_status_table, ticker, st_rsi, None, msg_rsi)
                            conn.commit()
                            status, msg = st_rsi, msg_rsi
                        else:
                            session_date = _pick_session_date(asof_date, sma20, sma50, sma200, rsi14)
                            if session_date is None:
                                status, msg = "no_data", "no_common_indicator_date"
                                _upsert_status(conn, indicator_status_table, ticker, status, None, msg)
                                conn.commit()
                            else:
                                now_ts = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
                                row = (
                                    ticker,
                                    session_date,
                                    float(sma20[session_date]),
                                    float(sma50[session_date]),
                                    float(sma200[session_date]),
                                    float(rsi14[session_date]),
                                    now_ts,
                                )
                                n_rows = _upsert_indicator_rows(conn, table, [row])
                                _upsert_status(conn, indicator_status_table, ticker, "ok", session_date, None)
                                conn.commit()
                                status, msg = "ok", ""
        except requests.exceptions.Timeout:
            status, msg = "timeout", "timeout"
            try:
                _upsert_status(conn, indicator_status_table, ticker, status, None, msg)
                conn.commit()
            except Exception:
                conn.rollback()
        except requests.exceptions.RequestException as e:
            status, msg = "network_error", str(e)[:500]
            try:
                _upsert_status(conn, indicator_status_table, ticker, status, None, msg)
                conn.commit()
            except Exception:
                conn.rollback()
        except Exception as e:
            status, msg = "server_error", str(e)[:500]
            try:
                _upsert_status(conn, indicator_status_table, ticker, status, None, msg)
                conn.commit()
            except Exception:
                conn.rollback()
        finally:
            with results_lock:
                results[status] = results.get(status, 0) + 1
            if status in {"ok", "skipped"}:
                print(f"  {ticker}: {status} ({n_rows} rows)")
            else:
                print(f"  {ticker}: {status} ({msg})")
            q.task_done()

    try:
        conn.close()
    except Exception:
        pass


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tickers-file", default=None, help="Optional tickers file (.txt/.csv/.parquet).")
    ap.add_argument(
        "--from-status-ok",
        action="store_true",
        dest="from_status_ok",
        help="Use tickers from --status-table where status='ok' (default when --tickers-file not provided).",
    )
    ap.add_argument(
        "--from-db-ohlcv-ok",
        action="store_true",
        dest="from_status_ok",
        help="Alias for --from-status-ok.",
    )
    ap.add_argument(
        "--status-table",
        default=DEFAULT_STATUS_TABLE,
        help="Status table name (public schema) used when selecting tickers by status='ok'.",
    )
    ap.add_argument(
        "--indicator-status-table",
        default=DEFAULT_TI_STATUS_TABLE,
        help="Status table name (public schema) used to store technical indicator fetch results.",
    )
    ap.add_argument("--schema", default="public")
    ap.add_argument("--table", default=DEFAULT_TABLE)
    ap.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help="Worker threads.")
    ap.add_argument("--rpm", type=int, default=DEFAULT_RPM, help="Global requests per minute.")
    ap.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="HTTP timeout seconds.")
    ap.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE, help="Batch size for progress logging.")
    ap.add_argument("--limit", type=int, default=None, help="Optional max tickers.")
    ap.add_argument(
        "--interval",
        default="daily",
        choices=["daily", "weekly", "monthly"],
        help="Indicator interval for Alpha Vantage technical indicators.",
    )
    ap.add_argument(
        "--series-type",
        default="close",
        choices=["close", "open", "high", "low"],
        help="Price field used by indicator calculation.",
    )
    ap.add_argument(
        "--asof-date",
        default=None,
        help="As-of date in YYYY-MM-DD. Defaults to today.",
    )
    ap.add_argument(
        "--yesterday",
        action="store_true",
        help="Use yesterday as as-of date.",
    )
    ap.add_argument(
        "--skip-terminal-status",
        action="store_true",
        default=True,
        help="Skip tickers currently marked no_data/invalid_symbol in indicator status table (default ON).",
    )
    ap.add_argument(
        "--no-skip-terminal-status",
        dest="skip_terminal_status",
        action="store_false",
        help="Disable skipping terminal indicator statuses.",
    )
    return ap.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    apikey = (
        os.environ.get("ALPHA_VANTAGE_API_KEY")
        or os.environ.get("ALPHAVANTAGE_API_KEY")
        or os.environ.get("AV_API_KEY")
    )
    if not apikey:
        raise SystemExit("Missing ALPHA_VANTAGE_API_KEY (or ALPHAVANTAGE_API_KEY / AV_API_KEY)")

    if args.yesterday:
        asof_date = dt.date.today() - dt.timedelta(days=1)
    elif args.asof_date:
        asof_date = dt.date.fromisoformat(str(args.asof_date))
    else:
        asof_date = dt.date.today()

    tickers: List[str] = []
    if args.tickers_file and not bool(args.from_status_ok):
        tickers = _read_tickers(Path(args.tickers_file))
    else:
        with _pg_conn() as conn:
            try:
                tickers = _select_tickers_from_status(conn, args.status_table)
            except psycopg2.errors.UndefinedTable:
                conn.rollback()
                raise SystemExit(
                    f"Status table not found: public.{args.status_table}. "
                    "Create it or pass --tickers-file / --status-table."
                )

    tickers = _dedupe_keep_order(tickers)
    if args.limit is not None:
        tickers = tickers[: int(args.limit)]
    if not tickers:
        print("No tickers selected.")
        return 0

    with _pg_conn() as conn:
        _ensure_indicator_table(conn, args.table)
        _ensure_status_table(conn, args.indicator_status_table)

    status_src = f"public.{args.status_table}" if (not args.tickers_file or bool(args.from_status_ok)) else "file"
    print(
        f"Tickers selected: {len(tickers)} | table={args.schema}.{args.table} | "
        f"indicator_status_table=public.{args.indicator_status_table} | "
        f"asof_date={asof_date} | status_src={status_src} | "
        f"workers={args.workers} | rpm={args.rpm} | interval={args.interval} | series_type={args.series_type}"
    )

    q: "queue.Queue[str]" = queue.Queue()
    for t in tickers:
        q.put(t)

    limiter = GlobalRateLimiter(args.rpm)
    results: Dict[str, int] = {}
    results_lock = threading.Lock()

    if args.batch_size and args.batch_size > 0:
        total = len(tickers)
        for b_start in range(0, total, args.batch_size):
            b_end = min(total, b_start + args.batch_size)
            b_idx = (b_start // args.batch_size) + 1
            print(f"Batch {b_idx}: {b_end - b_start} tickers")

    threads: List[threading.Thread] = []
    for i in range(max(1, int(args.workers))):
        th = threading.Thread(
            target=_worker_loop,
            args=(
                f"w{i+1}",
                q,
                limiter,
                apikey,
                int(args.timeout),
                str(args.interval),
                str(args.series_type),
                asof_date,
                str(args.table),
                str(args.indicator_status_table),
                bool(args.skip_terminal_status),
                results,
                results_lock,
            ),
            daemon=True,
        )
        threads.append(th)
        th.start()

    for th in threads:
        th.join()

    print("\nDone")
    for k in sorted(results.keys()):
        print(f"{k}: {results[k]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
