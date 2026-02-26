#!/usr/bin/env python3
"""03b_scoring_ranking.py

Build a regime-aware beta scoring and ranking table from 03a output.
Market proxy is loaded via DB accessor (QQQ daily OHLCV).
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
import sys

import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from utilities.data_access.ohlcv_daily import get_ohlcv_daily


BETA_PATH = Path("data/processed/features/beta.parquet")
OUT_PATH = Path("data/processed/features/beta_scores.parquet")


def _zscore(s: pd.Series) -> pd.Series:
    s = pd.to_numeric(s, errors="coerce")
    mu = s.mean(skipna=True)
    sd = s.std(skipna=True)
    if not np.isfinite(sd) or sd == 0:
        return pd.Series(np.nan, index=s.index)
    return (s - mu) / sd


def load_market_regime() -> pd.DataFrame:
    end_date = dt.date.today()
    start_date = end_date - dt.timedelta(days=500)
    raw = get_ohlcv_daily(
        ["QQQ"],
        start_date=start_date,
        end_date=end_date,
        source_order_override=["db"],
    )
    if raw is None or raw.empty:
        raise FileNotFoundError("Missing market proxy in DB accessor for QQQ.")

    q = raw.copy()
    q["date"] = pd.to_datetime(q["date"], utc=True, errors="coerce").dt.normalize()
    q["close"] = pd.to_numeric(q["close"], errors="coerce")
    q = q.dropna(subset=["date", "close"]).sort_values("date")

    q["mkt_ret"] = q["close"].pct_change()
    q["mkt_ret_20d"] = (1.0 + q["mkt_ret"]).rolling(20).apply(np.prod, raw=True) - 1.0
    q["mkt_ret_60d"] = (1.0 + q["mkt_ret"]).rolling(60).apply(np.prod, raw=True) - 1.0
    q["mkt_vol_20d"] = q["mkt_ret"].rolling(20).std()

    bull = q["mkt_ret_60d"] > 0.05
    bear = q["mkt_ret_60d"] < -0.05
    q["regime"] = np.select([bull, bear], ["bull", "bear"], default="neutral")
    return q[["date", "mkt_ret_20d", "mkt_ret_60d", "mkt_vol_20d", "regime"]]


def load_beta_snapshot() -> pd.DataFrame:
    if not BETA_PATH.exists():
        raise FileNotFoundError(f"Missing beta file: {BETA_PATH}")
    df = pd.read_parquet(BETA_PATH)
    need = {"ticker", "date", "beta60", "beta20", "beta_roc"}
    missing = sorted(list(need - set(df.columns)))
    if missing:
        raise ValueError(f"beta.parquet missing columns: {missing}")

    df = df.copy()
    df["date"] = pd.to_datetime(df["date"], utc=True, errors="coerce").dt.normalize()
    df = df.dropna(subset=["ticker", "date"])
    idx = df.groupby("ticker")["date"].idxmax()
    snap = df.loc[idx].copy().dropna(subset=["beta60", "beta20"])
    snap["ticker"] = snap["ticker"].astype(str)
    for c in ["beta60", "beta20", "beta_roc"]:
        snap[c] = pd.to_numeric(snap[c], errors="coerce")
    return snap[["ticker", "date", "beta60", "beta20", "beta_roc"]]


def label_bucket(beta60: float, beta_roc: float) -> str:
    if not np.isfinite(beta60) or not np.isfinite(beta_roc):
        return "unknown"
    level = "high" if beta60 >= 1.2 else "low" if beta60 <= 0.8 else "mid"
    trend = "rising" if beta_roc > 0 else "falling" if beta_roc < 0 else "flat"
    return f"{level}_beta_{trend}"


def compute_scores(snap: pd.DataFrame, mkt: pd.DataFrame) -> pd.DataFrame:
    out = snap.merge(mkt, on="date", how="left")
    out["z_beta_level"] = _zscore(out["beta60"])
    out["z_beta_trend"] = _zscore(out["beta_roc"])
    out["score_long"] = np.nan
    out["score_short"] = np.nan

    bull = out["regime"] == "bull"
    bear = out["regime"] == "bear"
    neutral = out["regime"] == "neutral"

    out.loc[bull, "score_long"] = 0.6 * out.loc[bull, "z_beta_trend"] + 0.4 * out.loc[bull, "z_beta_level"]
    out.loc[bull, "score_short"] = -out.loc[bull, "score_long"]

    out.loc[bear, "score_long"] = -0.6 * out.loc[bear, "z_beta_trend"] - 0.4 * out.loc[bear, "z_beta_level"]
    out.loc[bear, "score_short"] = -out.loc[bear, "score_long"]

    out.loc[neutral, "score_long"] = -0.6 * out.loc[neutral, "z_beta_trend"].abs() - 0.4 * out.loc[neutral, "z_beta_level"].abs()
    out.loc[neutral, "score_short"] = 0.6 * out.loc[neutral, "z_beta_trend"].abs() + 0.4 * out.loc[neutral, "z_beta_level"].abs()

    out["bucket"] = [label_bucket(b, r) for b, r in zip(out["beta60"].values, out["beta_roc"].values)]
    out = out.sort_values(["score_long", "ticker"], ascending=[False, True])
    out["rank_long"] = np.arange(1, len(out) + 1)
    out = out.sort_values(["score_short", "ticker"], ascending=[False, True])
    out["rank_short"] = np.arange(1, len(out) + 1)

    cols = [
        "ticker",
        "date",
        "regime",
        "mkt_ret_20d",
        "mkt_ret_60d",
        "mkt_vol_20d",
        "beta60",
        "beta20",
        "beta_roc",
        "z_beta_level",
        "z_beta_trend",
        "score_long",
        "rank_long",
        "score_short",
        "rank_short",
        "bucket",
    ]
    for c in cols:
        if c not in out.columns:
            out[c] = np.nan
    return out[cols].sort_values(["rank_long"]).reset_index(drop=True)


def main() -> None:
    mkt = load_market_regime()
    snap = load_beta_snapshot()
    scored = compute_scores(snap, mkt)

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    scored.to_parquet(OUT_PATH, index=False)
    scored.to_csv(OUT_PATH.with_suffix(".csv"), index=False)
    print("done:", str(OUT_PATH))
    print("rows:", len(scored), "unique tickers:", scored["ticker"].nunique())
    if len(scored) > 0:
        print("date:", str(scored["date"].max().date()), "regime:", scored["regime"].iloc[0])


if __name__ == "__main__":
    main()
