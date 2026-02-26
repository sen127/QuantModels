

#!/usr/bin/env python3
"""Pull Alpha Vantage Company Overview (OVERVIEW) snapshots and upsert into Postgres.

Defaults:
- Universe: tickers with status='ok' in public.av_company_overview_ticker_status
- One snapshot per run day (asof_date = today)
- Parallel workers with a global RPM limiter

Example:
  python3 market_data/scripts/postgres/av_company_overview_daily.py \
    --from-db-ohlcv-ok \
    --workers 4 \
    --rpm 550 \
    --batch-size 100
    # Default status table is public.av_company_overview_ticker_status; override with --status-table

Or with a ticker file:
  python3 market_data/scripts/postgres/av_company_overview_daily.py \
    --tickers-file /path/to/tickers.txt \
    --workers 4 \
    --rpm 550 \
    --batch-size 100
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import queue
import re
import sys
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import psycopg2
import psycopg2.extras
import requests

try:
    import pandas as pd  # optional (parquet/csv ticker lists)
except Exception:
    pd = None


AV_URL = "https://www.alphavantage.co/query"


# ---------------------------
# Env loading
# ---------------------------

def load_env_file(path: str) -> None:
    """Minimal .env loader (KEY=VALUE lines). Does not override existing env."""
    if not path:
        return
    if not os.path.exists(path):
        raise FileNotFoundError(f".env file not found: {path}")

    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip("\"").strip("'")
            if k and k not in os.environ:
                os.environ[k] = v


# ---------------------------
# DB
# ---------------------------

def connect() -> psycopg2.extensions.connection:
    return psycopg2.connect(
        host=os.environ["PGHOST"],
        port=int(os.environ.get("PGPORT", "5432")),
        dbname=os.environ["PGDATABASE"],
        user=os.environ["PGUSER"],
        password=os.environ["PGPASSWORD"],
    )


def get_table_columns(conn, table: str, schema: str = "public") -> List[Tuple[str, str]]:
    """Return [(column_name, data_type)] in ordinal position order."""
    sql = """
    SELECT column_name, data_type
    FROM information_schema.columns
    WHERE table_schema = %s AND table_name = %s
    ORDER BY ordinal_position;
    """
    with conn.cursor() as cur:
        cur.execute(sql, (schema, table))
        return [(r[0], r[1]) for r in cur.fetchall()]


def get_pk_columns(conn, table: str, schema: str = "public") -> List[str]:
    """Best-effort PK column discovery."""
    sql = """
    SELECT a.attname
    FROM pg_index i
    JOIN pg_class c ON c.oid = i.indrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = ANY(i.indkey)
    WHERE i.indisprimary = TRUE
      AND n.nspname = %s
      AND c.relname = %s
    ORDER BY array_position(i.indkey, a.attnum);
    """
    with conn.cursor() as cur:
        cur.execute(sql, (schema, table))
        return [r[0] for r in cur.fetchall()]


def select_tickers_from_status(conn, table: str = "av_company_overview_ticker_status") -> List[str]:
    sql = f"""
    SELECT ticker
    FROM public.{table}
    WHERE status = 'ok'
    ORDER BY ticker;
    """
    with conn.cursor() as cur:
        cur.execute(sql)
        return [r[0] for r in cur.fetchall()]


# ---------------------------
# Ensure overview status table exists
# ---------------------------

def ensure_overview_status_table(conn, table: str) -> None:
    """Create the overview status table if it does not exist."""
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


def upsert_overview_status(
    conn,
    table: str,
    ticker: str,
    status: str,
    last_success: Optional[dt.date] = None,
    last_error: Optional[str] = None,
) -> None:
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
            (ticker, status, last_success, (str(last_error)[:2000] if last_error else None)),
        )


# ---------------------------
# Ticker inputs
# ---------------------------

def _dedupe_keep_order(items: Iterable[str]) -> List[str]:
    seen = set()
    out: List[str] = []
    for x in items:
        if not x:
            continue
        if x in seen:
            continue
        seen.add(x)
        out.append(x)
    return out


def load_tickers_file(path: str) -> List[str]:
    if not path:
        return []
    if not os.path.exists(path):
        raise FileNotFoundError(f"tickers file not found: {path}")

    lower = path.lower()
    if lower.endswith(".txt"):
        with open(path, "r", encoding="utf-8") as f:
            tickers = [ln.strip() for ln in f if ln.strip() and not ln.strip().startswith("#")]
        return _dedupe_keep_order(tickers)

    if lower.endswith(".csv"):
        if pd is None:
            raise RuntimeError("pandas is required to read csv ticker files")
        df = pd.read_csv(path)
        col = None
        for c in df.columns:
            if c.lower() in ("ticker", "symbol", "tic"):
                col = c
                break
        if col is None:
            col = df.columns[0]
        tickers = df[col].astype(str).str.strip().tolist()
        return _dedupe_keep_order([t for t in tickers if t and t != "nan"])

    if lower.endswith(".parquet"):
        if pd is None:
            raise RuntimeError("pandas is required to read parquet ticker files")
        df = pd.read_parquet(path)
        col = None
        for c in df.columns:
            if c.lower() in ("ticker", "symbol", "tic"):
                col = c
                break
        if col is None:
            raise ValueError(f"No ticker-like column found in parquet: {list(df.columns)}")
        tickers = df[col].astype(str).str.strip().tolist()
        return _dedupe_keep_order([t for t in tickers if t and t != "nan"])

    raise ValueError(f"Unsupported tickers-file type: {path}")


# ---------------------------
# Rate limiting (global)
# ---------------------------

class GlobalRateLimiter:
    """Global RPM limiter shared across threads."""

    def __init__(self, rpm: int):
        self.rpm = max(1, int(rpm))
        self.min_interval = 60.0 / float(self.rpm)
        self._lock = threading.Lock()
        self._next_ts = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.time()
            if now < self._next_ts:
                time.sleep(self._next_ts - now)
            self._next_ts = max(self._next_ts, time.time()) + self.min_interval


# ---------------------------
# Alpha Vantage
# ---------------------------

def av_overview(session: requests.Session, apikey: str, symbol: str, timeout: int) -> Tuple[int, Any]:
    params = {"function": "OVERVIEW", "symbol": symbol, "apikey": apikey}
    r = session.get(AV_URL, params=params, timeout=timeout)
    status_code = r.status_code
    try:
        payload: Any = r.json()
    except Exception:
        payload = (r.text or "")[:2000]
    return status_code, payload


def classify_av_overview_error(payload: Any, status_code: int) -> Tuple[str, str]:
    if status_code == 429:
        return "rate_limited", "HTTP 429"
    if status_code >= 500:
        return "server_error", f"HTTP {status_code}"
    if status_code >= 400:
        return "server_error", f"HTTP {status_code}"

    if not isinstance(payload, dict):
        return "parse_error", "Non-JSON response"

    if "Error Message" in payload:
        return "invalid_symbol", str(payload.get("Error Message"))[:500]

    if "Note" in payload:
        note = str(payload.get("Note"))
        if "frequency" in note.lower() or "call" in note.lower() or "thank you" in note.lower():
            return "rate_limited", note[:500]
        return "server_error", note[:500]

    sym = payload.get("Symbol") or payload.get("symbol")
    if not sym:
        return "no_data", "no_data"

    return "ok", "ok"


# ---------------------------
# Upsert
# ---------------------------

def normalize_value(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, str):
        s = v.strip()
        if s == "" or s.lower() in ("none", "null", "nan"):
            return None
        if s in ("-", "N/A"):
            return None
        if s == "0000-00-00":
            return None
        return s
    return v


def build_row_for_table(
    table_cols: Sequence[Tuple[str, str]],
    js: Dict[str, Any],
    asof_date: dt.date,
    pulled_at: dt.datetime,
    requested_ticker: str,
) -> Dict[str, Any]:
    """Map API JSON into DB columns.

    Rule: 1:1 by key name, but allow case-insensitive match.
    Adds asof_date/pulled_at if those columns exist.
    """
    # Build lookup for case-insensitive keys
    js_keys = {str(k).lower(): k for k in js.keys()}

    out: Dict[str, Any] = {}
    for col, _dtype in table_cols:
        cl = col.lower()
        if cl in ("asof_date", "snapshot_date"):
            out[col] = asof_date
            continue
        if cl in ("pulled_at", "updated_at"):
            out[col] = pulled_at
            continue

        # If the DB column is `ticker`, populate it from the requested symbol.
        # (AlphaVantage uses JSON key `Symbol`, but we want a stable DB column name.)
        if cl == "ticker":
            out[col] = requested_ticker
            continue

        # direct match (case-insensitive)
        if cl in js_keys:
            out[col] = normalize_value(js.get(js_keys[cl]))
        else:
            out[col] = None

    return out


def upsert_overview(
    conn,
    table: str,
    schema: str,
    table_cols: Sequence[Tuple[str, str]],
    pk_cols: Sequence[str],
    row: Dict[str, Any],
) -> int:
    cols = [c for c, _t in table_cols]
    values = [row.get(c) for c in cols]

    # If PK was not discovered, fall back to (Symbol/asof_date) if present
    if not pk_cols:
        colset = {c.lower() for c in cols}
        sym_col = "Symbol" if "symbol" in colset and "Symbol" in cols else ("symbol" if "symbol" in colset else None)
        if sym_col and ("asof_date" in colset):
            pk_cols = [sym_col, next(c for c in cols if c.lower() == "asof_date")]
        elif sym_col:
            pk_cols = [sym_col]

    conflict = ", ".join([f'"{c}"' for c in pk_cols]) if pk_cols else None

    set_cols = [c for c in cols if (not pk_cols) or (c not in pk_cols)]
    set_expr = ", ".join([f'"{c}" = EXCLUDED."{c}"' for c in set_cols])

    if conflict:
        sql = f"""
        INSERT INTO {schema}.{table} ({", ".join([f'"{c}"' for c in cols])})
        VALUES %s
        ON CONFLICT ({conflict})
        DO UPDATE SET {set_expr};
        """
    else:
        # No conflict target: just insert (may duplicate). This should not happen in normal use.
        sql = f"""
        INSERT INTO {schema}.{table} ({", ".join([f'"{c}"' for c in cols])})
        VALUES %s;
        """

    with conn.cursor() as cur:
        psycopg2.extras.execute_values(cur, sql, [tuple(values)], page_size=1)
    return 1


# ---------------------------
# Worker
# ---------------------------

def worker_loop(
    name: str,
    q: "queue.Queue[str]",
    limiter: GlobalRateLimiter,
    apikey: str,
    timeout: int,
    db_dsn_env_loaded: bool,
    schema: str,
    table: str,
    overview_status_table: str,
    asof_date: dt.date,
    results: Dict[str, int],
    results_lock: threading.Lock,
) -> None:
    session = requests.Session()
    conn = connect()
    conn.autocommit = False

    table_cols = get_table_columns(conn, table, schema)
    pk_cols = get_pk_columns(conn, table, schema)

    while True:
        try:
            ticker = q.get_nowait()
        except queue.Empty:
            break

        status = "server_error"
        msg = ""
        n_rows = 0
        try:
            limiter.wait()
            status_code, payload = av_overview(session, apikey, ticker, timeout)
            status, msg = classify_av_overview_error(payload, status_code)

            if status == "ok":
                pulled_at = dt.datetime.now(dt.timezone.utc)
                row = build_row_for_table(
                    table_cols,
                    payload,
                    asof_date=asof_date,
                    pulled_at=pulled_at,
                    requested_ticker=ticker,
                )
                # Some tables may have Symbol column but we are calling with ticker.
                # If Symbol exists and AV returned it, keep AV value.
                n_rows = upsert_overview(conn, table, schema, table_cols, pk_cols, row)
                upsert_overview_status(
                    conn,
                    overview_status_table,
                    ticker=ticker,
                    status="ok",
                    last_success=asof_date,
                    last_error=None,
                )
                conn.commit()
            else:
                upsert_overview_status(
                    conn,
                    overview_status_table,
                    ticker=ticker,
                    status=status,
                    last_success=None,
                    last_error=msg,
                )
                conn.commit()

        except requests.exceptions.Timeout:
            status, msg = "timeout", "timeout"
            try:
                upsert_overview_status(conn, overview_status_table, ticker, status, None, msg)
                conn.commit()
            except Exception:
                conn.rollback()
        except requests.exceptions.RequestException as e:
            status, msg = "network_error", str(e)[:500]
            try:
                upsert_overview_status(conn, overview_status_table, ticker, status, None, msg)
                conn.commit()
            except Exception:
                conn.rollback()
        except Exception as e:
            status, msg = "server_error", str(e)[:500]
            try:
                upsert_overview_status(conn, overview_status_table, ticker, status, None, msg)
                conn.commit()
            except Exception:
                conn.rollback()
        finally:
            with results_lock:
                results[status] = results.get(status, 0) + 1
            if status == "ok":
                print(f"  {ticker}: ok ({n_rows} row)")
            else:
                print(f"  {ticker}: {status} ({msg})")
            q.task_done()

    try:
        conn.close()
    except Exception:
        pass


# ---------------------------
# Main
# ---------------------------

def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser()

    p.add_argument("--tickers-file", default=None, help="Optional tickers file (.txt/.csv/.parquet).")
    p.add_argument(
        "--from-db-ohlcv-ok",
        action="store_true",
        help="Use tickers from configured --status-table where status='ok' (default if --tickers-file not provided).",
    )
    p.add_argument(
        "--status-table",
        default="av_company_overview_ticker_status",
        help="Status table name (in public schema) used when selecting tickers by status='ok'.",
    )
    p.add_argument(
        "--overview-status-table",
        default="av_company_overview_ticker_status",
        help="Status table name (in public schema) used to store OVERVIEW results.",
    )

    p.add_argument("--limit", type=int, default=None, help="Limit number of tickers.")
    p.add_argument("--batch-size", type=int, default=100, help="Batch size (used for logging only).")

    p.add_argument("--workers", type=int, default=4, help="Number of worker threads.")
    p.add_argument("--rpm", type=int, default=550, help="Global requests per minute across all workers.")
    p.add_argument("--timeout", type=int, default=30, help="HTTP timeout seconds.")

    p.add_argument("--env-file", default=None, help="Path to .env (defaults to /Users/bhimmishra/code_with_bhim/QuantModels/.env if exists).")

    p.add_argument("--schema", default="public")
    p.add_argument("--table", default="av_company_overview_daily")

    p.add_argument(
        "--asof-date",
        default=None,
        help="Optional as-of date for the snapshot in YYYY-MM-DD. If omitted, uses today.",
    )
    p.add_argument(
        "--yesterday",
        action="store_true",
        help="Use yesterday as asof_date (convenient for early-morning runs).",
    )

    return p.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)

    # env
    env_path = args.env_file
    if env_path is None:
        default_env = "/Users/bhimmishra/code_with_bhim/QuantModels/.env"
        env_path = default_env if os.path.exists(default_env) else None

    if env_path:
        load_env_file(env_path)
        print(f"Loaded .env from: {env_path}")

    apikey = os.environ.get("ALPHA_VANTAGE_API_KEY") or os.environ.get("ALPHAVANTAGE_API_KEY") or os.environ.get("AV_API_KEY")
    if not apikey:
        raise SystemExit("Missing ALPHA_VANTAGE_API_KEY (or ALPHAVANTAGE_API_KEY / AV_API_KEY) in env")

    # collect tickers
    tickers: List[str] = []
    if args.tickers_file:
        tickers = load_tickers_file(args.tickers_file)
    else:
        # default behavior: from DB ok status table
        conn = connect()
        try:
            # Prefer the configured status table (default: av_company_overview_ticker_status)
            try:
                tickers = select_tickers_from_status(conn, table=args.status_table)
            except psycopg2.errors.UndefinedTable:
                conn.rollback()
                raise SystemExit(
                    f"Status table not found: public.{args.status_table}. "
                    "Create it or pass --tickers-file / --status-table."
                )
        finally:
            conn.close()

    if args.limit is not None:
        tickers = tickers[: int(args.limit)]

    tickers = [t.strip() for t in tickers if t and t.strip()]
    tickers = _dedupe_keep_order(tickers)

    if not tickers:
        print("No tickers selected.")
        return 0

    # ensure overview status table exists
    conn = connect()
    try:
        ensure_overview_status_table(conn, args.overview_status_table)
    finally:
        conn.close()

    if args.yesterday:
        asof_date = dt.date.today() - dt.timedelta(days=1)
    elif args.asof_date:
        asof_date = dt.date.fromisoformat(args.asof_date)
    else:
        asof_date = dt.date.today()

    status_src = f"public.{args.status_table}" if (not args.tickers_file) else "file"
    print(
        f"Tickers selected: {len(tickers)} | table={args.schema}.{args.table} | "
        f"overview_status_table=public.{args.overview_status_table} | "
        f"asof_date={asof_date} | status_src={status_src} | "
        f"batch_size={args.batch_size} | workers={args.workers} | rpm={args.rpm}"
    )

    # queue
    q: "queue.Queue[str]" = queue.Queue()
    for t in tickers:
        q.put(t)

    limiter = GlobalRateLimiter(args.rpm)

    results: Dict[str, int] = {}
    results_lock = threading.Lock()

    threads: List[threading.Thread] = []
    for i in range(max(1, int(args.workers))):
        th = threading.Thread(
            target=worker_loop,
            args=(
                f"w{i+1}",
                q,
                limiter,
                apikey,
                int(args.timeout),
                True,
                args.schema,
                args.table,
                args.overview_status_table,
                asof_date,
                results,
                results_lock,
            ),
            daemon=True,
        )
        threads.append(th)
        th.start()

    # progress logging by batches (rough)
    total = len(tickers)
    if args.batch_size and args.batch_size > 0:
        # Print batch headers based on index ranges
        for b_start in range(0, total, args.batch_size):
            b_end = min(total, b_start + args.batch_size)
            b_idx = (b_start // args.batch_size) + 1
            print(f"Batch {b_idx}: {b_end - b_start} tickers")

    for th in threads:
        th.join()

    print("\nDone")
    for k in sorted(results.keys()):
        print(f"{k}: {results[k]}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
