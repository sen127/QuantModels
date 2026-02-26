"""
Visualize average 10-day paths for top grid configurations.
"""

import os
import sys
import pandas as pd
import numpy as np
from pathlib import Path

def main():
    # Find latest run
    run_dirs = sorted(Path("LeapFrog/data/backtests/research/grid_runs").glob("run_*"))
    if not run_dirs:
        print("No grid runs found.")
        return
    
    run_dir = run_dirs[-1]
    print(f"Loading paths from {run_dir}...")
    
    paths_df = pd.read_parquet(run_dir / "average_paths.parquet")
    results_df = pd.read_parquet(run_dir / "summary_results.parquet")
    
    # Merge to get Sharpe
    df = paths_df.merge(results_df[["config_id", "sharpe", "count"]], on="config_id")
    
    # Select interesting configs
    # 1. Top Sharpe overall
    # 2. Top PIPE configs
    
    top_configs = df[df["count"] >= 50].sort_values("sharpe", ascending=False).head(10)
    
    print("\nAverage Cumulative Return Paths (Day 0 to Day 15):")
    cols = ["config_id", "count", "sharpe"] + [f"d{i}" for i in range(16)]
    
    # Format decimals for display
    pd.options.display.float_format = '{:,.4f}'.format
    print(top_configs[cols].to_string(index=False))

if __name__ == "__main__":
    main()
