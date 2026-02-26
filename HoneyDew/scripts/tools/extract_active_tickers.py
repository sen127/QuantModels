#!/usr/bin/env python3
import pandas as pd
import os
import sys
from pathlib import Path

def main():
    root = Path(__file__).resolve().parents[2]
    actions_path = root / "data/live/step114/signals/latest_actions.csv"
    cands_path = root / "data/live/step114/signals/latest_candidates.csv"
    pos_path = root / "data/live/step114/state/active_positions.csv"
    
    active = []
    new_signal = False
    
    if actions_path.exists():
        try:
            df = pd.read_csv(actions_path)
            if not df.empty:
                active += df['ticker'].unique().tolist()
                if (df['action'] == 'ENTER').any():
                    new_signal = True
        except: pass
        
    if cands_path.exists():
        try:
            df = pd.read_csv(cands_path)
            if not df.empty:
                active += df[df['signal_state'].isin(['CONFIRMED', 'WATCH'])]['ticker'].unique().tolist()
        except: pass
        
    if pos_path.exists():
        try:
            df = pd.read_csv(pos_path)
            if not df.empty:
                active += df['ticker'].unique().tolist()
        except: pass
        
    tickers = ",".join(list(set([str(t).upper().strip() for t in active if t])))
    
    if new_signal:
        print(f"NEW_SIGNAL_DETECTED|{tickers}")
    else:
        print(tickers)

if __name__ == "__main__":
    main()
