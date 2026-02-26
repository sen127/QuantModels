"""LeapFrog Step00 events access with filesystem-first canonicalization."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

import pandas as pd

from LeapFrog.lib import event_id as lf_event_id
from LeapFrog.lib.date_utils import nyse_trade_date

try:
    import duckdb
except Exception:  # pragma: no cover
    duckdb = None

try:
    from utilities.config import SERVING_DB_PATH
    from utilities.db_guard import verify_serving_db
except Exception:  # pragma: no cover
    SERVING_DB_PATH = ""

    def verify_serving_db(_db_path: str) -> None:
        return

_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_EXCEL_DIR = _ROOT / "market_data" / "raw" / "news" / "manual"
_DEFAULT_EMAIL_MASTER = _ROOT / "market_data" / "raw" / "news" / "emails" / "factset_alerts_master.parquet"
_STEP00_FS_CANDIDATES = [
    _ROOT / "LeapFrog" / "data" / "outputs" / "step00_latest.parquet",
    _ROOT / "LeapFrog" / "data" / "tape" / "step00_latest.parquet",
    _ROOT / "LeapFrog" / "data" / "tape" / "step00.parquet",
]

_LOG = logging.getLogger(__name__)

STEP00_COLUMNS = [
    "event_id",
    "source",
    "source_ref",
    "received_at_utc",
    "event_time_utc",
    "ticker_raw",
    "ticker",
    "cik",
    "company_name",
    "form_type",
    "headline",
    "body_text",
    "filing_text",
    "asof_date",
    "keyword_hits",
    "created_utc",
    "last_updated_utc",
    "body",
    "tickers",
    "received_at",
    "sender",
    "ingested_at",
]


def _empty_step00_df() -> pd.DataFrame:
    return pd.DataFrame(columns=STEP00_COLUMNS)


def _connect_db() -> duckdb.DuckDBPyConnection:
    if duckdb is None:
        raise RuntimeError("DuckDB runtime unavailable for canonical DB access")
    verify_serving_db(SERVING_DB_PATH)
    return duckdb.connect(SERVING_DB_PATH)


def _connect_db_read() -> duckdb.DuckDBPyConnection:
    if duckdb is None:
        raise RuntimeError("DuckDB runtime unavailable for canonical DB access")
    verify_serving_db(SERVING_DB_PATH)
    return duckdb.connect(SERVING_DB_PATH, read_only=True)


def _now_utc_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _to_iso_z(ts: Optional[datetime]) -> str:
    if ts is None:
        return ""
    if ts.tzinfo is not None:
        ts = ts.astimezone(timezone.utc).replace(tzinfo=None)
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_timestamp(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        ts = value
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        else:
            ts = ts.astimezone(timezone.utc)
        return ts.replace(tzinfo=None)

    txt = str(value).strip()
    if not txt or txt.lower() in {"none", "nan", "nat"}:
        return None
    txt = txt.replace("\u202f", " ").replace("\xa0", " ").replace("UTC", "").strip()
    try:
        ts = pd.to_datetime(txt, utc=True, errors="coerce")
    except Exception:
        ts = pd.NaT
    if pd.isna(ts):
        return None
    return ts.to_pydatetime().replace(tzinfo=None)


def _parse_factset_datetime(value: Any) -> Optional[datetime]:
    txt = str(value or "").strip()
    if not txt:
        return None
    cleaned = txt.replace("'", "").replace("\u202f", " ").strip()
    for fmt in ("%H:%M %d %b %y", "%d-%b-%y"):
        try:
            dt = datetime.strptime(cleaned, fmt)
            return dt.replace(tzinfo=timezone.utc).replace(tzinfo=None)
        except Exception:
            pass
    ts = _parse_timestamp(cleaned)
    return ts


def _normalize_headline(text: Any) -> str:
    raw = str(text or "")
    raw = re.sub(r"^\s*sa:\s*", "", raw, flags=re.IGNORECASE)
    raw = re.sub(r"\s+", " ", raw)
    return raw.strip().lower()


def _coerce_tickers(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return [str(v) for v in value if str(v).strip()]
    txt = str(value).strip()
    if not txt:
        return []
    if txt.startswith("[") and txt.endswith("]"):
        try:
            parsed = json.loads(txt.replace("'", '"'))
            if isinstance(parsed, list):
                return [str(v) for v in parsed if str(v).strip()]
        except Exception:
            pass
    return [x.strip() for x in re.split(r"[,\s]+", txt) if x.strip()]


def _normalize_ticker_token(token: Any) -> str:
    txt = str(token or "").strip().upper()
    if not txt or txt in {"NONE", "NAN", "NULL"}:
        return ""
    txt = txt.replace("*", "")
    if "-" in txt:
        txt = txt.split("-", 1)[0]
    txt = txt.replace(" ", "")
    return txt


def _extract_ticker_tokens(ticker_raw: Any, tickers: Any) -> list[str]:
    items: list[str] = []
    items.extend(_coerce_tickers(ticker_raw))
    items.extend(_coerce_tickers(tickers))
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        tok = _normalize_ticker_token(item)
        if not tok or tok in seen:
            continue
        seen.add(tok)
        out.append(tok)
    return sorted(out)


def _event_key(event_date_nyse: str, headline_norm: str, tickers: Iterable[str]) -> str:
    ticker_key = ",".join(sorted(set([str(t).strip().upper() for t in tickers if str(t).strip()])))
    raw = f"{event_date_nyse}|{headline_norm}|{ticker_key}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _hash_instrument_id(ticker: str, exchange: str = "US", valid_from: str = "2016-01-01") -> int:
    key = f"{ticker}|{exchange}|{valid_from}"
    return int(hashlib.sha256(key.encode("utf-8")).hexdigest()[:15], 16)


def _lookup_instrument_ids(con: duckdb.DuckDBPyConnection, tickers: list[str]) -> dict[str, int]:
    if not tickers:
        return {}
    placeholders = ",".join(["?"] * len(tickers))
    rows = con.execute(
        f"""
        WITH ranked AS (
            SELECT
                UPPER(ticker) AS ticker_u,
                instrument_id,
                valid_to,
                valid_from,
                ROW_NUMBER() OVER (
                    PARTITION BY UPPER(ticker)
                    ORDER BY valid_to DESC NULLS LAST, valid_from DESC NULLS LAST, instrument_id DESC
                ) AS rn
            FROM dim_instrument
            WHERE UPPER(ticker) IN ({placeholders})
        )
        SELECT ticker_u, instrument_id
        FROM ranked
        WHERE rn = 1
        """,
        tickers,
    ).fetchall()
    out: dict[str, int] = {}
    for ticker, iid in rows:
        out[str(ticker).upper()] = int(iid)
    return out


def _ensure_dim_instrument_rows(
    con: duckdb.DuckDBPyConnection,
    tickers: list[str],
    instrument_map: dict[str, int],
) -> dict[str, int]:
    missing = [t for t in tickers if t not in instrument_map]
    if not missing:
        return instrument_map

    rows = []
    for ticker in missing:
        iid = _hash_instrument_id(ticker)
        rows.append(
            {
                "instrument_id": iid,
                "ticker": ticker,
                "exchange": "US",
                "asset_class": "EQUITY",
                "is_active": True,
                "valid_from": datetime(2016, 1, 1).date(),
                "valid_to": datetime(9999, 12, 31).date(),
            }
        )
        instrument_map[ticker] = iid

    tmp = pd.DataFrame(rows)
    con.register("tmp_dim_instrument_events", tmp)
    con.execute(
        """
        INSERT INTO dim_instrument (
            instrument_id, ticker, exchange, asset_class, is_active, valid_from, valid_to
        )
        SELECT
            instrument_id, ticker, exchange, asset_class, is_active, valid_from, valid_to
        FROM tmp_dim_instrument_events
        ON CONFLICT (instrument_id) DO NOTHING
        """
    )
    return instrument_map


def _ensure_schema(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS raw_events_ingest (
            payload_hash VARCHAR PRIMARY KEY,
            source VARCHAR,
            source_ref VARCHAR,
            received_ts_utc TIMESTAMP,
            event_ts_utc TIMESTAMP,
            headline VARCHAR,
            ticker_raw VARCHAR,
            payload_json JSON,
            raw_text VARCHAR,
            vendor_id VARCHAR,
            file_path VARCHAR,
            ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    for col_name, col_type in [
        ("source_ref", "VARCHAR"),
        ("received_ts_utc", "TIMESTAMP"),
        ("event_ts_utc", "TIMESTAMP"),
        ("headline", "VARCHAR"),
        ("ticker_raw", "VARCHAR"),
        ("raw_text", "VARCHAR"),
        ("vendor_id", "VARCHAR"),
        ("file_path", "VARCHAR"),
    ]:
        con.execute(f"ALTER TABLE raw_events_ingest ADD COLUMN IF NOT EXISTS {col_name} {col_type}")

    con.execute(
        """
        CREATE TABLE IF NOT EXISTS md_events (
            event_id VARCHAR PRIMARY KEY,
            event_type VARCHAR,
            event_ts TIMESTAMP,
            knowledge_ts TIMESTAMP,
            source VARCHAR,
            payload_json JSON
        )
        """
    )
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS md_event_instruments (
            event_id VARCHAR NOT NULL,
            instrument_id BIGINT NOT NULL,
            role VARCHAR NOT NULL,
            PRIMARY KEY (event_id, instrument_id, role)
        )
        """
    )
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS md_event_links (
            source VARCHAR NOT NULL,
            source_ref VARCHAR NOT NULL,
            event_id VARCHAR NOT NULL,
            event_key VARCHAR NOT NULL,
            event_date_nyse DATE,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (source, source_ref)
        )
        """
    )
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS md_events_canonical (
            event_key VARCHAR PRIMARY KEY,
            event_id_best VARCHAR,
            event_ts TIMESTAMP,
            event_date_nyse DATE,
            headline_norm VARCHAR,
            source_best VARCHAR,
            knowledge_ts TIMESTAMP,
            payload_json_best JSON,
            sources_array VARCHAR,
            source_refs_array VARCHAR,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )


def _load_excel_rows(excel_dir: Path, cutoff_utc: datetime) -> list[dict[str, Any]]:
    if not excel_dir.exists():
        return []
    out: list[dict[str, Any]] = []
    files = sorted(excel_dir.glob("*.xlsx"))
    now_iso = _to_iso_z(_now_utc_naive())
    for fpath in files:
        asof_date = None
        m = re.search(r"(\d{2}-[A-Za-z]{3}-\d{2})", fpath.name)
        if m:
            asof_date = m.group(1)
        try:
            df = pd.read_excel(fpath)
        except Exception:
            continue
        if df is None or df.empty:
            continue
        for idx, row in df.iterrows():
            dt_raw = row.get("Date/Time")
            event_ts = _parse_factset_datetime(dt_raw)
            if event_ts is None or event_ts < cutoff_utc:
                continue
            headline = str(row.get("Headline", "") or "").strip()
            identifiers = str(row.get("Identifier(s)", "") or "").strip()
            source_ref = f"{fpath.name}:{idx}"
            eid = lf_event_id.factset_event_id("EXCEL", identifiers, str(dt_raw or ""), headline)
            out.append(
                {
                    "event_id": eid,
                    "source": "FACTSET_EXCEL",
                    "source_ref": source_ref,
                    "received_at_utc": now_iso,
                    "event_time_utc": _to_iso_z(event_ts),
                    "ticker_raw": identifiers,
                    "ticker": None,
                    "cik": None,
                    "company_name": None,
                    "form_type": None,
                    "headline": headline,
                    "body_text": str(row.get("Body", "") or ""),
                    "filing_text": None,
                    "asof_date": asof_date,
                    "keyword_hits": [],
                    "created_utc": now_iso,
                    "last_updated_utc": now_iso,
                    "body": None,
                    "tickers": [],
                    "received_at": None,
                    "sender": None,
                    "ingested_at": None,
                    "file_path": str(fpath),
                }
            )
    return out


def _load_email_rows(email_master_path: Path, cutoff_utc: datetime) -> list[dict[str, Any]]:
    if not email_master_path.exists():
        return []
    try:
        df = pd.read_parquet(email_master_path)
    except Exception:
        return []
    if df is None or df.empty:
        return []

    out: list[dict[str, Any]] = []
    now_iso = _to_iso_z(_now_utc_naive())
    for _, row in df.iterrows():
        source = str(row.get("source", "FACTSET_EMAIL") or "FACTSET_EMAIL")
        if source != "FACTSET_EMAIL":
            continue

        event_id = str(row.get("event_id", "") or "").strip()
        if not event_id:
            continue
        source_ref = event_id

        received_ts = _parse_timestamp(row.get("received_at"))
        ingested_ts = _parse_timestamp(row.get("ingested_at"))
        event_ts = _parse_timestamp(row.get("event_time_utc"))
        if event_ts is None:
            event_ts = received_ts or ingested_ts
        if event_ts is None or event_ts < cutoff_utc:
            continue

        tickers = _coerce_tickers(row.get("tickers"))
        ticker_raw = ", ".join(tickers)
        body = str(row.get("body", "") or "")
        out.append(
            {
                "event_id": event_id,
                "source": "FACTSET_EMAIL",
                "source_ref": source_ref,
                "received_at_utc": _to_iso_z(received_ts) if received_ts else now_iso,
                "event_time_utc": _to_iso_z(event_ts),
                "ticker_raw": ticker_raw,
                "ticker": None,
                "cik": None,
                "company_name": None,
                "form_type": None,
                "headline": str(row.get("headline", "") or ""),
                "body_text": body,
                "filing_text": None,
                "asof_date": event_ts.date().isoformat(),
                "keyword_hits": [],
                "created_utc": now_iso,
                "last_updated_utc": now_iso,
                "body": body,
                "tickers": tickers,
                "received_at": str(row.get("received_at", "") or ""),
                "sender": str(row.get("sender", "") or ""),
                "ingested_at": str(row.get("ingested_at", "") or ""),
                "file_path": str(email_master_path),
            }
        )
    return out


def _build_ingest_frame(rows: list[dict[str, Any]]) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame()
    d = pd.DataFrame(rows).copy()
    for col in STEP00_COLUMNS:
        if col not in d.columns:
            d[col] = None
    if "file_path" not in d.columns:
        d["file_path"] = ""

    d["source"] = d["source"].astype(str).str.strip()
    d["source_ref"] = d["source_ref"].fillna("").astype(str).str.strip()
    d["event_id"] = d["event_id"].fillna("").astype(str).str.strip()
    d = d[d["source"].ne("") & d["source_ref"].ne("") & d["event_id"].ne("")]
    if d.empty:
        return d

    d["event_ts_utc"] = d["event_time_utc"].map(_parse_timestamp)
    d["received_ts_utc"] = d["received_at_utc"].map(_parse_timestamp)
    miss_event_ts = d["event_ts_utc"].isna()
    d.loc[miss_event_ts, "event_ts_utc"] = d.loc[miss_event_ts, "received_ts_utc"]
    now_utc = _now_utc_naive()
    d["event_ts_utc"] = d["event_ts_utc"].fillna(now_utc)
    d["received_ts_utc"] = d["received_ts_utc"].fillna(d["event_ts_utc"])

    d["event_time_utc"] = d["event_ts_utc"].map(_to_iso_z)
    d["received_at_utc"] = d["received_ts_utc"].map(_to_iso_z)
    d["created_utc"] = d["created_utc"].fillna(_to_iso_z(now_utc))
    d["last_updated_utc"] = d["last_updated_utc"].fillna(_to_iso_z(now_utc))

    d["headline"] = d["headline"].fillna("").astype(str)
    d["body_text"] = d["body_text"].fillna("").astype(str)
    d["headline_norm"] = d["headline"].map(_normalize_headline)
    d["ticker_tokens"] = d.apply(
        lambda r: _extract_ticker_tokens(r.get("ticker_raw"), r.get("tickers")),
        axis=1,
    )
    d["event_date_nyse"] = d["event_ts_utc"].map(lambda ts: nyse_trade_date(ts))
    d["event_key"] = d.apply(
        lambda r: _event_key(r["event_date_nyse"], r["headline_norm"], r["ticker_tokens"]),
        axis=1,
    )
    d["payload_hash"] = d.apply(
        lambda r: hashlib.sha1(f"{r['source']}|{r['source_ref']}".encode("utf-8")).hexdigest(),
        axis=1,
    )
    d["knowledge_ts"] = now_utc
    d["raw_text"] = d["body_text"].fillna("").astype(str)
    d["vendor_id"] = d["source_ref"].astype(str)
    d["file_path"] = d["file_path"].fillna("").astype(str)
    d["event_type"] = "NEWS_ALERT"

    def _payload(row: pd.Series) -> str:
        payload = {k: row.get(k) for k in STEP00_COLUMNS}
        payload["event_key"] = row.get("event_key")
        payload["event_date_nyse"] = row.get("event_date_nyse")
        payload["headline_norm"] = row.get("headline_norm")
        payload["ticker_tokens"] = row.get("ticker_tokens") or []
        for key in ["keyword_hits", "tickers", "ticker_tokens"]:
            value = payload.get(key)
            if isinstance(value, float) and pd.isna(value):
                payload[key] = []
            elif value is None:
                payload[key] = []
        return json.dumps(payload, ensure_ascii=True, default=str)

    d["payload_json"] = d.apply(_payload, axis=1)
    d = d.sort_values(["source", "source_ref", "event_id", "event_time_utc"])
    d = d.drop_duplicates(subset=["source", "source_ref"], keep="last")
    return d


def _upsert_ingest(con: duckdb.DuckDBPyConnection, ingest_df: pd.DataFrame) -> None:
    if ingest_df is None or ingest_df.empty:
        return
    con.register("tmp_events_ingest", ingest_df)

    con.execute(
        """
        INSERT INTO raw_events_ingest (
            payload_hash, source, source_ref, received_ts_utc, event_ts_utc, headline,
            ticker_raw, payload_json, raw_text, vendor_id, file_path, ingested_at
        )
        SELECT
            payload_hash, source, source_ref, received_ts_utc, event_ts_utc, headline,
            ticker_raw, CAST(payload_json AS JSON), raw_text, vendor_id, file_path, knowledge_ts
        FROM tmp_events_ingest
        ON CONFLICT (payload_hash) DO NOTHING
        """
    )

    # Legacy md_events may not have a UNIQUE/PK on event_id, so use UPDATE+INSERT.
    con.execute(
        """
        UPDATE md_events AS dst
        SET
            event_type = src.event_type,
            event_ts = src.event_ts_utc,
            knowledge_ts = src.knowledge_ts,
            source = src.source,
            payload_json = CAST(src.payload_json AS JSON)
        FROM tmp_events_ingest AS src
        WHERE dst.event_id = src.event_id
        """
    )
    con.execute(
        """
        INSERT INTO md_events (
            event_id, event_type, event_ts, knowledge_ts, source, payload_json
        )
        SELECT
            src.event_id,
            src.event_type,
            src.event_ts_utc,
            src.knowledge_ts,
            src.source,
            CAST(src.payload_json AS JSON)
        FROM tmp_events_ingest AS src
        WHERE NOT EXISTS (
            SELECT 1
            FROM md_events AS dst
            WHERE dst.event_id = src.event_id
        )
        """
    )

    con.execute(
        """
        INSERT INTO md_event_links (
            source, source_ref, event_id, event_key, event_date_nyse, created_at
        )
        SELECT
            source, source_ref, event_id, event_key, CAST(event_date_nyse AS DATE), knowledge_ts
        FROM tmp_events_ingest
        ON CONFLICT (source, source_ref) DO UPDATE SET
            event_id = EXCLUDED.event_id,
            event_key = EXCLUDED.event_key,
            event_date_nyse = EXCLUDED.event_date_nyse,
            created_at = EXCLUDED.created_at
        """
    )

    inst_rows: list[dict[str, Any]] = []
    for _, row in ingest_df.iterrows():
        event_id = str(row.get("event_id") or "").strip()
        if not event_id:
            continue
        tokens = row.get("ticker_tokens") or []
        if not isinstance(tokens, list):
            tokens = []
        for idx, tok in enumerate(tokens):
            ticker = _normalize_ticker_token(tok)
            if not ticker:
                continue
            inst_rows.append(
                {
                    "event_id": event_id,
                    "ticker": ticker,
                    "role": "PRIMARY" if idx == 0 else "RELATED",
                }
            )

    if not inst_rows:
        return
    inst_df = pd.DataFrame(inst_rows).drop_duplicates()
    tickers = sorted(inst_df["ticker"].dropna().astype(str).str.upper().unique().tolist())
    instrument_map = _lookup_instrument_ids(con, tickers)
    instrument_map = _ensure_dim_instrument_rows(con, tickers, instrument_map)
    inst_df["instrument_id"] = inst_df["ticker"].map(instrument_map)
    inst_df = inst_df[inst_df["instrument_id"].notna()].copy()
    if inst_df.empty:
        return
    inst_df["instrument_id"] = inst_df["instrument_id"].astype("int64")
    con.register("tmp_md_event_instruments", inst_df[["event_id", "instrument_id", "role"]])
    con.execute(
        """
        INSERT INTO md_event_instruments (event_id, instrument_id, role)
        SELECT event_id, instrument_id, role
        FROM tmp_md_event_instruments
        ON CONFLICT (event_id, instrument_id, role) DO NOTHING
        """
    )


def _refresh_canonical_projection(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(
        """
        CREATE OR REPLACE VIEW vw_md_events_canonical AS
        WITH base AS (
            SELECT
                l.event_key,
                l.event_date_nyse,
                l.source_ref,
                e.event_id,
                e.source,
                e.event_ts,
                e.knowledge_ts,
                e.payload_json,
                COALESCE(json_extract_string(e.payload_json, '$.headline_norm'), '') AS headline_norm,
                COALESCE(json_extract_string(e.payload_json, '$.headline'), '') AS headline,
                COALESCE(
                    json_extract_string(e.payload_json, '$.body_text'),
                    json_extract_string(e.payload_json, '$.body'),
                    ''
                ) AS body_text,
                COALESCE(json_extract_string(e.payload_json, '$.ticker_raw'), '') AS ticker_raw,
                COALESCE(json_extract_string(e.payload_json, '$.received_at_utc'), '') AS received_at_utc,
                COALESCE(json_extract_string(e.payload_json, '$.event_time_utc'), '') AS event_time_utc,
                COALESCE(json_extract_string(e.payload_json, '$.asof_date'), '') AS asof_date,
                COALESCE(CAST(json_extract(e.payload_json, '$.keyword_hits') AS VARCHAR), '[]') AS keyword_hits_json,
                COALESCE(json_extract_string(e.payload_json, '$.created_utc'), '') AS created_utc,
                COALESCE(json_extract_string(e.payload_json, '$.last_updated_utc'), '') AS last_updated_utc,
                COALESCE(json_extract_string(e.payload_json, '$.body'), '') AS body,
                COALESCE(CAST(json_extract(e.payload_json, '$.tickers') AS VARCHAR), '[]') AS tickers_json,
                COALESCE(json_extract_string(e.payload_json, '$.received_at'), '') AS received_at,
                COALESCE(json_extract_string(e.payload_json, '$.sender'), '') AS sender,
                COALESCE(json_extract_string(e.payload_json, '$.ingested_at'), '') AS ingested_at,
                NULLIF(json_extract_string(e.payload_json, '$.ticker'), '') AS ticker,
                NULLIF(json_extract_string(e.payload_json, '$.cik'), '') AS cik,
                NULLIF(json_extract_string(e.payload_json, '$.company_name'), '') AS company_name,
                NULLIF(json_extract_string(e.payload_json, '$.form_type'), '') AS form_type,
                NULLIF(json_extract_string(e.payload_json, '$.filing_text'), '') AS filing_text,
                ROW_NUMBER() OVER (
                    PARTITION BY l.event_key
                    ORDER BY
                        CASE
                            WHEN e.source = 'FACTSET_EXCEL' THEN 0
                            WHEN e.source = 'FACTSET_EMAIL' THEN 1
                            WHEN e.source = 'MAIL_LOCAL' THEN 2
                            ELSE 9
                        END,
                        e.knowledge_ts DESC NULLS LAST,
                        e.event_ts DESC NULLS LAST,
                        e.event_id DESC
                ) AS rn
            FROM md_event_links l
            JOIN md_events e
              ON e.event_id = l.event_id
            WHERE e.source IN ('FACTSET_EXCEL', 'FACTSET_EMAIL', 'MAIL_LOCAL')
        ),
        grouped AS (
            SELECT
                event_key,
                CAST(list(DISTINCT source) AS VARCHAR) AS sources_array,
                CAST(list(DISTINCT source_ref) AS VARCHAR) AS source_refs_array
            FROM base
            GROUP BY event_key
        )
        SELECT
            b.event_key,
            b.event_id AS event_id_best,
            b.event_ts,
            b.event_date_nyse,
            b.headline_norm,
            b.source AS source_best,
            b.knowledge_ts,
            b.payload_json AS payload_json_best,
            g.sources_array,
            g.source_refs_array,
            b.source_ref,
            b.headline,
            b.body_text,
            b.ticker_raw,
            b.received_at_utc,
            b.event_time_utc,
            b.ticker,
            b.cik,
            b.company_name,
            b.form_type,
            b.filing_text,
            b.asof_date,
            b.keyword_hits_json,
            b.created_utc,
            b.last_updated_utc,
            b.body,
            b.tickers_json,
            b.received_at,
            b.sender,
            b.ingested_at
        FROM base b
        JOIN grouped g
          ON g.event_key = b.event_key
        WHERE b.rn = 1
        """
    )

    con.execute(
        """
        INSERT INTO md_events_canonical (
            event_key, event_id_best, event_ts, event_date_nyse, headline_norm,
            source_best, knowledge_ts, payload_json_best, sources_array,
            source_refs_array, updated_at
        )
        SELECT
            event_key, event_id_best, event_ts, event_date_nyse, headline_norm,
            source_best, knowledge_ts, payload_json_best, sources_array,
            source_refs_array, CURRENT_TIMESTAMP
        FROM vw_md_events_canonical
        ON CONFLICT (event_key) DO UPDATE SET
            event_id_best = EXCLUDED.event_id_best,
            event_ts = EXCLUDED.event_ts,
            event_date_nyse = EXCLUDED.event_date_nyse,
            headline_norm = EXCLUDED.headline_norm,
            source_best = EXCLUDED.source_best,
            knowledge_ts = EXCLUDED.knowledge_ts,
            payload_json_best = EXCLUDED.payload_json_best,
            sources_array = EXCLUDED.sources_array,
            source_refs_array = EXCLUDED.source_refs_array,
            updated_at = EXCLUDED.updated_at
        """
    )


def _parse_json_list(value: Any) -> list[Any]:
    if value is None:
        return []
    txt = str(value).strip()
    if not txt or txt.lower() in {"none", "null"}:
        return []
    try:
        parsed = json.loads(txt)
        if isinstance(parsed, list):
            return parsed
        return []
    except Exception:
        return []


def _fetch_step00_frame(con: duckdb.DuckDBPyConnection, cutoff_utc: datetime) -> pd.DataFrame:
    rows = con.execute(
        """
        SELECT
            event_id_best AS event_id,
            source_best AS source,
            source_ref,
            received_at_utc,
            event_time_utc,
            ticker_raw,
            ticker,
            cik,
            company_name,
            form_type,
            headline,
            body_text,
            filing_text,
            asof_date,
            keyword_hits_json AS keyword_hits,
            created_utc,
            last_updated_utc,
            body,
            tickers_json AS tickers,
            received_at,
            sender,
            ingested_at
        FROM vw_md_events_canonical
        WHERE COALESCE(event_ts, knowledge_ts) >= ?
        ORDER BY COALESCE(event_ts, knowledge_ts) DESC, event_id_best DESC
        """,
        [cutoff_utc],
    ).fetchdf()
    if rows is None or rows.empty:
        return _empty_step00_df()

    out = rows.copy()
    out["keyword_hits"] = out["keyword_hits"].map(_parse_json_list)
    out["tickers"] = out["tickers"].map(_parse_json_list)
    for col in STEP00_COLUMNS:
        if col not in out.columns:
            out[col] = None
    return out[STEP00_COLUMNS]


def _mail_local_event_id(source_ref: str, headline: str, event_time_utc: str, sender: str) -> str:
    raw = f"{source_ref}|{headline}|{event_time_utc}|{sender}"
    return f"mail_local:{hashlib.sha1(raw.encode('utf-8')).hexdigest()}"


def _rows_from_mail_local_df(df: pd.DataFrame, *, file_path: str) -> list[dict[str, Any]]:
    if df is None or df.empty:
        return []
    now_iso = _to_iso_z(_now_utc_naive())
    rows: list[dict[str, Any]] = []
    for idx, row in df.iterrows():
        source_ref = str(row.get("event_id", "") or "").strip()
        if not source_ref:
            source_ref = f"mail_local_row:{idx}"

        received_ts = _parse_timestamp(row.get("received_at")) or _parse_timestamp(row.get("received_at_utc"))
        ingested_ts = _parse_timestamp(row.get("ingested_at"))
        event_ts = _parse_timestamp(row.get("event_time_utc")) or received_ts or ingested_ts or _now_utc_naive()
        event_time_utc = _to_iso_z(event_ts)

        headline = str(row.get("headline", "") or "").strip()
        body = str(row.get("body", "") or row.get("body_text", "") or "")
        tickers = _coerce_tickers(row.get("tickers"))
        ticker_raw = str(row.get("ticker_raw", "") or "").strip()
        if not ticker_raw and tickers:
            ticker_raw = ",".join([str(t).strip() for t in tickers if str(t).strip()])

        rows.append(
            {
                "event_id": _mail_local_event_id(
                    source_ref=source_ref,
                    headline=headline,
                    event_time_utc=event_time_utc,
                    sender=str(row.get("sender", "") or ""),
                ),
                "source": "MAIL_LOCAL",
                "source_ref": source_ref,
                "received_at_utc": _to_iso_z(received_ts) if received_ts else now_iso,
                "event_time_utc": event_time_utc,
                "ticker_raw": ticker_raw,
                "ticker": str(row.get("ticker", "") or "").strip() or None,
                "cik": str(row.get("cik", "") or "").strip() or None,
                "company_name": None,
                "form_type": None,
                "headline": headline,
                "body_text": body,
                "filing_text": None,
                "asof_date": event_ts.date().isoformat(),
                "keyword_hits": [],
                "created_utc": now_iso,
                "last_updated_utc": now_iso,
                "body": body,
                "tickers": tickers,
                "received_at": str(row.get("received_at", "") or ""),
                "sender": str(row.get("sender", "") or ""),
                "ingested_at": str(row.get("ingested_at", "") or ""),
                "file_path": file_path,
            }
        )
    return rows


def _normalize_step00_frame(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return _empty_step00_df()
    out = df.copy()
    for col in STEP00_COLUMNS:
        if col not in out.columns:
            out[col] = None
    if "keyword_hits" in out.columns:
        out["keyword_hits"] = out["keyword_hits"].map(_parse_json_list)
    if "tickers" in out.columns:
        out["tickers"] = out["tickers"].map(_parse_json_list)

    def _coerce_iso(series: pd.Series) -> pd.Series:
        ts = pd.to_datetime(series, errors="coerce", utc=True)
        return ts.dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    def _has_value(series: pd.Series) -> pd.Series:
        txt = series.astype(str).str.strip().str.lower()
        return ~txt.isin({"", "none", "nan", "nat", "null"})

    # Backfill key timestamps so legacy filesystem snapshots remain queryable.
    if "event_time_utc" in out.columns:
        event_raw = out["event_time_utc"]
    else:
        event_raw = pd.Series([None] * len(out), index=out.index, dtype="object")
    event_fill = event_raw.fillna("")
    if "received_at_utc" in out.columns:
        event_fill = event_fill.where(_has_value(event_fill), out["received_at_utc"])
    if "received_at" in out.columns:
        event_fill = event_fill.where(_has_value(event_fill), out["received_at"])
    if "ingested_at" in out.columns:
        event_fill = event_fill.where(_has_value(event_fill), out["ingested_at"])
    if "created_utc" in out.columns:
        event_fill = event_fill.where(_has_value(event_fill), out["created_utc"])
    out["event_time_utc"] = _coerce_iso(event_fill)

    if "received_at_utc" in out.columns:
        rec_raw = out["received_at_utc"].fillna("")
    else:
        rec_raw = pd.Series([None] * len(out), index=out.index, dtype="object")
    rec_fill = rec_raw.where(_has_value(rec_raw), out["event_time_utc"])
    out["received_at_utc"] = _coerce_iso(rec_fill)

    out = out[STEP00_COLUMNS].copy()
    if "event_id" in out.columns:
        out["event_id"] = out["event_id"].fillna("").astype(str)
        out = out[out["event_id"].ne("")]
    if "event_time_utc" in out.columns:
        out = out.sort_values("event_time_utc", ascending=False, na_position="last")
    out = out.drop_duplicates(subset=["event_id"], keep="first")
    return out.reset_index(drop=True)


def _canonicalize_ingest_frame(ingest_df: pd.DataFrame) -> pd.DataFrame:
    if ingest_df is None or ingest_df.empty:
        return _empty_step00_df()
    d = ingest_df.copy()
    source_rank = {"FACTSET_EXCEL": 0, "FACTSET_EMAIL": 1, "MAIL_LOCAL": 2}
    if "source" in d.columns:
        d["_source_rank"] = d["source"].astype(str).str.upper().map(source_rank).fillna(9).astype(int)
    else:
        d["_source_rank"] = 9
    d = d.sort_values(
        ["event_key", "_source_rank", "knowledge_ts", "event_ts_utc", "event_id"],
        ascending=[True, True, False, False, False],
        na_position="last",
    )
    if "event_key" in d.columns:
        d = d.drop_duplicates(subset=["event_key"], keep="first")
    if "event_id" in d.columns:
        d = d.drop_duplicates(subset=["event_id"], keep="first")
    return _normalize_step00_frame(d)


def _load_step00_snapshot_fs() -> tuple[pd.DataFrame, str]:
    for path in _STEP00_FS_CANDIDATES:
        if not path.exists():
            continue
        try:
            raw = pd.read_parquet(path)
        except Exception as exc:
            raise RuntimeError(f"Failed reading Step00 filesystem snapshot: {path}") from exc
        return _normalize_step00_frame(raw), str(path)
    return _empty_step00_df(), ""


def _filter_step00_window(df: pd.DataFrame, start_dt: datetime, end_dt: Optional[datetime]) -> pd.DataFrame:
    if df is None or df.empty:
        return _empty_step00_df()
    out = df.copy()
    event_ts = pd.to_datetime(out.get("event_time_utc"), errors="coerce", utc=True)
    start_ts = pd.Timestamp(start_dt).tz_localize("UTC")
    mask = event_ts.notna() & (event_ts >= start_ts)
    if end_dt is not None:
        end_ts = pd.Timestamp(end_dt).tz_localize("UTC")
        mask = mask & (event_ts <= end_ts)
    out = out.loc[mask].copy()
    return _normalize_step00_frame(out)


def ingest_mail_local_events(df: pd.DataFrame, *, file_path: str = "LeapFrog/data/outputs/step00b_outlook.parquet") -> int:
    """Compatibility shim: filesystem-only mode, DB ingest disabled."""
    rows = _rows_from_mail_local_df(df, file_path=file_path)
    if not rows:
        return 0
    _LOG.info(
        "ingest_mail_local_events: DB persistence disabled in filesystem-only mode (rows=%s file_path=%s).",
        len(rows),
        file_path,
    )
    return int(len(rows))


def get_leapfrog_step00_events(
    *,
    lookback_days: int,
    excel_dir: str | Path = _DEFAULT_EXCEL_DIR,
    email_master_path: str | Path = _DEFAULT_EMAIL_MASTER,
    include_excel: bool = True,
    include_email: bool = True,
) -> pd.DataFrame:
    """Return Step00-compatible canonical events from filesystem sources only."""

    lookback = max(1, int(lookback_days))
    cutoff_utc = _now_utc_naive() - timedelta(days=lookback)
    excel_path = Path(excel_dir)
    email_path = Path(email_master_path)

    source_rows: list[dict[str, Any]] = []
    if include_excel:
        source_rows.extend(_load_excel_rows(excel_path, cutoff_utc))
    if include_email:
        source_rows.extend(_load_email_rows(email_path, cutoff_utc))

    if not source_rows:
        return _empty_step00_df()
    ingest_df = _build_ingest_frame(source_rows)
    return _canonicalize_ingest_frame(ingest_df)


def get_leapfrog_step00_events_db(
    *,
    lookback_days: int = 30,
    start_ts: Any = None,
    end_ts: Any = None,
) -> pd.DataFrame:
    """Filesystem-only Step00 loader (legacy name retained for compatibility)."""
    start_dt = _parse_timestamp(start_ts)
    end_dt = _parse_timestamp(end_ts)
    if start_dt is None:
        lookback = max(1, int(lookback_days))
        start_dt = _now_utc_naive() - timedelta(days=lookback)

    snapshot_df, snapshot_path = _load_step00_snapshot_fs()
    if snapshot_path:
        return _filter_step00_window(snapshot_df, start_dt, end_dt)

    # Fallback to rebuilding from raw source files when canonical snapshot is absent.
    rebuilt = get_leapfrog_step00_events(
        lookback_days=lookback_days,
        excel_dir=_DEFAULT_EXCEL_DIR,
        email_master_path=_DEFAULT_EMAIL_MASTER,
        include_excel=True,
        include_email=True,
    )
    if rebuilt is None or rebuilt.empty:
        candidates = ", ".join(str(p) for p in _STEP00_FS_CANDIDATES)
        raise FileNotFoundError(
            "Step00 filesystem snapshot missing and rebuild produced no rows. "
            f"Checked candidates: {candidates}"
        )
    return _filter_step00_window(rebuilt, start_dt, end_dt)
