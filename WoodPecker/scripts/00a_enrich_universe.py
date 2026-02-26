#!/usr/bin/env python3
"""Enrich universe tickers with DuckDB-backed metadata.

Outputs:
- data/processed/universe/enriched_universe.parquet
- data/processed/universe/enriched_universe.csv
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

import pandas as pd

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from utilities.data_access.fundamentals import get_latest_fundamentals


OUT_DIR = Path("data/processed/universe")


def normalize_ticker(t: str) -> str:
    t = str(t or "").strip().upper()
    if t.startswith("$"):
        t = t[1:]
    return t.replace(".", "-")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--universe", required=True, help="Parquet with column: ticker")
    ap.add_argument("--threads", type=int, default=3, help="Deprecated compatibility arg (unused).")
    ap.add_argument("--sleep", type=float, default=0.02, help="Deprecated compatibility arg (unused).")
    args = ap.parse_args()
    _ = args.threads
    _ = args.sleep

    u = pd.read_parquet(args.universe)
    if "ticker" not in u.columns:
        raise ValueError("Input universe parquet must include 'ticker'")
    tickers = sorted({normalize_ticker(x) for x in u["ticker"].tolist() if str(x or "").strip()})

    fund = get_latest_fundamentals(tickers)
    if fund is None or fund.empty:
        meta = pd.DataFrame(
            [{"ticker": t, "marketCap": None, "quoteType": None, "status": "missing_db"} for t in tickers]
        )
    else:
        d = fund.copy()
        d["ticker"] = d["ticker"].astype(str).map(normalize_ticker)
        d["marketCap"] = pd.to_numeric(d.get("market_cap"), errors="coerce")
        d["quoteType"] = "EQUITY"
        d["status"] = "ok"
        meta = pd.DataFrame({"ticker": tickers}).merge(
            d[["ticker", "marketCap", "quoteType", "status"]],
            on="ticker",
            how="left",
        )
        meta["status"] = meta["status"].fillna("missing_db")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_pq = OUT_DIR / "enriched_universe.parquet"
    out_csv = OUT_DIR / "enriched_universe.csv"
    meta.to_parquet(out_pq, index=False)
    meta.to_csv(out_csv, index=False)

    print("done:", out_pq)
    print("rows:", len(meta), "unique tickers:", meta["ticker"].nunique())
    if "quoteType" in meta.columns:
        print("quoteType counts:\n", meta["quoteType"].value_counts(dropna=False).head(10))
    if "marketCap" in meta.columns:
        print("marketCap nulls:", int(meta["marketCap"].isna().sum()))


if __name__ == "__main__":
    main()
