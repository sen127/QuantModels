#!/usr/bin/env python3
"""
WhiteLotus - wl_01_options_scan.py

Step 1: Options anomaly scan over the downloaded full chains (Step 0 output).

What this script does (and does not do):
- Computes structural features from full option chains: OI/volume aggregates, simple wall proxies, and a dealer-GEX proxy.
- Flags a small set of anomalies for human review.
- Does NOT generate trades. It outputs features for later scoring (wl_06) and signal logic (wl_07).

Inputs:
- Questrade mode: market_data/processed/options/questrade/options_YYYY-MM-DD.parquet (or .csv)
- WRDS mode: data/wrds/options/wrds_ivydb_options.csv (+ optional spot from data/wrds/options/wrds_ivydb_security_prices.csv)

Outputs:
- data/processed/features/features_YYYY-MM-DD.parquet (per-ticker features)
- data/processed/features/anomalies_YYYY-MM-DD.csv (subset flagged for review)
"""

import argparse
import sys
import datetime as dt
import warnings
from pathlib import Path
import numpy as np
import math

try:
    import pandas as pd
except ImportError:
    print("ERROR: pandas is required. pip install pandas pyarrow", file=sys.stderr)
    raise

# Suppress divide by zero warnings in vector ops
warnings.filterwarnings("ignore", category=RuntimeWarning)

# -----------------------------------------------------------------------------
# Configuration
# -----------------------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[2]
ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
MARKET_DATA_DIR = REPO_ROOT / "market_data"
INPUT_DIR = MARKET_DATA_DIR / "processed" / "options" / "questrade"
OUTPUT_DIR = DATA_DIR / "processed" / "features"

# Additional WRDS config
WRDS_DIR = DATA_DIR / "wrds"
WRDS_OPTIONS_FILE = WRDS_DIR / "options" / "wrds_ivydb_options.csv"
WRDS_SECURITY_PRICES_FILE = WRDS_DIR / "options" / "wrds_ivydb_security_prices.csv"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


# -----------------------------------------------------------------------------
# Quant Logic / Math
# -----------------------------------------------------------------------------

# --- Helper: DTE, Tenor Buckets, History Features ---

def _safe_dt_from_iso(x: str) -> dt.datetime:
    try:
        return dt.datetime.fromisoformat(str(x).replace("Z", "+00:00"))
    except Exception:
        return dt.datetime.min


def add_dte_columns(df: pd.DataFrame, date_str: str) -> pd.DataFrame:
    """Ensure a numeric `dte` (days-to-expiry) column exists.

    Accepts vendor variants:
    - dte
    - daysToExpiry
    - expiryDate (ISO string)
    - expiry (ISO string)
    """
    df = df.copy()

    # Vendor variant: some pipelines store the expiry ISO string in `expiry`
    # Normalize it to `expiryDate` for downstream parsing.
    if "expiry" in df.columns and "expiryDate" not in df.columns:
        df["expiryDate"] = df["expiry"]

    if "dte" in df.columns:
        df["dte"] = pd.to_numeric(df["dte"], errors="coerce").fillna(0.0)
        return df

    if "daysToExpiry" in df.columns:
        df["dte"] = pd.to_numeric(df["daysToExpiry"], errors="coerce").fillna(0.0)
        return df

    if "expiryDate" in df.columns:
        try:
            base_date = dt.date.fromisoformat(date_str)
        except Exception:
            base_date = dt.date.today()

        # Robust vectorized parsing. Works for strings like '2026-01-19',
        # full ISO datetimes, and values with 'Z'.
        exp = pd.to_datetime(df["expiryDate"], errors="coerce", utc=True)
        df["dte"] = (exp.dt.date - base_date).apply(lambda x: float(getattr(x, "days", 0)))
        df["dte"] = pd.to_numeric(df["dte"], errors="coerce").fillna(0.0)
        return df

    # default
    df["dte"] = 0.0
    return df

# -----------------------------------------------------------------------------
# WRDS IvyDB Normalization and Synthetic NDF
# -----------------------------------------------------------------------------

def _pick_col(df: pd.DataFrame, candidates: list[str]) -> str | None:
    """Return the first candidate column name present in df.columns, else None."""
    for c in candidates:
        if c in df.columns:
            return c
    return None

def _normalize_wrds_options(df: pd.DataFrame) -> pd.DataFrame:
    """Normalize WRDS/IvyDB options dataframe to standard columns."""
    df = df.copy()
    # Find columns
    date_col = _pick_col(df, ["date", "caldt", "trade_date", "quotedate", "quote_date"])
    ticker_col = _pick_col(df, ["ticker", "secid_ticker", "symbol", "underlying", "underlying_symbol"])
    cp_col = _pick_col(df, ["cp_flag", "cp", "putcall", "put_call", "call_put"])
    expiry_col = _pick_col(df, ["exdate", "expiry", "expiration", "expiration_date", "expdate"])
    strike_col = _pick_col(df, ["strike_price", "strike", "strikeprc", "strikepr"])
    oi_col = _pick_col(df, ["open_interest", "openint", "oi", "openInterest"])
    vol_col = _pick_col(df, ["volume", "vol", "option_volume"])
    delta_col = _pick_col(df, ["delta", "opt_delta"])
    spot_col = _pick_col(df, ["spot", "underlying_price", "under_prc", "underlying_last", "price"])

    # Build normalized DataFrame
    out = pd.DataFrame()
    # Date
    if date_col:
        out["date"] = pd.to_datetime(df[date_col], errors="coerce").dt.strftime("%Y-%m-%d")
    else:
        out["date"] = ""
    # Ticker
    if ticker_col:
        out["ticker"] = df[ticker_col].astype(str).str.upper().str.strip()
    else:
        out["ticker"] = ""
    # cp normalization
    if cp_col:
        cp_raw = df[cp_col]
        # Try mapping
        cp_norm = cp_raw.astype(str).str.upper().str.strip()
        # Numeric mapping
        if cp_norm.str.isdigit().any() or cp_raw.dtype.kind in "if":
            cp_norm = cp_raw.astype(float).map(lambda x: "C" if x == 1 else ("P" if x == -1 else ""))
        else:
            cp_norm = cp_norm.replace({"CALL": "C", "PUT": "P"})
            cp_norm = cp_norm.where(cp_norm.isin(["C", "P"]), "")
        out["cp"] = cp_norm
    else:
        out["cp"] = ""
    # expiryDate normalization
    if expiry_col:
        exp_raw = df[expiry_col]
        # If numeric like 20250117, convert
        if pd.api.types.is_numeric_dtype(exp_raw) or exp_raw.astype(str).str.isnumeric().all():
            exp_dt = pd.to_datetime(exp_raw, format="%Y%m%d", errors="coerce")
        else:
            exp_dt = pd.to_datetime(exp_raw, errors="coerce")
        out["expiryDate"] = exp_dt.dt.strftime("%Y-%m-%d")
    else:
        out["expiryDate"] = ""
    # strike normalization
    if strike_col:
        strikes = pd.to_numeric(df[strike_col], errors="coerce").fillna(0.0)
        med_strike = strikes.median()
        if med_strike > 10000:
            strikes = strikes / 1000.0
        elif med_strike > 1000:
            strikes = strikes / 100.0
        out["strike"] = strikes
    else:
        out["strike"] = 0.0
    # openInterest
    if oi_col:
        out["openInterest"] = pd.to_numeric(df[oi_col], errors="coerce").fillna(0.0)
    else:
        out["openInterest"] = 0.0
    # volume
    if vol_col:
        out["volume"] = pd.to_numeric(df[vol_col], errors="coerce").fillna(0.0)
    else:
        out["volume"] = 0.0
    # delta
    if delta_col:
        out["delta"] = pd.to_numeric(df[delta_col], errors="coerce").fillna(0.0)
    else:
        out["delta"] = 0.0
    # spot
    if spot_col:
        out["spot"] = pd.to_numeric(df[spot_col], errors="coerce").fillna(0.0)
    else:
        out["spot"] = 0.0
    # Drop rows where ticker is empty
    out = out[out["ticker"] != ""]
    return out

def compute_wrds_synthetic_ndf(wrds_norm: pd.DataFrame, date_str: str) -> tuple[pd.Series, str, str]:
    """Compute synthetic net delta flow from WRDS/IvyDB for date_str vs prev trading date."""
    # Find all available dates
    dates = pd.to_datetime(wrds_norm["date"], errors="coerce")
    today_dt = pd.to_datetime(date_str)
    prev_dates = dates[dates < today_dt]
    if prev_dates.empty:
        return pd.Series(dtype=float), "", "wrds_synth_delta_oi"
    prev_date = prev_dates.max()
    prev_date_str = prev_date.strftime("%Y-%m-%d")
    # Filter to today and prev
    today = wrds_norm[wrds_norm["date"] == date_str].copy()
    prev = wrds_norm[wrds_norm["date"] == prev_date_str].copy()
    # Build contract key
    key_cols = [c for c in ["ticker", "cp", "strike", "expiryDate"] if c in wrds_norm.columns]
    if not key_cols:
        return pd.Series(dtype=float), prev_date_str, "wrds_synth_delta_oi"
    # Prepare positions
    today_pos = today[key_cols + ["delta", "openInterest"]].copy()
    prev_pos = prev[key_cols + ["delta", "openInterest"]].copy()
    today_pos["pos_today"] = today_pos["delta"] * today_pos["openInterest"]
    prev_pos["pos_prev"] = prev_pos["delta"] * prev_pos["openInterest"]
    # Outer merge on contract key
    merged = pd.merge(
        today_pos[key_cols + ["pos_today"]],
        prev_pos[key_cols + ["pos_prev"]],
        on=key_cols,
        how="outer",
    )
    merged["pos_today"] = merged["pos_today"].fillna(0.0)
    merged["pos_prev"] = merged["pos_prev"].fillna(0.0)
    merged["dpos"] = merged["pos_today"] - merged["pos_prev"]
    # Aggregate by ticker
    if "ticker" not in merged.columns:
        return pd.Series(dtype=float), prev_date_str, "wrds_synth_delta_oi"
    agg = merged.groupby("ticker").agg(
        ndf_raw=("dpos", "sum"),
        den=("pos_today", lambda x: np.sum(np.abs(x)) + 1e-9)
    )
    agg["ndf_norm"] = agg["ndf_raw"] / agg["den"]
    agg["ndf_norm"] = agg["ndf_norm"].clip(-1, 1)
    return agg["ndf_norm"], prev_date_str, "wrds_synth_delta_oi"


def tenor_bucket(dte: float, near_days: int = 7) -> str:
    """Bucket by tenor.

    Notes:
    - With Questrade, true 0DTE is often absent in the dump. We treat dte<=1 as "near-0DTE".
    - `near_days` defines the "near-dated" bucket used to separate short-dated flow from longer-dated positioning.
    """
    try:
        d = float(dte)
    except Exception:
        d = 0.0

    # Near-0DTE (0 or 1 day)
    if d <= 1:
        return "dte_0_1"

    # Near-dated weekly-ish flow
    if d <= float(max(2, int(near_days))):
        return "dte_2_near"

    # Medium tenor
    if d <= 45:
        return "dte_8_45"
    if d <= 180:
        return "dte_46_180"
    return "dte_181_plus"


def attach_history_features(results: pd.DataFrame, date_str: str, history_path: Path, window: int = 60) -> pd.DataFrame:
    """Add persistence (deltas) and z-scores using a lightweight per-ticker history file.

    Writes/updates a single history parquet in OUTPUT_DIR.
    """
    out = results.copy()
    out["date"] = date_str

    if history_path.exists():
        try:
            hist = pd.read_parquet(history_path)
        except Exception:
            hist = pd.DataFrame()
    else:
        hist = pd.DataFrame()

    keep_cols = [
        "date",
        "ticker",
        "total_vol",
        "total_oi",
        "fresh_flow_vol",
        "vol_to_oi_total",
        "gex_per_spot_pct",
    ]

    # Keep only what we need from history
    if not hist.empty:
        for c in keep_cols:
            if c not in hist.columns:
                hist[c] = np.nan
        hist = hist[keep_cols].copy()
        hist["date"] = hist["date"].astype(str)
        hist["ticker"] = hist["ticker"].astype(str).str.upper().str.strip()

    # Append today's snapshot
    today_snap = out[[c for c in keep_cols if c in out.columns]].copy()
    today_snap["date"] = date_str
    today_snap["ticker"] = today_snap["ticker"].astype(str).str.upper().str.strip()

    if hist.empty:
        hist2 = today_snap
    else:
        hist2 = pd.concat([hist, today_snap], ignore_index=True)

    # De-dup: keep last row for (ticker, date)
    hist2 = hist2.sort_values(["ticker", "date"]).drop_duplicates(["ticker", "date"], keep="last")

    # Persist history (bounded window per ticker)
    if window and window > 0:
        hist2["_date_sort"] = pd.to_datetime(hist2["date"], errors="coerce")
        hist2 = (
            hist2.sort_values(["ticker", "_date_sort"])
            .groupby("ticker", as_index=False, group_keys=False)
            .tail(int(window) + 5)  # small buffer
            .drop(columns=["_date_sort"], errors="ignore")
        )

    try:
        hist2.to_parquet(history_path, index=False)
    except Exception:
        # If parquet fails, do not block the pipeline.
        pass

    # Compute deltas vs most recent prior date per ticker
    hist2["_date_sort"] = pd.to_datetime(hist2["date"], errors="coerce")
    hist2 = hist2.sort_values(["ticker", "_date_sort"])

    prev = hist2.groupby("ticker").shift(1)
    hist2["prev_date"] = prev["date"]
    for c in ["total_vol", "total_oi", "fresh_flow_vol", "vol_to_oi_total", "gex_per_spot_pct"]:
        if c in hist2.columns:
            hist2[f"d_{c}"] = hist2[c] - prev[c]

    # Z-scores over trailing window (exclude today by using history up to prev)
    def _zscore(s: pd.Series) -> pd.Series:
        # rolling mean/std, min periods 10 to avoid garbage
        rmean = s.rolling(window=window, min_periods=min(10, max(1, window // 6))).mean()
        rstd = s.rolling(window=window, min_periods=min(10, max(1, window // 6))).std(ddof=0)
        z = (s - rmean) / (rstd.replace(0.0, np.nan))
        return z.replace([np.inf, -np.inf], np.nan).fillna(0.0)

    for c in ["fresh_flow_vol", "vol_to_oi_total", "gex_per_spot_pct"]:
        if c in hist2.columns:
            # Use transform to keep index aligned (apply() returns a MultiIndex and breaks assignment)
            hist2[f"z_{c}"] = hist2.groupby("ticker")[c].transform(_zscore)

    # Pull today's enriched rows back onto current results
    enriched_today = hist2[hist2["date"] == date_str].copy()
    join_cols = [
        "ticker",
        "prev_date",
        "d_total_vol",
        "d_total_oi",
        "d_fresh_flow_vol",
        "d_vol_to_oi_total",
        "d_gex_per_spot_pct",
        "z_fresh_flow_vol",
        "z_vol_to_oi_total",
        "z_gex_per_spot_pct",
    ]
    for c in join_cols:
        if c not in enriched_today.columns:
            enriched_today[c] = np.nan

    out = out.merge(enriched_today[join_cols], on="ticker", how="left")
    return out

def calculate_gex(df: pd.DataFrame, contract_multiplier: float = 100.0) -> pd.DataFrame:
    """Compute a dealer-GEX proxy per contract and attach to rows.

    IMPORTANT:
    - This is a proxy. Questrade-provided gamma conventions may vary.
    - We treat Calls as +1 and Puts as -1 for a *structure* view.

    GEX proxy per row:
      gex_notional = gamma * openInterest * contract_multiplier * spot * gex_factor
    """
    df = df.copy()

    # Ensure required columns exist
    for col in ["cp", "gamma", "openInterest", "spot", "strike", "volume"]:
        if col not in df.columns:
            df[col] = 0.0 if col != "cp" else ""

    # Normalize dtypes
    df["cp"] = df["cp"].astype(str)
    df["cp_u"] = df["cp"].str.upper().str.strip()

    for col in ["gamma", "openInterest", "spot", "strike", "volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0.0)

    # +1 for Calls, -1 for Puts, 0 otherwise
    df["gex_factor"] = np.where(df["cp_u"] == "C", 1.0, np.where(df["cp_u"] == "P", -1.0, 0.0))

    # Proxy for dealer gamma exposure per 1% underlying move (dollar-gamma style proxy)
    # Typical scaling uses spot^2 * 0.01.
    df["gex_notional"] = (
        df["gamma"]
        * df["openInterest"]
        * float(contract_multiplier)
        * (df["spot"] ** 2)
        * 0.01
        * df["gex_factor"]
    )

    return df

def analyze_ticker_structure(group: pd.DataFrame, args: argparse.Namespace) -> pd.Series:
    """Aggregates a single ticker's full chain into feature scalars.

    Notes:
    - "Walls" here are computed from OI by strike (call_wall / put_wall).
    - Net GEX walls are also provided (net_gex_wall_pos / net_gex_wall_neg).
    """
    # Robust spot: use median spot across rows (some vendors repeat spot per row)
    spot = float(group["spot"].median()) if ("spot" in group.columns and not group.empty) else 0.0
    if spot <= 0:
        return pd.Series({
            "spot": 0.0,
            "net_gex": 0.0,
            "gross_gex": 0.0,
            "gex_per_spot_pct": 0.0,
            "call_wall": 0.0,
            "put_wall": 0.0,
            "net_gex_wall_pos": 0.0,
            "net_gex_wall_neg": 0.0,
            "dist_to_call_wall_pct": 0.0,
            "dist_to_put_wall_pct": 0.0,
            "dist_to_net_gex_wall_pos_pct": 0.0,
            "dist_to_net_gex_wall_neg_pct": 0.0,
            "total_vol": 0.0,
            "total_oi": 0.0,
            "vol_to_oi_total": 0.0,
            "pcr_vol": 0.0,
            "pcr_oi": 0.0,
            "fresh_flow_vol": 0.0,
            "deep_itm_call_vol": 0.0,
            "otm_call_vol": 0.0,
            "call_vol": 0.0,
            "put_vol": 0.0,
            "call_oi": 0.0,
            "put_oi": 0.0,
            "cp_vol_imbalance": 0.0,
            "cp_oi_imbalance": 0.0,
            "net_delta_flow": 0.0,
            "ndf_source": "proxy_call_put",
        })

    # --- 1) Basic splits ---
    cp_col = "cp_u" if "cp_u" in group.columns else "cp"
    calls = group[group[cp_col].astype(str).str.upper().str.strip() == "C"].copy()
    puts = group[group[cp_col].astype(str).str.upper().str.strip() == "P"].copy()

    # --- Tenor bucketing (0DTE vs longer-dated) ---
    if "dte" in group.columns:
        dte_s = pd.to_numeric(group["dte"], errors="coerce").fillna(0.0)
    else:
        dte_s = pd.Series([0.0] * len(group), index=group.index)

    tmp = group.copy()
    tmp["dte"] = dte_s
    tmp["tenor_bucket"] = tmp["dte"].apply(lambda x: tenor_bucket(x, near_days=int(args.near_dte_days)))

    bucket_rows = {}
    for b in ["dte_0_1", "dte_2_near", "dte_8_45", "dte_46_180", "dte_181_plus"]:
        g_b = tmp[tmp["tenor_bucket"] == b]
        bucket_rows[f"{b}_vol"] = float(g_b["volume"].sum()) if not g_b.empty else 0.0
        bucket_rows[f"{b}_oi"] = float(g_b["openInterest"].sum()) if not g_b.empty else 0.0

        fresh_b_mask = (
            (g_b["volume"] > g_b["openInterest"] * float(args.fresh_flow_mult))
            & (g_b["volume"] > float(args.fresh_flow_min_vol))
        )
        bucket_rows[f"{b}_fresh_flow_vol"] = float(g_b[fresh_b_mask]["volume"].sum()) if not g_b.empty else 0.0

    # Convenience aggregates
    # - non0dte: excludes near-0DTE (dte<=1)
    non0 = tmp[tmp["tenor_bucket"] != "dte_0_1"]
    non0_total_vol = float(non0["volume"].sum()) if not non0.empty else 0.0
    non0_total_oi = float(non0["openInterest"].sum()) if not non0.empty else 0.0

    # - near vs non-near: separates short-dated flow from longer-dated positioning
    near_mask = tmp["dte"] <= float(max(2, int(args.near_dte_days)))
    near = tmp[near_mask]
    nonnear = tmp[~near_mask]

    near_total_vol = float(near["volume"].sum()) if not near.empty else 0.0
    near_total_oi = float(near["openInterest"].sum()) if not near.empty else 0.0

    nonnear_total_vol = float(nonnear["volume"].sum()) if not nonnear.empty else 0.0
    nonnear_total_oi = float(nonnear["openInterest"].sum()) if not nonnear.empty else 0.0

    total_vol = float(group["volume"].sum())
    total_oi = float(group["openInterest"].sum())
    vol_to_oi_total = float(total_vol) / (float(total_oi) + 1.0)

    call_vol = float(calls["volume"].sum())
    put_vol = float(puts["volume"].sum())
    call_oi = float(calls["openInterest"].sum())
    put_oi = float(puts["openInterest"].sum())

    # Call/Put imbalance proxies (bounded to [-1, 1])
    # These are the best we can do with free/public chain snapshots when true signed delta-flow is unavailable.
    cp_vol_imbalance = (call_vol - put_vol) / (call_vol + put_vol + 1.0)
    cp_oi_imbalance = (call_oi - put_oi) / (call_oi + put_oi + 1.0)

    # Net delta flow PROXY: use volume imbalance (more reactive) with a small OI tilt (more positional)
    # Range stays approximately [-1, 1].
    net_delta_flow = 0.70 * cp_vol_imbalance + 0.30 * cp_oi_imbalance

    # Put/Call Ratios
    pcr_vol = float(put_vol) / (float(call_vol) + 1.0)
    pcr_oi = float(put_oi) / (float(call_oi) + 1.0)

    # --- 2) GEX structure (proxy) ---
    net_gex = float(group["gex_notional"].sum())
    gross_gex = float(group["gex_notional"].abs().sum())

    # Net GEX by strike (pos and neg walls)
    if "strike" in group.columns and not group.empty:
        net_gex_by_strike = group.groupby("strike")["gex_notional"].sum()
    else:
        net_gex_by_strike = pd.Series(dtype=float)

    net_gex_wall_pos = float(net_gex_by_strike.idxmax()) if not net_gex_by_strike.empty else float(spot)
    net_gex_wall_neg = float(net_gex_by_strike.idxmin()) if not net_gex_by_strike.empty else float(spot)

    # True OI walls by strike
    if not calls.empty:
        call_oi_by_strike = calls.groupby("strike")["openInterest"].sum()
        call_wall = float(call_oi_by_strike.idxmax()) if not call_oi_by_strike.empty else float(spot)
    else:
        call_wall = float(spot)

    if not puts.empty:
        put_oi_by_strike = puts.groupby("strike")["openInterest"].sum()
        put_wall = float(put_oi_by_strike.idxmax()) if not put_oi_by_strike.empty else float(spot)
    else:
        put_wall = float(spot)

    # --- 3) Anomalies (Fresh Flow) ---
    # NEW positioning proxy: Volume > mult * OI and volume exceeds a minimum
    fresh_flow_mask = (
        (group["volume"] > group["openInterest"] * float(args.fresh_flow_mult))
        & (group["volume"] > float(args.fresh_flow_min_vol))
    )
    fresh_flow_contracts = group[fresh_flow_mask]
    fresh_flow_vol = float(fresh_flow_contracts["volume"].sum())

    # --- 4) Deep ITM / OTM call buckets ---
    deep_itm_calls = calls[(calls["strike"] < spot * float(args.deep_itm_pct)) & (calls["volume"] > 100)]
    deep_itm_call_vol = float(deep_itm_calls["volume"].sum())

    otm_calls = calls[(calls["strike"] > spot * float(args.otm_call_pct)) & (calls["volume"] > 100)]
    otm_call_vol = float(otm_calls["volume"].sum())

    # Net GEX proxy is already scaled as per-1% move in calculate_gex.
    gex_per_spot_pct = net_gex

    return pd.Series({
        "spot": spot,
        "net_gex": net_gex,
        "gross_gex": gross_gex,
        "gex_per_spot_pct": gex_per_spot_pct,
        "call_wall": call_wall,
        "put_wall": put_wall,
        "net_gex_wall_pos": net_gex_wall_pos,
        "net_gex_wall_neg": net_gex_wall_neg,
        "dist_to_call_wall_pct": (call_wall - spot) / spot,
        "dist_to_put_wall_pct": (put_wall - spot) / spot,
        "dist_to_net_gex_wall_pos_pct": (net_gex_wall_pos - spot) / spot,
        "dist_to_net_gex_wall_neg_pct": (net_gex_wall_neg - spot) / spot,
        "total_vol": total_vol,
        "total_oi": total_oi,
        "vol_to_oi_total": vol_to_oi_total,
        "pcr_vol": pcr_vol,
        "pcr_oi": pcr_oi,
        "fresh_flow_vol": fresh_flow_vol,
        "deep_itm_call_vol": deep_itm_call_vol,
        "otm_call_vol": otm_call_vol,
        "call_vol": call_vol,
        "put_vol": put_vol,
        "call_oi": call_oi,
        "put_oi": put_oi,
        "cp_vol_imbalance": cp_vol_imbalance,
        "cp_oi_imbalance": cp_oi_imbalance,
        "net_delta_flow": float(net_delta_flow),
        "ndf_source": "proxy_call_put",
        # Tenor buckets
        **bucket_rows,
        # Backward-compatible aggregates
        "non0dte_total_vol": non0_total_vol,
        "non0dte_total_oi": non0_total_oi,
        # New near vs non-near aggregates (preferred for Questrade)
        "near_total_vol": near_total_vol,
        "near_total_oi": near_total_oi,
        "nonnear_total_vol": nonnear_total_vol,
        "nonnear_total_oi": nonnear_total_oi,
    })

# -----------------------------------------------------------------------------
# Main Execution
# -----------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="WhiteLotus Main Scan (Feature Engineering)")
    parser.add_argument("--date", default="today", help="YYYY-MM-DD or 'today'")
    parser.add_argument("--min-spot", type=float, default=5.0, help="Ignore tickers below this price")
    parser.add_argument("--gex-contract-mult", type=float, default=100.0, help="Contract multiplier for GEX proxy (equity options: 100)")
    parser.add_argument("--fresh-flow-mult", type=float, default=1.5, help="Fresh flow threshold: volume > mult * openInterest")
    parser.add_argument("--fresh-flow-min-vol", type=float, default=500.0, help="Minimum per-contract volume to count as fresh flow")
    parser.add_argument("--deep-itm-pct", type=float, default=0.85, help="Deep ITM call threshold: strike < pct * spot")
    parser.add_argument("--otm-call-pct", type=float, default=1.10, help="OTM call threshold: strike > pct * spot")
    parser.add_argument("--history-window", type=int, default=60, help="Trailing days for per-ticker z-scores (requires history file)")
    parser.add_argument("--no-history", action="store_true", help="Disable persistence and z-score features")
    parser.add_argument("--near-dte-days", type=int, default=7, help="Define near-dated bucket (days). Used to split near vs longer-dated positioning flow")
    parser.add_argument("--flag-gex-per-spot", type=float, default=100000.0, help="Flag gamma squeeze if gex_per_spot_pct < -X")
    parser.add_argument("--flag-total-gex", type=float, default=1000000.0, help="DEPRECATED: use --flag-net-gex. Kept for backward compatibility.")
    parser.add_argument("--flag-net-gex", type=float, default=None, help="Flag bull wall if net_gex > X")
    parser.add_argument("--flag-pcr-vol", type=float, default=0.6, help="Flag bull wall requires pcr_vol < X")
    parser.add_argument("--flag-fresh-flow-vol", type=float, default=5000.0, help="Flag fresh accumulation if fresh_flow_vol > X")
    parser.add_argument("--flag-deep-itm-vol", type=float, default=1000.0, help="Flag deep ITM activity if deep_itm_call_vol > X")
    # New CLI args for WRDS
    parser.add_argument("--source", choices=["questrade", "wrds"], default="questrade", help="Input source: questrade snapshots or WRDS IvyDB history")
    parser.add_argument("--wrds-options-file", default=str(WRDS_OPTIONS_FILE), help="Path to WRDS IvyDB options CSV")
    parser.add_argument("--wrds-security-prices-file", default=str(WRDS_SECURITY_PRICES_FILE), help="Path to WRDS IvyDB security prices CSV (optional for spot)")
    args = parser.parse_args()

    # Backward-compatible threshold: prefer --flag-net-gex when provided.
    if args.flag_net_gex is None:
        args.flag_net_gex = float(args.flag_total_gex)

    # 1. Resolve Date
    if args.date == "today":
        date_str = dt.date.today().isoformat()
    else:
        date_str = str(args.date).strip()

    print(f"[wl_01] Source: {args.source}")

    # 2. Load Data (branch by source)
    wrds_all = None
    if args.source == "questrade":
        input_file = INPUT_DIR / f"options_{date_str}.parquet"
        if not input_file.exists():
            # Fallback to CSV if parquet missing
            input_file_csv = INPUT_DIR / f"options_{date_str}.csv"
            if input_file_csv.exists():
                input_file = input_file_csv
            else:
                print(f"[wl_01] ERROR: Input file not found: {input_file}", file=sys.stderr)
                print(f"[wl_01] HINT: Did you run wl_00_download_options.py for {date_str}?", file=sys.stderr)
                return 1
        print(f"[wl_01] Loading: {input_file}")
        try:
            if input_file.suffix == '.parquet':
                df = pd.read_parquet(input_file)
            else:
                df = pd.read_csv(input_file)
        except Exception as e:
            print(f"[wl_01] ERROR reading file: {e}", file=sys.stderr)
            return 1
        if df.empty:
            print("[wl_01] WARN: Dataset is empty.", file=sys.stderr)
            return 0
        # Defensive schema normalization (so later ops do not KeyError)
        required_cols = ["ticker", "spot", "cp", "strike", "openInterest", "volume", "gamma"]
        for col in required_cols:
            if col not in df.columns:
                df[col] = "" if col in ("ticker", "cp") else 0.0
        # Normalize dtypes early
        df["ticker"] = df["ticker"].astype(str).str.upper().str.strip()
        df["cp"] = df["cp"].astype(str).str.upper().str.strip()
        for col in ["spot", "strike", "openInterest", "volume", "gamma"]:
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0.0)
        # Ensure DTE column exists
        df = add_dte_columns(df, date_str)
        # Drop rows with no ticker
        df = df[df["ticker"] != ""]
        print(f"[wl_01] Rows: {len(df)} | Tickers: {df['ticker'].nunique()}")
    elif args.source == "wrds":
        print(f"[wl_01] WRDS options file: {args.wrds_options_file}")
        try:
            wrds_df = pd.read_csv(args.wrds_options_file)
        except Exception as e:
            print(f"[wl_01] ERROR reading WRDS options file: {e}", file=sys.stderr)
            return 1
        wrds_norm = _normalize_wrds_options(wrds_df)
        # Optional spot join
        import os
        spot_path = args.wrds_security_prices_file
        if spot_path and os.path.exists(spot_path):
            try:
                spot_df = pd.read_csv(spot_path)
                # Try to pick price, date, ticker columns
                price_col = _pick_col(spot_df, ["close", "prc", "price", "close_price", "adj_close"])
                date_col = _pick_col(spot_df, ["date", "caldt", "trade_date"])
                ticker_col = _pick_col(spot_df, ["ticker", "symbol"])
                if price_col and date_col and ticker_col:
                    spot_small = spot_df[[date_col, ticker_col, price_col]].copy()
                    spot_small = spot_small.rename(
                        columns={date_col: "date", ticker_col: "ticker", price_col: "spot"}
                    )
                    spot_small["date"] = pd.to_datetime(spot_small["date"], errors="coerce").dt.strftime("%Y-%m-%d")
                    spot_small["ticker"] = spot_small["ticker"].astype(str).str.upper().str.strip()
                    spot_small["spot"] = pd.to_numeric(spot_small["spot"], errors="coerce").fillna(0.0)
                    wrds_norm = wrds_norm.merge(
                        spot_small, on=["date", "ticker"], how="left", suffixes=("", "_sec")
                    )
                    # Fill spot if 0 with spot_sec
                    wrds_norm["spot"] = np.where(
                        wrds_norm["spot"] == 0.0,
                        wrds_norm["spot_sec"].fillna(0.0),
                        wrds_norm["spot"],
                    )
                    wrds_norm = wrds_norm.drop(columns=["spot_sec"], errors="ignore")
            except Exception as e:
                print(f"[wl_01] WARN: Failed to join WRDS security prices: {e}", file=sys.stderr)
        # Save all for NDF
        wrds_all = wrds_norm.copy()
        # Filter to today's date only for chain features
        df = wrds_norm[wrds_norm["date"] == date_str].copy()
        print(f"[wl_01] WRDS rows for {date_str}: {len(df)} | Tickers: {df['ticker'].nunique()}")
        # Defensive schema normalization
        required_cols = ["ticker", "spot", "cp", "strike", "openInterest", "volume", "gamma"]
        for col in required_cols:
            if col not in df.columns:
                df[col] = "" if col in ("ticker", "cp") else 0.0
        # gamma may be missing, fill with 0.0
        if "gamma" not in df.columns:
            df["gamma"] = 0.0
        # Do not require delta for main pipeline -- only needed for NDF
        # Dtypes
        df["ticker"] = df["ticker"].astype(str).str.upper().str.strip()
        df["cp"] = df["cp"].astype(str).str.upper().str.strip()
        for col in ["spot", "strike", "openInterest", "volume", "gamma"]:
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0.0)
        # DTE
        df = add_dte_columns(df, date_str)
        df = df[df["ticker"] != ""]
        # (min_spot filter below)
    else:
        print(f"[wl_01] ERROR: Unknown source: {args.source}", file=sys.stderr)
        return 1

    # 3. Pre-Process
    df = df[df['spot'] >= args.min_spot]

    # 4. Calculate Features (GEX)
    print("[wl_01] Calculating GEX and Structure...")
    df_gex = calculate_gex(df, contract_multiplier=args.gex_contract_mult)

    # 5. Aggregate per Ticker
    try:
        results = df_gex.groupby("ticker", group_keys=False).apply(lambda g: analyze_ticker_structure(g, args), include_groups=False)
    except TypeError:
        results = df_gex.groupby("ticker", group_keys=False).apply(lambda g: analyze_ticker_structure(g, args))
    results = results.reset_index()

    # WRDS synthetic NDF override
    if args.source == "wrds":
        ndf_series, prev_date, ndf_source = compute_wrds_synthetic_ndf(wrds_all, date_str)
        if not ndf_series.empty:
            # Map to results
            results = results.set_index("ticker")
            results["net_delta_flow"] = ndf_series
            results["ndf_source"] = ndf_source
            results["ndf_prev_date"] = prev_date
            results = results.reset_index()
        else:
            # No prev date, keep proxy, but set ndf_source/proxy
            results["ndf_source"] = "proxy_call_put"
            results["ndf_prev_date"] = ""

    # Persistence + z-scores (optional)
    history_path = OUTPUT_DIR / "features_history.parquet"
    if not args.no_history:
        results = attach_history_features(results, date_str, history_path=history_path, window=int(args.history_window))
    else:
        results["date"] = date_str

    # 6. Flag Anomalies (The "Scan" part)
    print("[wl_01] Flagging anomalies...")
    results['gex_rank'] = results['gex_per_spot_pct'].abs()
    if "nonnear_total_vol" in results.columns:
        results["flow_metric"] = results["nonnear_total_vol"].fillna(0.0)
    elif "non0dte_total_vol" in results.columns:
        results["flow_metric"] = results["non0dte_total_vol"].fillna(0.0)
    else:
        results["flow_metric"] = results["fresh_flow_vol"].fillna(0.0)
    results["flow_rank"] = results["flow_metric"].rank(method="dense", ascending=False).fillna(0.0)
    results['flag_gamma_squeeze'] = (results['gex_per_spot_pct'] < -float(args.flag_gex_per_spot))
    results['flag_bull_wall'] = (results['net_gex'] > float(args.flag_net_gex)) & (results['pcr_vol'] < float(args.flag_pcr_vol))
    results['flag_fresh_accumulation'] = (results['fresh_flow_vol'] > float(args.flag_fresh_flow_vol))
    results['flag_deep_itm_activity'] = (results['deep_itm_call_vol'] > float(args.flag_deep_itm_vol))
    anomalies = results[
        results['flag_gamma_squeeze'] |
        results['flag_bull_wall'] |
        results['flag_fresh_accumulation'] |
        results['flag_deep_itm_activity']
    ].copy()
    anomalies = anomalies.sort_values(by=['flow_metric', 'gex_rank'], ascending=[False, False])

    # 7. Write Outputs
    out_features = OUTPUT_DIR / f"features_{date_str}.parquet"
    out_anomalies = OUTPUT_DIR / f"anomalies_{date_str}.csv"
    try:
        results.to_parquet(out_features, index=False)
    except Exception as e:
        out_features_csv = OUTPUT_DIR / f"features_{date_str}.csv"
        results.to_csv(out_features_csv, index=False)
        print(f"[wl_01] WARN: could not write parquet ({e}). Wrote CSV instead: {out_features_csv}")
        out_features = out_features_csv
    anomalies.to_csv(out_anomalies, index=False)

    print(f"[wl_01] Done.")
    print(f"         Features:  {out_features} ({len(results)} tickers)")
    print(f"         Anomalies: {out_anomalies} ({len(anomalies)} detected)")

    if not anomalies.empty:
        print("\n--- TOP DETECTED ANOMALIES ---")
        cols_show = ['ticker', 'spot', 'gex_per_spot_pct', 'fresh_flow_vol', 'nonnear_total_vol', 'non0dte_total_vol', 'flow_metric', 'flow_rank', 'vol_to_oi_total', 'dist_to_call_wall_pct']
        cols_show = [c for c in cols_show if c in anomalies.columns]
        print(anomalies[cols_show].head(5).to_string(index=False))
        print("------------------------------")

    return 0

if __name__ == "__main__":
    sys.exit(main())
