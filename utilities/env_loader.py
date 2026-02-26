from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

_LOADED_PATH: Optional[Path] = None


def _resolve_repo_root(start: Optional[Path] = None) -> Path:
    """
    Resolve repo root by walking upward until a marker is found.
    Markers: .env, .git, pyproject.toml, requirements.txt
    """
    p = (start or Path(__file__)).resolve()
    if p.is_file():
        p = p.parent

    markers = {".env", ".git", "pyproject.toml", "requirements.txt"}
    for parent in [p, *p.parents]:
        for m in markers:
            if (parent / m).exists():
                return parent

    # Fallback: assume utilities/ is one level below repo root
    return Path(__file__).resolve().parents[1]


def load_env(env_path: Optional[Path] = None, force: bool = False) -> Path:
    """
    Load a .env file into os.environ (idempotent).
    Returns the directory containing the env file that was loaded (or intended to be loaded).
    """
    global _LOADED_PATH

    root = _resolve_repo_root()
    resolved_env_path = (env_path or (root / ".env")).resolve()
    env_root = resolved_env_path.parent

    # Strict behavior: once an env file is loaded, do not silently switch
    if _LOADED_PATH is not None and not force:
        if _LOADED_PATH != resolved_env_path:
            raise RuntimeError(
                f"env_loader already loaded {_LOADED_PATH}. "
                f"Refusing to load a different env file {resolved_env_path} without force=True."
            )
        return env_root

    if not resolved_env_path.is_file():
        # Do not mark as loaded; the file may appear later (e.g., during setup/tests)
        return env_root

    try:
        lines = resolved_env_path.read_text(encoding="utf-8").splitlines()
    except Exception:
        # Do not mark as loaded on read errors
        return env_root

    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue

        key, val = line.split("=", 1)
        key = key.strip()
        if not key or key in os.environ:
            continue

        val = val.strip().strip("'").strip('"')
        os.environ[key] = val

    _LOADED_PATH = resolved_env_path
    return env_root


def require_env(var_name: str) -> str:
    """
    Fetch a required env var or raise a clear error.
    """
    val = os.getenv(var_name, "").strip()
    if not val:
        raise RuntimeError(
            f"Missing required env var: {var_name}. "
            f"Check .env at repo root."
        )
    return val


def set_env(var_name: str, value: str, env_path: Optional[Path] = None) -> Path:
    """
    Upsert an env var into the repo root .env file and os.environ.
    Returns the path to the .env file used.
    """
    root = _resolve_repo_root()
    resolved_env_path = (env_path or (root / ".env")).resolve()

    # Ensure env value is reflected in-process immediately.
    os.environ[var_name] = str(value).strip()

    # Read existing .env if present.
    lines = []
    if resolved_env_path.exists():
        try:
            lines = resolved_env_path.read_text(encoding="utf-8").splitlines()
        except Exception:
            lines = []

    key = var_name.strip()
    val = str(value).strip()
    updated = False
    out_lines = []
    for raw in lines:
        line = raw.rstrip("\n")
        if line.strip().startswith(f"{key}="):
            out_lines.append(f"{key}={val}")
            updated = True
        else:
            out_lines.append(line)

    if not updated:
        out_lines.append(f"{key}={val}")

    resolved_env_path.parent.mkdir(parents=True, exist_ok=True)
    resolved_env_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    return resolved_env_path
