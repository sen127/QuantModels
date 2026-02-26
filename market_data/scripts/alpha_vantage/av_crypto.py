#!/usr/bin/env python3
"""CLI wrapper for Alpha Vantage Crypto endpoints."""
from __future__ import annotations
import argparse
import sys
import json
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[3]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from utilities.env_loader import load_env
from utilities.alpha_vantage import fetch_raw

def main():
    load_env()
    ap = argparse.ArgumentParser(description='Alpha Vantage Crypto CLI')
    ap.add_argument('--symbol', required=True, help='e.g., BTC')
    ap.add_argument('--market', default='USD')
    ap.add_argument('--function', choices=['DIGITAL_CURRENCY_DAILY', 'DIGITAL_CURRENCY_WEEKLY', 'DIGITAL_CURRENCY_MONTHLY'], default='DIGITAL_CURRENCY_DAILY')
    args = ap.parse_args()
    
    try:
        data = fetch_raw(args.function, {'symbol': args.symbol, 'market': args.market})
        print(json.dumps(data, indent=2))
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

if __name__ == '__main__':
    main()
