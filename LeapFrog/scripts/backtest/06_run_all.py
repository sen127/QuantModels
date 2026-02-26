"""Step 06: Daily pipeline runner (FactSet-first).
Runs 00 -> 01 -> 03 -> 04 -> 05 in order (Step02 bypassed).
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
import os
import time
from importlib import import_module
import pandas as pd

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from LeapFrog.lib import dedupe, fundamentals, io_utils, ohlcv, manifest

def _refresh_core_latest_files() -> None:
    """Force core/latest files to reflect current run outputs (not same-day appends)."""
    step_map = {
        "step00": "LeapFrog/data/outputs/step00_latest.parquet",
        "step00b_outlook": "LeapFrog/data/outputs/step00b_outlook.parquet",
        "step01": "LeapFrog/data/outputs/step01_latest.parquet",
        "step02": None,  # Step02 is bypassed; keep explicit empty latest artifacts.
        "step03": "LeapFrog/data/outputs/step03_latest.parquet",
        "step04": "LeapFrog/data/outputs/step04_latest.parquet",
        "step04_rejects": "LeapFrog/data/outputs/step04_rejects_latest.parquet",
        "step05": "LeapFrog/data/outputs/step05_latest.parquet",
    }
    for step_id, parquet_path in step_map.items():
        if parquet_path and os.path.exists(parquet_path):
            try:
                df = pd.read_parquet(parquet_path)
            except Exception:
                df = pd.DataFrame()
        else:
            df = pd.DataFrame()
        io_utils.write_csv(df, f"LeapFrog/data/outputs/{step_id}_latest.csv")
        io_utils.write_parquet(df, f"LeapFrog/data/outputs/{step_id}_latest.parquet")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["LIVE", "DEBUG", "BACKFILL"], default="LIVE")
    args = parser.parse_args()

    # Set LEAPFROG_MODE env var for downstream scripts (e.g., 04_signal_generation)
    # to adjust their behavior (e.g., min_bars for OHLCV)
    if args.mode == "LIVE":
        os.environ["LEAPFROG_MODE"] = "live"
    else:
        os.environ["LEAPFROG_MODE"] = "backtest"

    run_date = dt.datetime.now(dt.UTC).strftime("%Y%m%d")
    os.environ["QM_LEAPFROG_OHLCV_SOURCE"] = "shared"
    os.environ["QM_LEAPFROG_OHLCV_SOURCE_ORDER"] = "cache,db,vendor"
    os.environ["QM_LEAPFROG_OHLCV_PROVIDER"] = "alphavantage"
    os.environ["QM_LEAPFROG_OHLCV_CACHE_DIR"] = "LeapFrog/data/cache/ohlcv_daily"
    os.environ["QM_LEAPFROG_EVENTS_SOURCE"] = "file"
    os.environ.setdefault("QM_LEAPFROG_SYNC_CENTRAL_EMAIL", "0")
    os.environ.setdefault("QM_LEAPFROG_FUNDAMENTALS_API_FALLBACK", "1")
    os.environ["QM_SOURCE_ORDER"] = "cache,db,vendor"
    try:
        lookback_days = max(1, int(str(os.getenv("QM_LEAPFROG_LOOKBACK_DAYS", "3")).strip()))
    except Exception:
        lookback_days = 3
    
    t0_all = time.perf_counter()
    timings: list[tuple[str, float]] = []

    # Step A: Detect (FactSet Ingest)
    t0 = time.perf_counter()
    print(f"Running 00_factset_ingest in {args.mode} mode...")
    orig_argv = sys.argv
    sys.argv = [
        orig_argv[0],
        "--mode",
        args.mode,
        "--lookback-days",
        str(lookback_days),
        "--events-source",
        str(os.getenv("QM_LEAPFROG_EVENTS_SOURCE", "file")).strip().lower(),
    ]
    import_module("LeapFrog.scripts.00_factset_ingest").main()
    timings.append(("00_factset_ingest", time.perf_counter() - t0))

    # Step A2: Outlook Ingest (Local macOS)
    t0 = time.perf_counter()
    print("Running 00b_outlook_local_ingest (Mail app)...")
    sys.argv = [orig_argv[0], "--lookback-days", str(lookback_days)]
    try:
        import_module("LeapFrog.scripts.00b_outlook_local_ingest").main()
        # Merge Outlook into step00_latest
        fs_path = "LeapFrog/data/outputs/step00_latest.parquet"
        ol_path = "LeapFrog/data/outputs/step00b_outlook.parquet"
        if os.path.exists(ol_path):
            fs_df = io_utils.read_parquet(fs_path)
            ol_df = io_utils.read_parquet(ol_path)
            if ol_df is not None and len(ol_df) > 0:
                if fs_df is not None and len(fs_df) > 0:
                    combined = pd.concat([fs_df, ol_df], ignore_index=True)
                else:
                    combined = ol_df
                combined = combined.drop_duplicates(subset=["event_id"])
                io_utils.write_parquet(combined, fs_path)
                print(f"Merged {len(ol_df)} local Mail events.")
    except Exception as e:
        print(f"Local Mail ingest skipped or failed: {e}")
    timings.append(("00b_outlook_local_ingest", time.perf_counter() - t0))
    
    # Step B: Normalize + Dedupe
    t0 = time.perf_counter()
    print("Running 01_event_normalize...")
    sys.argv = [orig_argv[0]]
    import_module("LeapFrog.scripts.01_event_normalize").main()
    timings.append(("01_event_normalize", time.perf_counter() - t0))
    
    # Step C: Classify (Step02 SEC enrich bypassed)
    t0 = time.perf_counter()
    print("Running 03_event_classify...")
    sys.argv = [
        orig_argv[0],
        "--input",
        "LeapFrog/data/outputs/step01_latest.parquet",
    ]
    import_module("LeapFrog.scripts.03_event_classify").main()
    timings.append(("03_event_classify", time.perf_counter() - t0))

    # Step D: Signal Generation
    t0 = time.perf_counter()
    print("Running 04_signal_generation...")
    sys.argv = [orig_argv[0]]
    import_module("LeapFrog.scripts.04_signal_generation").main()
    timings.append(("04_signal_generation", time.perf_counter() - t0))
    
    # Step E: Allocator
    t0 = time.perf_counter()
    print("Running 05_allocator...")
    sys.argv = [orig_argv[0]]
    import_module("LeapFrog.scripts.05_allocator").main()
    timings.append(("05_allocator", time.perf_counter() - t0))

    _refresh_core_latest_files()
    
    sys.argv = orig_argv
    manifest.write_manifest(run_date, {"status": "ok"})
    total_secs = time.perf_counter() - t0_all
    print("\nRun Timing (seconds):")
    for step_name, secs in timings:
        print(f"- {step_name}: {secs:.2f}")
    print(f"- total: {total_secs:.2f}")

    signal_limit_raw = str(os.getenv("QM_LEAPFROG_SIGNAL_PRINT_LIMIT", "20")).strip()
    try:
        signal_limit = max(1, int(signal_limit_raw))
    except Exception:
        signal_limit = 20

    signals_df = io_utils.read_parquet("LeapFrog/data/outputs/step04_latest.parquet")
    events_df = io_utils.read_parquet("LeapFrog/data/outputs/step03_latest.parquet")
    if signals_df is None or signals_df.empty:
        print("\nSignals Preview: none")
    else:
        view = signals_df.copy()
        if events_df is not None and not events_df.empty and "event_id" in events_df.columns:
            event_cols = [
                c
                for c in [
                    "event_id",
                    "announce_date",
                    "event_type",
                    "confidence",
                    "headline",
                    "reasons",
                    "source_ref",
                ]
                if c in events_df.columns
            ]
            if event_cols:
                view = view.merge(
                    events_df[event_cols].drop_duplicates(subset=["event_id"], keep="first"),
                    on="event_id",
                    how="left",
                )
        keep_cols = [
            c
            for c in [
                "ticker",
                "event_id",
                "side",
                "signal_state",
                "strength_score",
                "entry_level",
                "stop_level",
                "target1",
                "size_mult",
                "offering_usd",
                "market_cap",
                "dilution_pct",
                "announce_date",
                "event_type",
                "confidence",
                "headline",
                "reasons",
                "source_ref",
            ]
            if c in view.columns
        ]
        if "strength_score" in view.columns:
            view = view.sort_values("strength_score", ascending=False)
        view = view.head(signal_limit)
        print(f"\nSignals Preview (top {len(view)}):")
        print(view[keep_cols].to_string(index=False))
    print("Pipeline complete.")

if __name__ == "__main__":
    main()
