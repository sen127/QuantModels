from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

import requests

from utilities.env_loader import load_env, require_env
from utilities.questrade_state import load_questrade_state, persist_questrade_state

try:
    from utilities.rate_limiter import limiter_from_env
except Exception:
    limiter_from_env = None


LOGIN_URL = "https://login.questrade.com/oauth2/token"


def _qt_rate_limit() -> None:
    if limiter_from_env is None:
        return
    limiter = limiter_from_env("questrade")
    if limiter is not None:
        limiter.acquire()


@dataclass
class QuestradeSession:
    api_server: str
    access_token: str
    refresh_token: str
    expires_in: int

    @property
    def expires_at_utc(self) -> datetime:
        return datetime.now(timezone.utc) + timedelta(seconds=max(0, int(self.expires_in or 0)))


def load_refresh_token() -> str:
    load_env()
    load_questrade_state()
    return require_env("QT_REFRESH_TOKEN")


def save_refresh_token(token: str) -> None:
    persist_questrade_state({"QT_REFRESH_TOKEN": token.strip()})


def redeem_refresh_token(refresh_token: str, retries: int = 3, timeout: int = 30) -> QuestradeSession:
    last_err: Optional[Exception] = None
    rt = str(refresh_token or "").strip().strip('"').strip("'")
    if not rt:
        raise RuntimeError("QT_REFRESH_TOKEN missing or empty")

    for attempt in range(1, max(1, retries) + 1):
        try:
            _qt_rate_limit()
            r = requests.get(
                LOGIN_URL,
                params={"grant_type": "refresh_token", "refresh_token": rt},
                timeout=timeout,
            )
            if r.status_code != 200:
                body = (r.text or "").strip()[:300]
                hint = ""
                if r.status_code == 400:
                    hint = (
                        "\nHINT: Questrade refresh tokens rotate on every exchange. "
                        "If you redeemed the token elsewhere (another script, curl, portal flow, or prior test), "
                        "the old value is invalid now. Update QT_REFRESH_TOKEN in the repo-root .env and retry."
                    )
                raise RuntimeError(f"Questrade token exchange failed: {r.status_code} {body}{hint}")
            j = r.json()
            return QuestradeSession(
                api_server=str(j["api_server"]).rstrip("/") + "/",
                access_token=str(j["access_token"]),
                refresh_token=str(j["refresh_token"]),
                expires_in=int(j.get("expires_in", 0)),
            )
        except Exception as exc:
            last_err = exc
            if attempt >= max(1, retries):
                break
    raise RuntimeError(str(last_err) if last_err else "Questrade token exchange failed")


def refresh_questrade_session(persist_rotated_token: bool = True) -> QuestradeSession:
    refresh_token = load_refresh_token()
    session = redeem_refresh_token(refresh_token)
    if persist_rotated_token:
        save_refresh_token(session.refresh_token)
    return session
