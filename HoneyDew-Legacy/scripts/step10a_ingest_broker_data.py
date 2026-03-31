#!/usr/bin/env python3
"""HoneyDew Step 10a: Broker ingest -> clean append-only fills ledger.

Goal:
- Produce ONE reliable, deduped, append-only fills ledger for Step 10 reporting.
- Do NOT enrich with Step 5 signals here (Step 10 does that already).
- Optionally store a holdings snapshot for Step 8 to consume.

Inputs:
- One or more broker transaction CSVs (fills)
- Optional holdings CSV snapshot

Outputs:
- data/trades/broker_fills_log.parquet (append-only, deduped by fill_key)
- data/trades/broker_holdings_snapshot.parquet (latest snapshot, overwritten)

Notes:
- Your broker export does not include an execution id. We dedupe via deterministic fill_key.
- Commission can be missing; we default commission_usd to 9.95 per fill row if absent.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
from pathlib import Path
from typing import Iterable, Optional

import numpy as np
import pandas as pd

# ============================================================
# DIRECTORIES (FINAL CONVENTION)
# ============================================================
DATA_DIR = Path("HoneyDew/data")
RAW_BROKER_DIR = DATA_DIR / "live_trades"
TRADES_LOG = DATA_DIR / "trades/broker_fills_log.parquet"
HOLDINGS_SNAPSHOT = DATA_DIR / "trades/broker_holdings_snapshot.parquet"

# Default commission per trade if broker export does not provide it
DEFAULT_COMMISSION_USD = 9.95

# ============================================================
# BROKER COLUMN MAPPING (ONLY RENAMING, NOT DROPPING FIELDS)
# Supports both your simplified schema and the sample export.
# ============================================================
BROKER_MAPPING = {
    # Common simplified schema
    "Symbol": "ticker",
    "TradeDate": "fill_date",
    "Quantity": "qty",
    "Price": "fill_price",
    "Side": "side",
    "Commission": "commission",

    # Your sample export
    "Transaction Date": "fill_date",
    "Settlement Date": "settlement_date",
    "Activity Description": "side",
    "Description": "description",
    "Symbol": "ticker",
    "Quantity": "qty",
    "Price": "fill_price",
    "Price Currency": "price_ccy",
    "Total Amount": "total_amount",
    "Total Currency": "total_ccy",
}

# ============================================================
# Helpers
# ============================================================

def _safe_str(x) -> str:
    if pd.isna(x):
        return ""
    return str(x).strip()


def _sha1(s: str) -> str:
    return hashlib.sha1(s.encode("utf-8")).hexdigest()


def _normalize_side(raw_side: str) -> Optional[str]:
    s = _safe_str(raw_side).upper()
    # Map a few common variants
    if s in {"BUY", "B", "BOT"}:
        return "BUY"
    if s in {"SELL", "S", "SOLD"}:
        return "SELL"

    # Sample export uses "Buy" / "Sell" in Activity Description
    if s == "BUY":
        return "BUY"
    if s == "SELL":
        return "SELL"

    # Sometimes Activity Description contains extra text
    if "BUY" in s:
        return "BUY"
    if "SELL" in s:
        return "SELL"

    return None


def _coerce_date(series: pd.Series) -> pd.Series:
    # Keep tz-naive
    return pd.to_datetime(series, errors="coerce").dt.tz_localize(None)


# ============================================================
# FUNCTION: LOAD & NORMALIZE A TRANSACTIONS CSV (FILLS)
# ============================================================

def load_and_normalize_txns(csv_path: Path) -> pd.DataFrame:
    df = pd.read_csv(csv_path)

    # Rename known columns but KEEP EVERYTHING
    for old, new in BROKER_MAPPING.items():
        if old in df.columns:
            df = df.rename(columns={old: new})

    # Ensure expected columns exist (without dropping unknown columns)
    for col in ["ticker", "fill_date", "qty", "fill_price", "side"]:
        if col not in df.columns:
            df[col] = None

    if "settlement_date" not in df.columns:
        df["settlement_date"] = None
    if "commission" not in df.columns:
        df["commission"] = None
    if "price_ccy" not in df.columns:
        df["price_ccy"] = None
    if "total_amount" not in df.columns:
        df["total_amount"] = None
    if "total_ccy" not in df.columns:
        df["total_ccy"] = None
    if "description" not in df.columns:
        df["description"] = None

    # Core normalization
    df["ticker"] = df["ticker"].astype(str).str.upper().str.strip()
    df["fill_date"] = _coerce_date(df["fill_date"])
    df["settlement_date"] = _coerce_date(df["settlement_date"])

    # Side
    df["side"] = df["side"].apply(_normalize_side)

    # Quantity: your export may use negative quantities for sells
    df["qty_raw"] = pd.to_numeric(df["qty"], errors="coerce")
    df["qty"] = df["qty_raw"].abs()

    # Price
    df["fill_price"] = pd.to_numeric(df["fill_price"], errors="coerce")

    # Total amount (optional)
    df["total_amount"] = pd.to_numeric(df["total_amount"], errors="coerce")

    # Commission: default if missing
    if "commission" in df.columns:
        df["commission"] = pd.to_numeric(df["commission"], errors="coerce")
    df["commission_usd"] = df["commission"].fillna(DEFAULT_COMMISSION_USD)

    # Signed qty (BUY +, SELL -)
    df["signed_qty"] = np.where(df["side"].eq("BUY"), df["qty"], -df["qty"])

    # Add ingestion metadata
    df["source_file"] = csv_path.name
    df["ingested_at"] = dt.datetime.now(dt.timezone.utc)

    # Deterministic dedupe key: (fill_date, settlement_date, side, ticker, qty_abs, price)
    # Do NOT rely on total_amount because your sample has many zeros.
    key_parts = (
        df["fill_date"].astype(str)
        + "|"
        + df["settlement_date"].astype(str)
        + "|"
        + df["side"].astype(str)
        + "|"
        + df["ticker"].astype(str)
        + "|"
        + df["qty"].astype(str)
        + "|"
        + df["fill_price"].astype(str)
    )
    df["fill_key"] = key_parts.apply(_sha1)

    # Drop rows that cannot be used
    df = df.dropna(subset=["fill_date", "ticker", "qty", "fill_price", "side"]).copy()

    # Sort for cleanliness
    df = df.sort_values(["fill_date", "ticker", "side", "fill_price", "qty"]).reset_index(drop=True)

    return df


# ============================================================
# FUNCTION: LOAD HOLDINGS SNAPSHOT (OPTIONAL)
# ============================================================

def load_holdings_snapshot(csv_path: Path) -> pd.DataFrame:
    df = pd.read_csv(csv_path)

    # Best-effort normalization for Step 8.
    # We keep all columns, but try to standardize a few.
    rename_map = {}
    for c in df.columns:
        cl = c.strip().lower()
        if cl in {"symbol", "ticker"}:
            rename_map[c] = "ticker"
        elif cl in {"quantity", "qty", "shares", "position", "units"}:
            rename_map[c] = "shares"
        elif cl in {"avg cost", "average cost", "avg_cost", "cost", "book cost", "book_cost"}:
            rename_map[c] = "avg_cost"
        elif cl in {"market value", "market_value", "value"}:
            rename_map[c] = "market_value"
        elif cl in {"last", "last price", "last_price", "price"}:
            rename_map[c] = "last_price"

    if rename_map:
        df = df.rename(columns=rename_map)

    if "ticker" in df.columns:
        df["ticker"] = df["ticker"].astype(str).str.upper().str.strip()
        df["ticker"] = df["ticker"].str.replace(r":.*$", "", regex=True)

    if "shares" in df.columns:
        df["shares"] = pd.to_numeric(df["shares"], errors="coerce")

    # Add snapshot metadata
    df["snapshot_file"] = csv_path.name
    df["snapshot_at"] = dt.datetime.now(dt.timezone.utc)

    return df


# ============================================================
# FUNCTION: APPEND TO FILLS LEDGER (DEDUPED)
# ============================================================

def append_to_fills_ledger(df: pd.DataFrame) -> pd.DataFrame:
    TRADES_LOG.parent.mkdir(parents=True, exist_ok=True)

    if TRADES_LOG.exists():
        existing = pd.read_parquet(TRADES_LOG)
        merged = pd.concat([existing, df], ignore_index=True)
        merged = merged.drop_duplicates(subset=["fill_key"], keep="first")
    else:
        merged = df.drop_duplicates(subset=["fill_key"], keep="first").copy()

    merged = merged.sort_values(["fill_date", "ticker"]).reset_index(drop=True)
    merged.to_parquet(TRADES_LOG, index=False)
    return merged


# ============================================================
# MAIN INGEST
# ============================================================

def ingest(txn_csvs: Optional[Iterable[str]], holdings_csv: Optional[str]) -> None:
    txn_paths = []

    if txn_csvs:
        txn_paths = [Path(p) for p in txn_csvs]
    else:
        # Default: read all csvs in live_trades
        txn_paths = sorted(RAW_BROKER_DIR.glob("*.csv"))

    if not txn_paths:
        print("❌ No transaction CSV files found.")
        return

    frames = []
    for p in txn_paths:
        frames.append(load_and_normalize_txns(p))

    combined = pd.concat(frames, ignore_index=True)
    final = append_to_fills_ledger(combined)

    # Holdings snapshot (optional)
    if holdings_csv:
        hs = load_holdings_snapshot(Path(holdings_csv))
        HOLDINGS_SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
        hs.to_parquet(HOLDINGS_SNAPSHOT, index=False)
        print(f"✅ Holdings snapshot written: {HOLDINGS_SNAPSHOT}")

    print("==========================================")
    print("✅ Ingest complete.")
    print(f"Transaction CSV files processed: {len(txn_paths)}")
    print(f"Total fills in ledger (deduped): {len(final)}")
    print(f"Ledger path: {TRADES_LOG}")
    print("==========================================")


# ============================================================
# CLI
# ============================================================

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="HoneyDew Step 10a: ingest broker transactions to fills ledger")
    parser.add_argument("--txns-csv", action="append", help="Path(s) to broker TRANSACTIONS CSV(s)")
    parser.add_argument("--holdings-csv", type=str, default=None, help="Path to broker HOLDINGS CSV snapshot")
    args = parser.parse_args()

    ingest(args.txns_csv, args.holdings_csv)
