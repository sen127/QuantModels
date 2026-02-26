#!/usr/bin/env python3
"""CLI wrapper for Alpha Vantage Options endpoints."""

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
from utilities.alpha_vantage import fetch_realtime_options_raw, fetch_historical_options_raw

def main():
    load_env()
    
    ap = argparse.ArgumentParser(description='Alpha Vantage Options CLI')
    ap.add_argument('--symbol', required=True, help='Ticker symbol')
    ap.add_argument('--mode', choices=['realtime', 'historical'], default='realtime')
    ap.add_argument('--date', help='YYYY-MM-DD for historical mode')
    ap.add_argument('--contract', help='Specific contract ID (optional)')
    ap.add_argument('--no-greeks', action='store_false', dest='require_greeks', help='Exclude greeks in realtime')
    
    args = ap.parse_args()
    
    try:
        if args.mode == 'realtime':
            data = fetch_realtime_options_raw(
                args.symbol, 
                require_greeks=args.require_greeks,
                contract=args.contract
            )
        else:
            data = fetch_historical_options_raw(
                args.symbol,
                date=args.date
            )
            
        print(json.dumps(data, indent=2))
            
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

if __name__ == '__main__':
    main()
