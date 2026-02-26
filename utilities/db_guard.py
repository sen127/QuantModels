import os
import sys
import time
import duckdb
from typing import Optional

def verify_serving_db(db_path, serving_basename="QuantModels.db"):
    """
    Fails fast if the database being opened is not the authoritative QuantModels.db.
    Checks for full path equality when the basename matches.
    Skips check for in-memory connections.
    """
    if not db_path or db_path == ":memory:":
        return
    
    # 1. Check basename first (fast)
    if os.path.basename(db_path) != serving_basename:
        print(f"CRITICAL ERROR: Authoritative write attempted to non-serving DB (wrong name): {db_path}")
        sys.exit(1)
        
    # 2. If it is QuantModels.db, ensure it is THE QuantModels.db in the project structure
    if serving_basename == "QuantModels.db":
        try:
            from utilities.config import SERVING_DB_PATH
            if os.path.realpath(db_path) != os.path.realpath(SERVING_DB_PATH):
                print(f"CRITICAL ERROR: Authoritative write attempted to non-serving DB (wrong location): {db_path}")
                print(f"Expected: {SERVING_DB_PATH}")
                sys.exit(1)
        except ImportError:
            # Fallback if config is not importable (e.g. during very early bootstrap)
            pass

def enforce_db_authority(db_path, target_table):
    """
    Enforces that authoritative tables (md_, dim_, _meta_) are only written to QuantModels.db.
    """
    db_name = os.path.basename(db_path)
    is_authoritative = any(target_table.startswith(prefix) for prefix in ['md_', 'dim_', '_meta_'])
    
    if is_authoritative and db_name != 'QuantModels.db':
        print(f"CRITICAL ERROR: Attempted to write authoritative table '{target_table}' to non-serving DB '{db_name}'.")
        print("Authoritative writes (md_, dim_, _meta_) are ONLY allowed in 'QuantModels.db'.")
        sys.exit(1)
        
    if db_name == 'QuantModels_Warehouse.db':
        is_staging = any(target_table.startswith(prefix) for prefix in ['stage_', 'tmp_', 'raw_', 'hd_', 'lf_'])
        if not is_staging:
            print(f"CRITICAL ERROR: Attempted to write non-staging table '{target_table}' to Warehouse DB.")
            print("Warehouse DB only allows stage_, tmp_, raw_, or model-prefixed (hd_, lf_) tables.")
            sys.exit(1)

def connect_db(db_path: str, read_only: bool = True) -> duckdb.DuckDBPyConnection:
    """
    Centralized DuckDB connection utility with a robust retry loop for lock conflicts.
    Retries up to 20 times for read-only, 50 times for read-write.
    """
    verify_serving_db(db_path)
    
    retries = 20 if read_only else 50
    sleep_s = 0.25
    last_exc: Optional[Exception] = None
    
    for i in range(retries):
        try:
            return duckdb.connect(db_path, read_only=bool(read_only))
        except Exception as exc:
            last_exc = exc
            msg = str(exc).lower()
            # We retry specifically on IO Error / Lock conflicts
            if "could not set lock on file" in msg or "database is locked" in msg:
                time.sleep(sleep_s)
                continue
            # If it's another error, raise it immediately
            raise
            
    if last_exc is not None:
        raise last_exc
    return duckdb.connect(db_path, read_only=bool(read_only))
