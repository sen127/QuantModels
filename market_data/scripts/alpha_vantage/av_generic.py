#!/usr/bin/env python3
"""CLI wrapper for Alpha Vantage generic endpoints."""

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
from utilities.alpha_vantage import fetch_raw

def main():
    load_env()
    
    # This script serves as a template for many AV categories
    # Each specific wrapper (crypto, forex, etc.) can be a symlink or a small wrapper
    # that sets the default function prefix.
    
    script_name = Path(__file__).name
    category = script_name.replace('av_', '').replace('.py', '').upper()
    
    ap = argparse.ArgumentParser(description=f'Alpha Vantage {category} CLI')
    ap.add_argument('--function', required=True, help='AV function name (e.g., CURRENCY_EXCHANGE_RATE)')
    ap.add_argument('--params', nargs='*', help='Key=Value pairs for additional parameters')
    
    args = ap.parse_args()
    
    params = {}
    if args.params:
        for p in args.params:
            if '=' in p:
                k, v = p.split('=', 1)
                params[k] = v
                
    try:
        data = fetch_raw(args.function, params)
        print(json.dumps(data, indent=2))
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

if __name__ == '__main__':
    main()
