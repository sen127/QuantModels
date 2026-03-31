

#!/usr/bin/env python3
"""STEP 4: Market regime filter (don’t fight the tape)

Goal
- Produce a simple, robust market regime label for the current run date.
- Use free public data only.

Inputs (default)
- SPY daily OHLCV (proxy for US equity tape)
- Optional: VIX (volatility proxy)

Outputs
- step4_market_regime_<asof>.csv (single-row CSV)

Regime logic (v1)
- Trend score from SPY vs short/medium SMAs
- Vol score from VIX level and its short MA (if available)
- Final regime: BULL / NEUTRAL / BEAR

Notes
- This is intentionally simple and deterministic.
- Later you can add breadth, credit spreads, sector dispersion, etc.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd


@dataclass
class Params:
    out_dir: Path
    lookback_days: int
    source: str
    pause_sec: float
    verbose: bool

    spy_symbol: str
    vix_symbol: str

    sma_fast: int
    sma_slow: int
    vix_sma: int

    vix_high: float
    vix_low: float


def parse_args() -> Params:
    ap = argparse.ArgumentParser()

    ap.add_argument("--out-dir", type=str, required=True)
    ap.add_argument("--lookback-days", type=int, default=365)

    ap.add_argument(
        "--source",
        type=str,
        default="yahoo",
        choices=["yahoo"],
        help="Data source for market proxies.",
    )
    ap.add_argument("--pause-sec", type=float, default=0.0)
    ap.add_argument("--verbose", action="store_true")

    ap.add_argument("--spy", type=str, default="SPY")
    ap.add_argument("--vix", type=str, default="^VIX")

    ap.add_argument("--sma-fast", type=int, default=20)
    ap.add_argument("--sma-slow", type=int, default=50)
    ap.add_argument("--vix-sma", type=int, default=20)

    # crude but effective boundaries; tune later
    ap.add_argument("--vix-low", type=float, default=16.0)
    ap.add_argument("--vix-high", type=float, default=22.0)

    args = ap.parse_args()

    return Params(
        out_dir=Path(args.out_dir),
        lookback_days=int(args.lookback_days),
        source=str(args.source),
        pause_sec=float(args.pause_sec),
        verbose=bool(args.verbose),
        spy_symbol=str(args.spy),
        vix_symbol=str(args.vix),
        sma_fast=int(args.sma_fast),
        sma_slow=int(args.sma_slow),
        vix_sma=int(args.vix_sma),
        vix_high=float(args.vix_high),
        vix_low=float(args.vix_low),
    )


def _yahoo_download(symbol: str, lookback_days: int, pause_sec: float, verbose: bool) -> pd.DataFrame:
    """Download daily OHLCV via yfinance.

    Returns dataframe with columns: Open, High, Low, Close, Adj Close, Volume
    Index is DatetimeIndex.
    """
    import time

    try:
        import yfinance as yf
    except ImportError as e:
        raise ImportError(
            "yfinance is required for step4. Install with: pip install yfinance"
        ) from e

    period = "2y" if lookback_days >= 365 else "1y"

    if verbose:
        print(f"Downloading {symbol} from Yahoo (period={period})")

    df = yf.download(
        tickers=symbol,
        period=period,
        interval="1d",
        auto_adjust=False,
        progress=False,
        threads=False,
    )

    if pause_sec and pause_sec > 0:
        time.sleep(pause_sec)

    if df is None or df.empty:
        raise ValueError(f"No data returned for symbol {symbol}")

    # Normalize columns for single symbol
    if isinstance(df.columns, pd.MultiIndex):
        # yfinance can return multiindex for multiple symbols; we request one
        df.columns = [c[0] for c in df.columns]

    keep = [c for c in ["Open", "High", "Low", "Close", "Adj Close", "Volume"] if c in df.columns]
    df = df[keep].copy()

    # Keep only last N trading days, with padding
    df = df.tail(int(lookback_days) + 50)

    return df


def compute_regime(
    spy: pd.DataFrame,
    vix: Optional[pd.DataFrame],
    p: Params,
) -> dict:
    """Compute market regime metrics and label."""

    spy = spy.copy()
    spy = spy.dropna(subset=["Close"])

    spy_close = spy["Close"].astype(float)
    spy_ret_1d = spy_close.pct_change()

    sma_fast = spy_close.rolling(p.sma_fast).mean()
    sma_slow = spy_close.rolling(p.sma_slow).mean()

    last_date = spy_close.index.max()
    last_close = float(spy_close.loc[last_date])
    last_sma_fast = float(sma_fast.loc[last_date]) if not np.isnan(sma_fast.loc[last_date]) else np.nan
    last_sma_slow = float(sma_slow.loc[last_date]) if not np.isnan(sma_slow.loc[last_date]) else np.nan

    # Trend score
    trend_points = 0
    if np.isfinite(last_sma_fast) and last_close > last_sma_fast:
        trend_points += 1
    if np.isfinite(last_sma_slow) and last_close > last_sma_slow:
        trend_points += 1
    if np.isfinite(last_sma_fast) and np.isfinite(last_sma_slow) and last_sma_fast > last_sma_slow:
        trend_points += 1

    # Simple realized volatility proxy (SPY)
    vol20 = float(spy_ret_1d.rolling(20).std().iloc[-1]) if len(spy_ret_1d) >= 25 else np.nan

    # Volatility score from VIX if available
    vix_last = np.nan
    vix_ma = np.nan
    vol_points = 0

    if vix is not None and not vix.empty and "Close" in vix.columns:
        vix = vix.dropna(subset=["Close"]).copy()
        if not vix.empty:
            vix_last = float(vix["Close"].iloc[-1])
            vix_ma = float(vix["Close"].rolling(p.vix_sma).mean().iloc[-1])

            # High vol is bearish; low vol is bullish
            if np.isfinite(vix_last):
                if vix_last <= p.vix_low:
                    vol_points += 1
                elif vix_last >= p.vix_high:
                    vol_points -= 1

            # Rising vol is bearish
            if np.isfinite(vix_last) and np.isfinite(vix_ma) and vix_last > vix_ma:
                vol_points -= 1

    # Combine
    total_points = trend_points + vol_points

    if total_points >= 2:
        regime = "BULL"
    elif total_points <= -1:
        regime = "BEAR"
    else:
        regime = "NEUTRAL"

    return {
        "asof": last_date.strftime("%Y-%m-%d"),
        "spy_close": round(last_close, 6),
        "spy_sma_fast": round(last_sma_fast, 6) if np.isfinite(last_sma_fast) else np.nan,
        "spy_sma_slow": round(last_sma_slow, 6) if np.isfinite(last_sma_slow) else np.nan,
        "trend_points": int(trend_points),
        "vix_close": round(vix_last, 6) if np.isfinite(vix_last) else np.nan,
        "vix_sma": round(vix_ma, 6) if np.isfinite(vix_ma) else np.nan,
        "vol_points": int(vol_points),
        "spy_realized_vol20": round(vol20, 8) if np.isfinite(vol20) else np.nan,
        "total_points": int(total_points),
        "regime": regime,
    }


def main() -> int:
    p = parse_args()
    p.out_dir.mkdir(parents=True, exist_ok=True)

    # Download proxies
    if p.source == "yahoo":
        spy = _yahoo_download(p.spy_symbol, p.lookback_days, p.pause_sec, p.verbose)
        vix = None
        try:
            vix = _yahoo_download(p.vix_symbol, p.lookback_days, p.pause_sec, p.verbose)
        except Exception as e:
            if p.verbose:
                print(f"VIX download failed, continuing without VIX: {type(e).__name__}: {e}")
            vix = None
    else:
        raise ValueError(f"Unsupported source: {p.source}")

    out = compute_regime(spy=spy, vix=vix, p=p)

    asof = out["asof"]
    out_path = p.out_dir / f"step4_market_regime_{asof}.csv"
    pd.DataFrame([out]).to_csv(out_path, index=False)

    if p.verbose:
        print("Market regime summary:")
        for k, v in out.items():
            print(f"  {k}: {v}")
        print(f"Wrote: {out_path}")
    else:
        print(f"Regime: {out['regime']} (asof {asof})")
        print(f"Wrote: {out_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())