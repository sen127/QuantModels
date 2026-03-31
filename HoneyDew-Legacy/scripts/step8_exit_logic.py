#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Any, List, Tuple, Optional

import numpy as np
import pandas as pd
import yfinance as yf

# --- UI THEME ---
GREEN = '\033[0;32m'
YELLOW = '\033[1;33m'
RED = '\033[0;31m'
NC = '\033[0m'

@dataclass
class Params:
    plans_parquet: Path
    holdings_csv: Optional[Path]
    holdings_parquet: Path
    out_xlsx: Path
    portfolio_value: Optional[float]    # For Weight/Risk % calculations
    lookback_days: int
    cache_dir: Path
    tp_fractions: Tuple[float, float, float] # TP1, TP2, TP3
    trail_mult: float
    time_stop: int
    verbose: bool
    asof_date: dt.date
    match_tolerance_days: int
    atr_window: int
    chase_atr_mult: float
    vol_lookback: int
    atr_z_reduce: float
    atr_z_exit: float
    prefer_cache: bool

def parse_args() -> Params:
    ap = argparse.ArgumentParser(description="Step 8: Execution Audit & Portfolio Risk")
    ap.add_argument("--plans-parquet", default="HoneyDew/data/plans/step7_trade_plan.parquet", help="Path to Step 7 Plans Parquet")
    ap.add_argument("--holdings-csv", help="Path to broker holdings CSV")
    ap.add_argument("--holdings-parquet", help="Path to broker holdings Parquet (default: HoneyDew/data/trades/broker_holdings_snapshot.parquet)")
    ap.add_argument("--asof-date", default=None, help="As-of date for analysis YYYY-MM-DD (default today)")
    ap.add_argument("--out-xlsx", default=None)
    ap.add_argument("--portfolio-value", type=float, default=None, help="Total account capital")
    ap.add_argument("--tp-splits", default="0.5,0.25,0.25", help="TP1, TP2, TP3 fractions")
    ap.add_argument("--trail-mult", type=float, default=1.5, help="ATR Multiplier for trailing")
    ap.add_argument("--time-stop", type=int, default=10, help="Time stop in days")
    ap.add_argument("--cache-dir", default="HoneyDew/data/cache/ohlcv")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--match-tolerance-days", type=int, default=30, help="Tolerance days for matching real/model trades")
    ap.add_argument("--atr-window", type=int, default=14, help="ATR window length")
    ap.add_argument("--chase-atr-mult", type=float, default=0.5, help="ATR multiplier threshold for chasing label")
    ap.add_argument("--vol-lookback", type=int, default=20, help="Lookback window (days) for ATR% baseline")
    ap.add_argument("--atr-z-reduce", type=float, default=1.0, help="ATR% z-score threshold for REDUCE")
    ap.add_argument("--atr-z-exit", type=float, default=2.0, help="ATR% z-score threshold for EXIT")
    ap.add_argument("--prefer-cache", action="store_true", help="Prefer cache_dir OHLCV over downloading")

    args = ap.parse_args()
    splits = tuple(float(x) for x in args.tp_splits.split(","))

    if args.asof_date is None:
        asof_date = dt.date.today()
    else:
        asof_date = dt.datetime.strptime(args.asof_date, "%Y-%m-%d").date()

    holdings_parquet = Path(args.holdings_parquet) if args.holdings_parquet else Path("HoneyDew/data/trades/broker_holdings_snapshot.parquet")
    if args.holdings_csv and args.holdings_parquet:
        raise ValueError("Provide only one of --holdings-csv or --holdings-parquet")

    out_xlsx = Path(args.out_xlsx) if args.out_xlsx else Path(f"HoneyDew/data/reports/step8_execution_audit_{asof_date}.xlsx")

    return Params(
        plans_parquet=Path(args.plans_parquet),
        holdings_csv=Path(args.holdings_csv) if args.holdings_csv else None,
        holdings_parquet=holdings_parquet,
        out_xlsx=out_xlsx,
        portfolio_value=args.portfolio_value,
        lookback_days=365,
        cache_dir=Path(args.cache_dir),
        tp_fractions=splits,
        trail_mult=args.trail_mult,
        time_stop=args.time_stop,
        verbose=args.verbose,
        asof_date=asof_date,
        match_tolerance_days=args.match_tolerance_days,
        atr_window=args.atr_window,
        chase_atr_mult=args.chase_atr_mult,
        vol_lookback=args.vol_lookback,
        atr_z_reduce=args.atr_z_reduce,
        atr_z_exit=args.atr_z_exit,
        prefer_cache=args.prefer_cache
    )

def _coerce_dt_index(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return df
    out = df.copy()
    if not isinstance(out.index, pd.DatetimeIndex):
        out.index = pd.to_datetime(out.index, errors="coerce")
    # normalize timezone to naive
    try:
        if out.index.tz is not None:
            out.index = out.index.tz_convert(None)
    except Exception:
        pass
    out = out.sort_index()
    return out

def _read_ohlcv_from_cache(cache_dir: Path, symbol: str) -> Optional[pd.DataFrame]:
    """Try to read cached OHLCV for symbol from cache_dir.

    Supports common formats:
      - <symbol>.parquet / <symbol>.pq
      - <symbol>.csv
      - any file in cache_dir containing the symbol (case-insensitive) with those extensions
    """
    if cache_dir is None:
        return None
    if not cache_dir.exists():
        return None

    sym = symbol.upper().strip()
    candidates: List[Path] = []
    for ext in (".parquet", ".pq", ".csv"):
        p = cache_dir / f"{sym}{ext}"
        if p.exists():
            candidates.append(p)
    if not candidates:
        # fallback: best-effort fuzzy match
        for p in cache_dir.glob("*"):
            if not p.is_file():
                continue
            low = p.name.lower()
            if sym.lower() in low and p.suffix.lower() in {".parquet", ".pq", ".csv"}:
                candidates.append(p)

    if not candidates:
        return None

    # choose newest
    candidates.sort(key=lambda x: x.stat().st_mtime, reverse=True)
    path = candidates[0]
    try:
        if path.suffix.lower() in {".parquet", ".pq"}:
            df = pd.read_parquet(path)
        else:
            df = pd.read_csv(path)
        # Normalize typical Yahoo columns
        rename = {c: c.title() for c in df.columns}
        df = df.rename(columns=rename)
        if "Date" in df.columns and not isinstance(df.index, pd.DatetimeIndex):
            df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
            df = df.set_index("Date")
        df = _coerce_dt_index(df)
        # keep only required columns if present
        return df
    except Exception:
        return None

def _download_ohlcv(symbol: str, period: str = "120d") -> pd.DataFrame:
    df = yf.download(symbol, period=period, interval="1d", progress=False)
    return _coerce_dt_index(df)

def get_ohlcv_with_cache(symbol: str, cache_dir: Path, prefer_cache: bool, period: str = "120d") -> pd.DataFrame:
    """Get OHLCV, preferring cache if requested, otherwise download."""
    df = None
    if prefer_cache:
        df = _read_ohlcv_from_cache(cache_dir, symbol)
    if df is None or df.empty:
        df = _download_ohlcv(symbol, period=period)
    return df

def last_close_asof(hist: pd.DataFrame, asof_date: dt.date) -> float:
    """Return the last Close on or before asof_date from a daily OHLCV frame."""
    if hist is None or hist.empty or "Close" not in hist.columns:
        return np.nan
    h = _coerce_dt_index(hist)
    cut = pd.Timestamp(asof_date)
    h = h.loc[h.index <= cut]
    if h.empty:
        return np.nan
    try:
        return float(h["Close"].iloc[-1])
    except Exception:
        return np.nan

# --- CORE MATH ---
def calculate_atr(df: pd.DataFrame, window: int = 14) -> float:
    """Simple ATR using rolling mean of True Range."""
    if df is None or len(df) < window + 2:
        return np.nan
    high_low = df['High'] - df['Low']
    high_cp = (df['High'] - df['Close'].shift()).abs()
    low_cp = (df['Low'] - df['Close'].shift()).abs()
    tr = pd.concat([high_low, high_cp, low_cp], axis=1).max(axis=1)
    atr = tr.rolling(window, min_periods=window).mean()
    return float(atr.iloc[-1]) if len(atr) else np.nan

# --- ATR Series Helper ---
def calculate_atr_series(df: pd.DataFrame, window: int = 14) -> pd.Series:
    """ATR series using rolling mean of True Range."""
    if df is None or len(df) < window + 2:
        return pd.Series(dtype=float)
    high_low = df['High'] - df['Low']
    high_cp = (df['High'] - df['Close'].shift()).abs()
    low_cp = (df['Low'] - df['Close'].shift()).abs()
    tr = pd.concat([high_low, high_cp, low_cp], axis=1).max(axis=1)
    atr = tr.rolling(window, min_periods=window).mean()
    return atr

def get_active_stop(side: str, hard_stop: float, trail_stop: float) -> float:
    if side == "LONG":
        return max(hard_stop, trail_stop) if np.isfinite(trail_stop) else hard_stop
    return min(hard_stop, trail_stop) if np.isfinite(trail_stop) else hard_stop

def compute_targets(side: str, entry: float, hard_stop: float) -> Tuple[float, float, float, float]:
    """Targets anchored to initial risk (entry vs hard_stop), not active/trailing."""
    if not (np.isfinite(entry) and np.isfinite(hard_stop)):
        return (np.nan, np.nan, np.nan, np.nan)
    r = abs(entry - hard_stop)
    if r <= 0:
        return (np.nan, np.nan, np.nan, r)
    if side == "LONG":
        tp1 = entry + r
        tp2 = entry + 2 * r
        tp3 = entry + 3 * r
    else:
        tp1 = entry - r
        tp2 = entry - 2 * r
        tp3 = entry - 3 * r
    return (tp1, tp2, tp3, r)

def normalize_side(value: Any) -> str:
    if value is None:
        return ""
    side = str(value).upper().strip()
    if side in {"", "NAN", "NONE"}:
        return ""
    if side in {"BUY", "LONG"}:
        return "LONG"
    if side in {"SELL", "SHORT"}:
        return "SHORT"
    return side

def load_holdings(csv_path: Optional[Path], parquet_path: Path) -> pd.DataFrame:
    if csv_path:
        if not csv_path.exists():
            raise FileNotFoundError(f"Holdings CSV not found: {csv_path}")

        # Some broker exports include a few metadata lines before the real header,
        # which can trigger pandas' "Expected 1 fields" parser error.
        raw_lines: List[str] = []
        try:
            with open(csv_path, "r", encoding="utf-8", errors="replace") as f:
                raw_lines = [next(f) for _ in range(50)]
        except StopIteration:
            pass

        # Heuristically locate the header row and delimiter.
        header_idx = 0
        sep = ","
        candidates = [
            (",", ["ticker", "symbol", "shares", "quantity"]),
            (";", ["ticker", "symbol", "shares", "quantity"]),
            ("\t", ["ticker", "symbol", "shares", "quantity"]),
        ]
        found = False
        for i, line in enumerate(raw_lines):
            low = line.strip().lower()
            if not low:
                continue
            for cand_sep, keys in candidates:
                parts = [p.strip().lower() for p in low.split(cand_sep)]
                if any(k in parts for k in keys):
                    header_idx = i
                    sep = cand_sep
                    found = True
                    break
            if found:
                break

        df = pd.read_csv(
            csv_path,
            skiprows=header_idx,
            sep=sep,
            engine="python",
            on_bad_lines="skip",
        )

        # Normalize common broker column names.
        rename_map = {}
        cols_lower = {c.lower().strip(): c for c in df.columns}

        # ticker
        if "ticker" not in df.columns:
            for k in ["symbol", "ticker", "security", "instrument"]:
                if k in cols_lower:
                    rename_map[cols_lower[k]] = "ticker"
                    break

        # shares
        if "shares" not in df.columns:
            for k in ["shares", "quantity", "qty", "position", "units"]:
                if k in cols_lower:
                    rename_map[cols_lower[k]] = "shares"
                    break

        # avg_cost (optional)
        if "avg_cost" not in df.columns:
            for k in ["avg_cost", "average cost", "avg price", "cost basis", "average price"]:
                if k in cols_lower:
                    rename_map[cols_lower[k]] = "avg_cost"
                    break

        # last_price (optional)
        if "last_price" not in df.columns:
            for k in [
                "last_price",
                "last",
                "market price",
                "price",
                "last trade",
                "current price",
                "previous close",
            ]:
                if k in cols_lower:
                    rename_map[cols_lower[k]] = "last_price"
                    break

        if rename_map:
            df = df.rename(columns=rename_map)

    else:
        if not parquet_path.exists():
            raise FileNotFoundError(f"Holdings parquet not found: {parquet_path}")
        df = pd.read_parquet(parquet_path)

    if 'ticker' not in df.columns:
        raise ValueError("Holdings data must include ticker column (or a recognizable Symbol column)")

    df = df.copy()
    df['ticker'] = df['ticker'].astype(str).str.upper().str.strip()
    # Broker exports often include exchange suffixes (e.g., ARLO:US). Normalize to match model tickers
    # and to be compatible with Yahoo downloads.
    df['ticker'] = df['ticker'].str.replace(r":US$", "", regex=True)

    if 'shares' not in df.columns:
        raise ValueError("Holdings data must include shares column (or a recognizable Quantity/Shares column)")

    df['shares'] = pd.to_numeric(df['shares'], errors='coerce')
    df = df[df['shares'].notna() & (df['shares'].abs() > 0)]

    # Optional numeric cleanups
    if 'avg_cost' in df.columns:
        df['avg_cost'] = pd.to_numeric(df['avg_cost'], errors='coerce')
    if 'last_price' in df.columns:
        df['last_price'] = pd.to_numeric(df['last_price'], errors='coerce')

    return df

def load_plans(plans_path: Path) -> pd.DataFrame:
    if not plans_path.exists():
        raise FileNotFoundError(f"Plans parquet not found: {plans_path}")
    df = pd.read_parquet(plans_path)

    required = {'ticker', 'side', 'entry_price', 'stop_price', 'tp1', 'tp2', 'tp3'}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"Step7 plans missing required columns: {sorted(missing)}")

    if 'signal_date' in df.columns:
        df['signal_date'] = pd.to_datetime(df['signal_date'])
    elif 'asof_date' in df.columns:
        df['signal_date'] = pd.to_datetime(df['asof_date'])
    else:
        raise ValueError("Step7 plans missing signal_date/asof_date needed for alignment")

    df = df.copy()
    df['ticker'] = df['ticker'].astype(str).str.upper().str.strip()
    df['side'] = df['side'].apply(normalize_side)

    if 'shares' in df.columns and 'model_shares' not in df.columns:
        df = df.rename(columns={'shares': 'model_shares'})

    if 'model_shares' not in df.columns and 'notional' in df.columns:
        entry = pd.to_numeric(df['entry_price'], errors='coerce')
        notional = pd.to_numeric(df['notional'], errors='coerce')
        df['model_shares'] = np.where(
            np.isfinite(entry) & (entry != 0) & np.isfinite(notional),
            notional / entry,
            np.nan
        )

    df = df.sort_values('signal_date')
    df = df.drop_duplicates(subset=['ticker'], keep='last')
    return df

def main():
    p = parse_args()
    
    # 1. Load Data
    holdings = load_holdings(p.holdings_csv, p.holdings_parquet)
    plans = load_plans(p.plans_parquet)

    exit_plans = []
    order_rows = []
    alignment_rows = []
    portfolio_rows = []

    ohlcv_cache: Dict[str, pd.DataFrame] = {}

    # 2. Processing Loop
    merged = holdings.merge(plans, on='ticker', how='left', suffixes=('', '_plan'), indicator=True)
    for _, row in merged.iterrows():
        ticker = row['ticker']
        has_plan = row['_merge'] == 'both'

        # If no model plan exists, infer side from position sign (broker exports are usually long-only).
        pos_shares_raw = row.get('shares', 0)
        try:
            pos_shares_f = float(pos_shares_raw)
        except Exception:
            pos_shares_f = 0.0
        inferred_side = "SHORT" if pos_shares_f < 0 else "LONG"
        raw_side = row.get("side", None)
        side = normalize_side(raw_side)
        if side not in {"LONG", "SHORT"}:
            side = inferred_side

        # Yahoo does not accept many broker-style suffix tickers; download using normalized symbol.
        yf_ticker = str(ticker).replace(":US", "").upper().strip()
        if yf_ticker not in ohlcv_cache:
            ohlcv_cache[yf_ticker] = get_ohlcv_with_cache(
                yf_ticker,
                cache_dir=p.cache_dir,
                prefer_cache=p.prefer_cache,
                period="120d",
            )
        hist = _coerce_dt_index(ohlcv_cache[yf_ticker])

        # Always compute last_close from OHLCV as-of p.asof_date. Only fall back to broker last_price
        # if OHLCV is unavailable.
        last_close = last_close_asof(hist, p.asof_date)
        if not np.isfinite(last_close):
            if 'last_price' in row and np.isfinite(row.get('last_price', np.nan)):
                last_close = float(row.get('last_price', np.nan))
            else:
                if p.verbose:
                    print(f"{YELLOW}⚠️ Skipping {ticker}: insufficient OHLCV data{NC}")

        atr = calculate_atr(hist, window=p.atr_window)
        atr_frac = (atr / last_close) if np.isfinite(atr) and np.isfinite(last_close) and last_close != 0 else np.nan
        atr_pct = (atr_frac * 100.0) if np.isfinite(atr_frac) else np.nan

        # --- Quant-grade volatility context: compare ATR% to the stock's own baseline ---
        atr_series = calculate_atr_series(hist, window=p.atr_window)
        atr_pct_series = pd.Series(dtype=float)
        if not atr_series.empty and np.isfinite(last_close_asof(hist, p.asof_date)):
            # Align close series and ATR series
            close_series = hist.get("Close")
            if close_series is not None and isinstance(close_series, pd.Series):
                close_series = close_series.astype(float)
                atr_pct_series = (atr_series / close_series) * 100.0

        # baseline using last p.vol_lookback values up to asof_date
        atr_pct_mean = np.nan
        atr_pct_std = np.nan
        atr_z = np.nan
        if not atr_pct_series.empty:
            cut = pd.Timestamp(p.asof_date)
            s = atr_pct_series.loc[atr_pct_series.index <= cut].dropna()
            if len(s) >= max(10, p.vol_lookback // 2):
                tail = s.tail(p.vol_lookback)
                atr_pct_mean = float(tail.mean())
                atr_pct_std = float(tail.std(ddof=1))
                if np.isfinite(atr_pct) and np.isfinite(atr_pct_std) and atr_pct_std > 0:
                    atr_z = float((atr_pct - atr_pct_mean) / atr_pct_std)

        shares = row.get('shares', 0)
        try:
            shares = int(float(shares))
        except Exception:
            shares = 0

        # Model plan values (may be NaN when no plan)
        model_entry = float(row.get('entry_price', np.nan))
        model_hard_stop = float(row.get('stop_price', np.nan))

        # If no model plan, use broker avg_cost as entry proxy.
        broker_entry = float(row.get('avg_cost', np.nan)) if 'avg_cost' in row else np.nan

        entry = model_entry if (has_plan and np.isfinite(model_entry)) else broker_entry
        hard_stop = model_hard_stop if (has_plan and np.isfinite(model_hard_stop)) else np.nan

        # If we don't have a model stop, derive a conservative proxy stop from ATR.
        # Purpose: still generate actionable risk + exit levels for real holdings.
        if not np.isfinite(hard_stop) and np.isfinite(entry) and np.isfinite(atr):
            # Use 2 ATR by default (common swing-trade risk unit).
            proxy_r_mult = 2.0
            if side == "LONG":
                hard_stop = entry - proxy_r_mult * atr
            else:
                hard_stop = entry + proxy_r_mult * atr

        # Trailing + Active stop
        trail_stop = np.nan
        active_stop = np.nan
        if np.isfinite(last_close) and np.isfinite(atr):
            if side == "LONG":
                trail_stop = last_close - (p.trail_mult * atr)
            else:
                trail_stop = last_close + (p.trail_mult * atr)
            if np.isfinite(hard_stop):
                active_stop = get_active_stop(side, hard_stop, trail_stop)

        init_risk_per_share = abs(entry - hard_stop) if np.isfinite(entry) and np.isfinite(hard_stop) else np.nan
        live_risk_per_share = abs(entry - active_stop) if np.isfinite(entry) and np.isfinite(active_stop) else np.nan

        # --- Professional risk module (quant-grade labels) ---
        # 1) ATR extension from entry (vol-normalized distance)
        distance_atr_from_entry = (
            abs(last_close - entry) / atr
            if np.isfinite(last_close) and np.isfinite(entry) and np.isfinite(atr) and atr != 0
            else np.nan
        )

        # 2) Structure break (price beyond active stop)
        structure_broken = False
        structure_flag = "UNKNOWN"
        if np.isfinite(last_close) and np.isfinite(active_stop):
            if side == "LONG":
                structure_broken = bool(last_close < active_stop)
            else:
                structure_broken = bool(last_close > active_stop)
            structure_flag = "BROKEN" if structure_broken else "INTACT"

        # 3) Volatility shift (regime change proxy) using ATR% z-score vs its own baseline
        vol_shift = bool(np.isfinite(atr_z) and (atr_z >= p.atr_z_exit))
        vol_regime_flag = "SHIFT" if vol_shift else "STABLE"

        # 4) Gap-risk (tail-risk proxy) using only available data: high ATR%, volume collapse, and extension.
        gap_risk = False
        gap_risk_level = "LOW"
        vol_collapse = False
        try:
            if hist is not None and not hist.empty and 'Volume' in hist.columns:
                v20 = float(hist['Volume'].tail(20).mean()) if len(hist) >= 20 else float(hist['Volume'].mean())
                v5 = float(hist['Volume'].tail(5).mean()) if len(hist) >= 5 else float(hist['Volume'].mean())
                if np.isfinite(v20) and v20 > 0 and np.isfinite(v5):
                    vol_collapse = bool((v5 / v20) <= 0.6)
        except Exception:
            vol_collapse = False

        # Risk tiers
        if np.isfinite(atr_pct):
            if atr_pct > 6:
                gap_risk_level = "HIGH"
            elif atr_pct >= 4:
                gap_risk_level = "MEDIUM"
            else:
                gap_risk_level = "LOW"

        if (
            (np.isfinite(atr_z) and atr_z >= p.atr_z_exit)
            and vol_collapse
            and (np.isfinite(distance_atr_from_entry) and distance_atr_from_entry > 3)
        ):
            gap_risk = True
            gap_risk_level = "HIGH"

        # Professional decision rule
        decision = "HOLD"
        if structure_broken:
            decision = "EXIT"
        elif (np.isfinite(distance_atr_from_entry) and distance_atr_from_entry > 3.5):
            decision = "EXIT"
        elif (np.isfinite(atr_z) and atr_z >= p.atr_z_exit):
            decision = "EXIT"
        elif vol_shift:
            decision = "EXIT"
        elif gap_risk:
            decision = "EXIT"
        else:
            # Reduce zone (extended but not broken)
            reduce_triggers = False
            if np.isfinite(distance_atr_from_entry) and (2.5 <= distance_atr_from_entry <= 3.5):
                reduce_triggers = True
            if np.isfinite(atr_z) and (p.atr_z_reduce <= atr_z < p.atr_z_exit):
                reduce_triggers = True
            if vol_collapse and (np.isfinite(atr_z) and atr_z >= p.atr_z_reduce):
                reduce_triggers = True

            decision = "REDUCE" if reduce_triggers else "HOLD"

        # Provide compact decision explanation
        decision_reason_parts = []
        if structure_broken:
            decision_reason_parts.append("STRUCTURE_BROKEN")
        if np.isfinite(distance_atr_from_entry):
            if distance_atr_from_entry > 3.5:
                decision_reason_parts.append("DIST_ATR_GT_3_5")
            elif distance_atr_from_entry >= 2.5:
                decision_reason_parts.append("DIST_ATR_2_5_3_5")
        if np.isfinite(atr_z):
            if atr_z >= p.atr_z_exit:
                decision_reason_parts.append("ATR_Z_GE_EXIT")
            elif atr_z >= p.atr_z_reduce:
                decision_reason_parts.append("ATR_Z_GE_REDUCE")
        if vol_shift:
            decision_reason_parts.append("VOL_SHIFT")
        if gap_risk:
            decision_reason_parts.append("GAP_RISK")
        if vol_collapse:
            decision_reason_parts.append("VOLUME_COLLAPSE")
        decision_reason = ";".join(decision_reason_parts) if decision_reason_parts else "OK"

        tp1 = float(row.get('tp1', np.nan)) if has_plan else np.nan
        tp2 = float(row.get('tp2', np.nan)) if has_plan else np.nan
        tp3 = float(row.get('tp3', np.nan)) if has_plan else np.nan
        if not (np.isfinite(tp1) and np.isfinite(tp2) and np.isfinite(tp3)):
            tp1, tp2, tp3, _ = compute_targets(side, entry, hard_stop)

        # --- SHEET 1: EXIT PLAN ---
        plan_status = "HAS_MODEL_PLAN" if has_plan else "NO_MODEL_PLAN"

        exit_plan_row = {
            'ticker': ticker,
            'side': side,
            'shares': shares,
            'plan_status': plan_status,
            'entry_price': entry,
            'entry_price_source': (row.get('entry_price_source', None) if has_plan else 'broker_avg_cost'),
            'stop_price_hard': hard_stop,
            'stop_price_trail': trail_stop,
            'stop_price_active': active_stop,
            'tp1': tp1,
            'tp2': tp2,
            'tp3': tp3,
            'init_risk_per_share': init_risk_per_share,
            'live_risk_per_share': live_risk_per_share,
            'atr': atr,
            'atr_frac': atr_frac,
            'atr_pct': atr_pct,
            'atr_pct_mean': atr_pct_mean,
            'atr_pct_std': atr_pct_std,
            'atr_z': atr_z,
            'distance_atr_from_entry': distance_atr_from_entry,
            'structure_flag': structure_flag,
            'vol_regime_flag': vol_regime_flag,
            'gap_risk_flag': ("HIGH" if gap_risk else gap_risk_level),
            'professional_decision': decision,
            'professional_decision_reason': decision_reason,
            'last_close': last_close,
            'signal_date': (row.get('signal_date', None) if has_plan else None),
            'bucket': row.get('bucket', 'Unknown'),
            'regime': row.get('regime', None),
            'watch_score': row.get('watch_score', None),
            'action_tier': row.get('action_tier', None),
            'readiness_pass': row.get('readiness_pass', None),
            'readiness_fail_reason': row.get('readiness_fail_reason', None),
            'why': row.get('why', None),
            'fill_reason': row.get('fill_reason', None),
            'notional': row.get('notional', None),
            'risk_budget_dollars': row.get('risk_budget_dollars', None),
        }
        exit_plans.append(exit_plan_row)

        # --- SHEET 2: EXIT ORDERS (Broker-ready) ---
        # Only emit orders when we have a usable active_stop and at least TP1.
        can_emit_orders = (shares != 0) and np.isfinite(active_stop) and np.isfinite(tp1)
        if can_emit_orders:
            order_action = "SELL" if side == "LONG" else "BUY_TO_COVER"

            # Quantity split (ensure totals always equal abs(shares))
            abs_shares = abs(int(shares))
            tp1_qty = int(round(abs_shares * p.tp_fractions[0]))
            tp2_qty = int(round(abs_shares * p.tp_fractions[1]))
            tp3_qty = max(0, abs_shares - tp1_qty - tp2_qty)

            base_notes = 'Model plan' if has_plan else 'Proxy plan (no model signal)'

            order_rows.append({
                'ticker': ticker,
                'side': side,
                'order_action': order_action,
                'order_kind': 'STOP',
                'qty': abs_shares,
                'price': active_stop,
                'tif': 'GTC',
                'notes': base_notes + ' | Active stop (hard vs trailing)'
            })

            if np.isfinite(tp1) and tp1_qty > 0:
                order_rows.append({
                    'ticker': ticker,
                    'side': side,
                    'order_action': order_action,
                    'order_kind': 'TP1',
                    'qty': tp1_qty,
                    'price': tp1,
                    'tif': 'DAY',
                    'notes': base_notes + ' | Take Profit 1'
                })

            if np.isfinite(tp2) and tp2_qty > 0:
                order_rows.append({
                    'ticker': ticker,
                    'side': side,
                    'order_action': order_action,
                    'order_kind': 'TP2',
                    'qty': tp2_qty,
                    'price': tp2,
                    'tif': 'DAY',
                    'notes': base_notes + ' | Take Profit 2'
                })

            if np.isfinite(tp3) and tp3_qty > 0:
                order_rows.append({
                    'ticker': ticker,
                    'side': side,
                    'order_action': order_action,
                    'order_kind': 'TP3',
                    'qty': tp3_qty,
                    'price': tp3,
                    'tif': 'DAY',
                    'notes': base_notes + ' | Take Profit 3 (remainder)'
                })

        # --- SHEET 3: ALIGNMENT (Holdings vs Plan) ---
        model_entry = float(row.get('entry_price', np.nan)) if has_plan else np.nan
        real_entry = float(row.get('avg_cost', np.nan)) if 'avg_cost' in row else np.nan
        if np.isfinite(real_entry) and np.isfinite(model_entry):
            dev_pct = (real_entry - model_entry) / model_entry * 100 if model_entry != 0 else np.nan
            dev_atr = abs(real_entry - model_entry) / atr if np.isfinite(atr) and atr != 0 else np.nan
        else:
            dev_pct = np.nan
            dev_atr = np.nan

        label = "OK"
        model_shares = row.get('model_shares', np.nan)
        if np.isfinite(model_shares) and abs(shares) > abs(model_shares):
            label = "OVERSIZED"
        elif np.isfinite(dev_atr) and dev_atr > p.chase_atr_mult:
            label = "CHASING"

        alignment_row = {
            'ticker': ticker,
            'shares': shares,
            'model_shares': model_shares,
            'model_entry': model_entry,
            'real_entry': real_entry,
            'entry_deviation_%': dev_pct,
            'entry_deviation_atr': dev_atr,
            'timing_delay_days': np.nan,
            'bucket': row.get('bucket', 'Unknown'),
            'readiness_pass': row.get('readiness_pass'),
            'label': label,
            'signal_age_days': np.nan,
            'model_action_tier': row.get('action_tier', None),
            'model_readiness_pass': row.get('readiness_pass', None),
            'model_why': row.get('why', None),
            'plan_status': "NO_MODEL_PLAN" if not has_plan else "HAS_MODEL_PLAN",
        }
        alignment_rows.append(alignment_row)

        portfolio_rows.append({
            'ticker': ticker,
            'side': side,
            'shares': shares,
            'last_close': last_close,
            'atr': atr,
            'atr_frac': atr_frac,
            'atr_pct': atr_pct,
            'atr_pct_mean': atr_pct_mean,
            'atr_pct_std': atr_pct_std,
            'atr_z': atr_z,
            'live_risk_per_share': live_risk_per_share,
            'distance_atr_from_entry': distance_atr_from_entry,
            'structure_flag': structure_flag,
            'vol_regime_flag': vol_regime_flag,
            'gap_risk_level': gap_risk_level,
            'professional_decision': decision,
        })

    # --- SHEET 4: PORTFOLIO RISK ---
    exit_df = pd.DataFrame(exit_plans)
    portfolio_df = pd.DataFrame(portfolio_rows)

    if p.portfolio_value is None:
        inferred_value = np.nan
        inferred_source = None
        if 'market_value' in holdings.columns:
            market_value = pd.to_numeric(holdings['market_value'], errors='coerce')
            inferred_value = np.nansum(market_value.abs())
            inferred_source = "market_value"
        elif not portfolio_df.empty:
            inferred_value = np.nansum((portfolio_df['shares'] * portfolio_df['last_close']).abs())
            inferred_source = "shares*price"

        if np.isfinite(inferred_value):
            p.portfolio_value = float(inferred_value)
            print(f"{YELLOW}Inferred portfolio_value=${p.portfolio_value:,.2f} from holdings ({inferred_source}){NC}")
        else:
            p.portfolio_value = 0.0
            if p.verbose:
                print(f"{YELLOW}⚠️ Could not infer portfolio_value from holdings; defaulting to 0.0{NC}")
    if not portfolio_df.empty:
        portfolio_df['pos_value'] = portfolio_df['shares'] * portfolio_df['last_close']
        portfolio_df['live_risk_dollars'] = portfolio_df['live_risk_per_share'] * portfolio_df['shares'].abs()

        n_positions = len(portfolio_df)
        gross_exposure_dollars = np.nansum(portfolio_df['pos_value'].abs())
        gross_exposure_pct = (gross_exposure_dollars / p.portfolio_value) * 100 if p.portfolio_value != 0 else np.nan
        net_exposure_dollars = np.nansum(portfolio_df['pos_value'])
        net_exposure_pct = (net_exposure_dollars / p.portfolio_value) * 100 if p.portfolio_value != 0 else np.nan
        max_position_pct = (portfolio_df['pos_value'].abs().max() / p.portfolio_value) * 100 if p.portfolio_value != 0 else np.nan
        total_risk_dollars = np.nansum(portfolio_df['live_risk_dollars'].abs())
        portfolio_risk_pct = (total_risk_dollars / p.portfolio_value) * 100 if p.portfolio_value != 0 else np.nan
        max_position_risk_pct = ((portfolio_df['live_risk_per_share'] * portfolio_df['shares'].abs()).max() / p.portfolio_value) * 100 if p.portfolio_value != 0 else np.nan
        avg_atr_pct = portfolio_df['atr_pct'].mean()  # percent units
        avg_atr_frac = portfolio_df['atr_frac'].mean() if 'atr_frac' in portfolio_df.columns else np.nan

        decision_counts = portfolio_df.get('professional_decision')
        n_exit = int((decision_counts == 'EXIT').sum()) if decision_counts is not None else 0
        n_reduce = int((decision_counts == 'REDUCE').sum()) if decision_counts is not None else 0
        n_hold = int((decision_counts == 'HOLD').sum()) if decision_counts is not None else 0

        port_risk = pd.DataFrame([{
            'n_positions': n_positions,
            'gross_exposure_$': gross_exposure_dollars,
            'gross_exposure_%': gross_exposure_pct,
            'net_exposure_$': net_exposure_dollars,
            'net_exposure_%': net_exposure_pct,
            'max_position_%': max_position_pct,
            'total_risk_$': total_risk_dollars,
            'portfolio_risk_%': portfolio_risk_pct,
            'max_position_risk_%': max_position_risk_pct,
            'avg_atr_pct': avg_atr_pct,
            'avg_atr_frac': avg_atr_frac,
            'n_hold': n_hold,
            'n_reduce': n_reduce,
            'n_exit': n_exit,
        }])
    else:
        port_risk = pd.DataFrame(columns=[
            'n_positions', 'gross_exposure_$', 'gross_exposure_%', 'net_exposure_$', 'net_exposure_%',
            'max_position_%', 'total_risk_$', 'portfolio_risk_%', 'max_position_risk_%', 'avg_atr_pct', 'avg_atr_frac'
        ])

    # 3. Final Write
    p.out_xlsx.parent.mkdir(parents=True, exist_ok=True)

    # Write outputs. Prefer Excel if an engine is available; otherwise fall back to CSV.
    orders_df = pd.DataFrame(order_rows)
    if alignment_rows:
        align_df = pd.DataFrame(alignment_rows)
    else:
        empty_align_cols = [
            'ticker', 'shares', 'model_shares', 'model_entry', 'real_entry', 'entry_deviation_%',
            'entry_deviation_atr', 'timing_delay_days', 'bucket', 'readiness_pass', 'label',
            'signal_age_days', 'model_action_tier', 'model_readiness_pass', 'model_why', 'plan_status'
        ]
        align_df = pd.DataFrame(columns=empty_align_cols)

    # Try Excel engines in a stable order.
    excel_written = False
    for engine in ("xlsxwriter", "openpyxl"):
        try:
            with pd.ExcelWriter(p.out_xlsx, engine=engine) as writer:
                exit_df.to_excel(writer, sheet_name='Exit Plan', index=False)
                orders_df.to_excel(writer, sheet_name='Exit Orders', index=False)
                align_df.to_excel(writer, sheet_name='Trade Alignment', index=False)
                port_risk.to_excel(writer, sheet_name='Portfolio Risk', index=False)
            excel_written = True
            break
        except ModuleNotFoundError as e:
            if p.verbose:
                print(f"{YELLOW}⚠️ Excel engine '{engine}' not available ({e}). Trying next...{NC}")
        except Exception as e:
            # If an engine exists but writing fails for another reason, surface it.
            raise

    if not excel_written:
        # Fallback: write CSVs alongside the requested xlsx path.
        base = p.out_xlsx.with_suffix("")
        exit_csv = Path(str(base) + "_exit_plan.csv")
        orders_csv = Path(str(base) + "_exit_orders.csv")
        align_csv = Path(str(base) + "_trade_alignment.csv")
        risk_csv = Path(str(base) + "_portfolio_risk.csv")

        exit_df.to_csv(exit_csv, index=False)
        orders_df.to_csv(orders_csv, index=False)
        align_df.to_csv(align_csv, index=False)
        port_risk.to_csv(risk_csv, index=False)

        print(f"{YELLOW}⚠️ Neither xlsxwriter nor openpyxl is installed. Wrote CSV outputs instead:{NC}")
        print(f"{YELLOW}  - {exit_csv}{NC}")
        print(f"{YELLOW}  - {orders_csv}{NC}")
        print(f"{YELLOW}  - {align_csv}{NC}")
        print(f"{YELLOW}  - {risk_csv}{NC}")

    matched_plans = int((merged['_merge'] == 'both').sum())
    print(f"{GREEN}✅ Execution Audit Generated{NC}")
    print(f"{GREEN}As-of: {p.asof_date}{NC}")
    print(f"{GREEN}Holdings positions: {len(holdings)} | With model plan: {matched_plans}{NC}")
    if excel_written:
        print(f"{GREEN}Output (xlsx): {p.out_xlsx}{NC}")
    else:
        print(f"{GREEN}Output (csv base): {p.out_xlsx.with_suffix('')}{NC}")

if __name__ == "__main__":
    main()
