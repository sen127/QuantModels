"""Shared Postgres connection helpers for QuantModels live data access."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional, Sequence

try:
    import psycopg2
except Exception:  # pragma: no cover - import checked at runtime
    psycopg2 = None

import pandas as pd

try:
    from utilities.env_loader import load_env
except Exception:  # pragma: no cover - optional helper
    load_env = None


_ENV_TRIED = False

@dataclass(frozen=True)
class PostgresConfig:
    host: str
    port: int
    database: str
    user: str
    password: str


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
        # Best-effort only; callers still get clear missing-var errors below.
        return


def get_postgres_config(required: bool = True) -> Optional[PostgresConfig]:
    _ensure_env_loaded()
    host = str(os.getenv("PGHOST", "")).strip()
    port_raw = str(os.getenv("PGPORT", "5432")).strip()
    database = str(os.getenv("PGDATABASE", "")).strip()
    user = str(os.getenv("PGUSER", "")).strip()
    password = str(os.getenv("PGPASSWORD", "")).strip()

    missing = [k for k, v in (("PGHOST", host), ("PGDATABASE", database), ("PGUSER", user)) if not v]
    if missing:
        if required:
            raise RuntimeError(f"Missing required Postgres env vars: {', '.join(missing)}")
        return None

    try:
        port = int(port_raw)
    except Exception as exc:
        raise RuntimeError(f"Invalid PGPORT value: {port_raw!r}") from exc

    return PostgresConfig(
        host=host,
        port=port,
        database=database,
        user=user,
        password=password,
    )


def postgres_available() -> bool:
    if psycopg2 is None:
        return False
    return get_postgres_config(required=False) is not None


def connect_postgres(*, autocommit: bool = False):
    if psycopg2 is None:
        raise RuntimeError("psycopg2 is required for Postgres access but is not installed")
    cfg = get_postgres_config(required=True)
    con = psycopg2.connect(
        host=cfg.host,
        port=cfg.port,
        dbname=cfg.database,
        user=cfg.user,
        password=cfg.password,
    )
    con.autocommit = bool(autocommit)
    return con


def query_postgres_df(query: str, params: Optional[Sequence[object]] = None) -> pd.DataFrame:
    """Run a read query and return a DataFrame without relying on pandas DBAPI adapters."""
    with connect_postgres() as con:
        with con.cursor() as cur:
            cur.execute(query, list(params or []))
            rows = cur.fetchall()
            cols = [d[0] for d in (cur.description or [])]
    if not cols:
        return pd.DataFrame()
    return pd.DataFrame(rows, columns=cols)


def query_postgres_df_readonly(query: str, params: Optional[Sequence[object]] = None) -> pd.DataFrame:
    """Run a query with an explicitly read-only transaction."""
    with connect_postgres() as con:
        try:
            con.set_session(readonly=True, autocommit=False)
        except Exception:
            pass
        with con.cursor() as cur:
            try:
                cur.execute("SET TRANSACTION READ ONLY")
            except Exception:
                pass
            cur.execute(query, list(params or []))
            rows = cur.fetchall()
            cols = [d[0] for d in (cur.description or [])]
    if not cols:
        return pd.DataFrame()
    return pd.DataFrame(rows, columns=cols)
