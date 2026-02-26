

#!/usr/bin/env python3
"""wl_00a_build_universe.py

Build a US ticker universe file for WhiteLotus.

Why this exists
- `config/tickers.txt` is your manual watchlist.
- `config/universe.txt` is the big scan list.
- `config/candidates.txt` (later) can be union(manual + universe) or any curated subset.

Data sources (public)
- NasdaqTrader symbol directories (listed + other-listed). These are free to download.
- OR a prebuilt master universe (e.g., market_data trading universe).

Optional (slow) validation
- You can optionally verify "optionable" tickers by probing Questrade option-chain endpoint.
  This requires QT_REFRESH_TOKEN to be set in the repo-root .env.

Output
- A newline-delimited txt file of tickers, uppercased, one per line.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import sys
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Optional, Set, Tuple

import requests
import pandas as pd
from requests.exceptions import RequestException


class QTAuthError(RuntimeError):
    pass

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


NASDAQ_LISTED_URL = "https://nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt"
OTHER_LISTED_URL = "https://nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"


_TICKER_RE = re.compile(r"^[A-Z0-9\.\-]{1,10}$")


def _qt_rate_limit() -> None:
    if limiter_from_env is None:
        return
    limiter = limiter_from_env("questrade")
    if limiter is not None:
        limiter.acquire()


def _today_str() -> str:
    return dt.date.today().isoformat()


def _read_text_lines(p: Path) -> List[str]:
    if not p.exists():
        return []
    return [ln.strip() for ln in p.read_text().splitlines() if ln.strip()]


def _write_lines_atomic(path: Path, lines: Iterable[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text("\n".join(lines) + "\n")
    tmp.replace(path)


def _download_text(url: str, timeout: int = 30) -> str:
    r = requests.get(url, timeout=timeout)
    r.raise_for_status()
    return r.text


def _parse_nasdaq_listed(txt: str) -> Set[str]:
    # Format: Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares
    # Last line starts with 'File Creation Time:'
    out: Set[str] = set()
    for line in txt.splitlines():
        if not line or line.startswith("Symbol|"):
            continue
        if line.startswith("File Creation Time"):
            break
        parts = line.split("|")
        if not parts:
            continue
        sym = parts[0].strip().upper()
        if _TICKER_RE.match(sym):
            out.add(sym)
    return out


def _parse_other_listed(txt: str) -> Set[str]:
    # Format: ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol
    # Last line starts with 'File Creation Time:'
    out: Set[str] = set()
    for line in txt.splitlines():
        if not line or line.startswith("ACT Symbol|"):
            continue
        if line.startswith("File Creation Time"):
            break
        parts = line.split("|")
        if not parts:
            continue
        sym = parts[0].strip().upper()
        if _TICKER_RE.match(sym):
            out.add(sym)
    return out


def build_universe(include_manual: Optional[Path] = None) -> List[str]:
    """Build a raw US-listed universe from NasdaqTrader directories."""
    nasdaq = _parse_nasdaq_listed(_download_text(NASDAQ_LISTED_URL))
    other = _parse_other_listed(_download_text(OTHER_LISTED_URL))

    all_syms = set().union(nasdaq, other)

    # Clean up: drop obvious non-common tickers that break many APIs.
    # Keep '.' and '-' for now because Questrade uses them (e.g., BRK.B).
    # We remove tickers with too many dots (rare, often malformed).
    cleaned: Set[str] = set()
    for s in all_syms:
        if s.count(".") > 1:
            continue
        cleaned.add(s)

    if include_manual and include_manual.exists():
        cleaned |= {t.strip().upper() for t in _read_text_lines(include_manual)}

    return sorted(cleaned)


def build_universe_from_master(path: Path, include_manual: Optional[Path] = None) -> List[str]:
    """Build universe from a master parquet or CSV with a `ticker` column."""
    if not path.exists():
        raise FileNotFoundError(f"Master universe not found: {path}")
    if path.suffix.lower() == ".parquet":
        df = pd.read_parquet(path)
    else:
        df = pd.read_csv(path)
    if "ticker" not in df.columns:
        raise ValueError(f"Master universe missing 'ticker' column: {path}")
    tickers = [str(t).strip().upper() for t in df["ticker"].tolist()]
    tickers = [t for t in tickers if t and t != "NAN"]
    out = set(tickers)
    if include_manual and include_manual.exists():
        out |= {t.strip().upper() for t in _read_text_lines(include_manual)}
    return sorted(out)


# ----------------------------
# Optional Questrade validation
# ----------------------------

@dataclass
class QTAuth:
    api_server: str
    access_token: str
    refresh_token: str


def _redeem_refresh_token(refresh_token: str) -> QTAuth:
    url = "https://login.questrade.com/oauth2/token"
    params = {"grant_type": "refresh_token", "refresh_token": refresh_token}
    _qt_rate_limit()
    r = requests.get(url, params=params, timeout=20)
    if r.status_code != 200:
        raise RuntimeError(f"Questrade token exchange failed: {r.status_code} {r.text[:200]}")
    j = r.json()
    return QTAuth(api_server=j["api_server"], access_token=j["access_token"], refresh_token=j["refresh_token"])


def _qt_headers(auth: QTAuth) -> dict:
    return {"Authorization": f"Bearer {auth.access_token}"}


def _qt_get_json(auth: QTAuth, url: str, params: Optional[dict] = None, timeout: int = 20) -> Optional[dict]:
    _qt_rate_limit()
    r = requests.get(url, params=params or {}, headers=_qt_headers(auth), timeout=timeout)
    if r.status_code in (401, 403):
        raise QTAuthError(f"Questrade auth failed: {r.status_code}")
    if r.status_code in (429, 500, 502, 503, 504):
        raise RequestException(f"Questrade transient error: {r.status_code}")
    if r.status_code != 200:
        return None
    return r.json()


def _qt_symbol_id(auth: QTAuth, ticker: str) -> Optional[int]:
    # Search can return multiple matches (e.g., AAPL and AAPL.TO). Prefer exact match.
    url = f"{auth.api_server}v1/symbols/search"
    j = _qt_get_json(auth, url, params={"prefix": ticker})
    if not j:
        return None
    for s in j.get("symbols", []):
        if s.get("symbol", "").upper() == ticker.upper():
            return int(s.get("symbolId"))
    return None


def _qt_has_options_chain(auth: QTAuth, symbol_id: int) -> bool:
    url = f"{auth.api_server}v1/symbols/{symbol_id}/options"
    j = _qt_get_json(auth, url)
    if not j:
        return False
    chain = j.get("optionChain")
    return bool(chain)


def filter_optionable_with_questrade(
    tickers: List[str],
    refresh_token: str,
    cache_refresh_token_path: Optional[Path] = None,
    max_check: Optional[int] = None,
    sleep_s: float = 0.15,
    max_retries: int = 5,
    backoff_base_s: float = 5.0,
    backoff_max_s: float = 600.0,
    progress_path: Optional[Path] = None,
    progress_every: int = 250,
    failed_path: Optional[Path] = None,
) -> Tuple[List[str], List[str]]:
    """Return (ok_optionable, failed_or_unknown).

    Notes
    - This is intentionally conservative: if Questrade errors, we classify as failed/unknown.
    - Checking thousands of tickers can take a long time. Use --max-check for incremental runs.
    """
    auth = _redeem_refresh_token(refresh_token)

    # Persist rotated refresh token to repo-root .env if asked.
    if cache_refresh_token_path is not None:
        try:
            set_env("QT_REFRESH_TOKEN", auth.refresh_token)
        except Exception:
            pass

    ok: List[str] = []
    bad: List[str] = []

    n = len(tickers) if max_check is None else min(len(tickers), max_check)
    def _with_retry(fn, *args, **kwargs):
        attempt = 0
        while True:
            try:
                return fn(*args, **kwargs)
            except QTAuthError:
                # Refresh access token and retry immediately.
                new_auth = _redeem_refresh_token(auth.refresh_token)
                auth.api_server = new_auth.api_server
                auth.access_token = new_auth.access_token
                auth.refresh_token = new_auth.refresh_token
                try:
                    set_env("QT_REFRESH_TOKEN", new_auth.refresh_token)
                except Exception:
                    pass
                print("[questrade] WARN: auth refreshed after 401/403")
            except RequestException as e:
                attempt += 1
                if attempt > max_retries:
                    raise
                # Exponential backoff with cap
                sleep_for = min(backoff_max_s, backoff_base_s * (2 ** (attempt - 1)))
                print(f"[questrade] WARN: request failed ({e}). Retry {attempt}/{max_retries} in {sleep_for:.1f}s")
                time.sleep(sleep_for)

    def _flush_progress() -> None:
        if progress_path:
            try:
                progress_path.parent.mkdir(parents=True, exist_ok=True)
                progress_path.write_text("\n".join(sorted(set(ok))) + "\n")
            except Exception:
                pass

        if failed_path:
            try:
                failed_path.parent.mkdir(parents=True, exist_ok=True)
                failed_path.write_text("\n".join(sorted(set(bad))) + "\n")
            except Exception:
                pass

    try:
        for i, t in enumerate(tickers[:n], 1):
            try:
                sid = _with_retry(_qt_symbol_id, auth, t)
                if sid is None:
                    bad.append(t)
                else:
                    has = _with_retry(_qt_has_options_chain, auth, sid)
                    (ok if has else bad).append(t)
            except RequestException as e:
                print(f"[questrade] ERROR: {t} failed after retries: {e}")
                bad.append(t)
            if sleep_s:
                time.sleep(sleep_s)
            if i % 250 == 0:
                print(f"[questrade] checked {i}/{n}")
            if progress_path and progress_every > 0 and i % progress_every == 0:
                _flush_progress()
    except KeyboardInterrupt:
        print("\n[questrade] WARN: interrupted, flushing progress.")
        _flush_progress()
        raise

    # If we limited checks, keep untested in bad/unknown.
    if n < len(tickers):
        bad.extend(tickers[n:])

    _flush_progress()
    return ok, bad


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="WhiteLotus/config/universe.txt", help="Output universe file path")
    ap.add_argument(
        "--master-universe",
        default="",
        help="Optional master universe file (parquet/csv with `ticker` column). If set, bypass NasdaqTrader download.",
    )
    ap.add_argument(
        "--include-manual",
        default="WhiteLotus/config/tickers.txt",
        help="Optional manual tickers file to union into universe",
    )
    ap.add_argument(
        "--no-include-manual",
        action="store_true",
        help="Do not union manual tickers into universe",
    )
    ap.add_argument(
        "--validate-optionable",
        choices=["none", "questrade"],
        default="none",
        help="Optional: filter to optionable tickers using a provider",
    )
    ap.add_argument(
        "--max-check",
        type=int,
        default=None,
        help="If validating, limit number of tickers checked this run (incremental workflows)",
    )
    ap.add_argument("--sleep", type=float, default=0.15, help="Sleep between provider calls when validating")
    ap.add_argument("--max-retries", type=int, default=3, help="Max retries per request on network errors")
    ap.add_argument("--backoff-base-s", type=float, default=1.0, help="Initial backoff in seconds")
    ap.add_argument("--backoff-max-s", type=float, default=1.0, help="Max backoff in seconds")
    ap.add_argument("--resume", action="store_true", help="Skip tickers already written to --out (default: on)")
    ap.add_argument("--no-resume", dest="resume", action="store_false", help="Disable resume behavior")
    ap.set_defaults(resume=True)
    ap.add_argument(
        "--save-unknown",
        default=None,
        help="If validating, write unknown/failed tickers to this path (txt)",
    )
    ap.add_argument(
        "--failed-log",
        default=str(Path("market_data/logs/md_optionable_questrade_failed.txt")),
        help="Write failed/unknown tickers here and skip them on resume",
    )
    # Removed --stamp argument and logic

    args = ap.parse_args()

    out_path = Path(args.out)
    manual_path = None if args.no_include_manual else Path(args.include_manual)

    if str(args.master_universe).strip():
        universe = build_universe_from_master(Path(args.master_universe), include_manual=manual_path)
    else:
        universe = build_universe(include_manual=manual_path)

    if args.validate_optionable == "questrade":
        refresh = require_env("QT_REFRESH_TOKEN")

        existing: set[str] = set()
        failed_log_path = Path(args.failed_log) if args.failed_log else None
        failed_set: set[str] = set()
        if failed_log_path and failed_log_path.exists():
            try:
                failed_set = {
                    ln.strip().upper()
                    for ln in failed_log_path.read_text().splitlines()
                    if ln.strip()
                }
            except Exception:
                failed_set = set()
        if args.resume and out_path.exists():
            try:
                if out_path.suffix.lower() == ".parquet":
                    df_existing = pd.read_parquet(out_path)
                    if "ticker" in df_existing.columns:
                        existing = {str(t).strip().upper() for t in df_existing["ticker"].dropna().tolist() if str(t).strip()}
                else:
                    existing = {ln.strip().upper() for ln in out_path.read_text().splitlines() if ln.strip()}
                universe = [t for t in universe if t not in existing]
                print(f"[questrade] resume: skipping {len(existing)} already in {out_path}")
            except Exception:
                pass

        progress_path = out_path
        if out_path.suffix.lower() == ".parquet":
            progress_path = out_path.with_suffix(".txt")

        # Skip any tickers already marked failed/unknown
        if failed_set:
            universe = [t for t in universe if t not in failed_set]
            print(f"[questrade] skipping {len(failed_set)} previously failed tickers from {failed_log_path}")

        ok, bad = filter_optionable_with_questrade(
            universe,
            refresh_token=refresh,
            cache_refresh_token_path=Path("WhiteLotus/config/questrade_refresh_token.txt"),
            max_check=args.max_check,
            sleep_s=args.sleep,
            max_retries=args.max_retries,
            backoff_base_s=args.backoff_base_s,
            backoff_max_s=args.backoff_max_s,
            progress_path=progress_path,
            progress_every=250,
            failed_path=failed_log_path,
        )
        if existing:
            universe = sorted(set(existing) | set(ok))
        else:
            universe = ok

        if args.save_unknown:
            _write_lines_atomic(Path(args.save_unknown), sorted(set(bad)))

        print(f"[universe] optionable via questrade: {len(ok)}")
        if args.max_check is not None and args.max_check < (len(ok) + len(bad)):
            print("[universe] NOTE: --max-check used, remainder classified as unknown for now")

    if out_path.suffix.lower() == ".parquet":
        out_path.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame({"ticker": universe}).to_parquet(out_path, index=False)
        print(f"[universe] wrote {len(universe)} tickers -> {out_path}")
    else:
        _write_lines_atomic(out_path, universe)
        print(f"[universe] wrote {len(universe)} tickers -> {out_path}")

    # Stamp logic removed

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
