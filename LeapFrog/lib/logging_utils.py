"""Structured logging helpers.
- Write module logs to data/logs/YYYYMMDD_<module>.log
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone


def get_logger(log_path: str):
    os.makedirs(os.path.dirname(log_path), exist_ok=True)

    def _log(**kwargs):
        payload = {
            "ts_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            **kwargs,
        }
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(payload) + "\n")

    return _log
