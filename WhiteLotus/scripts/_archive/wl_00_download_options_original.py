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
  - legacy: data/whitelotus_candidates/YYYY-MM-DD/candidates.txt
  - runs:   data/whitelotus_candidates/YYYY-MM-DD/HHMMSS/candidates.txt

You build "history" by running this every day.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
import shutil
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
if load_env is not None:
    load_env()


REPO_ROOT = Path(__file__).resolve().parents[2]
ROOT = Path(__file__).resolve().parents[1]  # WhiteLotus/
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"
MARKET_DATA_DIR = REPO_ROOT / "market_data"

DEFAULT_TICKERS_FILE = CONFIG_DIR / "tickers.txt"
CANDIDATES_DIR = DATA_DIR / "whitelotus_candidates"
RAW_DIR = MARKET_DATA_DIR / "raw" / "options" / "questrade"
PROCESSED_DIR = MARKET_DATA_DIR / "processed" / "options" / "questrade"
LOCAL_RAW_DIR = DATA_DIR / "options_raw" / "questrade"
LOCAL_PROCESSED_DIR = DATA_DIR / "options_processed" / "questrade"


LOGIN_URL = "https://login.questrade.com/oauth2/token"


def _qt_rate_limit() -> None:
    if limiter_from_env is None:
        return
    limiter = limiter_from_env("questrade")
    if limiter is not None:
        limiter.acquire()


def _latest_candidates_file_for_date(asof: str) -> Path:
    """Return the latest candidates.txt under data/whitelotus_candidates/<DATE>/.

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
    """Copy local WhiteLotus cache into market_data if missing."""
    copied = False
    local_parquet = LOCAL_PROCESSED_DIR / f"options_{d.isoformat()}.parquet"
    local_manifest = LOCAL_PROCESSED_DIR / f"manifest_{d.isoformat()}.json"
    dest_parquet = _processed_path_for_date(d)
    dest_manifest = _manifest_path_for_date(d)

    if local_parquet.exists() and not dest_parquet.exists():
        dest_parquet.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(local_parquet, dest_parquet)
        copied = True
    if local_manifest.exists() and not dest_manifest.exists():
        dest_manifest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(local_manifest, dest_manifest)
        copied = True
    return copied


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
        _qt_rate_limit()
        r = requests.get(
            LOGIN_URL,
            params={"grant_type": "refresh_token", "refresh_token": refresh_token},
            timeout=30,
        )
    if r.status_code != 200:
        # Questrade sometimes returns non-JSON bodies; expose them for debugging.
        raise RuntimeError(
            f"Questrade token exchange failed: {r.status_code} {r.text.strip()}"
        )

    j = r.json()
    return QuestradeSession(
        api_server=j["api_server"].rstrip("/") + "/",
        access_token=j["access_token"],
        refresh_token=j["refresh_token"],
        expires_in=int(j.get("expires_in", 0)),
    )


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
                    }
                if put_id:
                    opt_map[int(put_id)] = {
                        "ticker": ticker,
                        "expiry": expiry,
                        "strike": float(strike),
                        "cp": "P",
                        "optionRoot": root,
                        "symbolId": int(put_id),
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
                "bid": q.get("bidPrice"),
                "ask": q.get("askPrice"),
                "last": q.get("lastTradePrice"),
                "volume": q.get("volume"),
                "openInterest": q.get("openInterest"),
                "iv": q.get("volatility"),
                "delta": q.get("delta"),
                "gamma": q.get("gamma"),
                "theta": q.get("theta"),
                "vega": q.get("vega"),
                "rho": q.get("rho"),
                "delay": q.get("delay"),
            }
        )
    df = pd.DataFrame(rows)
    if not df.empty:
        # enforce dtypes lightly
        for c in ["bid", "ask", "last", "strike", "iv", "delta", "gamma", "theta", "vega", "rho"]:
            if c in df.columns:
                df[c] = pd.to_numeric(df[c], errors="coerce")
        for c in ["volume", "openInterest", "symbolId", "delay"]:
            if c in df.columns:
                df[c] = pd.to_numeric(df[c], errors="coerce").astype("Int64")
    return df


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--source", default="questrade", choices=["questrade"])
    p.add_argument(
        "--tickers-file",
        default=str(DEFAULT_TICKERS_FILE),
        help="Path to a ticker list (one per line). Default: config/tickers.txt",
    )
    p.add_argument(
        "--use-candidates",
        action="store_true",
        help="Use the daily candidates list produced by wl_00b_prefilter_universe.py: data/whitelotus_candidates/YYYY-MM-DD/candidates.txt",
    )
    p.add_argument(
        "--use-candidates-latest",
        action="store_true",
        help="Use the latest candidates run for the date. Looks for data/whitelotus_candidates/YYYY-MM-DD/HHMMSS/candidates.txt; falls back to legacy YYYY-MM-DD/candidates.txt",
    )
    p.add_argument("--date", default="today", help="YYYY-MM-DD or 'today'")
    p.add_argument(
        "--refresh-days",
        type=int,
        default=1,
        help="Refresh window in calendar days. If >0, re-download the last N days and fill missing days up to --date.",
    )
    p.add_argument("--max-expiries", type=int, default=8)
    p.add_argument("--pct-band", type=float, default=0.60, help="Strike band around spot, eg 0.60 = +/-60%")
    p.add_argument("--max-filters-per-post", type=int, default=20)
    p.add_argument("--sleep", type=float, default=0.25, help="Sleep between POSTs to be polite")
    p.add_argument("--raw", action="store_true", help="Also write raw JSON per ticker")
    p.add_argument(
        "--raw-layout",
        default="ticker",
        choices=["ticker", "date"],
        help="Raw JSON layout: 'ticker' writes market_data/raw/options/questrade/<TICKER>/<YYYY-MM-DD>.json, 'date' writes market_data/raw/options/questrade/<YYYY-MM-DD>/<TICKER>.json",
    )
    p.add_argument(
        "--overwrite-raw",
        action="store_true",
        help="Overwrite existing raw JSON file for the same ticker/date if it already exists",
    )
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

    if args.use_candidates or args.use_candidates_latest:
        if args.use_candidates_latest:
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

    refresh = load_refresh_token()
    qt = redeem_refresh_token(refresh)
    save_refresh_token(qt.refresh_token)  # keep it fresh for next run

    base = qt.api_server
    token = qt.access_token

    # Refresh window and missing-day logic.
    asof_date = dt.date.fromisoformat(asof)
    refresh_days = int(args.refresh_days or 0)
    existing_dates = existing_processed_dates()
    max_existing = max(existing_dates) if existing_dates else None
    refresh_window_start = None

    if refresh_days > 0 and max_existing is not None:
        refresh_window_start = max_existing - dt.timedelta(days=refresh_days)

    if refresh_days > 0 and max_existing is not None:
        start_date = refresh_window_start
        if start_date is None:
            start_date = asof_date
        if start_date > asof_date:
            start_date = asof_date
        dates_to_fetch = iter_dates(start_date, asof_date)
    else:
        dates_to_fetch = [asof_date]

    # First, try to backfill from local WhiteLotus cache if present.
    filtered_dates: List[dt.date] = []
    for d in dates_to_fetch:
        existing = _processed_path_for_date(d).exists()
        if existing and (refresh_window_start is None or d < refresh_window_start):
            continue
        if not existing and (refresh_window_start is None or d < refresh_window_start):
            if sync_local_cache_for_date(d):
                continue
        filtered_dates.append(d)

    dates_to_fetch = filtered_dates
    if not dates_to_fetch:
        print("[questrade] Nothing to fetch (all dates already present or backfilled).")
        return 0

    if any(d != dt.date.today() for d in dates_to_fetch):
        print(
            "[questrade] WARN: Questrade endpoints return live quotes only. "
            "Backfilling prior dates will use current snapshots."
        )

    s = requests.Session()

    for d in dates_to_fetch:
        asof = d.isoformat()

        # Raw layout can be organized by date or by ticker.
        RAW_DAY_DIR = RAW_DIR / asof  # used only when --raw-layout=date
        RAW_DAY_DIR.mkdir(parents=True, exist_ok=True)
        PROCESSED_DIR.mkdir(parents=True, exist_ok=True)

        all_frames = []
        failed = []

        for t in tickers:
            try:
                uid = qt_symbol_search(s, base, token, t)
                if uid is None:
                    failed.append({"ticker": t, "error": "symbol_search_not_found"})
                    continue

                spot = qt_underlying_quote(s, base, token, uid)
                chain = qt_option_chain(s, base, token, uid)
                expiries, opt_map = flatten_chain(chain, t)
                expiries = expiries[: max(0, args.max_expiries)]

                if not expiries or not opt_map:
                    failed.append({"ticker": t, "error": "not_optionable_or_no_chain"})
                    continue

                filters: List[dict] = []
                for ex in expiries:
                    filters.extend(build_filters_for_expiry(uid, ex, spot, args.pct_band, use_band=True))

                try:
                    quotes = fetch_option_quotes(
                        s, base, token, filters, args.max_filters_per_post, args.sleep
                    )
                except requests.HTTPError as e:
                    if getattr(e.response, "status_code", None) == 400:
                        # Retry once without strike band in case the API rejects min/max for this symbol.
                        filters2: List[dict] = []
                        for ex in expiries:
                            filters2.extend(build_filters_for_expiry(uid, ex, spot, args.pct_band, use_band=False))
                        quotes = fetch_option_quotes(
                            s, base, token, filters2, args.max_filters_per_post, args.sleep
                        )
                    else:
                        raise

                if args.raw:
                    if args.raw_layout == "ticker":
                        raw_dir = RAW_DIR / t
                        raw_dir.mkdir(parents=True, exist_ok=True)
                        raw_path = raw_dir / f"{asof}.json"
                    else:
                        raw_path = RAW_DAY_DIR / f"{t}.json"

                    if raw_path.exists() and not args.overwrite_raw:
                        # Do not overwrite by default; keep history stable.
                        pass
                    else:
                        raw_path.write_text(
                            json.dumps({"ticker": t, "spot": spot, "quotes": quotes}, indent=2)
                        )

                df = normalize_quotes(quotes, opt_map, asof)
                if df.empty:
                    failed.append({"ticker": t, "error": "no_quotes_after_normalize"})
                    continue

                df["spot"] = spot
                all_frames.append(df)
                print(f"[questrade] OK {t}: rows={len(df)} expiries={len(expiries)} spot={spot}")

            except requests.HTTPError as e:
                code = getattr(e.response, "status_code", None)
                body = ""
                try:
                    body = (e.response.text or "").strip()[:500]
                except Exception:
                    body = ""
                failed.append({"ticker": t, "error": f"http_{code}", "body": body})
                print(f"[questrade] ERROR {t}: http_{code} {body}", file=sys.stderr)
            except Exception as e:
                failed.append({"ticker": t, "error": str(e)})
                print(f"[questrade] ERROR {t}: {e}", file=sys.stderr)

        out_path = PROCESSED_DIR / f"options_{asof}.parquet"
        manifest_path = PROCESSED_DIR / f"manifest_{asof}.json"

    def _read_existing_daily(path: Path) -> "pd.DataFrame":
        """Read existing daily processed file (parquet or csv). Returns empty df if not found/readable."""
        if not path.exists():
            return pd.DataFrame()
        try:
            if path.suffix.lower() == ".parquet":
                return pd.read_parquet(path)
            if path.suffix.lower() == ".csv":
                return pd.read_csv(path)
            # If path is parquet but parquet engine missing, it may have been written as CSV with .csv suffix.
            return pd.DataFrame()
        except Exception:
            # If parquet read fails (missing engine), try csv sibling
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
                # If schema mismatch, do not attempt dedupe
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
                f"[questrade] WARN: parquet write failed ({type(e).__name__}). Wrote CSV instead: {csv_path}",
                file=sys.stderr,
            )
            return csv_path

    new_df = pd.concat(all_frames, ignore_index=True) if all_frames else pd.DataFrame()

    # Append/merge into existing daily file if requested.
    if args.append and not new_df.empty:
        existing = _read_existing_daily(out_path)
        if existing.empty:
            # also try csv sibling in case last write fell back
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

        if args.use_candidates_latest:
            used_cand = _latest_candidates_file_for_date(asof)
            tickers_source = f"candidates_latest:{str(used_cand.resolve())}"
        elif args.use_candidates:
            tickers_source = f"candidates:{str((CANDIDATES_DIR / asof / 'candidates.txt').resolve())}"
        else:
            tickers_source = f"tickers_file:{str(Path(args.tickers_file).resolve())}"
        manifest = {
            "date": asof,
            "source": "questrade",
            "append": bool(args.append),
            "dedupe_key": ["date", "ticker", "expiry", "cp", "strike", "symbolId"],
            "tickers_source": tickers_source,
            "tickers_requested": tickers,
            "rows_written": rows,
            "output_file": str(written_path),
            "failed": failed,
            "note": "History is created by daily snapshots.",
        }
        manifest_path.write_text(json.dumps(manifest, indent=2))

        # Optional local cache (WhiteLotus/data) for convenience.
        try:
            LOCAL_PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
            local_out = LOCAL_PROCESSED_DIR / f"options_{asof}{written_path.suffix}"
            shutil.copy2(written_path, local_out)
            local_manifest = LOCAL_PROCESSED_DIR / f"manifest_{asof}.json"
            shutil.copy2(manifest_path, local_manifest)
        except Exception:
            pass

        print(f"[questrade] Done. rows={rows} failed={len(failed)}")
        print(f"[questrade] Output: {written_path}")
        print(f"[questrade] Manifest: {manifest_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
