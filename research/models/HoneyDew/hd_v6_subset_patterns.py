#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd


def _resolve_path(path_like: str, repo_root: Path) -> Path:
    p = Path(str(path_like)).expanduser()
    if not p.is_absolute():
        p = (repo_root / p).resolve()
    return p


def _safe_numeric(frame: pd.DataFrame, col: str) -> pd.Series:
    if col not in frame.columns:
        return pd.Series(np.nan, index=frame.index)
    return pd.to_numeric(frame[col], errors="coerce")


def _stats_for(frame: pd.DataFrame, *, subset_name: str, cols: list[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for col in cols:
        s = _safe_numeric(frame, col).dropna()
        if s.empty:
            out.append(
                {
                    "subset": subset_name,
                    "metric": col,
                    "n": 0,
                    "mean": None,
                    "median": None,
                    "std": None,
                    "p10": None,
                    "p25": None,
                    "p75": None,
                    "p90": None,
                    "min": None,
                    "max": None,
                }
            )
            continue
        out.append(
            {
                "subset": subset_name,
                "metric": col,
                "n": int(len(s)),
                "mean": float(s.mean()),
                "median": float(s.median()),
                "std": float(s.std(ddof=1)) if len(s) > 1 else 0.0,
                "p10": float(s.quantile(0.10)),
                "p25": float(s.quantile(0.25)),
                "p75": float(s.quantile(0.75)),
                "p90": float(s.quantile(0.90)),
                "min": float(s.min()),
                "max": float(s.max()),
            }
        )
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="Build V6 good/bad long/short subsets and SMA/RSI pattern stats.")
    ap.add_argument("--input", required=True, type=str, help="V6 annotated input CSV/Parquet.")
    ap.add_argument("--out-dir", default="", type=str, help="Output folder for subset CSVs and stats.")
    ap.add_argument("--long-good-min", type=float, default=0.07, help="Good LONG threshold: 4d_ret >= this.")
    ap.add_argument("--long-bad-max", type=float, default=0.0, help="Bad LONG threshold: 4d_ret <= this.")
    ap.add_argument("--short-good-max", type=float, default=-0.05, help="Good SHORT threshold: 4d_ret <= this.")
    ap.add_argument("--short-bad-min", type=float, default=0.0, help="Bad SHORT threshold: 4d_ret >= this.")
    args = ap.parse_args()

    repo_root = Path(__file__).resolve().parents[3]
    inp = _resolve_path(args.input, repo_root)
    if not inp.exists():
        raise FileNotFoundError(f"Input not found: {inp}")

    if inp.suffix.lower() == ".parquet":
        df = pd.read_parquet(inp).copy()
    else:
        df = pd.read_csv(inp, low_memory=False).copy()

    out_dir = _resolve_path(args.out_dir, repo_root) if str(args.out_dir).strip() else (inp.parent / "pattern_subsets")
    out_dir.mkdir(parents=True, exist_ok=True)

    # We evaluate only allowed V6 signals, as these are the executable rows.
    signal_mask = pd.to_numeric(df.get("v6_signal", 0), errors="coerce").fillna(0).eq(1)
    work = df[signal_mask].copy()
    work["v6_direction"] = work.get("v6_direction", "").astype(str).str.upper().str.strip()
    work["4d_ret"] = pd.to_numeric(work.get("4d_ret"), errors="coerce")
    work = work[work["4d_ret"].notna()].copy()

    long_df = work[work["v6_direction"].eq("LONG")].copy()
    short_df = work[work["v6_direction"].eq("SHORT")].copy()

    long_good = long_df[long_df["4d_ret"] >= float(args.long_good_min)].copy()
    long_bad = long_df[long_df["4d_ret"] <= float(args.long_bad_max)].copy()
    short_good = short_df[short_df["4d_ret"] <= float(args.short_good_max)].copy()
    short_bad = short_df[short_df["4d_ret"] >= float(args.short_bad_min)].copy()

    names_and_frames = [
        ("long_good_4d_ge_7pct", long_good),
        ("long_bad_4d_le_0pct", long_bad),
        ("short_good_4d_le_-5pct", short_good),
        ("short_bad_4d_ge_0pct", short_bad),
    ]

    for name, frame in names_and_frames:
        frame.to_csv(out_dir / f"{name}.csv", index=False)

    stat_cols = [
        "rsi_14",
        "close_vs_sma_20",
        "close_vs_sma_50",
        "close_vs_sma_200",
        "sma_20",
        "sma_50",
        "sma_200",
    ]

    stat_rows: list[dict[str, Any]] = []
    for name, frame in names_and_frames:
        stat_rows.extend(_stats_for(frame, subset_name=name, cols=stat_cols))
    stats_df = pd.DataFrame(stat_rows)
    stats_path = out_dir / "subset_pattern_stats.csv"
    stats_df.to_csv(stats_path, index=False)

    counts = {
        "input_rows": int(len(df)),
        "allowed_rows_with_4d_ret": int(len(work)),
        "long_allowed_with_4d_ret": int(len(long_df)),
        "short_allowed_with_4d_ret": int(len(short_df)),
        "long_good_4d_ge_7pct": int(len(long_good)),
        "long_bad_4d_le_0pct": int(len(long_bad)),
        "short_good_4d_le_-5pct": int(len(short_good)),
        "short_bad_4d_ge_0pct": int(len(short_bad)),
        "thresholds": {
            "long_good_min": float(args.long_good_min),
            "long_bad_max": float(args.long_bad_max),
            "short_good_max": float(args.short_good_max),
            "short_bad_min": float(args.short_bad_min),
        },
        "outputs": {
            "dir": str(out_dir),
            "stats": str(stats_path),
        },
    }
    counts_path = out_dir / "subset_counts.json"
    counts_path.write_text(json.dumps(counts, indent=2), encoding="utf-8")

    print(f"Wrote: {out_dir / 'long_good_4d_ge_7pct.csv'} ({len(long_good)} rows)")
    print(f"Wrote: {out_dir / 'long_bad_4d_le_0pct.csv'} ({len(long_bad)} rows)")
    print(f"Wrote: {out_dir / 'short_good_4d_le_-5pct.csv'} ({len(short_good)} rows)")
    print(f"Wrote: {out_dir / 'short_bad_4d_ge_0pct.csv'} ({len(short_bad)} rows)")
    print(f"Wrote stats: {stats_path}")
    print(f"Wrote counts: {counts_path}")


if __name__ == "__main__":
    main()
