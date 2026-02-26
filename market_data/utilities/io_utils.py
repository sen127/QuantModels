from __future__ import annotations
import gzip
import json
import pathlib
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple
import pandas as pd

def safe_mkdir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)

def gzip_write_json(path: Path, payload: Dict[str, Any]) -> None:
    with gzip.open(path, 'wt', encoding='utf-8') as f:
        json.dump(payload, f, separators=(',', ':'))

def raw_exists(raw_dir: Path, date_dir: str, prefix: str, entity_id: str) -> bool:
    date_path = raw_dir / date_dir
    if not date_path.exists():
        return False
    return any(date_path.glob(f"{prefix}__{entity_id}__*.json.gz"))

def write_failures_csv(path: Path, failures: List[Dict[str, Any]]) -> None:
    cols = ['entity_id', 'error_type', 'http_status', 'error_message']
    df = pd.DataFrame(failures, columns=cols)
    df.to_csv(path, index=False)

def compact_staging(staging_files: List[Path], canonical_path: Path, dedupe_cols: List[str]) -> int:
    if not staging_files:
        return 0
    
    new_df = pd.concat([pd.read_parquet(p) for p in staging_files], ignore_index=True)
    new_df = new_df.drop_duplicates(subset=dedupe_cols, keep='last')
    
    if canonical_path.exists():
        old_df = pd.read_parquet(canonical_path)
        combined = pd.concat([old_df, new_df], ignore_index=True)
        combined = combined.drop_duplicates(subset=dedupe_cols, keep='last')
        combined.to_parquet(canonical_path, index=False)
        return len(combined)
    else:
        new_df.to_parquet(canonical_path, index=False)
        return len(new_df)
