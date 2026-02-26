#!/usr/bin/env python3
"""Unified in-process runner for HoneyDew Sniper steps 97->98->99->114."""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path
from typing import Callable

ROOT_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT_DIR.parents[0]

if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import step97_hd_download_options as step97  # noqa: E402
import step98_hd_options_scan as step98  # noqa: E402
import step99_gamma_gate as step99  # noqa: E402
import step114_dual_sniper_engine as step114  # noqa: E402
from utilities.postgres import connect_postgres, postgres_available  # noqa: E402


def _invoke_main(main_fn: Callable[[], int], label: str, argv: list[str]) -> int:
    old_argv = list(sys.argv)
    t0 = time.perf_counter()
    try:
        sys.argv = [label] + argv
        try:
            out = main_fn()
            rc = 0 if out is None else int(out)
        except SystemExit as e:
            rc = int(e.code) if isinstance(e.code, int) else 1
    finally:
        sys.argv = old_argv
    dur = time.perf_counter() - t0
    print(f"[sniper_unified] {label} rc={rc} duration_sec={dur:.2f}")
    return rc


def _latest_step97_hhmm(run_date: str) -> str:
    if not postgres_available():
        raise RuntimeError("Postgres credentials are missing; cannot resolve Step97 snapshot time")

    with connect_postgres() as con:
        with con.cursor() as cur:
            cur.execute(
                """
                SELECT TO_CHAR(snapshot_ts, 'HH24MI')
                FROM av_options_chain_snapshot
                WHERE asof_date = %s
                ORDER BY snapshot_ts DESC
                LIMIT 1
                """,
                [run_date],
            )
            row = cur.fetchone()

    if not row or not row[0]:
        raise FileNotFoundError(f"No Step97 snapshot rows found in Postgres for {run_date}")
    return str(row[0]).zfill(4)


def _resolve_step98_features(run_date: str, hhmm: str) -> Path:
    features = ROOT_DIR / "data" / "processed" / "options_features" / "alphavantage" / run_date / f"features_{run_date}_{hhmm}.parquet"
    if features.exists():
        return features
    day_dir = features.parent
    cands = sorted(day_dir.glob(f"features_{run_date}_*.parquet"))
    if not cands:
        raise FileNotFoundError(f"Step98 features not found under: {day_dir}")
    return cands[-1]


def main() -> int:
    ap = argparse.ArgumentParser(description="Unified sniper runner for steps 97->98->99->114")
    ap.add_argument("--date", default=time.strftime("%Y-%m-%d"))
    ap.add_argument("--top-n", type=int, default=200)
    ap.add_argument("--step5b-history", default=str(ROOT_DIR / "data" / "signals" / "step5b_enriched_history.parquet"))
    ap.add_argument("--tickers-file", default="", help="Optional prebuilt ticker list for Step97; skips rolling rebuild when provided.")
    ap.add_argument("--intraday-provider", default="alphavantage")
    ap.add_argument("--intraday-source", choices=["auto", "db", "file"], default="db")
    ap.add_argument("--pull-intraday-workers", type=int, default=4)
    ap.add_argument("--skip-intraday-pull", action="store_true", default=True)
    ap.add_argument("--step97-workers", type=int, default=4)
    ap.add_argument("--step97-requests-per-minute", type=int, default=0)
    ap.add_argument("--step97-max-inflight", type=int, default=4)
    ap.add_argument("--step97-max-attempts", type=int, default=3)
    ap.add_argument("--step97-backoff-base-seconds", type=float, default=1.0)
    ap.add_argument("--step97-sleep-cap-seconds", type=float, default=20.0)
    ap.add_argument("--step97-rolling-bdays", type=int, default=10)
    args = ap.parse_args()

    provider = str(args.intraday_provider).strip().lower()
    if provider != "alphavantage":
        print(f"[sniper_unified] intraday-provider={provider} unsupported for 15m; forcing alphavantage")
    provider = "alphavantage"

    run_date = str(args.date)

    step97_argv = [
        "--source",
        "alphavantage",
        "--top-n",
        str(int(args.top_n)),
        "--date",
        run_date,
        "--max-inflight",
        str(int(args.step97_max_inflight)),
        "--max-attempts",
        str(int(args.step97_max_attempts)),
        "--backoff-base-seconds",
        str(float(args.step97_backoff_base_seconds)),
        "--sleep-cap-seconds",
        str(float(args.step97_sleep_cap_seconds)),
    ]
    tickers_file = str(args.tickers_file or "").strip()
    if tickers_file:
        step97_argv += ["--tickers-file", tickers_file]
    else:
        step97_argv += [
            "--build-rolling",
            "--rolling-bdays",
            str(int(args.step97_rolling_bdays)),
            "--step5b-history",
            str(args.step5b_history),
        ]
    step97_argv += ["--workers", str(int(args.step97_workers))]
    step97_write_raw = str(os.getenv("STEP97_WRITE_RAW", "0")).strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    if not step97_write_raw:
        step97_argv += ["--no-raw"]
    if int(args.step97_requests_per_minute) > 0:
        step97_argv += ["--requests-per-minute", str(int(args.step97_requests_per_minute))]

    if _invoke_main(step97.main, "step97", step97_argv) != 0:
        return 2

    hhmm = _latest_step97_hhmm(run_date)

    if not bool(args.skip_intraday_pull):
        print("[sniper_unified] intraday raw pull is removed; using Postgres intraday data")

    step98_argv = [
        "--asof-date",
        run_date,
        "--asof-hhmm",
        hhmm,
        "--snapshot-source",
        "auto",
        "--intraday-provider",
        provider,
    ]
    if _invoke_main(step98.main, "step98", step98_argv) != 0:
        return 3

    step98_features = _resolve_step98_features(run_date, hhmm)

    step99_argv = [
        "--asof-date",
        run_date,
        "--asof-hhmm",
        hhmm,
        "--features-file",
        str(step98_features),
        "--intraday-provider",
        provider,
        "--intraday-source",
        str(args.intraday_source),
    ]
    if _invoke_main(step99.main, "step99", step99_argv) != 0:
        return 4

    step99_snap = ROOT_DIR / "data" / "gates" / "step99" / "latest_snap.parquet"
    step114_argv = [
        "--mode",
        "live",
        "--snapshot-file",
        str(step99_snap),
        "--execution-mode",
        "BOTH",
    ]
    if _invoke_main(step114.main, "step114", step114_argv) != 0:
        return 5

    print("[sniper_unified] completed steps 97->98->99->114 successfully")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
