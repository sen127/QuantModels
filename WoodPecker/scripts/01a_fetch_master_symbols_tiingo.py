#!/usr/bin/env python3
"""Fetch supported tickers and write master_symbols.csv.

Usage examples:
  python3 scripts/01a_fetch_master_symbols_tiingo.py --active-only
  python3 scripts/01a_fetch_master_symbols_tiingo.py --out ../market_data/raw/symbols/tiingo/master_symbols.csv

Notes:
- Downloads the supported tickers ZIP and builds a master list.
- Output columns: ticker,exchange,asset_type,is_active
- Uses config/config.yaml -> api_keys -> tiingo if present.
- Tokens are resolved via utilities.tiingo.get_token().
"""

from __future__ import annotations

import argparse
import io
import os
import sys
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, Optional

import re

import pandas as pd
import requests

try:
    import yaml  # type: ignore
except Exception:
    yaml = None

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
if load_env is not None:
    load_env()


TIINGO_SUPPORTED_TICKERS_ZIP_URL = "https://apimedia.tiingo.com/docs/tiingo/daily/supported_tickers.zip"


def _tiingo_rate_limit() -> None:
    if limiter_from_env is None:
        return
    limiter = limiter_from_env("tiingo")
    if limiter is not None:
        limiter.acquire()


def _project_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _read_yaml(path: Path) -> Dict[str, Any]:
    if not path.exists() or yaml is None:
        return {}
    with path.open("r", encoding="utf-8") as f:
        obj = yaml.safe_load(f)
    return obj if isinstance(obj, dict) else {}


def _resolve_token(cli_token: Optional[str]) -> str:
    if cli_token:
        return cli_token.strip()

    try:
        from utilities.tiingo import get_token
        env_token = get_token()
        if env_token:
            return env_token
    except Exception:
        pass

    cfg = _read_yaml(_project_root() / "config" / "config.yaml")
    api_keys = cfg.get("api_keys", {}) if isinstance(cfg, dict) else {}
    token = str(api_keys.get("tiingo", "")).strip()
    return token


def _http_get_bytes(url: str, token: str, timeout_s: int = 60, max_retries: int = 4) -> bytes:
    last_err: Optional[Exception] = None
    headers = {"Authorization": f"Token {token}"} if token else None
    for attempt in range(max_retries):
        try:
            _tiingo_rate_limit()
            r = requests.get(url, headers=headers, timeout=timeout_s)
            if r.status_code == 429:
                time.sleep(2 ** (attempt + 1))
                continue
            r.raise_for_status()
            return r.content
        except Exception as e:
            last_err = e
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"Failed to fetch bytes from Tiingo after {max_retries} attempts: {last_err}")


def _load_supported_tickers_from_zip(zip_bytes: bytes) -> pd.DataFrame:
    zf = zipfile.ZipFile(io.BytesIO(zip_bytes))
    csv_names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
    if not csv_names:
        raise RuntimeError("Tiingo supported_tickers.zip contained no CSV files")

    chosen = None
    for n in csv_names:
        if "supported" in n.lower():
            chosen = n
            break
    if chosen is None:
        chosen = csv_names[0]

    with zf.open(chosen) as f:
        df = pd.read_csv(f)

    return df


def _col_lookup(df: pd.DataFrame, *names: str) -> Optional[str]:
    lower_map = {str(c).lower(): c for c in df.columns}
    for name in names:
        key = name.lower()
        if key in lower_map:
            return lower_map[key]
    return None



def _normalize_active(series: pd.Series) -> pd.Series:
    def _to_bool(x: Any) -> bool:
        if pd.isna(x):
            return True
        s = str(x).strip().lower()
        if s in {"true", "t", "1", "yes", "y"}:
            return True
        if s in {"false", "f", "0", "no", "n"}:
            return False
        try:
            return bool(int(float(s)))
        except Exception:
            return True
    return series.map(_to_bool)


_TICKER_SUFFIX_RE = re.compile(r"(\.US|:US|\-US)$", re.IGNORECASE)


def _normalize_ticker(raw: Any) -> str:
    """Normalize tickers coming from vendor symbol dumps.

    - Uppercase
    - Strip whitespace
    - Strip common US suffixes like .US
    - Keep dots (BRK.B) and dashes when they are part of the ticker
    """
    if pd.isna(raw):
        return ""
    t = str(raw).strip().upper()
    if not t:
        return ""
    t = _TICKER_SUFFIX_RE.sub("", t)
    # Collapse internal spaces
    t = re.sub(r"\s+", "", t)
    return t


def _map_exchange(raw: Any) -> str:
    """Map vendor exchange strings to a small canonical set."""
    if pd.isna(raw):
        return ""
    s = str(raw).strip().upper()
    if not s:
        return ""

    # Common Tiingo / vendor variants
    if "NASDAQ" in s or s in {"NAS", "NMS", "NGS", "NMQ"}:
        return "NASDAQ"
    if "NYSE" in s or s in {"NYS"}:
        return "NYSE"
    if "AMEX" in s or "NYSE MKT" in s or "NYSEAMERICAN" in s or "NYSE AMERICAN" in s or s in {"ASE"}:
        return "AMEX"

    # If it already matches our canonical set
    if s in {"NASDAQ", "NYSE", "AMEX"}:
        return s

    return s


def main() -> int:
    ap = argparse.ArgumentParser(description="Fetch supported tickers -> market_data/raw/symbols/tiingo/master_symbols.csv")
    ap.add_argument("--token", default=None, help="API token. If omitted: resolved via utility (env or config)")
    ap.add_argument(
        "--out",
        default=None,
        help="Output CSV path. Default: market_data/raw/symbols/tiingo/master_symbols.csv",
    )
    ap.add_argument("--active-only", action="store_true", help="Keep only symbols marked active when available")
    ap.add_argument(
        "--raw-out",
        default=None,
        help="Optional path to write the raw parsed symbols CSV for debugging.",
    )

    args = ap.parse_args()

    token = _resolve_token(args.token)
    zip_bytes = _http_get_bytes(TIINGO_SUPPORTED_TICKERS_ZIP_URL, token=token)
    sym_df = _load_supported_tickers_from_zip(zip_bytes)

    # Save a raw copy for debugging
    raw_out_path = Path(args.raw_out) if args.raw_out else (_project_root() / "data" / "raw" / "symbols" / "master_symbols_raw.csv")
    raw_out_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        sym_df.to_csv(raw_out_path, index=False)
    except Exception:
        pass

    ticker_col = _col_lookup(sym_df, "ticker", "symbol")
    if ticker_col is None:
        raise RuntimeError(f"Supported tickers CSV missing ticker column. Columns: {list(sym_df.columns)}")

    exch_col = _col_lookup(sym_df, "exchange", "exch")
    active_col = _col_lookup(sym_df, "isactive", "active", "is_active")
    asset_col = _col_lookup(sym_df, "assettype", "asset_type", "securitytype", "security_type", "type")
    country_col = _col_lookup(sym_df, "country")

    out = pd.DataFrame()
    out["ticker"] = sym_df[ticker_col].map(_normalize_ticker)
    out = out[out["ticker"] != ""]

    if exch_col is not None:
        out["exchange"] = sym_df[exch_col].map(_map_exchange)
    else:
        out["exchange"] = ""

    if asset_col is not None:
        out["asset_type"] = sym_df[asset_col].astype(str).str.strip().str.upper()
    else:
        # Default when vendor doesn't provide it
        out["asset_type"] = "STOCK"

    # Optional country column if present
    if country_col is not None:
        out["country"] = sym_df[country_col].astype(str).str.strip().str.upper()

    if active_col is not None:
        out["is_active"] = _normalize_active(sym_df[active_col])
    else:
        out["is_active"] = True

    if args.active_only and "is_active" in out.columns:
        out = out[out["is_active"] == True]

    # Stage diagnostics
    raw_count = len(sym_df)
    stage_count = len(out)
    print("Tiingo supported tickers fetched (ZIP)")
    print(f"  Raw symbols parsed: {raw_count:,}")
    print(f"  After normalize + (optional) active-only: {stage_count:,}")

    # Presence sanity check for mega caps
    for t in ["AAPL", "MSFT", "NVDA", "TSLA", "AMZN", "GOOGL", "META", "ORCL"]:
        present = int((out["ticker"] == t).sum())
        print(f"  Presence {t}: {present}")

    out = out.drop_duplicates(subset=["ticker"]).sort_values("ticker").reset_index(drop=True)
    if "country" in out.columns:
        out = out.drop(columns=["country"], errors="ignore")

    # Ensure output schema
    out = out[["ticker", "exchange", "asset_type", "is_active"]].copy()

    root = _project_root()
    out_path = Path(args.out) if args.out else (root.parent / "market_data" / "raw" / "symbols" / "tiingo" / "master_symbols.csv")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out.to_csv(out_path, index=False)

    print(f"  Filtered symbols written: {len(out):,}")
    print(f"  Output: {out_path}")
    print(f"  Raw output: {raw_out_path}")

    if out.empty:
        print("WARNING: output is empty. Check the source file format or download response.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
