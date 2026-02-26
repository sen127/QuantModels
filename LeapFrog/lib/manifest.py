"""Run manifest helpers.
- Write LeapFrog/data/logs/json/run_manifest_YYYYMMDD.json
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone


def write_manifest(run_date: str, payload: dict) -> None:
    out_dir = "LeapFrog/data/logs/json"
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"run_manifest_{run_date}.json")
    base = {
        "run_date": run_date,
        "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    base.update(payload)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(base, f, indent=2)
