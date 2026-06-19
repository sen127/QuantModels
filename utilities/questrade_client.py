from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional

import requests

from utilities.env_loader import load_env
from utilities.questrade_auth import QuestradeSession, refresh_questrade_session
from utilities.questrade_state import load_questrade_state, persist_questrade_state

try:
    from utilities.rate_limiter import limiter_from_env
except Exception:  # pragma: no cover
    limiter_from_env = None


def _rpm_default() -> int:
    raw = (
        os.getenv("RATE_LIMIT_QUESTRADE_RPM")
        or os.getenv("QUESTRADE_RPM")
        or os.getenv("QT_RPM")
        or "500"
    )
    try:
        return max(1, int(str(raw).strip()))
    except Exception:
        return 500


def _qt_rate_limit() -> None:
    if limiter_from_env is None:
        return
    limiter = limiter_from_env("questrade", rpm=_rpm_default())
    if limiter is not None:
        limiter.acquire()


def _parse_expiry(raw: str) -> Optional[datetime]:
    txt = str(raw or "").strip()
    if not txt:
        return None
    try:
        dt = datetime.fromisoformat(txt.replace("Z", "+00:00"))
    except Exception:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _persist_session(session: QuestradeSession) -> None:
    expires_at = session.expires_at_utc.replace(microsecond=0).isoformat()
    persist_questrade_state(
        {
            "QT_REFRESH_TOKEN": session.refresh_token,
            "QT_API_SERVER": session.api_server.rstrip("/"),
            "QT_ACCESS_TOKEN": session.access_token,
            "QT_ACCESS_TOKEN_EXPIRES_AT_UTC": expires_at,
        }
    )


def _env_session_valid(min_ttl_seconds: int = 120) -> bool:
    exp = _parse_expiry(os.getenv("QT_ACCESS_TOKEN_EXPIRES_AT_UTC", ""))
    if exp is None:
        return False
    token = str(os.getenv("QT_ACCESS_TOKEN", "") or "").strip()
    server = str(os.getenv("QT_API_SERVER", "") or "").strip()
    if not token or not server:
        return False
    return exp > (datetime.now(timezone.utc) + timedelta(seconds=max(0, min_ttl_seconds)))


def ensure_questrade_session(force_refresh: bool = False) -> dict[str, str]:
    load_env()
    load_questrade_state()
    if force_refresh or not _env_session_valid():
        session = refresh_questrade_session(persist_rotated_token=True)
        _persist_session(session)
    return {
        "api_server": str(os.getenv("QT_API_SERVER", "")).rstrip("/"),
        "access_token": str(os.getenv("QT_ACCESS_TOKEN", "")).strip(),
        "expires_at_utc": str(os.getenv("QT_ACCESS_TOKEN_EXPIRES_AT_UTC", "")).strip(),
    }


def qt_get_json(
    path: str,
    *,
    params: Optional[dict[str, Any]] = None,
    timeout: int = 30,
    max_attempts: int = 3,
    refresh_on_auth_failure: bool = True,
) -> dict[str, Any]:
    last_err: Optional[Exception] = None
    force_refresh = False
    for attempt in range(1, max(1, int(max_attempts)) + 1):
        sess = ensure_questrade_session(force_refresh=force_refresh)
        force_refresh = False
        api_server = sess["api_server"].rstrip("/")
        token = sess["access_token"]
        url = f"{api_server}/{path.lstrip('/')}"
        try:
            _qt_rate_limit()
            r = requests.get(
                url,
                headers={"Authorization": f"Bearer {token}"},
                params=params,
                timeout=timeout,
            )
            if r.status_code in {401, 403} and refresh_on_auth_failure and attempt < max_attempts:
                force_refresh = True
                continue
            if r.status_code in {429, 500, 502, 503, 504} and attempt < max_attempts:
                time.sleep(min(8.0, 1.5 * attempt))
                continue
            r.raise_for_status()
            payload = r.json()
            if not isinstance(payload, dict):
                raise RuntimeError(f"Unexpected Questrade payload type for {path}: {type(payload).__name__}")
            return payload
        except Exception as exc:
            last_err = exc
            if attempt < max_attempts:
                time.sleep(min(8.0, 1.0 * attempt))
                continue
    raise RuntimeError(str(last_err) if last_err else f"Questrade GET failed: {path}")


def qt_get_symbols_by_names(
    names: Iterable[str],
    *,
    timeout: int = 30,
) -> list[dict[str, Any]]:
    uniq: list[str] = []
    seen: set[str] = set()
    for name in names:
        tok = str(name or "").strip().upper()
        if not tok or tok in seen:
            continue
        seen.add(tok)
        uniq.append(tok)
    if not uniq:
        return []
    payload = qt_get_json("v1/symbols", params={"names": ",".join(uniq)}, timeout=timeout)
    got = payload.get("symbols", [])
    if not isinstance(got, list):
        return []
    out: list[dict[str, Any]] = []
    for rec in got:
        if isinstance(rec, dict):
            out.append(rec)
    return out


def qt_get_candles(
    symbol_id: int,
    *,
    start_time: str,
    end_time: str,
    interval: str = "OneDay",
    timeout: int = 30,
) -> list[dict[str, Any]]:
    payload = qt_get_json(
        f"v1/markets/candles/{int(symbol_id)}",
        params={
            "startTime": start_time,
            "endTime": end_time,
            "interval": interval,
        },
        timeout=timeout,
    )
    got = payload.get("candles", [])
    if not isinstance(got, list):
        return []
    out: list[dict[str, Any]] = []
    for rec in got:
        if isinstance(rec, dict):
            out.append(rec)
    return out
