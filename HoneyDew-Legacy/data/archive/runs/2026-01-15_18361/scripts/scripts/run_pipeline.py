"""HoneyDew pipeline runner (v1)

Currently implemented:
- Step 1: ATS anomaly detection (institutional activity)

Usage (from project root):
  python -m scripts.run_pipeline --step 1

Or run Step 1 directly:
  python -m scripts.step1_ats_anomaly --help
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


def _project_root() -> Path:
    # This file is HoneyDew/scripts/run_pipeline.py
    return Path(__file__).resolve().parents[1]


def run_step1(args: argparse.Namespace) -> int:
    root = _project_root()
    cmd = [
        sys.executable,
        str(root / "scripts" / "step1_ats_anomaly.py"),
        "--ats-dir",
        str(root / "data" / "ats_raw"),
        "--out-dir",
        str(root / "data" / "outputs"),
        "--lookback",
        str(args.lookback),
        "--min-history",
        str(args.min_history),
        "--z-threshold",
        str(args.z_threshold),
        "--percentile-threshold",
        str(args.percentile_threshold),
        "--min-venues",
        str(args.min_venues),
        "--min-weekly-shares",
        str(args.min_weekly_shares),
    ]

    if args.latest_week is not None:
        cmd += ["--latest-week", args.latest_week]

    if args.verbose:
        cmd.append("--verbose")

    return subprocess.call(cmd)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run HoneyDew pipeline steps")
    parser.add_argument("--step", type=int, choices=[1], default=1, help="Which step to run (v1 supports step 1)")

    # Pass-through params to step 1
    parser.add_argument("--lookback", type=int, default=12, help="Lookback window (weeks) for rolling stats")
    parser.add_argument("--min-history", type=int, default=6, help="Minimum prior weeks required to score a symbol")
    parser.add_argument("--z-threshold", type=float, default=2.0, help="Z-score threshold for anomaly")
    parser.add_argument(
        "--percentile-threshold",
        type=float,
        default=0.90,
        help="Percentile threshold vs prior weeks (0-1). Example: 0.90 = top decile.",
    )
    parser.add_argument("--min-venues", type=int, default=3, help="Minimum ATS venues active in the week")
    parser.add_argument("--min-weekly-shares", type=float, default=50_000, help="Minimum ATS weekly shares (combined tiers)")
    parser.add_argument(
        "--latest-week",
        type=str,
        default=None,
        help="Override latest week (YYYY-MM-DD). If omitted, inferred from filenames.",
    )
    parser.add_argument("--verbose", action="store_true", help="Verbose logging")

    args = parser.parse_args()

    if args.step == 1:
        return run_step1(args)

    return 2


if __name__ == "__main__":
    raise SystemExit(main())

"""HoneyDew pipeline runner (v1)

Currently implemented:
- Step 1: ATS anomaly detection (institutional activity)

Usage (from project root):
  python scripts/run_pipeline.py --step 1

Or run Step 1 directly:
  python scripts/step1_ats_anomaly.py --help
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


def _project_root() -> Path:
    # This file is HoneyDew/scripts/run_pipeline.py
    return Path(__file__).resolve().parents[1]


def run_step1(args: argparse.Namespace) -> int:
    root = _project_root()
    cmd = [
        sys.executable,
        str(root / "scripts" / "step1_ats_anomaly.py"),
        "--ats-dir",
        str(root / "data" / "ats_raw"),
        "--out-dir",
        str(root / "data" / "outputs"),
        "--lookback",
        str(args.lookback),
        "--min-history",
        str(args.min_history),
        "--z-threshold",
        str(args.z_threshold),
        "--percentile-threshold",
        str(args.percentile_threshold),
        "--min-venues",
        str(args.min_venues),
        "--min-weekly-shares",
        str(args.min_weekly_shares),
    ]

    if args.latest_week is not None:
        cmd += ["--latest-week", args.latest_week]

    if args.verbose:
        cmd.append("--verbose")

    return subprocess.call(cmd)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run HoneyDew pipeline steps")
    parser.add_argument("--step", type=int, choices=[1], default=1, help="Which step to run (v1 supports step 1)")

    # Pass-through params to step 1
    parser.add_argument("--lookback", type=int, default=12, help="Lookback window (weeks) for rolling stats")
    parser.add_argument("--min-history", type=int, default=6, help="Minimum prior weeks required to score a symbol")
    parser.add_argument("--z-threshold", type=float, default=2.0, help="Z-score threshold for anomaly")
    parser.add_argument(
        "--percentile-threshold",
        type=float,
        default=0.90,
        help="Percentile threshold vs prior weeks (0-1). Example: 0.90 = top decile.",
    )
    parser.add_argument("--min-venues", type=int, default=3, help="Minimum ATS venues active in the week")
    parser.add_argument("--min-weekly-shares", type=float, default=50_000, help="Minimum ATS weekly shares (combined tiers)")
    parser.add_argument(
        "--latest-week",
        type=str,
        default=None,
        help="Override latest week (YYYY-MM-DD). If omitted, inferred from filenames.",
    )
    parser.add_argument("--verbose", action="store_true", help="Verbose logging")

    args = parser.parse_args()

    if args.step == 1:
        return run_step1(args)

    return 2


if __name__ == "__main__":
    raise SystemExit(main())