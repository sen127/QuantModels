from __future__ import annotations
import argparse
import concurrent.futures as cf
import os
import sys
import time
import pathlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import pandas as pd

# Adjust path to import from root
ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from market_data.utilities.factset_http import request_with_retry
from market_data.utilities.io_utils import (
    compact_staging, gzip_write_json, raw_exists, safe_mkdir, write_failures_csv
)
from market_data.utilities.stach_parse import (
    extract_meta, extract_tables, table_context, table_key_values, table_rows_to_records
)
from utilities.env_loader import load_env

def _base_url() -> str:
    return os.getenv('FACTSET_BASE_URL', 'https://api.factset.com').rstrip('/')

def _endpoint_url() -> str:
    return f"{_base_url()}/report/overview/v1/profile"

def _raw_path(raw_dir: Path, date_dir: str, entity_id: str, ts: str) -> Path:
    return raw_dir / date_dir / f"profile__{entity_id}__{ts}.json.gz"

def _norm_key(k: str) -> str:
    return "".join(ch for ch in k.lower() if ch.isalnum() or ch == '_')

def _pick(d: Dict[str, Any], *keys: str) -> Any:
    for k in keys:
        if k in d and d[k] is not None:
            val = str(d[k]).strip()
            if val != "":
                return d[k]
    return None

def _failure(entity_id: str, error_type: str, message: str, status: Optional[int] = None) -> Dict[str, Any]:
    return {
        'entity_id': entity_id,
        'error_type': error_type,
        'http_status': status,
        'error_message': message
    }

def main() -> None:
    root = load_env()
    default_workers = max(1, int(os.getenv("QM_WORKERS", "4")))
    
    ap = argparse.ArgumentParser(description='Monthly pull: FactSet Overview Profile')
    ap.add_argument('--workers', type=int, default=default_workers)
    ap.add_argument('--resume', action='store_true')
    ap.add_argument('--max', type=int, default=0)
    ap.add_argument('--date', default=time.strftime('%Y-%m-%d'))
    ap.add_argument('--ids-path', default=str(root / 'market_data' / 'processed' / 'identifiers_clean.parquet'))
    ap.add_argument('--raw-dir', default=str(root / 'market_data' / 'raw' / 'fundamentals' / 'factset' / 'overview_report_builder'))
    ap.add_argument('--processed-dir', default=str(root / 'market_data' / 'processed'))
    ap.add_argument('--timeout', type=int, default=30)
    ap.add_argument('--retries', type=int, default=3)
    
    args = ap.parse_args()
    
    ids_path = Path(args.ids_path)
    if not ids_path.exists():
        raise FileNotFoundError(f"Identifiers parquet not found: {ids_path}")
        
    df_ids = pd.read_parquet(ids_path)
    if 'entity_id' not in df_ids.columns:
        raise ValueError("identifiers_clean.parquet missing entity_id column")
        
    ids = df_ids['entity_id'].dropna().astype(str).unique().tolist()
    
    if args.max > 0:
        ids = ids[:args.max]
        
    keep_cols = ['entity_id']
    for c in ['query', 'ticker', 'symbol', 'name']:
        if c in df_ids.columns and c not in keep_cols:
            keep_cols.append(c)
            
    id_lookup = df_ids[keep_cols].copy()
    id_lookup['entity_id'] = id_lookup['entity_id'].astype(str)
    id_lookup = id_lookup.drop_duplicates(subset=['entity_id'])
    
    raw_dir = Path(args.raw_dir)
    processed_dir = Path(args.processed_dir)
    staging_dir = processed_dir / '_staging' / 'profile' / args.date
    
    safe_mkdir(raw_dir / args.date)
    safe_mkdir(staging_dir)
    safe_mkdir(processed_dir)
    
    failures = []
    staging_files = []
    ts = time.strftime('%Y%m%d_%H%M%S')
    
    def worker(entity_id: str) -> Tuple[str, Optional[Path], Optional[Dict[str, Any]]]:
        if args.resume and raw_exists(raw_dir, args.date, 'profile', entity_id):
            return (entity_id, None, None)
            
        payload, err_type, http_status, err_msg = request_with_retry(
            _endpoint_url(),
            params={'id': entity_id},
            timeout=args.timeout,
            retries=args.retries
        )
        
        if payload is None:
            return (entity_id, None, _failure(entity_id, err_type or 'unknown', err_msg or 'request_failed', http_status))
            
        raw_path = _raw_path(raw_dir, args.date, entity_id, ts)
        gzip_write_json(raw_path, payload)
        
        tables = extract_tables(payload)
        if not tables:
            return (entity_id, None, _failure(entity_id, 'parse_empty', 'No tables found'))
            
        meta = extract_meta(payload)
        
        merged_kv = {}
        parsed_table_names = []
        sources_vals = []
        currency_code = None
        
        for table_name, table in tables.items():
            parsed_table_names.append(table_name)
            ctx = table_context(table)
            
            s = ctx.get('sources')
            if s:
                sources_vals.append(str(s))
                
            if currency_code is None and ctx.get('currency_code'):
                currency_code = str(ctx.get('currency_code'))
                
            kv = table_key_values(table)
            if not kv:
                recs = table_rows_to_records(table)
                if recs:
                    kv = recs[0]
            
            for k, v in kv.items():
                merged_kv[_norm_key(str(k))] = v
                
        if not merged_kv:
            return (entity_id, None, _failure(entity_id, 'parse_empty', 'Tables parsed but produced no profile fields'))
            
        row = {
            'asof_date': args.date,
            'entity_id_input': entity_id,
            'fsym_id': meta.get('fsym_id'),
            'request_id': meta.get('request_id'),
            'table_name': ",".join(parsed_table_names) if parsed_table_names else None,
            
            'name': _pick(merged_kv, 'name', 'companyname', 'company'),
            'ticker': _pick(merged_kv, 'ticker', 'symbol'),
            'symbol': _pick(merged_kv, 'symbol', 'ticker'),
            'country': _pick(merged_kv, 'country', 'countryofincorporation'),
            'exchange': _pick(merged_kv, 'exchange', 'listingexchange'),
            'sector': _pick(merged_kv, 'sector'),
            'industry': _pick(merged_kv, 'industry') or meta.get('industry'),
            'business_description': _pick(merged_kv, 'businessdescription', 'description'),
            'website': _pick(merged_kv, 'website', 'web'),
            'headquarters_location': _pick(merged_kv, 'headquarters', 'headoffice', 'hq'),
            
            'currency_code': currency_code,
            'sources': ",".join(sorted(set(sources_vals))) if sources_vals else None,
            'pulled_at': ts
        }
        
        df = pd.DataFrame([row])
        # Add identifiers from id_lookup, avoid conflict if already present
        df = df.merge(id_lookup, how='left', left_on='entity_id_input', right_on='entity_id', suffixes=('', '_id'))
        
        if 'entity_id' in df.columns:
            df = df.drop(columns=['entity_id'])
            
        # Fill missing with _id versions
        for col in ['name', 'ticker', 'symbol']:
            col_id = f"{col}_id"
            if col_id in df.columns:
                df[col] = df[col].fillna(df[col_id])
                df = df.drop(columns=[col_id])
                
        out_fp = staging_dir / f"profile__{entity_id}__{ts}.parquet"
        df.to_parquet(out_fp, index=False)
        
        return (entity_id, out_fp, None)

    print(f"Entities to process: {len(ids)}")
    print(f"Raw output dir: {raw_dir / args.date}")
    print(f"Staging dir: {staging_dir}")
    print(f"Workers: {args.workers}  Resume: {args.resume}")
    
    with cf.ThreadPoolExecutor(max_workers=args.workers) as ex:
        fut_map = {ex.submit(worker, eid): eid for eid in ids}
        
        done_n = 0
        for fut in cf.as_completed(fut_map):
            eid = fut_map[fut]
            done_n += 1
            
            try:
                _eid, out_fp, err = fut.result()
                if out_fp:
                    staging_files.append(out_fp)
                if err:
                    failures.append(err)
            except Exception as exc:
                failures.append(_failure(eid, 'unknown', f"{type(exc).__name__}: {str(exc)[:300]}"))
                
            if done_n % 50 == 0 or done_n == len(ids):
                print(f"Progress: {done_n}/{len(ids)}  staged={len(staging_files)}  failures={len(failures)}")
                
    fail_path = processed_dir / f"profile_failed__{ts}.csv"
    write_failures_csv(fail_path, failures)
    
    canonical_path = processed_dir / 'profile.parquet'
    dedupe_cols = ['asof_date', 'entity_id_input']
    
    rows_written = compact_staging(staging_files, canonical_path, dedupe_cols)
    if rows_written:
        # Also update latest_profile.parquet
        if canonical_path.exists():
            latest_df = pd.read_parquet(canonical_path)
            # Keep last per entity
            latest_df = latest_df.sort_values(by=['asof_date', 'pulled_at']).drop_duplicates(subset=['entity_id_input'], keep='last')
            latest_path = processed_dir / 'latest_profile.parquet'
            latest_df.to_parquet(latest_path, index=False)
            
        print(f"Updated canonical: {canonical_path} (rows={rows_written})")
    else:
        print("No staging files written. Nothing to compact.")

if __name__ == '__main__':
    main()
