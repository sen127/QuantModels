"""
Grid Runner for LeapFrog Strategy Research.
Iterates through all combinations of liquidity, event types, timing, hold, direction, and DEAL SIZE.
Computes 10-day paths and core performance metrics.
"""

import os
import sys
import pandas as pd
import numpy as np
from datetime import datetime
from pathlib import Path
from tqdm import tqdm

def calculate_metrics(df, ret_col):
    if df.empty:
        return {
            "count": 0, "win_rate": 0, "mean_ret": 0, "median_ret": 0,
            "sharpe": 0, "profit_factor": 0, "max_dd": 0
        }
    
    rets = df[ret_col].dropna()
    if len(rets) == 0:
        return {"count": 0, "win_rate": 0, "mean_ret": 0, "median_ret": 0, "sharpe": 0, "profit_factor": 0, "max_dd": 0}
        
    win_rate = (rets > 0).mean()
    mean_ret = rets.mean()
    median_ret = rets.median()
    std_ret = rets.std() if len(rets) > 1 else 0
    sharpe = (mean_ret / std_ret * np.sqrt(252)) if std_ret > 0 else 0
    
    pos_rets = rets[rets > 0]
    neg_rets = rets[rets < 0]
    profit_factor = (pos_rets.sum() / abs(neg_rets.sum())) if len(neg_rets) > 0 and neg_rets.sum() != 0 else np.inf
    
    # Simple cumulative DD
    cum_rets = rets.cumsum()
    max_dd = (cum_rets.cummax() - cum_rets).max()
    
    return {
        "count": len(rets),
        "win_rate": round(win_rate, 4),
        "mean_ret": round(mean_ret, 6),
        "median_ret": round(median_ret, 6),
        "sharpe": round(sharpe, 4),
        "profit_factor": round(profit_factor, 4),
        "max_dd": round(max_dd, 4)
    }

def main():
    master_path = "LeapFrog/data/backtests/research/master_event_table.parquet"
    if not os.path.exists(master_path):
        print(f"Error: {master_path} not found. Run 01_enrich_events.py first.")
        return

    df = pd.read_parquet(master_path)
    print(f"Loaded {len(df)} enriched events.")
    
    # Define Parameter Grid
    liquidity_tiers = {
        "baseline": (df["adv_usd"] >= 1_000_000) & (df["day0_close"] >= 1),
        "clean": (df["adv_usd"] >= 10_000_000) & (df["day0_close"] >= 3),
        "institutional": (df["adv_usd"] >= 25_000_000) & (df["day0_close"] >= 5),
    }
    
    event_type_groups = {
        "ALL": df["event_type"].isin(["FOLLOW_ON_UNDERWRITTEN", "REGISTERED_DIRECT", "PIPE_PRIVATE_PLACEMENT", "ATM"]),
        "RD": df["event_type"] == "REGISTERED_DIRECT",
        "FO": df["event_type"] == "FOLLOW_ON_UNDERWRITTEN",
        "PIPE": df["event_type"] == "PIPE_PRIVATE_PLACEMENT",
    }
    
    deal_size_buckets = {
        "any": pd.Series(True, index=df.index),
        "small": df["offering_size_pct_mcap"] < 0.02,
        "mid": (df["offering_size_pct_mcap"] >= 0.02) & (df["offering_size_pct_mcap"] < 0.05),
        "large": df["offering_size_pct_mcap"] >= 0.05,
    }

    entry_timings = ["D0_Close", "D1_Open", "D1_Close"]
    hold_periods = [1, 2, 3, 5, 10, 15]
    directions = ["Long", "Short"]
    
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = Path(f"LeapFrog/data/backtests/research/grid_runs/run_{timestamp}")
    run_dir.mkdir(parents=True, exist_ok=True)
    
    grid_results = []
    path_data = []

    total_combos = len(liquidity_tiers) * len(event_type_groups) * len(deal_size_buckets) * len(entry_timings) * len(hold_periods) * len(directions)
    print(f"Running grid search with {total_combos} combinations...")

    for liq_name, liq_mask in liquidity_tiers.items():
        for et_name, et_mask in event_type_groups.items():
            for size_name, size_mask in deal_size_buckets.items():
                base_mask = liq_mask & et_mask & size_mask
                filtered_df = df[base_mask].copy()
                
                if filtered_df.empty: continue
                
                for entry in entry_timings:
                    for hold in hold_periods:
                        for side in directions:
                            prefix = f"{liq_name}_{et_name}_{size_name}_{entry}_H{hold}_{side}"
                            
                            trade_rets = []
                            valid_paths = []
                            
                            for _, row in filtered_df.iterrows():
                                try:
                                    if entry == "D0_Close":
                                        entry_price = row["path_close_0"]
                                        entry_idx = 0
                                    elif entry == "D1_Open":
                                        entry_price = row["path_open_1"]
                                        entry_idx = 1
                                    elif entry == "D1_Close":
                                        entry_price = row["path_close_1"]
                                        entry_idx = 1
                                    else: continue
                                    
                                    exit_idx = entry_idx + hold
                                    if f"path_close_{exit_idx}" not in row or np.isnan(row[f"path_close_{exit_idx}"]):
                                        continue
                                        
                                    exit_price = row[f"path_close_{exit_idx}"]
                                    if entry_price <= 0: continue
                                    
                                    raw_ret = (exit_price / entry_price) - 1
                                    trade_ret = raw_ret if side == "Long" else -raw_ret
                                    trade_rets.append(trade_ret)
                                    
                                    row_path = []
                                    for k in range(16):
                                        if f"path_close_{k}" in row and not np.isnan(row[f"path_close_{k}"]):
                                            p_ret = (row[f"path_close_{k}"] / entry_price) - 1
                                            row_path.append(p_ret if side == "Long" else -p_ret)
                                        else:
                                            row_path.append(np.nan)
                                    valid_paths.append(row_path)
                                    
                                except: continue
                            
                            if not trade_rets: continue
                            
                            # Metrics
                            temp_df = pd.DataFrame({"ret": trade_rets})
                            metrics = calculate_metrics(temp_df, "ret")
                            metrics.update({
                                "liquidity": liq_name,
                                "event_type": et_name,
                                "deal_size": size_name,
                                "entry": entry,
                                "hold": hold,
                                "side": side,
                                "config_id": prefix
                            })
                            grid_results.append(metrics)
                            
                            if valid_paths:
                                avg_path = np.nanmean(valid_paths, axis=0)
                                path_entry = {
                                    "config_id": prefix,
                                    "liquidity": liq_name,
                                    "event_type": et_name,
                                    "deal_size": size_name,
                                    "entry": entry,
                                    "hold": hold,
                                    "side": side
                                }
                                for k, val in enumerate(avg_path):
                                    path_entry[f"d{k}"] = val
                                path_data.append(path_entry)

    if not grid_results:
        print("No valid grid results produced. Check filters and data.")
        return

    results_df = pd.DataFrame(grid_results)
    paths_df = pd.DataFrame(path_data)
    
    results_df.to_parquet(run_dir / "summary_results.parquet")
    paths_df.to_parquet(run_dir / "average_paths.parquet")
    
    # Enforce minimum sample size for ranking
    valid_configs = results_df[results_df["count"] >= 30].copy()
    if not valid_configs.empty:
        top_20 = valid_configs.sort_values("mean_ret", ascending=False).head(20)
        top_20.to_csv(run_dir / "top_20_configs.csv", index=False)
        
        print(f"Grid search complete. Results saved to {run_dir}")
        print("\nTop 5 Configs (N >= 30) by Mean Return:")
        print(top_20[["config_id", "count", "win_rate", "mean_ret", "sharpe"]].head(5).to_string(index=False))
    else:
        print(f"Grid search complete. No configs met the minimum count threshold (N >= 30).")

if __name__ == "__main__":
    main()
