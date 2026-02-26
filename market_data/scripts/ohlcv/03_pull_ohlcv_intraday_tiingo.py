from __future__ import annotations
import argparse
import sys
import time
import os
from datetime import datetime, timedelta, timezone, date as date_cls
import pathlib
from pathlib import Path
from typing import List, Optional, Tuple
import concurrent.futures
from concurrent.futures import ThreadPoolExecutor, as_completed
import pandas as pd
import requests
from requests.exceptions import RequestException

# Adjust path
ROOT_DIR = Path(__file__).resolve().parents[3]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from utilities.env_loader import load_env, require_env
from utilities.rate_limiter import limiter_from_env
from utilities.alpha_vantage import fetch_intraday as av_fetch_intraday
from utilities.tiingo import fetch_intraday as tiingo_fetch_intraday
from utilities.provider_workers import default_workers_for_provider, normalize_provider_workers

# Load env
load_env()

def _read_tickers(path: Path) -> List[str]:
    if not path.exists():
        raise FileNotFoundError(f"Tickers file not found: {path}")
    
    if path.suffix.lower() in ('.csv', '.parquet'):
        if path.suffix.lower() == '.parquet':
            df = pd.read_parquet(path)
        else:
            df = pd.read_csv(path)
            
        col = None
        for c in ('ticker', 'symbol', 'tic'):
            if c in df.columns:
                col = c
                break
        
        if col:
            return df[col].dropna().astype(str).str.strip().str.upper().unique().tolist()
        raise ValueError(f"No ticker column in {path}")
        
    out = []
    for line in path.read_text().splitlines():
        s = line.strip()
        if s and not s.startswith('#'):
            out.append(s.upper())
    return sorted(list(dict.fromkeys(out)))

def _normalize_ts(s: pd.Series) -> pd.Series:
    ts = pd.to_datetime(s, errors='coerce', utc=True)
    return ts.dt.tz_convert('UTC').dt.tz_localize(None)

def _fetch_intraday(
    ticker: str, 
    start_date: str, 
    end_date: str, 
    token: str = None, 
    interval: str = '15min',
    max_retries: int = 5,
    backoff_base_s: float = 1.0,
    backoff_max_s: float = 60.0,
    rate_limit_sleep_s: float = 60.0,
    rate_limit_retries: int = 2,
    provider: str = 'tiingo'
) -> pd.DataFrame:
    
    if provider == 'alphavantage':
        if av_fetch_intraday is None:
            raise RuntimeError("alpha_vantage helper missing")
        df = av_fetch_intraday(ticker, interval=interval, outputsize='full', api_key=token)
        df = df.reset_index().rename(columns={'index': 'ts'})
        if 'ts' not in df.columns:
            return pd.DataFrame()
            
        df['ts'] = pd.to_datetime(df['ts'], errors='coerce')
        df = df.dropna(subset=['ts'])
        
        # Filter dates
        start_dt = pd.to_datetime(start_date)
        end_dt = pd.to_datetime(end_date)
        df = df[(df['ts'] >= start_dt) & (df['ts'] < end_dt)]
        
        # Standardize cols
        rename = {
            'date': 'ts', 'open': 'open', 'high': 'high', 'low': 'low', 
            'close': 'close', 'volume': 'volume', 'vwap': 'vwap'
        }
        df = df.rename(columns=rename)
        if 'ts' not in df.columns:
            return pd.DataFrame()
            
        df['ts'] = _normalize_ts(df['ts'])
        df['ticker'] = ticker
        
        keep = ['ticker', 'ts', 'open', 'high', 'low', 'close', 'volume', 'vwap']
        for c in keep:
            if c not in df.columns:
                df[c] = None
        return df[keep]
        
    elif provider == 'tiingo':
        if tiingo_fetch_intraday is None:
            raise RuntimeError("utilities.tiingo helper missing")
            
        # Simplified retry logic around the call
        return tiingo_fetch_intraday(
            ticker, 
            start_date=start_date, 
            end_date=end_date, 
            interval=interval,
            token=token
        )
    
    return pd.DataFrame()

def _asof_date(s: str) -> date_cls:
    if s.lower() == 'today':
        return datetime.now().date()
    return datetime.fromisoformat(s).date()

def main() -> int:
    ap = argparse.ArgumentParser(description='Pull intraday OHLCV from Tiingo (IEX)')
    default_workers = int(os.getenv('QM_WORKERS', '4'))
    if default_workers_for_provider:
        default_workers = default_workers_for_provider('tiingo', fallback=default_workers)
        
    ap.add_argument('--provider', choices=['alphavantage', 'tiingo'], default='tiingo')
    ap.add_argument('--tickers', help='Comma-separated ticker list')
    ap.add_argument('--tickers-file', help='Ticker list file (txt/csv/parquet)')
    ap.add_argument('--interval', default='15min', help='resampleFreq')
    ap.add_argument('--asof-date', default='today')
    ap.add_argument('--out-root', default=str(ROOT_DIR / 'market_data' / 'raw' / 'ohlcv_intraday' / 'tiingo'))
    ap.add_argument('--workers', type=int, default=default_workers)
    ap.add_argument('--append', action='store_true', default=True)
    ap.add_argument('--no-append', dest='append', action='store_false')
    ap.add_argument('--max-retries', type=int, default=5)
    ap.add_argument('--backoff-base-s', type=float, default=1.0)
    ap.add_argument('--backoff-max-s', type=float, default=60.0)
    ap.add_argument('--rate-limit-sleep-s', type=float, default=60.0)
    ap.add_argument('--rate-limit-retries', type=int, default=2)
    ap.add_argument('--rate-limit-rpm', type=int, default=0)
    ap.add_argument('--rate-limit-key', default='', help='Limiter key override (default: provider)')
    
    args = ap.parse_args()
    
    if normalize_provider_workers:
        args.workers, note = normalize_provider_workers(args.provider, args.workers, option_name='--workers')
        if note:
            print(note)
            
    # If QM_ENV_VAR is set, require it generally.
    if os.getenv("QM_ENV_VAR"):
        require_env("QM_ENV_VAR")
    
    if args.provider == 'tiingo':
        require_env("TIINGO_TOKEN")
    elif args.provider == 'alphavantage':
        require_env("ALPHA_VANTAGE_API_KEY")
    
    if args.tickers:
        tickers = [t.strip().upper() for t in args.tickers.split(",") if t.strip()]
    elif args.tickers_file:
        tickers = _read_tickers(Path(args.tickers_file))
    else:
        print("Error: must provide --tickers or --tickers-file")
        return 1

    if not tickers:
        print("[intraday] No tickers provided.", file=sys.stderr)
        return 2
        
    asof = _asof_date(args.asof_date)
    start_date = asof.isoformat()
    end_date = (asof + timedelta(days=1)).isoformat()
    
    out_dir = Path(args.out_root) / asof.isoformat()
    out_dir.mkdir(parents=True, exist_ok=True)
    
    out_path = out_dir / f"ohlcv_{args.interval}.parquet"
    failed_json = out_dir / 'failed.json'
    failed_txt = out_dir / 'failed.txt'
    
    frames = []
    failed = []
    
    # Provider token/key (must match provider)
    token: Optional[str] = None
    if args.provider == "tiingo":
        token = os.getenv("TIINGO_TOKEN") or os.getenv("TIINGO_API_KEY")
        if not token:
            raise RuntimeError("TIINGO_TOKEN missing in environment")
    elif args.provider == "alphavantage":
        token = os.getenv("ALPHA_VANTAGE_API_KEY") or os.getenv("ALPHAVANTAGE_API_KEY")
        if not token:
            raise RuntimeError("ALPHA_VANTAGE_API_KEY missing in environment")

    rate_key = (args.rate_limit_key or args.provider).strip()
    limiter = limiter_from_env(rate_key, rpm=args.rate_limit_rpm)
    
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futures = {}
        for t in tickers:
            if limiter:
                limiter.acquire()
            futures[ex.submit(_fetch_intraday, t, start_date, end_date, token, args.interval,
                               args.max_retries, args.backoff_base_s, args.backoff_max_s,
                               args.rate_limit_sleep_s, args.rate_limit_retries, args.provider)] = t
        
        for fut in as_completed(futures):
            t = futures[fut]
            try:
                df = fut.result()
                if not df.empty:
                    frames.append(df)
            except Exception as e:
                failed.append({'ticker': t, 'error': str(e)})
                print(f"[intraday] WARN: {t} failed: {e}", file=sys.stderr)
                
    if not frames:
        if failed:
            failed_json.write_text(pd.Series(failed).to_json(orient='records', indent=2) + "\n")
            failed_txt.write_text(
                "\n".join([f"{r.get('ticker','')}: {r.get('error','')}" for r in failed]) + "\n"
            )
            print(f"[intraday] No data fetched. failures={len(failed)} -> {failed_txt}", file=sys.stderr)
            for row in failed[:5]:
                print(f"[intraday] sample failure {row.get('ticker','')}: {row.get('error','')}", file=sys.stderr)
        else:
            print("[intraday] No data fetched.", file=sys.stderr)
        return 1
        
    new_df = pd.concat(frames, ignore_index=True)
    
    if args.append and out_path.exists():
        old = pd.read_parquet(out_path)
        out = pd.concat([old, new_df], ignore_index=True)
    else:
        out = new_df
        
    # Dedupe
    out = out.drop_duplicates(subset=['ticker', 'ts'], keep='last').sort_values(['ticker', 'ts'])
    out.to_parquet(out_path, index=False)
    
    if failed:
        failed_json.write_text(pd.Series(failed).to_json(orient='records', indent=2) + "\n")
        failed_txt.write_text(
            "\n".join([f"{r.get('ticker','')}: {r.get('error','')}" for r in failed]) + "\n"
        )
        
    print(f"[intraday] Wrote {len(out)} rows -> {out_path}")
    return 0

if __name__ == '__main__':
    sys.exit(main())
