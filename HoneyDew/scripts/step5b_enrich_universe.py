#!/usr/bin/env python3
"""Step 5b: Float / Ownership / Short Interest / Beta enrichment (metadata only).

Purpose
- Enrich Step 5/6/7 outputs with slow-moving ownership structure, float, short interest, and beta metadata.

Design principles
- This step MUST NOT generate signals.
- Primary Source: AlphaVantage (Fundamentals/Overview).
- Fallback Source: Yahoo Finance (yfinance).

Inputs
- Input: HoneyDew/data/signals/step5_universe_history.parquet (default)

Outputs
- Output: HoneyDew/data/signals/step5b_enriched_history.parquet (default)
- Output is append-only and deduped by signal_key.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd

# Ensure repo root is in path
ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from utilities.failure_registry import FailureRegistry
from utilities.postgres import postgres_available, query_postgres_df_readonly

try:
    import yfinance as yf
except Exception as e:
    yf = None

try:
    from utilities.alpha_vantage import fetch_raw as av_fetch_raw
except Exception:
    av_fetch_raw = None


# -------------------------
# Utilities
# -------------------------

def _repair_signal_key(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or len(df) == 0:
        return df
    d = df.copy()

    for c in ["ticker", "signal_date", "tier_mode", "entry_regime", "entry_direction"]:
        if c not in d.columns:
            d[c] = ""

    d["ticker"] = d["ticker"].astype(str).str.strip().str.upper()

    if "signal_date" in d.columns:
        d["signal_date"] = pd.to_datetime(d["signal_date"], errors="coerce").dt.strftime("%Y-%m-%d")
    if ("signal_date" not in d.columns) or d["signal_date"].isna().all():
        if "last_date" in d.columns:
            d["signal_date"] = pd.to_datetime(d["last_date"], errors="coerce").dt.strftime("%Y-%m-%d")
        else:
            d["signal_date"] = ""
    d["signal_date"] = d["signal_date"].fillna("").astype(str)

    # Drop rows with missing signal_date early
    d = d[d["signal_date"] != ""].copy()
    if d.empty:
        return d

    d["tier_mode"] = d.get("tier_mode", "").fillna("").astype(str)
    d["entry_regime"] = d.get("entry_regime", "").fillna("").astype(str)
    d["entry_direction"] = d.get("entry_direction", "").fillna("").astype(str)

    key_expr = (
        d["ticker"].astype(str)
        + "|" + d["signal_date"].astype(str)
        + "|" + d["tier_mode"].astype(str)
        + "|" + d["entry_regime"].astype(str)
        + "|" + d["entry_direction"].astype(str)
    )

    if "signal_key" not in d.columns:
        d["signal_key"] = key_expr
    else:
        sk = d["signal_key"].astype(str)
        bad = sk.isna() | sk.str.strip().isin(["", "nan", "None", "<NA>"])
        if bad.any():
            d.loc[bad, "signal_key"] = key_expr.loc[bad]

    return d


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _ensure_dir(p: str) -> None:
    if p and not os.path.isdir(p):
        os.makedirs(p, exist_ok=True)


def _safe_float(x: Any) -> float:
    try:
        if x is None:
            return float("nan")
        if isinstance(x, (int, float, np.number)):
            return float(x)
        s = str(x).strip()
        if s == "" or s.lower() in {"nan", "none", "null"}:
            return float("nan")
        return float(s)
    except Exception:
        return float("nan")


def _pct_from_maybe_fraction(x: Any) -> float:
    """Return percent in [0, 100]. Accepts values either as fraction (0-1) or percent."""
    v = _safe_float(x)
    if not np.isfinite(v):
        return float("nan")
    # Heuristic: yfinance heldPercentInsiders/Institutions are fractions (0..1)
    if 0.0 <= v <= 1.0:
        return float(v * 100.0)
    return float(v)


def _choose_ticker_column(df: pd.DataFrame) -> str:
    for c in ["ticker", "issueSymbolIdentifier", "symbol", "Symbol", "TICKER"]:
        if c in df.columns:
            return c
    raise ValueError("No ticker column found. Expected one of: ticker, issueSymbolIdentifier, symbol")


def normalize_ticker(x: Any) -> str:
    if x is None:
        return ""
    s = str(x).strip().upper()
    return s


def normalize_signal_date(x: Any) -> str:
    if x is None:
        return ""
    try:
        dt = pd.to_datetime(x, errors="coerce")
    except Exception:
        dt = pd.NaT
    if pd.isna(dt):
        s = str(x).strip()
        return s
    return dt.strftime("%Y-%m-%d")


def _normalize_symbol_for_yahoo(sym: str) -> str:
    """Best-effort normalization.

    - Keep plain common shares as-is.
    - Convert BRK.B -> BRK-B, BF.B -> BF-B.
    - Leave warrants/preferreds alone (often not available on Yahoo anyway).
    """
    s = (sym or "").strip().upper()
    s = s.replace(" ", "")
    # common dot-class tickers
    s = re.sub(r"\.(?=[A-Z])", "-", s)
    return s


@dataclass
class EnrichParams:
    cache_dir: str
    max_cache_age_days: int
    pause_sec: float
    allow_yahoo_fallback: bool


# -------------------------
# Yahoo fetching + cache
# -------------------------


def _cache_path(cache_dir: str, yahoo_sym: str) -> str:
    if not str(cache_dir).strip():
        return ""
    _ensure_dir(cache_dir)
    return os.path.join(cache_dir, f"{yahoo_sym}.json")


def _normalize_cache_dir(cache_dir: str) -> str:
    if not str(cache_dir).strip():
        return ""
    """Keep metadata in dedicated subfolders under data/cache to avoid cross-source masking."""
    p = Path(cache_dir).expanduser()
    parts = [x.lower() for x in p.parts]
    looks_like_legacy_vendor_metadata = ("market_data" in parts and "raw" in parts and "metadata" in parts)
    if p.name in {"cache", "by_ticker"} or looks_like_legacy_vendor_metadata:
        p = ROOT_DIR / "HoneyDew" / "data" / "cache" / "metadata" / "av_overview"
    return str(p)


def _is_cache_fresh(path: str, max_age_days: int) -> bool:
    if not path or not os.path.isfile(path):
        return False
    if max_age_days <= 0:
        return True
    age_sec = time.time() - os.path.getmtime(path)
    return age_sec <= float(max_age_days) * 86400.0


def _read_cache(path: str) -> Optional[Dict[str, Any]]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _write_cache(path: str, payload: Dict[str, Any]) -> None:
    if not path:
        return
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    os.replace(tmp, path)


def _fetch_ticker_meta(sym: str, p: EnrichParams, verbose: bool = False) -> Dict[str, Any]:
    """Fetch ticker metadata, prioritizing AlphaVantage then falling back to yfinance.
    
    Caches results to avoid redundant API calls.
    """
    yahoo_sym = _normalize_symbol_for_yahoo(sym)
    path = _cache_path(p.cache_dir, yahoo_sym)

    if _is_cache_fresh(path, p.max_cache_age_days):
        cached = _read_cache(path)
        if isinstance(cached, dict):
            if verbose:
                print(f"CACHE hit {sym}: {path}")
            return cached

    if verbose:
        print(f"FETCH {sym} -> AlphaVantage")

    out: Dict[str, Any] = {
        "_fetched_at": _now_iso(),
        "symbol": sym,
        "yahoo_symbol": yahoo_sym,
        "source": "none"
    }

    # 1. Try AlphaVantage OVERVIEW
    if av_fetch_raw is not None:
        try:
            av_data = av_fetch_raw("OVERVIEW", {"symbol": sym})
            if isinstance(av_data, dict) and "Symbol" in av_data:
                if verbose:
                    print(f"AlphaVantage hit for {sym}")
                out.update({
                    "source": "alphavantage",
                    "beta": av_data.get("Beta"),
                    "floatShares": av_data.get("SharesFloat") or av_data.get("SharesOutstanding"),
                    "sharesOutstanding": av_data.get("SharesOutstanding"),
                    "marketCap": av_data.get("MarketCapitalization"),
                    "heldPercentInsiders": av_data.get("PercentInsiders"),
                    "heldPercentInstitutions": av_data.get("PercentInstitutions"),
                })
        except Exception as e:
            if verbose:
                print(f"AlphaVantage fetch failed for {sym}: {e}")

    # 2. Fallback to yfinance if AV failed or missing key fields (like Beta or Ownership)
    # We now check if source is still 'none' OR if we want to supplement with Yahoo data
    # but we don't let Yahoo OVERWRITE the source string if AV was successful.
    
    def _is_missing(val) -> bool:
        if val is None:
            return True
        # numeric NaN
        if isinstance(val, (int, float, np.number)):
            try:
                return not np.isfinite(float(val))
            except Exception:
                return False
        s = str(val).strip()
        if s == "":
            return True
        return s.lower() in {"none", "null", "nan", "<na>"}

    needs_supplement = (
        out.get("source") == "none"
        or _is_missing(out.get("heldPercentInsiders"))
        or _is_missing(out.get("heldPercentInstitutions"))
        or _is_missing(out.get("beta"))
        or _is_missing(out.get("floatShares"))
    )
    if bool(p.allow_yahoo_fallback):
        # Short-interest fields are not available from Alpha Vantage overview; only ask Yahoo when enabled.
        needs_supplement = (
            needs_supplement
            or _is_missing(out.get("shortPercentOfFloat"))
            or _is_missing(out.get("shortRatio"))
        )

    if needs_supplement and bool(p.allow_yahoo_fallback):
        if yf is not None:
            if verbose:
                print(f"FETCH {sym} -> Yahoo (supplemental/fallback)")
            try:
                t = yf.Ticker(yahoo_sym)
                info = t.info or {}

                if out["source"] == "none":
                    out["source"] = "yfinance"
                else:
                    out["source"] = out["source"] + "+yfinance"

                # Supplemental ownership
                if _is_missing(out.get("heldPercentInsiders")):
                    out["heldPercentInsiders"] = info.get("heldPercentInsiders")
                if _is_missing(out.get("heldPercentInstitutions")):
                    out["heldPercentInstitutions"] = info.get("heldPercentInstitutions")

                # Metadata
                out.update({
                    "shortPercentOfFloat": info.get("shortPercentOfFloat"),
                    "shortRatio": info.get("shortRatio"),
                })

                # Fill missing AV fields from Yahoo
                if _is_missing(out.get("beta")):
                    out["beta"] = info.get("beta")
                if _is_missing(out.get("marketCap")):
                    out["marketCap"] = info.get("marketCap")
                if _is_missing(out.get("floatShares")):
                    out["floatShares"] = info.get("floatShares") or info.get("sharesFloat")
            except Exception as e:
                out["_error"] = str(e)

    _write_cache(path, out)
    if p.pause_sec and p.pause_sec > 0:
        time.sleep(float(p.pause_sec))
    return out


def _cache_meta_only(sym: str, p: EnrichParams) -> Dict[str, Any]:
    """Read ticker metadata from cache only. Never calls vendors."""
    yahoo_sym = _normalize_symbol_for_yahoo(sym)
    path = _cache_path(p.cache_dir, yahoo_sym)
    if not _is_cache_fresh(path, p.max_cache_age_days):
        return {}
    cached = _read_cache(path)
    if not isinstance(cached, dict):
        return {}
    out = dict(cached)
    out.setdefault("symbol", sym)
    out.setdefault("yahoo_symbol", yahoo_sym)
    out.setdefault("source", "cache")
    return out


def _meta_has_value(v: Any) -> bool:
    if v is None:
        return False
    if isinstance(v, str):
        return v.strip().lower() not in {"", "none", "null", "nan", "<na>"}
    try:
        return np.isfinite(float(v))
    except Exception:
        return True


def _to_meta_from_db_row(row: Dict[str, Any], sym: str) -> Dict[str, Any]:
    out = {
        "_fetched_at": _now_iso(),
        "symbol": sym,
        "yahoo_symbol": _normalize_symbol_for_yahoo(sym),
        "source": "postgres",
        "marketCap": row.get("market_cap_raw"),
        "floatShares": row.get("shares_float_raw") or row.get("shares_outstanding_raw"),
        "sharesOutstanding": row.get("shares_outstanding_raw"),
        "beta": row.get("beta_raw"),
        "heldPercentInsiders": row.get("pct_insiders_raw"),
        "heldPercentInstitutions": row.get("pct_institutions_raw"),
        "shortPercentOfFloat": row.get("short_pct_float_raw"),
        "shortRatio": row.get("short_ratio_raw"),
    }
    asof_s = str(row.get("asof_date") or "").strip()
    if asof_s:
        out["source"] = f"postgres@{asof_s}"
    return out


def _db_latest_meta_by_ticker(tickers: List[str], asof_date: str) -> Dict[str, Dict[str, Any]]:
    if not tickers or not postgres_available():
        return {}
    q = """
    SELECT DISTINCT ON (ticker)
      ticker::text AS ticker,
      asof_date::date AS asof_date,
      "MarketCapitalization"::text AS market_cap_raw,
      "SharesFloat"::text AS shares_float_raw,
      "SharesOutstanding"::text AS shares_outstanding_raw,
      "Beta"::text AS beta_raw,
      "PercentInsiders"::text AS pct_insiders_raw,
      "PercentInstitutions"::text AS pct_institutions_raw,
      NULL::text AS short_pct_float_raw,
      NULL::text AS short_ratio_raw,
      pulled_at
    FROM public.av_company_overview_daily
    WHERE ticker = ANY(%s) AND asof_date <= %s::date
    ORDER BY ticker, asof_date DESC, pulled_at DESC NULLS LAST
    """
    try:
        df = query_postgres_df_readonly(q, [list(tickers), str(asof_date)])
    except Exception as e:
        print(f"WARN: _db_latest_meta_by_ticker query failed: {e}", file=sys.stderr)
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    if df is None or df.empty:
        return out
    for _, r in df.iterrows():
        sym = normalize_ticker(r.get("ticker"))
        if not sym:
            continue
        out[sym] = _to_meta_from_db_row(r.to_dict(), sym)
    return out


def _db_exact_meta_by_pair(pairs: List[Tuple[str, str]]) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """
    Fetch historical snapshot rows by (ticker, signal_date), using the latest
    available overview snapshot on or before the signal_date.
    """
    if not pairs or not postgres_available():
        return {}
    clean: List[Tuple[str, str]] = []
    seen = set()
    for sym, sdate in pairs:
        nsym = normalize_ticker(sym)
        ds = normalize_signal_date(sdate)
        if not nsym or not ds:
            continue
        k = (nsym, ds)
        if k in seen:
            continue
        seen.add(k)
        clean.append(k)
    if not clean:
        return {}

    out: Dict[Tuple[str, str], Dict[str, Any]] = {}
    # Avoid giant VALUES clauses/parameter lists; query in chunks.
    batch_size = 400
    for i in range(0, len(clean), batch_size):
        batch = clean[i : i + batch_size]
        values_sql = ", ".join(["(%s::text, %s::date)"] * len(batch))
        params: List[Any] = []
        for sym, ds in batch:
            params.extend([sym, ds])
        q = f"""
        WITH req(ticker, signal_date) AS (
          VALUES {values_sql}
        )
        SELECT
          req.ticker::text AS req_ticker,
          req.signal_date::date AS req_signal_date,
          o.ticker::text AS ticker,
          o.asof_date::date AS asof_date,
          o."MarketCapitalization"::text AS market_cap_raw,
          o."SharesFloat"::text AS shares_float_raw,
          o."SharesOutstanding"::text AS shares_outstanding_raw,
          o."Beta"::text AS beta_raw,
          o."PercentInsiders"::text AS pct_insiders_raw,
          o."PercentInstitutions"::text AS pct_institutions_raw,
          NULL::text AS short_pct_float_raw,
          NULL::text AS short_ratio_raw
        FROM req
        LEFT JOIN LATERAL (
          SELECT *
          FROM public.av_company_overview_daily o
          WHERE o.ticker = req.ticker
            AND o.asof_date <= req.signal_date
          ORDER BY o.asof_date DESC, o.pulled_at DESC NULLS LAST
          LIMIT 1
        ) o ON TRUE
        """
        try:
            df = query_postgres_df_readonly(q, params)
        except Exception as e:
            print(
                f"WARN: _db_exact_meta_by_pair batch query failed at chunk {i//batch_size + 1} "
                f"({len(batch)} pairs): {e}",
                file=sys.stderr,
            )
            continue
        if df is None or df.empty:
            continue
        for _, r in df.iterrows():
            req_sym = normalize_ticker(r.get("req_ticker"))
            req_date = normalize_signal_date(r.get("req_signal_date"))
            if not req_sym or not req_date:
                continue
            ticker = normalize_ticker(r.get("ticker"))
            if not ticker:
                continue
            out[(req_sym, req_date)] = _to_meta_from_db_row(r.to_dict(), req_sym)
    return out


def _is_missing_series(s: pd.Series) -> pd.Series:
    if s.dtype == object:
        return s.isna() | (s.astype(str).str.strip() == "")
    return s.isna()


def _merge_meta_prefer_first(primary: Dict[str, Any], secondary: Dict[str, Any]) -> Dict[str, Any]:
    """Merge two metadata dicts, keeping primary values when present."""
    out = dict(primary or {})
    for k, v in (secondary or {}).items():
        if k == "source":
            continue
        if not _meta_has_value(out.get(k)) and _meta_has_value(v):
            out[k] = v
    psrc = str((primary or {}).get("source", "") or "").strip()
    ssrc = str((secondary or {}).get("source", "") or "").strip()
    if psrc and ssrc and ssrc not in psrc:
        out["source"] = f"{psrc}+{ssrc}"
    elif not psrc and ssrc:
        out["source"] = ssrc
    elif psrc:
        out["source"] = psrc
    return out


# -------------------------
# Additional Helpers
# -------------------------


def _ensure_parquet_engine() -> None:
    try:
        import pyarrow  # noqa: F401
    except ImportError:
        raise RuntimeError("pyarrow is required for reading/writing Parquet files. Please install it.")


def _require_signal_keys(df: pd.DataFrame) -> None:
    if "signal_key" not in df.columns:
        raise ValueError("Input parquet missing required column: signal_key")
    if "signal_date" not in df.columns:
        raise ValueError("Input parquet missing required column: signal_date")


def _assert_signal_key_prefix(df: pd.DataFrame, tcol: str, label: str) -> None:
    if "signal_key" not in df.columns or tcol not in df.columns:
        return
    tick = df[tcol].map(normalize_ticker)
    skey = df["signal_key"]
    # ensure skey is a pandas Series, not an object array
    skey = pd.Series(skey).astype("string")
    has_ticker = tick.astype(str).str.strip() != ""
    skey = skey.astype("string")  # ensure proper dtype
    skey = skey.fillna("")  # remove nulls
    # elementwise ticker match by splitting signal_key at first |
    prefix = skey.str.split("|", n=1, expand=True)[0]
    bad = has_ticker & (prefix != tick.astype(str))
    bad = bad.fillna(False)
    if bad.any():
        sample = df.loc[bad, [tcol, "signal_key"]].head(3).to_dict(orient="records")
        raise ValueError(f"{label} signal_key does not start with ticker| (sample: {sample})")


def _ensure_unique_signal_key(df: pd.DataFrame, label: str) -> None:
    if "signal_key" not in df.columns:
        raise ValueError(f"{label} missing required column: signal_key")
    if df["signal_key"].isna().any() or (df["signal_key"].astype(str).str.strip() == "").any():
        raise ValueError(f"{label} has empty signal_key values")
    if not df["signal_key"].is_unique:
        dupes = df["signal_key"][df["signal_key"].duplicated()].astype(str).unique()[:5]
        raise ValueError(f"{label} has duplicate signal_key values (sample: {', '.join(dupes)})")


def _dedupe_signal_key(df: pd.DataFrame) -> pd.DataFrame:
    """Best-effort repair: dedupe by signal_key keeping the newest available timestamp."""
    if df is None or len(df) == 0 or "signal_key" not in df.columns:
        return df
    d = df.copy()
    ts_col = None
    for c in ["step5b_run_ts", "meta_fetched_at", "enrich_run_utc"]:
        if c in d.columns:
            ts_col = c
            break
    if ts_col is None:
        d["_ts"] = pd.Timestamp.utcnow().isoformat()
        ts_col = "_ts"
    d[ts_col] = pd.to_datetime(d[ts_col], errors="coerce", utc=True)
    d = d.sort_values(ts_col, ascending=True, kind="mergesort")
    d = d.drop_duplicates(subset=["signal_key"], keep="last")
    if "_ts" in d.columns:
        d = d.drop(columns=["_ts"])
    return d


def _parse_utc_ts(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series, errors="coerce", utc=True)


def _signal_date_mismatch(existing: pd.DataFrame, incoming: pd.DataFrame) -> bool:
    shared = existing.index.intersection(incoming.index)
    if len(shared) == 0:
        return False
    e = existing.loc[shared, "signal_date"].astype(str)
    n = incoming.loc[shared, "signal_date"].astype(str)
    return (e != n).any()


def _merge_latest_non_null(
    existing: pd.DataFrame,
    incoming: pd.DataFrame,
    ts_col: str,
) -> pd.DataFrame:
    """Merge by signal_key: prefer newer rows by ts_col, but only overwrite with non-null values.
    Also supports brand-new signal_key rows that exist only in `incoming`.
    """
    if existing is None or len(existing) == 0:
        return incoming.reset_index(drop=True)
    if incoming is None or len(incoming) == 0:
        return existing.reset_index(drop=True)

    ex = existing.copy()
    inc = incoming.copy()

    if "signal_key" not in ex.columns or "signal_key" not in inc.columns:
        raise ValueError("Both existing and incoming must contain signal_key")

    if "signal_date" in ex.columns and "signal_date" in inc.columns:
        ex_idx = ex.set_index("signal_key", drop=False)
        inc_idx = inc.set_index("signal_key", drop=False)
        if _signal_date_mismatch(ex_idx, inc_idx):
            raise ValueError("signal_date mismatch for matching signal_key rows")

    if ts_col not in ex.columns:
        ex[ts_col] = pd.NA
    if ts_col not in inc.columns:
        inc[ts_col] = pd.NA

    ex["__ts"] = _parse_utc_ts(ex[ts_col])
    inc["__ts"] = _parse_utc_ts(inc[ts_col])

    for c in inc.columns:
        if c not in ex.columns:
            ex[c] = np.nan
    for c in ex.columns:
        if c not in inc.columns:
            inc[c] = np.nan

    df = pd.concat([ex, inc], ignore_index=True, sort=False)
    df["signal_key"] = df["signal_key"].astype("string").fillna("")
    df = df[df["signal_key"].str.strip() != ""]
    df = df.sort_values(["signal_key", "__ts"], kind="mergesort")

    def _pick_last_non_null(group: pd.DataFrame) -> pd.Series:
        # Priority sort: alphavantage > yfinance > unknown
        def _source_priority(s: str) -> int:
            s_low = str(s).lower()
            if "alphavantage" in s_low: return 10
            if "yfinance" in s_low: return 5
            return 0
        
        # Sort group by source priority then timestamp
        group["__priority"] = group["enrich_source"].map(_source_priority)
        group = group.sort_values(["__priority", "__ts"], ascending=[True, True])
        
        out_row = group.iloc[-1].copy()
        for c in group.columns:
            if c in {"__ts", "__priority"}:
                continue
            col = group[c]
            if col.dtype == object:
                good = col.notna() & (col.astype(str).str.strip() != "")
            else:
                good = col.notna()
            if good.any():
                # For most columns, take the absolute latest (or highest priority) non-null
                out_row[c] = col.loc[good].iloc[-1]
        return out_row

    merged = df.groupby("signal_key", sort=False, group_keys=False).apply(_pick_last_non_null, include_groups=False)
    out = merged if isinstance(merged, pd.DataFrame) else merged.to_frame().T
    out = out.drop(columns=["__ts"], errors="ignore").reset_index(drop=True)
    return out


# -------------------------
# Main
# -------------------------


def build_parser() -> argparse.ArgumentParser:
    default_workers = max(1, int(os.getenv("QM_WORKERS", "4")))
    default_in_parquet = str(ROOT_DIR / "HoneyDew" / "data" / "signals" / "step5_universe_history.parquet")
    default_out_parquet = str(ROOT_DIR / "HoneyDew" / "data" / "signals" / "step5b_enriched_history.parquet")
    ap = argparse.ArgumentParser(description="Step 5b: enrich tickers with ownership/beta + conviction scoring (append-only parquet)")
    ap.add_argument(
        "--in-parquet",
        default=default_in_parquet,
        help=f"Input Parquet file (default: {default_in_parquet}).",
    )
    ap.add_argument(
        "--out-parquet",
        default=default_out_parquet,
        help=f"Output Parquet file (default: {default_out_parquet}).",
    )
    ap.add_argument(
        "--out-active-parquet",
        default=str(ROOT_DIR / "HoneyDew" / "data" / "signals" / "step5b_enriched_recent30d.parquet"),
        help="Optional recent-window output parquet path (default: HoneyDew/data/signals/step5b_enriched_recent30d.parquet).",
    )
    ap.add_argument(
        "--active-days",
        type=int,
        default=30,
        help="Rows with signal_date >= (UTC today - active_days) are written to --out-active-parquet.",
    )
    ap.add_argument(
        "--asof-date",
        default=datetime.now(timezone.utc).date().isoformat(),
        help="Optional asof date for filename (YYYY-MM-DD).",
    )
    ap.add_argument(
        "--cache-dir",
        default="",
        help="Optional metadata cache dir for fallback provider responses (disabled by default).",
    )
    ap.add_argument("--max-cache-age-days", type=int, default=7, help="Max cache age in days.")
    ap.add_argument("--pause-sec", type=float, default=0.25, help="Sleep between Yahoo calls.")
    ap.add_argument("--workers", type=int, default=default_workers, help="Parallel ticker workers for enrichment fetch.")
    ap.add_argument(
        "--historical-grace-hours",
        type=int,
        default=int(os.getenv("QM_STEP5B_HISTORICAL_GRACE_HOURS", "24")),
        help="Treat rows with signal_date >= (UTC now - grace hours).date() as current-window rows.",
    )
    ap.add_argument(
        "--retry-terminal-historical",
        action="store_true",
        help=(
            "Retry rows already marked missing_historical_exact_snapshot. "
            "By default these terminal rows are skipped unless --force-refresh is used."
        ),
    )
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--show-top", type=int, default=20, help="Show top rows by conviction_mult.")
    ap.add_argument("--force-refresh", action="store_true", help="Re-enrich all rows regardless of existing values.")
    ap.add_argument("--refresh-since", default="", help="Optional date (YYYY-MM-DD). Enrich rows with signal_date >= this date.")
    ap.add_argument(
        "--retry-incomplete-existing",
        action="store_true",
        help=(
            "Re-scan existing rows for missing enrichment fields (legacy behavior). "
            "Default behavior is incremental: enrich new/unprocessed rows only."
        ),
    )
    ap.add_argument(
        "--repair-only",
        action="store_true",
        help="Repair existing output parquet (signal_key fix + dedupe) and exit without enrichment.",
    )
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    args.cache_dir = _normalize_cache_dir(str(args.cache_dir))

    try:
        _ensure_parquet_engine()
    except RuntimeError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 3

    if not os.path.isfile(args.in_parquet):
        if not args.repair_only:
            print(f"ERROR: Input parquet file not found: {args.in_parquet}", file=sys.stderr)
            return 4

    existing = None
    if os.path.isfile(args.out_parquet):
        try:
            existing = pd.read_parquet(args.out_parquet)
            existing = _repair_signal_key(existing)
            existing["signal_key"] = existing["signal_key"].astype("string")
            tcol = _choose_ticker_column(existing)
            try:
                _require_signal_keys(existing)
            except ValueError as e:
                print(f"ERROR: {e}", file=sys.stderr)
                return 6
            try:
                _ensure_unique_signal_key(existing, "Existing enriched parquet")
            except ValueError as e:
                print(f"WARN: {e}. Auto-repairing by dedupe.", file=sys.stderr)
                existing = _dedupe_signal_key(existing)
                try:
                    _ensure_unique_signal_key(existing, "Existing enriched parquet (post-repair)")
                except ValueError as e2:
                    print(f"ERROR: {e2}", file=sys.stderr)
                    return 6
            existing[tcol] = existing[tcol].map(normalize_ticker)
            existing["signal_date"] = existing["signal_date"].map(normalize_signal_date)
            try:
                _assert_signal_key_prefix(existing, tcol, "Existing enriched parquet")
            except ValueError as e:
                print(f"ERROR: {e}", file=sys.stderr)
                return 6
        except Exception as e:
            print(f"ERROR: Failed to read existing output parquet: {e}", file=sys.stderr)
            return 7
    elif args.repair_only:
        print(f"ERROR: Output parquet not found for repair: {args.out_parquet}", file=sys.stderr)
        return 7

    if args.repair_only:
        if existing is None or len(existing) == 0:
            print("Repair skipped: existing enriched parquet is empty or missing.")
            return 0
        out_all = _repair_signal_key(existing)
        out_all = _dedupe_signal_key(out_all)
        out_all = _repair_signal_key(out_all)
        out_all["step5b_run_ts"] = _now_iso()
        out_all = out_all.drop_duplicates(subset=["signal_key"], keep="last")
        out_all.to_parquet(args.out_parquet, index=False)
        print("Repair complete: existing enriched parquet cleaned and deduped.")
        return 0

    inp = pd.read_parquet(args.in_parquet)
    inp["signal_key"] = inp["signal_key"].astype("string")
    inp = inp[inp["signal_key"].notna()]
    inp = inp[~inp["signal_key"].str.strip().eq("")]
    tcol = _choose_ticker_column(inp)
    try:
        _require_signal_keys(inp)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 5
    try:
        _ensure_unique_signal_key(inp, "Input parquet")
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 5

    # Normalize ticker and signal_date using invariant helpers
    inp[tcol] = inp[tcol].map(normalize_ticker)
    inp["signal_date"] = inp["signal_date"].map(normalize_signal_date)
    try:
        _assert_signal_key_prefix(inp, tcol, "Input parquet")
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 5

    # Determine which rows require enrichment.
    # Default mode is incremental: only new/unprocessed rows.
    # Optional legacy mode can retry rows with incomplete enrichment fields.
    core_enrich_cols = [
        "yahoo_symbol",
        "insider_hold_pct",
        "inst_hold_pct",
        "combined_hold_pct",
        "float_shares",
        "beta",
        "short_pct_float",
        "short_ratio",
        "market_cap",
        "meta_fetched_at",
        "enrich_run_utc",
        "step5b_run_ts",
        "enrich_source",
        "enrich_status",
    ]
    audit_required_cols = ["enrich_status", "enrich_source", "step5b_run_ts"]

    refresh_since = None
    if str(args.refresh_since).strip():
        try:
            refresh_since = pd.to_datetime(str(args.refresh_since).strip()).normalize()
        except Exception:
            print(f"ERROR: Invalid --refresh-since '{args.refresh_since}'. Expected YYYY-MM-DD", file=sys.stderr)
            return 8

    if existing is None or len(existing) == 0:
        keys_to_enrich = set(inp["signal_key"].astype(str))
    elif args.force_refresh:
        keys_to_enrich = set(inp["signal_key"].astype(str))
    else:
        existing_idx = existing.set_index("signal_key", drop=False)
        inp_idx = inp.set_index("signal_key", drop=False)

        keys_missing = set(inp_idx.index.difference(existing_idx.index))
        terminal_keys: set[str] = set()
        if (not bool(args.retry_terminal_historical)) and ("enrich_status" in existing_idx.columns):
            status = existing_idx["enrich_status"].astype(str).str.strip()
            terminal_mask = status.eq("missing_historical_exact_snapshot")
            terminal_keys = set(existing_idx.loc[terminal_mask, "signal_key"].astype(str))

        needs = pd.Series(False, index=existing_idx.index)
        check_cols = core_enrich_cols if bool(args.retry_incomplete_existing) else audit_required_cols
        for c in check_cols:
            if c not in existing_idx.columns:
                needs |= True
                continue
            col = existing_idx[c]
            if col.dtype == object:
                miss = col.isna() | (col.astype(str).str.strip() == "")
            else:
                miss = col.isna()
            needs |= miss
        if terminal_keys:
            needs &= ~existing_idx["signal_key"].astype(str).isin(terminal_keys)
        if refresh_since is not None:
            existing_sig_dates = pd.to_datetime(existing_idx["signal_date"], errors="coerce")
            recent_mask = existing_sig_dates >= refresh_since
            keys_null = set(existing_idx.loc[needs & recent_mask, "signal_key"].astype(str))
        else:
            keys_null = set(existing_idx.loc[needs, "signal_key"].astype(str))

        keys_refresh = set()
        if refresh_since is not None:
            sig_dates = pd.to_datetime(inp_idx["signal_date"], errors="coerce")
            keys_refresh = set(inp_idx.loc[sig_dates >= refresh_since].index.astype(str))
            if terminal_keys:
                keys_refresh -= terminal_keys

        keys_to_enrich = keys_missing | keys_null | keys_refresh

    new_rows = inp.loc[inp["signal_key"].astype(str).isin(keys_to_enrich)].copy()

    if new_rows.empty:
        if args.verbose:
            print("No signals to enrich (no rows requiring enrichment).")
            if existing is not None and args.show_top and args.show_top > 0:
                k = int(args.show_top)
                cols = [tcol]
                for c in ["conviction_mult", "conviction_score", "combined_hold_pct", "float_shares", "beta", "float_tight_score", "beta_score"]:
                    if c in existing.columns:
                        cols.append(c)
                view = existing.head(k)
                print("\nTop by conviction_mult:")
                print(view[cols].to_string(index=False))
        return 0

    allow_yahoo_fallback = str(os.getenv("QM_STEP5B_ENABLE_YAHOO_FALLBACK", "1")).strip().lower() in {
        "1", "true", "yes", "on",
    }
    p = EnrichParams(
        cache_dir=args.cache_dir,
        max_cache_age_days=int(args.max_cache_age_days),
        pause_sec=float(args.pause_sec),
        allow_yahoo_fallback=bool(allow_yahoo_fallback),
    )

    syms = (
        new_rows[tcol]
        .astype(str)
        .map(normalize_ticker)
        .replace({"": np.nan})
        .dropna()
        .unique()
        .tolist()
    )

    if args.verbose:
        print(f"Input: {args.in_parquet}")
        print(f"Output: {args.out_parquet}")
        print(f"Universe: {len(syms)} tickers")
        print(f"New rows to enrich: {len(new_rows)}")

    enrich_run_utc = _now_iso()
    step5b_run_ts = enrich_run_utc

    def _is_permanent_failure(code: str, msg: str) -> bool:
        txt = f"{code}|{msg}".lower()
        return (
            "quote not found for symbol" in txt
            or "not found for symbol" in txt
            or "possibly delisted" in txt
            or "alphavantage_bad_symbol" in txt
        )

    # Classify row date with a timezone grace window to avoid UTC boundary misses.
    grace_hours = max(0, int(getattr(args, "historical_grace_hours", 24)))
    cutoff_date = (datetime.now(timezone.utc) - timedelta(hours=grace_hours)).date()
    new_rows["_signal_date_dt"] = pd.to_datetime(new_rows["signal_date"], errors="coerce")
    new_rows["_is_current_window"] = (
        new_rows["_signal_date_dt"].notna()
        & (new_rows["_signal_date_dt"].dt.date >= cutoff_date)
    )
    new_rows["_is_historical"] = new_rows["_signal_date_dt"].notna() & (~new_rows["_is_current_window"])

    metadata_source = str(os.getenv("QM_STEP5B_METADATA_SOURCE", "auto")).strip().lower()
    provider_fallback_enabled = str(os.getenv("QM_STEP5B_PROVIDER_FALLBACK", "1")).strip().lower() in {
        "1", "true", "yes", "on",
    }
    use_db_metadata = metadata_source in {"db", "auto"}
    registry = FailureRegistry("fundamentals")

    # Historical rows: exact-date DB only. No vendor fallback/backfill.
    historical_pairs = list(
        zip(
            new_rows.loc[new_rows["_is_historical"], tcol].astype(str).map(normalize_ticker).tolist(),
            new_rows.loc[new_rows["_is_historical"], "signal_date"].astype(str).map(normalize_signal_date).tolist(),
        )
    )
    historical_meta_map = _db_exact_meta_by_pair(historical_pairs)
    historical_lookup_unavailable = bool(historical_pairs) and (len(historical_meta_map) == 0)
    if historical_lookup_unavailable:
        print(
            "WARN: Historical DB enrichment lookup returned 0 rows for historical candidates. "
            "This usually means DB access is unavailable (or query window mismatch). "
            "Keeping existing values where possible.",
            file=sys.stderr,
        )

    # Current rows: cache -> DB -> vendor.
    current_syms = (
        new_rows.loc[new_rows["_is_current_window"], tcol]
        .astype(str)
        .map(normalize_ticker)
        .replace({"": np.nan})
        .dropna()
        .unique()
        .tolist()
    )
    db_meta_map: Dict[str, Dict[str, Any]] = {}
    if current_syms and use_db_metadata:
        db_meta_map = _db_latest_meta_by_ticker(current_syms, args.asof_date)

    if args.verbose:
        hist_n = int(new_rows["_is_historical"].sum())
        curr_n = int(new_rows["_is_current_window"].sum())
        bad_n = int((~new_rows["_signal_date_dt"].notna()).sum())
        print(f"Current rows: {curr_n} | Historical rows: {hist_n} | Invalid-date rows: {bad_n}")
        print(f"Current universe: {len(current_syms)} tickers")

    critical_fields = [
        "marketCap",
        "floatShares",
        "beta",
        "heldPercentInstitutions",
        "heldPercentInsiders",
    ]

    def _process_current_sym(sym: str) -> tuple[str, Dict[str, Any], str]:
        meta: Dict[str, Any] = {
            "_fetched_at": _now_iso(),
            "symbol": sym,
            "yahoo_symbol": _normalize_symbol_for_yahoo(sym),
            "source": "none",
        }
        enrich_status = "ok"

        # 1) cache (read-only)
        cache_meta = _cache_meta_only(sym, p) if str(p.cache_dir).strip() else {}
        if cache_meta:
            meta = _merge_meta_prefer_first(cache_meta, meta)

        # 2) DB (read-only latest asof<=run date)
        db_meta = db_meta_map.get(sym, {})
        if db_meta:
            meta = _merge_meta_prefer_first(meta, db_meta)

        need_vendor = any(not _meta_has_value(meta.get(k)) for k in critical_fields)
        if meta.get("source", "none") == "none":
            need_vendor = True

        # Respect failure registry only for vendor calls; still allow cache/DB result.
        can_call_vendor = provider_fallback_enabled and (not registry.should_skip(sym, force_retry=args.force_refresh))
        if need_vendor and can_call_vendor:
            try:
                vendor_meta = _fetch_ticker_meta(sym, p, verbose=args.verbose)
                if str(vendor_meta.get("source", "none")).strip().lower() == "none":
                    err_txt = str(vendor_meta.get("_error") or "").strip()
                    registry.record_failure(
                        sym,
                        "ENRICH_NOT_FOUND" if ("not found" in err_txt.lower() or "delisted" in err_txt.lower()) else "ENRICH_FAIL",
                        err_txt or "No data from vendor",
                        is_permanent=_is_permanent_failure("ENRICH_FAIL", err_txt),
                    )
                else:
                    registry.mark_success(sym)
                meta = _merge_meta_prefer_first(meta, vendor_meta)
            except Exception as e:
                enrich_status = f"fetch_fail:{str(e)[:80]}"
                registry.record_failure(sym, "ENRICH_EXCEPTION", str(e), is_permanent=False)
                meta["_error"] = str(e)
        elif need_vendor and provider_fallback_enabled and not args.force_refresh:
            enrich_status = "registry_skip_vendor"

        if str(meta.get("source", "none")).strip().lower() == "none" and enrich_status == "ok":
            if use_db_metadata and not provider_fallback_enabled:
                enrich_status = "db_only_no_match"
                meta["_error"] = "db_metadata_missing_and_provider_fallback_disabled"
            else:
                enrich_status = "no_source_data"
                meta["_error"] = str(meta.get("_error") or "No data from cache/db/vendor")

        return sym, meta, enrich_status

    current_meta_by_sym: Dict[str, Dict[str, Any]] = {}
    current_status_by_sym: Dict[str, str] = {}
    workers = max(1, int(getattr(args, "workers", 1)))
    if workers > 1 and current_syms:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = [ex.submit(_process_current_sym, sym) for sym in current_syms]
            for fut in as_completed(futures):
                sym, meta, st = fut.result()
                current_meta_by_sym[sym] = meta
                current_status_by_sym[sym] = st
    else:
        for sym in current_syms:
            sym, meta, st = _process_current_sym(sym)
            current_meta_by_sym[sym] = meta
            current_status_by_sym[sym] = st

    enrich_rows: List[Dict[str, Any]] = []
    for _, r in new_rows.iterrows():
        sk = str(r.get("signal_key") or "").strip()
        sym = normalize_ticker(r.get(tcol))
        sdate = normalize_signal_date(r.get("signal_date"))

        meta: Dict[str, Any] = {}
        enrich_status = "ok"
        if not pd.notna(r.get("_signal_date_dt")):
            enrich_status = "invalid_signal_date"
        elif bool(r.get("_is_historical")):
            meta = historical_meta_map.get((sym, sdate), {})
            if not meta:
                enrich_status = (
                    "historical_lookup_unavailable"
                    if historical_lookup_unavailable
                    else "missing_historical_exact_snapshot"
                )
        else:
            meta = current_meta_by_sym.get(sym, {})
            enrich_status = current_status_by_sym.get(sym, "ok")

        ins_pct = _pct_from_maybe_fraction(meta.get("heldPercentInsiders"))
        inst_pct = _pct_from_maybe_fraction(meta.get("heldPercentInstitutions"))
        enrich_rows.append(
            {
                "signal_key": sk,
                tcol: sym,
                "yahoo_symbol": meta.get("yahoo_symbol", sym),
                "insider_hold_pct": ins_pct,
                "inst_hold_pct": inst_pct,
                "combined_hold_pct": (ins_pct + inst_pct) if (np.isfinite(ins_pct) and np.isfinite(inst_pct)) else np.nan,
                "float_shares": _safe_float(meta.get("floatShares")),
                "beta": _safe_float(meta.get("beta")),
                "short_pct_float": _pct_from_maybe_fraction(meta.get("shortPercentOfFloat")),
                "short_ratio": _safe_float(meta.get("shortRatio")),
                "market_cap": _safe_float(meta.get("marketCap")),
                "meta_error": meta.get("_error", ""),
                "meta_fetched_at": meta.get("_fetched_at", ""),
                "enrich_run_utc": enrich_run_utc,
                "step5b_run_ts": step5b_run_ts,
                "enrich_source": meta.get("source", "none"),
                "enrich_status": enrich_status,
            }
        )

    enrich = pd.DataFrame(enrich_rows)
    if enrich.empty:
        enrich = pd.DataFrame(columns=["signal_key"])

    # Drop existing enrichment columns from new_rows if they exist to avoid merge conflicts
    cols_to_drop = [c for c in enrich.columns if c in new_rows.columns and c != "signal_key"]
    if cols_to_drop:
        new_rows = new_rows.drop(columns=cols_to_drop)

    out_new = new_rows.merge(enrich, on="signal_key", how="left")
    out_new = out_new.drop(columns=["_signal_date_dt", "_is_current_window", "_is_historical"], errors="ignore")

    if "step5b_run_ts" not in out_new.columns:
        out_new["step5b_run_ts"] = step5b_run_ts

    # Protect against degradation: if this run cannot enrich a row, retain any prior
    # non-null enrichment values/status from existing parquet for that same signal_key.
    if existing is not None and len(existing) > 0 and "signal_key" in existing.columns:
        ex = existing.set_index("signal_key", drop=False)
        cur_keys = out_new["signal_key"].astype(str)
        common_mask = cur_keys.isin(ex.index.astype(str))
        if common_mask.any():
            common_idx = out_new.index[common_mask]
            ex_slice = ex.loc[cur_keys.loc[common_idx].astype(str)]

            carry_cols = [
                "yahoo_symbol",
                "insider_hold_pct",
                "inst_hold_pct",
                "combined_hold_pct",
                "float_shares",
                "beta",
                "short_pct_float",
                "short_ratio",
                "market_cap",
                "meta_error",
                "meta_fetched_at",
                "enrich_source",
                "enrich_status",
            ]
            for c in carry_cols:
                if c not in out_new.columns or c not in ex_slice.columns:
                    continue
                new_missing = _is_missing_series(out_new.loc[common_idx, c])
                if new_missing.any():
                    repl = ex_slice.loc[new_missing.values, c]
                    out_new.loc[common_idx[new_missing], c] = repl.values

            # Keep prior successful status when this run produced a known failure status.
            if "enrich_status" in out_new.columns and "enrich_status" in ex_slice.columns:
                fail_statuses = {
                    "missing_historical_exact_snapshot",
                    "historical_lookup_unavailable",
                    "no_source_data",
                    "db_only_no_match",
                }
                new_status = out_new.loc[common_idx, "enrich_status"].astype(str).str.strip()
                old_status = ex_slice["enrich_status"].astype(str).str.strip()
                keep_old_ok = new_status.isin(fail_statuses) & old_status.eq("ok")
                if keep_old_ok.any():
                    for c in carry_cols:
                        if c in out_new.columns and c in ex_slice.columns:
                            out_new.loc[common_idx[keep_old_ok], c] = ex_slice.loc[keep_old_ok.values, c].values

    try:
        _ensure_unique_signal_key(out_new, "New enriched rows")
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 8

    # Ensure enrich_status for rows that could not be enriched (e.g., missing ticker)
    if "enrich_status" in out_new.columns:
        missing_status = out_new["enrich_status"].isna()
        if missing_status.any():
            ticker_missing = out_new[tcol].isna() | (out_new[tcol].astype(str).str.strip() == "")
            out_new.loc[missing_status & ticker_missing, "enrich_status"] = "ticker_missing"
            out_new.loc[missing_status & ~ticker_missing, "enrich_status"] = "ok"

    # Append to existing and dedupe by signal_key (keep latest by step5b_run_ts)
    if existing is not None and len(existing) > 0:
        out_all = pd.concat([existing, out_new], ignore_index=True, sort=False)
    else:
        out_all = out_new

    # Keep latest row per signal_key by step5b_run_ts
    out_all["__ts"] = pd.to_datetime(out_all.get("step5b_run_ts"), errors="coerce", utc=True)
    out_all = out_all.sort_values(["signal_key", "__ts"], kind="mergesort")
    out_all = out_all.drop_duplicates(subset=["signal_key"], keep="last")
    out_all = out_all.drop(columns=["__ts"], errors="ignore")

    # Normalize ticker and signal_date
    if tcol in out_all.columns:
        out_all[tcol] = out_all[tcol].map(normalize_ticker)
    if "signal_date" in out_all.columns:
        out_all["signal_date"] = out_all["signal_date"].map(normalize_signal_date)
    try:
        _assert_signal_key_prefix(out_all, tcol, "Output parquet")
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 9

    # Ensure numeric enrichment columns are floats
    for c in [
        "insider_hold_pct",
        "inst_hold_pct",
        "combined_hold_pct",
        "float_shares",
        "beta",
        "short_pct_float",
        "short_ratio",
        "market_cap",
    ]:
        if c in out_all.columns:
            out_all[c] = pd.to_numeric(out_all[c], errors="coerce")

    if "enrich_status" in out_all.columns:
        missing_status = out_all["enrich_status"].isna()
        if missing_status.any():
            ticker_missing = out_all[tcol].isna() | (out_all[tcol].astype(str).str.strip() == "")
            out_all.loc[missing_status & ticker_missing, "enrich_status"] = "ticker_missing"
            out_all.loc[missing_status & ~ticker_missing, "enrich_status"] = "ok"

    # Normalize timestamp-like columns to ISO strings to avoid parquet type conflicts.
    # This is especially important when appending current-run CSV rows (run_ts as str)
    # into an existing parquet where run_ts may already be datetime typed.
    ts_like_cols = [
        c for c in out_all.columns
        if str(c).strip().lower().endswith("run_ts")
        or str(c).strip().lower() in {"meta_fetched_at", "enrich_run_utc", "asof_ts"}
    ]
    for c in ts_like_cols:
        try:
            raw = out_all[c]
            parsed = pd.to_datetime(raw, errors="coerce", utc=True)
            norm = parsed.dt.strftime("%Y-%m-%dT%H:%M:%SZ")
            raw_s = raw.astype("string")
            fallback = raw_s.where(raw_s.notna() & raw_s.str.strip().ne(""), pd.NA)
            out_all[c] = norm.where(norm.notna(), fallback)
        except Exception:
            out_all[c] = out_all[c].astype("string")

    # Align mixed object/string columns back to numeric when the existing parquet
    # already established a numeric schema for that field.
    if existing is not None and len(existing) > 0:
        for c in existing.columns:
            if c not in out_all.columns:
                continue
            try:
                if pd.api.types.is_numeric_dtype(existing[c].dtype):
                    out_all[c] = pd.to_numeric(out_all[c], errors="coerce")
            except Exception:
                continue

    # Sort by signal_date then ticker if present
    if "signal_date" in out_all.columns and tcol in out_all.columns:
        out_all = out_all.sort_values(["signal_date", tcol])
    # else keep as is

    try:
        out_all = _repair_signal_key(out_all)
        out_all.to_parquet(args.out_parquet, index=False)
    except Exception as e:
        print(f"ERROR: Failed to write output parquet: {e}", file=sys.stderr)
        return 9

    # Also write recent-window active parquet for downstream consumers.
    out_active_path = str(getattr(args, "out_active_parquet", "") or "").strip()
    if out_active_path:
        try:
            active_days = max(1, int(getattr(args, "active_days", 30)))
            recent_cutoff = (datetime.now(timezone.utc) - timedelta(days=active_days)).date()
            if "signal_date" in out_all.columns:
                sd = pd.to_datetime(out_all["signal_date"], errors="coerce").dt.date
                out_active = out_all.loc[sd >= recent_cutoff].copy()
            else:
                out_active = out_all.copy()
            out_active.to_parquet(out_active_path, index=False)
        except Exception as e:
            print(f"WARN: Failed to write active parquet {out_active_path}: {e}", file=sys.stderr)

    if args.verbose:
        print(f"Wrote {len(out_all)} total rows to {args.out_parquet}")

    if args.show_top and int(args.show_top) > 0:
        k = int(args.show_top)
        cols = [tcol]
        for c in ["short_pct_float", "short_ratio", "float_shares", "combined_hold_pct", "beta", "market_cap", "enrich_source", "enrich_status"]:
            if c in out_all.columns:
                cols.append(c)
        view = out_all.copy()
        if "short_pct_float" in view.columns:
            view = view.sort_values("short_pct_float", ascending=False)
        print("\nTop by short_pct_float:")
        print(view[cols].head(k).to_string(index=False))

    registry.save()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
