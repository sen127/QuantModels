#!/usr/bin/env python3
"""Utility to clean and deduplicate HoneyDew signal history files."""

import os
import sys
from pathlib import Path
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[1]

def clean_file(path: Path):
    if not path.exists():
        print(f"File not found: {path}")
        return

    print(f"Cleaning: {path}")
    df = pd.read_parquet(path)
    initial_len = len(df)

    # 1. Drop rows with missing signal_date
    if "signal_date" in df.columns:
        df["signal_date"] = df["signal_date"].fillna("").astype(str)
        df = df[df["signal_date"] != ""].copy()
    
    # 2. Repair/Enforce signal_key
    if "signal_key" in df.columns:
        # Re-derive key to ensure integrity
        key_expr = (
            df["ticker"].astype(str).str.strip().str.upper()
            + "|" + df["signal_date"].astype(str)
            + "|" + df["tier_mode"].astype(str).fillna("")
            + "|" + df["entry_regime"].astype(str).fillna("")
            + "|" + df["entry_direction"].astype(str).fillna("")
        )
        df["signal_key"] = key_expr
        
        # 3. Deduplicate by signal_key
        # If timestamps exist, keep newest
        ts_cols = ["step5b_run_ts", "run_ts", "enrich_run_utc"]
        found_ts = [c for c in ts_cols if c in df.columns]
        if found_ts:
            df[found_ts[0]] = pd.to_datetime(df[found_ts[0]], errors="coerce")
            df = df.sort_values(found_ts[0], ascending=True)
        
        df = df.drop_duplicates(subset=["signal_key"], keep="last")

    final_len = len(df)
    print(f"  Removed {initial_len - final_len} junk/duplicate rows.")
    
    # Atomic write back
    tmp_path = path.with_suffix(".tmp.parquet")
    df.to_parquet(tmp_path, index=False)
    tmp_path.replace(path)
    print(f"  Successfully saved {path}")

def main():
    files = [
        PROJECT_ROOT / "HoneyDew/data/signals/step5_universe_history.parquet",
        PROJECT_ROOT / "HoneyDew/data/signals/step5b_enriched_history.parquet",
    ]
    
    for f in files:
        try:
            clean_file(f)
        except Exception as e:
            print(f"  Error cleaning {f.name}: {e}")

if __name__ == "__main__":
    main()
