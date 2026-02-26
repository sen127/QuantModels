#!/usr/bin/env python3
import os
import sys
import pandas as pd
import numpy as np
from pathlib import Path
from scipy.stats import spearmanr

ROOT_DIR = Path(__file__).resolve().parents[3]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from utilities.data_access.ohlcv_daily import get_ohlcv_daily

OUT_DIR = Path("HoneyDew/data/backtests/reports/score_calibration")
OUT_DIR.mkdir(parents=True, exist_ok=True)

# Collect all available decision tapes
TAPE_FILES = [
    Path("HoneyDew/data/backtests/step114/step114_quickcheck_both_20260211_063258/tape/decision_tape.csv"),
    Path("HoneyDew/data/backtests/step114/step114_quickcheck_from_step99_20260211_063722/tape/decision_tape.csv"),
    Path("HoneyDew/data/backtests/step114/step114_quickcheck_relaxed_both_20260211_063355/tape/decision_tape.csv"),
    Path("HoneyDew/data/backtests/step114/step114_quickcheck_trust99_20260211_063811/tape/decision_tape.csv"),
    Path("HoneyDew/data/backtests/step114/step114_quickcheck_trust99_20260211_063847/tape/decision_tape.csv"),
    Path("HoneyDew/data/backtests/step114/step114_quickcheck/tape/decision_tape.csv"),
    Path("HoneyDew/data/backtests/step114/step114_replay_v1/replay/both/tape/decision_tape.csv"),
    Path("HoneyDew/data/backtests/step114/step114_replay_v1/replay/long_only/tape/decision_tape.csv"),
    Path("HoneyDew/data/backtests/step114/step114_replay_v1/replay/short_only/tape/decision_tape.csv")
]

def load_ohlcv_map(tickers, start_date, end_date):
    raw = get_ohlcv_daily(
        tickers,
        start_date=start_date,
        end_date=end_date,
        source_order_override=["db"],
    )
    if raw is None or raw.empty:
        return {}
    out = {}
    df = raw.copy()
    df["ticker"] = df["ticker"].astype(str).str.upper().str.strip()
    for t, grp in df.groupby("ticker", sort=False):
        g = grp.copy()
        g.columns = [c.lower() for c in g.columns]
        g["date_clean"] = pd.to_datetime(g["date"], errors="coerce").dt.date
        g = g.sort_values("date_clean")
        out[t] = g
    return out

def main():
    all_dfs = []
    for tape_path in TAPE_FILES:
        if tape_path.exists():
            all_dfs.append(pd.read_csv(tape_path, low_memory=False))
    
    if not all_dfs:
        return
        
    df = pd.concat(all_dfs, ignore_index=True)
    df["ticker"] = df["ticker"].astype(str).str.upper()
    
    # Diagnostic columns
    needed_cols = ["ticker", "asof_date", "side", "side_score", "watch_score", "mark_price", "vwap_dist_pct", "decision", "candidate_pass", "signal_state"]
    df = df[[c for c in needed_cols if c in df.columns]].copy()
    
    unique_tickers = sorted(df["ticker"].dropna().astype(str).str.upper().unique().tolist())
    asof_dates = pd.to_datetime(df["asof_date"], errors="coerce").dropna()
    if len(asof_dates) == 0 or not unique_tickers:
        return
    start_date = (asof_dates.min() - pd.Timedelta(days=40)).date()
    end_date = (asof_dates.max() + pd.Timedelta(days=40)).date()
    print(f"Pre-loading OHLCV from DB for {len(unique_tickers)} tickers...")
    ohlcv_cache = load_ohlcv_map(unique_tickers, start_date=start_date, end_date=end_date)

    final_events = []
    for idx, row in df.iterrows():
        t = row["ticker"]
        if t not in ohlcv_cache: continue
        ohlcv = ohlcv_cache[t]
        asof_d = pd.to_datetime(row["asof_date"]).date()
        mask = ohlcv["date_clean"] >= asof_d
        if not mask.any(): continue
        
        idx_start = np.where(mask)[0][0]
        target_idx_pos = idx_start + 10
        if target_idx_pos < len(ohlcv):
            exit_px = float(ohlcv.iloc[target_idx_pos]["close"])
            if exit_px <= 0: continue
            
            entry_px = float(pd.to_numeric(row.get("mark_price"), errors="coerce"))
            if not np.isfinite(entry_px) or entry_px <= 0: continue
            
            side = str(row["side"]).upper()
            ret_10d = (exit_px / entry_px) - 1.0 if side == "LONG" else (entry_px / exit_px) - 1.0
            
            # Step 5 directional metric: signed VWAP distance
            v_dist = pd.to_numeric(row.get("vwap_dist_pct"), errors="coerce")
            step5_dir_score = v_dist if side == "LONG" else -v_dist
            
            final_events.append({
                "ticker": t, "asof_date": row["asof_date"], "side": side,
                "side_score": row.get("side_score"),
                "watch_score": row.get("watch_score"),
                "step5_dir_score": step5_dir_score,
                "ret_10d": ret_10d,
                "decision": row.get("decision")
            })

    analysis_df = pd.DataFrame(final_events).drop_duplicates(subset=["ticker", "asof_date", "side"]).dropna(subset=["side_score", "watch_score", "ret_10d"])
    
    # --- DIAGNOSTIC A: Variation of Step 5 score ---
    s5 = analysis_df["watch_score"]
    print("\n--- DIAGNOSTICS: Step 5 Watch Score ---")
    print(f"N total: {len(s5)}")
    print(f"Missing rate: {s5.isna().mean():.4f}")
    print(f"Unique values: {s5.nunique()}")
    print(f"Min: {s5.min()} | Max: {s5.max()} | Mean: {s5.mean():.4f}")
    print("Top 5 value counts:")
    print(s5.value_counts(dropna=False).head(5))

    # --- DIAGNOSTIC C: ret_10d variation ---
    r10 = analysis_df["ret_10d"]
    print(f"\n--- DIAGNOSTICS: Ret 10d ---")
    print(f"Unique values: {r10.nunique()}")
    print(f"Range: {r10.min():.4f} to {r10.max():.4f}")

    # Subsets for correlation
    trade_now_df = analysis_df[analysis_df["decision"] == "TRADE_NOW"].copy()
    
    for label, sub_df in [("ALL", analysis_df), ("TRADE_NOW", trade_now_df)]:
        if len(sub_df) < 5: continue
        
        # Normalize within subset
        sub_df["watch_score_norm"] = sub_df.groupby("asof_date")["watch_score"].rank(pct=True)
        
        c114, _ = spearmanr(sub_df["side_score"], sub_df["ret_10d"], nan_policy="omit")
        c5_raw, _ = spearmanr(sub_df["watch_score"], sub_df["ret_10d"], nan_policy="omit")
        c5_norm, _ = spearmanr(sub_df["watch_score_norm"], sub_df["ret_10d"], nan_policy="omit")
        c5_dir, _ = spearmanr(sub_df["step5_dir_score"], sub_df["ret_10d"], nan_policy="omit")
        
        print(f"\n--- SPEARMAN CORRELATIONS ({label}, N={len(sub_df)}) ---")
        print(f"Step 114 (Side Score)  vs Ret 10d: {c114:.4f}")
        print(f"Step 5   (Watch Score) vs Ret 10d: {c5_raw:.4f} (Raw)")
        print(f"Step 5   (Watch Norm)  vs Ret 10d: {c5_norm:.4f} (Norm)")
        print(f"Step 5   (Dir VWAP)    vs Ret 10d: {c5_dir:.4f} (Directional)")

    # Save summary
    analysis_df.to_csv(OUT_DIR / "diagnostic_calibration_report.csv", index=False)

if __name__ == "__main__":
    main()
