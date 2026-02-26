#!/usr/bin/env python3
"""Report-only tool for debugging options snapshot date mismatches in DuckDB."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import duckdb
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parents[3]
DB_PATH = ROOT_DIR / "market_data" / "warehouse" / "QuantModels.db"


def _parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Report date mismatches in md_options_contract_snapshot.")
    ap.add_argument("--session-date", required=True, help="Session date to analyze (YYYY-MM-DD).")
    return ap.parse_args()


def main() -> int:
    args = _parse_args()
    session_date = str(args.session_date).strip()

    if not DB_PATH.exists():
        print(f"ERROR: DB not found at {DB_PATH}", file=sys.stderr)
        return 1

    con = duckdb.connect(str(DB_PATH), read_only=True)
    try:
        q = """
            SELECT
                strftime(asof_ts, '%H%M') AS hhmm,
                COUNT(*) AS n_total,
                SUM(CASE WHEN CAST(asof_ts AS DATE) = session_date THEN 1 ELSE 0 END) AS n_date_ok,
                SUM(CASE WHEN CAST(asof_ts AS DATE) != session_date THEN 1 ELSE 0 END) AS n_bad,
                MIN(asof_ts) AS min_ts,
                MAX(asof_ts) AS max_ts
            FROM md_options_contract_snapshot
            WHERE session_date = ?
            GROUP BY 1
            ORDER BY 1
        """
        df = con.execute(q, [session_date]).df()
        
        if df.empty:
            print(f"No rows found for session_date={session_date}")
        else:
            print(f"Date mismatch report for session_date={session_date}:")
            print(df.to_string(index=False))
            
            bad_total = df["n_bad"].sum()
            if bad_total > 0:
                print(f"\nWARNING: Found {bad_total} rows with date mismatch across {len(df[df['n_bad'] > 0])} HHMM buckets.")
            else:
                print("\nSUCCESS: No date mismatches found for this session date.")
                
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
