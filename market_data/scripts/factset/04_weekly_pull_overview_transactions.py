from __future__ import annotations
import argparse
import concurrent.futures as cf
import hashlib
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
    extract_meta, extract_tables, table_context, table_rows_to_records
)
from utilities.env_loader import load_env

def _base_url() -> str:
    return os.getenv('FACTSET_BASE_URL', 'https://api.factset.com').rstrip('/')

def _endpoint_url() -> str:
    return f"{_base_url()}/report/overview/v1/transactions"

def _raw_path(raw_dir: Path, date_dir: str, entity_id: str, ts: str) -> Path:
    return raw_dir / date_dir / f"transactions__{entity_id}__{ts}.json.gz"

def _norm_key(k: str) -> str:
    return "".join(ch for ch in k.lower() if ch.isalnum() or ch == '_')

def _pick(rec: Dict[str, Any], *keys: str) -> Any:
    for k in keys:
        if k in rec and rec[k] is not None:
            val = str(rec[k]).strip()
            if val != "":
                return rec[k]
    return None

def _deal_id(entity_id: str, deal_id: Any, announcement_date: Any, deal_value: Any, status: Any, deal_type: Any, target_name: Any, acquirer_name: Any) -> str:
    if deal_id is not None:
        s = str(deal_id).strip()
        if s != "":
            return str(deal_id)
            
    # Fallback to hash if no Deal ID
    parts = [
        str(entity_id),
        str(announcement_date) if announcement_date else "",
        str(deal_value) if deal_value else "",
        str(status) if status else "",
        str(deal_type) if deal_type else "",
        str(target_name) if target_name else "",
        str(acquirer_name) if acquirer_name else ""
    ]
    hash_input = "|".join(parts)
    return hashlib.sha1(hash_input.encode('utf-8')).hexdigest()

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
    
    ap = argparse.ArgumentParser(description='Weekly pull: FactSet Overview Transactions')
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
    staging_dir = processed_dir / '_staging' / 'transactions' / args.date
    
    safe_mkdir(raw_dir / args.date)
    safe_mkdir(staging_dir)
    safe_mkdir(processed_dir)
    
    failures = []
    staging_files = []
    ts = time.strftime('%Y%m%d_%H%M%S')
    
    def worker(entity_id: str) -> Tuple[str, Optional[Path], Optional[Dict[str, Any]]]:
        if args.resume and raw_exists(raw_dir, args.date, 'transactions', entity_id):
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
        out_rows = []
        
        for table_name, table in tables.items():
            ctx = table_context(table)
            records = table_rows_to_records(table)
            
            for rec in records:
                nr = {_norm_key(str(k)): v for k, v in rec.items()}
                
                announcement_date = _pick(nr, 'announcementdate', 'announcedate', 'announcement')
                close_date = _pick(nr, 'closedate', 'close', 'completiondate')
                deal_value = _pick(nr, 'dealvalue', 'value', 'transactionvalue')
                status = _pick(nr, 'status')
                deal_type = _pick(nr, 'dealtype', 'transactiontype', 'type')
                acquirer_name = _pick(nr, 'acquirer', 'acquirername')
                target_name = _pick(nr, 'target', 'targetname')
                
                deal_id = _deal_id(entity_id, _pick(nr, 'dealid', 'transactionid', 'id'), 
                                   announcement_date, deal_value, status, deal_type, target_name, acquirer_name)
                                   
                out_rows.append({
                    'asof_date': args.date,
                    'entity_id_input': entity_id,
                    'fsym_id': meta.get('fsym_id'),
                    'request_id': meta.get('request_id'),
                    'table_name': table_name,
                    'deal_id': deal_id,
                    'announcement_date': announcement_date,
                    'close_date': close_date,
                    'deal_value': deal_value,
                    'status': status,
                    'deal_type': deal_type,
                    'acquirer_name': acquirer_name,
                    'target_name': target_name,
                    'currency_code': ctx.get('currency_code'),
                    'sources': ctx.get('sources'),
                    'pulled_at': ts
                })
                
        if not out_rows:
            return (entity_id, None, _failure(entity_id, 'parse_empty', 'Tables parsed but produced no rows'))
            
        df = pd.DataFrame(out_rows)
        df = df.merge(id_lookup, how='left', left_on='entity_id_input', right_on='entity_id')
        if 'entity_id' in df.columns:
            df = df.drop(columns=['entity_id'])
            
        out_fp = staging_dir / f"transactions__{entity_id}__{ts}.parquet"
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
                
    fail_path = processed_dir / f"transactions_failed__{ts}.csv"
    write_failures_csv(fail_path, failures)
    
    canonical_path = processed_dir / 'transactions.parquet'
    dedupe_cols = ['deal_id']
    
    rows_written = compact_staging(staging_files, canonical_path, dedupe_cols)
    if rows_written:
        print(f"Updated canonical: {canonical_path} (rows={rows_written})")
    else:
        print("No staging files written. Nothing to compact.")

if __name__ == '__main__':
    main()
