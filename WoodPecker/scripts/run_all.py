#!/usr/bin/env python3
"""Run WoodPecker pipeline steps.

Usage:
  python3 scripts/run_all.py daily [--force] [--force-weekly]
  python3 scripts/run_all.py weekly
  python3 scripts/run_all.py step <id>
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Tuple
import subprocess


STEP_DEFS = {
    "01a": ["scripts/01a_fetch_master_symbols_tiingo.py"],
    "01_fast": ["scripts/01_build_universe.py", "--fast"],
    "02": ["scripts/02_pull_daily_bars.py"],
    "01_full": ["scripts/01_build_universe.py", "--full"],
}

WEEKLY_STEPS = ["01a"]
DAILY_STEPS = ["01_fast", "02", "01_full"]


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run WoodPecker pipeline steps")
    subparsers = parser.add_subparsers(dest="mode", required=True)

    daily = subparsers.add_parser("daily", help="Run daily pipeline")
    weekly = subparsers.add_parser("weekly", help="Run weekly pipeline")
    step = subparsers.add_parser("step", help="Run a single step")
    step.add_argument("step_id", choices=STEP_DEFS.keys())

    # Add new flags only to daily subparser
    daily.add_argument("--force", action="store_true", help="Run daily steps even on weekends")
    daily.add_argument("--force-weekly", action="store_true", help="Also run weekly symbol refresh (01a) now")

    for p in (daily, weekly, step):
        p.add_argument("--dry-run", action="store_true", help="Print steps without executing")
        p.add_argument("--from", dest="from_id", choices=STEP_DEFS.keys(), help="Start from step id")
        p.add_argument("--until", dest="until_id", choices=STEP_DEFS.keys(), help="Stop after step id")
        p.add_argument("--continue-on-error", action="store_true", help="Continue after a failed step")

    return parser.parse_args()


def _now_stamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def _load_lock(lock_path: Path) -> Tuple[int, str] | None:
    if not lock_path.exists():
        return None
    try:
        raw = lock_path.read_text(encoding="utf-8").strip()
        if not raw:
            return None
        parts = raw.split(",", 1)
        pid = int(parts[0])
        ts = parts[1] if len(parts) > 1 else ""
        return pid, ts
    except Exception:
        return None


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _acquire_lock(lock_path: Path) -> None:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    existing = _load_lock(lock_path)
    if existing:
        pid, ts = existing
        if _pid_alive(pid):
            raise RuntimeError(f"Lock exists with active PID {pid} (since {ts}).")
    lock_path.write_text(f"{os.getpid()},{_now_stamp()}", encoding="utf-8")


def _release_lock(lock_path: Path) -> None:
    try:
        if lock_path.exists():
            lock_path.unlink()
    except Exception:
        pass


def _resolve_steps(mode: str, step_id: str | None) -> List[str]:
    if mode == "weekly":
        return WEEKLY_STEPS.copy()
    if mode == "daily":
        return DAILY_STEPS.copy()
    if mode == "step":
        return [step_id] if step_id else []
    return []


def _apply_from_until(steps: List[str], from_id: str | None, until_id: str | None) -> List[str]:
    if not steps:
        return steps

    if from_id:
        if from_id not in steps:
            raise ValueError(f"--from {from_id} not in selected steps")
        steps = steps[steps.index(from_id) :]
    if until_id:
        if until_id not in steps:
            raise ValueError(f"--until {until_id} not in selected steps")
        steps = steps[: steps.index(until_id) + 1]
    return steps


def _run_step(
    root: Path,
    step_id: str,
    log_file,
    dry_run: bool,
) -> Tuple[bool, float]:
    cmd = [sys.executable] + STEP_DEFS[step_id]
    start = time.perf_counter()

    if dry_run:
        log_file.write(f"DRY RUN: {' '.join(cmd)}\n")
        log_file.flush()
        return True, 0.0

    print(f"RUN: {' '.join(cmd)}")
    log_file.write(f"RUN: {' '.join(cmd)}\n")
    log_file.flush()

    result = subprocess.run(
        cmd,
        cwd=str(root),
        stdout=log_file,
        stderr=log_file,
        text=True,
    )

    duration = time.perf_counter() - start
    ok = result.returncode == 0
    log_file.write(f"RESULT: {step_id} rc={result.returncode} duration={duration:.2f}s\n")
    log_file.flush()
    return ok, duration


def main() -> int:
    args = _parse_args()
    root = Path(__file__).resolve().parents[1]
    logs_runs = root / "logs" / "runs"
    logs_error = root / "logs" / "error"
    logs_runs.mkdir(parents=True, exist_ok=True)
    logs_error.mkdir(parents=True, exist_ok=True)

    run_stamp = _now_stamp()
    run_log_path = logs_runs / f"run_all_{run_stamp}.log"
    error_log_path = logs_error / "run_all_errors.log"
    lock_path = root / "data" / "cache" / "run_all.lock"

    try:
        _acquire_lock(lock_path)
    except Exception as exc:
        print(f"Cannot start: {exc}")
        return 1

    steps = _resolve_steps(args.mode, getattr(args, "step_id", None))

    # Weekend logic for daily mode with force and force_weekly flags
    if args.mode == "daily":
        today = datetime.now().weekday()  # Monday=0 ... Sunday=6

        if today == 5:  # Saturday
            if args.force:
                # run normal daily steps
                if args.force_weekly and "01a" not in steps:
                    steps = ["01a"] + steps
            else:
                print("Daily run skipped: Saturday (market closed). Use --force to override.")
                _release_lock(lock_path)
                return 0
        elif today == 6:  # Sunday
            if args.force:
                # run normal daily steps
                if args.force_weekly and "01a" not in steps:
                    steps = ["01a"] + steps
            else:
                # run only weekly step 01a
                print("Sunday run: only weekly symbol refresh (01a) will be run.")
                steps = ["01a"]

        else:
            # Weekday: if force_weekly, prepend 01a if not present
            if args.force_weekly and "01a" not in steps:
                steps = ["01a"] + steps

    try:
        steps = _apply_from_until(steps, args.from_id, args.until_id)
    except Exception as exc:
        _release_lock(lock_path)
        print(f"Invalid step range: {exc}")
        return 1

    results: Dict[str, Tuple[bool, float]] = {}

    with run_log_path.open("w", encoding="utf-8") as run_log:
        try:
            run_log.reconfigure(line_buffering=True)
        except Exception:
            pass
        run_log.write(f"Run started: {run_stamp}\n")
        run_log.write(f"Mode: {args.mode}\n")
        run_log.write(f"Steps: {', '.join(steps) if steps else 'none'}\n")
        run_log.write(f"Dry run: {args.dry_run}\n")
        run_log.write("\n")
        run_log.flush()

        for step_id in steps:
            ok, duration = _run_step(root, step_id, run_log, args.dry_run)
            results[step_id] = (ok, duration)

            if not ok:
                with error_log_path.open("a", encoding="utf-8") as err_log:
                    err_log.write(
                        f"{run_stamp} step={step_id} status=failed log={run_log_path}\n"
                    )
                if not args.continue_on_error:
                    break

        run_log.write("Run completed\n")
        run_log.flush()

    _release_lock(lock_path)

    # Summary
    print("Run summary")
    for step_id in steps:
        if step_id not in results:
            print(f"  {step_id}: not_run")
            continue
        ok, duration = results[step_id]
        status = "ok" if ok else "failed"
        print(f"  {step_id}: {status} ({duration:.2f}s)")
    print(f"  Log: {run_log_path}")

    if any(not ok for ok, _ in results.values()):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
