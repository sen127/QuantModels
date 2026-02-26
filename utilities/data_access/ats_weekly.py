"""DB-first ATS weekly accessor with optional file bootstrap fallback."""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Iterable, Optional, Sequence

import duckdb
import pandas as pd

from utilities.config import SERVING_DB_PATH
from utilities.db_guard import verify_serving_db


FILENAME_RE = re.compile(r"^ATS_(T1|T2)_(\d{4}-\d{2}-\d{2})\.(csv|parquet)$", re.IGNORECASE)
_REQUIRED = [
    "tierDescription",
    "issueSymbolIdentifier",
    "issueName",
    "marketParticipantName",
    "MPID",
    "totalWeeklyShareQuantity",
    "totalWeeklyTradeCount",
    "lastUpdateDate",
]
_OUT_COLS = _REQUIRED + ["week", "tier_file"]


def _connect_db(*, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    verify_serving_db(SERVING_DB_PATH)
    return duckdb.connect(SERVING_DB_PATH, read_only=read_only)


def _table_exists(con: duckdb.DuckDBPyConnection, table_name: str) -> bool:
    row = con.execute(
        """
        SELECT 1
        FROM information_schema.tables
        WHERE table_name = ?
        LIMIT 1
        """,
        [table_name],
    ).fetchone()
    return row is not None


def _ensure_schema(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS md_ats_weekly (
            instrument_id BIGINT NOT NULL,
            session_week DATE NOT NULL,
            tier VARCHAR NOT NULL,
            mpid VARCHAR NOT NULL,
            issue_name VARCHAR,
            weekly_shares DOUBLE,
            weekly_trades DOUBLE,
            last_update_date DATE,
            knowledge_ts TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            source_ref VARCHAR,
            PRIMARY KEY (instrument_id, session_week, tier, mpid)
        )
        """
    )


def _hash_instrument_id(ticker: str, exchange: str = "US", valid_from: str = "2016-01-01") -> int:
    key = f"{str(ticker).strip().upper()}|{exchange}|{valid_from}"
    return int(hashlib.sha256(key.encode("utf-8")).hexdigest()[:15], 16)


def _lookup_instrument_ids(con: duckdb.DuckDBPyConnection, tickers: Sequence[str]) -> dict[str, int]:
    if not tickers:
        return {}
    ph = ",".join(["?"] * len(tickers))
    q = f"""
        WITH ranked AS (
            SELECT
                UPPER(ticker) AS ticker_u,
                instrument_id,
                ROW_NUMBER() OVER (
                    PARTITION BY UPPER(ticker)
                    ORDER BY valid_to DESC NULLS LAST, valid_from DESC NULLS LAST, instrument_id DESC
                ) AS rn
            FROM dim_instrument
            WHERE UPPER(ticker) IN ({ph})
        )
        SELECT ticker_u, instrument_id
        FROM ranked
        WHERE rn = 1
    """
    rows = con.execute(q, list(tickers)).fetchall()
    return {str(t).upper(): int(iid) for t, iid in rows}


def _ensure_dim_instrument_rows(
    con: duckdb.DuckDBPyConnection, tickers: Sequence[str], instrument_map: dict[str, int]
) -> dict[str, int]:
    missing = [t for t in tickers if t not in instrument_map]
    if not missing:
        return instrument_map
    rows = []
    for t in missing:
        rows.append(
            {
                "instrument_id": _hash_instrument_id(t),
                "ticker": t,
                "exchange": "US",
                "asset_class": "EQUITY",
                "is_active": True,
                "valid_from": pd.Timestamp("2016-01-01").date(),
                "valid_to": pd.Timestamp("9999-12-31").date(),
            }
        )
    if rows:
        stage = pd.DataFrame(rows)
        con.register("_stage_dim_instrument_ats", stage)
        con.execute(
            """
            INSERT INTO dim_instrument
                (instrument_id, ticker, exchange, asset_class, is_active, valid_from, valid_to)
            SELECT
                instrument_id, ticker, exchange, asset_class, is_active, valid_from, valid_to
            FROM _stage_dim_instrument_ats
            ON CONFLICT (instrument_id) DO NOTHING
            """
        )
    out = dict(instrument_map)
    out.update(_lookup_instrument_ids(con, missing))
    return out


def _infer_week_and_tier(path: Path) -> tuple[str, str]:
    m = FILENAME_RE.match(path.name)
    if not m:
        raise ValueError(
            f"Unexpected filename '{path.name}'. Expected ATS_T1_YYYY-MM-DD.parquet or ATS_T2_YYYY-MM-DD.parquet"
        )
    return m.group(2), m.group(1).upper()


def _load_from_files(
    ats_dir: Path,
    *,
    tier_mode: str = "ALL",
    input_weeks: int = 0,
    verbose: bool = False,
) -> pd.DataFrame:
    files = sorted([p for p in ats_dir.glob("ATS_*.*") if p.is_file()])
    if not files:
        return pd.DataFrame(columns=_OUT_COLS)

    meta: list[tuple[Path, pd.Timestamp, str]] = []
    for p in files:
        try:
            week, tier = _infer_week_and_tier(p)
            meta.append((p, pd.to_datetime(week), tier))
        except Exception:
            continue
    if not meta:
        return pd.DataFrame(columns=_OUT_COLS)

    tmode = str(tier_mode).upper()
    if tmode in {"T1", "T2"}:
        meta = [x for x in meta if x[2] == tmode]
    if int(input_weeks) > 0:
        weeks = sorted({w for _, w, _ in meta})
        keep = set(weeks[-int(input_weeks):])
        meta = [x for x in meta if x[1] in keep]

    frames: list[pd.DataFrame] = []
    for path, week_ts, tier in sorted(meta, key=lambda x: (x[1], x[2], x[0].name)):
        if path.stat().st_size == 0:
            continue
        if verbose:
            print(f"[ats_accessor] file load: {path.name}")
        if path.suffix.lower() in {".parquet", ".pq"}:
            df = pd.read_parquet(path)
        else:
            try:
                df = pd.read_csv(path, sep="|", low_memory=False)
            except pd.errors.ParserError:
                df = pd.read_csv(path, low_memory=False)
        missing = [c for c in _REQUIRED if c not in df.columns]
        if missing:
            continue
        d = df[_REQUIRED].copy()
        d["week"] = pd.to_datetime(week_ts)
        d["tier_file"] = tier
        d["issueSymbolIdentifier"] = d["issueSymbolIdentifier"].astype(str).str.upper().str.strip()
        d["MPID"] = d["MPID"].astype(str).str.upper().str.strip()
        d["marketParticipantName"] = d["marketParticipantName"].astype(str).str.strip()
        d["totalWeeklyShareQuantity"] = pd.to_numeric(d["totalWeeklyShareQuantity"], errors="coerce").fillna(0.0)
        d["totalWeeklyTradeCount"] = pd.to_numeric(d["totalWeeklyTradeCount"], errors="coerce").fillna(0.0)
        frames.append(d)

    if not frames:
        return pd.DataFrame(columns=_OUT_COLS)
    out = pd.concat(frames, ignore_index=True)
    out = out[out["issueSymbolIdentifier"].str.len() > 0].copy()
    for c in _OUT_COLS:
        if c not in out.columns:
            out[c] = pd.NA
    return out[_OUT_COLS]


def _upsert_to_db(con: duckdb.DuckDBPyConnection, df: pd.DataFrame, *, source_ref: str = "ats_file_bootstrap") -> int:
    if df is None or df.empty:
        return 0
    _ensure_schema(con)

    work = df.copy()
    work["ticker"] = work["issueSymbolIdentifier"].astype(str).str.upper().str.strip()
    work = work[work["ticker"] != ""].copy()
    if work.empty:
        return 0

    tickers = sorted(work["ticker"].dropna().astype(str).str.upper().unique().tolist())
    inst = _lookup_instrument_ids(con, tickers)
    inst = _ensure_dim_instrument_rows(con, tickers, inst)
    work["instrument_id"] = work["ticker"].map(inst)
    work = work[work["instrument_id"].notna()].copy()
    if work.empty:
        return 0

    work["session_week"] = pd.to_datetime(work["week"], errors="coerce").dt.date
    work["tier"] = work["tier_file"].astype(str).str.upper().str.strip()
    work["mpid"] = work["MPID"].astype(str).str.upper().str.strip()
    work["issue_name"] = work["issueName"].astype(str)
    work["weekly_shares"] = pd.to_numeric(work["totalWeeklyShareQuantity"], errors="coerce").fillna(0.0)
    work["weekly_trades"] = pd.to_numeric(work["totalWeeklyTradeCount"], errors="coerce").fillna(0.0)
    work["last_update_date"] = pd.to_datetime(work["lastUpdateDate"], errors="coerce").dt.date
    work["source_ref"] = source_ref

    stage = (
        work[
            [
                "instrument_id",
                "session_week",
                "tier",
                "mpid",
                "issue_name",
                "weekly_shares",
                "weekly_trades",
                "last_update_date",
                "source_ref",
            ]
        ]
        .dropna(subset=["instrument_id", "session_week", "tier", "mpid"])
        .copy()
    )
    if stage.empty:
        return 0

    stage = (
        stage.groupby(["instrument_id", "session_week", "tier", "mpid"], as_index=False)
        .agg(
            issue_name=("issue_name", "last"),
            weekly_shares=("weekly_shares", "sum"),
            weekly_trades=("weekly_trades", "sum"),
            last_update_date=("last_update_date", "max"),
            source_ref=("source_ref", "last"),
        )
        .copy()
    )
    con.register("_stage_md_ats_weekly", stage)
    con.execute(
        """
        INSERT INTO md_ats_weekly
            (instrument_id, session_week, tier, mpid, issue_name, weekly_shares, weekly_trades, last_update_date, source_ref)
        SELECT
            instrument_id, session_week, tier, mpid, issue_name, weekly_shares, weekly_trades, last_update_date, source_ref
        FROM _stage_md_ats_weekly
        ON CONFLICT (instrument_id, session_week, tier, mpid) DO UPDATE SET
            issue_name = EXCLUDED.issue_name,
            weekly_shares = EXCLUDED.weekly_shares,
            weekly_trades = EXCLUDED.weekly_trades,
            last_update_date = EXCLUDED.last_update_date,
            source_ref = EXCLUDED.source_ref
        """
    )
    return int(len(stage))


def _load_from_db(
    con: duckdb.DuckDBPyConnection,
    *,
    tickers: Optional[Sequence[str]] = None,
    start_date: object = None,
    end_date: object = None,
    tier_mode: str = "ALL",
    input_weeks: int = 0,
) -> pd.DataFrame:
    if not _table_exists(con, "md_ats_weekly"):
        return pd.DataFrame(columns=_OUT_COLS)

    clauses = ["1=1"]
    params: list[object] = []
    if start_date is not None:
        s = pd.to_datetime(start_date, errors="coerce")
        if not pd.isna(s):
            clauses.append("m.session_week >= ?")
            params.append(s.date())
    if end_date is not None:
        e = pd.to_datetime(end_date, errors="coerce")
        if not pd.isna(e):
            clauses.append("m.session_week <= ?")
            params.append(e.date())
    tmode = str(tier_mode).upper()
    if tmode in {"T1", "T2"}:
        clauses.append("UPPER(m.tier) = ?")
        params.append(tmode)
    req = [str(t).strip().upper() for t in (tickers or []) if str(t).strip()]
    if req:
        ph = ",".join(["?"] * len(req))
        clauses.append(f"UPPER(di.ticker) IN ({ph})")
        params.extend(req)

    q = f"""
        SELECT
            CAST(m.session_week AS TIMESTAMP) AS week,
            UPPER(m.tier) AS tier_file,
            UPPER(di.ticker) AS issueSymbolIdentifier,
            COALESCE(m.issue_name, '') AS issueName,
            UPPER(COALESCE(m.mpid, '')) AS MPID,
            COALESCE(m.weekly_shares, 0.0) AS totalWeeklyShareQuantity,
            COALESCE(m.weekly_trades, 0.0) AS totalWeeklyTradeCount,
            CAST(m.last_update_date AS DATE) AS lastUpdateDate
        FROM md_ats_weekly m
        JOIN dim_instrument di
          ON di.instrument_id = m.instrument_id
        WHERE {' AND '.join(clauses)}
        ORDER BY week, tier_file, issueSymbolIdentifier, MPID
    """
    out = con.execute(q, params).fetchdf()
    if out is None or out.empty:
        return pd.DataFrame(columns=_OUT_COLS)
    for c in _OUT_COLS:
        if c not in out.columns:
            out[c] = pd.NA
    out = out[_OUT_COLS].copy()
    out["week"] = pd.to_datetime(out["week"], errors="coerce")

    if int(input_weeks) > 0 and not out.empty:
        weeks = sorted(out["week"].dropna().drop_duplicates().tolist())
        keep = set(weeks[-int(input_weeks):])
        out = out[out["week"].isin(keep)].copy()
    return out


def _normalize_source_order(source_order_override: Optional[Sequence[str]]) -> list[str]:
    if source_order_override is None:
        raw = os.getenv("QM_ATS_SOURCE_ORDER", "db")
        toks = [x.strip().lower() for x in str(raw).split(",") if x.strip()]
    else:
        toks = [str(x).strip().lower() for x in source_order_override if str(x).strip()]
    out: list[str] = []
    for t in toks:
        if t in {"db"} and t not in out:
            out.append(t)
    return out if out else ["db"]


def get_ats_weekly(
    *,
    tickers: Optional[Iterable[str]] = None,
    start_date: object = None,
    end_date: object = None,
    tier_mode: str = "ALL",
    input_weeks: int = 0,
    ats_dir: str | Path | None = None,
    source_order_override: Optional[Sequence[str]] = None,
    bootstrap_db: bool = True,
    verbose: bool = False,
) -> pd.DataFrame:
    """Return ATS weekly rows with Step1-compatible schema.

    Source order default: DB -> file.
    File source is intended as transitional/bootstrap fallback.
    """
    source_order = _normalize_source_order(source_order_override)
    req_tickers = [str(t).strip().upper() for t in (tickers or []) if str(t).strip()]

    can_bootstrap = bool(
        bootstrap_db
        and "file" in source_order
        and ats_dir is not None
        and str(ats_dir).strip() != ""
    )
    try:
        con = _connect_db(read_only=(not can_bootstrap))
    except Exception as e:
        if can_bootstrap:
            # Graceful fallback when a writer lock is held elsewhere.
            if verbose:
                print(f"[ats_accessor] DB write lock unavailable; continuing read-only: {e}")
            con = _connect_db(read_only=True)
            can_bootstrap = False
        else:
            raise

    try:
        for source in source_order:
            if source == "db":
                db_df = _load_from_db(
                    con,
                    tickers=req_tickers,
                    start_date=start_date,
                    end_date=end_date,
                    tier_mode=tier_mode,
                    input_weeks=input_weeks,
                )
                if db_df is not None and not db_df.empty:
                    if verbose:
                        print(f"[ats_accessor] using DB rows={len(db_df)}")
                    return db_df

            if source == "file":
                if ats_dir is None or str(ats_dir).strip() == "":
                    continue
                fdir = Path(ats_dir).expanduser().resolve()
                file_df = _load_from_files(
                    fdir,
                    tier_mode=tier_mode,
                    input_weeks=input_weeks,
                    verbose=verbose,
                )
                if file_df is None or file_df.empty:
                    continue
                if can_bootstrap:
                    upserted = _upsert_to_db(con, file_df)
                    if verbose:
                        print(f"[ats_accessor] bootstrapped md_ats_weekly rows={upserted}")
                return file_df
    finally:
        con.close()

    return pd.DataFrame(columns=_OUT_COLS)
