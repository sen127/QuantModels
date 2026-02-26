"""Step 00b: Local Mail Email Ingest (macOS)
Wraps the central market_data ingestion script.
Runs ingestion to update the master store, then filters for LeapFrog relevance.
"""

import argparse
import pandas as pd
import os
import sys
from pathlib import Path
from importlib import import_module
import json
import numpy as np

# Add project root to path
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from LeapFrog.lib import logging_utils, io_utils


def _resolve_events_source(raw_source: str) -> str:
    source = str(raw_source or "").strip().lower() or "file"
    if source != "file":
        raise ValueError(
            f"Unsupported QM_LEAPFROG_EVENTS_SOURCE={source!r}. LeapFrog now supports filesystem mode only (`file`)."
        )
    return source


def _parquet_compatible(df: pd.DataFrame) -> pd.DataFrame:
    nested_types = (list, dict, tuple, set, np.ndarray)
    out = df.copy()
    for col in out.columns:
        s = out[col]
        if not s.map(lambda v: isinstance(v, nested_types)).any():
            continue
        out[col] = s.map(
            lambda v: json.dumps(v.tolist(), ensure_ascii=True, default=str)
            if isinstance(v, np.ndarray)
            else json.dumps(v, ensure_ascii=True, default=str)
            if isinstance(v, nested_types)
            else v
        )
    return out


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return int(default)
    try:
        return int(str(raw).strip())
    except Exception:
        return int(default)


def _event_ts_utc(df: pd.DataFrame) -> pd.Series:
    ts = pd.Series(pd.NaT, index=df.index, dtype="datetime64[ns, UTC]")
    for col in ("received_at_utc", "received_at", "event_time_utc", "created_utc"):
        if col not in df.columns:
            continue
        try:
            parsed = pd.to_datetime(df[col], errors="coerce", utc=True, format="mixed")
        except TypeError:
            parsed = pd.to_datetime(df[col], errors="coerce", utc=True)
        ts = ts.where(ts.notna(), parsed)
    return ts

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--keywords", nargs="+", default=["Offering", "PIPE", "Placement", "Follow-on"])
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument(
        "--lookback-days",
        type=int,
        default=_env_int("QM_LEAPFROG_LOOKBACK_DAYS", 3),
        help="Only keep events in the last N days by email received/event timestamp.",
    )
    parser.add_argument("--output", type=str, default="LeapFrog/data/outputs/step00b_outlook.parquet")
    parser.add_argument("--test", action="store_true", help="Bypass keyword filter for testing")
    parser.add_argument(
        "--sync-central-email",
        action="store_true",
        default=str(os.getenv("QM_LEAPFROG_SYNC_CENTRAL_EMAIL", "0")).strip().lower() in {"1", "true", "yes", "on"},
        help="Run central Apple Mail ingest sync before DB read (legacy; may write raw files).",
    )
    args = parser.parse_args()
    _resolve_events_source(os.getenv("QM_LEAPFROG_EVENTS_SOURCE", "file"))
    source_label = "filesystem snapshot"

    log = logging_utils.get_logger("LeapFrog/data/logs/00b_outlook_ingest.log")
    
    if bool(args.sync_central_email):
        print("Running central FactSet ingestion...")
        orig_argv = list(sys.argv)
        try:
            # Optional legacy sync path (filesystem side effects possible in central script).
            ingest_script = import_module("market_data.scripts.ingest_factset_emails")
            sys.argv = [orig_argv[0], "--limit", str(int(args.limit))]
            ingest_script.main()
        except Exception as e:
            log(message=f"Central ingestion failed: {e}")
            print(f"Warning: Central ingestion failed ({e}). Proceeding with existing data if available.")
        finally:
            sys.argv = orig_argv
    else:
        log(message="Central raw email sync skipped.")
        print("Skipping central raw email sync.")

    legacy_path = Path(PROJECT_ROOT) / "market_data" / "raw" / "news" / "emails" / "factset_alerts_master.parquet"
    if not legacy_path.exists():
        raise FileNotFoundError(f"Filesystem email snapshot missing: {legacy_path}")
    try:
        df = pd.read_parquet(legacy_path)
    except Exception as e:
        log(message=f"Filesystem email read failed: {e}")
        raise RuntimeError(f"Filesystem email read failed: {legacy_path}") from e
    log(message=f"Loaded {len(df)} FACTSET_EMAIL events from filesystem snapshot {legacy_path}.")

    if "source" in df.columns:
        df = df[df["source"].astype(str).str.upper().eq("FACTSET_EMAIL")].copy()

    lookback_days = max(1, int(args.lookback_days))
    cutoff_utc = pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=lookback_days)
    ts = _event_ts_utc(df)
    df = df.loc[ts.notna() & (ts >= cutoff_utc)].copy()
    log(message=f"Filtered to {len(df)} events within last {lookback_days} days (cutoff={cutoff_utc.isoformat()}).")
    
    # Filter for LeapFrog
    # 1. Keywords (unless testing)
    if not args.test and args.keywords:
        pattern = '|'.join(args.keywords)
        # Case-insensitive match on headline OR body
        if "body" not in df.columns and "body_text" in df.columns:
            df["body"] = df["body_text"]
        mask = df['headline'].str.contains(pattern, case=False, na=False) | \
               df['body'].astype(str).str.contains(pattern, case=False, na=False)
        filtered_df = df[mask].copy()
    else:
        filtered_df = df.copy()
        
    # 2. Limit (Latest N)
    sort_col = "event_time_utc" if "event_time_utc" in filtered_df.columns else ("received_at" if "received_at" in filtered_df.columns else "created_utc")
    if sort_col in filtered_df.columns:
        filtered_df = filtered_df.sort_values(by=sort_col, ascending=False)
    filtered_df = filtered_df.head(args.limit)
    
    if filtered_df.empty:
        print(f"No matching emails found in {source_label}.")
        # Create empty DF with correct columns to prevent downstream errors
        empty_df = pd.DataFrame(columns=["event_id", "source", "headline", "body", "received_at", "ticker", "cik"])
        io_utils.write_parquet(empty_df, args.output)
        io_utils.write_step_artifacts(empty_df, "step00b_outlook")
        return

    print(f"Found {len(filtered_df)} matching emails (from {source_label}).")
    log(message=f"Selected {len(filtered_df)} events for LeapFrog.")

    # Standardize columns for the pipeline
    # The central repo has 'tickers' list, pipeline expects 'ticker' string usually, or handles it later.
    # We'll map columns to match expected schema if needed.
    
    # Ensure 'ticker' column exists (pipeline step 01/02 usually expects this or extracts it)
    if 'ticker' not in filtered_df.columns:
        filtered_df['ticker'] = "" 
    if 'cik' not in filtered_df.columns:
        filtered_df['cik'] = ""
    
    # Write output
    filtered_df = _parquet_compatible(filtered_df)
    io_utils.write_parquet(filtered_df, args.output)
    io_utils.write_step_artifacts(filtered_df, "step00b_outlook")
    print(f"Saved {len(filtered_df)} events to {args.output}")
    log(message=f"Wrote {len(filtered_df)} MAIL_LOCAL candidates (filesystem-only mode).")

if __name__ == "__main__":
    main()
