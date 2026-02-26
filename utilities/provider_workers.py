"""Shared provider worker normalization for RPM-limited APIs."""

from __future__ import annotations

import os
from typing import Optional, Tuple

try:
    from utilities.rate_limiter import limiter_from_env
except Exception:
    limiter_from_env = None


_PROVIDER_ALIASES = {
    "alpha_vantage": "alphavantage",
    "alpha-vantage": "alphavantage",
    "alphavantage": "alphavantage",
    "tiingo": "tiingo",
}


def _norm_provider(provider: str) -> str:
    p = str(provider or "").strip().lower()
    return _PROVIDER_ALIASES.get(p, p)


def _env_tag(provider: str) -> str:
    p = _norm_provider(provider)
    if p == "alphavantage":
        return "ALPHAVANTAGE"
    if p == "tiingo":
        return "TIINGO"
    return p.upper()


def _env_int(name: str, default: int = 0) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return int(str(raw).strip())
    except Exception:
        return default


def default_workers_for_provider(provider: str, fallback: int = 1) -> int:
    """Resolve worker default from provider-specific env with sensible fallback."""
    tag = _env_tag(provider)
    workers = _env_int(f"QM_{tag}_WORKERS", 0)
    if workers <= 0:
        workers = _env_int(f"{tag}_WORKERS", 0)
    if workers <= 0:
        workers = _env_int("QM_WORKERS", int(fallback))
    return max(1, int(workers))


def _rpm_limiter_enabled(provider: str) -> bool:
    if limiter_from_env is None:
        return False
    try:
        return limiter_from_env(_norm_provider(provider)) is not None
    except Exception:
        return False


def normalize_provider_workers(
    provider: str,
    workers: int,
    option_name: str = "--workers",
    require_rpm_for_parallel: bool = True,
) -> Tuple[int, Optional[str]]:
    """Return effective workers + optional note for user-facing logs.

    For RPM-limited providers (alphavantage, tiingo), parallel workers are only
    allowed when a shared RPM limiter is configured.
    """
    p = _norm_provider(provider)
    try:
        n = int(workers)
    except Exception:
        n = 1
    n = max(1, n)

    if p not in {"alphavantage", "tiingo"} or n <= 1:
        return n, None

    if require_rpm_for_parallel and not _rpm_limiter_enabled(p):
        tag = _env_tag(p)
        msg = (
            f"[{p}] NOTE: forcing {option_name}=1 (was {n}) because no RPM limiter is configured. "
            f"Set RATE_LIMIT_{tag}_RPM or {tag}_RPM to enable safe parallel workers."
        )
        return 1, msg

    return n, None
