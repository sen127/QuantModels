#!/usr/bin/env python3
"""HoneyDew Step 10: Post-trade analytics -> institutional style XLSX reports.

Inputs (Parquet):
- data/trades/broker_fills_log.parquet      (broker fills / transactions)
- data/signals/step5b_enriched_history.parquet   (Step 5 signal ledger)

Outputs (XLSX):
- data/results/reports/<MODE>/HoneyDew_<MODE>_<PERIOD>_<ASOF>.xlsx

Design goals:
- Robust to missing optional columns (does not crash, degrades gracefully)
- Month-to-date (MTD) and completed-month generation
- Quarterly generation
- Heatmap, rolling Sharpe/vol, underwater (drawdown) chart
- Basic factor attribution vs SPY/QQQ/IWM
- Optional lane/regime grouping by enriching executed trades using Step 5 ledger

NOTE:
This script does not change any Step 5 ranking or scoring logic. It only reads outputs.
"""

from __future__ import annotations

import argparse
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd
import yfinance as yf
from scipy import stats


# -------------------------
# Config
# -------------------------

PROJECT_ROOT = Path(__file__).resolve().parents[1]  # HoneyDew/
DEFAULT_FILLS_PARQUET = PROJECT_ROOT / "data" / "trades" / "broker_fills_log.parquet"
DEFAULT_SIGNALS_PARQUET = PROJECT_ROOT / "data" / "signals" / "step5b_enriched_history.parquet"
DEFAULT_REPORT_DIR = PROJECT_ROOT / "data" / "results" / "reports"

TRADING_DAYS_PER_YEAR = 252


# -------------------------
# Helpers
# -------------------------

@dataclass
class NormalizedFills:
    df: pd.DataFrame
    date_col: str = "date"
    ticker_col: str = "ticker"
    qty_col: str = "qty"
    price_col: str = "price"
    side_col: str = "side"  # BUY/SELL


def _ensure_dir(p: Path) -> None:
    p.mkdir(parents=True, exist_ok=True)


def _to_datetime_series(s: pd.Series) -> pd.Series:
    return pd.to_datetime(s, errors="coerce", utc=False).dt.tz_localize(None)


def _pick_first_existing(cols: Iterable[str], df: pd.DataFrame) -> Optional[str]:
    for c in cols:
        if c in df.columns:
            return c
    return None


def normalize_broker_fills(raw: pd.DataFrame) -> NormalizedFills:
    """Normalize common broker export schemas into: date,ticker,qty,price,side.

    Required:
    - a date-like column
    - ticker/symbol
    - quantity
    - price
    - side/action (BUY/SELL)

    If your broker uses different names, add them to the candidate lists below.
    """

    df = raw.copy()

    date_col = _pick_first_existing(
        [
            "date",
            "fill_date",
            "trade_date",
            "filled_at",
            "fill_time",
            "timestamp",
            "execution_time",
            "time",
        ],
        df,
    )
    ticker_col = _pick_first_existing(["ticker", "symbol", "instrument", "secid"], df)
    qty_col = _pick_first_existing(["qty", "quantity", "shares", "filled_qty", "executed_qty"], df)
    price_col = _pick_first_existing(["price", "fill_price", "fillPrice", "executed_price", "avg_price"], df)
    side_col = _pick_first_existing(["side", "action", "buy_sell", "type"], df)
    amount_col = _pick_first_existing(
        [
            "total_amount",
            "amount",
            "net_amount",
            "trade_amount",
            "cash_amount",
            "consideration",
            "proceeds",
        ],
        df,
    )
    commission_col = _pick_first_existing(
        [
            "commission_usd",
            "commission",
            "fees",
            "fee",
            "commissions",
        ],
        df,
    )

    missing = [
        ("date", date_col),
        ("ticker", ticker_col),
        ("qty", qty_col),
        ("price", price_col),
        ("side", side_col),
    ]
    missing = [k for k, v in missing if v is None]
    if missing:
        raise ValueError(
            "Broker fills parquet is missing required columns. Missing: "
            + ", ".join(missing)
            + ".\nDetected columns: "
            + ", ".join(map(str, df.columns.tolist()))
        )

    out = pd.DataFrame(
        {
            "date": _to_datetime_series(df[date_col]),
            "ticker": df[ticker_col].astype(str).str.upper().str.strip(),
            "qty": pd.to_numeric(df[qty_col], errors="coerce"),
            "price": pd.to_numeric(df[price_col], errors="coerce"),
            "side": df[side_col].astype(str).str.upper().str.strip(),
            "total_amount": pd.to_numeric(df[amount_col], errors="coerce") if amount_col else np.nan,
            "commission": pd.to_numeric(df[commission_col], errors="coerce") if commission_col else 0.0,
        }
    )

    out = out.dropna(subset=["date", "ticker", "qty", "price", "side"])

    # ---- commission standardization ----
    out["commission"] = pd.to_numeric(out["commission"], errors="coerce").fillna(0.0)
    if "commission_usd" in df.columns:
        out["commission_usd"] = pd.to_numeric(df["commission_usd"], errors="coerce").fillna(0.0)
    else:
        out["commission_usd"] = out["commission"].astype(float)

    # Normalize side
    # Accept: BUY/SELL, B/S, BOT/SOLD
    out["side"] = (
        out["side"]
        .replace({"B": "BUY", "S": "SELL", "BOT": "BUY", "SOLD": "SELL"})
        .str.replace(" ", "", regex=False)
    )
    out = out[out["side"].isin(["BUY", "SELL"])]

    # Ensure qty is signed as trade direction (BUY positive, SELL negative)
    out["signed_qty"] = np.where(out["side"].eq("BUY"), out["qty"], -out["qty"])

    # cash_flow convention we enforce:
    #   BUY  -> negative cash impact
    #   SELL -> positive cash impact
    # We compute a model cash flow from signed_qty and price, and only trust broker total_amount
    # if it matches the expected sign (some brokers export flipped signs).
    implied_cash = -out["signed_qty"] * out["price"]

    broker_amt = out["total_amount"]
    broker_ok = broker_amt.notna() & (broker_amt.abs() > 1e-9)

    # Expected sign from implied_cash: BUY -> negative, SELL -> positive
    same_sign = np.sign(broker_amt.fillna(0.0)) == np.sign(implied_cash.fillna(0.0))

    # Use broker amount only when it is present and sign-consistent; otherwise use implied.
    out["cash_flow"] = np.where(broker_ok & same_sign, broker_amt, implied_cash)

    # Apply commission as additional cash outflow (always reduces cash).
    out["commission"] = out["commission"].fillna(0.0)
    out["cash_flow"] = out["cash_flow"] - out["commission"]

    # Sort
    out = out.sort_values(["date", "ticker"]).reset_index(drop=True)

    return NormalizedFills(df=out)


def load_signals(path: Path) -> Optional[pd.DataFrame]:
    if not path.exists():
        return None
    s = pd.read_parquet(path)
    if s.empty:
        return None

    # Expected-ish Step5 ledger fields (we only require ticker+signal_date)
    ticker_col = _pick_first_existing(["ticker", "symbol"], s)
    sig_date_col = _pick_first_existing(["signal_date", "run_date", "asof_date", "date", "last_date"], s)

    if ticker_col is None or sig_date_col is None:
        return None

    out = s.copy()
    out["ticker"] = out[ticker_col].astype(str).str.upper().str.strip()
    out["signal_date"] = _to_datetime_series(out[sig_date_col])

    # Optional enrich fields
    for c in ["lane", "entry_regime", "watch_score", "entry_direction", "action_tier", "action_rank"]:
        if c not in out.columns:
            out[c] = np.nan

    out = out.dropna(subset=["ticker", "signal_date"])
    return out


def _business_days_between(a: pd.Timestamp, b: pd.Timestamp) -> int:
    # counts business days from a to b (a<=b). If a>b returns negative.
    if pd.isna(a) or pd.isna(b):
        return 10**9
    if a > b:
        return -_business_days_between(b, a)
    return int(np.busday_count(a.date(), (b + pd.Timedelta(days=1)).date()))


def enrich_fills_with_signals(
    fills: pd.DataFrame,
    signals: Optional[pd.DataFrame],
    max_bdays_lookback: int = 10,
) -> pd.DataFrame:
    """Attach lane/regime fields to each fill using nearest prior signal.

    Match logic (simple, deterministic):
    - same ticker
    - signal_date <= fill_date
    - choose the most recent signal within max_bdays_lookback
    - if tie, choose highest watch_score

    This is good enough for reporting and avoids overfitting.
    """

    if signals is None or signals.empty:
        out = fills.copy()
        out["signal_date"] = pd.NaT
        out["lane"] = np.nan
        out["entry_regime"] = np.nan
        out["watch_score"] = np.nan
        out["action_tier"] = np.nan
        return out

    s = signals[["ticker", "signal_date", "lane", "entry_regime", "watch_score", "action_tier"]].copy()
    s["watch_score"] = pd.to_numeric(s["watch_score"], errors="coerce")

    out_rows = []
    by_ticker: Dict[str, pd.DataFrame] = {k: g.sort_values("signal_date") for k, g in s.groupby("ticker")}

    for r in fills.itertuples(index=False):
        t = r.ticker
        d = r.date
        if t not in by_ticker:
            out_rows.append((pd.NaT, np.nan, np.nan, np.nan, np.nan))
            continue

        g = by_ticker[t]
        g = g[g["signal_date"] <= d]
        if g.empty:
            out_rows.append((pd.NaT, np.nan, np.nan, np.nan, np.nan))
            continue

        # keep only within lookback
        g = g.assign(bdays=(d - g["signal_date"]).dt.days)
        g = g[g["bdays"] >= 0]

        # approximate bdays with calendar days cap; then refine with busday_count for the few candidates
        g = g[g["bdays"] <= max_bdays_lookback * 2]
        if g.empty:
            out_rows.append((pd.NaT, np.nan, np.nan, np.nan, np.nan))
            continue

        g = g.copy()
        g["bdays_exact"] = g["signal_date"].apply(lambda x: _business_days_between(x, d))
        g = g[g["bdays_exact"] <= max_bdays_lookback]
        if g.empty:
            out_rows.append((pd.NaT, np.nan, np.nan, np.nan, np.nan))
            continue

        # best = most recent, then higher watch_score
        g = g.sort_values(["signal_date", "watch_score"], ascending=[False, False])
        best = g.iloc[0]
        out_rows.append(
            (
                best["signal_date"],
                best["lane"],
                best["entry_regime"],
                best["watch_score"],
                best["action_tier"],
            )
        )

    out = fills.copy()
    out[["signal_date", "lane", "entry_regime", "watch_score", "action_tier"]] = pd.DataFrame(
        out_rows, columns=["signal_date", "lane", "entry_regime", "watch_score", "action_tier"]
    )
    return out


def _load_close_from_cache(
    ticker: str,
    start: pd.Timestamp,
    end: pd.Timestamp,
    cache_dir: Optional[Path],
) -> Optional[pd.Series]:
    """Try to load daily close prices for a ticker from an OHLCV cache directory.

    This is intentionally tolerant to different cache naming conventions.
    Expected columns: a date-like column and a close-like column.
    Returns a Series indexed by date (tz-naive) of close prices.
    """

    if cache_dir is None:
        return None

    try:
        cache_dir = Path(cache_dir)
    except Exception:
        return None

    if not cache_dir.exists():
        return None

    t = str(ticker).upper().strip()

    # Search a few common patterns, including nested dirs.
    patterns = [
        f"{t}*.parquet",
        f"{t}*.pq",
        f"{t}*.csv",
        f"{t.lower()}*.parquet",
        f"{t.lower()}*.pq",
        f"{t.lower()}*.csv",
    ]

    candidates: List[Path] = []
    for pat in patterns:
        candidates.extend(list(cache_dir.glob(pat)))
        candidates.extend(list(cache_dir.glob(f"**/{pat}")))

    if not candidates:
        return None

    # Prefer most recently modified file
    candidates = sorted(candidates, key=lambda p: p.stat().st_mtime, reverse=True)

    def _read_one(p: Path) -> Optional[pd.Series]:
        try:
            if p.suffix.lower() in {".parquet", ".pq"}:
                df = pd.read_parquet(p)
            else:
                df = pd.read_csv(p)
        except Exception:
            return None

        if df is None or df.empty:
            return None

        cols = {c.lower(): c for c in df.columns}
        date_c = None
        for k in ["date", "datetime", "timestamp", "time"]:
            if k in cols:
                date_c = cols[k]
                break

        close_c = None
        for k in ["close", "adj_close", "adjclose", "close_price", "px_close", "last_close"]:
            if k in cols:
                close_c = cols[k]
                break

        if date_c is None or close_c is None:
            return None

        s = pd.to_datetime(df[date_c], errors="coerce").dt.tz_localize(None)
        v = pd.to_numeric(df[close_c], errors="coerce")
        out = pd.Series(v.values, index=s)
        out = out.dropna()
        if out.empty:
            return None

        out = out.sort_index()
        out = out[(out.index >= start) & (out.index <= end)]
        if out.empty:
            return None
        return out

    for p in candidates[:20]:
        s = _read_one(p)
        if s is not None and not s.empty:
            return s

    return None

def build_daily_mtm(
    fills: pd.DataFrame,
    start: Optional[pd.Timestamp] = None,
    end: Optional[pd.Timestamp] = None,
    initial_cash: float = 100000.0,
    cache_dir: Optional[Path] = None,
) -> pd.DataFrame:
    """Daily mark-to-market equity based on fills and daily close prices.

    Assumptions:
    - signed_qty updates position shares
    - cash decreases by BUY notional and increases by SELL notional
    - equity = cash + sum(position_shares * close)

    Requirements:
    fills must have: date, ticker, signed_qty, price
    """

    if fills.empty:
        raise ValueError("No fills found. broker_fills_log.parquet is empty after normalization.")

    f = fills.copy()
    f["date"] = _to_datetime_series(f["date"])  # ensure
    f = f.dropna(subset=["date", "ticker", "signed_qty", "price"]).copy()

    if start is None:
        start = f["date"].min().normalize()
    if end is None:
        end = pd.Timestamp.today().normalize()

    tickers = sorted(f["ticker"].unique().tolist())

    # Cache-first close data
    close_parts: Dict[str, pd.Series] = {}
    missing: List[str] = []
    cache_start = start - pd.Timedelta(days=10)
    cache_end = end + pd.Timedelta(days=2)

    for t in tickers:
        s_close = _load_close_from_cache(t, cache_start, cache_end, cache_dir)
        if s_close is None or s_close.empty:
            missing.append(t)
        else:
            close_parts[t] = s_close

    # Fallback to yfinance for any missing tickers
    if missing:
        px = yf.download(
            tickers=missing,
            start=cache_start,
            end=cache_end,
            auto_adjust=True,
            progress=False,
        )

        if px is None or px.empty:
            raise ValueError(
                "No price data available for MTM (cache miss + yfinance empty). Check tickers and connectivity."
            )

        if isinstance(px.columns, pd.MultiIndex):
            yf_close = px["Close"].copy()
        else:
            yf_close = px[["Close"]].rename(columns={"Close": missing[0]})

        yf_close.index = pd.to_datetime(yf_close.index).tz_localize(None)

        for t in missing:
            if t in yf_close.columns:
                s = yf_close[t].dropna()
                if not s.empty:
                    close_parts[t] = s

    if not close_parts:
        raise ValueError("No close prices available for MTM after cache/yfinance attempts.")

    close = pd.DataFrame(close_parts)
    close.index = pd.to_datetime(close.index).tz_localize(None)
    close = close.sort_index()

    # calendar over close index
    cal = close.index[(close.index >= start) & (close.index <= end)]
    close = close.reindex(cal).ffill()

    # aggregate fills by day,ticker
    f["day"] = f["date"].dt.normalize()
    daily = f.groupby(["day", "ticker"], as_index=False).agg(
        signed_qty=("signed_qty", "sum"),
        cash_flow=("cash_flow", "sum"),
    )

    # build positions and cash path
    pos = pd.DataFrame(index=cal, columns=tickers, data=0.0)
    cash = pd.Series(index=cal, data=initial_cash, dtype=float)

    running_pos = {t: 0.0 for t in tickers}
    running_cash = float(initial_cash)

    daily_by_day = {d: g for d, g in daily.groupby("day")}

    for d in cal:
        if d in daily_by_day:
            g = daily_by_day[d]
            for row in g.itertuples(index=False):
                running_pos[row.ticker] += float(row.signed_qty)
                running_cash += float(row.cash_flow)
        for t in tickers:
            pos.at[d, t] = running_pos[t]
        cash.at[d] = running_cash

    # equity
    mkt_value = (pos * close).sum(axis=1)
    equity = cash + mkt_value
    returns = equity.pct_change().fillna(0.0)

    out = pd.DataFrame(
        {
            "equity": equity,
            "daily_return": returns,
            "cash": cash,
            "market_value": mkt_value,
        },
        index=cal,
    )

    # HWM + drawdown
    out["hwm"] = out["equity"].cummax()
    out["drawdown_pct"] = out["equity"] / out["hwm"] - 1.0

    return out


def annualized_return(daily_returns: pd.Series) -> float:
    if daily_returns.empty:
        return 0.0
    eq = (1.0 + daily_returns).cumprod()
    days = len(eq)
    if days <= 1:
        return 0.0
    years = days / TRADING_DAYS_PER_YEAR
    return float(eq.iloc[-1] ** (1.0 / years) - 1.0) if years > 0 else 0.0


def annualized_vol(daily_returns: pd.Series) -> float:
    v = float(daily_returns.std(ddof=0))
    return v * float(np.sqrt(TRADING_DAYS_PER_YEAR))


def sharpe_ratio(daily_returns: pd.Series, rf_annual: float = 0.0) -> float:
    if daily_returns.empty:
        return 0.0
    mu = float(daily_returns.mean()) * TRADING_DAYS_PER_YEAR
    vol = annualized_vol(daily_returns)
    if vol == 0:
        return 0.0
    return (mu - rf_annual) / vol


def sortino_ratio(daily_returns: pd.Series, rf_annual: float = 0.0) -> float:
    if daily_returns.empty:
        return 0.0
    mu = float(daily_returns.mean()) * TRADING_DAYS_PER_YEAR
    downside = daily_returns[daily_returns < 0]
    dd = float(downside.std(ddof=0)) * float(np.sqrt(TRADING_DAYS_PER_YEAR))
    if dd == 0:
        return 0.0
    return (mu - rf_annual) / dd


def max_drawdown(drawdown_pct: pd.Series) -> float:
    if drawdown_pct.empty:
        return 0.0
    return float(drawdown_pct.min())


def calmar_ratio(daily_returns: pd.Series, drawdown_pct: pd.Series) -> float:
    cagr = annualized_return(daily_returns)
    mdd = abs(max_drawdown(drawdown_pct))
    return float(cagr / mdd) if mdd > 0 else 0.0


def monthly_returns(daily_returns: pd.Series) -> pd.Series:
    if daily_returns.empty:
        return pd.Series(dtype=float)
    r = (1.0 + daily_returns).resample("ME").prod() - 1.0
    r.index = r.index.to_period("M").to_timestamp()
    return r


def returns_heatmap_table(monthly: pd.Series) -> pd.DataFrame:
    if monthly.empty:
        return pd.DataFrame()

    df = monthly.to_frame("ret")
    df["year"] = df.index.year
    df["month"] = df.index.month

    pivot = df.pivot_table(index="year", columns="month", values="ret", aggfunc="sum")
    # add YTD
    ytd = df.groupby("year")["ret"].apply(lambda x: (1.0 + x).prod() - 1.0)
    pivot["YTD"] = ytd

    # month labels
    month_map = {1: "Jan", 2: "Feb", 3: "Mar", 4: "Apr", 5: "May", 6: "Jun", 7: "Jul", 8: "Aug", 9: "Sep", 10: "Oct", 11: "Nov", 12: "Dec"}
    pivot = pivot.rename(columns=month_map)

    # ensure month order
    ordered = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec", "YTD"]
    pivot = pivot.reindex(columns=[c for c in ordered if c in pivot.columns])

    return pivot


def rolling_metrics(daily_returns: pd.Series, window: int = 63) -> pd.DataFrame:
    if daily_returns.empty:
        return pd.DataFrame()

    mu = daily_returns.rolling(window).mean() * TRADING_DAYS_PER_YEAR
    vol = daily_returns.rolling(window).std(ddof=0) * np.sqrt(TRADING_DAYS_PER_YEAR)
    sharpe = mu / vol.replace(0, np.nan)

    return pd.DataFrame(
        {
            f"roll_{window}d_vol": vol,
            f"roll_{window}d_sharpe": sharpe,
        },
        index=daily_returns.index,
    )


def factor_attribution(daily_returns: pd.Series, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    """Compute alpha/beta vs SPY/QQQ/IWM using daily returns regression."""

    if daily_returns.empty:
        return pd.DataFrame()

    tickers = ["SPY", "QQQ", "IWM"]
    px = yf.download(tickers=tickers, start=start - pd.Timedelta(days=10), end=end + pd.Timedelta(days=2), auto_adjust=True, progress=False)
    if px is None or px.empty:
        return pd.DataFrame()

    if isinstance(px.columns, pd.MultiIndex):
        close = px["Close"].copy()
    else:
        close = px[["Close"]].rename(columns={"Close": tickers[0]})

    close.index = pd.to_datetime(close.index).tz_localize(None)
    mkt_ret = close.pct_change().reindex(daily_returns.index).dropna(how="all")

    y = daily_returns.reindex(mkt_ret.index).astype(float)

    rows = []
    for t in tickers:
        if t not in mkt_ret.columns:
            continue
        x = mkt_ret[t]
        df = pd.concat([x, y], axis=1).dropna()
        if len(df) < 30:
            continue
        slope, intercept, r_val, p_val, stderr = stats.linregress(df[t].values, df["daily_return"].values)
        # annualize alpha from daily intercept
        alpha_ann = float(intercept) * TRADING_DAYS_PER_YEAR
        rows.append(
            {
                "factor": t,
                "beta": float(slope),
                "alpha_annual": alpha_ann,
                "r": float(r_val),
                "p": float(p_val),
                "stderr": float(stderr),
            }
        )

    return pd.DataFrame(rows)


def write_xlsx_report(
    out_path: Path,
    mtm: pd.DataFrame,
    monthly: pd.Series,
    heatmap: pd.DataFrame,
    rolling: pd.DataFrame,
    attribution: pd.DataFrame,
    fills_enriched: pd.DataFrame,
    asof: pd.Timestamp,
    label: str,
    total_commission_usd_all: float,
    commission_mtd_usd: Optional[float],
) -> None:
    """Create XLSX with 7 tabs."""

    _ensure_dir(out_path.parent)

    # KPI calc
    r = mtm["daily_return"].astype(float)
    cagr = annualized_return(r)
    vol = annualized_vol(r)
    shrp = sharpe_ratio(r)
    srt = sortino_ratio(r)
    mdd = max_drawdown(mtm["drawdown_pct"])
    cal = calmar_ratio(r, mtm["drawdown_pct"])

    # Summary DF
    summary = pd.DataFrame(
        {
            "metric": [
                "As of",
                "CAGR",
                "Annualized Vol",
                "Sharpe",
                "Sortino",
                "Max Drawdown",
                "Calmar",
                "Total Return",
            ],
            "value": [
                asof.strftime("%Y-%m-%d"),
                cagr,
                vol,
                shrp,
                srt,
                mdd,
                cal,
                float(mtm["equity"].iloc[-1] / mtm["equity"].iloc[0] - 1.0),
            ],
        }
    )

    with pd.ExcelWriter(out_path, engine="xlsxwriter") as writer:
        wb = writer.book

        # Formats
        fmt_pct = wb.add_format({"num_format": "0.00%"})
        fmt_num = wb.add_format({"num_format": "0.00"})
        fmt_money = wb.add_format({"num_format": "$#,##0"})
        fmt_date = wb.add_format({"num_format": "yyyy-mm-dd"})
        fmt_hdr = wb.add_format({"bold": True})

        # TAB 1: Executive Summary
        sheet1 = "Executive"
        summary.to_excel(writer, sheet_name=sheet1, index=False)
        ws1 = writer.sheets[sheet1]
        ws1.set_column(0, 0, 22)
        ws1.set_column(1, 1, 18)
        ws1.write(0, 3, f"HoneyDew {label}", fmt_hdr)

        # Equity curve table for chart
        eq_tbl = mtm[["equity"]].copy()
        eq_tbl.index.name = "date"
        eq_tbl.reset_index().to_excel(writer, sheet_name=sheet1, startrow=12, startcol=0, index=False)

        # Equity curve chart
        chart_eq = wb.add_chart({"type": "line"})
        n = len(eq_tbl)
        chart_eq.add_series(
            {
                "name": "Equity",
                "categories": [sheet1, 13, 0, 13 + n - 1, 0],
                "values": [sheet1, 13, 1, 13 + n - 1, 1],
            }
        )
        chart_eq.set_title({"name": "Equity Curve"})
        chart_eq.set_size({"width": 760, "height": 300})
        ws1.insert_chart("D4", chart_eq)

        # Monthly returns heatmap table (data)
        sheet_heat = "Monthly"
        (monthly.to_frame("monthly_return") if not monthly.empty else pd.DataFrame()).to_excel(
            writer, sheet_name=sheet_heat, index=True
        )
        ws_h = writer.sheets[sheet_heat]
        ws_h.set_column(0, 0, 14)
        ws_h.set_column(1, 1, 18, fmt_pct)

        # Heatmap pivot
        sheet_map = "Heatmap"
        heatmap.to_excel(writer, sheet_name=sheet_map, index=True)
        ws_map = writer.sheets[sheet_map]
        ws_map.set_column(0, 0, 10)
        if not heatmap.empty:
            ws_map.set_column(1, heatmap.shape[1], 10, fmt_pct)

        # TAB 2: Risk & Drawdown
        sheet2 = "Risk_Drawdown"
        risk_tbl = mtm[["equity", "hwm", "drawdown_pct"]].copy()
        risk_tbl.index.name = "date"
        risk_tbl.reset_index().to_excel(writer, sheet_name=sheet2, index=False)
        ws2 = writer.sheets[sheet2]
        ws2.set_column(0, 0, 14, fmt_date)
        ws2.set_column(1, 2, 14, fmt_money)
        ws2.set_column(3, 3, 14, fmt_pct)

        # Underwater chart (drawdown)
        chart_dd = wb.add_chart({"type": "line"})
        n2 = len(risk_tbl)
        chart_dd.add_series(
            {
                "name": "Drawdown",
                "categories": [sheet2, 1, 0, n2, 0],
                "values": [sheet2, 1, 3, n2, 3],
            }
        )
        chart_dd.set_title({"name": "Underwater (Drawdown %)"})
        chart_dd.set_size({"width": 760, "height": 300})
        ws2.insert_chart("E2", chart_dd)

        # TAB 3: Attribution
        sheet3 = "Attribution"
        attribution.to_excel(writer, sheet_name=sheet3, index=False)
        ws3 = writer.sheets[sheet3]
        ws3.set_column(0, 0, 10)
        ws3.set_column(1, 1, 10, fmt_num)
        ws3.set_column(2, 2, 14, fmt_pct)
        ws3.set_column(3, 5, 10, fmt_num)

        # TAB 4: Distribution
        sheet4 = "Distribution"
        # If you later add trade-level R multiples, this will pick it up.
        r_cols = [c for c in fills_enriched.columns if c.lower() in {"r", "r_multiple", "r_multiple_realized"}]
        dist = pd.DataFrame()
        if r_cols:
            rc = r_cols[0]
            dist = fills_enriched[[rc]].rename(columns={rc: "r_multiple"}).copy()
            dist["r_multiple"] = pd.to_numeric(dist["r_multiple"], errors="coerce")
            dist = dist.dropna()
        dist.to_excel(writer, sheet_name=sheet4, index=False)
        ws4 = writer.sheets[sheet4]
        ws4.set_column(0, 0, 14, fmt_num)

        # Histogram chart (if available)
        if not dist.empty:
            bins = np.arange(np.floor(dist["r_multiple"].min()), np.ceil(dist["r_multiple"].max()) + 1)
            hist, edges = np.histogram(dist["r_multiple"].values, bins=bins)
            hist_df = pd.DataFrame({"bin": edges[:-1], "count": hist})
            hist_df.to_excel(writer, sheet_name=sheet4, startrow=2, startcol=2, index=False)
            chart_hist = wb.add_chart({"type": "column"})
            m = len(hist_df)
            chart_hist.add_series(
                {
                    "name": "R histogram",
                    "categories": [sheet4, 3, 2, 3 + m - 1, 2],
                    "values": [sheet4, 3, 3, 3 + m - 1, 3],
                }
            )
            chart_hist.set_title({"name": "R-Multiple Histogram"})
            chart_hist.set_size({"width": 500, "height": 300})
            ws4.insert_chart("E2", chart_hist)

        # TAB 5: Execution & Capacity (basic)
        sheet5 = "Execution"
        exec_tbl = fills_enriched.copy()
        cols_keep = [c for c in ["date", "ticker", "side", "qty", "price", "signal_date", "lane", "entry_regime", "watch_score", "action_tier"] if c in exec_tbl.columns]
        exec_tbl = exec_tbl[cols_keep].copy() if cols_keep else fills_enriched.head(0)
        exec_tbl.to_excel(writer, sheet_name=sheet5, index=False)
        ws5 = writer.sheets[sheet5]
        ws5.set_column(0, 0, 14, fmt_date)
        ws5.set_column(1, 1, 10)
        ws5.set_column(2, 2, 8)
        ws5.set_column(3, 4, 12, fmt_num)

        # TAB 6: Daily MTM audit
        sheet6 = "Daily_MTM"
        mtm_out = mtm.copy()
        mtm_out.index.name = "date"
        mtm_out.reset_index().to_excel(writer, sheet_name=sheet6, index=False)
        ws6 = writer.sheets[sheet6]
        ws6.set_column(0, 0, 14, fmt_date)
        ws6.set_column(1, 1, 14, fmt_money)
        ws6.set_column(2, 2, 14, fmt_pct)
        ws6.set_column(3, 4, 14, fmt_money)
        ws6.set_column(5, 5, 14, fmt_pct)

        # TAB 7: Lane/Regime breakdown
        sheet7 = "Lane_Regime"
        lr = pd.DataFrame()
        if "lane" in fills_enriched.columns or "entry_regime" in fills_enriched.columns:
            gcols = [c for c in ["lane", "entry_regime"] if c in fills_enriched.columns]
            lr = fills_enriched.groupby(gcols).agg(
                fills=("ticker", "count"),
                avg_watch_score=("watch_score", "mean"),
            ).reset_index()
        lr.to_excel(writer, sheet_name=sheet7, index=False)
        ws7 = writer.sheets[sheet7]
        ws7.set_column(0, 3, 18)

        # Rolling metrics sheet
        sheet_roll = "Rolling"
        rolling_out = rolling.copy()
        rolling_out.index.name = "date"
        rolling_out.reset_index().to_excel(writer, sheet_name=sheet_roll, index=False)
        ws_r = writer.sheets[sheet_roll]
        ws_r.set_column(0, 0, 14, fmt_date)
        ws_r.set_column(1, 2, 14, fmt_num)

        # Rolling charts
        if not rolling_out.empty:
            n3 = len(rolling_out)
            chart_rs = wb.add_chart({"type": "line"})
            chart_rs.add_series(
                {
                    "name": rolling_out.columns[2],
                    "categories": [sheet_roll, 1, 0, n3, 0],
                    "values": [sheet_roll, 1, 2, n3, 2],
                }
            )
            chart_rs.set_title({"name": "Rolling Sharpe"})
            chart_rs.set_size({"width": 760, "height": 300})
            ws_r.insert_chart("D2", chart_rs)

            chart_rv = wb.add_chart({"type": "line"})
            chart_rv.add_series(
                {
                    "name": rolling_out.columns[1],
                    "categories": [sheet_roll, 1, 0, n3, 0],
                    "values": [sheet_roll, 1, 1, n3, 1],
                }
            )
            chart_rv.set_title({"name": "Rolling Volatility"})
            chart_rv.set_size({"width": 760, "height": 300})
            ws_r.insert_chart("D20", chart_rv)

        # Summary sheet (commissions etc.)
        summary_rows = [{"metric": "commission_usd_all", "value": float(total_commission_usd_all)}]
        if commission_mtd_usd is not None:
            summary_rows.append({"metric": "commission_usd_mtd", "value": float(commission_mtd_usd)})
        summary_rows += [
            {"metric": "fills_count", "value": int(len(fills_enriched))},
            {
                "metric": "avg_commission_usd_per_fill",
                "value": float(total_commission_usd_all / max(len(fills_enriched), 1)),
            },
        ]
        pd.DataFrame(summary_rows).to_excel(writer, sheet_name="Summary", index=False)


def period_ranges(asof: pd.Timestamp, mode: str, include_mtd: bool) -> List[Tuple[str, pd.Timestamp, pd.Timestamp]]:
    """Return list of (label,start,end) periods to generate."""

    mode = mode.upper()
    asof = asof.normalize()

    periods: List[Tuple[str, pd.Timestamp, pd.Timestamp]] = []

    if mode == "MONTHLY":
        # Generate complete months since first fill up to previous month, plus MTD current month if requested
        first_month = pd.Timestamp(asof.year, asof.month, 1)
        prev_month_end = first_month - pd.Timedelta(days=1)

        # We do not know strategy inception here, so caller should pass trimmed mtm for each period.
        # We generate only (previous month) and (current MTD) by default.
        prev_label = prev_month_end.strftime("%Y-%m")
        prev_start = pd.Timestamp(prev_month_end.year, prev_month_end.month, 1)
        prev_end = prev_month_end
        periods.append((prev_label, prev_start, prev_end))

        if include_mtd:
            cur_label = asof.strftime("%Y-%m") + "_MTD"
            cur_start = pd.Timestamp(asof.year, asof.month, 1)
            cur_end = asof
            periods.append((cur_label, cur_start, cur_end))

    elif mode == "QUARTERLY":
        # Prior completed quarter plus current QTD if requested
        q = (asof.month - 1) // 3 + 1
        q_start_month = 3 * (q - 1) + 1
        cur_q_start = pd.Timestamp(asof.year, q_start_month, 1)

        prev_q_end = cur_q_start - pd.Timedelta(days=1)
        prev_q = (prev_q_end.month - 1) // 3 + 1
        prev_q_start_month = 3 * (prev_q - 1) + 1
        prev_q_start = pd.Timestamp(prev_q_end.year, prev_q_start_month, 1)
        prev_label = f"{prev_q_start.year}-Q{prev_q}"
        periods.append((prev_label, prev_q_start, prev_q_end))

        if include_mtd:
            cur_label = f"{asof.year}-Q{q}_QTD"
            periods.append((cur_label, cur_q_start, asof))

    else:
        raise ValueError("mode must be MONTHLY or QUARTERLY")

    return periods


def main() -> int:
    ap = argparse.ArgumentParser(description="HoneyDew Step 10: generate institutional XLSX reports")
    ap.add_argument("--fills-parquet", type=str, default=str(DEFAULT_FILLS_PARQUET))
    ap.add_argument("--signals-parquet", type=str, default=str(DEFAULT_SIGNALS_PARQUET))
    ap.add_argument("--out-dir", type=str, default=str(DEFAULT_REPORT_DIR))

    ap.add_argument("--mode", type=str, default="MONTHLY", choices=["MONTHLY", "QUARTERLY"])
    ap.add_argument("--asof-date", type=str, default=None, help="YYYY-MM-DD. Default: today")
    ap.add_argument("--include-mtd", action="store_true", help="Also generate current MTD (or QTD) report")
    ap.add_argument("--overwrite", action="store_true", help="Overwrite existing report files")

    ap.add_argument("--initial-cash", type=float, default=100000.0)
    ap.add_argument("--roll-window", type=int, default=63)
    ap.add_argument("--signal-lookback-bdays", type=int, default=10)
    ap.add_argument(
        "--cache-dir",
        type=str,
        default=str(PROJECT_ROOT / "data" / "cache" / "ohlcv"),
        help="OHLCV cache directory (cache-first close prices; yfinance fallback)",
    )

    args = ap.parse_args()

    asof = pd.Timestamp.today() if args.asof_date is None else pd.Timestamp(args.asof_date)
    asof = asof.normalize()
    print(f"[step10] asof={asof.strftime('%Y-%m-%d')} mode={args.mode} include_mtd={args.include_mtd} initial_cash={args.initial_cash:.2f}")
    print(f"[step10] fills={args.fills_parquet} signals={args.signals_parquet} cache_dir={args.cache_dir}")

    fills_path = Path(args.fills_parquet)
    signals_path = Path(args.signals_parquet)
    out_dir = Path(args.out_dir) / args.mode.upper()
    _ensure_dir(out_dir)

    if not fills_path.exists():
        raise FileNotFoundError(f"Missing fills parquet: {fills_path}")

    raw_fills = pd.read_parquet(fills_path)
    nf = normalize_broker_fills(raw_fills)
    fills = nf.df

    # ---- commission reporting ----
    total_commission_usd_all = float(fills.get("commission_usd", pd.Series([0.0])).sum())
    commission_mtd_usd = None
    try:
        nf_date = pd.to_datetime(fills["date"], errors="coerce")
        month_start = asof.replace(day=1)
        m = (nf_date >= month_start) & (nf_date <= asof)
        commission_mtd_usd = float(fills.loc[m, "commission_usd"].sum())
    except Exception:
        pass

    if commission_mtd_usd is not None:
        print(f"[step10] Commission paid (MTD, USD): {commission_mtd_usd:,.2f}")
    print(f"[step10] Commission paid (ALL, USD): {total_commission_usd_all:,.2f}")

    signals = load_signals(signals_path)
    fills_enriched = enrich_fills_with_signals(fills, signals, max_bdays_lookback=args.signal_lookback_bdays)

    # Build full MTM once, then slice per period
    mtm_full = build_daily_mtm(
        fills_enriched,
        initial_cash=args.initial_cash,
        end=asof,
        cache_dir=Path(args.cache_dir) if args.cache_dir else None,
    )

    # Periods to generate
    periods = period_ranges(asof, args.mode.upper(), include_mtd=args.include_mtd)

    # Use same monthly series and heatmap for the full history (best for investor view)
    monthly_full = monthly_returns(mtm_full["daily_return"])
    heatmap_full = returns_heatmap_table(monthly_full)
    rolling_full = rolling_metrics(mtm_full["daily_return"], window=args.roll_window)
    attrib_full = factor_attribution(mtm_full[["daily_return"]].rename(columns={"daily_return": "daily_return"}).squeeze(), mtm_full.index.min(), mtm_full.index.max())

    for label, start, end in periods:
        # Slice MTM
        mtm = mtm_full[(mtm_full.index >= start) & (mtm_full.index <= end)].copy()
        if mtm.empty:
            # Nothing to report for that period
            continue

        # Output naming
        out_name = f"HoneyDew_{args.mode.upper()}_{label}_asof_{asof.strftime('%Y-%m-%d')}.xlsx"
        out_path = out_dir / out_name

        if out_path.exists() and not args.overwrite:
            # Skip
            continue

        write_xlsx_report(
            out_path=out_path,
            mtm=mtm,
            monthly=monthly_full,
            heatmap=heatmap_full,
            rolling=rolling_full,
            attribution=attrib_full,
            fills_enriched=fills_enriched,
            asof=asof,
            label=label,
            total_commission_usd_all=total_commission_usd_all,
            commission_mtd_usd=commission_mtd_usd,
        )

        print(f"Report generated: {out_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
