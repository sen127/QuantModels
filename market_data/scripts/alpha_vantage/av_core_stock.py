#!/usr/bin/env python3
"""CLI wrapper for Alpha Vantage core stock time series."""

from __future__ import annotations

import argparse
import sys
import json
from pathlib import Path

# Add root to path
ROOT_DIR = Path(__file__).resolve().parents[3]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from utilities.env_loader import load_env
from utilities.alpha_vantage import fetch_daily, fetch_intraday

def main():
    load_env()
    
    ap = argparse.ArgumentParser(description='Alpha Vantage Core Stock CLI')
    ap.add_argument('--symbol', required=True, help='Ticker symbol')
    ap.add_argument('--mode', choices=['daily', 'intraday'], default='daily')
    ap.add_argument('--interval', default='15min', help='Interval for intraday (1min, 5min, 15min, 30min, 60min)')
    ap.add_argument('--outputsize', choices=['compact', 'full'], default='full')
    ap.add_argument('--json', action='store_true', help='Output as JSON')
    
    args = ap.parse_args()
    
    try:
        if args.mode == 'daily':
            df = fetch_daily(args.symbol, outputsize=args.outputsize)
        else:
            df = fetch_intraday(args.symbol, interval=args.interval, outputsize=args.outputsize)
            
        if args.json:
            # Convert index to string for JSON
            df.index = df.index.astype(str)
            print(df.to_json(orient='index', date_format='iso', indent=2))
        else:
            print(df.tail(20).to_string())
            
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

if __name__ == '__main__':
    main()
