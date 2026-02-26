#!/usr/bin/env python3
"""
Run with "python scripts/00_init_environment.py"
"""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from typing import List

import yaml


def _write_log(log_path: Path, lines: List[str]) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("w", encoding="utf-8") as f:
        for line in lines:
            f.write(f"{line}\n")


def _ensure_file(path: Path, header: str | None = None) -> bool:
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        if header:
            f.write(header)
    return True


def _ensure_dir(path: Path) -> bool:
    if path.exists():
        return False
    path.mkdir(parents=True, exist_ok=True)
    return True


def _validate_config(config_path: Path) -> List[str]:
    if not config_path.exists():
        raise FileNotFoundError(f"Missing config file: {config_path}")

    with config_path.open("r", encoding="utf-8") as f:
        config = yaml.safe_load(f) or {}

    if not isinstance(config, dict):
        raise ValueError("Config is not a mapping")

    required_sections = [
        "universe",
        "vcp",
        "pead",
        "trend",
        "dilution",
        "breadth",
        "liquidity",
        "earnings_blocker",
        "correlation",
        "risk",
        "macro_filter",
    ]

    missing = [section for section in required_sections if section not in config]
    if missing:
        raise ValueError(f"Missing config sections: {', '.join(missing)}")

    return required_sections


def _check_dependencies() -> List[str]:
    missing = []
    for name in ["pandas", "numpy", "pyarrow", "yaml"]:
        try:
            __import__(name)
        except Exception:
            missing.append(name)
    return missing


def main() -> int:
    root = Path.cwd()
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = root / "logs" / "runs" / f"{timestamp}_init.log"

    created_dirs: List[str] = []
    created_files: List[str] = []
    log_lines: List[str] = [f"Init started: {timestamp}"]

    try:
        _validate_config(root / "config" / "config.yaml")

        missing_deps = _check_dependencies()
        if missing_deps:
            raise ImportError(f"Missing dependencies: {', '.join(missing_deps)}")

        # Files
        if _ensure_file(root / "config" / "manual_include.txt"):
            created_files.append("config/manual_include.txt")
        if _ensure_file(root / "config" / "manual_exclude.txt"):
            created_files.append("config/manual_exclude.txt")
        if _ensure_file(
            root.parent / "market_data" / "raw" / "symbols" / "tiingo" / "master_symbols.csv",
            header="ticker,exchange,asset_type,is_active\n",
        ):
            created_files.append("market_data/raw/symbols/tiingo/master_symbols.csv")

        # Directories
        required_dirs = [
            root / "logs" / "error",
            root / "logs" / "debug",
            root / "logs" / "runs",
            root / "data" / "raw" / "intraday_1m",
            root / "data" / "raw" / "insider",
            root / "data" / "raw" / "macro",
            root / "data" / "processed" / "universe",
            root / "data" / "processed" / "features_core",
            root / "data" / "processed" / "features_insider",
            root / "data" / "processed" / "features_dilution",
            root / "data" / "processed" / "breadth",
            root / "data" / "processed" / "liquidity",
            root / "data" / "processed" / "correlations",
            root / "data" / "outputs" / "signals_daily",
            root / "data" / "outputs" / "honeydew_intraday",
            root / "data" / "outputs" / "trade_plans",
            root / "data" / "outputs" / "risk_reports",
            root / "data" / "archive" / "daily_snapshots",
            root / "data" / "archive" / "backtests",
            root / "data" / "archive" / "signals",
            root / "data" / "trades" / "live_trades",
            root / "data" / "trades" / "trade_plans",
            root / "data" / "results" / "daily_reports",
            root / "data" / "results" / "risk_reports",
            root / "data" / "cache",
        ]

        for path in required_dirs:
            if _ensure_dir(path):
                created_dirs.append(str(path.relative_to(root)))

        log_lines.append("Config validated")
        log_lines.append("Dependencies validated")
        if created_dirs:
            log_lines.append(f"Created dirs: {', '.join(created_dirs)}")
        if created_files:
            log_lines.append(f"Created files: {', '.join(created_files)}")
        log_lines.append("Init completed")

        _write_log(log_path, log_lines)

        print("Init summary")
        print("  Config validated: yes")
        print("  Dependencies validated: yes")
        print(f"  Created dirs: {len(created_dirs)}")
        print(f"  Created files: {len(created_files)}")
        print(f"  Log: {log_path}")

        return 0

    except Exception as exc:
        log_lines.append(f"Init failed: {exc}")
        _write_log(log_path, log_lines)
        print(f"Init failed: {exc}")
        print(f"Log: {log_path}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
