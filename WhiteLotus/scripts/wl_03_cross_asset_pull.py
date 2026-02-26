#!/usr/bin/env python3
"""
WhiteLotus - wl_03_cross_asset_pull.py

Step 3: Macro Regime & Divergence Check
"The Weather Report"

Goal:
Produce a robust macro risk regime + sizing multiplier for downstream steps.
This is NOT a trade signal. It is a position sizing / risk control layer.

Features (free data):
- Credit ratio: HYG/LQD
- Equity trend: SPY
- Volatility: ^VIX
- Breadth proxy: IWM/SPY
- Optional rates proxy: ^TNX (10Y)
- Return horizons: 1d, 5d, 10d
- Z-scores (rolling): credit_ratio (60d), VIX (60d), breadth (60d)
- Shock clamp: VIX spike forces size down
- Minimum history safety: if insufficient rows, output UNKNOWN and size down

Outputs:
- data/processed/features/macro_regime_<REQUESTED_DATE>.json  (alias for pipeline stability)
- data/processed/features/macro_regime_<EFFECTIVE_DATE>.json  (true last-trading-day macro)
- data/processed/features/macro_history_<EFFECTIVE_DATE>.csv   (includes derived features)

Free API Used:
- yfinance (SPY, IWM, HYG, LQD, ^VIX, optional ^TNX)
"""

import argparse
import sys
import datetime as dt
import json
from pathlib import Path
import warnings

try:
    import pandas as pd
    import numpy as np
    import yfinance as yf
except ImportError:
    print("ERROR: libraries missing. Run: pip install pandas yfinance numpy", file=sys.stderr)
    raise

warnings.simplefilter(action='ignore', category=FutureWarning)

# -----------------------------------------------------------------------------
# Configuration
# -----------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
OUTPUT_DIR = DATA_DIR / "processed" / "features"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

# The "Truth Tellers"
# Note: ^TNX is optional (rates context). If it fails to download, we continue without rates.
MACRO_TICKERS = [
    'SPY',   # S&P 500 (The Market)
    'IWM',   # Russell 2000 (Breadth / Risk Appetite)
    'HYG',   # High Yield Bonds (Risk Capital)
    'LQD',   # Investment Grade Bonds (Safety Capital)
    '^VIX',  # Volatility Index (Fear)
    '^TNX',  # 10Y yield index (Rates context, optional)
]

# -----------------------------------------------------------------------------
# Quant Logic
# -----------------------------------------------------------------------------

def calculate_regime(df: pd.DataFrame) -> dict:
    """Determine macro regime and a sizing multiplier.

    Inputs: df with columns for at least SPY, IWM, HYG, LQD, ^VIX.
    Optional: ^TNX.

    Output: dict with regime, confidence, sizer multiplier, reason, flags, metrics, and components.
    """
    import math

    required = ['SPY', 'IWM', 'HYG', 'LQD', '^VIX']
    missing = [c for c in required if c not in df.columns]
    if missing:
        return {
            "date": None,
            "regime": "UNKNOWN",
            "confidence": 0.0,
            "sizer_multiplier": 0.25,
            "reason": f"Missing required macro series: {missing}",
            "flags": {"missing_series": True},
            "metrics": {},
            "components": {},
        }

    # Need enough history for rolling features.
    min_rows = 80
    if len(df) < min_rows:
        latest = df.iloc[-1]
        return {
            "date": str(latest.name.date()) if hasattr(latest.name, "date") else str(latest.name),
            "regime": "UNKNOWN",
            "confidence": 0.2,
            "sizer_multiplier": 0.25,
            "reason": f"Insufficient macro history ({len(df)} rows < {min_rows}).",
            "flags": {"insufficient_history": True},
            "metrics": {
                "spy_price": float(latest['SPY']),
                "vix_level": float(latest['^VIX']),
            },
            "components": {},
        }

    out = df.copy()

    # --- Core ratios ---
    out['credit_ratio'] = out['HYG'] / out['LQD']
    out['breadth_ratio'] = out['IWM'] / out['SPY']

    # --- Returns (log returns for stability) ---
    def _logret(s: pd.Series, n: int) -> pd.Series:
        return np.log(s / s.shift(n))

    for n in (1, 5, 10):
        out[f'spy_r{n}'] = _logret(out['SPY'], n)
        out[f'credit_r{n}'] = _logret(out['credit_ratio'], n)
        out[f'breadth_r{n}'] = _logret(out['breadth_ratio'], n)
        out[f'vix_r{n}'] = _logret(out['^VIX'], n)
        if '^TNX' in out.columns:
            out[f'tnx_r{n}'] = _logret(out['^TNX'], n)

    # --- Rolling z-scores (60d) on 5d changes ---
    def _zscore_by_rolling(x: pd.Series, win: int) -> pd.Series:
        mu = x.rolling(win).mean()
        sd = x.rolling(win).std(ddof=0)
        return (x - mu) / (sd.replace(0, np.nan))

    out['credit_z'] = _zscore_by_rolling(out['credit_r5'], 60)
    out['vix_z'] = _zscore_by_rolling(out['vix_r5'], 60)
    out['breadth_z'] = _zscore_by_rolling(out['breadth_r5'], 60)

    # --- Trend booleans (20d SMA) ---
    out['spy_trend'] = out['SPY'] > out['SPY'].rolling(20).mean()
    out['credit_trend'] = out['credit_ratio'] > out['credit_ratio'].rolling(20).mean()
    out['vix_trend_good'] = out['^VIX'] < out['^VIX'].rolling(20).mean()  # lower is better
    out['breadth_trend'] = out['breadth_ratio'] > out['breadth_ratio'].rolling(20).mean()

    latest = out.iloc[-1]

    # --- Divergences ---
    bearish_div = bool(latest['spy_trend'] and (not latest['credit_trend']))
    bullish_div = bool((not latest['spy_trend']) and latest['credit_trend'])

    # --- Shock clamp (VIX spike) ---
    # If VIX 5d move is extreme, clamp size down regardless of trend.
    vix_spike = bool((latest.get('vix_r5', 0.0) > math.log(1.25)) or (latest.get('vix_z', 0.0) >= 2.0))

    # --- Breadth weakness (risk-off early warning) ---
    breadth_weak = bool((not latest['breadth_trend']) and (latest.get('breadth_z', 0.0) <= -1.0))

    # --- Regime scoring ---
    # Base regime from alignment of SPY, credit, VIX
    regime = "CHOP"
    confidence = 0.4
    sizer_mult = 0.3
    reason = "Mixed signals."

    if latest['spy_trend'] and latest['credit_trend'] and latest['vix_trend_good']:
        regime = "RISK_ON"
        confidence = 0.9
        sizer_mult = 1.0
        reason = "Green Light: Equities, Credit, and Vol align bullishly."
    elif (not latest['spy_trend']) and (not latest['credit_trend']) and (not latest['vix_trend_good']):
        regime = "RISK_OFF"
        confidence = 0.95
        sizer_mult = 0.0
        reason = "Red Light: Equities/credit breaking down and vol elevated."
    elif bearish_div:
        regime = "WARNING_DIV"
        confidence = 0.7
        sizer_mult = 0.25
        reason = "Trap Warning: Stocks up but credit weak."
    elif bullish_div:
        regime = "ACCUMULATION"
        confidence = 0.7
        sizer_mult = 0.5
        reason = "Positive Divergence: Stocks weak but credit strengthening."

    # Breadth downgrade
    if breadth_weak and regime in ("RISK_ON", "ACCUMULATION"):
        confidence = min(confidence, 0.65)
        sizer_mult = min(sizer_mult, 0.5)
        reason += " Breadth weak (IWM/SPY falling)."

    # Shock clamp always applies
    if vix_spike:
        confidence = min(confidence, 0.6)
        sizer_mult = min(sizer_mult, 0.25)
        reason += " VIX shock clamp active."

    # Rates context (optional): large upward move in ^TNX is a headwind for high-duration risk.
    tnx_up = False
    tnx_r5 = None
    if '^TNX' in out.columns and not pd.isna(latest.get('tnx_r5', np.nan)):
        tnx_r5 = float(latest['tnx_r5'])
        tnx_up = bool(tnx_r5 > math.log(1.05))
        if tnx_up:
            # mild clamp, not a hard regime flip
            sizer_mult = min(sizer_mult, 0.75)
            confidence = min(confidence, 0.8)
            reason += " Rates rising (^TNX up 5d)."

    return {
        "date": str(latest.name.date()) if hasattr(latest.name, "date") else str(latest.name),
        "regime": regime,
        "confidence": float(confidence),
        "sizer_multiplier": float(sizer_mult),
        "reason": reason,
        "flags": {
            "vix_spike": bool(vix_spike),
            "breadth_weak": bool(breadth_weak),
            "is_bearish_divergence": bool(bearish_div),
            "is_bullish_divergence": bool(bullish_div),
            "tnx_up_5d": bool(tnx_up),
        },
        "metrics": {
            "spy_price": float(latest['SPY']),
            "vix_level": float(latest['^VIX']),
            "credit_ratio": float(latest['credit_ratio']),
            "breadth_ratio": float(latest['breadth_ratio']),
        },
        "components": {
            "spy_trend": bool(latest['spy_trend']),
            "credit_trend": bool(latest['credit_trend']),
            "vix_trend_good": bool(latest['vix_trend_good']),
            "breadth_trend": bool(latest['breadth_trend']),
            "credit_z": None if pd.isna(latest['credit_z']) else float(latest['credit_z']),
            "vix_z": None if pd.isna(latest['vix_z']) else float(latest['vix_z']),
            "breadth_z": None if pd.isna(latest['breadth_z']) else float(latest['breadth_z']),
            "spy_r5": None if pd.isna(latest['spy_r5']) else float(latest['spy_r5']),
            "credit_r5": None if pd.isna(latest['credit_r5']) else float(latest['credit_r5']),
            "breadth_r5": None if pd.isna(latest['breadth_r5']) else float(latest['breadth_r5']),
            "vix_r5": None if pd.isna(latest['vix_r5']) else float(latest['vix_r5']),
            "tnx_r5": tnx_r5,
        },
    }

# -----------------------------------------------------------------------------
# Main Execution
# -----------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="WhiteLotus Step 3: Macro Regime")
    parser.add_argument("--date", default="today", help="YYYY-MM-DD or 'today'")
    args = parser.parse_args()
    
    date_str = dt.date.today().isoformat() if args.date == "today" else args.date

    try:
        target_date = dt.date.fromisoformat(date_str)
    except Exception:
        print(f"[wl_03] ERROR: invalid --date '{date_str}'. Use YYYY-MM-DD or 'today'.", file=sys.stderr)
        return 1

    print(f"[wl_03] Pulling macro data for {len(MACRO_TICKERS)} proxies...")
    
    # 1. Download Data (Two years to cover rolling windows)
    try:
        data = yf.download(MACRO_TICKERS, period="2y", group_by='ticker', progress=False, auto_adjust=True, threads=True)
    except Exception as e:
        print(f"[wl_03] CRITICAL: yfinance failed. {e}", file=sys.stderr)
        return 1

    # 2. Extract 'Close' prices into a clean DataFrame
    # yfinance returns a MultiIndex for multiple tickers
    df_clean = pd.DataFrame(index=data.index)

    def _has_ticker(mi: pd.MultiIndex, t: str) -> bool:
        try:
            return t in mi.get_level_values(0)
        except Exception:
            return False

    if isinstance(data.columns, pd.MultiIndex):
        for t in MACRO_TICKERS:
            if _has_ticker(data.columns, t) and ('Close' in data[t].columns):
                df_clean[t] = data[t]['Close']
    else:
        # Single-ticker edge case
        if 'Close' in data.columns:
            # This case won't happen often given our list, but keep it safe.
            df_clean[MACRO_TICKERS[0]] = data['Close']

    # Drop tickers that are entirely missing (common for ^TNX depending on region/data source)
    missing_cols = [c for c in MACRO_TICKERS if c not in df_clean.columns]
    if missing_cols:
        print(f"[wl_03] Warning: missing series from yfinance: {missing_cols}")

    # Require the core set to proceed
    core = ['SPY', 'IWM', 'HYG', 'LQD', '^VIX']
    if any(c not in df_clean.columns for c in core):
        print(f"[wl_03] CRITICAL: missing required core macro series. Have={list(df_clean.columns)}", file=sys.stderr)
        return 1

    df_clean = df_clean.dropna(subset=core).copy()

    # IMPORTANT: Make the output consistent with the requested date.
    # yfinance returns data up to "today"; we must cut history at target_date.
    df_clean.index = pd.to_datetime(df_clean.index)
    df_clean = df_clean.loc[df_clean.index.date <= target_date].copy()
    if df_clean.empty:
        print(f"[wl_03] ERROR: no macro rows available on/before {date_str} after cleaning.", file=sys.stderr)
        return 1

    # If the requested date is not a trading day, we still use the most recent row <= target_date.
    effective_date = df_clean.index[-1].date()
    if effective_date != target_date:
        print(f"[wl_03] Note: {date_str} is not a trading day. Using last available macro date {effective_date}.")

    requested_date = target_date

    # 3. Calculate Regime
    print("[wl_03] Calculating Credit Ratios and Divergences...")
    regime_data = calculate_regime(df_clean)

    regime_data["requested_date"] = requested_date.isoformat()
    regime_data["effective_date"] = effective_date.isoformat()
    # regime_data["date"] remains the effective date as before

    # Build enriched history for debugging and downstream research
    hist = df_clean.copy()
    hist['credit_ratio'] = hist['HYG'] / hist['LQD']
    hist['breadth_ratio'] = hist['IWM'] / hist['SPY']

    def _logret(s: pd.Series, n: int) -> pd.Series:
        return np.log(s / s.shift(n))

    for n in (1, 5, 10):
        hist[f'spy_r{n}'] = _logret(hist['SPY'], n)
        hist[f'credit_r{n}'] = _logret(hist['credit_ratio'], n)
        hist[f'breadth_r{n}'] = _logret(hist['breadth_ratio'], n)
        hist[f'vix_r{n}'] = _logret(hist['^VIX'], n)
        if '^TNX' in hist.columns:
            hist[f'tnx_r{n}'] = _logret(hist['^TNX'], n)

    def _zscore_by_rolling(x: pd.Series, win: int) -> pd.Series:
        mu = x.rolling(win).mean()
        sd = x.rolling(win).std(ddof=0)
        return (x - mu) / (sd.replace(0, np.nan))

    hist['credit_z'] = _zscore_by_rolling(hist['credit_r5'], 60)
    hist['vix_z'] = _zscore_by_rolling(hist['vix_r5'], 60)
    hist['breadth_z'] = _zscore_by_rolling(hist['breadth_r5'], 60)

    hist['spy_trend'] = hist['SPY'] > hist['SPY'].rolling(20).mean()
    hist['credit_trend'] = hist['credit_ratio'] > hist['credit_ratio'].rolling(20).mean()
    hist['vix_trend_good'] = hist['^VIX'] < hist['^VIX'].rolling(20).mean()
    hist['breadth_trend'] = hist['breadth_ratio'] > hist['breadth_ratio'].rolling(20).mean()

    out_json_effective = OUTPUT_DIR / f"macro_regime_{effective_date.isoformat()}.json"
    out_json_requested = OUTPUT_DIR / f"macro_regime_{requested_date.isoformat()}.json"
    out_csv = OUTPUT_DIR / f"macro_history_{effective_date.isoformat()}.csv"

    # Save the detailed history for debugging/charting (effective date)
    hist.to_csv(out_csv, index_label="date")

    # Save the decision JSON (effective date)
    with open(out_json_effective, 'w') as f:
        json.dump(regime_data, f, indent=2)

    # Save alias JSON (requested date) for downstream stability
    if out_json_requested != out_json_effective:
        with open(out_json_requested, 'w') as f:
            json.dump(regime_data, f, indent=2)

    print(f"[wl_03] Done.")
    print(f"         Effective Date: {effective_date}")
    print(f"         Regime: {regime_data['regime']}")
    print(f"         Sizer Mult: {regime_data['sizer_multiplier']}x")
    print(f"         Reason: {regime_data['reason']}")
    print(f"         Saved to (effective):  {out_json_effective}")
    if out_json_requested != out_json_effective:
        print(f"         Saved to (requested): {out_json_requested}")

    return 0

if __name__ == "__main__":
    sys.exit(main())
