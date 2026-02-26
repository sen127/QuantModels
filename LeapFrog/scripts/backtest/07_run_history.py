"""Run historical pipeline for the last N trading days.
Outputs per-day artifacts under LeapFrog/data/backtests/history/YYYYMMDD/ and a summary CSV.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from LeapFrog.lib import io_utils, ohlcv


HISTORY_ROOT = "LeapFrog/data/backtests/history"


def _ensure_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)


def _copy_if_exists(src: str, dst: str) -> None:
    if os.path.exists(src):
        shutil.copy2(src, dst)


def _run_cmd(cmd: list[str]) -> None:
    subprocess.check_call(cmd)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=20)
    args = parser.parse_args()

    os.environ.setdefault("QM_LEAPFROG_OHLCV_SOURCE", "shared")
    os.environ.setdefault("QM_LEAPFROG_OHLCV_SOURCE_ORDER", "cache,db,vendor")
    os.environ.setdefault("QM_LEAPFROG_OHLCV_PROVIDER", "alphavantage")
    os.environ.setdefault("QM_LEAPFROG_OHLCV_CACHE_DIR", "LeapFrog/data/cache/ohlcv_daily")
    os.environ.setdefault("LEAPFROG_MODE", "live")
    os.environ.setdefault("QM_LEAPFROG_EVENTS_SOURCE", "file")
    os.environ.setdefault("QM_LEAPFROG_FUNDAMENTALS_API_FALLBACK", "1")
    os.environ.setdefault("QM_SOURCE_ORDER", "cache,db,vendor")

    dates = ohlcv.available_dates_for_history("AAPL")[-args.days :]

    summary_rows = []
    for d in dates:
        run_start = time.time()
        asof = str(d).replace("-", "")
        out_dir = os.path.join(HISTORY_ROOT, asof)
        _ensure_dir(out_dir)

        # Note: FactSet ingest currently scans all files. 
        # For historical runs, it might re-ingest the same events.
        _run_cmd([sys.executable, "LeapFrog/scripts/00_factset_ingest.py"])
        _run_cmd([sys.executable, "LeapFrog/scripts/01_event_normalize.py"])
        _run_cmd(
            [
                sys.executable,
                "LeapFrog/scripts/03_event_classify.py",
                "--input",
                "LeapFrog/data/outputs/step01_latest.parquet",
            ]
        )
        _run_cmd([sys.executable, "LeapFrog/scripts/04_signal_generation.py"])
        _run_cmd([sys.executable, "LeapFrog/scripts/05_allocator.py"])

        # Collect counts
        raw_df = io_utils.read_parquet("LeapFrog/data/outputs/step00_latest.parquet")
        table_df = io_utils.read_parquet("LeapFrog/data/outputs/step03_latest.parquet")
        signals_df = io_utils.read_parquet("LeapFrog/data/outputs/step04_latest.parquet")
        orders_df = io_utils.read_parquet("LeapFrog/data/outputs/step05_latest.parquet")
        state_df = io_utils.read_parquet("LeapFrog/data/processed/event_state.parquet")

        n_events = 0 if raw_df is None else len(raw_df)
        n_classified = 0 if table_df is None else len(table_df)
        n_signals = 0 if signals_df is None else len(signals_df)
        n_allocated = 0 if orders_df is None else len(orders_df)

        n_skip_missing = 0
        if state_df is not None:
            n_skip_missing = len(state_df[state_df.get("reason_code") == "missing_market_data"])

        runtime_seconds = round(time.time() - run_start, 2)

        summary_rows.append(
            {
                "date": str(d),
                "n_events": n_events,
                "n_classified": n_classified,
                "n_signals": n_signals,
                "n_allocated": n_allocated,
                "n_skipped_missing_market_data": n_skip_missing,
                "runtime_seconds": runtime_seconds,
            }
        )

        # Copy outputs
        _copy_if_exists(f"LeapFrog/data/logs/json/run_manifest_{asof}.json", os.path.join(out_dir, "run_manifest.json"))
        _copy_if_exists("LeapFrog/data/outputs/step00_latest.parquet", os.path.join(out_dir, "step00_latest.parquet"))
        _copy_if_exists("LeapFrog/data/outputs/step03_latest.parquet", os.path.join(out_dir, "step03_latest.parquet"))
        _copy_if_exists("LeapFrog/data/outputs/step04_latest.parquet", os.path.join(out_dir, "step04_latest.parquet"))
        _copy_if_exists("LeapFrog/data/outputs/step05_latest.parquet", os.path.join(out_dir, "step05_latest.parquet"))
        _copy_if_exists("LeapFrog/data/processed/event_state.parquet", os.path.join(out_dir, "event_state.parquet"))

    io_utils.write_csv(io_utils.to_df(summary_rows), os.path.join(HISTORY_ROOT, "history_summary.csv"))


if __name__ == "__main__":
    main()
