#!/usr/bin/env python3
from __future__ import annotations

import datetime as dt
from pathlib import Path
import sys

import pandas as pd

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from utilities.data_access.ohlcv_daily import get_ohlcv_daily


OUT_PATH = Path("data/processed/features/beta.parquet")
UNIVERSE_PATHS = [
    Path("data/processed/universe/universe.parquet"),
    Path("data/processed/universe/universe_candidates.parquet"),
]


def _load_universe_tickers() -> list[str]:
    for path in UNIVERSE_PATHS:
        if not path.exists():
            continue
        try:
            df = pd.read_parquet(path, columns=["ticker"])
        except Exception:
            continue
        if df is None or df.empty:
            continue
        out = (
            df["ticker"]
            .astype(str)
            .str.upper()
            .str.strip()
            .replace({"": pd.NA, "NONE": pd.NA, "NAN": pd.NA})
            .dropna()
            .drop_duplicates()
            .tolist()
        )
        if out:
            return out
    return []


def _compute_beta(group: pd.DataFrame, market: pd.DataFrame) -> pd.DataFrame:
    df = group.copy()
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df = df.dropna(subset=["date"]).sort_values("date")
    df = df.merge(market, on="date", how="left")
    df["ret"] = pd.to_numeric(df["close"], errors="coerce").pct_change()
    df["beta60"] = df["ret"].rolling(60).cov(df["mkt_ret"]) / df["mkt_ret"].rolling(60).var()
    df["beta20"] = df["ret"].rolling(20).cov(df["mkt_ret"]) / df["mkt_ret"].rolling(20).var()
    df["beta_roc"] = df["beta60"] - df["beta60"].shift(20)
    return df[["date", "beta60", "beta20", "beta_roc"]]


def main() -> None:
    tickers = _load_universe_tickers()
    if not tickers:
        raise SystemExit("No universe parquet found under data/processed/universe/*.parquet")
    if "QQQ" not in tickers:
        tickers.append("QQQ")

    end_date = dt.date.today()
    start_date = end_date - dt.timedelta(days=500)

    raw = get_ohlcv_daily(
        tickers,
        start_date=start_date,
        end_date=end_date,
        source_order_override=["db"],
    )
    if raw is None or raw.empty:
        raise SystemExit("No OHLCV rows returned from DB accessor for WoodPecker beta build.")

    raw = raw.copy()
    raw["ticker"] = raw["ticker"].astype(str).str.upper().str.strip()
    raw["date"] = pd.to_datetime(raw["date"], errors="coerce")
    raw = raw.dropna(subset=["ticker", "date", "close"])

    q = raw.loc[raw["ticker"].eq("QQQ"), ["date", "close"]].sort_values("date")
    if q.empty:
        raise SystemExit("Missing QQQ OHLCV in DB for beta build.")
    q["mkt_ret"] = pd.to_numeric(q["close"], errors="coerce").pct_change()
    market = q[["date", "mkt_ret"]]

    results: list[pd.DataFrame] = []
    for ticker, grp in raw.groupby("ticker", sort=False):
        if ticker == "QQQ":
            continue
        out = _compute_beta(grp[["date", "close"]], market)
        if out.empty:
            continue
        out = out.copy()
        out["ticker"] = ticker
        out = out[["ticker", "date", "beta60", "beta20", "beta_roc"]]
        results.append(out)

    if results:
        final = pd.concat(results, ignore_index=True, sort=False)
    else:
        final = pd.DataFrame(columns=["ticker", "date", "beta60", "beta20", "beta_roc"])

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    final.to_parquet(OUT_PATH, index=False)
    final.to_csv(OUT_PATH.with_suffix(".csv"), index=False)
    print("done:", OUT_PATH, "rows:", len(final))


if __name__ == "__main__":
    main()
