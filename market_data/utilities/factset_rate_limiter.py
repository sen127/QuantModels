from __future__ import annotations
import os
import threading
import time
import collections
from typing import Deque, Optional

_RATE_LIMITER_LOCK = threading.Lock()
_RATE_LIMITER: Optional['RateLimiter'] = None

class RateLimiter:
    """
    Simple thread-safe sliding-window rate limiter.
    Enforces max_calls per period_seconds across threads in a single process.
    """
    def __init__(self, max_calls: int, period_seconds: float) -> None:
        self.max_calls = max_calls
        self.period = period_seconds
        self._lock = threading.Lock()
        self._calls = collections.deque()

    def acquire(self) -> None:
        while True:
            with self._lock:
                now = time.monotonic()
                # Remove expired timestamps
                while self._calls and (now - self._calls[0] >= self.period):
                    self._calls.popleft()
                
                if len(self._calls) < self.max_calls:
                    self._calls.append(now)
                    return
                
                # Wait until the oldest call expires
                wait_s = self.period - (now - self._calls[0])
            
            if wait_s > 0:
                time.sleep(wait_s)

def get_rate_limiter() -> Optional[RateLimiter]:
    global _RATE_LIMITER
    with _RATE_LIMITER_LOCK:
        if _RATE_LIMITER:
            return _RATE_LIMITER
        
        if os.getenv('FACTSET_RATE_LIMIT_DISABLED', '').strip() == '1':
            _RATE_LIMITER = None
            return None
        
        raw = os.getenv('FACTSET_RATE_LIMIT_PER_MIN', '20').strip()
        try:
            limit = int(raw)
        except Exception:
            limit = 20
        
        if limit <= 0:
            _RATE_LIMITER = None
            return None
        
        # Default period is 60 seconds (per minute)
        _RATE_LIMITER = RateLimiter(limit, 60.0)
        return _RATE_LIMITER
