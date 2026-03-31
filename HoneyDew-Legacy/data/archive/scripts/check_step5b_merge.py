#!/usr/bin/env python3
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

import pandas as pd


CORE_FIELDS = [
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


def _is_null(series: pd.Series) -> pd.Series:
    if series.dtype == object:
        return series.isna() | (series.astype(str).str.strip() == "")
    return series.isna()


def _assert_unique_signal_key(df: pd.DataFrame, label: str) -> None:
    if "signal_key" not in df.columns:
        raise AssertionError(f"{label} missing signal_key")
    if df["signal_key"].isna().any() or (df["signal_key"].astype(str).str.strip() == "").any():
        raise AssertionError(f"{label} has empty signal_key values")
    if not df["signal_key"].is_unique:
        raise AssertionError(f"{label} has duplicate signal_key values")


def _parse_ts(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series, errors="coerce", utc=True)


def run_step5b(step5b_path: Path, in_parquet: Path, out_parquet: Path) -> None:
    cmd = [
        sys.executable,
        str(step5b_path),
        "--in-parquet",
        str(in_parquet),
        "--out-parquet",
        str(out_parquet),
    ]
    subprocess.check_call(cmd)


def main() -> int:
    ap = argparse.ArgumentParser(description="Acceptance checks for Step 5b merge behavior.")
    ap.add_argument(
        "--in-parquet",
        default="HoneyDew/data/signals/step5_universe_history.parquet",
        help="Input Step 5 universe parquet.",
    )
    ap.add_argument(
        "--out-parquet",
        default="HoneyDew/data/signals/step5_universe_enriched_history.parquet",
        help="Output enriched parquet.",
    )
    ap.add_argument(
        "--step5b",
        default="HoneyDew/scripts/step5b_float_flow_enrichment.py",
        help="Path to Step 5b script.",
    )
    ap.add_argument("--skip-rerun", action="store_true", help="Skip re-running Step 5b.")
    args = ap.parse_args()

    in_parquet = Path(args.in_parquet)
    out_parquet = Path(args.out_parquet)
    step5b_path = Path(args.step5b)

    if not in_parquet.exists():
        raise SystemExit(f"Missing input parquet: {in_parquet}")
    if not out_parquet.exists():
        raise SystemExit(f"Missing enriched parquet: {out_parquet}")
    if not step5b_path.exists():
        raise SystemExit(f"Missing Step 5b script: {step5b_path}")

    before = pd.read_parquet(out_parquet)
    _assert_unique_signal_key(before, "Enriched parquet (before)")

    if not args.skip_rerun:
        run_step5b(step5b_path, in_parquet, out_parquet)

    after = pd.read_parquet(out_parquet)
    _assert_unique_signal_key(after, "Enriched parquet (after)")

    if len(after) != len(before):
        raise AssertionError("Rowcount changed after re-running Step 5b with the same input.")

    before_idx = before.set_index("signal_key", drop=False)
    after_idx = after.set_index("signal_key", drop=False)

    for c in CORE_FIELDS:
        if c not in before_idx.columns or c not in after_idx.columns:
            continue
        prev = before_idx[c]
        curr = after_idx[c].reindex(prev.index)
        became_null = (~_is_null(prev)) & _is_null(curr)
        if became_null.any():
            raise AssertionError(f"Field {c} became null after rerun for signal_key {prev.index[became_null][0]}")

    before_ts = _parse_ts(before_idx.get("step5b_run_ts", pd.Series(index=before_idx.index, dtype="datetime64[ns, UTC]")))
    after_ts = _parse_ts(after_idx.get("step5b_run_ts", pd.Series(index=after_idx.index, dtype="datetime64[ns, UTC]")))

    new_keys = after_idx.index.difference(before_idx.index)
    updated_keys = after_idx.index.intersection(before_idx.index)[after_ts.reindex(before_idx.index) != before_ts]
    enriched_keys = set(new_keys) | set(updated_keys)

    if enriched_keys:
        enriched_ts = after_idx.loc[list(enriched_keys), "step5b_run_ts"]
        if _is_null(enriched_ts).any():
            raise AssertionError("step5b_run_ts is null for rows enriched in this run.")

    print("Step5b acceptance checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
