"""Ticker resolver.
- Map CIK -> ticker using Postgres security_master
- Cache to LeapFrog/data/cache/cik_ticker.parquet
"""

from __future__ import annotations

import logging
from typing import Iterable, Optional
import pandas as pd

from utilities.postgres import query_postgres_df_readonly, postgres_available

logger = logging.getLogger(__name__)

CACHE_PATH = "LeapFrog/data/cache/cik_ticker.parquet"

def _normalize_cik(cik: str) -> Optional[str]:
    if cik is None:
        return None
    s = str(cik).strip()
    if not s:
        return None
    s = s.lstrip("0")
    if not s.isdigit():
        return None
    return s.zfill(10)


def resolve_ticker_from_cik(cik: str) -> Optional[str]:
    if not cik:
        return None
    cik_norm = _normalize_cik(cik)
    if cik_norm is None:
        return None

    if not postgres_available():
        logger.warning("Postgres not available for Ticker resolution")
        return None

    try:
        query = """
            SELECT UPPER(tic) as ticker
            FROM security_master
            WHERE cik IS NOT NULL
              AND LPAD(REGEXP_REPLACE(cik, '^0+', ''), 10, '0') = %s
            ORDER BY instrument_id DESC
            LIMIT 1
        """
        df = query_postgres_df_readonly(query, [cik_norm])
        if not df.empty:
            return str(df.iloc[0]['ticker']).strip().upper()
    except Exception as e:
        logger.error(f"Postgres CIK resolution error: {e}")
    
    return None


def resolve_cik_from_ticker(ticker: str) -> Optional[str]:
    if not ticker:
        return None
    t_norm = str(ticker).strip().upper()

    if not postgres_available():
        logger.warning("Postgres not available for CIK resolution")
        return None

    try:
        query = """
            SELECT cik
            FROM security_master
            WHERE tic IS NOT NULL
              AND UPPER(tic) = %s
            ORDER BY instrument_id DESC
            LIMIT 1
        """
        df = query_postgres_df_readonly(query, [t_norm])
        if not df.empty:
            return _normalize_cik(str(df.iloc[0]['cik']))
    except Exception as e:
        logger.error(f"Postgres Ticker resolution error: {e}")
    
    return None


def resolve_cik_map_from_tickers(tickers: Iterable[str]) -> dict[str, str]:
    """Batch resolve ticker -> normalized CIK using Postgres."""
    vals = sorted({str(t).strip().upper() for t in (tickers or []) if str(t).strip()})
    if not vals:
        return {}

    if not postgres_available():
        logger.warning("Postgres not available for batch CIK resolution")
        return {}

    out: dict[str, str] = {}
    try:
        # Batch query using ANY(%s) for efficiency
        query = """
            WITH ranked AS (
                SELECT
                    UPPER(tic) AS ticker_norm,
                    cik,
                    ROW_NUMBER() OVER (
                        PARTITION BY UPPER(tic)
                        ORDER BY instrument_id DESC
                    ) AS rn
                FROM security_master
                WHERE tic IS NOT NULL
                  AND cik IS NOT NULL
                  AND UPPER(tic) = ANY(%s)
            )
            SELECT ticker_norm, cik
            FROM ranked
            WHERE rn = 1
        """
        df = query_postgres_df_readonly(query, [vals])
        for _, row in df.iterrows():
            ticker_norm = row['ticker_norm']
            cik = _normalize_cik(str(row['cik']))
            if ticker_norm and cik:
                out[str(ticker_norm).upper()] = cik
    except Exception as e:
        logger.error(f"Postgres batch resolution error: {e}")

    return out
