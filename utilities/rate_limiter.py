"""Simple cross-process rate limiter using a shared lock file.

Designed to throttle API requests across multiple scripts/processes.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import List, Optional

import fcntl


def _env_int(name: str, default: int = 0) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return int(str(raw).strip())
    except Exception:
        return default


def limiter_from_env(key: str, rpm: int = 0, state_dir: Optional[Path] = None) -> Optional["RateLimiter"]:
    """Create a limiter from env or explicit rpm.

    Env lookup order:
      RATE_LIMIT_<KEY>_RPM, <KEY>_RPM, RATE_LIMIT_RPM
    """
    if rpm is None or rpm <= 0:
        k = key.strip().upper()
        rpm = _env_int(f"RATE_LIMIT_{k}_RPM", 0)
        if rpm <= 0:
            rpm = _env_int(f"{k}_RPM", 0)
        if rpm <= 0 and k == "FACTSET":
            rpm = _env_int("FACTSET_RATE_LIMIT_PER_MIN", 0)
        if rpm <= 0:
            rpm = _env_int("RATE_LIMIT_RPM", 0)
    k = key.strip().upper()
    if _env_int(f"RATE_LIMIT_{k}_DISABLED", 0) == 1:
        return None
    if k == "FACTSET" and os.getenv("FACTSET_RATE_LIMIT_DISABLED", "").strip() == "1":
        return None
    if rpm and rpm > 0:
        return RateLimiter(rpm=int(rpm), key=key, state_dir=state_dir)
    return None


class RateLimiter:
    def __init__(
        self,
        rpm: int,
        key: str,
        state_dir: Optional[Path] = None,
    ) -> None:
        if rpm <= 0:
            raise ValueError("rpm must be > 0")
        self.rpm = int(rpm)
        self.key = key.strip() or "default"
        self.window_s = 60.0
        self.state_dir = state_dir or Path(os.getenv("RATE_LIMIT_STATE_DIR", "/tmp"))
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.state_dir / f"quantmodels_rl_{self.key}.json"

    def _load(self, fh) -> List[float]:
        fh.seek(0)
        raw = fh.read().strip()
        if not raw:
            return []
        try:
            data = json.loads(raw)
            return [float(x) for x in data if isinstance(x, (int, float))]
        except Exception:
            return []

    def _save(self, fh, timestamps: List[float]) -> None:
        fh.seek(0)
        fh.truncate()
        fh.write(json.dumps(timestamps))
        fh.flush()

    def acquire(self) -> float:
        """Block until a request can be made. Returns total sleep time."""
        slept = 0.0
        while True:
            with open(self.path, "a+") as fh:
                fcntl.flock(fh, fcntl.LOCK_EX)
                now = time.time()
                ts = [t for t in self._load(fh) if now - t < self.window_s]
                if len(ts) < self.rpm:
                    ts.append(now)
                    self._save(fh, ts)
                    fcntl.flock(fh, fcntl.LOCK_UN)
                    return slept
                oldest = min(ts) if ts else now
                wait_s = max(0.0, self.window_s - (now - oldest))
                fcntl.flock(fh, fcntl.LOCK_UN)
            if wait_s > 0:
                time.sleep(wait_s)
                slept += wait_s
