#!/usr/bin/env python3
"""Step 5b: Float / Ownership / Beta enrichment + conviction scoring.

Purpose
- Enrich Step 5/6/7 outputs with slow-moving ownership structure + beta metadata.
- Produce a lightweight conviction score + conviction multiplier.

Design principles
- This step MUST NOT generate signals.
- It only annotates and adjusts sizing/ranking downstream (Step 7).
- Use free public sources (Yahoo via yfinance).

Inputs
- Input: HoneyDew/data/outputs/step5_entry_history.parquet (default)

Outputs
- Output: data/signals/step5b_enriched_history.parquet (default)
- Output is append-only and deduped by signal_key.

Notes
- yfinance metadata is best-effort. Missing fields are allowed.
- We cache per-ticker JSON to avoid re-hitting Yahoo.
- Dedupe/merge key is signal_key (immutable).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd

try:
    import yfinance as yf
except Exception as e:
    yf = None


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

    # scoring knobs
    # Float tightness
    tight_hold_pct_1: float = 50.0
    tight_hold_pct_2: float = 70.0
    tight_float_shares_max: float = 50_000_000.0  # 50M

    # beta penalty
    beta_safe_max: float = 1.2
    beta_ok_max: float = 2.0
    beta_toxic_min: float = 2.5

    # multiplier caps
    mult_min: float = 0.75
    mult_max: float = 1.25


# -------------------------
# Yahoo fetching + cache
# -------------------------


def _cache_path(cache_dir: str, yahoo_sym: str) -> str:
    _ensure_dir(cache_dir)
    return os.path.join(cache_dir, f"yahoo_meta_{yahoo_sym}.json")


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
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    os.replace(tmp, path)


def _fetch_yahoo_meta(yahoo_sym: str, p: EnrichParams, verbose: bool = False) -> Dict[str, Any]:
    """Fetch via yfinance; cache JSON. Returns dict (may contain NaNs)."""
    path = _cache_path(p.cache_dir, yahoo_sym)

    if _is_cache_fresh(path, p.max_cache_age_days):
        cached = _read_cache(path)
        if isinstance(cached, dict):
            if verbose:
                print(f"CACHE hit {yahoo_sym}: {path}")
            return cached

    if yf is None:
        raise RuntimeError("yfinance_missing")

    if verbose:
        print(f"FETCH {yahoo_sym} -> Yahoo")

    out: Dict[str, Any] = {
        "_fetched_at": _now_iso(),
        "yahoo_symbol": yahoo_sym,
    }

    try:
        t = yf.Ticker(yahoo_sym)
        info = {}
        try:
            info = t.info or {}
        except Exception:
            info = {}

        # Key fields (best effort)
        out.update(
            {
                "heldPercentInsiders": info.get("heldPercentInsiders"),
                "heldPercentInstitutions": info.get("heldPercentInstitutions"),
                "beta": info.get("beta"),
                "floatShares": info.get("floatShares") or info.get("sharesFloat"),
                "sharesOutstanding": info.get("sharesOutstanding"),
                "marketCap": info.get("marketCap"),
                "shortPercentOfFloat": info.get("shortPercentOfFloat"),
                "shortRatio": info.get("shortRatio"),
                "sector": info.get("sector"),
                "industry": info.get("industry"),
                "roe": info.get("returnOnEquity"),
                "operMargin": info.get("operatingMargins"),
                "debtToEquity": info.get("debtToEquity"),
                "salesYoY": info.get("revenueGrowth"),
                "epsYoY": info.get("earningsGrowth"),
            }
        )

    except Exception as e:
        out["_error"] = str(e)

    _write_cache(path, out)
    if p.pause_sec and p.pause_sec > 0:
        time.sleep(float(p.pause_sec))
    return out


# -------------------------
# Scoring
# -------------------------


def _float_tight_score(ins_pct: float, inst_pct: float, float_shares: float, p: EnrichParams) -> float:
    """0..5. Higher means tighter float / more sensitivity."""
    combined = float("nan")
    if np.isfinite(ins_pct) and np.isfinite(inst_pct):
        combined = ins_pct + inst_pct

    score = 0.0

    # Combined hold%
    if np.isfinite(combined):
        if combined >= p.tight_hold_pct_1:
            score += 2.0
        if combined >= p.tight_hold_pct_2:
            score += 2.0

    # Absolute float shares small
    if np.isfinite(float_shares) and float_shares > 0:
        if float_shares <= p.tight_float_shares_max:
            score += 1.0

    return float(min(5.0, max(0.0, score)))


def _beta_score(beta: float, p: EnrichParams) -> float:
    """-2..+1. Penalize toxic/high beta."""
    if not np.isfinite(beta):
        return 0.0
    if beta <= p.beta_safe_max:
        return 1.0
    if beta <= p.beta_ok_max:
        return 0.0
    if beta >= p.beta_toxic_min:
        return -2.0
    return -1.0


def _conviction_score(tight_score: float, beta_score: float) -> float:
    """Simple additive score. Range roughly -2..6."""
    return float(tight_score + beta_score)


def _conviction_mult(conv_score: float, p: EnrichParams) -> float:
    """Map conviction score to a bounded risk multiplier."""
    # center around 0 => 1.0, +-4 maps roughly to bounds
    raw = 1.0 + (conv_score / 16.0)
    return float(min(p.mult_max, max(p.mult_min, raw)))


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
        out_row = group.iloc[-1].copy()
        for c in group.columns:
            if c in {"__ts"}:
                continue
            col = group[c]
            if col.dtype == object:
                good = col.notna() & (col.astype(str).str.strip() != "")
            else:
                good = col.notna()
            if good.any():
                out_row[c] = col.loc[good].iloc[-1]
        return out_row

    merged = df.groupby("signal_key", sort=False, group_keys=False).apply(_pick_last_non_null)
    out = merged if isinstance(merged, pd.DataFrame) else merged.to_frame().T
    out = out.drop(columns=["__ts"], errors="ignore").reset_index(drop=True)
    return out


# -------------------------
# Main
# -------------------------


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Step 5b: enrich tickers with ownership/beta + conviction scoring (append-only parquet)")
    ap.add_argument(
        "--in-parquet",
        default="HoneyDew/data/outputs/step5_entry_history.parquet",
        help="Input Parquet file (default: HoneyDew/data/outputs/step5_entry_history.parquet).",
    )
    ap.add_argument(
        "--out-parquet",
        default="data/signals/step5b_enriched_history.parquet",
        help="Output Parquet file (default: data/signals/step5b_enriched_history.parquet).",
    )
    ap.add_argument(
        "--asof-date",
        default=datetime.now(timezone.utc).date().isoformat(),
        help="Optional asof date for filename (YYYY-MM-DD).",
    )
    ap.add_argument("--cache-dir", default="HoneyDew/data/cache/yahoo_meta", help="Cache dir for Yahoo metadata.")
    ap.add_argument("--max-cache-age-days", type=int, default=7, help="Max cache age in days.")
    ap.add_argument("--pause-sec", type=float, default=0.25, help="Sleep between Yahoo calls.")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--show-top", type=int, default=20, help="Show top rows by conviction_mult.")
    ap.add_argument("--force-refresh", action="store_true", help="Re-enrich all rows regardless of existing values.")
    ap.add_argument("--refresh-since", default="", help="Optional date (YYYY-MM-DD). Enrich rows with signal_date >= this date.")
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)

    try:
        _ensure_parquet_engine()
    except RuntimeError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 3

    if not os.path.isfile(args.in_parquet):
        print(f"ERROR: Input parquet file not found: {args.in_parquet}", file=sys.stderr)
        return 4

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

    existing = None
    if os.path.isfile(args.out_parquet):
        try:
            existing = pd.read_parquet(args.out_parquet)
            existing = _repair_signal_key(existing)
            existing["signal_key"] = existing["signal_key"].astype("string")
            try:
                _require_signal_keys(existing)
            except ValueError as e:
                print(f"ERROR: {e}", file=sys.stderr)
                return 6
            try:
                _ensure_unique_signal_key(existing, "Existing enriched parquet")
            except ValueError as e:
                print(f"ERROR: {e}", file=sys.stderr)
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

    # Determine which rows require enrichment
    core_enrich_cols = [
        "yahoo_symbol",
        "insider_hold_pct",
        "inst_hold_pct",
        "combined_hold_pct",
        "float_shares",
        "beta",
        "sector",
        "industry",
        "roe",
        "oper_margin",
        "debt_to_equity",
        "sales_yoy",
        "eps_yoy",
        "short_pct_float",
        "short_ratio",
        "market_cap",
        "float_tight_score",
        "beta_score",
        "conviction_score",
        "conviction_mult",
        "enrich_status",
    ]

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

        needs = pd.Series(False, index=existing_idx.index)
        for c in core_enrich_cols:
            if c not in existing_idx.columns:
                needs |= True
                continue
            col = existing_idx[c]
            if col.dtype == object:
                miss = col.isna() | (col.astype(str).str.strip() == "")
            else:
                miss = col.isna()
            needs |= miss
        keys_null = set(existing_idx.loc[needs, "signal_key"].astype(str))

        keys_refresh = set()
        if refresh_since is not None:
            sig_dates = pd.to_datetime(inp_idx["signal_date"], errors="coerce")
            keys_refresh = set(inp_idx.loc[sig_dates >= refresh_since].index.astype(str))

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

    p = EnrichParams(
        cache_dir=args.cache_dir,
        max_cache_age_days=int(args.max_cache_age_days),
        pause_sec=float(args.pause_sec),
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

    rows: List[Dict[str, Any]] = []

    for sym in syms:
        yahoo_sym = _normalize_symbol_for_yahoo(sym)
        meta: Dict[str, Any] = {}
        enrich_status = "ok"
        try:
            meta = _fetch_yahoo_meta(yahoo_sym, p, verbose=args.verbose)
        except Exception as e:
            enrich_status = f"fetch_fail:{str(e)[:80]}"
            meta = {"_error": str(e)}

        ins_pct = _pct_from_maybe_fraction(meta.get("heldPercentInsiders"))
        inst_pct = _pct_from_maybe_fraction(meta.get("heldPercentInstitutions"))
        beta = _safe_float(meta.get("beta"))
        float_shares = _safe_float(meta.get("floatShares"))

        tight = _float_tight_score(ins_pct, inst_pct, float_shares, p)
        bscore = _beta_score(beta, p)
        cscore = _conviction_score(tight, bscore)
        cmult = _conviction_mult(cscore, p)

        rows.append(
            {
                tcol: sym,
                "yahoo_symbol": yahoo_sym,
                "insider_hold_pct": ins_pct,
                "inst_hold_pct": inst_pct,
                "combined_hold_pct": (ins_pct + inst_pct) if (np.isfinite(ins_pct) and np.isfinite(inst_pct)) else np.nan,
                "float_shares": float_shares,
                "beta": beta,
                "sector": meta.get("sector", ""),
                "industry": meta.get("industry", ""),
                "roe": _safe_float(meta.get("roe")),
                "oper_margin": _safe_float(meta.get("operMargin")),
                "debt_to_equity": _safe_float(meta.get("debtToEquity")),
                "sales_yoy": _pct_from_maybe_fraction(meta.get("salesYoY")),
                "eps_yoy": _pct_from_maybe_fraction(meta.get("epsYoY")),
                "short_pct_float": _pct_from_maybe_fraction(meta.get("shortPercentOfFloat")),
                "short_ratio": _safe_float(meta.get("shortRatio")),
                "market_cap": _safe_float(meta.get("marketCap")),
                "float_tight_score": tight,
                "beta_score": bscore,
                "conviction_score": cscore,
                "conviction_mult": cmult,
                "meta_error": meta.get("_error", ""),
                "meta_fetched_at": meta.get("_fetched_at", ""),
                "enrich_run_utc": enrich_run_utc,
                "step5b_run_ts": step5b_run_ts,
                "enrich_source": "yfinance",
                "enrich_status": enrich_status,
            }
        )

    enrich = pd.DataFrame(rows)

    # Ensure ticker columns are string for merge
    new_rows[tcol] = new_rows[tcol].astype(str)
    enrich[tcol] = enrich[tcol].astype(str)

    out_new = new_rows.merge(enrich, on=tcol, how="left")

    if "step5b_run_ts" not in out_new.columns:
        out_new["step5b_run_ts"] = step5b_run_ts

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

    # Append to existing and dedupe by signal_key (prefer newest non-null values)
    if existing is not None and len(existing) > 0:
        out_all = _merge_latest_non_null(existing, out_new, ts_col="step5b_run_ts")
    else:
        out_all = out_new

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
        "roe",
        "oper_margin",
        "debt_to_equity",
        "sales_yoy",
        "eps_yoy",
        "short_pct_float",
        "short_ratio",
        "market_cap",
        "float_tight_score",
        "beta_score",
        "conviction_score",
        "conviction_mult",
    ]:
        if c in out_all.columns:
            out_all[c] = pd.to_numeric(out_all[c], errors="coerce")

    if "enrich_status" in out_all.columns:
        missing_status = out_all["enrich_status"].isna()
        if missing_status.any():
            ticker_missing = out_all[tcol].isna() | (out_all[tcol].astype(str).str.strip() == "")
            out_all.loc[missing_status & ticker_missing, "enrich_status"] = "ticker_missing"
            out_all.loc[missing_status & ~ticker_missing, "enrich_status"] = "ok"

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

    if args.verbose:
        print(f"Wrote {len(out_all)} total rows to {args.out_parquet}")

    if args.show_top and int(args.show_top) > 0:
        k = int(args.show_top)
        cols = [tcol]
        for c in ["conviction_mult", "conviction_score", "combined_hold_pct", "float_shares", "beta", "float_tight_score", "beta_score"]:
            if c in out_all.columns:
                cols.append(c)
        view = out_all.head(k)
        print("\nTop by conviction_mult:")
        print(view[cols].to_string(index=False))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
