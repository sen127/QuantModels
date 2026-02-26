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
import requests
from requests.auth import HTTPBasicAuth

# Adjust path to import from root
ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from utilities.env_loader import load_env, require_env
from market_data.utilities.factset_http import request_with_retry
from market_data.utilities.io_utils import (
    compact_staging, gzip_write_json, raw_exists, safe_mkdir, write_failures_csv
)
from market_data.utilities.stach_parse import (
    extract_meta, extract_tables, table_context, table_key_values, table_rows_to_records
)

def _auth() -> HTTPBasicAuth:
    return HTTPBasicAuth(require_env('FACTSET_USERNAME'), require_env('FACTSET_API_KEY'))

def _base_url() -> str:
    return os.getenv('FACTSET_BASE_URL', 'https://api.factset.com').rstrip('/')

def fetch_financial_highlights(
    entity_id: str, 
    timeout: int = 30
) -> Dict[str, Any]:
    url = f"{_base_url()}/report/overview/v1/financial-highlights"
    r = requests.get(url, auth=_auth(), params={'id': entity_id}, timeout=timeout, headers={'Accept': 'application/json'})
    r.raise_for_status()
    return r.json()

def _safe_get(d: Any, path: List[str], default: Any = None) -> Any:
    cur = d
    for k in path:
        if isinstance(cur, dict) and k in cur:
            cur = cur[k]
        else:
            return default
    return cur

def _cell_value(cell: Any) -> Any:
    if isinstance(cell, dict) and 'value' in cell:
        return cell['value']
    return cell

def _to_float(x: Any) -> Optional[float]:
    if x is None:
        return None
    if isinstance(x, (int, float)):
        return float(x)
    if isinstance(x, str):
        s = x.strip()
        if s == '' or s.upper() in frozenset({'NA', 'N/A', 'NULL'}):
            return None
        s2 = s.replace(',', '')
        try:
            return float(s2)
        except Exception:
            return None
    return None

def parse_financial_highlights_to_long(
    payload: Dict[str, Any], 
    entity_id: str, 
    pulled_at: str
) -> pd.DataFrame:
    meta = payload.get('meta', {})
    fsym_id = meta.get('fsymId')
    request_id = meta.get('requestId')
    entity_type = meta.get('entityType')
    industry = meta.get('industry')
    
    main_tbl = _safe_get(payload, ['data', 'tables', 'main'], {})
    rows = _safe_get(main_tbl, ['data', 'rows'], [])
    
    if not isinstance(rows, list) or len(rows) < 2:
        return pd.DataFrame()
        
    # First row assumed to be header with periods
    header_cells = rows[0].get('cells', [])
    if not isinstance(header_cells, list) or len(header_cells) < 2:
        return pd.DataFrame()
        
    period_labels = []
    for c in header_cells[1:]:
        val = _cell_value(c)
        if val is not None:
            period_labels.append(str(val))
            
    colmeta = main_tbl.get('columnMetadata')
    col_categories = []
    
    if isinstance(colmeta, list) and len(colmeta) >= 1 + len(period_labels):
        # Align column metadata (skipping first col)
        for i in range(1, 1 + len(period_labels)):
            cm = colmeta[i] if i < len(colmeta) else None
            cat_val = None
            if isinstance(cm, dict):
                cats = cm.get('categories')
                if isinstance(cats, list) and cats:
                    c0 = cats[0]
                    if isinstance(c0, dict):
                        cat_val = c0.get('value')
            col_categories.append(cat_val)
    else:
        col_categories = [None] * len(period_labels)
        
    tbl_meta = main_tbl.get('tableMetadata', {})
    currency_code = _safe_get(tbl_meta, ['currencyCode', 'value'])
    currency_symbol = _safe_get(tbl_meta, ['currencySymbol', 'value'])
    periodicity = _safe_get(tbl_meta, ['periodicity', 'value'])
    sources_val = _safe_get(tbl_meta, ['sources', 'value'])
    
    sources = None
    if isinstance(sources_val, list):
        sources = ",".join(sources_val)
        
    records = []
    for r in rows[1:]:
        if not isinstance(r, dict):
            continue
            
        cells = r.get('cells', [])
        if not isinstance(cells, list) or len(cells) < 2:
            continue
            
        metric_name = _cell_value(cells[0])
        if metric_name is not None:
            metric_name = str(metric_name)
        else:
            metric_name = None
            
        row_md = r.get('rowMetadata', {}) or {}
        metric_group = _safe_get(row_md, ['metric', 'value'])
        row_type = _safe_get(row_md, ['rowType', 'value'])
        value_type = _safe_get(row_md, ['valueType', 'value'])
        scale = _safe_get(row_md, ['scale', 'value'])
        
        for j, period_label in enumerate(period_labels):
            idx = j + 1
            if idx >= len(cells):
                break
                
            val = _to_float(_cell_value(cells[idx]))
            
            records.append({
                'entity_id_input': entity_id,
                'fsym_id': fsym_id,
                'request_id': request_id,
                'entity_type': entity_type,
                'industry': industry,
                'period_label': period_label,
                'metric_name': metric_name,
                'value': val,
                'metric_group': metric_group,
                'row_type': row_type,
                'value_type': value_type,
                'scale': scale,
                'currency_code': currency_code,
                'currency_symbol': currency_symbol,
                'periodicity': periodicity,
                'col_category': col_categories[j] if j < len(col_categories) else None,
                'sources': sources,
                'pulled_at': pulled_at
            })
            
    return pd.DataFrame.from_records(records)

def _raw_path(raw_dir: Path, entity_id: str, ts: str) -> Path:
    return raw_dir / f"financial_highlights__{entity_id}__{ts}.json.gz"

def _raw_exists_for_entity(raw_dir: Path, entity_id: str) -> bool:
    return any(raw_dir.glob(f"financial_highlights__{entity_id}__*.json.gz"))

def _request_with_retry(entity_id: str, retries: int, timeout: int) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    backoff = 0.5
    for attempt in range(retries + 1):
        try:
            payload = fetch_financial_highlights(entity_id, timeout=timeout)
            return (payload, None)
        except requests.HTTPError as e:
            resp = e.response
            code = resp.status_code if resp else None
            if code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(backoff + random.random() * 0.25)
                backoff *= 2
                continue
            return (None, f"HTTPError {code}: {str(e)[:200]}")
        except Exception as e:
            if attempt < retries:
                time.sleep(backoff + random.random() * 0.25)
                backoff *= 2
                continue
            return (None, f"{type(e).__name__}: {str(e)[:200]}")
    return (None, 'unknown')

def main() -> None:
    root = load_env()
    default_workers = max(1, int(os.getenv("QM_WORKERS", "4")))
    
    ap = argparse.ArgumentParser(description='Pull FactSet Overview Financial Highlights and write long-format parquet')
    ap.add_argument('--identifiers', default=str(root / 'market_data' / 'processed' / 'identifiers_clean.parquet'), help='Path to identifiers_clean.parquet')
    ap.add_argument('--id-column', default='entity_id', help='Column in identifiers parquet to use as input id (default: entity_id)')
    ap.add_argument('--workers', type=int, default=default_workers, help='Concurrent workers (default: QM_WORKERS or 4)')
    ap.add_argument('--max', type=int, default=0, help='Max entities to pull (0 = all)')
    ap.add_argument('--resume', action='store_true', help='Skip entities already present in raw date folder')
    ap.add_argument('--timeout', type=int, default=30, help='HTTP timeout seconds (default: 30)')
    ap.add_argument('--retries', type=int, default=3, help='Retries for 429/5xx (default: 3)')
    ap.add_argument('--sleep', type=float, default=0.05, help='Per-request sleep inside worker (default: 0.05)')
    
    args = ap.parse_args()
    
    id_path = Path(args.identifiers)
    if not id_path.exists():
        raise FileNotFoundError(f"Identifiers parquet not found: {id_path}")
        
    df_ids = pd.read_parquet(id_path)
    if args.id_column not in df_ids.columns:
        raise ValueError(f"Column {args.id_column} not found in {id_path}. Columns: {list(df_ids.columns)}")
        
    ids = df_ids[args.id_column].dropna().astype(str).unique().tolist()
    
    keep_cols = [args.id_column]
    for c in ['query', 'ticker', 'symbol', 'name']:
        if c in df_ids.columns and c not in keep_cols:
            keep_cols.append(c)
            
    id_lookup = df_ids[keep_cols].copy()
    id_lookup[args.id_column] = id_lookup[args.id_column].astype(str)
    id_lookup = id_lookup.drop_duplicates(subset=[args.id_column])
    
    if args.max > 0:
        ids = ids[:args.max]
        
    date_dir = time.strftime('%Y-%m-%d')
    raw_dir = root / 'market_data' / 'raw' / 'fundamentals' / 'factset' / 'overview_report_builder' / date_dir
    raw_dir.mkdir(parents=True, exist_ok=True)
    
    processed_dir = root / 'market_data' / 'processed'
    processed_dir.mkdir(parents=True, exist_ok=True)
    
    staging_dir = processed_dir / '_staging' / 'financials_annual_long' / date_dir
    staging_dir.mkdir(parents=True, exist_ok=True)
    
    failures = []
    staging_files = []
    ts = time.strftime('%Y%m%d_%H%M%S')
    
    def worker(entity_id: str) -> Tuple[str, Optional[Path], Optional[str]]:
        if args.resume and _raw_exists_for_entity(raw_dir, entity_id):
            return (entity_id, None, None)
            
        payload, err = _request_with_retry(entity_id, retries=args.retries, timeout=args.timeout)
        if err:
            return (entity_id, None, err)
        if payload is None:
            return (entity_id, None, "Payload is None")
            
        raw_path = _raw_path(raw_dir, entity_id, ts)
        with gzip.open(raw_path, 'wt', encoding='utf-8') as f:
            json.dump(payload, f, separators=(',', ':'))
            
        if args.sleep > 0:
            time.sleep(args.sleep)
            
        df_long = parse_financial_highlights_to_long(payload, entity_id, ts)
        if df_long.empty:
            return (entity_id, None, "parse_empty")
            
        out_fp = staging_dir / f"financials_annual_long__{entity_id}__{ts}.parquet"
        df_long.to_parquet(out_fp, index=False)
        
        return (entity_id, out_fp, None)

    print(f"Entities to process: {len(ids)}")
    print(f"Raw output dir: {raw_dir}")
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
                    failures.append({'entity_id': eid, 'error': err})
            except Exception as e:
                failures.append({'entity_id': eid, 'error': f"{type(e).__name__}: {str(e)[:200]}"})
                
            if done_n % 50 == 0 or done_n == len(ids):
                print(f"Progress: {done_n}/{len(ids)}  staged={len(staging_files)}  failures={len(failures)}")
                
    if failures:
        fail_path = processed_dir / f"financial_highlights_failed__{ts}.csv"
        pd.DataFrame(failures).to_csv(fail_path, index=False)
        print(f"Wrote failures: {fail_path} ({len(failures)} rows)")
        
    canonical_path = processed_dir / 'financials_annual_long.parquet'
    
    if not staging_files:
        print("No staging files written. Nothing to compact.")
        return
        
    new_df = pd.concat([pd.read_parquet(p) for p in staging_files], ignore_index=True)
    
    # Merge with identifiers
    new_df = new_df.merge(id_lookup, how='left', left_on='entity_id_input', right_on=args.id_column, suffixes=('', '_id'))
    if args.id_column in new_df.columns:
        new_df = new_df.drop(columns=[args.id_column])
        
    # Dedupe and merge logic
    dedupe_cols = ['entity_id_input', 'ticker', 'fsym_id', 'period_label', 'metric_name', 'metric_group', 'row_type', 'col_category']
    new_df = new_df.drop_duplicates(subset=dedupe_cols, keep='last')
    
    if canonical_path.exists():
        old_df = pd.read_parquet(canonical_path)
        combined = pd.concat([old_df, new_df], ignore_index=True)
        combined = combined.drop_duplicates(subset=dedupe_cols, keep='last')
        combined.to_parquet(canonical_path, index=False)
        print(f"Updated canonical: {canonical_path} (rows={len(combined)})")
    else:
        new_df.to_parquet(canonical_path, index=False)
        print(f"Wrote canonical: {canonical_path} (rows={len(new_df)})")

if __name__ == '__main__':
    main()
