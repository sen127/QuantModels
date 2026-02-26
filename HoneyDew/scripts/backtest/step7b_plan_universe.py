#!/usr/bin/env python3
"""Step 7b: Build universal model-plan parquet for Step 8.

Inputs
- Step 7 trade sheet CSV
- Step 5 enriched universe parquet (signal_key/signal_date lookup)

Output
- HoneyDew/data/signals/step7_plan_universe.parquet (append-only, dedupe by signal_key)
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd


@dataclass
class Params:
    step7_csv: Path
    signals_parquet: Path
    out_parquet: Path
    verbose: bool


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _ensure_parquet_engine() -> None:
    try:
        import pyarrow  # noqa: F401
    except ImportError:
        raise RuntimeError("pyarrow is required for reading/writing Parquet files. Please install it.")


def _normalize_ticker(x: object) -> str:
    if x is None:
        return ""
    return str(x).strip().upper()


def _normalize_signal_date(x: object) -> str:
    if x is None:
        return ""
    dt = pd.to_datetime(x, errors="coerce")
    if pd.isna(dt):
        return str(x).strip()
    return dt.strftime("%Y-%m-%d")


def _parse_utc_ts(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series, errors="coerce", utc=True)


def _merge_latest_non_null(existing: pd.DataFrame, incoming: pd.DataFrame, ts_col: str = "step7b_run_ts") -> pd.DataFrame:
    """Merge two 'latest state' tables by key, preferring newer rows while preserving older non-null values.

    Fixes:
      - ValueError: Can only compare identically-labeled Series objects

    Strategy:
      - Choose a stable key (signal_key preferred, else ticker)
      - Concat existing+incoming
      - Sort newest first by ts_col within each key
      - For each key, take newest row and fill NaNs from older rows
    """
    if existing is None or len(existing) == 0:
        return incoming.copy() if incoming is not None else pd.DataFrame()
    if incoming is None or len(incoming) == 0:
        return existing.copy()

    ex = existing.copy()
    inc = incoming.copy()

    for df in (ex, inc):
        if ts_col not in df.columns:
            df[ts_col] = pd.NaT
        df[ts_col] = pd.to_datetime(df[ts_col], errors="coerce", utc=True)

    if "signal_key" in ex.columns and "signal_key" in inc.columns:
        key_cols = ["signal_key"]
    elif "ticker" in ex.columns and "ticker" in inc.columns:
        key_cols = ["ticker"]
    else:
        # No stable key: last write wins
        return inc

    all_df = pd.concat([ex, inc], ignore_index=True, sort=False)

    all_df = all_df.sort_values(
        [*key_cols, ts_col],
        ascending=[True] * len(key_cols) + [False],
        kind="mergesort",
    )

    def _coalesce_group(g: pd.DataFrame) -> pd.Series:
        base = g.iloc[0].copy()
        for i in range(1, len(g)):
            base = base.fillna(g.iloc[i])
        return base

    try:
        out = all_df.groupby(key_cols, as_index=False, sort=False).apply(_coalesce_group, include_groups=False)
    except TypeError:
        # Older pandas versions don't support include_groups
        out = all_df.groupby(key_cols, as_index=False, sort=False).apply(_coalesce_group)

    # pandas versions differ: normalize result to clean DataFrame
    if isinstance(out, pd.DataFrame):
        out = out.reset_index(drop=True)
    else:
        out = pd.DataFrame(out).reset_index(drop=True)

    return out


def _infer_date_from_filename(path: Path) -> Optional[str]:
    m = re.search(r"(\d{4}-\d{2}-\d{2})", path.name)
    if not m:
        return None
    return m.group(1)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Step 7b: build universal model-plan parquet for Step 8")
    ap.add_argument("--step7-csv", required=True, help="Step 7 trade sheet CSV")
    ap.add_argument(
        "--signals-parquet",
        default="HoneyDew/data/signals/step5_universe_enriched_history.parquet",
        help="Signals parquet for signal_key/signal_date lookup",
    )
    ap.add_argument(
        "--out-parquet",
        default="HoneyDew/data/signals/step7_plan_universe.parquet",
        help="Output parquet (append-only)",
    )
    ap.add_argument("--verbose", action="store_true")
    return ap


def _coalesce_non_null(base: pd.Series, fill: pd.Series) -> pd.Series:
    out = base.copy()
    mask = base.notna()
    base_has = mask & (base.loc[mask].astype(str).str.strip() != "")
    out.loc[~base_has] = fill.loc[~base_has]
    return out


def main() -> int:
    args = build_parser().parse_args()
    p = Params(
        step7_csv=Path(args.step7_csv),
        signals_parquet=Path(args.signals_parquet),
        out_parquet=Path(args.out_parquet),
        verbose=bool(args.verbose),
    )

    if not p.step7_csv.is_file():
        print(f"ERROR: Step 7 CSV not found: {p.step7_csv}", file=sys.stderr)
        return 2

    _ensure_parquet_engine()

    step7 = pd.read_csv(p.step7_csv)
    if "ticker" not in step7.columns:
        print("ERROR: Step 7 CSV missing required column: ticker", file=sys.stderr)
        return 3

    step7["ticker"] = step7["ticker"].map(_normalize_ticker)

    # Determine a date column for merge_asof
    merge_date_col = None
    if "signal_date" in step7.columns:
        merge_date_col = "signal_date"
    elif "asof_date" in step7.columns:
        merge_date_col = "asof_date"

    if merge_date_col is None:
        inferred = _infer_date_from_filename(p.step7_csv)
        if inferred:
            step7["signal_date"] = inferred
            merge_date_col = "signal_date"
        else:
            print(
                "ERROR: Step 7 CSV missing signal_date/asof_date and no YYYY-MM-DD found in filename; cannot merge_asof.",
                file=sys.stderr,
            )
            return 4

    # Load signals parquet (signal_key/signal_date + enrichment lookup)
    if not p.signals_parquet.is_file():
        print(f"ERROR: Signals parquet not found: {p.signals_parquet}", file=sys.stderr)
        return 5

    enrich_cols = [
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
        "meta_error",
        "meta_fetched_at",
        "enrich_run_utc",
        "step5b_run_ts",
        "enrich_source",
        "enrich_status",
    ]
    signals = pd.read_parquet(p.signals_parquet)
    keep_cols = [c for c in ["ticker", "signal_key", "signal_date"] + enrich_cols if c in signals.columns]
    signals = signals[keep_cols]
    for c in ["ticker", "signal_key", "signal_date"]:
        if c not in signals.columns:
            print(f"ERROR: Signals parquet missing required column: {c}", file=sys.stderr)
            return 6

    signals["ticker"] = signals["ticker"].map(_normalize_ticker)
    signals["signal_date"] = signals["signal_date"].map(_normalize_signal_date)

    # Prepare merge keys
    step7_dt = pd.to_datetime(step7[merge_date_col], errors="coerce")
    signals_dt = pd.to_datetime(signals["signal_date"], errors="coerce")

    step7 = step7.assign(_merge_date=step7_dt)
    signals = signals.assign(_merge_date=signals_dt)
    signals = signals[signals["_merge_date"].notna()].copy()
    signals = signals.sort_values(["ticker", "_merge_date", "signal_key"], kind="mergesort")
    signals = signals.drop_duplicates(subset=["ticker", "_merge_date"], keep="last")

    step7_valid = step7[step7["_merge_date"].notna()].copy()
    step7_invalid = step7[step7["_merge_date"].isna()].copy()

    # merge_asof requires both sides sorted by (by, on)
    ON_COL = "_merge_date"
    BY_COL = "ticker"

    step7_valid[ON_COL] = pd.to_datetime(step7_valid[ON_COL], errors="coerce")
    signals[ON_COL] = pd.to_datetime(signals[ON_COL], errors="coerce")

    step7_valid = step7_valid[step7_valid[ON_COL].notna()].copy()
    signals = signals[signals[ON_COL].notna()].copy()

    def _prep_asof(df: pd.DataFrame) -> pd.DataFrame:
        """Prepare frame for merge_asof.

        Important: pandas requires both left and right to be sorted by the `on` key globally.
        When `by=` is used, also keep `by` adjacent to preserve deterministic grouping.

        We therefore sort by [ON_COL, BY_COL] (not [BY_COL, ON_COL]) to avoid:
            ValueError: right keys must be sorted
        """
        out = df.copy()

        # drop empty keys
        out = out[out[BY_COL].notna() & (out[BY_COL].astype(str).str.strip() != "")]
        out = out[out[ON_COL].notna()]

        # normalize types
        out[BY_COL] = out[BY_COL].astype(str)
        out[ON_COL] = pd.to_datetime(out[ON_COL], errors="coerce")
        out = out[out[ON_COL].notna()]

        # required: sorted by ON_COL globally (pandas merge_asof requirement)
        out = out.sort_values([ON_COL, BY_COL], kind="mergesort").reset_index(drop=True)

        # sanity: ensure monotonic within each ticker too (helps debug bad inputs)
        if not out.groupby(BY_COL, sort=False)[ON_COL].apply(lambda s: s.is_monotonic_increasing).all():
            out = out.sort_values([ON_COL, BY_COL], kind="mergesort").reset_index(drop=True)

        return out

    step7_sorted = _prep_asof(step7_valid)
    signals_sorted = _prep_asof(signals)

    # merge_asof requires global sorting by ON_COL on both sides
    step7_sorted = step7_sorted.sort_values([ON_COL, BY_COL], kind="mergesort").reset_index(drop=True)
    signals_sorted = signals_sorted.sort_values([ON_COL, BY_COL], kind="mergesort").reset_index(drop=True)

    merged = pd.merge_asof(
        step7_sorted,
        signals_sorted,
        on=ON_COL,
        by=BY_COL,
        direction="backward",
        tolerance=pd.Timedelta("60D"),
        allow_exact_matches=True,
        suffixes=("", "_sig"),
    )

    if len(step7_invalid) > 0:
        merged = pd.concat([merged, step7_invalid], ignore_index=True)

    # Fill only missing signal_key/signal_date from signals parquet
    if "signal_key" in merged.columns and "signal_key_sig" in merged.columns:
        merged["signal_key"] = _coalesce_non_null(merged["signal_key"], merged["signal_key_sig"])
    elif "signal_key_sig" in merged.columns and "signal_key" not in merged.columns:
        merged["signal_key"] = merged["signal_key_sig"]

    if "signal_date" in merged.columns and "signal_date_sig" in merged.columns:
        merged["signal_date"] = _coalesce_non_null(merged["signal_date"], merged["signal_date_sig"])
    elif "signal_date_sig" in merged.columns and "signal_date" not in merged.columns:
        merged["signal_date"] = merged["signal_date_sig"]

    # Bring enrichment fields from signals parquet (prefer Step7 values if already present)
    for col in enrich_cols:
        sig_col = f"{col}_sig"
        if col in merged.columns and sig_col in merged.columns:
            merged[col] = _coalesce_non_null(merged[col], merged[sig_col])
        elif sig_col in merged.columns and col not in merged.columns:
            merged[col] = merged[sig_col]

    # Guard against signal_key drift if Step 7 already had a value
    if "signal_key_sig" in merged.columns and "signal_key" in merged.columns:
        orig = merged["signal_key"]
        sig = merged["signal_key_sig"]
        drift = orig.notna() & (orig.astype(str).str.strip() != "") & sig.notna() & (sig.astype(str).str.strip() != "") & (orig.astype(str) != sig.astype(str))
        if drift.any():
            sample = merged.loc[drift, ["ticker", "signal_key", "signal_key_sig"]].head(5)
            print("ERROR: signal_key drift detected between Step 7 CSV and signals parquet. Sample:", file=sys.stderr)
            print(sample.to_string(index=False), file=sys.stderr)
            return 7

    # Clean merge helper cols
    for c in ["signal_key_sig", "signal_date_sig", "_merge_date"]:
        if c in merged.columns:
            merged = merged.drop(columns=[c])

    # Normalize core fields
    merged["ticker"] = merged["ticker"].map(_normalize_ticker)
    merged["signal_date"] = merged["signal_date"].map(_normalize_signal_date)

    # Add entry_direction if missing (derive from side)
    if "entry_direction" not in merged.columns:
        side = merged.get("side", pd.Series(index=merged.index, dtype=object)).astype(str).str.upper().str.strip()
        mapped = side.replace({"BUY": "LONG", "SELL": "SHORT"})
        valid = mapped.isin(["LONG", "SHORT"])
        merged["entry_direction"] = np.where(valid, mapped, np.nan)
    else:
        ed = merged["entry_direction"]
        mask = ed.notna()
        merged.loc[mask, "entry_direction"] = ed.loc[mask].astype(str).str.upper().str.strip()

    # Ensure regime column if only entry_regime exists
    if "regime" not in merged.columns and "entry_regime" in merged.columns:
        merged["regime"] = merged["entry_regime"]

    # Ensure review_rank if only action_rank exists (or vice versa)
    if "review_rank" not in merged.columns and "action_rank" in merged.columns:
        merged["review_rank"] = merged["action_rank"]

    # Stamp run timestamp
    step7b_run_ts = _now_iso()
    if "step7b_run_ts" not in merged.columns:
        merged["step7b_run_ts"] = step7b_run_ts
    else:
        merged["step7b_run_ts"] = merged["step7b_run_ts"].fillna(step7b_run_ts)

    # Drop rows lacking signal_key or signal_date
    merged = merged[merged["signal_key"].notna() & (merged["signal_key"].astype(str).str.strip() != "")]
    merged = merged[merged["signal_date"].notna() & (merged["signal_date"].astype(str).str.strip() != "")]

    # Validate required plan fields are present and non-null
    required_plan_fields = [
        "entry_price",
        "stop_price",
        "tp1",
        "tp2",
        "tp3",
        "time_stop_days",
        "regime",
        "lane_norm",
        "action_tier",
    ]
    missing_cols = [c for c in required_plan_fields if c not in merged.columns]
    if missing_cols:
        print(f"ERROR: Step 7 CSV missing required plan columns: {missing_cols}", file=sys.stderr)
        return 8

    missing_mask = merged[required_plan_fields].isna().any(axis=1)
    if missing_mask.any():
        sample = merged.loc[missing_mask, ["ticker", "signal_key", "signal_date"] + required_plan_fields].head(5)
        print("ERROR: Required plan fields contain nulls after merge. Sample rows:", file=sys.stderr)
        print(sample.to_string(index=False), file=sys.stderr)
        return 9

    # Keep required columns + any extras from step7
    required_cols = [
        "ticker",
        "signal_key",
        "signal_date",
        "entry_price",
        "stop_price",
        "tp1",
        "tp2",
        "tp3",
        "regime",
        "lane_norm",
        "action_tier",
        "action_rank",
        "review_rank",
        "risk_budget_dollars",
        "alloc_risk_budget_dollars",
        "time_stop_days",
        "entry_direction",
        "step7b_run_ts",
    ]

    # Ensure required columns exist (even if empty)
    for c in required_cols:
        if c not in merged.columns:
            merged[c] = np.nan

    # Append to existing output parquet (dedupe by signal_key, keep latest)
    if p.out_parquet.is_file():
        try:
            existing = pd.read_parquet(p.out_parquet)
        except Exception as e:
            print(f"ERROR: Failed to read existing output parquet: {e}", file=sys.stderr)
            return 7
    else:
        existing = None

    # Dedupe incoming by signal_key (keep latest in this run)
    merged = merged.sort_values("step7b_run_ts", ascending=True, kind="mergesort")
    merged = merged.drop_duplicates(subset=["signal_key"], keep="last")

    if existing is not None and len(existing) > 0:
        out_all = _merge_latest_non_null(existing, merged, ts_col="step7b_run_ts")
    else:
        out_all = merged

    # Sort by signal_date then ticker
    sort_date = pd.to_datetime(out_all.get("signal_date"), errors="coerce")
    out_all = out_all.assign(_sort_date=sort_date)
    out_all = out_all.sort_values(["_sort_date", "ticker"], kind="mergesort")
    out_all = out_all.drop(columns=["_sort_date"])

    # Final normalization
    out_all["ticker"] = out_all["ticker"].map(_normalize_ticker)
    out_all["signal_date"] = out_all["signal_date"].map(_normalize_signal_date)

    p.out_parquet.parent.mkdir(parents=True, exist_ok=True)
    out_all.to_parquet(p.out_parquet, index=False)

    if p.verbose:
        print(f"Input: {p.step7_csv}")
        print(f"Signals: {p.signals_parquet}")
        print(f"Output: {p.out_parquet}")
        print(f"Wrote {len(out_all)} total rows")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
