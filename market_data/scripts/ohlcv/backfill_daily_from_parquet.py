#!/usr/bin/env python3
"""Backfill md_ohlcv_daily from legacy per-ticker parquet cache."""

from __future__ import annotations

import argparse
import hashlib
import sys
from datetime import date
from pathlib import Path
from typing import Optional

import duckdb
import pandas as pd


ROOT_DIR = Path(__file__).resolve().parents[3]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from utilities.config import SERVING_DB_PATH  # noqa: E402
from utilities.db_guard import verify_serving_db  # noqa: E402


DEFAULT_INPUT_ROOT = ROOT_DIR / "market_data" / "raw" / "ohlcv_daily" / "tiingo" / "by_ticker"
UPSERT_COLS = [
    "instrument_id",
    "session_date",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "adj_close",
    "split_factor",
    "dividend",
    "knowledge_ts",
]


def _read_tickers_file(path: Path) -> list[str]:
    if not path.exists():
        raise FileNotFoundError(f"Tickers file not found: {path}")
    if path.suffix.lower() == ".parquet":
        df = pd.read_parquet(path)
        col = "ticker" if "ticker" in df.columns else ("tic" if "tic" in df.columns else None)
        if col is None:
            raise ValueError(f"Ticker parquet missing ticker/tic column: {path}")
        s = df[col].dropna().astype(str).str.upper().str.strip()
        return sorted(s[s.ne("")].unique().tolist())
    out: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        t = str(line).strip().upper()
        if not t or t.startswith("#"):
            continue
        out.append(t)
    return sorted(set(out))


def _hash_instrument_id(ticker: str, exchange: str = "US", valid_from: str = "2016-01-01") -> int:
    key = f"{str(ticker).strip().upper()}|{exchange}|{valid_from}"
    return int(hashlib.sha256(key.encode("utf-8")).hexdigest()[:15], 16)


def _ticker_for_stem(stem: str, known: set[str]) -> str:
    s = str(stem).strip().upper()
    if s in known:
        return s
    dot = s.replace("-", ".")
    if dot in known:
        return dot
    return s


def _lookup_instrument_map(con: duckdb.DuckDBPyConnection, tickers: list[str]) -> dict[str, int]:
    if not tickers:
        return {}
    ph = ",".join(["?"] * len(tickers))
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
            WHERE UPPER(ticker) IN ({ph})
        )
        SELECT ticker_u, instrument_id
        FROM ranked
        WHERE rn = 1
        """,
        tickers,
    ).fetchall()
    out: dict[str, int] = {}
    for t, iid in rows:
        out[str(t).upper()] = int(iid)
    return out


def _ensure_dim_rows(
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
                "valid_from": date(2016, 1, 1),
                "valid_to": date(9999, 12, 31),
            }
        )
        instrument_map[ticker] = iid
    tmp = pd.DataFrame(rows)
    con.register("tmp_dim_instrument_backfill", tmp)
    con.execute(
        """
        INSERT INTO dim_instrument (
            instrument_id, ticker, exchange, asset_class, is_active, valid_from, valid_to
        )
        SELECT
            instrument_id, ticker, exchange, asset_class, is_active, valid_from, valid_to
        FROM tmp_dim_instrument_backfill
        ON CONFLICT (instrument_id) DO NOTHING
        """
    )
    return instrument_map


def _normalize_input_frame(raw: pd.DataFrame) -> pd.DataFrame:
    if raw is None or raw.empty:
        return pd.DataFrame()
    d = raw.copy()
    lower = {c: str(c).strip().lower().replace(" ", "_") for c in d.columns}
    d = d.rename(columns=lower)
    if "date" not in d.columns and "session_date" in d.columns:
        d = d.rename(columns={"session_date": "date"})
    if "adjclose" in d.columns and "adj_close" not in d.columns:
        d = d.rename(columns={"adjclose": "adj_close"})
    req = {"date", "open", "high", "low", "close", "volume"}
    if not req.issubset(set(d.columns)):
        return pd.DataFrame()

    d["session_date"] = pd.to_datetime(d["date"], errors="coerce").dt.date
    for c in ["open", "high", "low", "close", "volume", "adj_close", "split_factor", "dividend"]:
        if c in d.columns:
            d[c] = pd.to_numeric(d[c], errors="coerce")

    if "adj_close" not in d.columns:
        d["adj_close"] = d["close"]
    if "split_factor" not in d.columns:
        d["split_factor"] = 1.0
    if "dividend" not in d.columns:
        d["dividend"] = 0.0

    d["knowledge_ts"] = pd.Timestamp.utcnow().to_pydatetime().replace(tzinfo=None)

    valid = (
        d["session_date"].notna()
        & d["open"].notna()
        & d["high"].notna()
        & d["low"].notna()
        & d["close"].notna()
        & d["volume"].notna()
        & (d["volume"] >= 0)
        & (d["high"] >= d[["open", "close"]].max(axis=1))
        & (d["low"] <= d[["open", "close"]].min(axis=1))
    )
    d = d.loc[valid].copy()
    if d.empty:
        return d

    d = d.sort_values("session_date")
    d = d.drop_duplicates(subset=["session_date"], keep="last")
    return d


def _upsert_rows(con: duckdb.DuckDBPyConnection, rows: pd.DataFrame) -> None:
    if rows is None or rows.empty:
        return
    con.register("tmp_ohlcv_parquet_backfill", rows[UPSERT_COLS])
    con.execute(
        """
        INSERT INTO md_ohlcv_daily (
            instrument_id, session_date, open, high, low, close, volume,
            adj_close, split_factor, dividend, knowledge_ts
        )
        SELECT
            instrument_id, session_date, open, high, low, close, volume,
            adj_close, split_factor, dividend, knowledge_ts
        FROM tmp_ohlcv_parquet_backfill
        ON CONFLICT (instrument_id, session_date) DO UPDATE SET
            open = EXCLUDED.open,
            high = EXCLUDED.high,
            low = EXCLUDED.low,
            close = EXCLUDED.close,
            volume = EXCLUDED.volume,
            adj_close = EXCLUDED.adj_close,
            split_factor = EXCLUDED.split_factor,
            dividend = EXCLUDED.dividend,
            knowledge_ts = EXCLUDED.knowledge_ts
        """
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="Backfill md_ohlcv_daily from legacy per-ticker parquet files")
    ap.add_argument("--input-root", default=str(DEFAULT_INPUT_ROOT))
    ap.add_argument("--tickers-file", default="", help="Optional ticker list (.txt or parquet)")
    ap.add_argument("--limit", type=int, default=0, help="Optional max number of files")
    ap.add_argument("--batch-size", type=int, default=250)
    ap.add_argument("--execute", action="store_true", help="Execute DB writes (default behavior).")
    ap.add_argument("--dry-run", action="store_true", help="Report-only; do not write DB")
    args = ap.parse_args()

    input_root = Path(args.input_root)
    if not input_root.exists():
        raise FileNotFoundError(f"Input root not found: {input_root}")

    verify_serving_db(SERVING_DB_PATH)
    con = duckdb.connect(str(SERVING_DB_PATH))

    try:
        known_rows = con.execute("SELECT UPPER(ticker) FROM dim_instrument").fetchall()
        known_tickers = {str(r[0]).upper() for r in known_rows}

        files = sorted(input_root.glob("*.parquet"))
        if args.tickers_file:
            allowed = set(_read_tickers_file(Path(args.tickers_file)))
            files = [p for p in files if _ticker_for_stem(p.stem, known_tickers) in allowed]
        if int(args.limit) > 0:
            files = files[: int(args.limit)]

        if not files:
            print("[backfill_daily_from_parquet] no files selected")
            return 0

        tickers = sorted({_ticker_for_stem(p.stem, known_tickers) for p in files})
        instrument_map = _lookup_instrument_map(con, tickers)
        if not args.dry_run:
            instrument_map = _ensure_dim_rows(con, tickers, instrument_map)

        batch_frames: list[pd.DataFrame] = []
        scanned_files = 0
        scanned_rows = 0
        upsert_rows = 0
        skipped_files = 0
        for p in files:
            scanned_files += 1
            ticker = _ticker_for_stem(p.stem, known_tickers)
            iid = instrument_map.get(ticker)
            if iid is None:
                skipped_files += 1
                continue

            raw = pd.read_parquet(p)
            norm = _normalize_input_frame(raw)
            if norm.empty:
                skipped_files += 1
                continue
            scanned_rows += int(len(norm))
            norm["instrument_id"] = int(iid)
            payload = norm[UPSERT_COLS].copy()
            batch_frames.append(payload)

            if len(batch_frames) >= max(1, int(args.batch_size)):
                batch = pd.concat(batch_frames, ignore_index=True)
                upsert_rows += int(len(batch))
                if not args.dry_run:
                    _upsert_rows(con, batch)
                batch_frames = []

        if batch_frames:
            batch = pd.concat(batch_frames, ignore_index=True)
            upsert_rows += int(len(batch))
            if not args.dry_run:
                _upsert_rows(con, batch)

        status = "DRY-RUN" if args.dry_run else "DONE"
        print(
            f"[backfill_daily_from_parquet] {status} files={scanned_files} "
            f"rows_scanned={scanned_rows} rows_upserted={upsert_rows} skipped_files={skipped_files}"
        )
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    raise SystemExit(main())
