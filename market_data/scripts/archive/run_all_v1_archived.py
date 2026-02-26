#!/usr/bin/env python3
"""
Central orchestrator for market_data ingestion.
Runs FactSet and OHLCV updates in sequence.
"""
import argparse
import subprocess
import sys
import time
import os
from pathlib import Path

# Adjust path to import from root
ROOT = Path(__file__).resolve().parents[2]

def run_script(script_path: Path, args: list[str]) -> bool:
    print(f"
>>> Running {script_path.name}...")
    cmd = [sys.executable, str(script_path)] + args
    try:
        subprocess.run(cmd, check=True)
        return True
    except subprocess.CalledProcessError as e:
        print(f"!!! Error running {script_path.name}: {e}")
        return False

def main():
    default_workers = max(1, int(os.getenv("QM_WORKERS", "4")))
    ap = argparse.ArgumentParser(description='QuantModels Market Data Orchestrator')
    ap.add_argument('--date', default=time.strftime('%Y-%m-%d'), help='Target date (YYYY-MM-DD)')
    ap.add_argument('--workers', type=int, default=default_workers, help='Concurrent workers')
    ap.add_argument('--max', type=int, default=0, help='Max entities per script (for testing)')
    ap.add_argument('--resume', action='store_true', help='Resume from raw files')
    ap.add_argument('--skip-ohlcv', action='store_true', help='Skip OHLCV steps')
    ap.add_argument('--skip-factset', action='store_true', help='Skip FactSet steps')
    
    args = ap.parse_args()
    
    scripts_root = ROOT / 'market_data' / 'scripts'
    factset_dir = scripts_root / 'factset'
    ohlcv_dir = scripts_root / 'ohlcv'
    
    # Common arguments for FactSet scripts
    fs_args = ['--date', args.date, '--workers', str(args.workers)]
    if args.max > 0:
        fs_args += ['--max', str(args.max)]
    if args.resume:
        fs_args += ['--resume']
        
    # Steps
    if not args.skip_factset:
        # Step 01 is usually run once or manually, but we can include it with --only-missing in main logic if it supported it.
        # For now, we follow the sequence 02-07.
        factset_scripts = [
            '02_daily_pull_overview_key_stats.py',
            '03_daily_pull_overview_current_cap.py',
            '04_weekly_pull_overview_transactions.py',
            '05_monthly_pull_overview_profile.py',
            '06_monthly_pull_overview_peer_list.py',
            '07_monthly_pull_financial_highlights.py'
        ]
        
        for s in factset_scripts:
            path = factset_dir / s
            if path.exists():
                if not run_script(path, fs_args):
                    print(f"FactSet pipeline halted at {s}")
                    break
            else:
                print(f"Warning: script not found: {path}")

    if not args.skip_ohlcv:
        ohlcv_scripts = [
            ('02b_daily_pull_ohlcv.py', ['--workers', str(args.workers)]),
            ('03_pull_ohlcv_intraday_tiingo.py', ['--workers', str(args.workers), '--asof-date', args.date])
        ]
        
        for s, s_args in ohlcv_scripts:
            path = ohlcv_dir / s
            if path.exists():
                # Add test limit if specified
                if args.max > 0:
                    s_args += ['--limit', str(args.max)]
                run_script(path, s_args)
            else:
                print(f"Warning: script not found: {path}")

    print("
Orchestration complete.")

if __name__ == '__main__':
    main()
