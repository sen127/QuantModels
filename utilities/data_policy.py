"""Shared data acquisition policy for QuantModels."""

from __future__ import annotations

import os
from typing import Optional, Sequence

try:
    from utilities.rate_limiter import limiter_from_env
except Exception:
    limiter_from_env = None
try:
    from utilities.env_loader import load_env
except Exception:
    load_env = None


_ENV_TRIED = False


def _ensure_env_loaded() -> None:
    global _ENV_TRIED
    if _ENV_TRIED:
        return
    _ENV_TRIED = True
    if load_env is None:
        return
    try:
        load_env()
    except Exception:
        return


VALID_SOURCE_ORDER = ("cache", "db", "vendor")
DEFAULT_SOURCE_ORDER = list(VALID_SOURCE_ORDER)


def _env_int(name: str, default: int) -> int:
    _ensure_env_loaded()
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return int(str(raw).strip())
    except Exception:
        return default


def _env_bool(name: str, default: bool = False) -> bool:
    _ensure_env_loaded()
    raw = os.getenv(name)
    if raw is None:
        return default
    txt = str(raw).strip().lower()
    if txt in {"1", "true", "yes", "y", "on"}:
        return True
    if txt in {"0", "false", "no", "n", "off"}:
        return False
    return default


def normalize_source_order(source_order: Optional[Sequence[str] | str]) -> list[str]:
    if source_order is None:
        return list(DEFAULT_SOURCE_ORDER)
    if isinstance(source_order, str):
        items = [x.strip().lower() for x in source_order.split(",")]
    else:
        items = [str(x).strip().lower() for x in source_order]
    out = [x for x in items if x in VALID_SOURCE_ORDER]
    if not out:
        return list(DEFAULT_SOURCE_ORDER)
    deduped: list[str] = []
    seen: set[str] = set()
    for item in out:
        if item in seen:
            continue
        seen.add(item)
        deduped.append(item)
    return deduped


def _build_provider_limiter(provider: str):
    if limiter_from_env is None:
        return None
    try:
        return limiter_from_env(provider)
    except Exception:
        return None


def _build_rate_limiter():
    if limiter_from_env is None:
        return None
    for provider in ("alphavantage",):
        lim = _build_provider_limiter(provider)
        if lim is not None:
            return lim
    return None


RATE_LIMITER = _build_rate_limiter()
ENABLE_YF_FALLBACK = _env_bool("QM_ENABLE_YF_FALLBACK", False)
YAHOO_RATE_LIMITER = _build_provider_limiter("yahoo")
