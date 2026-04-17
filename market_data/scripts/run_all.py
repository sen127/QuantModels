#!/usr/bin/env python3
"""
Central Market Data Orchestrator
--------------------------------
This script is the single entry point for all market data ingestion and processing.
It manages tasks across different frequencies:
- Hourly: Real-time alerts, email ingestion.
- Daily: OHLCV updates, key statistics, market cap.
- Weekly: Transaction summaries, ownership updates.
- Monthly: Company profiles, peer lists, financial deep-dives.

Design:
- Single script approach for better control and unified logging.
- Uses system time to determine which 'frequency buckets' to execute.
- Can be run via a simple cron job every hour.
"""

import argparse
import subprocess
import sys
import os
from datetime import datetime
from pathlib import Path
import time

# Project Root Setup
# market_data/scripts/run_all.py -> parents[2] is root
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCHEDULER_LOG = ROOT / "logs" / "scheduler_run.log"


def append_scheduler_log(task_name: str, task_type: str, status: str, duration_s: float | None = None, message: str = ""):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    SCHEDULER_LOG.parent.mkdir(parents=True, exist_ok=True)
    parts = [ts, f"type={task_type}", f"task={task_name}", f"status={status}"]
    if duration_s is not None:
        parts.append(f"duration_s={duration_s:.2f}")
    if message:
        parts.append(f"message={message.replace(chr(10), ' ')[:500]}")
    with SCHEDULER_LOG.open("a", encoding="utf-8") as f:
        f.write(" | ".join(parts) + "\n")

def run_task(name, script_rel_path, args=None):
    """Helper to run a sub-script and log status."""
    print(f"\n>>> [TASK: {name}] Starting...")
    start = time.perf_counter()
    script_path = ROOT / script_rel_path
    if not script_path.exists():
        msg = f"Script not found: {script_path}"
        print(f"!!! [ERROR] {msg}")
        append_scheduler_log(name, "python", "failure", 0.0, msg)
        return False
    
    # Ensure root is in PYTHONPATH for the sub-process
    env = os.environ.copy()
    current_pythonpath = env.get("PYTHONPATH", "")
    if str(ROOT) not in current_pythonpath:
        env["PYTHONPATH"] = f"{ROOT}:{current_pythonpath}".strip(":")

    cmd = [sys.executable, str(script_path)] + (args or [])
    try:
        subprocess.run(cmd, check=True, env=env)
        duration = time.perf_counter() - start
        print(f">>> [TASK: {name}] Completed successfully.")
        append_scheduler_log(name, "python", "success", duration)
        return True
    except subprocess.CalledProcessError as e:
        duration = time.perf_counter() - start
        print(f"!!! [ERROR] {name} failed with exit code {e.returncode}")
        append_scheduler_log(name, "python", "failure", duration, f"exit_code={e.returncode}")
        return False

def run_shell_task(name, script_rel_path, env_vars=None):
    """Helper to run a shell script and log status."""
    print(f"\n>>> [SHELL TASK: {name}] Starting...")
    start = time.perf_counter()
    script_path = ROOT / script_rel_path
    if not script_path.exists():
        msg = f"Script not found: {script_path}"
        print(f"!!! [ERROR] {msg}")
        append_scheduler_log(name, "shell", "failure", 0.0, msg)
        return False
    
    env = os.environ.copy()
    if env_vars:
        env.update(env_vars)
    
    # Ensure root is in PYTHONPATH for the sub-process
    current_pythonpath = env.get("PYTHONPATH", "")
    if str(ROOT) not in current_pythonpath:
        env["PYTHONPATH"] = f"{ROOT}:{current_pythonpath}".strip(":")
    
    try:
        subprocess.run(["bash", str(script_path)], check=True, env=env)
        duration = time.perf_counter() - start
        print(f">>> [SHELL TASK: {name}] Completed successfully.")
        append_scheduler_log(name, "shell", "success", duration)
        return True
    except subprocess.CalledProcessError as e:
        duration = time.perf_counter() - start
        print(f"!!! [ERROR] {name} failed with exit code {e.returncode}")
        append_scheduler_log(name, "shell", "failure", duration, f"exit_code={e.returncode}")
        return False

def main():
    try:
        from utilities.env_loader import load_env
        load_env()
    except ImportError:
        # Fallback if path setup above failed for some reason
        pass
    
    default_workers = max(1, int(os.getenv("QM_WORKERS", "4")))
    parser = argparse.ArgumentParser(description='Universal Market Data Orchestrator')
    parser.add_argument('--force', choices=['hourly', 'daily', 'weekly', 'monthly'], help='Force run a specific bucket')
    parser.add_argument('--limit', type=int, default=100, help='Limit for email ingestion')
    parser.add_argument('--workers', type=int, default=default_workers, help='Concurrent workers for data pulls')
    args = parser.parse_args()

    def _env_flag(name: str, default: bool = True) -> bool:
        raw = str(os.getenv(name, "1" if default else "0")).strip().lower()
        return raw in {"1", "true", "yes", "y", "on"}

    run_main_step7_intraday = _env_flag("RUN_MAIN_STEP7_INTRADAY", True)
    run_main_sniper_intraday = _env_flag("RUN_MAIN_SNIPER_INTRADAY", True)

    now = datetime.now()
    hour = now.hour
    minute = now.minute
    weekday = now.weekday()  # 0=Monday
    day_of_month = now.day
    is_weekday = weekday < 5
    is_sun_to_fri = weekday != 5  # skip only Saturday
    minutes_since_midnight = hour * 60 + minute

    print(f"Orchestrator Heartbeat: {now.strftime('%Y-%m-%d %H:%M:%S')}")
    append_scheduler_log("orchestrator_heartbeat", "orchestrator", "info", None, now.strftime("%Y-%m-%d %H:%M:%S"))

    # ==========================================
    # 1. FREQUENCY-BASED TASKS
    # ==========================================
    print("\n--- Checking Scheduled Tasks ---")
    
    # Task: Ingest FactSet Email Alerts (24/7 hourly at HH:00)
    if minute == 0:
        run_task("FactSet Email Ingest", "market_data/scripts/events/ingest_factset_emails.py", ["--limit", str(args.limit)])
    else:
        print(f"--- [Email Ingest] Skipping (Hourly only, current minute: {minute}) ---")

    # Task: HoneyDew intraday loops (market hours only)
    # - Step7 core recheck: every 15 mins
    # - Sniper options/gamma: every 30 mins
    is_market_hours = (
        is_weekday and
        (hour > 9 or (hour == 9 and minute >= 30)) and 
        (hour < 16 or (hour == 16 and minute == 0))
    )
    if is_market_hours:
        # Step7 core intraday recheck (lightweight): 15-minute cadence.
        if run_main_step7_intraday:
            run_shell_task(
                "HoneyDew Step7 Intraday",
                "HoneyDew/scripts/run_all.sh",
                {
                    "RUN_CORE_BLOCK": "0",
                    "RUN_SNIPER_BLOCK": "0",
                    "RUN_STEP7_INTRADAY": "1",
                    "RUN_STEP4_INTRADAY": "1",
                },
            )
        else:
            print("--- [HoneyDew Step7 Intraday] Disabled via RUN_MAIN_STEP7_INTRADAY=0 ---")

        # Sniper (heavy options/gamma): 30-minute cadence on :00 and :30.
        run_sniper_now = (minute % 30 == 0)
        if run_sniper_now and run_main_sniper_intraday:
            run_shell_task(
                "HoneyDew Sniper",
                "HoneyDew/scripts/run_all.sh",
                {
                    "RUN_CORE_BLOCK": "0",
                    "RUN_SNIPER_BLOCK": "1",
                    "RUN_STEP7_INTRADAY": "0",
                    # Intraday filesystem pull is removed; keep DB-first sniper path.
                    "RUN_SNIPER_INTRADAY_RAW_PULL": "0",
                    # Do not use options contract premium as underlying spot in Step98.
                    "QM_STEP98_ALLOW_OPTIONS_LAST_SPOT": "0",
                },
            )
        elif run_sniper_now and not run_main_sniper_intraday:
            print("--- [HoneyDew Sniper] Disabled via RUN_MAIN_SNIPER_INTRADAY=0 ---")
        else:
            print(f"--- [HoneyDew Sniper] Skipping this tick (30m cadence; now {hour:02d}:{minute:02d}) ---")
    else:
        print(f"--- [HoneyDew Intraday] Skipping (Weekdays 09:30-16:00 only; now {hour:02d}:{minute:02d}) ---")

    # Task: LeapFrog Signal Generation (Scheduled for 9:30, 12:00, 15:30)
    is_leapfrog_time = (
        is_weekday and
        ((hour == 9 and minute == 30) or 
         (hour == 12 and minute == 0) or 
         (hour == 15 and minute == 30))
    )
    if is_leapfrog_time:
        run_task("LeapFrog Pipeline", "LeapFrog/scripts/backtest/06_run_all.py", ["--mode", "LIVE"])

    # ==========================================
    # 2. DAILY TASKS (run at 21:00 so data is ready before nightly model runs)
    # ==========================================
    if args.force == 'daily' or (is_sun_to_fri and hour == 21 and minute == 0):
        print("\n--- Executing Daily Data Bucket ---")
        if is_weekday:
            run_task(
                "AV Company Overview Daily",
                "market_data/scripts/postgres/av_company_overview_daily.py",
                [
                    "--from-db-ohlcv-ok",
                    "--status-table", "av_company_overview_ticker_status",
                    "--overview-status-table", "av_company_overview_ticker_status",
                    "--workers", "4",
                    "--rpm", "550",
                    "--batch-size", "100",
                ],
            )
            run_task(
                "AV Earnings Calendar Daily",
                "market_data/scripts/postgres/av_earnings_calendar_daily.py",
                [
                    "--horizon", "12month",
                ],
            )

    # Task: AV OHLCV daily incremental refresh (weekdays 20:00)
    if is_sun_to_fri and hour == 20 and minute == 0:
        run_task(
            "AV OHLCV Daily",
            "market_data/scripts/postgres/av_ohlcv_daily.py",
            [
                "--mode", "daily",
                "--from-status-ok",
                "--status-table", "av_ohlcv_ticker_status",
                "--repair-bdays", "2",
                "--workers", "4",
                "--rpm", "550",
                "--batch-size", "100",
            ],
        )

    # Task: ATS weekly missing-only sync to Postgres (weekdays 21:00)
    if is_sun_to_fri and hour == 21 and minute == 0:
        run_task(
            "ATS Weekly Sync",
            "market_data/scripts/postgres/ats_weekly.py",
            [],
        )


    # ==========================================
    # 3. WEEKLY TASKS (e.g., Every Saturday at 02:00)
    # ==========================================
    if args.force == 'weekly' or (weekday == 5 and hour == 2):
        print("\n--- Executing Weekly Bucket ---")
        # Placeholder for Weekly tasks (Transactions, etc.)
        pass

    # ==========================================
    # 4. MONTHLY TASKS (e.g., 1st of every month at 04:00)
    # ==========================================
    if args.force == 'monthly' or (day_of_month == 1 and hour == 4):
        print("\n--- Executing Monthly Bucket ---")
        # Placeholder for Monthly tasks (Profiles, Financials, etc.)
        pass

    print("\nOrchestration run complete.")

if __name__ == "__main__":
    main()
