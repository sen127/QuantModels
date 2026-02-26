from __future__ import annotations
import sys
import pathlib
from pathlib import Path

# Adjust path to import from root
ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

import argparse
import json
import gzip
import os
import time
import random
from typing import Any, Dict, List
import pandas as pd
import requests
from requests.auth import HTTPBasicAuth

from utilities.env_loader import load_env, require_env
from market_data.utilities.factset_rate_limiter import get_rate_limiter

BASE_URL_DEFAULT = 'https://api.factset.com'

def idlookup(
    query: str, 
    limit: int = 5, 
    timeout: int = 30, 
    retries: int = 3
) -> Dict[str, Any]:
    
    base_url = os.getenv('FACTSET_BASE_URL', BASE_URL_DEFAULT).rstrip('/')
    url = f"{base_url}/idsearch/v1/idsearch"
    
    body = {
        'query': {
            'pattern': query,
            'entities': ['equities']
        },
        'settings': {
            'result_limit': limit
        }
    }
    
    auth = HTTPBasicAuth(require_env('FACTSET_USERNAME'), require_env('FACTSET_API_KEY'))
    
    last_err = None
    for attempt in range(retries + 1):
        limiter = get_rate_limiter()
        if limiter:
            limiter.acquire()
        
        try:
            r = requests.post(url, json=body, auth=auth, timeout=timeout, headers={'Accept': 'application/json'})
            
            if r.status_code in (429, 500, 502, 503, 504) and attempt < retries:
                sleep_s = (min(8.0, 0.5 * (2 ** attempt))) * (1 + random.random() * 0.25)
                time.sleep(sleep_s)
                continue
                
            r.raise_for_status()
            return r.json()
            
        except Exception as e:
            last_err = e
            if attempt < retries:
                sleep_s = (min(8.0, 0.5 * (2 ** attempt))) * (1 + random.random() * 0.25)
                time.sleep(sleep_s)
                continue
    
    if last_err:
        raise last_err
    raise RuntimeError("idlookup failed")

def load_tickers(path: Path) -> List[str]:
    lines = path.read_text(encoding='utf-8').splitlines()
    result = []
    for line in lines:
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        result.append(line.strip().upper())
    return result

def extract_results(payload: Any) -> List[Dict[str, Any]]:
    if isinstance(payload, dict):
        ta = payload.get('typeahead')
        if isinstance(ta, dict):
            r = ta.get('results')
            if isinstance(r, list):
                return [x for x in r if isinstance(x, dict)]
        elif isinstance(ta, list):
            return [x for x in ta if isinstance(x, dict)]
            
        d = payload.get('data')
        if isinstance(d, dict):
            r = d.get('results')
            if isinstance(r, list):
                return [x for x in r if isinstance(x, dict)]
            r2 = d.get('data')
            if isinstance(r2, list):
                return [x for x in r2 if isinstance(x, dict)]
        elif isinstance(d, list):
            return [x for x in d if isinstance(x, dict)]
            
    return []

def choose_best(results: List[Dict[str, Any]], query: str) -> Dict[str, Any] | None:
    if not results:
        return None
    
    def score(r: Dict[str, Any]) -> tuple[int, int]:
        sym = str(r.get('symbol') or '')
        tkr = str(r.get('ticker') or '')
        s1 = 1 if sym.endswith('-US') else 0
        s2 = 1 if tkr.upper() == query.upper() else 0
        return (s1, s2)
    
    return max(results, key=score)

def main() -> None:
    root = load_env()
    
    ap = argparse.ArgumentParser(description='Build identifier spine using FactSet ID Lookup')
    ap.add_argument('--tickers', default=str(root / 'market_data' / 'processed' / 'tickers' / 'ticker_universe.txt'), help='Path to text file with tickers (one per line)')
    ap.add_argument('--out-path', default=str(root / 'market_data' / 'processed' / 'factset_id_ticker_mapping.parquet'), help='Output parquet path')
    ap.add_argument('--append', action='store_true', help='Append to existing parquet (merge on query) instead of replacing')
    ap.add_argument('--only-missing', action='store_true', help='Skip tickers already present in the output parquet')
    ap.add_argument('--limit', type=int, default=5, help='Max results per ticker (default: 5)')
    
    default_sleep = float(os.getenv('FACTSET_REQUEST_SLEEP', '0'))
    ap.add_argument('--sleep', type=float, default=default_sleep, help='Sleep seconds between requests (default: 0)')
    ap.add_argument('--timeout', type=int, default=30, help='HTTP timeout seconds (default: 30)')
    ap.add_argument('--retries', type=int, default=3, help='Retries on 429/5xx (default: 3)')
    ap.add_argument('--resume', action='store_true', help='Skip tickers that already have raw files for today')
    ap.add_argument('--max', type=int, default=None, help='Limit number of tickers processed (default: None)')
    
    args = ap.parse_args()
    
    tickers_path = Path(args.tickers)
    if not tickers_path.exists():
        raise FileNotFoundError(f"Ticker file not found: {tickers_path}")
    
    tickers = load_tickers(tickers_path)
    
    if args.max and args.max > 0:
        tickers = tickers[:args.max]
        print(f"Truncated to first {len(tickers)} tickers due to --max")
    
    out_path = Path(args.out_path)
    
    if args.only_missing and out_path.exists():
        args.append = True
        
        # Load existing tickers to filter
        existing = pd.read_parquet(out_path)
        if 'query' in existing.columns:
            seen = set(existing['query'].dropna().astype(str).str.upper().tolist())
            before = len(tickers)
            tickers = [t for t in tickers if t.upper() not in seen]
            print(f"Filtered to {len(tickers)} missing tickers (from {before})")
            
    print(f"Loaded {len(tickers)} tickers")
    
    if args.only_missing and not tickers:
        print("No missing tickers. Nothing to do.")
        return

    date_dir = time.strftime('%Y-%m-%d')
    raw_dir = root / 'market_data' / 'raw' / 'idlookup' / date_dir
    raw_dir.mkdir(parents=True, exist_ok=True)
    
    rows = []
    failures = []
    run_ts = time.strftime('%Y%m%d_%H%M%S')
    
    for i, t in enumerate(tickers, start=1):
        if args.resume:
            existing = list(raw_dir.glob(f"idsearch__{t}__*.json.gz"))
            if existing:
                continue
        
        try:
            payload = idlookup(t, limit=args.limit, timeout=args.timeout, retries=args.retries)
            
            pulled_at = time.strftime('%Y%m%d_%H%M%S')
            raw_path = raw_dir / f"idsearch__{t}__{pulled_at}.json.gz"
            
            with gzip.open(raw_path, 'wt', encoding='utf-8') as f:
                json.dump(payload, f, separators=(',', ':'))
                
            results = extract_results(payload)
            best = choose_best(results, t)
            
            if not best:
                failures.append({'query': t, 'error': 'parse_empty'})
            else:
                rows.append({
                    'query': t,
                    'name': best.get('name'),
                    'symbol': best.get('symbol'),
                    'ticker': best.get('ticker'),
                    'fds_id': best.get('fds_id'),
                    'entity_id': best.get('entity_id'),
                    'index': best.get('index'),
                    'pulled_at': pulled_at
                })
                
            if args.sleep and args.sleep > 0:
                time.sleep(args.sleep)
                
            if i % 250 == 0:
                print(f"Progress: {i}/{len(tickers)} resolved={len(rows)} failures={len(failures)}")
                
        except Exception as e:
            print(f"!!! Error for {t}: {e}")
            failures.append({'query': t, 'error': f"{str(e)[:400]}"})
    
    if failures:
        fail_path = root / 'market_data' / 'processed' / f"idlookup_failed__{run_ts}.csv"
        pd.DataFrame(failures).to_csv(fail_path, index=False)
        print(f"Wrote failures: {fail_path} ({len(failures)} rows)")

    if not rows and not failures:
         # Maybe we resumed everything?
         print("No tickers processed (all resumed or empty list).")
         return
    elif not rows:
        raise RuntimeError("No identifiers resolved. Check inputs or API access.")
        
    df = pd.DataFrame(rows).drop_duplicates(subset=['query'], keep='last')

if __name__ == '__main__':
    main()
