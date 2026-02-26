"""
Analyze factor correlations for the top identified configuration.
"""

import os
import sys
import pandas as pd
import numpy as np
from pathlib import Path

def main():
    master_path = "LeapFrog/data/backtests/research/master_event_table.parquet"
    if not os.path.exists(master_path):
        return

    df = pd.read_parquet(master_path)
    
    # Filter for the "Best" cohort: institutional PIPE
    mask = (df["adv_usd"] >= 25_000_000) & (df["day0_close"] >= 5) & (df["event_type"] == "PIPE_PRIVATE_PLACEMENT")
    df = df[mask].copy()
    
    if df.empty:
        print("No events found for best cohort.")
        return
        
    # Calculate 10-day short return (Entry D1_Close, Exit D11_Close)
    # Note: path_close_1 is D1_Close. path_close_11 is D11_Close.
    df["ret_10d_short"] = -(df["path_close_11"] / df["path_close_1"]) + 1
    
    df = df.dropna(subset=["ret_10d_short", "gap_pct", "day0_ret", "vol_20d"])
    
    print(f"Analyzing factors for {len(df)} institutional PIPE events...")
    
    # Correlation matrix
    factors = ["ret_10d_short", "gap_pct", "day0_ret", "vol_20d", "adv_usd"]
    corr = df[factors].corr()
    print("\nCorrelation Matrix:")
    print(corr["ret_10d_short"].sort_values(ascending=False))
    
    # Bucket Analysis
    print("\nWin Rate and Mean Return by Gap Percentile:")
    df["gap_bucket"] = pd.qcut(df["gap_pct"], 4, labels=["Q1_LargeGapDown", "Q2", "Q3", "Q4_SmallGapDown"])
    summary = df.groupby("gap_bucket", observed=True).agg({
        "ret_10d_short": ["count", "mean", lambda x: (x > 0).mean()]
    })
    summary.columns = ["count", "mean_ret", "win_rate"]
    print(summary)

    print("\nWin Rate and Mean Return by Day 0 Return Percentile:")
    df["d0_ret_bucket"] = pd.qcut(df["day0_ret"], 4, labels=["Q1_Down", "Q2", "Q3", "Q4_Up"])
    summary = df.groupby("d0_ret_bucket", observed=True).agg({
        "ret_10d_short": ["count", "mean", lambda x: (x > 0).mean()]
    })
    summary.columns = ["count", "mean_ret", "win_rate"]
    print(summary)

if __name__ == "__main__":
    main()
