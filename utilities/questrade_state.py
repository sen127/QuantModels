from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping


_ROOT = Path(__file__).resolve().parents[1]
QT_STATE_PATH = _ROOT / "market_data" / "state" / ".env.questrade"
QT_KEYS = (
    "QT_REFRESH_TOKEN",
    "QT_API_SERVER",
    "QT_ACCESS_TOKEN",
    "QT_ACCESS_TOKEN_EXPIRES_AT_UTC",
)


def _read_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except Exception:
        return out
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        out[key] = val.strip().strip("'").strip('"')
    return out


def load_questrade_state(*, override_env: bool = True) -> dict[str, str]:
    data = _read_env_file(QT_STATE_PATH)
    if override_env:
        for key, value in data.items():
            if key in QT_KEYS and str(value).strip():
                os.environ[key] = str(value).strip()
    else:
        for key, value in data.items():
            if key in QT_KEYS and str(value).strip() and not str(os.getenv(key, "")).strip():
                os.environ[key] = str(value).strip()
    return data


def persist_questrade_state(values: Mapping[str, object]) -> Path:
    current = _read_env_file(QT_STATE_PATH)
    for key in QT_KEYS:
        if key in values:
            val = str(values[key] or "").strip()
            if val:
                current[key] = val
                os.environ[key] = val
    QT_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"{key}={current[key]}" for key in QT_KEYS if str(current.get(key, "")).strip()]
    QT_STATE_PATH.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return QT_STATE_PATH

