#!/usr/bin/env python3
from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd


def _norm_symbol(s: object) -> str:
    return str(s or "").strip().upper()


def main() -> int:
    ap = argparse.ArgumentParser(description="Make Step1 T2 residual to T1 (drop overlapping symbols).")
    ap.add_argument("--t1-csv", required=True, type=str)
    ap.add_argument("--t2-csv", required=True, type=str)
    ap.add_argument("--out-csv", default="", type=str, help="Output path (default: overwrite --t2-csv).")
    ap.add_argument("--symbol-col", default="issueSymbolIdentifier", type=str)
    ap.add_argument("--min-rows", default=0, type=int, help="Minimum T2 rows to keep after residualization.")
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args()

    t1_path = Path(a.t1_csv).expanduser().resolve()
    t2_path = Path(a.t2_csv).expanduser().resolve()
    out_path = Path(a.out_csv).expanduser().resolve() if str(a.out_csv).strip() else t2_path

    if not t1_path.exists():
        raise SystemExit(f"T1 CSV missing: {t1_path}")
    if not t2_path.exists():
        raise SystemExit(f"T2 CSV missing: {t2_path}")

    t1 = pd.read_csv(t1_path)
    t2 = pd.read_csv(t2_path)
    col = str(a.symbol_col).strip()

    if col not in t1.columns or col not in t2.columns:
        # Keep original output untouched if schema is unexpected.
        t2.to_csv(out_path, index=False)
        if a.verbose:
            print(f"[tier-residual] symbol column missing ('{col}'); wrote original T2 unchanged.")
        return 0

    t1_syms = set(t1[col].map(_norm_symbol).tolist())
    before = int(len(t2))
    keep = ~t2[col].map(_norm_symbol).isin(t1_syms)
    t2_res = t2[keep].copy()

    min_rows = max(0, int(a.min_rows))
    fallback_used = False
    if min_rows > 0 and len(t2_res) < min_rows and before > 0:
        top_block = max(5, min_rows // 2)
        t1_ranked = t1.copy()
        if "rank" in t1_ranked.columns:
            t1_ranked["rank"] = pd.to_numeric(t1_ranked["rank"], errors="coerce")
            t1_ranked = t1_ranked.sort_values(["rank"], ascending=[True], na_position="last")
        elif "rv_score" in t1_ranked.columns:
            t1_ranked["rv_score"] = pd.to_numeric(t1_ranked["rv_score"], errors="coerce")
            t1_ranked = t1_ranked.sort_values(["rv_score"], ascending=[False], na_position="last")
        top_t1 = set(t1_ranked[col].map(_norm_symbol).head(top_block).tolist())
        t2_not_top_t1 = t2.loc[~t2[col].map(_norm_symbol).isin(top_t1)].copy()
        if len(t2_not_top_t1) >= min_rows:
            t2_res = t2_not_top_t1.copy()
        else:
            t2_res = t2.copy()
        fallback_used = True

    t2_res.to_csv(out_path, index=False)

    if a.verbose:
        dropped = before - int(len(t2_res))
        print(
            f"[tier-residual] T1={len(t1_syms)} T2_before={before} "
            f"T2_after={len(t2_res)} dropped_overlap={dropped} "
            f"min_rows={min_rows} fallback_used={int(fallback_used)} out={out_path}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
