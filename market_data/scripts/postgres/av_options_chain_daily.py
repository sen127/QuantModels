# Run (example):
# python3 /Users/bhimmishra/code_with_bhim/QuantModels/market_data/scripts/migration/postgres/av_options_chain_daily.py \
#   --from-db-ohlcv-ok \
#   --mode latest \
#   --batch-size 100 \
#   --workers 6 \
#   --rpm 450

# Backfill (example, 5 years):
# python3 /Users/bhimmishra/code_with_bhim/QuantModels/market_data/scripts/migration/postgres/av_options_chain_daily.py \
#   --from-db-ohlcv-ok \
#   --mode backfill \
#   --years-back 5 \
#   --batch-size 100 \
#   --workers 6 \
#   --rpm 450

#!/usr/bin/env python3
import os
import sys
import time
import json
import math
import argparse
import threading
from datetime import date, datetime, timedelta
from typing import List, Tuple, Optional
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
import psycopg2
from psycopg2.extras import execute_values

try:
    import pandas as pd
except Exception:
    pd = None


AV_URL = "https://www.alphavantage.co/query"
DEFAULT_RPM = int(os.getenv("AV_RPM", "450"))
DEFAULT_WORKERS = int(os.getenv("AV_WORKERS", "4"))
DEFAULT_TIMEOUT = int(os.getenv("AV_TIMEOUT_SECONDS", "30"))
DEFAULT_BATCH_SIZE = int(os.getenv("AV_BATCH_SIZE", "100"))


STATUS_ALLOWED = {
    "ok",
    "no_data",
    "invalid_symbol",
    "rate_limited",
    "timeout",
    "network_error",
    "server_error",
    "skipped",
}


# Lightweight .env loader (no python-dotenv dependency)
def _load_dotenv_if_present():
    """
    Lightweight .env loader (no python-dotenv dependency).
    Looks in the current working directory and then walks up from this file.
    Does not overwrite already-exported environment variables.
    """
    candidate_paths = []

    # 1) .env in current working directory
    candidate_paths.append(os.path.join(os.getcwd(), ".env"))

    # 2) Walk up from this script location to find project .env
    here = os.path.abspath(__file__)
    cur = os.path.dirname(here)
    for _ in range(8):
        candidate_paths.append(os.path.join(cur, ".env"))
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent

    seen = set()
    for p in candidate_paths:
        if p in seen:
            continue
        seen.add(p)
        if not os.path.exists(p):
            continue
        try:
            with open(p, "r", encoding="utf-8") as f:
                for raw in f:
                    line = raw.strip()
                    if not line or line.startswith("#"):
                        continue
                    if "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    k = k.strip()
                    v = v.strip()
                    # strip optional quotes
                    if (v.startswith("\"") and v.endswith("\"")) or (v.startswith("'") and v.endswith("'")):
                        v = v[1:-1]
                    if k and (k not in os.environ):
                        os.environ[k] = v
            return p
        except Exception:
            continue
    return None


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


def _pg_conn():
    return psycopg2.connect(
        host=os.getenv("PGHOST", "localhost"),
        port=int(os.getenv("PGPORT", "5432")),
        dbname=os.getenv("PGDATABASE", "market_data"),
        user=os.getenv("PGUSER", "bmishra"),
        password=os.getenv("PGPASSWORD", ""),
    )


def _chunked(items, n):
    for i in range(0, len(items), n):
        yield items[i:i+n]


def _parse_date(s: str) -> Optional[date]:
    if not s:
        return None
    try:
        return datetime.strptime(s[:10], "%Y-%m-%d").date()
    except Exception:
        return None


def _to_float(x):
    if x is None or x == "":
        return None
    try:
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return None
        return v
    except Exception:
        return None


def _to_int(x):
    if x is None or x == "":
        return None
    try:
        return int(float(x))
    except Exception:
        return None


def _load_tickers_from_file(path: str) -> List[str]:
    path = path.strip()
    ext = os.path.splitext(path.lower())[1]

    if ext == ".txt":
        out = []
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                t = line.strip().upper()
                if t:
                    out.append(t)
        return sorted(set(out))

    if pd is None:
        raise RuntimeError("pandas is required for CSV/Parquet ticker files")

    if ext == ".parquet":
        df = pd.read_parquet(path)
    else:
        df = pd.read_csv(path)

    # flexible column detection
    cols = {c.lower(): c for c in df.columns}
    candidate_cols = [
        "ticker", "tic", "symbol", "query"
    ]
    use_col = None
    for c in candidate_cols:
        if c in cols:
            use_col = cols[c]
            break
    if use_col is None:
        raise ValueError(f"No ticker-like column found in {path}. Columns: {list(df.columns)}")

    vals = (
        df[use_col]
        .astype(str)
        .str.strip()
        .str.upper()
        .replace({"": None, "NAN": None, "NONE": None})
        .dropna()
        .tolist()
    )
    return sorted(set(vals))


def _load_tickers_from_db_ohlcv_ok(limit: Optional[int] = None) -> List[str]:
    q = """
        SELECT ticker
        FROM av_ohlcv_ticker_status
        WHERE status = 'ok'
        ORDER BY ticker
    """
    if limit:
        q += " LIMIT %s"
    with _pg_conn() as conn, conn.cursor() as cur:
        if limit:
            cur.execute(q, (limit,))
        else:
            cur.execute(q)
        return [r[0] for r in cur.fetchall()]


def _status_of(conn, ticker: str) -> Optional[str]:
    with conn.cursor() as cur:
        cur.execute("SELECT status FROM av_options_ticker_status WHERE ticker = %s", (ticker,))
        row = cur.fetchone()
    return row[0] if row else None


def _max_options_asof(conn, ticker: str) -> Optional[date]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT MAX(asof_date) FROM av_options_chain_daily WHERE ticker = %s",
            (ticker,),
        )
        row = cur.fetchone()
    return row[0] if row else None


def _upsert_status(conn, ticker: str, status: str, last_success: Optional[date], last_error: Optional[str]):
    if status not in STATUS_ALLOWED:
        status = "server_error"
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO av_options_ticker_status (ticker, status, last_success, last_attempt, last_error, updated_at)
            VALUES (%s, %s, %s, CURRENT_TIMESTAMP, %s, CURRENT_TIMESTAMP)
            ON CONFLICT (ticker) DO UPDATE SET
              status = EXCLUDED.status,
              last_success = COALESCE(EXCLUDED.last_success, av_options_ticker_status.last_success),
              last_attempt = CURRENT_TIMESTAMP,
              last_error = EXCLUDED.last_error,
              updated_at = CURRENT_TIMESTAMP
            """,
            (ticker, status, last_success, last_error),
        )


def _fetch_options_json(symbol: str, apikey: str, timeout_s: int, limiter: RateLimiter, req_date: Optional[date]):
    params = {
        "function": "HISTORICAL_OPTIONS",
        "symbol": symbol,
        "apikey": apikey,
    }
    if req_date is not None:
        params["date"] = req_date.isoformat()

    limiter.wait()

    try:
        r = requests.get(AV_URL, params=params, timeout=timeout_s)
    except requests.Timeout:
        return "timeout", None
    except requests.RequestException as e:
        return "network_error", str(e)

    # AV can return 200 with error body
    if r.status_code == 429:
        return "rate_limited", None
    if r.status_code >= 500:
        return "server_error", f"http_{r.status_code}"
    if r.status_code >= 400:
        return "server_error", f"http_{r.status_code}"

    try:
        payload = r.json()
    except Exception:
        return "server_error", "invalid_json"

    # AV error shapes
    if isinstance(payload, dict):
        note = payload.get("Note")
        err = payload.get("Error Message")
        info = payload.get("Information")
        msg = payload.get("message")

        if note:
            low = str(note).lower()
            if "frequency" in low or "call" in low or "rate" in low:
                return "rate_limited", note
            return "server_error", note

        if err:
            if "invalid api call" in str(err).lower():
                return "invalid_symbol", err
            return "server_error", err

        if info and "api call frequency" in str(info).lower():
            return "rate_limited", info

        # historical options success shape
        if payload.get("endpoint") == "Historical Options":
            if str(payload.get("message", "")).lower() == "success":
                return "ok", payload
            # sometimes message can be informative
            return "server_error", json.dumps(payload)[:500]

    return "server_error", "unexpected_payload"


def _normalize_options_rows(ticker: str, payload: dict, min_asof_date: Optional[date] = None):
    rows = []
    data = payload.get("data") or []
    if not isinstance(data, list) or len(data) == 0:
        return rows

    for d in data:
        asof = _parse_date(str(d.get("date", "")))
        if asof is None:
            continue
        if min_asof_date and asof < min_asof_date:
            continue

        contract_id = (d.get("contractID") or "").strip()
        if not contract_id:
            continue

        expiration = _parse_date(str(d.get("expiration", "")))
        option_type = (d.get("type") or "").strip().lower() or None

        rows.append((
            ticker,
            asof,
            contract_id,
            expiration,
            _to_float(d.get("strike")),
            option_type,
            _to_float(d.get("last")),
            _to_float(d.get("mark")),
            _to_float(d.get("bid")),
            _to_int(d.get("bid_size")),
            _to_float(d.get("ask")),
            _to_int(d.get("ask_size")),
            _to_int(d.get("volume")),
            _to_int(d.get("open_interest")),
            _to_float(d.get("implied_volatility")),
            _to_float(d.get("delta")),
            _to_float(d.get("gamma")),
            _to_float(d.get("theta")),
            _to_float(d.get("vega")),
            _to_float(d.get("rho")),
        ))
    return rows


def _upsert_options_rows(conn, rows) -> int:
    if not rows:
        return 0
    with conn.cursor() as cur:
        execute_values(
            cur,
            """
            INSERT INTO av_options_chain_daily (
              ticker, asof_date, contract_id, expiration, strike, option_type,
              last_price, mark_price, bid_price, bid_size, ask_price, ask_size,
              volume, open_interest, implied_volatility, delta, gamma, theta, vega, rho
            ) VALUES %s
            ON CONFLICT (ticker, asof_date, contract_id) DO UPDATE SET
              expiration = EXCLUDED.expiration,
              strike = EXCLUDED.strike,
              option_type = EXCLUDED.option_type,
              last_price = EXCLUDED.last_price,
              mark_price = EXCLUDED.mark_price,
              bid_price = EXCLUDED.bid_price,
              bid_size = EXCLUDED.bid_size,
              ask_price = EXCLUDED.ask_price,
              ask_size = EXCLUDED.ask_size,
              volume = EXCLUDED.volume,
              open_interest = EXCLUDED.open_interest,
              implied_volatility = EXCLUDED.implied_volatility,
              delta = EXCLUDED.delta,
              gamma = EXCLUDED.gamma,
              theta = EXCLUDED.theta,
              vega = EXCLUDED.vega,
              rho = EXCLUDED.rho,
              pulled_at = CURRENT_TIMESTAMP
            """,
            rows,
            page_size=500,
        )
    return len(rows)


def _dates_to_pull_for_ticker(conn, ticker: str, mode: str, years_back: Optional[int], overlap_days: int) -> List[Optional[date]]:
    """
    Returns list of dates to request.
    - latest mode: [None]  (AV returns previous session)
    - backfill mode: date list from start..today, but in practice heavy. We can also resume from max(asof_date).
    """
    today = date.today()

    if mode == "latest":
        return [None]

    # backfill
    min_dt = None
    if years_back and years_back > 0:
        min_dt = today - timedelta(days=365 * years_back)

    existing_max = _max_options_asof(conn, ticker)
    if existing_max:
        # resume from a small overlap
        start_dt = existing_max - timedelta(days=overlap_days)
        if min_dt:
            start_dt = max(start_dt, min_dt)
    else:
        start_dt = min_dt if min_dt else today - timedelta(days=365 * 5)

    if start_dt > today:
        return []

    # Daily requests are heavy. We request calendar dates and let AV return no_data on non-trading days.
    out = []
    d = start_dt
    while d <= today:
        out.append(d)
        d += timedelta(days=1)
    return out


def _process_ticker(conn, ticker: str, apikey: str, timeout_s: int, mode: str, years_back: Optional[int],
                    overlap_days: int, limiter: RateLimiter) -> Tuple[str, str, int, str]:
    ticker = ticker.strip().upper()
    if not ticker:
        return ticker, "invalid_symbol", 0, "empty_ticker"

    date_requests = _dates_to_pull_for_ticker(conn, ticker, mode, years_back, overlap_days)
    if mode == "backfill" and len(date_requests) == 0:
        return ticker, "skipped", 0, "already_fresh"

    total_rows = 0
    saw_ok = False
    last_success_date = None
    last_err = None

    # latest mode = one request; backfill = many requests
    reqs = date_requests if mode == "backfill" else [None]

    for req_date in reqs:
        status, payload_or_msg = _fetch_options_json(
            symbol=ticker,
            apikey=apikey,
            timeout_s=timeout_s,
            limiter=limiter,
            req_date=req_date,
        )

        if status != "ok":
            # For backfill, non-trading days may come back as no data. Do not fail ticker for that.
            msg = str(payload_or_msg) if payload_or_msg is not None else ""
            low = msg.lower()

            # classify no-data-ish responses
            if "no data" in low or "no options" in low or "empty" in low:
                if mode == "latest":
                    _upsert_status(conn, ticker, "no_data", None, "no_data")
                    conn.commit()
                    return ticker, "no_data", total_rows, "no_data"
                # backfill non-trading/no-chain day is normal, continue
                continue

            if mode == "backfill":
                # for backfill, tolerate intermittent errors but track final if nothing succeeded
                last_err = f"{status}: {msg}"[:1000]
                if status == "rate_limited":
                    # brief extra backoff, limiter already handles pacing
                    time.sleep(2.0)
                continue

            # latest mode hard return
            _upsert_status(conn, ticker, status, None, msg[:1000] if msg else None)
            conn.commit()
            return ticker, status, total_rows, msg[:500] if msg else status

        payload = payload_or_msg
        rows = _normalize_options_rows(ticker, payload)
        if not rows:
            # no chain for that date
            if mode == "latest":
                _upsert_status(conn, ticker, "no_data", None, "empty_chain")
                conn.commit()
                return ticker, "no_data", total_rows, "empty_chain"
            continue

        n = _upsert_options_rows(conn, rows)
        conn.commit()
        total_rows += n
        saw_ok = True

        # derive asof from rows
        max_asof = max(r[1] for r in rows if r[1] is not None)
        if last_success_date is None or (max_asof and max_asof > last_success_date):
            last_success_date = max_asof

    if saw_ok:
        _upsert_status(conn, ticker, "ok", last_success_date, None)
        conn.commit()
        return ticker, "ok", total_rows, ""
    else:
        final_status = "no_data" if (last_err is None) else (
            "rate_limited" if str(last_err).startswith("rate_limited") else
            "invalid_symbol" if str(last_err).startswith("invalid_symbol") else
            "server_error"
        )
        _upsert_status(conn, ticker, final_status, None, last_err[:1000] if last_err else "no_data")
        conn.commit()
        return ticker, final_status, total_rows, last_err or "no_data"


def main():
    ap = argparse.ArgumentParser(description="Alpha Vantage historical options puller -> PostgreSQL")
    ap.add_argument("--tickers-file", type=str, default=None, help="txt/csv/parquet ticker list")
    ap.add_argument("--from-db-ohlcv-ok", action="store_true", help="Use OHLCV successful tickers from DB")
    ap.add_argument("--mode", choices=["latest", "backfill"], default="latest")
    ap.add_argument("--years-back", type=int, default=None, help="Backfill years (e.g. 5)")
    ap.add_argument("--overlap-days", type=int, default=3, help="Overlap days for resume/backfill")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    ap.add_argument("--rpm", type=int, default=DEFAULT_RPM)
    ap.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    ap.add_argument("--timeout-seconds", type=int, default=DEFAULT_TIMEOUT)
    args = ap.parse_args()

    dotenv_used = _load_dotenv_if_present()
    apikey = os.getenv("ALPHA_VANTAGE_API_KEY") or os.getenv("AV_API_KEY")
    if not apikey:
        extra = f" | checked .env: {dotenv_used}" if dotenv_used else " | no .env file auto-detected"
        print("Missing ALPHA_VANTAGE_API_KEY (or AV_API_KEY) in env" + extra, file=sys.stderr)
        return 1

    if args.from_db_ohlcv_ok:
        tickers = _load_tickers_from_db_ohlcv_ok(limit=args.limit)
    elif args.tickers_file:
        tickers = _load_tickers_from_file(args.tickers_file)
        if args.limit:
            tickers = tickers[:args.limit]
    else:
        print("Provide --tickers-file OR --from-db-ohlcv-ok", file=sys.stderr)
        return 1

    tickers = [t for t in tickers if t]
    if not tickers:
        print("No tickers selected")
        return 0

    limiter = RateLimiter(args.rpm)
    stats = {}
    total_rows = 0

    print(
        f"Tickers selected: {len(tickers)} | mode={args.mode} | "
        f"batch_size={args.batch_size} | workers={args.workers} | rpm={args.rpm} | "
        f"years_back={args.years_back}"
    )
    if dotenv_used:
        print(f"Loaded .env from: {dotenv_used}")

    def _run_one(tkr: str):
        c = _pg_conn()
        try:
            return _process_ticker(
                conn=c,
                ticker=tkr,
                apikey=apikey,
                timeout_s=args.timeout_seconds,
                mode=args.mode,
                years_back=args.years_back,
                overlap_days=args.overlap_days,
                limiter=limiter,
            )
        finally:
            c.close()

    for bi, batch in enumerate(_chunked(tickers, max(1, args.batch_size)), start=1):
        print(f"Batch {bi}: {len(batch)} tickers")

        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
            futs = {ex.submit(_run_one, t): t for t in batch}
            for fut in as_completed(futs):
                t = futs[fut]
                try:
                    ticker, status, n_rows, msg = fut.result()
                    total_rows += n_rows
                    stats[status] = stats.get(status, 0) + 1
                    if status in ("ok", "skipped"):
                        print(f"  {ticker}: {status} ({n_rows} rows)")
                    else:
                        print(f"  {ticker}: {status} ({msg})")
                except Exception as e:
                    stats["server_error"] = stats.get("server_error", 0) + 1
                    print(f"  {t}: server_error (unexpected: {e})")
                    try:
                        c2 = _pg_conn()
                        _upsert_status(c2, str(t).strip().upper(), "server_error", None, f"unexpected: {e}")
                        c2.commit()
                        c2.close()
                    except Exception:
                        pass

    print("\nDone")
    print(f"Total rows upserted: {total_rows}")
    for k in sorted(stats):
        print(f"{k}: {stats[k]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
