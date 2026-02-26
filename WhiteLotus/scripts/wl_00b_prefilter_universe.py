#!/usr/bin/env python3
"""
wl_00b_prefilter_universe.py

Daily cheap prefilter over the optionable universe.

Goal
- Read universe tickers (config/universe.txt) + optional manual tickers (config/tickers.txt)
- For each ticker, fetch:
  - spot (underlying quote)
  - option chain for first N expiries
  - near-the-money strikes only (within +/- near_pct of spot, capped)
  - option quotes for those optionIds (OI/volume/greeks where available)
- Compute cheap "positioning footprint" metrics
- Output ranked candidates list for Pass 2 full-chain download.

Outputs
- data/processed/candidates/YYYY-MM-DD/HHMMSS/candidates.csv
- data/processed/candidates/YYYY-MM-DD/HHMMSS/scan.csv
- data/processed/candidates/YYYY-MM-DD/HHMMSS/candidates.txt (tickers only)
- data/processed/candidates/YYYY-MM-DD/HHMMSS/manifest.json

Notes
- Requires Questrade refresh token in env QT_REFRESH_TOKEN (loaded from repo-root .env)
- Designed to be robust over strict; it will skip tickers that error.
"""

from __future__ import annotations

import argparse
import sys
import datetime as dt
import json
import os
import time
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from requests.exceptions import RequestException, HTTPError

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
if load_env is not None:
    load_env()


# -------------------------
# Helpers
# -------------------------

ROOT = Path(__file__).resolve().parents[1]  # WhiteLotus/
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"
CACHE_DIR = DATA_DIR / "cache"
OUT_DIR = DATA_DIR / "processed" / "candidates"

CACHE_DIR.mkdir(parents=True, exist_ok=True)
OUT_DIR.mkdir(parents=True, exist_ok=True)

SYMBOL_CACHE_PATH = CACHE_DIR / "questrade_symbol_cache.json"
REPO_ROOT = ROOT.parent
MD_OPTIONABLE_PARQUET = REPO_ROOT / "market_data" / "processed" / "tickers" / "md_optionable_questrade.parquet"


def _qt_rate_limit() -> None:
    if limiter_from_env is None:
        return
    limiter = limiter_from_env("questrade")
    if limiter is not None:
        limiter.acquire()


def iso_date(s: str) -> str:
    if s.lower() == "today":
        return dt.date.today().isoformat()
    return dt.date.fromisoformat(s).isoformat()


def read_lines(p: Path) -> List[str]:
    if not p.exists():
        return []
    lines: List[str] = []
    for line in p.read_text().splitlines():
        t = line.strip()
        if not t or t.startswith("#"):
            continue
        lines.append(t.upper())
    return lines


def read_optionable_parquet(p: Path) -> List[str]:
    if not p.exists():
        return []
    try:
        import pandas as pd
    except Exception as e:
        raise RuntimeError(f"pandas is required to read parquet: {e}")
    df = pd.read_parquet(p)
    # Heuristic: try common column names for ticker/symbol.
    for col in ["ticker", "symbol", "sym", "underlying", "root"]:
        if col in df.columns:
            vals = df[col].astype(str).str.strip().str.upper()
            return sorted(list(dict.fromkeys([v for v in vals if v and v != "NAN"])))
    # Fallback: single-column parquet
    if len(df.columns) == 1:
        col = df.columns[0]
        vals = df[col].astype(str).str.strip().str.upper()
        return sorted(list(dict.fromkeys([v for v in vals if v and v != "NAN"])))
    raise RuntimeError(f"No ticker column found in {p}. Columns={list(df.columns)}")


def load_refresh_token() -> str:
    return require_env("QT_REFRESH_TOKEN")


@dataclass
class QTAuth:
    access_token: str
    api_server: str
    refresh_token: str
    expires_in: int


def redeem_refresh_token(refresh_token: str) -> QTAuth:
    url = "https://login.questrade.com/oauth2/token"
    rt = (refresh_token or "").strip().strip('"').strip("'")
    waits = [0, 300, 600]
    last_err: Optional[Exception] = None

    for i, wait_s in enumerate(waits, start=1):
        if wait_s:
            print(f"[questrade] WARN: token exchange failed. Waiting {wait_s}s before retry {i}/{len(waits)}")
            time.sleep(wait_s)
        try:
            _qt_rate_limit()
            r = requests.get(url, params={"grant_type": "refresh_token", "refresh_token": rt}, timeout=30)
        except Exception as e:
            last_err = e
            continue

        if r.status_code == 200:
            j = r.json()
            return QTAuth(
                access_token=j["access_token"],
                api_server=j["api_server"],
                refresh_token=j["refresh_token"],
                expires_in=int(j.get("expires_in", 0)),
            )

        hint = ""
        if r.status_code == 400:
            hint = (
                "\nHINT: Questrade refresh tokens rotate on every exchange. "
                "If you redeemed the token elsewhere (curl / another script), the old value is invalid. "
                "Update QT_REFRESH_TOKEN in the repo-root .env and retry."
            )
        last_err = RuntimeError(f"Questrade token exchange failed: {r.status_code} {r.text[:200]}{hint}")
        if i < len(waits):
            continue

    raise RuntimeError(str(last_err) if last_err else "Questrade token exchange failed")


class QTClient:
    def __init__(
        self,
        auth: QTAuth,
        max_retries: int = 5,
        backoff_base_s: float = 1.0,
        backoff_max_s: float = 60.0,
        rate_limit_sleep_s: float = 60.0,
        rate_limit_retries: int = 2,
    ):
        self.auth = auth
        self.base = auth.api_server.rstrip("/") + "/"
        self.h = {"Authorization": f"Bearer {auth.access_token}"}
        self.max_retries = max_retries
        self.backoff_base_s = backoff_base_s
        self.backoff_max_s = backoff_max_s
        self.rate_limit_sleep_s = rate_limit_sleep_s
        self.rate_limit_retries = rate_limit_retries
        self._symbol_cache: Dict[str, int] = {}
        self._load_symbol_cache()

    def _load_symbol_cache(self) -> None:
        if SYMBOL_CACHE_PATH.exists():
            try:
                self._symbol_cache = {
                    k.upper(): int(v) for k, v in json.loads(SYMBOL_CACHE_PATH.read_text()).items()
                }
            except Exception:
                self._symbol_cache = {}

    def _save_symbol_cache(self) -> None:
        try:
            SYMBOL_CACHE_PATH.write_text(json.dumps(self._symbol_cache, indent=2, sort_keys=True))
        except Exception:
            pass

    def _refresh_auth(self) -> None:
        new_auth = redeem_refresh_token(self.auth.refresh_token)
        self.auth = new_auth
        self.base = new_auth.api_server.rstrip("/") + "/"
        self.h = {"Authorization": f"Bearer {new_auth.access_token}"}
        try:
            set_env("QT_REFRESH_TOKEN", new_auth.refresh_token)
        except Exception:
            pass
        print("[questrade] WARN: auth refreshed after 401/403")

    def _request(self, method: str, path: str, *, params: Optional[dict] = None, json_payload: Optional[dict] = None, timeout: int = 30) -> dict:
        url = self.base + path.lstrip("/")
        attempt = 0
        rl_attempt = 0
        while True:
            try:
                _qt_rate_limit()
                r = requests.request(method, url, headers=self.h, params=params or {}, json=json_payload, timeout=timeout)
                r.raise_for_status()
                return r.json()
            except HTTPError as e:
                status = getattr(e.response, "status_code", None)
                if status in (401, 403):
                    self._refresh_auth()
                    continue
                if status == 429:
                    if rl_attempt >= self.rate_limit_retries:
                        raise
                    sleep_for = self.rate_limit_sleep_s * (rl_attempt + 1)
                    rl_attempt += 1
                    print(f"[questrade] WARN: rate limit hit (http_429). Sleep {sleep_for:.0f}s then retry {rl_attempt}/{self.rate_limit_retries}")
                    time.sleep(sleep_for)
                    continue
                attempt += 1
                if attempt > self.max_retries:
                    raise
                sleep_for = min(self.backoff_max_s, self.backoff_base_s * (2 ** (attempt - 1)))
                print(f"[questrade] WARN: request failed (http_{status}). Retry {attempt}/{self.max_retries} in {sleep_for:.1f}s")
                time.sleep(sleep_for)
            except RequestException as e:
                attempt += 1
                if attempt > self.max_retries:
                    raise
                sleep_for = min(self.backoff_max_s, self.backoff_base_s * (2 ** (attempt - 1)))
                print(f"[questrade] WARN: request failed ({e}). Retry {attempt}/{self.max_retries} in {sleep_for:.1f}s")
                time.sleep(sleep_for)

    def _get(self, path: str, params: Optional[dict] = None, timeout: int = 30) -> dict:
        return self._request("GET", path, params=params, timeout=timeout)

    def symbol_id(self, ticker: str) -> int:
        t = ticker.upper()
        if t in self._symbol_cache:
            return self._symbol_cache[t]
        j = self._get("v1/symbols/search", {"prefix": t})
        syms = j.get("symbols") or []
        sid = None
        for s in syms:
            if (s.get("symbol") or "").upper() == t:
                sid = int(s["symbolId"])
                break
        if sid is None and syms:
            sid = int(syms[0]["symbolId"])
        if sid is None:
            raise RuntimeError("symbol_not_found")
        self._symbol_cache[t] = sid
        self._save_symbol_cache()
        return sid

    def quote_spot(self, symbol_id: int) -> float:
        j = self._get("v1/markets/quotes", {"ids": str(symbol_id)})
        q = (j.get("quotes") or [{}])[0]
        spot = q.get("lastTradePrice")
        if spot is None:
            spot = q.get("bidPrice") or q.get("askPrice")
        if spot is None:
            raise RuntimeError("no_spot")
        return float(spot)

    def option_chain(self, symbol_id: int) -> list:
        j = self._get(f"v1/symbols/{symbol_id}/options")
        return j.get("optionChain") or []

    def _post(self, path: str, payload: dict, timeout: int = 45) -> dict:
        return self._request("POST", path, json_payload=payload, timeout=timeout)

    def option_quotes(self, option_ids: List[int]) -> List[dict]:
        """Fetch option quotes for a list of option symbolIds.

        IMPORTANT: Questrade returns 405 for GET on this endpoint. Must use POST.
        """
        if not option_ids:
            return []

        BATCH = 200
        out: List[dict] = []

        for i in range(0, len(option_ids), BATCH):
            batch = option_ids[i : i + BATCH]
            last_err: Optional[Exception] = None

            payloads = [
                {"optionIds": batch},
                {"ids": batch},
                {"filters": [{"optionIds": batch}]},
                {"filters": [{"ids": batch}]},
            ]

            j = None
            for payload in payloads:
                try:
                    j = self._post("v1/markets/quotes/options", payload, timeout=45)
                    break
                except Exception as e:
                    last_err = e
                    j = None

            if j is None:
                raise RuntimeError(str(last_err) if last_err else "no_option_quotes")

            out.extend(j.get("optionQuotes") or j.get("quotes") or [])

        return out


def pick_expiries(chain: list, max_expiries: int) -> List[dict]:
    def parse_exp(x: str) -> dt.datetime:
        return dt.datetime.fromisoformat(x.replace("Z", "+00:00"))

    expiries: List[dict] = []
    for e in chain:
        if "expiryDate" in e:
            expiries.append(e)
    expiries.sort(key=lambda e: parse_exp(e["expiryDate"]))
    return expiries[:max_expiries]


def extract_strikes_for_expiry(expiry_obj: dict) -> List[Tuple[float, Optional[int], Optional[int]]]:
    strikes: List[Tuple[float, Optional[int], Optional[int]]] = []
    for root in (expiry_obj.get("chainPerRoot") or []):
        for sp in (root.get("chainPerStrikePrice") or []):
            strike = float(sp["strikePrice"])
            c_id = sp.get("callSymbolId")
            p_id = sp.get("putSymbolId")
            strikes.append((strike, int(c_id) if c_id else None, int(p_id) if p_id else None))
    strikes.sort(key=lambda x: x[0])
    return strikes


def select_near_strikes(
    strikes: List[Tuple[float, Optional[int], Optional[int]]],
    spot: float,
    near_pct: float,
    max_strikes_each_side: int,
) -> List[Tuple[float, Optional[int], Optional[int]]]:
    lo = spot * (1.0 - near_pct)
    hi = spot * (1.0 + near_pct)
    within = [x for x in strikes if lo <= x[0] <= hi]
    if within:
        below = [x for x in within if x[0] <= spot]
        above = [x for x in within if x[0] > spot]
        below = below[-max_strikes_each_side:]
        above = above[:max_strikes_each_side]
        return below + above

    strikes_sorted = sorted(strikes, key=lambda x: abs(x[0] - spot))
    pick = strikes_sorted[: max_strikes_each_side * 2]
    pick.sort(key=lambda x: x[0])
    return pick


def safe_float(x: Any, default: float = 0.0) -> float:
    try:
        if x is None:
            return default
        return float(x)
    except Exception:
        return default


def compute_metrics(quotes: List[dict], spot: float) -> Dict[str, Any]:
    call_oi = 0.0
    put_oi = 0.0
    call_vol = 0.0
    put_vol = 0.0
    call_wall = 0.0
    put_wall = 0.0

    call_by_strike: Dict[float, float] = {}
    put_by_strike: Dict[float, float] = {}

    import re
    import math

    def parse_cp_strike(q: dict) -> tuple[str, float]:
        sym = (q.get("symbol") or "").upper()
        m = re.search(r"([CP])(\d+(?:\.\d+)?)$", sym)
        if not m:
            return "", 0.0
        return m.group(1), float(m.group(2))

    for q in quotes:
        cp = (q.get("optionType") or q.get("cp") or "").upper()
        strike = safe_float(q.get("strikePrice") or q.get("strike") or None, default=0.0)

        if (not cp) or strike == 0.0:
            cp2, strike2 = parse_cp_strike(q)
            if not cp:
                cp = cp2
            if strike == 0.0:
                strike = strike2

        oi = safe_float(q.get("openInterest"), 0.0)
        vol = safe_float(q.get("volume"), 0.0)

        if cp.startswith("C"):
            call_oi += oi
            call_vol += vol
            call_by_strike[strike] = call_by_strike.get(strike, 0.0) + oi
        elif cp.startswith("P"):
            put_oi += oi
            put_vol += vol
            put_by_strike[strike] = put_by_strike.get(strike, 0.0) + oi

    if call_by_strike:
        call_wall = max(call_by_strike.values())
    if put_by_strike:
        put_wall = max(put_by_strike.values())

    oi_total = call_oi + put_oi
    vol_total = call_vol + put_vol

    cp_ratio = (call_oi + 1.0) / (put_oi + 1.0)

    # bounded imbalance in [0, 1]
    imbalance = 0.0
    if oi_total > 0:
        imbalance = abs(call_oi - put_oi) / (oi_total + 1.0)

    # bounded concentration in [0, 1]
    conc = 0.0
    if oi_total > 0:
        conc = max(call_wall, put_wall) / (oi_total + 1.0)

    # quant-safe score: size (OI, vol) + imbalance + concentration
    size_oi = math.log1p(oi_total)
    size_vol = math.log1p(vol_total)

    # Base score rewards directionality (imbalance)
    base_score = (size_oi * (1.0 + 0.75 * size_vol)) * (1.0 + 0.75 * imbalance) * (1.0 + 0.50 * conc)

    # Balance Haircut:
    # We want to punish extreme one-sidedness (imbalance ~ 1.0) unless volume is massive.
    # balance = 1.0 means perfectly balanced (50/50). balance = 0.0 means 100/0.
    balance = 1.0 - imbalance
    balance_factor = 0.6 + (0.4 * balance)

    score = base_score * balance_factor

    if cp_ratio >= 1.3:
        direction = "bull"
    elif cp_ratio <= 0.77:
        direction = "bear"
    else:
        direction = "neutral"

    return {
        "spot": spot,
        "call_oi_near": call_oi,
        "put_oi_near": put_oi,
        "call_vol_near": call_vol,
        "put_vol_near": put_vol,
        "call_put_oi_ratio": cp_ratio,
        "wall_concentration": conc,
        "call_wall_near": call_wall,
        "put_wall_near": put_wall,
        "imbalance_near": imbalance,
        "prefilter_score": score,
        "direction_hint": direction,
        "total_oi_near": call_oi + put_oi,
        "total_vol_near": call_vol + put_vol,
    }


# -------------------------
# Main
# -------------------------

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default="today", help="YYYY-MM-DD or 'today'")
    ap.add_argument(
        "--universe",
        default=str(MD_OPTIONABLE_PARQUET),
        help="Universe file path (default: market_data/processed/tickers/md_optionable_questrade.parquet)",
    )
    ap.add_argument("--manual", default=str(CONFIG_DIR / "tickers.txt"), help="Manual tickers file path (default: config/tickers.txt)")
    ap.add_argument(
        "--mode",
        choices=["both", "universe", "manual"],
        default="both",
        help="Input set: both=universe+manual, universe=universe only, manual=manual only",
    )
    ap.add_argument("--max-expiries", type=int, default=2, help="Number of expiries to use in prefilter (cheap)")
    ap.add_argument("--near-pct", type=float, default=0.05, help="Near-the-money strike band (+/- pct of spot)")
    ap.add_argument("--max-strikes-each-side", type=int, default=8, help="Cap strikes below/above spot per expiry")
    ap.add_argument("--top-n", type=int, default=300, help="Max candidates to output")
    ap.add_argument("--min-oi", type=float, default=500.0, help="Minimum total near-spot OI to consider")
    ap.add_argument("--min-option-ids", type=int, default=20, help="Minimum optionIds_used (slice size) to be eligible")
    ap.add_argument("--min-side-oi", type=float, default=200.0, help="Minimum OI on the smaller side (min(call_oi_near, put_oi_near))")
    ap.add_argument("--min-total-vol", type=float, default=50.0, help="Minimum total near-spot option volume to be eligible")
    ap.add_argument("--allow-zero-vol", action="store_true", help="If set, do not require min total volume (weekends/holidays)")
    ap.add_argument(
        "--one-sided-oi-mult",
        type=float,
        default=3.0,
        help="One-sided override: allow min_side_oi to fail if total_oi_near >= one_sided_oi_mult * min_oi",
    )
    ap.add_argument(
        "--one-sided-vol-mult",
        type=float,
        default=3.0,
        help="One-sided override: require total_vol_near >= one_sided_vol_mult * min_total_vol (ignored if --allow-zero-vol)",
    )
    ap.add_argument("--sleep", type=float, default=0.05, help="Sleep between tickers (rate limiting)")
    ap.add_argument("--workers", type=int, default=int(os.getenv("QM_WORKERS", "2")), help="Parallel workers for ticker processing")
    ap.add_argument("--max-retries", type=int, default=5, help="Max retries for provider calls")
    ap.add_argument("--backoff-base-s", type=float, default=1.0, help="Initial backoff in seconds")
    ap.add_argument("--backoff-max-s", type=float, default=60.0, help="Max backoff in seconds")
    ap.add_argument("--rate-limit-sleep-s", type=float, default=60.0, help="Sleep on HTTP 429 before retry (seconds)")
    ap.add_argument("--rate-limit-retries", type=int, default=2, help="Retries on HTTP 429")
    ap.add_argument("--limit", type=int, default=0, help="Limit number of tickers scanned (0 = no limit). Useful for testing.")
    ap.add_argument("--sample", type=int, default=0, help="Randomly sample N tickers from the input set (0 = no sampling). Useful for testing.")
    ap.add_argument("--flush-every", type=int, default=100, help="Write partial outputs every N tickers (and on CTRL+C).")
    args = ap.parse_args()

    day = iso_date(args.date)

    universe_path = Path(args.universe)
    manual_path = Path(args.manual)

    if universe_path.suffix.lower() == ".parquet":
        universe = read_optionable_parquet(universe_path) if universe_path.exists() else []
    else:
        universe = read_lines(universe_path) if universe_path.exists() else []
    manual = read_lines(manual_path) if manual_path.exists() else []

    if args.mode == "universe":
        tickers = sorted(set(universe))
    elif args.mode == "manual":
        tickers = sorted(set(manual))
    else:
        tickers = sorted(set(universe).union(manual))

    if not tickers:
        raise RuntimeError(
            f"No tickers found for mode='{args.mode}'. Check {universe_path} and/or {manual_path}."
        )

    if args.sample and args.sample > 0 and args.sample < len(tickers):
        import random
        random.seed(f"{day}:{os.getpid()}")
        tickers = sorted(random.sample(tickers, args.sample))

    if args.limit and args.limit > 0:
        tickers = tickers[: args.limit]

    refresh = load_refresh_token()
    auth = redeem_refresh_token(refresh)
    print(f"[questrade] auth ok api_server={auth.api_server}")

    try:
        set_env("QT_REFRESH_TOKEN", auth.refresh_token)
    except Exception:
        pass

    # Thread-local clients for parallel runs
    _tls = threading.local()
    _auth = auth

    def _client() -> QTClient:
        c = getattr(_tls, "client", None)
        if c is None:
            c = QTClient(
                _auth,
                max_retries=args.max_retries,
                backoff_base_s=args.backoff_base_s,
                backoff_max_s=args.backoff_max_s,
                rate_limit_sleep_s=args.rate_limit_sleep_s,
                rate_limit_retries=args.rate_limit_retries,
            )
            _tls.client = c
        return c

    rows_all: List[Dict[str, Any]] = []
    failed: List[Dict[str, str]] = []

    day_dir = OUT_DIR / day
    day_dir.mkdir(parents=True, exist_ok=True)

    run_ts = dt.datetime.now().strftime("%H%M%S")
    run_dir = day_dir / run_ts
    run_dir.mkdir(parents=True, exist_ok=True)

    import csv

    cols = [
        "date",
        "ticker",
        "symbolId",
        "spot",
        "call_oi_near",
        "put_oi_near",
        "call_vol_near",
        "put_vol_near",
        "call_put_oi_ratio",
        "wall_concentration",
        "call_wall_near",
        "put_wall_near",
        "imbalance_near",
        "prefilter_score",
        "direction_hint",
        "expiries_used",
        "optionIds_used",
        "total_oi_near",
        "total_vol_near",
        "is_candidate",
    ]

    out_csv = run_dir / "candidates.csv"
    out_scan_csv = run_dir / "scan.csv"
    out_txt = run_dir / "candidates.txt"
    manifest = run_dir / "manifest.json"
    failed_json = run_dir / "failed.json"
    failed_txt = run_dir / "failed.txt"

    def _write_scan_and_candidates(interrupted: bool = False, last_ticker: str = "") -> None:
        rows_all.sort(key=lambda r: float(r.get("prefilter_score", 0.0)), reverse=True)
        candidates_local = [r for r in rows_all if r.get("is_candidate")]
        candidates_local.sort(key=lambda r: float(r.get("prefilter_score", 0.0)), reverse=True)
        candidates_local = candidates_local[: max(args.top_n, 0)]

        with out_scan_csv.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            for r in rows_all:
                w.writerow({k: r.get(k) for k in cols})

        with out_csv.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            for r in candidates_local:
                w.writerow({k: r.get(k) for k in cols})

        if candidates_local:
            out_txt.write_text("\n".join(r["ticker"] for r in candidates_local) + "\n")
        else:
            out_txt.write_text("")

        manifest.write_text(
            json.dumps(
                {
                    "date": day,
                    "run_ts": run_ts,
                    "run_dir": str(run_dir),
                    "universe_file": str(Path(args.universe)),
                    "manual_file": str(Path(args.manual)),
                    "mode": args.mode,
                    "tickers_scanned": len(tickers),
                    "tickers_succeeded": len(rows_all),
                    "candidates_written": len(candidates_local),
                    "failed": failed[:5000],
                    "interrupted": bool(interrupted),
                    "last_ticker": last_ticker,
                    "params": {
                        "max_expiries": args.max_expiries,
                        "near_pct": args.near_pct,
                        "max_strikes_each_side": args.max_strikes_each_side,
                        "top_n": args.top_n,
                        "min_oi": args.min_oi,
                        "min_option_ids": args.min_option_ids,
                        "min_side_oi": args.min_side_oi,
                        "min_total_vol": args.min_total_vol,
                        "allow_zero_vol": bool(args.allow_zero_vol),
                        "one_sided_oi_mult": args.one_sided_oi_mult,
                        "one_sided_vol_mult": args.one_sided_vol_mult,
                        "sleep": args.sleep,
                        "max_retries": args.max_retries,
                        "backoff_base_s": args.backoff_base_s,
                        "backoff_max_s": args.backoff_max_s,
                        "rate_limit_sleep_s": args.rate_limit_sleep_s,
                        "rate_limit_retries": args.rate_limit_retries,
                        "limit": args.limit,
                        "sample": args.sample,
                        "flush_every": args.flush_every,
                    },
                },
                indent=2,
            )
            + "\n"
        )
        try:
            failed_json.write_text(json.dumps(failed, indent=2) + "\n")
        except Exception:
            pass
        try:
            failed_txt.write_text("\n".join(f"{f.get('ticker','')}\t{f.get('error','')}" for f in failed) + "\n")
        except Exception:
            pass

    try:
        lock = threading.Lock()

        def _process_ticker(t: str) -> Tuple[Optional[Dict[str, Any]], Optional[dict]]:
            try:
                qt = _client()
                sid = qt.symbol_id(t)
                spot = qt.quote_spot(sid)
                chain = qt.option_chain(sid)
                if not chain:
                    raise RuntimeError("no_options_chain")

                expiries = pick_expiries(chain, args.max_expiries)
                option_ids: List[int] = []

                used_exp = 0
                for e in expiries:
                    strikes = extract_strikes_for_expiry(e)
                    if not strikes:
                        continue
                    near = select_near_strikes(strikes, spot, args.near_pct, args.max_strikes_each_side)
                    for _, c_id, p_id in near:
                        if c_id:
                            option_ids.append(c_id)
                        if p_id:
                            option_ids.append(p_id)
                    used_exp += 1

                option_ids = sorted(set(option_ids))
                if not option_ids:
                    raise RuntimeError("no_option_ids")

                quotes = qt.option_quotes(option_ids)
                if not quotes:
                    raise RuntimeError("no_option_quotes")

                m = compute_metrics(quotes, spot)
                m.update(
                    {
                        "date": day,
                        "ticker": t,
                        "symbolId": sid,
                        "expiries_used": used_exp,
                        "optionIds_used": len(option_ids),
                    }
                )

                total_oi = float(m.get("total_oi_near", 0.0))
                total_vol = float(m.get("total_vol_near", 0.0))
                option_ids_used = int(m.get("optionIds_used", 0))
                call_oi = float(m.get("call_oi_near", 0.0))
                put_oi = float(m.get("put_oi_near", 0.0))
                min_side_oi = min(call_oi, put_oi)

                vol_ok = True if args.allow_zero_vol else (total_vol >= args.min_total_vol)

                # One-sided override: keep rare, real one-sided builds only if they are large enough
                # and (unless allow_zero_vol) have confirming volume.
                one_sided_oi_ok = total_oi >= (args.one_sided_oi_mult * args.min_oi)
                one_sided_vol_ok = True if args.allow_zero_vol else (total_vol >= (args.one_sided_vol_mult * args.min_total_vol))
                one_sided_override = one_sided_oi_ok and one_sided_vol_ok

                m["is_candidate"] = bool(
                    (total_oi >= args.min_oi)
                    and (option_ids_used >= args.min_option_ids)
                    and vol_ok
                    and ((min_side_oi >= args.min_side_oi) or one_sided_override)
                )
                return m, None

            except Exception as e:
                return None, {"ticker": t, "error": str(e)[:160]}

        if args.workers and args.workers > 1:
            with ThreadPoolExecutor(max_workers=int(args.workers)) as ex:
                futures = []
                for t in tickers:
                    futures.append(ex.submit(_process_ticker, t))
                    if args.sleep:
                        time.sleep(args.sleep)
                for i, f in enumerate(as_completed(futures), start=1):
                    m, err = f.result()
                    if m is not None:
                        with lock:
                            rows_all.append(m)
                    if err is not None:
                        with lock:
                            failed.append(err)
                    if args.flush_every and args.flush_every > 0 and (i % args.flush_every == 0):
                        _write_scan_and_candidates(interrupted=False, last_ticker="")
        else:
            for i, t in enumerate(tickers, start=1):
                m, err = _process_ticker(t)
                if m is not None:
                    rows_all.append(m)
                if err is not None:
                    failed.append(err)
                if args.sleep:
                    time.sleep(args.sleep)
                if args.flush_every and args.flush_every > 0 and (i % args.flush_every == 0):
                    _write_scan_and_candidates(interrupted=False, last_ticker=t)

    except KeyboardInterrupt:
        print("\n[prefilter] interrupted by user (CTRL+C). Writing partial outputs...", file=sys.stderr)
        _write_scan_and_candidates(interrupted=True, last_ticker=t if "t" in locals() else "")
        print(f"[prefilter] partial outputs -> {run_dir}")
        return 130

    _write_scan_and_candidates(interrupted=False, last_ticker=tickers[-1] if tickers else "")

    print(
        f"[prefilter] mode={args.mode} scanned={len(tickers)} succeeded={len(rows_all)} candidates="
        f"{sum(1 for r in rows_all if r.get('is_candidate'))} failed={len(failed)} -> {run_dir}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
