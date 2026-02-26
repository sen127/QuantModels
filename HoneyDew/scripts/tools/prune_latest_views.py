#!/usr/bin/env python3
"""
Archive non-essential root-level HoneyDew outputs (non-destructive).

Machine history remains in parquet tapes and archives.
This utility only moves extra root-level files from:
- HoneyDew/data/outputs
into a timestamped archive folder.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import fnmatch
import shutil
from pathlib import Path


KEEP_OUTPUT_PATTERNS = [
    "run_manifest_latest.json",
]


def _matches_any(name: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(name, p) for p in patterns)


def _move_file(src: Path, dst: Path, dry_run: bool, rows: list[list[str]], delete: bool = False) -> None:
    size = src.stat().st_size if src.exists() else 0
    if delete:
        rows.append(["delete", str(src), "(deleted)", str(size)])
        if not dry_run:
            src.unlink()
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        rows.append(["move", str(src), str(dst), str(size)])
        if not dry_run:
            shutil.move(str(src), str(dst))


def _collect_root_files(root: Path) -> list[Path]:
    if not root.exists():
        return []
    return sorted([p for p in root.iterdir() if p.is_file()])


def _archive_non_latest(
    src_root: Path,
    keep_patterns: list[str],
    archive_root: Path,
    dry_run: bool,
    rows: list[list[str]],
    delete: bool = False,
) -> int:
    moved = 0
    for p in _collect_root_files(src_root):
        if _matches_any(p.name, keep_patterns):
            continue
        _move_file(p, archive_root / p.name, dry_run=dry_run, rows=rows, delete=delete)
        moved += 1
    return moved


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Archive or delete non-essential root-level outputs.")
    p.add_argument(
        "--root",
        type=Path,
        default=Path("/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew"),
        help="HoneyDew root path.",
    )
    p.add_argument("--dry-run", action="store_true", help="Show planned actions only.")
    p.add_argument("--delete", action="store_true", help="Delete files instead of moving to archive.")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    root = args.root.resolve()
    outputs = root / "data" / "outputs"
    ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    archive = root / "data" / "archive" / "active_view_prune" / f"prune_{ts}"

    rows: list[list[str]] = []
    moved_outputs = _archive_non_latest(
        src_root=outputs,
        keep_patterns=KEEP_OUTPUT_PATTERNS,
        archive_root=archive / "outputs",
        dry_run=args.dry_run,
        rows=rows,
        delete=args.delete,
    )
    summary = {
        "action": "deleted" if args.delete else "moved",
        "count": moved_outputs,
        "dry_run": str(args.dry_run),
    }

    if not args.dry_run and rows:
        if not args.delete:
            archive.mkdir(parents=True, exist_ok=True)
            manifest = archive / "manifest.csv"
            with manifest.open("w", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(["action", "src", "dst", "size_bytes"])
                w.writerows(rows)
            summary_path = archive / "summary.txt"
            with summary_path.open("w") as fh:
                for k, v in summary.items():
                    fh.write(f"{k}={v}\n")

    print("Prune summary:")
    for k, v in summary.items():
        print(f"- {k}: {v}")
    if args.dry_run or not rows:
        print("- archive_root: (none)")
    else:
        print(f"- archive_root: {archive}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
