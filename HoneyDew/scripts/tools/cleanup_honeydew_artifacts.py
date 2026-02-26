#!/usr/bin/env python3
"""
Non-destructive HoneyDew cleanup utility.

Moves older generated artifacts into a timestamped archive folder and removes
only transient cache/junk files (.DS_Store, __pycache__, .pyc).

Default policy:
- Keep active `data/outputs` files dated on/after 2025-11-01
- Never delete model/report data files (only move to archive)
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import re
import shutil
from pathlib import Path


OUTPUT_DATE_RE = re.compile(r".*?(\d{4}-\d{2}-\d{2})(?:_T[12])?\.csv$")
STEP99_RE = re.compile(r"^step99_(\d{4}-\d{2}-\d{2})_(\d{4})\.csv$")


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Archive old HoneyDew artifacts safely.")
    p.add_argument(
        "--root",
        type=Path,
        default=Path("/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew"),
        help="HoneyDew root directory.",
    )
    p.add_argument(
        "--keep-from",
        default="2025-11-01",
        help="Keep files dated on/after this date (YYYY-MM-DD). Older files are archived.",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Show planned actions without moving/removing files.",
    )
    return p.parse_args()


def safe_move(src: Path, dst: Path, dry_run: bool, rows: list[list[str]]) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    size = src.stat().st_size if src.exists() else 0
    rows.append(["move", str(src), str(dst), str(size)])
    if not dry_run:
        shutil.move(str(src), str(dst))


def safe_remove(path: Path, dry_run: bool, rows: list[list[str]], action: str) -> None:
    size = path.stat().st_size if path.is_file() and path.exists() else 0
    rows.append([action, str(path), "", str(size)])
    if dry_run:
        return
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)
    elif path.exists():
        path.unlink()


def parse_file_date(name: str, regex: re.Pattern[str]) -> dt.date | None:
    m = regex.match(name)
    if not m:
        return None
    try:
        return dt.date.fromisoformat(m.group(1))
    except ValueError:
        return None


def main() -> int:
    args = parse_args()
    root = args.root.resolve()
    keep_from = dt.date.fromisoformat(args.keep_from)
    ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")

    outputs_dir = root / "data" / "outputs"
    archive_root = root / "data" / "archive" / f"cleanup_{ts}"
    outputs_archive = archive_root / "outputs"

    actions: list[list[str]] = []

    # 1) Archive older root-level outputs CSVs with embedded date.
    for p in sorted(outputs_dir.iterdir()):
        if not p.is_file():
            continue
        d = parse_file_date(p.name, OUTPUT_DATE_RE)
        if d is None:
            continue
        if d < keep_from:
            safe_move(p, outputs_archive / p.name, args.dry_run, actions)

    # 2) Archive step99 dated snapshots stored in outputs.
    for p in sorted(outputs_dir.iterdir()):
        if not p.is_file():
            continue
        d = parse_file_date(p.name, STEP99_RE)
        if d is None:
            continue
        if d < keep_from:
            safe_move(p, outputs_archive / "step99" / p.name, args.dry_run, actions)

    # 3) Archive chunk intermediates from outputs/chunks (non-runtime).
    chunks_dir = outputs_dir / "chunks"
    if chunks_dir.exists():
        for p in sorted(chunks_dir.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(chunks_dir)
            safe_move(p, outputs_archive / "chunks" / rel, args.dry_run, actions)

    # 4) Remove transient junk and caches.
    for p in root.rglob(".DS_Store"):
        safe_remove(p, args.dry_run, actions, "remove_file")
    for p in root.rglob("__pycache__"):
        safe_remove(p, args.dry_run, actions, "remove_dir")
    for p in root.rglob("*.pyc"):
        safe_remove(p, args.dry_run, actions, "remove_file")

    # Write manifest/report.
    summary = {
        "moves": sum(1 for r in actions if r[0] == "move"),
        "remove_file": sum(1 for r in actions if r[0] == "remove_file"),
        "remove_dir": sum(1 for r in actions if r[0] == "remove_dir"),
        "total_actions": len(actions),
        "keep_from": args.keep_from,
        "dry_run": str(args.dry_run),
    }

    if not args.dry_run:
        archive_root.mkdir(parents=True, exist_ok=True)
        manifest = archive_root / "manifest.csv"
        with manifest.open("w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["action", "src", "dst", "size_bytes"])
            w.writerows(actions)
        summary_path = archive_root / "summary.txt"
        with summary_path.open("w") as fh:
            for k, v in summary.items():
                fh.write(f"{k}={v}\n")

    print("Cleanup summary:")
    for k, v in summary.items():
        print(f"- {k}: {v}")
    if args.dry_run:
        print("- archive_root: (dry-run, not created)")
    else:
        print(f"- archive_root: {archive_root}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
