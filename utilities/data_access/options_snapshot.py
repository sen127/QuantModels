"""Append-only options snapshot persistence helpers backed by Postgres."""

from __future__ import annotations

import logging
from datetime import date, datetime
import re
from typing import Any, Optional

import pandas as pd

try:
    from psycopg2.extras import execute_values
except Exception:
    execute_values = None

from utilities.postgres import connect_postgres, postgres_available, query_postgres_df

logger = logging.getLogger(__name__)


_STATUS_ALLOWED = {
    "ok",
    "no_data",
    "invalid_symbol",
    "rate_limited",
    "timeout",
    "network_error",
    "server_error",
    "parse_error",
}

_DEFAULT_STATUS_TABLE = "av_options_snapshot_ticker_status"


_RAW_COLS = [
    "ticker",
    "asof_date",
    "asof_ts",
    "contractID",
    "expiry",
    "strike",
    "cp",
    "multiplier",
    "bid",
    "bid_size",
    "ask",
    "ask_size",
    "last",
    "mark",
    "volume",
    "open_interest",
    "iv",
    "delta",
    "gamma",
    "theta",
    "vega",
    "rho",
    "spot",
]


def _normalize_ticker(t: Any) -> str:
    return str(t or "").strip().upper()


def _normalize_cp(value: Any) -> str:
    s = str(value or "").strip().upper()
    if s in {"CALL", "C"}:
        return "C"
    if s in {"PUT", "P"}:
        return "P"
    return s[:1] if s else ""


def _cp_to_option_type(cp: Any) -> Optional[str]:
    c = _normalize_cp(cp)
    if c == "C":
        return "call"
    if c == "P":
        return "put"
    return None


def _option_type_to_cp(option_type: Any) -> str:
    return _normalize_cp(option_type)


def _safe_table_name(table: str) -> str:
    t = str(table or "").strip()
    if not t:
        raise ValueError("table name is required")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", t):
        raise ValueError(f"invalid table name: {table!r}")
    return t


def _empty_snapshot_frame() -> pd.DataFrame:
    return pd.DataFrame(columns=_RAW_COLS)


def _coerce_session_date(value: date | datetime | str | pd.Timestamp) -> Optional[date]:
    d = pd.to_datetime(value, errors="coerce")
    if pd.isna(d):
        return None
    return d.date()


def ensure_options_snapshot_status_table(table: str = _DEFAULT_STATUS_TABLE) -> None:
    """Create or align snapshot ticker status table with canonical AV status schema."""
    if not postgres_available():
        return
    table_name = _safe_table_name(table)
    with connect_postgres() as con:
        with con.cursor() as cur:
            cur.execute(
                f"""
                CREATE TABLE IF NOT EXISTS public.{table_name} (
                  ticker TEXT PRIMARY KEY,
                  status TEXT NOT NULL,
                  last_success DATE,
                  last_attempt TIMESTAMP,
                  last_error TEXT,
                  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                """
            )
            cur.execute(
                f"""
                ALTER TABLE public.{table_name}
                DROP CONSTRAINT IF EXISTS {table_name}_status_check;
                """
            )
            cur.execute(
                f"""
                ALTER TABLE public.{table_name}
                ADD CONSTRAINT {table_name}_status_check
                CHECK (status IN ('ok','no_data','invalid_symbol','rate_limited','timeout','network_error','server_error','parse_error'));
                """
            )
        con.commit()


def read_options_snapshot_status_map(
    tickers: list[str],
    *,
    table: str = _DEFAULT_STATUS_TABLE,
) -> dict[str, dict[str, Any]]:
    """Read snapshot status rows keyed by ticker."""
    if not tickers or not postgres_available():
        return {}
    table_name = _safe_table_name(table)
    names = sorted({str(t).strip().upper() for t in tickers if str(t).strip()})
    if not names:
        return {}

    placeholders = ",".join(["%s"] * len(names))
    query = f"""
        SELECT
            UPPER(ticker) AS ticker,
            LOWER(COALESCE(status, '')) AS status,
            last_success,
            last_attempt,
            last_error,
            updated_at
        FROM public.{table_name}
        WHERE UPPER(ticker) IN ({placeholders})
    """
    try:
        df = query_postgres_df(query, params=names)
    except Exception:
        return {}
    if df is None or df.empty:
        return {}

    out: dict[str, dict[str, Any]] = {}
    for r in df.itertuples(index=False):
        t = str(getattr(r, "ticker", "") or "").strip().upper()
        if not t:
            continue
        out[t] = {
            "status": str(getattr(r, "status", "") or "").strip().lower(),
            "last_success": pd.to_datetime(getattr(r, "last_success", None), errors="coerce"),
            "last_attempt": pd.to_datetime(getattr(r, "last_attempt", None), errors="coerce"),
            "last_error": str(getattr(r, "last_error", "") or ""),
            "updated_at": pd.to_datetime(getattr(r, "updated_at", None), errors="coerce"),
        }
    return out


def upsert_options_snapshot_status_rows(
    rows: list[tuple[str, str, Optional[date], Optional[str]]],
    *,
    table: str = _DEFAULT_STATUS_TABLE,
) -> int:
    """Upsert snapshot status rows in canonical status-table shape."""
    if not rows or not postgres_available() or execute_values is None:
        return 0
    table_name = _safe_table_name(table)

    payload: list[tuple[str, str, Optional[date], Optional[str]]] = []
    for ticker, status, last_success, last_error in rows:
        t = _normalize_ticker(ticker)
        if not t:
            continue
        s = str(status or "").strip().lower()
        if s not in _STATUS_ALLOWED:
            s = "server_error"
        ls = _coerce_session_date(last_success) if last_success is not None else None
        le = str(last_error)[:2000] if last_error else None
        payload.append((t, s, ls, le))
    if not payload:
        return 0

    query = f"""
        INSERT INTO public.{table_name}(ticker, status, last_success, last_attempt, last_error, updated_at)
        VALUES %s
        ON CONFLICT (ticker) DO UPDATE
        SET status = EXCLUDED.status,
            last_success = COALESCE(EXCLUDED.last_success, public.{table_name}.last_success),
            last_attempt = CURRENT_TIMESTAMP,
            last_error = EXCLUDED.last_error,
            updated_at = CURRENT_TIMESTAMP
    """
    try:
        with connect_postgres() as con:
            with con.cursor() as cur:
                execute_values(cur, query, payload, page_size=500)
            con.commit()
    except Exception as exc:
        logger.warning("upsert_options_snapshot_status_rows failed: %s", exc)
        return 0
    return int(len(payload))


def _normalize_snapshot_frame(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return _empty_snapshot_frame()

    d = df.copy()
    d["ticker"] = d.get("ticker", "").map(_normalize_ticker)
    d["asof_date"] = pd.to_datetime(d.get("asof_date", d.get("date")), errors="coerce").dt.date
    d["asof_ts"] = pd.to_datetime(d.get("asof_ts"), errors="coerce")
    try:
        d["asof_ts"] = d["asof_ts"].dt.tz_localize(None)
    except Exception:
        pass

    contract_col = "contractID" if "contractID" in d.columns else "contractId"
    d["contractID"] = d.get(contract_col, "").astype(str)
    d["expiry"] = pd.to_datetime(d.get("expiry", d.get("expiration")), errors="coerce").dt.date
    d["cp"] = d.get("cp", d.get("option_type", d.get("type", ""))).map(_normalize_cp)
    d["multiplier"] = pd.to_numeric(d.get("multiplier"), errors="coerce").fillna(100.0)

    numeric_cols = [
        "strike",
        "bid",
        "ask",
        "last",
        "mark",
        "volume",
        "open_interest",
        "openInterest",
        "iv",
        "delta",
        "gamma",
        "theta",
        "vega",
        "rho",
        "spot",
        "bid_size",
        "ask_size",
    ]
    for c in numeric_cols:
        if c in d.columns:
            d[c] = pd.to_numeric(d[c], errors="coerce")

    if "open_interest" not in d.columns:
        d["open_interest"] = pd.to_numeric(d.get("openInterest"), errors="coerce")

    d = d[d["ticker"].ne("") & d["contractID"].ne("") & d["asof_ts"].notna()]
    d = d.drop_duplicates(subset=["ticker", "contractID", "asof_ts"], keep="last")

    for c in _RAW_COLS:
        if c not in d.columns:
            d[c] = pd.NA

    return d[_RAW_COLS].reset_index(drop=True)


def _resolve_snapshot_ts(
    *,
    session_date: date,
    snapshot_hhmm: str,
) -> tuple[Optional[datetime], str, str]:
    if not postgres_available():
        return None, "", "none"

    hhmm = str(snapshot_hhmm or "auto").strip().lower()
    try:
        with connect_postgres() as con:
            with con.cursor() as cur:
                if hhmm and hhmm != "auto":
                    cur.execute(
                        """
                        SELECT snapshot_ts
                        FROM av_options_chain_snapshot
                        WHERE asof_date = %s
                          AND TO_CHAR(snapshot_ts, 'HH24MI') = %s
                        ORDER BY snapshot_ts DESC
                        LIMIT 1
                        """,
                        [session_date, hhmm.zfill(4)],
                    )
                else:
                    cur.execute(
                        """
                        SELECT snapshot_ts
                        FROM av_options_chain_snapshot
                        WHERE asof_date = %s
                        ORDER BY snapshot_ts DESC
                        LIMIT 1
                        """,
                        [session_date],
                    )
                row = cur.fetchone()
    except Exception:
        return None, "", "none"

    if not row or row[0] is None:
        return None, "", "none"

    ts_val = pd.to_datetime(row[0], errors="coerce")
    if pd.isna(ts_val):
        return None, "", "none"

    ts_use = ts_val.to_pydatetime().replace(tzinfo=None)
    return ts_use, ts_val.strftime("%H%M"), "postgres"


def _read_snapshot_rows(*, session_date: date, snapshot_ts: datetime) -> pd.DataFrame:
    if not postgres_available():
        return _empty_snapshot_frame()

    query = """
        SELECT
            UPPER(ticker) AS ticker,
            asof_date,
            snapshot_ts AS asof_ts,
            contract_id AS "contractID",
            expiration AS expiry,
            strike,
            option_type,
            100.0::double precision AS multiplier,
            bid_price AS bid,
            bid_size,
            ask_price AS ask,
            ask_size,
            last_price AS last,
            mark_price AS mark,
            volume,
            open_interest,
            implied_volatility AS iv,
            delta,
            gamma,
            theta,
            vega,
            rho,
            NULL::double precision AS spot
        FROM av_options_chain_snapshot
        WHERE asof_date = %s
          AND snapshot_ts = %s
        ORDER BY ticker, "contractID"
    """

    try:
        out = query_postgres_df(query, params=[session_date, snapshot_ts])
    except Exception:
        return _empty_snapshot_frame()

    if out is None or out.empty:
        return _empty_snapshot_frame()

    out["cp"] = out.get("option_type", "").map(_option_type_to_cp)
    out = out.drop(columns=["option_type"], errors="ignore")

    for c in _RAW_COLS:
        if c not in out.columns:
            out[c] = pd.NA

    out["asof_ts"] = pd.to_datetime(out["asof_ts"], errors="coerce")
    try:
        out["asof_ts"] = out["asof_ts"].dt.tz_localize(None)
    except Exception:
        pass
    out["asof_date"] = pd.to_datetime(out["asof_date"], errors="coerce").dt.date

    return out[_RAW_COLS].reset_index(drop=True)


def persist_options_snapshot_frame(
    df: pd.DataFrame,
    *,
    provider_used: str,
    source_ref: str = "",
    run_id: Optional[str] = None,
    expected_tickers: Optional[int] = None,
    failed_tickers: Optional[int] = None,
    snapshot_hhmm: Optional[str] = None,
) -> dict[str, Any]:
    """Persist one Step97 options snapshot into Postgres av_options_chain_snapshot."""
    _ = (provider_used, source_ref, run_id, expected_tickers, failed_tickers, snapshot_hhmm)

    raw_df = _normalize_snapshot_frame(df)
    if raw_df.empty:
        return {"raw_rows": 0, "contract_rows": 0, "gex_rows": 0, "captured_tickers": 0}

    if not postgres_available() or execute_values is None:
        return {
            "raw_rows": int(len(raw_df)),
            "contract_rows": 0,
            "gex_rows": 0,
            "captured_tickers": 0,
        }

    d = raw_df.copy()
    d["option_type"] = d["cp"].map(_cp_to_option_type)
    d["snapshot_ts"] = pd.to_datetime(d["asof_ts"], errors="coerce")
    try:
        d["snapshot_ts"] = d["snapshot_ts"].dt.tz_localize(None)
    except Exception:
        pass

    rows = []
    for r in d.itertuples(index=False):
        asof_dt = pd.to_datetime(r.asof_date, errors="coerce")
        snap_ts = pd.to_datetime(r.snapshot_ts, errors="coerce")
        if pd.isna(asof_dt) or pd.isna(snap_ts):
            continue
        rows.append(
            (
                str(r.ticker).upper(),
                asof_dt.date(),
                snap_ts.to_pydatetime().replace(tzinfo=None),
                str(r.contractID),
                pd.to_datetime(r.expiry, errors="coerce").date() if pd.notna(pd.to_datetime(r.expiry, errors="coerce")) else None,
                float(r.strike) if pd.notna(r.strike) else None,
                str(r.option_type) if r.option_type else None,
                float(r.last) if pd.notna(r.last) else None,
                float(r.mark) if pd.notna(r.mark) else None,
                float(r.bid) if pd.notna(r.bid) else None,
                int(r.bid_size) if pd.notna(r.bid_size) else None,
                float(r.ask) if pd.notna(r.ask) else None,
                int(r.ask_size) if pd.notna(r.ask_size) else None,
                int(r.volume) if pd.notna(r.volume) else None,
                int(r.open_interest) if pd.notna(r.open_interest) else None,
                float(r.iv) if pd.notna(r.iv) else None,
                float(r.delta) if pd.notna(r.delta) else None,
                float(r.gamma) if pd.notna(r.gamma) else None,
                float(r.theta) if pd.notna(r.theta) else None,
                float(r.vega) if pd.notna(r.vega) else None,
                float(r.rho) if pd.notna(r.rho) else None,
            )
        )

    if not rows:
        return {"raw_rows": int(len(raw_df)), "contract_rows": 0, "gex_rows": 0, "captured_tickers": 0}

    query = """
        INSERT INTO av_options_chain_snapshot (
            ticker, asof_date, snapshot_ts, contract_id, expiration, strike, option_type,
            last_price, mark_price, bid_price, bid_size, ask_price, ask_size,
            volume, open_interest, implied_volatility, delta, gamma, theta, vega, rho
        ) VALUES %s
        ON CONFLICT (ticker, asof_date, snapshot_ts, contract_id) DO UPDATE SET
            expiration = EXCLUDED.expiration,
            strike = EXCLUDED.strike,
            option_type = EXCLUDED.option_type,
            last_price = EXCLUDED.last_price,
            mark_price = EXCLUDED.mark_price,
            bid_price = EXCLUDED.bid_price,
            bid_size = EXCLUDED.bid_size,
            ask_price = EXCLUDED.ask_price,
            ask_size = EXCLUDED.ask_size,
            volume = EXCLUDED.volume,
            open_interest = EXCLUDED.open_interest,
            implied_volatility = EXCLUDED.implied_volatility,
            delta = EXCLUDED.delta,
            gamma = EXCLUDED.gamma,
            theta = EXCLUDED.theta,
            vega = EXCLUDED.vega,
            rho = EXCLUDED.rho
    """

    try:
        with connect_postgres() as con:
            with con.cursor() as cur:
                execute_values(cur, query, rows, page_size=500)
            con.commit()
    except Exception as exc:
        logger.warning("persist_options_snapshot_frame failed: %s", exc)
        return {"raw_rows": int(len(raw_df)), "contract_rows": 0, "gex_rows": 0, "captured_tickers": 0}

    return {
        "raw_rows": int(len(raw_df)),
        "contract_rows": int(len(rows)),
        "gex_rows": 0,
        "captured_tickers": int(raw_df["ticker"].nunique()),
    }


def is_options_snapshot_captured(
    session_date: date | datetime | str | pd.Timestamp,
    snapshot_hhmm: str,
    *,
    provider_used: str,
    min_captured_tickers: Optional[int] = None,
) -> bool:
    """Check snapshot capture status from Postgres options snapshot rows."""
    _ = provider_used
    d = _coerce_session_date(session_date)
    if d is None or not postgres_available():
        return False

    hhmm = str(snapshot_hhmm or "").zfill(4)
    try:
        with connect_postgres() as con:
            with con.cursor() as cur:
                cur.execute(
                    """
                    SELECT COUNT(DISTINCT ticker)
                    FROM av_options_chain_snapshot
                    WHERE asof_date = %s
                      AND TO_CHAR(snapshot_ts, 'HH24MI') = %s
                    """,
                    [d, hhmm],
                )
                row = cur.fetchone()
    except Exception:
        return False

    captured = int((row[0] if row else 0) or 0)
    if min_captured_tickers is not None and captured < int(min_captured_tickers):
        return False
    return captured > 0


def get_options_snapshot_frame(
    session_date: date | datetime | str | pd.Timestamp,
    snapshot_hhmm: str = "auto",
    *,
    provider_used: Optional[str] = "ALPHAVANTAGE",
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Read one options snapshot frame from Postgres for Step98-style consumers."""
    _ = provider_used
    d = _coerce_session_date(session_date)
    if d is None:
        return _empty_snapshot_frame(), {"source": "none"}

    snapshot_ts, hhmm, source = _resolve_snapshot_ts(session_date=d, snapshot_hhmm=snapshot_hhmm)
    if snapshot_ts is None:
        return _empty_snapshot_frame(), {
            "source": source,
            "session_date": d.isoformat(),
            "snapshot_hhmm": "",
            "snapshot_ts": None,
        }

    df = _read_snapshot_rows(session_date=d, snapshot_ts=snapshot_ts)
    meta = {
        "source": source,
        "session_date": d.isoformat(),
        "snapshot_hhmm": str(hhmm).zfill(4),
        "snapshot_ts": snapshot_ts,
    }
    return df, meta


def get_previous_options_snapshot_frame(
    session_date: date | datetime | str | pd.Timestamp,
    before_snapshot_ts: date | datetime | str | pd.Timestamp,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Read the previous intraday snapshot (same session_date, older snapshot_ts)."""
    d = _coerce_session_date(session_date)
    before = pd.to_datetime(before_snapshot_ts, errors="coerce")
    if d is None or pd.isna(before) or not postgres_available():
        return _empty_snapshot_frame(), {"source": "none"}

    before_ts = before.to_pydatetime().replace(tzinfo=None)

    try:
        with connect_postgres() as con:
            with con.cursor() as cur:
                cur.execute(
                    """
                    SELECT snapshot_ts
                    FROM av_options_chain_snapshot
                    WHERE asof_date = %s
                      AND snapshot_ts < %s
                    ORDER BY snapshot_ts DESC
                    LIMIT 1
                    """,
                    [d, before_ts],
                )
                row = cur.fetchone()
    except Exception:
        return _empty_snapshot_frame(), {"source": "none"}

    ts_val = pd.to_datetime(row[0], errors="coerce") if row else pd.NaT
    if pd.isna(ts_val):
        return _empty_snapshot_frame(), {
            "source": "postgres",
            "session_date": d.isoformat(),
            "snapshot_hhmm": "",
            "snapshot_ts": None,
        }

    ts_use = ts_val.to_pydatetime().replace(tzinfo=None)
    df = _read_snapshot_rows(session_date=d, snapshot_ts=ts_use)
    return df, {
        "source": "postgres",
        "session_date": d.isoformat(),
        "snapshot_hhmm": ts_val.strftime("%H%M"),
        "snapshot_ts": ts_use,
    }
