

#!/usr/bin/env python3
"""03_pull_fundamentals.py

Pull Fundamentals for a universe of tickers with:
- Daily fundamentals (fast)
- Financial statements + overview (slow-ish but small payload)

Design goals:
- Incremental refresh (avoid re-downloading full history)
- Robust error classification (no_data vs rate_limited vs auth vs other)
- Safe resume map (do not re-hit tickers that are already OK unless forced)
- Optional auto-exclude for terminal no-data tickers (both daily+statements missing)

Outputs:
- data/raw/fundamentals/tiingo/daily/{TICKER}.json.gz
- data/raw/fundamentals/tiingo/statements/{TICKER}.json.gz
- data/cache/03_last_completed.json
- logs/error/03_pull_fundamentals_failed.txt
- data/outputs/fundamentals_metrics.csv

Notes:
- Tiingo beta is NOT available from these endpoints. Compute beta from prices later.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import gzip
import json
import os
import sys
import random
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta, date
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
try:
    from utilities.env_loader import load_env
except Exception:
    load_env = None
try:
    from utilities.rate_limiter import limiter_from_env
except Exception:
    limiter_from_env = None
try:
    from utilities.tiingo import fetch_fundamentals_daily, fetch_fundamentals_statements
except Exception:
    fetch_fundamentals_daily = None
    fetch_fundamentals_statements = None
try:
    from utilities.provider_workers import default_workers_for_provider, normalize_provider_workers
except Exception:
    default_workers_for_provider = None
    normalize_provider_workers = None

if load_env is not None:
    load_env()


def _tiingo_rate_limit() -> None:
    pass # utility handles it

import pandas as pd
import requests
import yaml

# ------------------------------
# Paths / constants
# ------------------------------
ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "config" / "config.yaml"
CACHE_PATH = ROOT / "data" / "cache" / "03_last_completed.json"
ERROR_LOG = ROOT / "logs" / "error" / "03_pull_fundamentals_failed.txt"
METRICS_OUT_1 = ROOT / "data" / "outputs" / "fundamentals_metrics.csv"
METRICS_OUT_2 = ROOT / "data" / "processed" / "universe" / "fundamentals_metrics.csv"

OUT_DAILY_DIR = ROOT.parent / "market_data" / "raw" / "fundamentals" / "tiingo" / "daily"
OUT_STMT_DIR = ROOT.parent / "market_data" / "raw" / "fundamentals" / "tiingo" / "statements"

MANUAL_EXCLUDE_FUND_PATH = ROOT / "config" / "manual_exclude_fundamentals.txt"

USER_AGENT = "WoodPeckerQuant/3.0"

DEFAULT_HISTORY_DAYS = 3650  # 10y default for fundamentals history
DEFAULT_REFRESH_DAYS = 30
DEFAULT_THREADS = 3
DEFAULT_MAX_RETRIES = 4
DEFAULT_BACKOFF_CAP_SECONDS = 120

# Statuses
STATUS_OK = "ok"
STATUS_UP_TO_DATE = "up_to_date"
STATUS_NO_DATA = "no_data"
STATUS_RATE_LIMIT = "rate_limited_429_exhausted"
STATUS_AUTH_ERROR = "auth_error"
STATUS_HTTP_ERROR = "http_error"
STATUS_PARSE_ERROR = "parse_error"
STATUS_ERROR = "error"


# ------------------------------
# Helpers
# ------------------------------

def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_date(d: date) -> str:
    return d.isoformat()


def load_config() -> dict:
    if not CONFIG_PATH.exists():
        raise FileNotFoundError(f"Missing config: {CONFIG_PATH}")
    return yaml.safe_load(CONFIG_PATH.read_text())


def get_tiingo_token(cfg: dict) -> str:
    token = str(cfg.get("api_keys", {}).get("tiingo", "")).strip()
    if not token:
        # allow env override
        from utilities.tiingo import get_token
        token = get_token()
    if not token:
        raise RuntimeError("API token missing: config.yaml or environment")
    return token


def normalize_api_ticker(ticker: str) -> str:
    """Normalize class-share dots to Tiingo-friendly dashes.

    You already used this pattern in 02_pull_daily_bars.py.
    """
    t = (ticker or "").strip().upper()
    class_map = {
        "BRK.B": "BRK-B",
        "BRK.A": "BRK-A",
        "BF.B": "BF-B",
        "BF.A": "BF-A",
    }
    return class_map.get(t, t)


def load_manual_exclude() -> set:
    if not MANUAL_EXCLUDE_FUND_PATH.exists():
        return set()
    s = set()
    for line in MANUAL_EXCLUDE_FUND_PATH.read_text(errors="ignore").splitlines():
        x = line.strip()
        if not x or x.startswith("#"):
            continue
        s.add(x.upper())
    return s


def append_manual_exclude(ticker: str, exclude_set: set, lock: threading.Lock) -> None:
    t = (ticker or "").strip().upper()
    if not t:
        return
    with lock:
        if t in exclude_set:
            return
        MANUAL_EXCLUDE_FUND_PATH.parent.mkdir(parents=True, exist_ok=True)
        if not MANUAL_EXCLUDE_FUND_PATH.exists():
            MANUAL_EXCLUDE_FUND_PATH.write_text("# Auto-updated: tickers with terminal no-data for fundamentals\n")
        with open(MANUAL_EXCLUDE_FUND_PATH, "a", encoding="utf-8") as f:
            f.write(f"{t}\n")
        exclude_set.add(t)


def load_resume_map() -> dict:
    if not CACHE_PATH.exists():
        return {}
    try:
        return json.loads(CACHE_PATH.read_text())
    except Exception:
        return {}


def save_resume_map(state: dict) -> None:
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    CACHE_PATH.write_text(json.dumps(state, separators=(",", ":"), sort_keys=True))


def log_error(msg: str) -> None:
    ERROR_LOG.parent.mkdir(parents=True, exist_ok=True)
    ts = utc_now().isoformat()
    with open(ERROR_LOG, "a", encoding="utf-8") as f:
        f.write(f"[{ts}] {msg}\n")


def safe_gz_json_write(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8") as f:
        json.dump(obj, f, separators=(",", ":"))
    tmp.replace(path)


def _sleep_backoff(attempt: int, cap: int = DEFAULT_BACKOFF_CAP_SECONDS) -> None:
    # exponential backoff + jitter
    base = min(cap, 2 ** attempt)
    jitter = random.uniform(0, 0.25 * base)
    time.sleep(base + jitter)


@dataclass
class HttpResult:
    status: str
    http_code: int
    data: Optional[Any]
    saw_429: bool = False
    err: Optional[str] = None


def http_get_json(url: str, params: dict, headers: dict, max_retries: int) -> HttpResult:
    """GET JSON with Tiingo-like semantics.

    - 429: backoff retry; if exhausted -> STATUS_RATE_LIMIT
    - 401/403: STATUS_AUTH_ERROR
    - 400/404: treated as terminal no_data
    - other 5xx / network: retry; if exhausted -> STATUS_HTTP_ERROR
    """
    saw_429 = False
    last_err: Optional[str] = None

    for attempt in range(max_retries):
        try:
            _tiingo_rate_limit()
            r = requests.get(url, params=params, headers=headers, timeout=60)

            if r.status_code == 429:
                saw_429 = True
                _sleep_backoff(attempt)
                continue

            if r.status_code in (401, 403):
                return HttpResult(status=STATUS_AUTH_ERROR, http_code=r.status_code, data=None, saw_429=saw_429, err=r.text[:200])

            if r.status_code in (400, 404):
                return HttpResult(status=STATUS_NO_DATA, http_code=r.status_code, data=None, saw_429=saw_429)

            r.raise_for_status()

            try:
                data = r.json()
            except Exception as e:
                return HttpResult(status=STATUS_PARSE_ERROR, http_code=r.status_code, data=None, saw_429=saw_429, err=str(e))

            return HttpResult(status=STATUS_OK, http_code=r.status_code, data=data, saw_429=saw_429)

        except requests.exceptions.HTTPError as e:
            last_err = f"HTTPError: {e}"
            if attempt == max_retries - 1:
                break
            _sleep_backoff(attempt)
        except Exception as e:
            last_err = f"Exception: {e}"
            if attempt == max_retries - 1:
                break
            _sleep_backoff(attempt)

    if saw_429:
        return HttpResult(status=STATUS_RATE_LIMIT, http_code=429, data=None, saw_429=True, err="hourly request allocation")
    return HttpResult(status=STATUS_HTTP_ERROR, http_code=0, data=None, saw_429=False, err=last_err)


# ------------------------------
# Universe loading
# ------------------------------

def load_universe(path: Optional[str]) -> List[str]:
    """Load tickers from:
    - parquet with a 'ticker' column
    - csv with a 'ticker' column
    - txt with one ticker per line

    If path is None: defaults to data/processed/universe/universe_final.parquet if present,
    else errors.
    """
    if path is None:
        default = ROOT / "data" / "processed" / "universe" / "universe_final.parquet"
        if not default.exists():
            raise FileNotFoundError("No universe provided and default universe_final.parquet not found")
        path = str(default)

    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Universe not found: {p}")

    if p.suffix.lower() == ".parquet":
        df = pd.read_parquet(p)
        if "ticker" not in df.columns:
            raise ValueError(f"Universe parquet missing 'ticker' column: {p}")
        tickers = df["ticker"].astype(str).str.upper().unique().tolist()
        return [t for t in tickers if t and t != "NAN"]

    if p.suffix.lower() == ".csv":
        df = pd.read_csv(p)
        if "ticker" not in df.columns:
            raise ValueError(f"Universe csv missing 'ticker' column: {p}")
        tickers = df["ticker"].astype(str).str.upper().unique().tolist()
        return [t for t in tickers if t and t != "NAN"]

    # txt fallback
    lines = p.read_text(errors="ignore").splitlines()
    tickers = []
    for ln in lines:
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        tickers.append(s.upper())
    return sorted(set(tickers))


# ------------------------------
# Core per-ticker logic
# ------------------------------


def extract_last_daily_date(daily_rows: Any) -> Optional[str]:
    """Return max(date) from daily payload as YYYY-MM-DD, if possible."""
    if not isinstance(daily_rows, list) or not daily_rows:
        return None
    try:
        # Tiingo daily fundamentals 'date' is like 2025-01-02T00:00:00.000Z
        mx = None
        for r in daily_rows:
            d = r.get("date")
            if not d:
                continue
            # keep lexicographic max on ISO works
            if mx is None or str(d) > str(mx):
                mx = d
        if mx is None:
            return None
        return str(mx)[:10]
    except Exception:
        return None


def extract_last_stmt_date(stmt_rows: Any) -> Optional[str]:
    """Return latest statement 'date' field if present."""
    if not isinstance(stmt_rows, list) or not stmt_rows:
        return None
    try:
        mx = None
        for r in stmt_rows:
            d = r.get("date")
            if not d:
                continue
            if mx is None or str(d) > str(mx):
                mx = d
        return str(mx)[:10] if mx else None
    except Exception:
        return None


def compute_stmt_code_coverage(stmt_rows: Any) -> Dict[str, int]:
    """Count distinct dataCodes per section for quick sanity metrics."""
    out = {"balanceSheet": 0, "incomeStatement": 0, "cashFlow": 0, "overview": 0}
    if not isinstance(stmt_rows, list):
        return out
    codes = {k: set() for k in out}
    for row in stmt_rows:
        sd = row.get("statementData", {}) or {}
        for sec in codes:
            items = sd.get(sec, []) or []
            for it in items:
                dc = it.get("dataCode")
                if dc:
                    codes[sec].add(str(dc))
    for sec in out:
        out[sec] = len(codes[sec])
    return out


def fetch_daily_fundamentals(
    ticker: str,
    token: str,
    start_date: str,
    end_date: str,
    max_retries: int,
) -> HttpResult:
    if fetch_fundamentals_daily is None:
        raise RuntimeError("utilities.tiingo helper missing")
    
    try:
        data = fetch_fundamentals_daily(
            ticker,
            start_date=start_date,
            end_date=end_date,
            token=token
        )
        return HttpResult(status=STATUS_OK, http_code=200, data=data)
    except RuntimeError as e:
        if "auth_error" in str(e):
            return HttpResult(status=STATUS_AUTH_ERROR, http_code=401, data=None, err=str(e))
        if "rate_limited" in str(e):
            return HttpResult(status=STATUS_RATE_LIMIT, http_code=429, data=None, saw_429=True, err=str(e))
        return HttpResult(status=STATUS_ERROR, http_code=500, data=None, err=str(e))
    except Exception as e:
        return HttpResult(status=STATUS_ERROR, http_code=500, data=None, err=str(e))


def fetch_statements(
    ticker: str,
    token: str,
    max_retries: int,
) -> HttpResult:
    if fetch_fundamentals_statements is None:
        raise RuntimeError("utilities.tiingo helper missing")
    
    try:
        data = fetch_fundamentals_statements(
            ticker,
            token=token
        )
        return HttpResult(status=STATUS_OK, http_code=200, data=data)
    except RuntimeError as e:
        if "auth_error" in str(e):
            return HttpResult(status=STATUS_AUTH_ERROR, http_code=401, data=None, err=str(e))
        if "rate_limited" in str(e):
            return HttpResult(status=STATUS_RATE_LIMIT, http_code=429, data=None, saw_429=True, err=str(e))
        return HttpResult(status=STATUS_ERROR, http_code=500, data=None, err=str(e))
    except Exception as e:
        return HttpResult(status=STATUS_ERROR, http_code=500, data=None, err=str(e))


def should_skip_section(
    resume_state: dict,
    ticker: str,
    section: str,
    refresh_days: int,
    force: bool,
) -> bool:
    """Skip if last run for that section is recent enough and status is OK."""
    if force:
        return False
    key = f"{ticker}::{section}"
    rec = resume_state.get(key)
    if not isinstance(rec, dict):
        return False
    if rec.get("status") not in {STATUS_OK, STATUS_UP_TO_DATE}:
        return False
    last_ts = rec.get("fetched_at")
    if not last_ts:
        return False
    try:
        dt = datetime.fromisoformat(last_ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    except Exception:
        return False
    return dt >= (utc_now() - timedelta(days=refresh_days))


def process_ticker(
    ticker: str,
    token: str,
    history_days: int,
    refresh_days: int,
    max_retries: int,
    only: str,
    resume_state: dict,
    resume_lock: threading.Lock,
    exclude_set: set,
    exclude_lock: threading.Lock,
    force: bool,
    auto_exclude_terminal: bool,
) -> Tuple[str, Dict[str, Any]]:
    """Fetch fundamentals for one ticker and persist to disk.

    Returns a metrics dict for CSV aggregation.
    """
    t = (ticker or "").strip().upper()
    api_t = normalize_api_ticker(t)

    # If already terminal-excluded, do not hit
    if t in exclude_set and not force:
        return t, {
            "ticker": t,
            "api_ticker": api_t,
            "status": "skipped_manual_exclude",
        }

    end = utc_now().date()

    # Daily fundamentals range selection:
    # - default: last history_days
    # - incremental: if we previously fetched daily, only re-fetch refresh window + small overlap
    daily_start = end - timedelta(days=history_days)
    daily_end = end

    # If we have last_daily_date, start from max(last_daily - refresh_days, end-history_days)
    last_daily = None
    daily_key = f"{t}::daily"
    if not force:
        rec = resume_state.get(daily_key)
        if isinstance(rec, dict):
            last_daily = rec.get("last_date")
    if last_daily:
        try:
            ld = date.fromisoformat(str(last_daily)[:10])
            daily_start = max(daily_start, ld - timedelta(days=refresh_days))
        except Exception:
            pass

    # Statements refresh is based on fetch recency only
    daily_skip = (only not in {"daily", "both"}) or should_skip_section(resume_state, t, "daily", refresh_days, force)
    stmt_skip = (only not in {"statements", "both"}) or should_skip_section(resume_state, t, "statements", refresh_days, force)

    # Outputs
    daily_out = OUT_DAILY_DIR / f"{t}.json.gz"
    stmt_out = OUT_STMT_DIR / f"{t}.json.gz"

    metrics: Dict[str, Any] = {
        "ticker": t,
        "api_ticker": api_t,
        "daily_status": "skipped" if daily_skip else "pending",
        "stmt_status": "skipped" if stmt_skip else "pending",
        "daily_rows": 0,
        "stmt_rows": 0,
        "daily_last_date": "",
        "stmt_last_date": "",
        "stmt_codes_balance": 0,
        "stmt_codes_income": 0,
        "stmt_codes_cashflow": 0,
        "stmt_codes_overview": 0,
    }

    saw_terminal_no_data_daily = False
    saw_terminal_no_data_stmt = False

    # --- DAILY ---
    if not daily_skip:
        res = fetch_daily_fundamentals(
            t,
            token,
            iso_date(daily_start),
            iso_date(daily_end),
            max_retries=max_retries,
        )

        if res.status == STATUS_OK:
            data = res.data
            # Tiingo daily fundamentals returns list; may be []
            if isinstance(data, list) and len(data) == 0:
                # no data in window, treat as no_data for daily
                metrics["daily_status"] = STATUS_NO_DATA
                saw_terminal_no_data_daily = True
                log_error(f"{t}: daily no_data (empty list)")
            elif isinstance(data, list):
                safe_gz_json_write(daily_out, data)
                metrics["daily_status"] = STATUS_OK
                metrics["daily_rows"] = len(data)
                ld = extract_last_daily_date(data)
                if ld:
                    metrics["daily_last_date"] = ld
                with resume_lock:
                    resume_state[daily_key] = {
                        "status": STATUS_OK,
                        "fetched_at": utc_now().isoformat(),
                        "last_date": metrics["daily_last_date"],
                        "rows": metrics["daily_rows"],
                    }
            else:
                metrics["daily_status"] = STATUS_PARSE_ERROR
                log_error(f"{t}: daily parse_error non-list payload")

        else:
            metrics["daily_status"] = res.status
            if res.status == STATUS_RATE_LIMIT:
                log_error(f"{t}: daily {STATUS_RATE_LIMIT}")
            elif res.status == STATUS_AUTH_ERROR:
                log_error(f"{t}: daily auth_error status={res.http_code}")
            elif res.status == STATUS_NO_DATA:
                saw_terminal_no_data_daily = True
                log_error(f"{t}: daily no_data http={res.http_code}")
            else:
                log_error(f"{t}: daily error {res.status} {res.err or ''}")

            with resume_lock:
                resume_state[daily_key] = {
                    "status": res.status,
                    "fetched_at": utc_now().isoformat(),
                    "last_date": "",
                    "rows": 0,
                    "http_code": res.http_code,
                }

    # --- STATEMENTS ---
    if not stmt_skip:
        res = fetch_statements(t, token, max_retries=max_retries)

        if res.status == STATUS_OK:
            data = res.data
            # Tiingo statements returns list; may be []
            if isinstance(data, list) and len(data) == 0:
                metrics["stmt_status"] = STATUS_NO_DATA
                saw_terminal_no_data_stmt = True
                log_error(f"{t}: statements no_data (empty list)")
            elif isinstance(data, list):
                safe_gz_json_write(stmt_out, data)
                metrics["stmt_status"] = STATUS_OK
                metrics["stmt_rows"] = len(data)
                sd = extract_last_stmt_date(data)
                if sd:
                    metrics["stmt_last_date"] = sd
                cov = compute_stmt_code_coverage(data)
                metrics["stmt_codes_balance"] = cov["balanceSheet"]
                metrics["stmt_codes_income"] = cov["incomeStatement"]
                metrics["stmt_codes_cashflow"] = cov["cashFlow"]
                metrics["stmt_codes_overview"] = cov["overview"]

                stmt_key = f"{t}::statements"
                with resume_lock:
                    resume_state[stmt_key] = {
                        "status": STATUS_OK,
                        "fetched_at": utc_now().isoformat(),
                        "last_date": metrics["stmt_last_date"],
                        "rows": metrics["stmt_rows"],
                        "codes": {
                            "balanceSheet": metrics["stmt_codes_balance"],
                            "incomeStatement": metrics["stmt_codes_income"],
                            "cashFlow": metrics["stmt_codes_cashflow"],
                            "overview": metrics["stmt_codes_overview"],
                        },
                    }
            else:
                metrics["stmt_status"] = STATUS_PARSE_ERROR
                log_error(f"{t}: statements parse_error non-list payload")

        else:
            metrics["stmt_status"] = res.status
            if res.status == STATUS_RATE_LIMIT:
                log_error(f"{t}: statements {STATUS_RATE_LIMIT}")
            elif res.status == STATUS_AUTH_ERROR:
                log_error(f"{t}: statements auth_error status={res.http_code}")
            elif res.status == STATUS_NO_DATA:
                saw_terminal_no_data_stmt = True
                log_error(f"{t}: statements no_data http={res.http_code}")
            else:
                log_error(f"{t}: statements error {res.status} {res.err or ''}")

            stmt_key = f"{t}::statements"
            with resume_lock:
                resume_state[stmt_key] = {
                    "status": res.status,
                    "fetched_at": utc_now().isoformat(),
                    "last_date": "",
                    "rows": 0,
                    "http_code": res.http_code,
                }

    # Optional terminal auto-exclude:
    # Only exclude if BOTH daily and statements are terminal no_data (or were skipped but known no_data in cache)
    # This prevents blacklisting tickers with partial coverage.
    if auto_exclude_terminal and (not force):
        # If either section ran and found terminal no_data, keep the flags.
        # If section was skipped, consult resume map.
        if daily_skip:
            rec = resume_state.get(daily_key)
            if isinstance(rec, dict) and rec.get("status") == STATUS_NO_DATA:
                saw_terminal_no_data_daily = True
        if stmt_skip:
            rec = resume_state.get(f"{t}::statements")
            if isinstance(rec, dict) and rec.get("status") == STATUS_NO_DATA:
                saw_terminal_no_data_stmt = True

        if saw_terminal_no_data_daily and saw_terminal_no_data_stmt:
            append_manual_exclude(t, exclude_set, exclude_lock)

    metrics["status"] = "ok" if (metrics.get("daily_status") in {"skipped", STATUS_OK} and metrics.get("stmt_status") in {"skipped", STATUS_OK}) else "partial_or_error"
    return t, metrics


# ------------------------------
# Main
# ------------------------------


def main() -> None:
    ap = argparse.ArgumentParser()
    default_threads = DEFAULT_THREADS
    if default_workers_for_provider is not None:
        default_threads = default_workers_for_provider("tiingo", fallback=DEFAULT_THREADS)
    ap.add_argument("--universe", default=None, help="Universe file (parquet/csv/txt). Default: data/processed/universe/universe_final.parquet")
    ap.add_argument("--only", choices=["daily", "statements", "both"], default="both", help="Which fundamentals to pull")
    ap.add_argument("--history-days", type=int, default=DEFAULT_HISTORY_DAYS, help="Daily fundamentals history window")
    ap.add_argument("--refresh-days", type=int, default=DEFAULT_REFRESH_DAYS, help="Incremental refresh window")
    ap.add_argument("--threads", type=int, default=default_threads)
    ap.add_argument("--max-retries", type=int, default=DEFAULT_MAX_RETRIES)
    ap.add_argument("--force", action="store_true", help="Ignore resume map and refresh windows")
    ap.add_argument("--auto-exclude-terminal", action="store_true", help="Append tickers to manual_exclude_fundamentals.txt only if BOTH daily and statements are terminal no_data")
    ap.add_argument("--dry-run", action="store_true", help="Do not write outputs")

    args = ap.parse_args()
    if normalize_provider_workers is not None:
        args.threads, worker_note = normalize_provider_workers("tiingo", args.threads, option_name="--threads")
        if worker_note:
            print(worker_note)

    cfg = load_config()
    token = get_tiingo_token(cfg)

    # ensure dirs
    OUT_DAILY_DIR.mkdir(parents=True, exist_ok=True)
    OUT_STMT_DIR.mkdir(parents=True, exist_ok=True)

    tickers = load_universe(args.universe)

    resume_state = load_resume_map()
    resume_lock = threading.Lock()

    exclude_set = load_manual_exclude()
    exclude_lock = threading.Lock()

    # pending selection: skip if both sections are up-to-date (within refresh-days)
    pending: List[str] = []
    for t in tickers:
        t = (t or "").strip().upper()
        if not t:
            continue

        if args.force:
            pending.append(t)
            continue

        # skip if excluded
        if t in exclude_set:
            continue

        daily_ok_recent = True
        stmt_ok_recent = True

        if args.only in {"daily", "both"}:
            daily_ok_recent = should_skip_section(resume_state, t, "daily", args.refresh_days, force=False)
        if args.only in {"statements", "both"}:
            stmt_ok_recent = should_skip_section(resume_state, t, "statements", args.refresh_days, force=False)

        if daily_ok_recent and stmt_ok_recent:
            continue

        pending.append(t)

    print(f"Processing {len(pending)} tickers with {args.threads} threads (only={args.only})")

    if not pending:
        save_resume_map(resume_state)
        print("No pending tickers to process.")
        return

    metrics_rows: List[Dict[str, Any]] = []

    if args.dry_run:
        print("--dry-run: not writing outputs; will only show pending count")
        return

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.threads) as ex:
        futures = {
            ex.submit(
                process_ticker,
                t,
                token,
                args.history_days,
                args.refresh_days,
                args.max_retries,
                args.only,
                resume_state,
                resume_lock,
                exclude_set,
                exclude_lock,
                args.force,
                args.auto_exclude_terminal,
            ): t
            for t in pending
        }

        for fut in concurrent.futures.as_completed(futures):
            try:
                _t, m = fut.result()
                metrics_rows.append(m)
            except Exception as e:
                t = futures.get(fut, "")
                log_error(f"{t}: unhandled error: {type(e).__name__}: {e}")

    # Persist resume map + metrics
    save_resume_map(resume_state)

    dfm = pd.DataFrame(metrics_rows)
    METRICS_OUT_1.parent.mkdir(parents=True, exist_ok=True)
    METRICS_OUT_2.parent.mkdir(parents=True, exist_ok=True)
    dfm.to_csv(METRICS_OUT_1, index=False)
    dfm.to_csv(METRICS_OUT_2, index=False)

    # Summary counts
    def vc(col: str) -> Dict[str, int]:
        if col not in dfm.columns:
            return {}
        return dfm[col].value_counts().to_dict()

    print("Summary")
    print(f"  total_tickers_in_run: {len(pending)}")
    print(f"  daily_status_counts: {vc('daily_status')}")
    print(f"  stmt_status_counts : {vc('stmt_status')}")
    print(f"  outputs:")
    print(f"    {METRICS_OUT_1}")
    print(f"    {METRICS_OUT_2}")
    print(f"  resume_map:")
    print(f"    {CACHE_PATH}")


if __name__ == "__main__":
    main()
