#!/usr/bin/env python3
"""
WhiteLotus - wl_00_download_options.py

Downloads DAILY option-chain snapshots (volume + OI + greeks/IV if available)
via Questrade IQ API and stores:
- raw JSON per ticker (optional)
- normalized processed dataset under market_data/processed/options/questrade/options_YYYY-MM-DD.(parquet|csv)
- manifest JSON under market_data/processed/options/questrade/manifest_YYYY-MM-DD.json

Inputs can come from:
- config/tickers.txt (manual list)
- OR a daily candidates file produced by the prefilter (two layouts supported):
  - legacy: data/processed/candidates/YYYY-MM-DD/candidates.txt
  - runs:   data/processed/candidates/YYYY-MM-DD/HHMMSS/candidates.txt

You build "history" by running this every day.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

try:
    import pandas as pd
except ImportError:
    print("ERROR: pandas is required. Run: pip install pandas pyarrow requests", file=sys.stderr)
    raise

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
try:
    from utilities.env_loader import load_env, require_env, set_env
except Exception:
    load_env = None
try:
    from utilities.rate_limiter import limiter_from_env
except Exception:
    limiter_from_env = None
try:
    from utilities.alpha_vantage import (
        fetch_realtime_options_raw,
        fetch_historical_options_raw,
        extract_options_rows,
        contract_id_to_symbol_id,
    )
except Exception:
    fetch_realtime_options_raw = None
    fetch_historical_options_raw = None
    extract_options_rows = None
    contract_id_to_symbol_id = None
try:
    from utilities.provider_workers import default_workers_for_provider, normalize_provider_workers
except Exception:
    default_workers_for_provider = None
    normalize_provider_workers = None
if load_env is not None:
    load_env()


REPO_ROOT = Path(__file__).resolve().parents[2]
ROOT = Path(__file__).resolve().parents[1]  # WhiteLotus/
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"
MARKET_DATA_DIR = REPO_ROOT / "market_data"

DEFAULT_TICKERS_FILE = CONFIG_DIR / "tickers.txt"
CANDIDATES_DIR = DATA_DIR / "processed" / "candidates"
RAW_DIR = MARKET_DATA_DIR / "raw" / "options" / "questrade"
PROCESSED_DIR = MARKET_DATA_DIR / "processed" / "options" / "questrade"


def _configure_source_dirs(source: str) -> None:
    global RAW_DIR, PROCESSED_DIR
    suffix = "alphavantage" if source == "alphavantage" else "questrade"
    RAW_DIR = MARKET_DATA_DIR / "raw" / "options" / suffix
    PROCESSED_DIR = MARKET_DATA_DIR / "processed" / "options" / suffix


LOGIN_URL = "https://login.questrade.com/oauth2/token"


def _qt_rate_limit() -> None:
    if limiter_from_env is None:
        return
    limiter = limiter_from_env("questrade")
    if limiter is not None:
        limiter.acquire()


def _latest_candidates_file_for_date(asof: str) -> Path:
    """Return the latest candidates.txt under data/processed/candidates/<DATE>/.

    Supports:
      - legacy: <DATE>/candidates.txt
      - runs:   <DATE>/<HHMMSS>/candidates.txt (chooses latest HHMMSS lexicographically)

    Raises FileNotFoundError if nothing is found.
    """
    day_dir = CANDIDATES_DIR / asof

    # 1) legacy
    legacy = day_dir / "candidates.txt"
    if legacy.exists():
        return legacy

    # 2) runs/<HHMMSS>/candidates.txt
    if not day_dir.exists():
        raise FileNotFoundError(f"Candidates day folder not found: {day_dir}")

    run_dirs = [p for p in day_dir.iterdir() if p.is_dir() and p.name.isdigit() and len(p.name) == 6]
    run_dirs.sort(key=lambda p: p.name)
    for rd in reversed(run_dirs):
        cand = rd / "candidates.txt"
        if cand.exists():
            return cand

    raise FileNotFoundError(
        f"No candidates.txt found under: {day_dir} (checked legacy and HHMMSS run folders)"
    )


def today_str() -> str:
    return dt.date.today().isoformat()


def _parse_date_from_filename(name: str) -> Optional[dt.date]:
    for prefix in ("options_", "manifest_"):
        if name.startswith(prefix):
            try:
                date_part = name[len(prefix):].split(".", 1)[0]
                return dt.date.fromisoformat(date_part)
            except Exception:
                return None
    return None


def existing_processed_dates() -> List[dt.date]:
    if not PROCESSED_DIR.exists():
        return []
    dates: List[dt.date] = []
    for p in PROCESSED_DIR.iterdir():
        if not p.is_file():
            continue
        d = _parse_date_from_filename(p.name)
        if d is not None:
            dates.append(d)
    return sorted(list(set(dates)))


def iter_dates(start: dt.date, end: dt.date) -> List[dt.date]:
    if end < start:
        return []
    out = []
    cur = start
    while cur <= end:
        out.append(cur)
        cur = cur + dt.timedelta(days=1)
    return out


def _processed_path_for_date(d: dt.date) -> Path:
    return PROCESSED_DIR / f"options_{d.isoformat()}.parquet"


def _manifest_path_for_date(d: dt.date) -> Path:
    return PROCESSED_DIR / f"manifest_{d.isoformat()}.json"


def sync_local_cache_for_date(d: dt.date) -> bool:
    """Deprecated local-cache bridge kept for compatibility."""
    _ = d
    return False


def iso_for_qt_expiry(date_str_or_iso: str) -> str:
    # Questrade returns expiryDate as full ISO with offset. We just pass through if it already looks like ISO.
    if "T" in date_str_or_iso:
        return date_str_or_iso
    return f"{date_str_or_iso}T00:00:00.000000-05:00"


def read_tickers(path: Path) -> List[str]:
    if not path.exists():
        raise FileNotFoundError(f"Tickers file not found: {path}")
    tickers = []
    for line in path.read_text().splitlines():
        t = line.strip().upper()
        if not t or t.startswith("#"):
            continue
        tickers.append(t)
    return sorted(list(dict.fromkeys(tickers)))


@dataclass
class QuestradeSession:
    api_server: str
    access_token: str
    refresh_token: str
    expires_in: int


def load_refresh_token() -> str:
    return require_env("QT_REFRESH_TOKEN")


def save_refresh_token(token: str) -> None:
    # Persist rotated token to repo-root .env for all models.
    set_env("QT_REFRESH_TOKEN", token.strip())


def redeem_refresh_token(refresh_token: str) -> QuestradeSession:
    # Retry schedule on failure: immediate -> wait 5 min -> wait 10 min -> fail
    waits = [0, 300, 600]
    last_err: Optional[Exception] = None
    for i, wait_s in enumerate(waits, start=1):
        if wait_s:
            print(f"[questrade] WARN: token exchange failed. Waiting {wait_s}s before retry {i}/{len(waits)}")
            time.sleep(wait_s)
        try:
            _qt_rate_limit()
            r = requests.get(
                LOGIN_URL,
                params={"grant_type": "refresh_token", "refresh_token": refresh_token},
                timeout=30,
            )
        except Exception as e:
            last_err = e
            continue

        if r.status_code == 200:
            j = r.json()
            return QuestradeSession(
                api_server=j["api_server"].rstrip("/") + "/",
                access_token=j["access_token"],
                refresh_token=j["refresh_token"],
                expires_in=int(j.get("expires_in", 0)),
            )

        last_err = RuntimeError(f"Questrade token exchange failed: {r.status_code} {r.text.strip()}")
        if i < len(waits):
            continue

    raise RuntimeError(str(last_err) if last_err else "Questrade token exchange failed")


def qt_headers(access_token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"}


def qt_get(s: requests.Session, base: str, path: str, token: str, params: Optional[dict] = None) -> dict:
    url = base.rstrip("/") + "/v1/" + path.lstrip("/")
    _qt_rate_limit()
    r = s.get(url, headers=qt_headers(token), params=params, timeout=30)
    r.raise_for_status()
    return r.json()


def qt_post(s: requests.Session, base: str, path: str, token: str, payload: dict) -> dict:
    url = base.rstrip("/") + "/v1/" + path.lstrip("/")
    _qt_rate_limit()
    r = s.post(url, headers=qt_headers(token), data=json.dumps(payload), timeout=60)
    r.raise_for_status()
    return r.json()


def qt_symbol_search(s: requests.Session, base: str, token: str, ticker: str) -> Optional[int]:
    # docs: GET symbols/search with prefix
    j = qt_get(s, base, "symbols/search", token, params={"prefix": ticker})
    results = j.get("symbols", []) or j.get("results", []) or []
    # pick exact match first
    exact = [x for x in results if str(x.get("symbol", "")).upper() == ticker]
    pick = exact[0] if exact else (results[0] if results else None)
    if not pick:
        return None
    return int(pick["symbolId"])


def qt_underlying_quote(s: requests.Session, base: str, token: str, symbol_id: int) -> Optional[float]:
    j = qt_get(s, base, f"markets/quotes/{symbol_id}", token)
    quotes = j.get("quotes") or j.get("quote") or []
    if isinstance(quotes, dict):
        quotes = [quotes]
    if not quotes:
        return None
    q = quotes[0]
    # lastTradePrice is best, fallback to bid/ask mid
    last = q.get("lastTradePrice")
    if last is not None:
        try:
            return float(last)
        except Exception:
            pass
    bid = q.get("bidPrice")
    ask = q.get("askPrice")
    if bid is not None and ask is not None:
        try:
            return (float(bid) + float(ask)) / 2.0
        except Exception:
            pass
    return None


def qt_option_chain(s: requests.Session, base: str, token: str, underlying_id: int) -> List[dict]:
    j = qt_get(s, base, f"symbols/{underlying_id}/options", token)
    # Questrade returns `optionChain` for this endpoint.
    chain = j.get("optionChain")
    if chain is None:
        # backward/defensive fallbacks
        chain = j.get("options") or j.get("symbols")
    return chain or []


def flatten_chain(chain: List[dict], ticker: str) -> Tuple[List[str], Dict[int, Dict[str, Any]]]:
    """
    Returns:
    - expiries list (ISO strings)
    - map: option_symbol_id -> {expiry, strike, cp, optionRoot}
    """
    expiries: List[str] = []
    opt_map: Dict[int, Dict[str, Any]] = {}

    for exp_block in chain:
        expiry = exp_block.get("expiryDate")
        if not expiry:
            continue
        expiries.append(expiry)
        roots = exp_block.get("chainPerRoot") or []
        for root_block in roots:
            root = root_block.get("root") or root_block.get("optionRoot") or ticker
            multiplier = root_block.get("multiplier")
            try:
                multiplier = float(multiplier) if multiplier is not None else 100.0
            except Exception:
                multiplier = 100.0
            strikes = root_block.get("chainPerStrikePrice") or []
            for st in strikes:
                strike = st.get("strikePrice")
                call_id = st.get("callSymbolId")
                put_id = st.get("putSymbolId")
                if strike is None:
                    continue
                if call_id:
                    opt_map[int(call_id)] = {
                        "ticker": ticker,
                        "expiry": expiry,
                        "strike": float(strike),
                        "cp": "C",
                        "optionRoot": root,
                        "symbolId": int(call_id),
                        "multiplier": multiplier,
                    }
                if put_id:
                    opt_map[int(put_id)] = {
                        "ticker": ticker,
                        "expiry": expiry,
                        "strike": float(strike),
                        "cp": "P",
                        "optionRoot": root,
                        "symbolId": int(put_id),
                        "multiplier": multiplier,
                    }

    expiries = sorted(list(dict.fromkeys(expiries)))
    return expiries, opt_map


def chunk_list(xs: List[Any], n: int) -> List[List[Any]]:
    return [xs[i : i + n] for i in range(0, len(xs), n)]


def build_filters_for_expiry(
    underlying_id: int,
    expiry_iso: str,
    spot: Optional[float],
    pct_band: float,
    use_band: bool = True,
) -> List[dict]:
    """Build Questrade option quote filters for a given expiry.

    Notes:
    - Questrade expects minStrikePrice/maxStrikePrice (camelCase).
    - Some symbols reject banded requests; caller may retry with use_band=False.
    """
    filt: List[dict] = []
    mn: Optional[float] = None
    mx: Optional[float] = None

    if use_band and spot and spot > 0:
        mn = max(0.01, spot * (1.0 - pct_band))
        mx = spot * (1.0 + pct_band)

    for opt_type in ["Call", "Put"]:
        d: Dict[str, Any] = {
            "optionType": opt_type,
            "underlyingId": underlying_id,
            "expiryDate": expiry_iso,
        }
        if mn is not None and mx is not None:
            d["minStrikePrice"] = mn
            d["maxStrikePrice"] = mx
        filt.append(d)

    return filt


def fetch_option_quotes(
    s: requests.Session,
    base: str,
    token: str,
    filters: List[dict],
    max_filters_per_post: int,
    sleep_s: float,
) -> List[dict]:
    out: List[dict] = []
    for filt_chunk in chunk_list(filters, max_filters_per_post):
        payload = {"filters": filt_chunk}
        j = qt_post(s, base, "markets/quotes/options", token, payload)
        quotes = j.get("optionQuotes") or j.get("quotes") or []
        if isinstance(quotes, dict):
            quotes = [quotes]
        out.extend(quotes)
        if sleep_s > 0:
            time.sleep(sleep_s)
    return out


def normalize_quotes(quotes: List[dict], opt_map: Dict[int, Dict[str, Any]], asof_date: str) -> pd.DataFrame:
    rows = []
    for q in quotes:
        sid = q.get("symbolId")
        if sid is None:
            continue
        sid = int(sid)
        meta = opt_map.get(sid)
        if not meta:
            # sometimes symbolId can be missing from map due to strike band mismatch or chain differences
            continue
        rows.append(
            {
                "date": asof_date,
                "ticker": meta["ticker"],
                "expiry": meta["expiry"],
                "strike": meta["strike"],
                "cp": meta["cp"],
                "symbolId": sid,
                "multiplier": meta.get("multiplier", 100.0),
                "bid": q.get("bidPrice"),
                "ask": q.get("askPrice"),
                "last": q.get("lastTradePrice"),
                "volume": q.get("volume"),
                "openInterest": q.get("openInterest"),
                "iv": q.get("volatility"),
                "volatility": q.get("volatility"),
                "delta": q.get("delta"),
                "gamma": q.get("gamma"),
                "gex": None,
                "gex_abs": None,
                "gex_signed": None,
                "theta": q.get("theta"),
                "vega": q.get("vega"),
                "rho": q.get("rho"),
                "delay": q.get("delay"),
            }
        )
    df = pd.DataFrame(rows)
    if not df.empty:
        # Compute simple contract-level GEX proxy using only data we have.
        # Note: This is NOT dollar-GEX (which needs spot^2 and rate assumptions). This is an OI-weighted gamma proxy.
        if "multiplier" not in df.columns:
            df["multiplier"] = 100.0
        df["multiplier"] = pd.to_numeric(df["multiplier"], errors="coerce").fillna(100.0).astype(float)
        df["openInterest"] = pd.to_numeric(df.get("openInterest"), errors="coerce")
        df["gamma"] = pd.to_numeric(df.get("gamma"), errors="coerce")

        gex = df["gamma"] * df["openInterest"] * df["multiplier"]
        df["gex"] = gex
        df["gex_abs"] = gex.abs()
        # Calls positive, puts negative (common convention for strike-level aggregation)
        df["gex_signed"] = gex.where(df["cp"].astype(str).str.upper().eq("C"), -gex)
        if "volatility" not in df.columns and "iv" in df.columns:
            df["volatility"] = df["iv"]
        # enforce dtypes lightly
        for c in ["bid", "ask", "last", "strike", "iv", "volatility", "delta", "gamma", "theta", "vega", "rho"]:
            if c in df.columns:
                df[c] = pd.to_numeric(df[c], errors="coerce")
        for c in ["volume", "openInterest", "symbolId", "delay"]:
            if c in df.columns:
                df[c] = pd.to_numeric(df[c], errors="coerce").astype("Int64")
    return df


def _av_cp(value: Any) -> str:
    s = str(value or "").strip().upper()
    if s in {"CALL", "C"}:
        return "C"
    if s in {"PUT", "P"}:
        return "P"
    return s[:1] if s else ""


def _extract_av_rows(raw: Dict[str, Any]) -> List[Dict[str, Any]]:
    if extract_options_rows is not None:
        try:
            rows = extract_options_rows(raw)
            return rows if isinstance(rows, list) else []
        except Exception:
            pass
    rows = raw.get("data")
    if isinstance(rows, list):
        return rows
    for k in ["options", "option_chain", "realtime_options", "historical_options", "chains", "contracts", "option"]:
        v = raw.get(k)
        if isinstance(v, list):
            return v
    return []


def normalize_av_quotes(rows: List[dict], asof_date: str) -> pd.DataFrame:
    out_rows: List[Dict[str, Any]] = []
    for r in rows:
        contract_id = r.get("contractID") or r.get("contractId") or r.get("contract_id")
        symbol_id = contract_id_to_symbol_id(contract_id) if contract_id_to_symbol_id else 0
        out_rows.append(
            {
                "date": r.get("date") or asof_date,
                "ticker": (r.get("symbol") or "").upper(),
                "expiry": r.get("expiration"),
                "strike": r.get("strike"),
                "cp": _av_cp(r.get("type")),
                "symbolId": symbol_id,
                "contractId": contract_id,
                "multiplier": 100.0,
                "bid": r.get("bid"),
                "bid_size": r.get("bid_size"),
                "ask": r.get("ask"),
                "ask_size": r.get("ask_size"),
                "last": r.get("last"),
                "mark": r.get("mark"),
                "volume": r.get("volume"),
                "openInterest": r.get("open_interest"),
                "iv": r.get("implied_volatility"),
                "volatility": r.get("implied_volatility"),
                "delta": r.get("delta"),
                "gamma": r.get("gamma"),
                "gex": None,
                "gex_abs": None,
                "gex_signed": None,
                "theta": r.get("theta"),
                "vega": r.get("vega"),
                "rho": r.get("rho"),
                "delay": None,
            }
        )
    df = pd.DataFrame(out_rows)
    if not df.empty:
        df["multiplier"] = pd.to_numeric(df.get("multiplier"), errors="coerce").fillna(100.0).astype(float)
        for c in ["bid", "ask", "last", "mark", "strike", "iv", "volatility", "delta", "gamma", "theta", "vega", "rho"]:
            if c in df.columns:
                df[c] = pd.to_numeric(df[c], errors="coerce")
        for c in ["volume", "openInterest", "symbolId", "bid_size", "ask_size"]:
            if c in df.columns:
                df[c] = pd.to_numeric(df[c], errors="coerce").astype("Int64")

        # Compute contract-level GEX proxy (OI-weighted gamma)
        df["openInterest"] = pd.to_numeric(df.get("openInterest"), errors="coerce")
        df["gamma"] = pd.to_numeric(df.get("gamma"), errors="coerce")
        gex = df["gamma"] * df["openInterest"] * df["multiplier"]
        df["gex"] = gex
        df["gex_abs"] = gex.abs()
        df["gex_signed"] = gex.where(df["cp"].astype(str).str.upper().eq("C"), -gex)
    return df


def main() -> int:
    p = argparse.ArgumentParser()
    default_workers = int(os.getenv("QM_WORKERS", "2"))
    if default_workers_for_provider is not None:
        default_workers = default_workers_for_provider("alphavantage", fallback=default_workers)
    p.add_argument("--source", default="alphavantage", choices=["alphavantage", "questrade"])
    p.add_argument(
        "--historical",
        action="store_true",
        help="Alpha Vantage only: use HISTORICAL_OPTIONS instead of realtime",
    )
    p.add_argument(
        "--tickers-file",
        default=str(DEFAULT_TICKERS_FILE),
        help="Path to a ticker list (one per line). Default: config/tickers.txt",
    )
    p.add_argument(
        "--use-candidates",
        action="store_true",
        help="Use the daily candidates list produced by wl_00b_prefilter_universe.py: data/processed/candidates/YYYY-MM-DD/candidates.txt",
    )
    p.add_argument(
        "--use-candidates-latest",
        action="store_true",
        help="Use the latest candidates run for the date. Looks for data/processed/candidates/YYYY-MM-DD/HHMMSS/candidates.txt; falls back to legacy YYYY-MM-DD/candidates.txt",
    )
    p.add_argument(
        "--no-candidates",
        action="store_true",
        help="Disable auto-use of candidates and use --tickers-file instead.",
    )
    p.add_argument("--date", default="today", help="YYYY-MM-DD or 'today'")
    p.add_argument(
        "--refresh-days",
        type=int,
        default=0,
        help="Deprecated (Questrade is live-only). Kept for compatibility; ignored.",
    )
    p.add_argument("--max-expiries", type=int, default=8)
    p.add_argument("--pct-band", type=float, default=0.60, help="Strike band around spot, eg 0.60 = +/-60%")
    p.add_argument("--max-filters-per-post", type=int, default=20)
    p.add_argument("--sleep", type=float, default=0.25, help="Sleep between POSTs to be polite")
    p.add_argument("--workers", type=int, default=default_workers, help="Parallel workers for ticker processing")
    p.add_argument("--raw", action="store_true", default=True, help="Also write raw JSON per ticker (default ON)")
    p.add_argument("--no-raw", dest="raw", action="store_false", help="Disable raw JSON writes")
    p.add_argument("--rate-limit-sleep-s", type=float, default=60.0, help="Sleep on HTTP 429 before retry (seconds)")
    p.add_argument("--rate-limit-retries", type=int, default=2, help="Retries on HTTP 429")
    p.add_argument(
        "--raw-layout",
        default="date",
        choices=["date"],
        help="Raw JSON layout (canonical): market_data/raw/options/<source>/<YYYY-MM-DD>/<TICKER>.json",
    )
    p.add_argument(
        "--overwrite-raw",
        action="store_true",
        default=True,
        help="Overwrite existing raw JSON file for the same ticker/date if it already exists",
    )
    p.add_argument("--no-overwrite-raw", dest="overwrite_raw", action="store_false", help="Disable raw JSON overwrite")
    p.add_argument(
        "--append",
        dest="append",
        action="store_true",
        default=True,
        help="Append/merge into existing processed daily file (default: ON). Dedupe by date,ticker,expiry,cp,strike,symbolId",
    )
    p.add_argument(
        "--no-append",
        dest="append",
        action="store_false",
        help="Disable append/merge and overwrite the processed daily file",
    )
    args = p.parse_args()

    if args.use_candidates and args.use_candidates_latest:
        raise SystemExit("ERROR: choose only one of --use-candidates or --use-candidates-latest")

    asof = today_str() if args.date == "today" else args.date

    default_tick_file = Path(DEFAULT_TICKERS_FILE)
    tick_file = Path(args.tickers_file)

    # Default behavior: use latest candidates if they exist for the date; fallback to tickers file.
    use_candidates_latest = args.use_candidates_latest
    use_candidates = args.use_candidates
    if not args.no_candidates and not use_candidates_latest and not use_candidates:
        try:
            _latest_candidates_file_for_date(asof)
            use_candidates_latest = True
        except Exception:
            pass

    if use_candidates or use_candidates_latest:
        if use_candidates_latest:
            cand_file = _latest_candidates_file_for_date(asof)
        else:
            cand_file = CANDIDATES_DIR / asof / "candidates.txt"

        # If user explicitly provided a non-default tickers file AND asked for candidates too, refuse (no merging).
        if tick_file.resolve() != default_tick_file.resolve() and tick_file.exists():
            raise SystemExit(
                f"ERROR: Do not combine --use-candidates* with a custom --tickers-file. Choose one. candidates={cand_file} tickers={tick_file}"
            )

        tickers = read_tickers(cand_file)
        if not tickers:
            print(f"No tickers found in candidates file: {cand_file}", file=sys.stderr)
            return 2
    else:
        tickers = read_tickers(tick_file)
        if not tickers:
            print(f"No tickers found in tickers file: {tick_file}", file=sys.stderr)
            return 2

    _configure_source_dirs(args.source)
    if normalize_provider_workers is not None:
        args.workers, worker_note = normalize_provider_workers(args.source, args.workers, option_name="--workers")
        if worker_note:
            print(worker_note)

    if args.source == "questrade":
        refresh = load_refresh_token()
        qt = redeem_refresh_token(refresh)
        save_refresh_token(qt.refresh_token)  # keep it fresh for next run

        base = qt.api_server
        token = qt.access_token
    else:
        if fetch_realtime_options_raw is None:
            print("[alphavantage] ERROR: alpha_vantage utilities missing.", file=sys.stderr)
            return 2

    # Questrade is live-only. Fetch a single date snapshot (no backfill).
    asof_date = dt.date.fromisoformat(asof)
    dates_to_fetch = [asof_date]

    # If local cache has the same date, do not overwrite (unless user forces via --no-append or --raw/--overwrite-raw).
    if _processed_path_for_date(asof_date).exists():
        print(f"[{args.source}] NOTE: processed file exists for date; will append/merge if enabled.")

    # Thread-local sessions for parallel runs
    _tls = threading.local()

    def _session() -> requests.Session:
        s = getattr(_tls, "session", None)
        if s is None:
            s = requests.Session()
            _tls.session = s
        return s

    for d in dates_to_fetch:
        asof = d.isoformat()
        hist_date = None if args.date == "today" else asof

        # Canonical raw layout: date-partitioned.
        RAW_DAY_DIR = RAW_DIR / asof
        RAW_DAY_DIR.mkdir(parents=True, exist_ok=True)
        PROCESSED_DIR.mkdir(parents=True, exist_ok=True)

        all_frames = []
        failed = []
        lock = threading.Lock()

        def _process_ticker(t: str) -> Tuple[Optional["pd.DataFrame"], Optional[dict]]:
            s = _session()
            try:
                if args.source == "questrade":
                    # Retry wrapper for 429 rate limits
                    def _with_429_retry(fn, *args, **kwargs):
                        for i in range(args_rate_limit_retries + 1):
                            try:
                                return fn(*args, **kwargs)
                            except requests.HTTPError as e:
                                status = getattr(e.response, "status_code", None)
                                if status == 429 and i < args_rate_limit_retries:
                                    sleep_for = args_rate_limit_sleep_s * (i + 1)
                                    print(f"[{args.source}] WARN: rate limit hit (http_429). Sleep {sleep_for:.0f}s then retry {i+1}/{args_rate_limit_retries}")
                                    time.sleep(sleep_for)
                                    continue
                                raise

                    uid = _with_429_retry(qt_symbol_search, s, base, token, t)
                    if uid is None:
                        return None, {"ticker": t, "error": "symbol_search_not_found"}

                    spot = _with_429_retry(qt_underlying_quote, s, base, token, uid)
                    chain = _with_429_retry(qt_option_chain, s, base, token, uid)
                    expiries, opt_map = flatten_chain(chain, t)
                    expiries = expiries[: max(0, args.max_expiries)]

                    if not expiries or not opt_map:
                        return None, {"ticker": t, "error": "not_optionable_or_no_chain"}

                    filters: List[dict] = []
                    for ex in expiries:
                        filters.extend(build_filters_for_expiry(uid, ex, spot, args.pct_band, use_band=True))

                    try:
                        quotes = _with_429_retry(
                            fetch_option_quotes, s, base, token, filters, args.max_filters_per_post, args.sleep
                        )
                    except requests.HTTPError as e:
                        if getattr(e.response, "status_code", None) == 400:
                            # Retry once without strike band in case the API rejects min/max for this symbol.
                            filters2: List[dict] = []
                            for ex in expiries:
                                filters2.extend(build_filters_for_expiry(uid, ex, spot, args.pct_band, use_band=False))
                            quotes = _with_429_retry(
                                fetch_option_quotes, s, base, token, filters2, args.max_filters_per_post, args.sleep
                            )
                        else:
                            raise

                    if args.raw:
                        raw_path = RAW_DAY_DIR / f"{t}.json"

                        if raw_path.exists() and not args.overwrite_raw:
                            pass
                        else:
                            raw_path.write_text(
                                json.dumps({"ticker": t, "spot": spot, "quotes": quotes}, indent=2)
                            )

                    df = normalize_quotes(quotes, opt_map, asof)
                    if df.empty:
                        return None, {"ticker": t, "error": "no_quotes_after_normalize"}

                    df["spot"] = spot
                    print(f"[questrade] OK {t}: rows={len(df)} expiries={len(expiries)} spot={spot}")
                    return df, None

                # Alpha Vantage realtime options
                if args.historical:
                    raw = fetch_historical_options_raw(t, date=hist_date)
                else:
                    raw = fetch_realtime_options_raw(t, require_greeks=True)
                rows = _extract_av_rows(raw)
                if args.raw:
                    raw_path = RAW_DAY_DIR / f"{t}.json"
                    if raw_path.exists() and not args.overwrite_raw:
                        pass
                    else:
                        raw_path.write_text(json.dumps(raw, indent=2))

                df = normalize_av_quotes(rows, asof)
                if df.empty:
                    return None, {"ticker": t, "error": "no_quotes_after_normalize", "raw_keys": list(raw.keys())}
                print(f"[alphavantage] OK {t}: rows={len(df)}")
                return df, None

            except requests.HTTPError as e:
                code = getattr(e.response, "status_code", None)
                body = ""
                try:
                    body = (e.response.text or "").strip()[:500]
                except Exception:
                    body = ""
                print(f"[{args.source}] ERROR {t}: http_{code} {body}", file=sys.stderr)
                return None, {"ticker": t, "error": f"http_{code}", "body": body}
            except Exception as e:
                print(f"[{args.source}] ERROR {t}: {e}", file=sys.stderr)
                return None, {"ticker": t, "error": str(e)}

        # capture args for inner retry helper
        args_rate_limit_sleep_s = args.rate_limit_sleep_s
        args_rate_limit_retries = int(args.rate_limit_retries or 0)

        if args.workers and args.workers > 1:
            with ThreadPoolExecutor(max_workers=int(args.workers)) as ex:
                futures = {ex.submit(_process_ticker, t): t for t in tickers}
                for f in as_completed(futures):
                    df, err = f.result()
                    if df is not None:
                        with lock:
                            all_frames.append(df)
                    if err is not None:
                        with lock:
                            failed.append(err)
        else:
            for t in tickers:
                df, err = _process_ticker(t)
                if df is not None:
                    all_frames.append(df)
                if err is not None:
                    failed.append(err)

        out_path = PROCESSED_DIR / f"options_{asof}.parquet"
        manifest_path = PROCESSED_DIR / f"manifest_{asof}.json"

        # --- Helpers for daily merge/write ---
        def _read_existing_daily(path: Path) -> "pd.DataFrame":
            """Read existing daily processed file (parquet or csv). Returns empty df if not found/readable."""
            if not path.exists():
                return pd.DataFrame()
            try:
                if path.suffix.lower() == ".parquet":
                    return pd.read_parquet(path)
                if path.suffix.lower() == ".csv":
                    return pd.read_csv(path)
                return pd.DataFrame()
            except Exception:
                # If parquet read fails, try csv sibling
                try:
                    csv_path = path.with_suffix(".csv")
                    if csv_path.exists():
                        return pd.read_csv(csv_path)
                except Exception:
                    pass
                return pd.DataFrame()

        def _dedupe(df: "pd.DataFrame") -> "pd.DataFrame":
            if df.empty:
                return df
            key = ["date", "ticker", "expiry", "cp", "strike", "symbolId"]
            for k in key:
                if k not in df.columns:
                    return df
            return df.drop_duplicates(subset=key, keep="last")

        def _write_df(df: "pd.DataFrame", parquet_path: Path) -> Path:
            """Write parquet if possible, else fall back to CSV."""
            try:
                df.to_parquet(parquet_path, index=False)
                return parquet_path
            except Exception as e:
                csv_path = parquet_path.with_suffix(".csv")
                df.to_csv(csv_path, index=False)
                print(
                    f"[{args.source}] WARN: parquet write failed ({type(e).__name__}). Wrote CSV instead: {csv_path}",
                    file=sys.stderr,
                )
                return csv_path

        # Build the daily dataframe
        new_df = pd.concat(all_frames, ignore_index=True) if all_frames else pd.DataFrame()

        # Append/merge into existing daily file if requested.
        if args.append and not new_df.empty:
            existing = _read_existing_daily(out_path)
            if existing.empty:
                existing = _read_existing_daily(out_path.with_suffix(".csv"))
            if not existing.empty:
                out = pd.concat([existing, new_df], ignore_index=True)
                out = _dedupe(out)
            else:
                out = _dedupe(new_df)
        else:
            out = _dedupe(new_df)

        written_path = _write_df(out, out_path)
        rows = int(len(out)) if not out.empty else 0

        # --- Optional: strike-level GEX wall summary ---
        gex_written_path: Optional[Path] = None
        if not out.empty and "gex_signed" in out.columns:
            try:
                g = out.copy()
                g["gex_signed"] = pd.to_numeric(g["gex_signed"], errors="coerce")
                g["gex_abs"] = pd.to_numeric(g.get("gex_abs"), errors="coerce")
                g = g.dropna(subset=["gex_signed", "strike"]) 

                gex_by_strike = (
                    g.groupby(["date", "ticker", "expiry", "strike"], as_index=False)
                    .agg(
                        gex_signed_sum=("gex_signed", "sum"),
                        gex_abs_sum=("gex_abs", "sum"),
                        oi_sum=("openInterest", "sum"),
                        vol_sum=("volume", "sum"),
                    )
                )
                gex_path = PROCESSED_DIR / f"gex_{asof}.parquet"
                gex_written_path = _write_df(gex_by_strike, gex_path)
            except Exception as e:
                print(f"[{args.source}] WARN: failed to write GEX summary for {asof}: {e}", file=sys.stderr)

        # --- Manifest ---
    if use_candidates_latest:
        used_cand = _latest_candidates_file_for_date(asof)
        tickers_source = f"candidates_latest:{str(used_cand.resolve())}"
    elif use_candidates:
        tickers_source = f"candidates:{str((CANDIDATES_DIR / asof / 'candidates.txt').resolve())}"
    else:
        tickers_source = f"tickers_file:{str(Path(args.tickers_file).resolve())}"

        actual_tickers_written: List[str] = []
        if not out.empty and "ticker" in out.columns:
            try:
                actual_tickers_written = sorted(
                    list(dict.fromkeys(out["ticker"].astype(str).str.upper().tolist()))
                )
            except Exception:
                actual_tickers_written = []

        manifest = {
            "date": asof,
            "source": args.source,
            "append": bool(args.append),
            "dedupe_key": ["date", "ticker", "expiry", "cp", "strike", "symbolId"],
            "tickers_source": tickers_source,
            "tickers_requested": tickers,
            "tickers_written": actual_tickers_written,
            "rows_written": rows,
            "output_file": str(written_path),
            "gex_file": (str(gex_written_path) if gex_written_path else None),
            "failed": failed,
            "note": "History is created by daily snapshots.",
        }
        manifest_path.write_text(json.dumps(manifest, indent=2))

        print(f"[{args.source}] Done {asof}. rows={rows} failed={len(failed)}")
        print(f"[{args.source}] Output: {written_path}")
        if gex_written_path is not None:
            print(f"[{args.source}] GEX: {gex_written_path}")
        print(f"[{args.source}] Manifest: {manifest_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
