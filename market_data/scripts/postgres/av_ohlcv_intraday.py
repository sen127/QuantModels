#!/usr/bin/env python3
"""
Alpha Vantage intraday OHLCV -> Postgres (av_ohlcv_intraday)

Reads tickers from your DAILY status table (only tickers with status='ok'),
pulls TIME_SERIES_INTRADAY for each ticker, and upserts into:

  public.av_ohlcv_intraday(
    ticker, interval, bar_ts, open, high, low, close, volume, last_refreshed, pulled_at
  )

Example (backfill by month, last 3 months):
  python3 market_data/scripts/migration/postgres/av_ohlcv_intraday.py \
    --mode backfill \
    --interval 15min \
    --months-back 3 \
    --outputsize full \
    --workers 6 \
    --rpm 450
"""

import os
import sys
import time
import math
import json
import argparse
import datetime as dt
from dataclasses import dataclass
from typing import List, Dict, Any, Optional, Tuple
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
import psycopg2
from psycopg2.extras import execute_values


try:
    from dotenv import load_dotenv
except Exception:
    load_dotenv = None


try:
    import pandas as pd
except Exception:
    pd = None


# ----------------------------
# Rate limiter (global across workers)
# ----------------------------
class TokenBucket:
    """
    Simple token bucket: allow `rpm` requests per minute globally across threads.
    """
    def __init__(self, rpm: int):
        self.capacity = max(1, int(rpm))
        self.tokens = float(self.capacity)
        self.fill_rate = float(self.capacity) / 60.0  # tokens per second
        self.last = time.monotonic()
        import threading
        self.lock = threading.Lock()

    def take(self, n: float = 1.0):
        while True:
            with self.lock:
                now = time.monotonic()
                elapsed = now - self.last
                self.last = now
                self.tokens = min(float(self.capacity), self.tokens + elapsed * self.fill_rate)
                if self.tokens >= n:
                    self.tokens -= n
                    return
                need = (n - self.tokens) / self.fill_rate if self.fill_rate > 0 else 0.5
            time.sleep(max(0.01, need))


# ----------------------------
# Postgres helpers
# ----------------------------
def pg_connect():
    return psycopg2.connect(
        host=os.environ["PGHOST"],
        port=int(os.environ.get("PGPORT", "5432")),
        dbname=os.environ["PGDATABASE"],
        user=os.environ["PGUSER"],
        password=os.environ["PGPASSWORD"],
    )


def select_tickers_from_daily_ok(limit: Optional[int]) -> List[str]:
    q = """
      SELECT ticker
      FROM public.av_ohlcv_ticker_status
      WHERE status = 'ok'
      ORDER BY ticker
    """
    if limit:
        q += " LIMIT %s"

    with pg_connect() as conn:
        with conn.cursor() as cur:
            if limit:
                cur.execute(q, (limit,))
            else:
                cur.execute(q)
            rows = cur.fetchall()
    return [r[0] for r in rows if r and r[0]]


# ----------------------------
# Ticker source helpers
# ----------------------------
def parse_inline_tickers(s: str) -> List[str]:
    """Parse comma-separated tickers from CLI."""
    if not s:
        return []
    return [t.strip() for t in s.split(",") if t.strip()]


def load_tickers_from_file(path: str) -> List[str]:
    """Load tickers from .txt/.csv/.parquet.

    - .txt: one ticker per line (ignores empty lines and lines starting with '#')
    - .csv: tries column ticker/tic/symbol (case-insensitive). If none found, uses first column.
    - .parquet: requires pandas; same column rules as csv
    """
    if not path:
        return []
    if not os.path.exists(path):
        raise FileNotFoundError(path)

    ext = os.path.splitext(path)[1].lower()

    if ext in (".txt", ".list"):
        out: List[str] = []
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                out.append(line)
        return out

    if ext == ".csv":
        if pd is not None:
            df = pd.read_csv(path, dtype=str)
            cols = {c.lower(): c for c in df.columns}
            pick = cols.get("ticker") or cols.get("tic") or cols.get("symbol") or df.columns[0]
            return [x for x in (str(v).strip() for v in df[pick].tolist()) if x]

        import csv
        with open(path, "r", encoding="utf-8", errors="ignore", newline="") as f:
            reader = csv.reader(f)
            rows = list(reader)
        if not rows:
            return []

        header_l = [h.strip().lower() for h in rows[0]]
        idx = 0
        for cand in ("ticker", "tic", "symbol"):
            if cand in header_l:
                idx = header_l.index(cand)
                break

        start = 1 if any(h in ("ticker", "tic", "symbol") for h in header_l) else 0
        out: List[str] = []
        for r in rows[start:]:
            if idx < len(r):
                t = str(r[idx]).strip()
                if t:
                    out.append(t)
        return out

    if ext in (".parquet", ".pq"):
        if pd is None:
            raise RuntimeError("pandas is required to read parquet tickers files")
        df = pd.read_parquet(path)
        cols = {c.lower(): c for c in df.columns}
        pick = cols.get("ticker") or cols.get("tic") or cols.get("symbol") or df.columns[0]
        return [x for x in (str(v).strip() for v in df[pick].tolist()) if x]

    # fallback: treat as .txt
    out: List[str] = []
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            out.append(line)
    return out


def upsert_intraday_rows(rows: List[Tuple]):
    """
    rows tuples:
      (ticker, interval, bar_ts, open, high, low, close, volume, last_refreshed, pulled_at)
    """
    if not rows:
        return 0

    sql = """
      INSERT INTO public.av_ohlcv_intraday (
        ticker, interval, bar_ts, open, high, low, close, volume, last_refreshed, pulled_at
      )
      VALUES %s
      ON CONFLICT (ticker, interval, bar_ts)
      DO UPDATE SET
        open = EXCLUDED.open,
        high = EXCLUDED.high,
        low  = EXCLUDED.low,
        close = EXCLUDED.close,
        volume = EXCLUDED.volume,
        last_refreshed = EXCLUDED.last_refreshed,
        pulled_at = EXCLUDED.pulled_at
    """

    with pg_connect() as conn:
        with conn.cursor() as cur:
            execute_values(cur, sql, rows, page_size=5000)
        conn.commit()
    return len(rows)


# ----------------------------
# Alpha Vantage fetch + parse
# ----------------------------
AV_URL = "https://www.alphavantage.co/query"


@dataclass
class FetchResult:
    ticker: str
    status: str          # ok | no_data | invalid_symbol | rate_limited | timeout | network_error | server_error | parse_error
    n_rows: int = 0
    msg: str = ""


def classify_av_error(payload: Dict[str, Any]) -> Tuple[str, str]:
    """
    AlphaVantage common failure patterns:
      - {"Error Message": "..."} -> invalid_symbol
      - {"Note": "..."} -> rate_limited
      - {"Information": "..."} or other -> server_error
      - missing Time Series -> no_data or parse_error
    """
    if "Error Message" in payload:
        return "invalid_symbol", payload.get("Error Message", "")
    if "Note" in payload:
        return "rate_limited", payload.get("Note", "")
    if "Information" in payload:
        return "server_error", payload.get("Information", "")
    if "Meta Data" not in payload:
        return "no_data", "No Meta Data in response"
    return "parse_error", "Unknown response shape"


def parse_float(x: Any) -> Optional[float]:
    if x is None:
        return None
    try:
        s = str(x).strip()
        if s == "" or s.lower() in ("nan", "none", "null"):
            return None
        return float(s)
    except Exception:
        return None


def parse_int(x: Any) -> Optional[int]:
    if x is None:
        return None
    try:
        s = str(x).strip()
        if s == "" or s.lower() in ("nan", "none", "null"):
            return None
        # sometimes AV volume is "0" but safe
        return int(float(s))
    except Exception:
        return None


def fetch_intraday(
    bucket: TokenBucket,
    session: requests.Session,
    ticker: str,
    interval: str,
    adjusted: bool,
    extended_hours: bool,
    outputsize: str,
    month: Optional[str],
    timeout_s: int,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """
    Returns (json_payload, err_string)
    """
    params = {
        "function": "TIME_SERIES_INTRADAY",
        "symbol": ticker,
        "interval": interval,
        "adjusted": "true" if adjusted else "false",
        "extended_hours": "true" if extended_hours else "false",
        "outputsize": outputsize,
        "apikey": os.environ["ALPHA_VANTAGE_API_KEY"],
    }
    if month:
        params["month"] = month  # YYYY-MM

    bucket.take(1.0)
    try:
        r = session.get(AV_URL, params=params, timeout=timeout_s)
        if r.status_code >= 500:
            return None, f"HTTP {r.status_code}"
        payload = r.json()
        return payload, None
    except requests.Timeout:
        return None, "timeout"
    except requests.RequestException as e:
        return None, f"network_error: {e}"
    except json.JSONDecodeError:
        return None, "json_decode_error"


def extract_rows_from_payload(
    ticker: str,
    interval: str,
    payload: Dict[str, Any],
) -> Tuple[List[Tuple], Optional[dt.datetime], str]:
    """
    Returns (rows, last_refreshed_dt, series_key_used)
    """
    meta = payload.get("Meta Data", {}) or {}
    last_refreshed_raw = meta.get("3. Last Refreshed") or meta.get("3. Last Refreshed", "")
    last_refreshed_dt = None
    if last_refreshed_raw:
        # examples:
        # "2026-02-18 19:55:00" or sometimes just date
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                last_refreshed_dt = dt.datetime.strptime(last_refreshed_raw, fmt)
                break
            except Exception:
                pass

    # series key is "Time Series (5min)" etc
    # build expected key
    series_key = f"Time Series ({interval})"
    series = payload.get(series_key)
    if series is None:
        # try to find any key that starts with "Time Series"
        for k, v in payload.items():
            if isinstance(k, str) and k.startswith("Time Series"):
                series_key = k
                series = v
                break

    if not isinstance(series, dict):
        return [], last_refreshed_dt, series_key

    pulled_at = dt.datetime.utcnow()
    rows: List[Tuple] = []
    for ts_str, bar in series.items():
        # ts_str: "2026-02-18 19:55:00"
        try:
            bar_ts = dt.datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
        except Exception:
            # ignore weird keys
            continue

        if not isinstance(bar, dict):
            continue

        o = parse_float(bar.get("1. open"))
        h = parse_float(bar.get("2. high"))
        l = parse_float(bar.get("3. low"))
        c = parse_float(bar.get("4. close"))
        v = parse_int(bar.get("5. volume"))

        rows.append((ticker, interval, bar_ts, o, h, l, c, v, last_refreshed_dt, pulled_at))

    return rows, last_refreshed_dt, series_key


def months_list(months_back: int) -> List[str]:
    """
    Returns list of YYYY-MM for [this month ... this-months_back]
    """
    if months_back <= 0:
        return []
    today = dt.date.today()
    y, m = today.year, today.month
    out = []
    for i in range(months_back):
        mm = m - i
        yy = y
        while mm <= 0:
            mm += 12
            yy -= 1
        out.append(f"{yy:04d}-{mm:02d}")
    return out


def process_one_ticker_latest(
    bucket: TokenBucket,
    ticker: str,
    interval: str,
    adjusted: bool,
    extended_hours: bool,
    outputsize: str,
    timeout_s: int,
) -> FetchResult:
    with requests.Session() as session:
        payload, err = fetch_intraday(
            bucket=bucket,
            session=session,
            ticker=ticker,
            interval=interval,
            adjusted=adjusted,
            extended_hours=extended_hours,
            outputsize=outputsize,
            month=None,
            timeout_s=timeout_s,
        )
        if err:
            if err == "timeout":
                return FetchResult(ticker, "timeout", 0, err)
            if err.startswith("network_error"):
                return FetchResult(ticker, "network_error", 0, err)
            if err.startswith("HTTP"):
                return FetchResult(ticker, "server_error", 0, err)
            return FetchResult(ticker, "server_error", 0, err)

        # classify structured errors
        if "Meta Data" not in payload or not any(k.startswith("Time Series") for k in payload.keys()):
            st, msg = classify_av_error(payload)
            # Sometimes AV returns empty-ish object for non-optionable tickers etc
            if st == "parse_error":
                st = "no_data"
            return FetchResult(ticker, st, 0, msg)

        rows, _, _ = extract_rows_from_payload(ticker, interval, payload)
        if not rows:
            return FetchResult(ticker, "no_data", 0, "No bars parsed")
        n = upsert_intraday_rows(rows)
        return FetchResult(ticker, "ok", n, "")


def process_one_ticker_backfill(
    bucket: TokenBucket,
    ticker: str,
    interval: str,
    adjusted: bool,
    extended_hours: bool,
    outputsize: str,
    months_back: int,
    timeout_s: int,
) -> FetchResult:
    month_list = months_list(months_back)
    total_upserted = 0
    with requests.Session() as session:
        for month in month_list:
            payload, err = fetch_intraday(
                bucket=bucket,
                session=session,
                ticker=ticker,
                interval=interval,
                adjusted=adjusted,
                extended_hours=extended_hours,
                outputsize=outputsize,
                month=month,
                timeout_s=timeout_s,
            )
            if err:
                if err == "timeout":
                    return FetchResult(ticker, "timeout", total_upserted, f"{month}: timeout")
                if err.startswith("network_error"):
                    return FetchResult(ticker, "network_error", total_upserted, f"{month}: {err}")
                if err.startswith("HTTP"):
                    return FetchResult(ticker, "server_error", total_upserted, f"{month}: {err}")
                return FetchResult(ticker, "server_error", total_upserted, f"{month}: {err}")

            if "Meta Data" not in payload or not any(k.startswith("Time Series") for k in payload.keys()):
                st, msg = classify_av_error(payload)
                if st == "rate_limited":
                    return FetchResult(ticker, "rate_limited", total_upserted, msg)
                if st == "invalid_symbol":
                    return FetchResult(ticker, "invalid_symbol", total_upserted, msg)
                # If month has no data, continue
                if st in ("no_data", "parse_error"):
                    continue
                return FetchResult(ticker, st, total_upserted, msg)

            rows, _, _ = extract_rows_from_payload(ticker, interval, payload)
            if rows:
                total_upserted += upsert_intraday_rows(rows)

    if total_upserted == 0:
        return FetchResult(ticker, "no_data", 0, "No months produced bars")
    return FetchResult(ticker, "ok", total_upserted, "")


# ----------------------------
# Main
# ----------------------------
def load_env(env_path: Optional[str]) -> Optional[str]:
    if not load_dotenv:
        return None
    if env_path and os.path.exists(env_path):
        load_dotenv(env_path, override=False)
        return env_path
    # default: project root .env
    # try walking up from cwd to find QuantModels/.env
    here = os.path.abspath(os.getcwd())
    for _ in range(6):
        cand = os.path.join(here, ".env")
        if os.path.exists(cand):
            load_dotenv(cand, override=False)
            return cand
        here = os.path.dirname(here)
    return None


def require_env():
    missing = []
    for k in ("ALPHA_VANTAGE_API_KEY", "PGHOST", "PGDATABASE", "PGUSER", "PGPASSWORD"):
        if not os.environ.get(k):
            missing.append(k)
    if missing:
        raise SystemExit("Missing env vars: " + ", ".join(missing))


def chunked(lst: List[str], n: int) -> List[List[str]]:
    if n <= 0:
        return [lst]
    out = []
    for i in range(0, len(lst), n):
        out.append(lst[i:i+n])
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["latest", "backfill"], required=True)
    ap.add_argument("--interval", default="15min", choices=["1min", "5min", "15min", "30min", "60min"])
    ap.add_argument("--adjusted", default="true", choices=["true", "false"])
    ap.add_argument("--extended-hours", default="false", choices=["true", "false"])
    ap.add_argument("--outputsize", default="full", choices=["compact", "full"])
    ap.add_argument("--months-back", type=int, default=1, help="Used only in --mode backfill (month-based pulls)")
    ap.add_argument("--rpm", type=int, default=450)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--batch-size", type=int, default=200, help="How many tickers per printed batch (not an AV bulk endpoint).")
    ap.add_argument("--limit", type=int, default=0, help="Limit number of tickers (0 = no limit)")
    ap.add_argument("--tickers-file", default="", help="Path to tickers (.txt/.csv/.parquet). Overrides DB selection.")
    ap.add_argument("--tickers", default="", help="Comma-separated tickers. Overrides DB selection.")
    ap.add_argument("--timeout", type=int, default=30)
    ap.add_argument("--env-file", default="/Users/bhimmishra/code_with_bhim/QuantModels/.env")
    args = ap.parse_args()

    env_loaded = load_env(args.env_file)
    if env_loaded:
        print(f"Loaded .env from: {env_loaded}")

    require_env()

    adjusted = args.adjusted.lower() == "true"
    extended_hours = args.extended_hours.lower() == "true"

    # Priority: inline list > file > DB(ok)
    if args.tickers:
        tickers = parse_inline_tickers(args.tickers)
        source = "--tickers"
    elif args.tickers_file:
        tickers = load_tickers_from_file(args.tickers_file)
        source = f"--tickers-file:{args.tickers_file}"
    else:
        tickers = select_tickers_from_daily_ok(args.limit if args.limit > 0 else None)
        source = "db(av_ohlcv_ticker_status ok)"

    # de-dupe while preserving order
    seen = set()
    tickers = [t for t in tickers if t and not (t in seen or seen.add(t))]

    # apply limit when using file/inline
    if args.limit and args.limit > 0 and (args.tickers or args.tickers_file):
        tickers = tickers[: args.limit]

    print(
        f"Tickers selected: {len(tickers)} | source={source} | mode={args.mode} | interval={args.interval} | "
        f"workers={args.workers} | rpm={args.rpm} | outputsize={args.outputsize} | months_back={args.months_back if args.mode=='backfill' else None}"
    )

    bucket = TokenBucket(args.rpm)

    ok = 0
    no_data = 0
    invalid_symbol = 0
    rate_limited = 0
    timeout_n = 0
    network_error = 0
    server_error = 0
    parse_error = 0
    total_rows = 0

    batches = chunked(tickers, args.batch_size if args.batch_size > 0 else len(tickers))
    for bi, bt in enumerate(batches, start=1):
        print(f"Batch {bi}: {len(bt)} tickers")

        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
            futures = []
            for t in bt:
                if args.mode == "latest":
                    futures.append(
                        ex.submit(
                            process_one_ticker_latest,
                            bucket, t, args.interval, adjusted, extended_hours, args.outputsize, args.timeout
                        )
                    )
                else:
                    futures.append(
                        ex.submit(
                            process_one_ticker_backfill,
                            bucket, t, args.interval, adjusted, extended_hours, args.outputsize, args.months_back, args.timeout
                        )
                    )

            for f in as_completed(futures):
                res: FetchResult = f.result()
                total_rows += res.n_rows
                if res.status == "ok":
                    ok += 1
                    print(f"  {res.ticker}: ok ({res.n_rows} rows)")
                elif res.status == "no_data":
                    no_data += 1
                    print(f"  {res.ticker}: no_data ({res.msg})")
                elif res.status == "invalid_symbol":
                    invalid_symbol += 1
                    print(f"  {res.ticker}: invalid_symbol ({res.msg})")
                elif res.status == "rate_limited":
                    rate_limited += 1
                    print(f"  {res.ticker}: rate_limited ({res.msg})")
                elif res.status == "timeout":
                    timeout_n += 1
                    print(f"  {res.ticker}: timeout ({res.msg})")
                elif res.status == "network_error":
                    network_error += 1
                    print(f"  {res.ticker}: network_error ({res.msg})")
                elif res.status == "server_error":
                    server_error += 1
                    print(f"  {res.ticker}: server_error ({res.msg})")
                else:
                    parse_error += 1
                    print(f"  {res.ticker}: parse_error ({res.msg})")

        # If we start hitting rate limit, back off a bit
        if rate_limited > 0:
            time.sleep(5)

    print("\nDone")
    print(f"Total rows upserted: {total_rows}")
    print(f"ok: {ok}")
    print(f"no_data: {no_data}")
    print(f"invalid_symbol: {invalid_symbol}")
    print(f"rate_limited: {rate_limited}")
    print(f"timeout: {timeout_n}")
    print(f"network_error: {network_error}")
    print(f"server_error: {server_error}")
    print(f"parse_error: {parse_error}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
