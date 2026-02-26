"""
Enrich classified events with OHLCV data, structural factors, and fundamentals.
Produces a 'Master Research Table' for the Grid Runner.
Uses historical backtest results as the base event set.
"""

import os
import sys
import pandas as pd
import numpy as np
from pathlib import Path
from tqdm import tqdm

# Add root to path
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from LeapFrog.lib import io_utils, ohlcv, fundamentals

def main():
    events_path = "LeapFrog/data/backtests/reports/detailed_full_backtest_3m_final.csv"
    # Using the snapshot from the backtest run which has the offering_usd
    step03_path = "LeapFrog/data/backtests/snapshots/full_backtest_3m_final/step03.parquet"
    
    if not os.path.exists(events_path):
        print(f"Error: {events_path} not found.")
        return

    print(f"Loading events from {events_path}...")
    events_df = pd.read_csv(events_path)
    
    # Load step03 to get offering_usd
    offering_data = {}
    if os.path.exists(step03_path):
        print(f"Loading offering metadata from {step03_path}...")
        s03 = pd.read_parquet(step03_path)
        # s03 may have duplicates for event_id if ingested multiple times? 
        # Pick the one with highest offering_usd or just drop_duplicates.
        s03 = s03.dropna(subset=["offering_usd"]).sort_values("offering_usd", ascending=False).drop_duplicates(subset=["event_id"])
        offering_data = s03.set_index("event_id")["offering_usd"].to_dict()

    unique_tickers = events_df["ticker"].unique()
    print(f"Processing {len(events_df)} events for {len(unique_tickers)} tickers...")

    enriched_rows = []
    
    for ticker in tqdm(unique_tickers):
        try:
            df_t = ohlcv.load_ticker_history(ticker)
        except Exception:
            continue
            
        if df_t is None or df_t.empty:
            continue
            
        df_t = df_t.sort_values("date").reset_index(drop=True)
        ticker_events = events_df[events_df["ticker"] == ticker]
        
        for _, event in ticker_events.iterrows():
            announce_date = str(event["announce_date"])
            
            # Find Day 0 row
            matches = df_t[df_t["date"] <= announce_date]
            if matches.empty:
                continue
            
            day0_idx = matches.index[-1]
            day0_row = df_t.iloc[day0_idx]
            
            # We need Day -1 for ADV and Vol
            if day0_idx == 0:
                continue
            day_minus_1_row = df_t.iloc[day0_idx - 1]
            
            row = event.to_dict()
            row["day0_date"] = day0_row["date"]
            row["day0_open"] = day0_row["open"]
            row["day0_high"] = day0_row["high"]
            row["day0_low"] = day0_row["low"]
            row["day0_close"] = day0_row["close"]
            row["day_m1_close"] = day_minus_1_row["close"]
            
            # Factors
            row["adv_usd"] = day_minus_1_row.get("adv_usd_20d", 0)
            row["vol_20d"] = day_minus_1_row.get("vol_20d", 0)
            row["atr_14"] = day_minus_1_row.get("atr_14", 0)
            row["gap_pct"] = (day0_row["open"] / day_minus_1_row["close"]) - 1 if day_minus_1_row["close"] > 0 else 0
            row["day0_ret"] = (day0_row["close"] / day0_row["open"]) - 1 if day0_row["open"] > 0 else 0
            
            # Market Cap and Offering Size
            mcap = fundamentals.load_market_cap(ticker, announce_date)
            row["market_cap_usd"] = mcap
            
            offering_usd = offering_data.get(event["event_id"])
            if offering_usd:
                row["offering_usd"] = offering_usd
                if mcap and mcap > 0:
                    row["offering_size_pct_mcap"] = offering_usd / mcap
                else:
                    row["offering_size_pct_mcap"] = np.nan
            else:
                row["offering_usd"] = np.nan
                row["offering_size_pct_mcap"] = np.nan

            # 15-day path
            path_window = 16 
            future_data = df_t.iloc[day0_idx : day0_idx + path_window]
            
            for i in range(len(future_data)):
                f_row = future_data.iloc[i]
                row[f"path_close_{i}"] = f_row["close"]
                row[f"path_open_{i}"] = f_row["open"]
                row[f"path_high_{i}"] = f_row["high"]
                row[f"path_low_{i}"] = f_row["low"]
            
            row["path_len"] = len(future_data)
            enriched_rows.append(row)

    enriched_df = pd.DataFrame(enriched_rows)
    out_path = "LeapFrog/data/backtests/research/master_event_table.parquet"
    enriched_df.to_parquet(out_path)
    print(f"Enriched table saved to {out_path} ({len(enriched_df)} rows)")

if __name__ == "__main__":
    main()