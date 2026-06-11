from __future__ import annotations
import argparse
import os
import sys
import time
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import List, Optional, Tuple
from datetime import datetime, timedelta, timezone

import pandas as pd
from pandas.tseries.offsets import BDay
import requests
import psycopg2
from psycopg2.extras import execute_values

# Add root to path
ROOT_DIR = Path(__file__).resolve().parents[3]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from utilities.env_loader import load_env

load_env()

DEFAULT_TICKERS_FILE = ROOT_DIR / 'market_data' / 'processed' / 'tickers' / 'ticker_universe.txt'
DEFAULT_STATUS_TABLE = 'av_ohlcv_ticker_status'
DEFAULT_BATCH_SIZE = 100
DEFAULT_FRESHNESS_DAYS = int(os.getenv('AV_FRESHNESS_DAYS', '3'))
DEFAULT_TIMEOUT = int(os.getenv('AV_TIMEOUT_SECONDS', '30'))
DEFAULT_RPM = int(os.getenv('AV_RPM', os.getenv('RATE_LIMIT_ALPHAVANTAGE_RPM', '55')))

AV_URL = 'https://www.alphavantage.co/query'

DEFAULT_WORKERS = 4

class RateLimiter:
    def __init__(self, rpm: int):
        self.interval = 60.0 / max(int(rpm), 1)
        self._lock = threading.Lock()
        self._next_ts = 0.0

    def wait(self):
        with self._lock:
            now = time.monotonic()
            if now < self._next_ts:
                time.sleep(self._next_ts - now)
                now = time.monotonic()
            self._next_ts = max(self._next_ts, now) + self.interval


def _read_tickers(path: Path) -> List[str]:
    if not path.exists():
        raise FileNotFoundError(f"Tickers file not found: {path}")

    if path.suffix.lower() == '.parquet':
        df = pd.read_parquet(path)
        for col in ('ticker', 'tic', 'symbol'):
            if col in df.columns:
                return (
                    df[col]
                    .dropna()
                    .astype(str)
                    .str.strip()
                    .str.upper()
                    .drop_duplicates()
                    .tolist()
                )
        raise ValueError("Parquet must contain ticker/tic/symbol column")

    if path.suffix.lower() == '.csv':
        df = pd.read_csv(path)
        for col in ('ticker', 'tic', 'symbol'):
            if col in df.columns:
                return (
                    df[col]
                    .dropna()
                    .astype(str)
                    .str.strip()
                    .str.upper()
                    .drop_duplicates()
                    .tolist()
                )
        if len(df.columns) >= 1:
            return (
                df.iloc[:, 0]
                .dropna()
                .astype(str)
                .str.strip()
                .str.upper()
                .drop_duplicates()
                .tolist()
            )
        return []

    out = []
    for line in path.read_text().splitlines():
        s = line.strip()
        if s and not s.startswith('#'):
            out.append(s.upper())
    return list(dict.fromkeys(out))


def _ticker_for_api(t: str) -> str:
    return t.strip().upper().replace('/', '-').replace('.', '-')


def _pg_conn():
    return psycopg2.connect(
        host=os.getenv('PGHOST', 'localhost'),
        port=int(os.getenv('PGPORT', '5432')),
        dbname=os.getenv('PGDATABASE', 'market_data'),
        user=os.getenv('PGUSER'),
        password=os.getenv('PGPASSWORD'),
    )


def _ensure_tables(conn) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS av_ohlcv_daily (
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
        return [r[0] for r in cur.fetchall()]


def _max_date(conn, ticker: str):
    with conn.cursor() as cur:
        cur.execute("SELECT MAX(session_date) FROM av_ohlcv_daily WHERE ticker = %s", (ticker,))
        return cur.fetchone()[0]


def _status_of(conn, table: str, ticker: str):
    with conn.cursor() as cur:
        cur.execute(f"SELECT status FROM public.{table} WHERE ticker = %s", (ticker,))
        row = cur.fetchone()
        return row[0] if row else None


def _upsert_status(conn, table: str, ticker: str, status: str, last_success=None, last_error=None):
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


def _upsert_ohlcv_rows(conn, rows):
    if not rows:
        return 0
    with conn.cursor() as cur:
        execute_values(
            cur,
            """
            INSERT INTO av_ohlcv_daily (
              ticker, session_date, open, high, low, close, adj_close,
              volume, dividend_amount, split_coefficient, last_refreshed, output_size, time_zone, pulled_at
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
              pulled_at = EXCLUDED.pulled_at
            """,
            rows,
            page_size=1000,
        )
    return len(rows)


def _classify_av_error(payload: dict, status_code: int) -> Tuple[str, str]:
    if status_code == 429:
        return 'rate_limited', 'HTTP 429'
    if status_code >= 500:
        return 'server_error', f'HTTP {status_code}'
    if not isinstance(payload, dict):
        return 'parse_error', 'Non-JSON response'
    if 'Error Message' in payload:
        return 'invalid_symbol', str(payload.get('Error Message'))
    if 'Note' in payload:
        note = str(payload.get('Note'))
        if 'frequency' in note.lower() or 'call' in note.lower():
            return 'rate_limited', note
        return 'server_error', note
    if 'Information' in payload:
        info = str(payload.get('Information'))
        info_l = info.lower()
        if 'premium' in info_l:
            return 'premium_endpoint', info
        if 'rate limit' in info_l or 'spreading out' in info_l or '1 request per second' in info_l:
            return 'rate_limited', info
        return 'server_error', info
    if 'Time Series (Daily)' not in payload:
        return 'no_data', 'Missing Time Series (Daily)'
    ts = payload.get('Time Series (Daily)') or {}
    if not ts:
        return 'no_data', 'Empty Time Series (Daily)'
    return 'server_error', 'Unknown API payload shape'


def _fetch_av_daily_json(symbol: str, apikey: str, outputsize: str, timeout_s: int, limiter: RateLimiter | None = None):
    def _request_once(cur_outputsize: str):
        params = {
            'function': 'TIME_SERIES_DAILY',
            'symbol': symbol,
            'outputsize': cur_outputsize,
            'apikey': apikey,
            'datatype': 'json',
        }
        if limiter is not None:
            limiter.wait()
        r = requests.get(AV_URL, params=params, timeout=timeout_s)
        try:
            payload = r.json()
        except Exception:
            payload = None
        return r.status_code, payload

    status_code, payload = _request_once(outputsize)
    info = str((payload or {}).get('Information', '')) if isinstance(payload, dict) else ''
    info_l = info.lower()
    if (
        str(outputsize).lower() == 'full'
        and 'outputsize=full' in info_l
        and 'premium' in info_l
    ):
        return _request_once('compact')
    return status_code, payload


def _parse_rows_from_payload(ticker: str, payload: dict):
    meta = payload.get('Meta Data', {}) if isinstance(payload, dict) else {}
    ts = payload.get('Time Series (Daily)', {}) if isinstance(payload, dict) else {}

    last_refreshed = pd.to_datetime(meta.get('3. Last Refreshed'), errors='coerce')
    last_refreshed_date = None if pd.isna(last_refreshed) else last_refreshed.date()
    output_size = meta.get('4. Output Size')
    time_zone = meta.get('5. Time Zone')

    def _num(v):
        x = pd.to_numeric(v, errors='coerce')
        if pd.isna(x):
            return None
        return float(x)

    rows = []
    for ds, vals in ts.items():
        try:
            d = pd.to_datetime(ds, errors='coerce')
            if pd.isna(d):
                continue
            session_date = d.date()

            open_ = _num(vals.get('1. open'))
            high_ = _num(vals.get('2. high'))
            low_ = _num(vals.get('3. low'))
            close_ = _num(vals.get('4. close'))
            has_adjusted = '5. adjusted close' in vals
            adj_close_ = _num(vals.get('5. adjusted close')) if has_adjusted else close_

            volume_key = '6. volume' if has_adjusted else '5. volume'
            vol_raw = pd.to_numeric(vals.get(volume_key), errors='coerce')
            volume = None if pd.isna(vol_raw) else int(vol_raw)

            dividend_amount = _num(vals.get('7. dividend amount')) if has_adjusted else 0.0
            split_coefficient = _num(vals.get('8. split coefficient')) if has_adjusted else 1.0

            if open_ is None or close_ is None:
                continue

            row = (
                ticker,
                session_date,
                open_,
                high_,
                low_,
                close_,
                adj_close_,
                volume,
                dividend_amount,
                split_coefficient,
                last_refreshed_date,
                output_size,
                time_zone,
                datetime.now(timezone.utc).replace(tzinfo=None),
            )
            rows.append(row)
        except Exception:
            continue

    rows.sort(key=lambda x: x[1])
    return rows, last_refreshed_date


def _last_completed_market_day(target_end: Optional[str] = None):
    if target_end:
        return datetime.strptime(target_end, '%Y-%m-%d').date()
    today = datetime.now(timezone.utc).date()
    return (pd.Timestamp(today) - BDay(1)).date()


def _existing_dates(conn, ticker: str, start_date, end_date) -> set:
    if start_date is None or end_date is None:
        return set()
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT session_date
            FROM av_ohlcv_daily
            WHERE ticker = %s AND session_date BETWEEN %s AND %s
            """,
            (ticker, start_date, end_date),
        )
        return {r[0] for r in cur.fetchall()}


def _process_ticker(conn, ticker: str, apikey: str, timeout_s: int, freshness_days: int, mode: str, min_session_date=None, repair_bdays: int = 2, target_end_date=None, strict_missing_only: bool = False, status_table: str = DEFAULT_STATUS_TABLE, limiter: RateLimiter | None = None) -> Tuple[str, str, int, str]:
    ticker = ticker.strip().upper()
    if not ticker:
        return '', 'invalid_symbol', 0, 'blank ticker'

    current_status = _status_of(conn, status_table, ticker)
    if mode == 'backfill' and current_status == 'ok' and _max_date(conn, ticker):
        return ticker, 'skipped', 0, 'already_loaded'
    if mode == 'daily' and current_status in {'invalid_symbol'}:
        return ticker, 'skipped', 0, f'skipped ({current_status})'

    target_end = _last_completed_market_day(target_end_date)
    max_date = _max_date(conn, ticker)
    if mode == 'daily' and max_date and max_date >= target_end:
        return ticker, 'skipped', 0, 'fresh'

    outputsize = 'full' if mode == 'backfill' else 'compact'
    symbol = _ticker_for_api(ticker)

    try:
        status_code, payload = _fetch_av_daily_json(symbol, apikey, outputsize, timeout_s, limiter=limiter)
    except requests.Timeout as e:
        _upsert_status(conn, status_table, ticker, 'timeout', None, str(e))
        conn.commit()
        return ticker, 'timeout', 0, str(e)
    except requests.ConnectionError as e:
        _upsert_status(conn, status_table, ticker, 'network_error', None, str(e))
        conn.commit()
        return ticker, 'network_error', 0, str(e)
    except Exception as e:
        _upsert_status(conn, status_table, ticker, 'server_error', None, str(e))
        conn.commit()
        return ticker, 'server_error', 0, str(e)

    if not isinstance(payload, dict) or 'Time Series (Daily)' not in payload or not payload.get('Time Series (Daily)'):
        st, msg = _classify_av_error(payload if isinstance(payload, dict) else {}, status_code)
        _upsert_status(conn, status_table, ticker, st, None, msg)
        conn.commit()
        return ticker, st, 0, msg

    rows, last_success = _parse_rows_from_payload(ticker, payload)

    repair_start = None
    if max_date:
        repair_start = (pd.Timestamp(max_date) - BDay(max(repair_bdays, 0))).date()
    if min_session_date is not None:
        rows = [r for r in rows if r[1] is not None and r[1] >= min_session_date]
    if repair_start is not None:
        rows = [r for r in rows if r[1] is not None and r[1] >= repair_start]
    if rows:
        rows = [r for r in rows if r[1] is not None and r[1] <= target_end]

    if strict_missing_only and rows:
        start_d = rows[0][1]
        end_d = rows[-1][1]
        existing = _existing_dates(conn, ticker, start_d, end_d)
        rows = [r for r in rows if r[1] not in existing]
    if not rows:
        _upsert_status(conn, status_table, ticker, 'no_data', None, 'Parsed 0 valid rows')
        conn.commit()
        return ticker, 'no_data', 0, 'Parsed 0 valid rows'

    n = _upsert_ohlcv_rows(conn, rows)
    last_success = rows[-1][1] if rows else None
    _upsert_status(conn, status_table, ticker, 'ok', last_success, None)
    conn.commit()
    return ticker, 'ok', n, ''


def _chunked(items: List[str], size: int):
    for i in range(0, len(items), size):
        yield items[i:i+size]


def main() -> int:
    ap = argparse.ArgumentParser(description='Ingest Alpha Vantage daily adjusted OHLCV into Postgres')
    ap.add_argument('--tickers-file', default=None, help='Optional tickers file (.txt/.csv/.parquet).')
    ap.add_argument('--from-status-ok', action='store_true', help='Use tickers from --status-table where status=ok (default when --tickers-file not provided).')
    ap.add_argument('--status-table', default=DEFAULT_STATUS_TABLE, help='Status table (public schema) for selecting ok tickers and writing status.')
    ap.add_argument('--mode', choices=['backfill', 'daily'], default='daily')
    ap.add_argument('--batch-size', type=int, default=DEFAULT_BATCH_SIZE, help='Ticker processing chunk size (100 recommended)')
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--freshness-days', type=int, default=DEFAULT_FRESHNESS_DAYS)
    ap.add_argument('--repair-bdays', type=int, default=2, help='Business-day repair window for late corrections')
    ap.add_argument('--target-end-date', default=None, help='Override target end date YYYY-MM-DD (default: last completed market day)')
    ap.add_argument('--strict-missing-only', action='store_true', help='Only insert rows missing in DB (no refresh overwrite)')
    ap.add_argument('--timeout-seconds', type=int, default=DEFAULT_TIMEOUT)
    ap.add_argument('--rpm', type=int, default=DEFAULT_RPM, help='Alpha Vantage calls/minute')
    ap.add_argument('--sleep', type=float, default=0.0, help='Override per-call sleep seconds')
    ap.add_argument('--years-back', type=int, default=0, help='Keep only last N years of history on insert (0 = no date filter)')
    ap.add_argument('--workers', type=int, default=DEFAULT_WORKERS, help='Parallel worker threads (safe range 3-5)')
    args = ap.parse_args()

    apikey = os.getenv('ALPHAVANTAGE_API_KEY') or os.getenv('ALPHA_VANTAGE_API_KEY') or os.getenv('AV_API_KEY')
    if not apikey:
        raise SystemExit('Missing Alpha Vantage API key in env (ALPHAVANTAGE_API_KEY / ALPHA_VANTAGE_API_KEY / AV_API_KEY)')

    # select tickers
    if args.tickers_file and not args.from_status_ok:
        tickers = _read_tickers(Path(args.tickers_file))
    else:
        conn = _pg_conn()
        try:
            try:
                tickers = _select_tickers_from_status(conn, args.status_table)
            except psycopg2.errors.UndefinedTable:
                conn.rollback()
                raise SystemExit(
                    f"Status table not found: public.{args.status_table}. "
                    "Create it or pass --tickers-file / --status-table."
                )
        finally:
            conn.close()

    if args.limit > 0:
        tickers = tickers[:args.limit]

    if not tickers:
        print('No tickers found.')
        return 0

    # call_sleep = args.sleep if args.sleep > 0 else (60.0 / max(args.rpm, 1))
    min_session_date = None
    if args.years_back and args.years_back > 0:
        min_session_date = (datetime.now(timezone.utc).date() - timedelta(days=365 * args.years_back))

    limiter = RateLimiter(args.rpm)

    conn = _pg_conn()
    try:
        _ensure_tables(conn)
        _ensure_status_table(conn, args.status_table)
        yb = args.years_back if args.years_back and args.years_back > 0 else 'all'
        print(f'Tickers selected: {len(tickers)} | mode={args.mode} | batch_size={args.batch_size} | workers={args.workers} | rpm={args.rpm} | years_back={yb}')

        total_rows = 0
        stats = {
            'ok': 0,
            'skipped': 0,
            'no_data': 0,
            'invalid_symbol': 0,
            'premium_endpoint': 0,
            'rate_limited': 0,
            'timeout': 0,
            'network_error': 0,
            'server_error': 0,
            'parse_error': 0,
        }

        for bi, batch in enumerate(_chunked(tickers, max(1, args.batch_size)), start=1):
            print(f'Batch {bi}: {len(batch)} tickers')
            def _run_one(ticker_symbol: str):
                c = _pg_conn()
                try:
                    return _process_ticker(
                        conn=c,
                        ticker=ticker_symbol,
                        apikey=apikey,
                        timeout_s=args.timeout_seconds,
                        freshness_days=args.freshness_days,
                        mode=args.mode,
                        min_session_date=min_session_date,
                        repair_bdays=args.repair_bdays,
                        target_end_date=args.target_end_date,
                        strict_missing_only=args.strict_missing_only,
                        status_table=args.status_table,
                        limiter=limiter,
                    )
                finally:
                    c.close()

            with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
                futures = {ex.submit(_run_one, t): t for t in batch}
                for fut in as_completed(futures):
                    t = futures[fut]
                    try:
                        ticker, status, n_rows, msg = fut.result()
                        total_rows += n_rows
                        stats[status] = stats.get(status, 0) + 1
                        if status in ('ok', 'skipped'):
                            print(f'  {ticker}: {status} ({n_rows} rows)')
                        else:
                            print(f'  {ticker}: {status} ({msg})')
                    except Exception as e:
                        stats['server_error'] = stats.get('server_error', 0) + 1
                        print(f'  {t}: server_error (unexpected: {e})')
                        try:
                            c2 = _pg_conn()
                            _upsert_status(c2, args.status_table, str(t).strip().upper(), 'server_error', None, f'unexpected: {e}')
                            c2.commit()
                            c2.close()
                        except Exception:
                            pass

        print('\nDone')
        print(f'Total rows upserted: {total_rows}')
        for k, v in stats.items():
            if v:
                print(f'{k}: {v}')
        return 0
    finally:
        conn.close()


if __name__ == '__main__':
    sys.exit(main())
