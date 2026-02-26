#!/usr/bin/env python3
"""
WhiteLotus - wl_06_score.py

Step 6: The Scoring Engine & Signal Generator
"The Analyst" (Master Version)

Goal:
Fuse features from all 5 pipeline steps into a final actionable signal.
1. Options Flow (Step 1)
2. Price Gates (Step 2)
3. Macro Regime (Step 3)
4. Vol Structure (Step 4)
5. Money Flow (Step 5)

Inputs:
- data/processed/features/tradable_full_YYYY-MM-DD.csv (Merged Steps 2+4+5)
- data/processed/features/features_YYYY-MM-DD.parquet (Step 1 Options)
- data/processed/features/macro_regime_YYYY-MM-DD.json (Step 3 Macro)

Outputs:
- data/processed/features/signals_YYYY-MM-DD.csv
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
except ImportError:
    print("ERROR: libraries missing. Run: pip install pandas numpy", file=sys.stderr)
    raise

warnings.simplefilter(action='ignore', category=FutureWarning)

# -----------------------------------------------------------------------------
# Configuration
# -----------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
INPUT_DIR = DATA_DIR / "processed" / "features"
OUTPUT_DIR = DATA_DIR / "processed" / "features"

# -----------------------------------------------------------------------------
# Logic
# -----------------------------------------------------------------------------

# -----------------------------------------------------------------------------
# Helpers
# -----------------------------------------------------------------------------

def _pct_rank(series: pd.Series) -> pd.Series:
    """Percentile rank in [0,1]. Robust to NaNs and constant series."""
    s = pd.to_numeric(series, errors="coerce")
    if s.notna().sum() == 0:
        return pd.Series([np.nan] * len(series), index=series.index)
    # rank(pct=True) returns NaN for NaNs; that is fine
    out = s.rank(pct=True)
    return out


def _safe_num(x, default=0.0):
    try:
        v = float(x)
        if np.isnan(v):
            return default
        return v
    except Exception:
        return default


def _present_cols(df: pd.DataFrame, cols):
    return [c for c in cols if c in df.columns]


# ----------------------------------------------------------------------
# Merge reconciliation helpers for options columns
# ----------------------------------------------------------------------
def _pick_first_present(df: pd.DataFrame, candidates) -> str | None:
    for c in candidates:
        if c in df.columns:
            return c
    return None


def reconcile_post_merge_columns(df: pd.DataFrame) -> pd.DataFrame:
    """After merging df_trade and df_feat, resolve duplicate/suffixed columns.

    Pandas merge can create *_x / *_y columns when both inputs contain the same name.
    This function maps the Step-1 options features into canonical names so ranking
    and direction logic actually uses them.
    """
    out = df.copy()

    # Prefer _y (df_feat, Step 1 options) unless it is empty/constant, then fall back to _x.
    def _is_constant_or_empty(s: pd.Series) -> bool:
        ss = pd.to_numeric(s, errors="coerce")
        nn = int(ss.notna().sum())
        if nn == 0:
            return True
        mn = ss.min()
        mx = ss.max()
        try:
            return float(mn) == float(mx)
        except Exception:
            return True

    canonical_cols = [
        "fresh_flow_vol",
        "vol_to_oi_total",
        "gex_per_spot_pct",
        "net_delta_flow",
        "pcr_vol",
        "pcr_oi",
        "dist_to_call_wall_pct",
        "dist_to_put_wall_pct",
        "spot",
        "call_vol",
        "put_vol",
        "call_oi",
        "put_oi",
    ]

    for canon in canonical_cols:
        cx, cy = f"{canon}_x", f"{canon}_y"

        # If merge created suffixed columns, choose the best and drop the rest.
        if cx in out.columns and cy in out.columns:
            sx = out[cx]
            sy = out[cy]

            # default preference is Step-1 options side (_y)
            chosen = sy
            if _is_constant_or_empty(sy) and not _is_constant_or_empty(sx):
                chosen = sx

            out[canon] = chosen
            out.drop(columns=[cx, cy], inplace=True)
            continue

        # If only one suffixed version exists, promote it.
        if canon not in out.columns:
            if cy in out.columns:
                out[canon] = out[cy]
                out.drop(columns=[cy], inplace=True)
            elif cx in out.columns:
                out[canon] = out[cx]
                out.drop(columns=[cx], inplace=True)

    # Finally, if any leftover *_x/_y exist for these fields, drop them to prevent accidental usage.
    leftovers = [c for c in out.columns if c.endswith("_x") or c.endswith("_y")]
    if leftovers:
        out.drop(columns=leftovers, inplace=True, errors="ignore")

    # Ensure numeric types for ranking
    for c in [
        "fresh_flow_vol",
        "vol_to_oi_total",
        "gex_per_spot_pct",
        "net_delta_flow",
        "pcr_vol",
        "pcr_oi",
        "dist_to_call_wall_pct",
        "dist_to_put_wall_pct",
        "call_vol",
        "put_vol",
        "call_oi",
        "put_oi",
    ]:
        if c in out.columns:
            out[c] = pd.to_numeric(out[c], errors="coerce")

    return out


def debug_options_wiring(df: pd.DataFrame, label: str = "merged") -> None:
    keys = [
        "fresh_flow_vol",
        "vol_to_oi_total",
        "gex_per_spot_pct",
        "net_delta_flow",
        "pcr_vol",
        "pcr_oi",
        "dist_to_call_wall_pct",
        "dist_to_put_wall_pct",
        "call_vol",
        "put_vol",
        "call_oi",
        "put_oi",
    ]
    present = [k for k in keys if k in df.columns]
    print(f"[wl_06] Debug({label}): options cols present: {present}")
    for k in present:
        s = pd.to_numeric(df[k], errors="coerce")
        nn = int(s.notna().sum())
        if nn == 0:
            print(f"[wl_06] Debug({label}): {k} non-null=0")
        else:
            mn = float(s.min())
            mx = float(s.max())
            print(f"[wl_06] Debug({label}): {k} non-null={nn} min={mn:.6g} max={mx:.6g}")

    # Also reveal any suspicious suffixed duplicates
    suspects = []
    for base in [
        "fresh_flow_vol",
        "vol_to_oi_total",
        "gex_per_spot_pct",
        "net_delta_flow",
        "pcr_vol",
        "pcr_oi",
    ]:
        for suff in ["_x", "_y"]:
            c = f"{base}{suff}"
            if c in df.columns:
                suspects.append(c)
    if suspects:
        print(f"[wl_06] Debug({label}): found suffixed cols: {suspects}")


# -----------------------------------------------------------------------------
# Scoring + Direction (cross-sectional, explainable)
# -----------------------------------------------------------------------------

def build_cross_sectional_ranks(df: pd.DataFrame) -> pd.DataFrame:
    """Add percentile-rank columns used by scoring and direction."""
    out = df.copy()

    # Options / flow
    # (These should be canonical after reconcile_post_merge_columns)
    if "fresh_flow_vol" in out.columns:
        out["p_fresh_flow"] = _pct_rank(out["fresh_flow_vol"])
    elif "d_fresh_flow_vol" in out.columns:
        # Fallback if Step 1 is producing delta feature names
        out["p_fresh_flow"] = _pct_rank(out["d_fresh_flow_vol"])
    else:
        out["p_fresh_flow"] = np.nan

    if "vol_to_oi_total" in out.columns:
        out["p_vol_to_oi"] = _pct_rank(out["vol_to_oi_total"])
    else:
        out["p_vol_to_oi"] = np.nan

    if "gex_per_spot_pct" in out.columns or "d_gex_per_spot_pct" in out.columns:
        g = out["gex_per_spot_pct"] if "gex_per_spot_pct" in out.columns else out["d_gex_per_spot_pct"]
        g = pd.to_numeric(g, errors="coerce")
        out["p_abs_gex"] = _pct_rank(g.abs())
        out["gex_sign"] = np.sign(g)
    else:
        out["p_abs_gex"] = np.nan
        out["gex_sign"] = 0.0

    # --- Net delta flow (NDF) ---
    # Use real net_delta_flow if it has variability; otherwise fall back to a normalized call/put proxy.
    nd = None
    ndf_source = "net_delta_flow"

    if "net_delta_flow" in out.columns:
        nd_try = pd.to_numeric(out["net_delta_flow"], errors="coerce")
        if nd_try.notna().sum() > 0 and float(nd_try.min()) != float(nd_try.max()):
            nd = nd_try

    if nd is None:
        # Fallback proxy when Step 1 cannot provide real NDF (often all zeros on free data)
        # Normalize to [-1, +1] so it cannot dominate direction purely due to size.
        ndf_source = "proxy_call_put"
        if "call_vol" in out.columns and "put_vol" in out.columns:
            cv = pd.to_numeric(out["call_vol"], errors="coerce").fillna(0.0)
            pv = pd.to_numeric(out["put_vol"], errors="coerce").fillna(0.0)
            denom = (cv + pv).replace(0.0, np.nan)
            nd = (cv - pv) / denom
            out["ndf_proxy"] = nd
            # Keep the column for downstream compatibility (still named net_delta_flow)
            out["net_delta_flow"] = nd
        else:
            nd = pd.Series([np.nan] * len(out), index=out.index)
            out["ndf_proxy"] = nd
            out["net_delta_flow"] = nd

    out["ndf_source"] = ndf_source

    nd_num = pd.to_numeric(nd, errors="coerce")
    out["p_abs_ndf"] = _pct_rank(nd_num.abs())
    out["ndf_sign"] = np.sign(nd_num.fillna(0.0))

    # Put/call
    if "pcr_vol" in out.columns:
        out["p_pcr_vol"] = _pct_rank(out["pcr_vol"])
    else:
        out["p_pcr_vol"] = np.nan

    if "pcr_oi" in out.columns:
        out["p_pcr_oi"] = _pct_rank(out["pcr_oi"])
    else:
        out["p_pcr_oi"] = np.nan

    # Vol structure
    if "rv_expansion" in out.columns:
        out["p_rv_exp"] = _pct_rank(out["rv_expansion"])
    else:
        out["p_rv_exp"] = np.nan

    if "rv_percentile" in out.columns:
        # assume rv_percentile is already 0-1 or 0-100; normalize to 0-1
        rv = pd.to_numeric(out["rv_percentile"], errors="coerce")
        out["rvp_01"] = np.where(rv > 1.0, rv / 100.0, rv)
    else:
        out["rvp_01"] = np.nan

    # Money flow (Step 5)
    # Prefer precomputed money_flow_score from wl_05; otherwise construct it from raw wl_05 columns.
    if "money_flow_score" not in out.columns:
        mf_parts = []
        for c in ["obv_slope_norm_10", "adl_slope_norm_10", "buy_pressure_20", "force_13_norm"]:
            if c in out.columns:
                mf_parts.append(_pct_rank(out[c]).fillna(0.5))
        if mf_parts:
            out["money_flow_score"] = sum(mf_parts) / float(len(mf_parts))
        elif "is_accumulation" in out.columns:
            out["money_flow_score"] = pd.to_numeric(out["is_accumulation"], errors="coerce")
        else:
            out["money_flow_score"] = np.nan

    out["p_mf"] = _pct_rank(out["money_flow_score"]) if "money_flow_score" in out.columns else np.nan

    # Price location / trend
    # Preserve lane_norm if Step 2 already produced it; only derive if missing.
    if "lane_norm" in out.columns:
        out["lane_norm"] = pd.to_numeric(out["lane_norm"], errors="coerce")
    elif "lane_pos_63" in out.columns:
        out["lane_norm"] = pd.to_numeric(out["lane_pos_63"], errors="coerce")
    else:
        out["lane_norm"] = np.nan

    # Wall distances (near 0 = at wall)
    if "dist_to_call_wall_pct" in out.columns:
        out["call_wall_near"] = (out["dist_to_call_wall_pct"].abs() <= 0.02).astype(int)
    else:
        out["call_wall_near"] = 0

    if "dist_to_put_wall_pct" in out.columns:
        out["put_wall_near"] = (out["dist_to_put_wall_pct"].abs() <= 0.02).astype(int)
    else:
        out["put_wall_near"] = 0

    # Normalize NaNs to neutral 0.5 for percentiles where appropriate
    for c in ["p_fresh_flow", "p_vol_to_oi", "p_abs_gex", "p_abs_ndf", "p_pcr_vol", "p_pcr_oi", "p_rv_exp", "p_mf"]:
        if c in out.columns:
            out[c] = out[c].fillna(0.5)

    out["lane_norm"] = out["lane_norm"].fillna(0.5)
    out["rvp_01"] = out["rvp_01"].fillna(0.5)

    return out


def compute_component_scores(row, macro_mult: float):
    """Return component scores and reason codes."""
    reasons = []

    # ---- Flow (0..40)
    flow = 0.0
    flow += 18.0 * _safe_num(row.get("p_fresh_flow"), 0.5)
    flow += 10.0 * _safe_num(row.get("p_vol_to_oi"), 0.5)
    flow += 7.0 * _safe_num(row.get("p_abs_gex"), 0.5)
    flow += 5.0 * _safe_num(row.get("p_abs_ndf"), 0.5)

    if _safe_num(row.get("call_wall_near"), 0) == 1:
        reasons.append("NEAR_CALL_WALL")
    if _safe_num(row.get("put_wall_near"), 0) == 1:
        reasons.append("NEAR_PUT_WALL")

    if _safe_num(row.get("p_fresh_flow"), 0.5) >= 0.90:
        reasons.append("FRESH_FLOW_TOP10")
    if _safe_num(row.get("p_abs_ndf"), 0.5) >= 0.90:
        reasons.append("DELTA_FLOW_TOP10")
    if _safe_num(row.get("p_abs_gex"), 0.5) >= 0.90:
        reasons.append("ABS_GEX_TOP10")

    # ---- Money flow (0..20)
    mf = 0.0
    mf += 20.0 * _safe_num(row.get("p_mf"), 0.5)
    if _safe_num(row.get("money_flow_score"), 0.5) >= 0.80:
        reasons.append("MONEY_FLOW_STRONG")

    # ---- Volatility structure (0..20)
    vol = 0.0
    # Squeeze: low rv_percentile tends to mean compression; expansion uses rv_expansion
    is_squeeze = int(_safe_num(row.get("is_squeeze"), 0) == 1)
    is_exploding = int(_safe_num(row.get("is_exploding"), 0) == 1)

    if is_squeeze:
        vol += 12.0
        reasons.append("VOL_SQUEEZE")
    if is_exploding:
        vol += 10.0
        reasons.append("VOL_EXPANSION")

    vol += 8.0 * _safe_num(row.get("p_rv_exp"), 0.5)

    # ---- Technical / location (0..10)
    tech = 0.0
    trend = str(row.get("trend", "NEUTRAL")).upper()
    lane = _safe_num(row.get("lane_norm"), 0.5)

    if trend == "UP":
        tech += 4.0
    elif trend == "DOWN":
        tech += 4.0

    # Favor mid-range / not absurdly extended for entries; reward value zones slightly
    if 0.25 <= lane <= 0.85:
        tech += 4.0
    elif lane < 0.15:
        tech += 3.0
    elif lane > 0.90:
        tech += 1.0

    # VWAP proximity support
    vwap_dist = _safe_num(row.get("vwap_dist_pct"), 0.0)
    if vwap_dist >= 0:
        tech += 2.0

    # ---- Macro (0..10) : scale, don't flip
    # Treat macro_mult as confidence on risk-taking.
    macro = 10.0 * max(0.0, min(1.0, float(macro_mult)))

    total = flow + mf + vol + tech + macro
    return {
        "flow_score": flow,
        "money_flow_component": mf,
        "vol_score": vol,
        "tech_score": tech,
        "macro_score": macro,
        "score": min(100.0, total),
        "reason_codes": ";".join(reasons) if reasons else "",
    }


def compute_direction(row) -> dict:
    """Compute directional score in [-1,+1] and label.

    Goal:
    - In CHOP and with free-data proxies, direction must be stable.
    - Options proxies (especially call/put-based NDF proxy) must NOT dominate.
    - Avoid dumb contradictions: if trend+moneyflow are bullish, do not emit strong BEAR unless options conviction is truly strong.

    Notes:
    - Uses centered percentiles (0.5 -> 0) so magnitudes are comparable.
    - Uses an "options_strength" gate to decide whether options can meaningfully influence direction.
    """
    reasons = []

    def _center(p):
        # p in [0,1] -> [-1,+1], neutral at 0
        return (float(p) - 0.5) * 2.0

    # --- Base signals ---
    trend = str(row.get("trend", "NEUTRAL")).upper()
    trend_sign = 1.0 if trend == "UP" else (-1.0 if trend == "DOWN" else 0.0)

    mf = _safe_num(row.get("p_mf"), 0.5)
    mf_center = _center(mf)

    # Options pieces (already ranked cross-sectionally)
    p_abs_ndf = _safe_num(row.get("p_abs_ndf"), 0.5)
    p_abs_gex = _safe_num(row.get("p_abs_gex"), 0.5)

    ndf_sign = _safe_num(row.get("ndf_sign"), 0.0)
    gex_sign = _safe_num(row.get("gex_sign"), 0.0)

    # Put/call pressure (high PCR -> bearish)
    pcrv = _safe_num(row.get("p_pcr_vol"), 0.5)
    pcro = _safe_num(row.get("p_pcr_oi"), 0.5)
    pcr_avg = 0.5 * (pcrv + pcro)
    pcr_center = _center(pcr_avg)

    # Tape flags
    is_acc = int(_safe_num(row.get("is_accumulation"), 0) == 1)
    is_dist = int(_safe_num(row.get("is_distribution"), 0) == 1)

    # Lane context
    lane = _safe_num(row.get("lane_norm"), 0.5)

    # --- Weights (proxy-safe) ---
    # Trend + money-flow are the anchor. Options confirm or veto only with strength.
    W_TREND = 0.38
    W_MF = 0.28
    W_PCR = 0.06
    W_GEX = 0.14
    W_NDF_REAL = 0.20
    W_NDF_PROXY = 0.10

    # If options strength is weak, do not let options steer direction.
    MIN_OPT_STRENGTH = 0.10

    # Determine NDF weight based on source
    ndf_source = str(row.get("ndf_source", "net_delta_flow"))
    w_ndf = W_NDF_REAL if ndf_source == "net_delta_flow" else W_NDF_PROXY
    if ndf_source != "net_delta_flow":
        reasons.append("NDF_PROXY")

    # Centered magnitudes for options strength gating
    ndf_mag = abs(_center(p_abs_ndf))
    gex_mag = abs(_center(p_abs_gex))
    opt_strength = max(ndf_mag, gex_mag)

    # --- Build base direction ---
    dir_score = 0.0

    # 1) Anchor
    dir_score += W_TREND * trend_sign
    dir_score += W_MF * mf_center

    # 2) PCR (small)
    dir_score += -W_PCR * pcr_center

    # 3) Options contribution (only if strong enough)
    if opt_strength >= MIN_OPT_STRENGTH:
        # NDF push uses sign * centered magnitude
        dir_score += w_ndf * (ndf_sign * ndf_mag)
        # GEX push uses sign * centered magnitude
        dir_score += W_GEX * (gex_sign * gex_mag)
    else:
        reasons.append("OPT_WEAK")

    # 4) Accumulation / distribution (small nudge)
    if is_acc:
        dir_score += 0.06
        reasons.append("ACCUM_FLAG")
    if is_dist:
        dir_score -= 0.06
        reasons.append("DIST_FLAG")

    # 5) Lane context (prevent chasing extremes)
    if lane > 0.90:
        dir_score -= 0.06
        reasons.append("LANE_OVEREXTENDED")
    elif lane < 0.15:
        dir_score += 0.04
        reasons.append("LANE_VALUE")

    # --- Coherence clamps (kill high-conviction contradictions) ---
    # If trend is UP and moneyflow is strong, do not allow strong BEAR unless options are very strong.
    mf_strong = mf >= 0.75
    mf_weak = mf <= 0.25

    if trend_sign > 0 and mf_strong and dir_score < -0.25 and opt_strength < 0.30:
        reasons.append("CLAMP_BEAR_IN_UP_TREND")
        dir_score = -0.25

    if trend_sign < 0 and mf_weak and dir_score > 0.25 and opt_strength < 0.30:
        reasons.append("CLAMP_BULL_IN_DOWN_TREND")
        dir_score = 0.25

    # Clamp final
    dir_score = max(-1.0, min(1.0, dir_score))

    # Label (keep your existing default thresholds)
    if dir_score >= 0.20:
        direction = "BULL"
    elif dir_score <= -0.20:
        direction = "BEAR"
    else:
        direction = "NEUTRAL"

    # Add a few human-readable reasons
    if trend == "UP":
        reasons.append("TREND_UP")
    elif trend == "DOWN":
        reasons.append("TREND_DOWN")

    if opt_strength >= 0.30:
        reasons.append("OPT_STRONG")

    return {
        "dir_score": dir_score,
        "direction": direction,
        "dir_reason_codes": ";".join(reasons) if reasons else "",
    }


def determine_trade_plan(row, macro_mult: float, min_score: float, min_score_riskoff: float, min_dir_abs: float):
    """Generate a plan if quality and direction thresholds are met."""
    score = _safe_num(row.get("score"), 0.0)
    direction = str(row.get("direction", "NEUTRAL"))
    dir_score = _safe_num(row.get("dir_score"), 0.0)

    # Quality gate (configurable)
    if score < float(min_score):
        return None

    # Direction gate: require a minimum absolute directional conviction
    if abs(dir_score) < float(min_dir_abs):
        return None

    # Macro tightening: only enforce the higher threshold when macro is extremely tight.
    # CHOP at 0.3 should scale size, not eliminate all signals.
    if float(macro_mult) < 0.20 and score < float(min_score_riskoff):
        return None

    entry = _safe_num(row.get("price"), np.nan)
    if np.isnan(entry) or entry <= 0:
        return None

    atr = _safe_num(row.get("atr_14"), entry * 0.02)

    # Strategy selection based on vol state
    is_squeeze = int(_safe_num(row.get("is_squeeze"), 0) == 1)
    is_exploding = int(_safe_num(row.get("is_exploding"), 0) == 1)

    setup = "TREND"
    if is_squeeze:
        setup = "COIL"
    elif is_exploding:
        setup = "EXPANSION"

    # Stop distance
    if setup == "COIL":
        stop_dist = atr * 1.5
    else:
        stop_dist = atr * 2.0

    if direction == "BULL":
        stop_loss = round(entry - stop_dist, 2)
        take_profit = round(entry + (stop_dist * 3.0), 2)
    else:
        stop_loss = round(entry + stop_dist, 2)
        take_profit = round(entry - (stop_dist * 3.0), 2)

    catalysts = []
    if is_squeeze:
        catalysts.append("SQUEEZE")
    if is_exploding:
        catalysts.append("EXPANSION")
    if int(_safe_num(row.get("is_accumulation"), 0) == 1):
        catalysts.append("ACCUM")
    if int(_safe_num(row.get("is_distribution"), 0) == 1):
        catalysts.append("DIST")

    return {
        "ticker": row.get("ticker"),
        "direction": direction,
        "dir_score": round(dir_score, 3),
        "score": int(round(score)),
        "setup_type": f"{direction}_{setup}",
        "entry_price": float(entry),
        "stop_loss": float(stop_loss),
        "take_profit": float(take_profit),
        "risk_per_share": round(float(stop_dist), 2),
        "macro_confidence": float(macro_mult),
        "reason_codes": row.get("reason_codes", ""),
        "dir_reason_codes": row.get("dir_reason_codes", ""),
        "catalysts": ",".join(catalysts) if catalysts else "",
    }

# -----------------------------------------------------------------------------
# Main Execution
# -----------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="WhiteLotus Step 6: Scoring Engine (Master)")
    parser.add_argument("--date", default="today", help="YYYY-MM-DD or 'today'")
    parser.add_argument("--use-latest", action="store_true", help="Use latest available files if exact date not found")

    # Tunable gates (defaults chosen to produce signals even in CHOP regimes)
    parser.add_argument("--min-score", type=float, default=55.0, help="Minimum total score to consider a signal")
    parser.add_argument("--min-score-riskoff", type=float, default=60.0, help="Minimum score when macro multiplier < 0.20")
    parser.add_argument("--min-dir-abs", type=float, default=0.20, help="Minimum absolute direction score (0..1)")
    parser.add_argument("--save-scored", action="store_true", help="Save scored universe to scored_YYYY-MM-DD.csv")
    parser.add_argument("--debug", action="store_true", help="Print debug info about merged options columns")

    args = parser.parse_args()
    
    date_str = dt.date.today().isoformat() if args.date == "today" else args.date

    def latest_file(prefix: str, suffix: str):
        files = sorted(INPUT_DIR.glob(f"{prefix}_*.{suffix}"))
        return files[-1] if files else None

    # 1. Load Inputs
    # Priority: tradable_full (Steps 2+4+5) -> tradable_plus_vol (Steps 2+4) -> tradable (Step 2)
    f_full = INPUT_DIR / f"tradable_full_{date_str}.csv"
    f_vol  = INPUT_DIR / f"tradable_plus_vol_{date_str}.csv"
    f_base = INPUT_DIR / f"tradable_{date_str}.csv"

    f_trade = None
    if f_full.exists():
        f_trade = f_full
        print(f"[wl_06] Using Full Feature Set (Steps 2+4+5): {f_trade.name}")
    elif f_vol.exists():
        f_trade = f_vol
        print(f"[wl_06] Using Volatility Feature Set (Steps 2+4): {f_trade.name}")
    elif f_base.exists():
        f_trade = f_base
        print(f"[wl_06] Using Basic Price Set (Step 2 Only): {f_trade.name}")
    elif args.use_latest:
        # Fall back to latest available tradable file (prefer full, then vol, then base)
        f_trade = latest_file("tradable_full", "csv") or latest_file("tradable_plus_vol", "csv") or latest_file("tradable", "csv")
        if f_trade:
            print(f"[wl_06] Using latest available tradable file: {f_trade.name}")

    if f_trade is None:
        print(f"[wl_06] ERROR: No tradable input file found.", file=sys.stderr)
        return 1

    f_features = INPUT_DIR / f"features_{date_str}.parquet"
    f_macro    = INPUT_DIR / f"macro_regime_{date_str}.json"

    if args.use_latest:
        if not f_features.exists():
            f_features = latest_file("features", "parquet")
        if not f_macro.exists():
            f_macro = latest_file("macro_regime", "json")

    if not (f_features and f_features.exists() and f_macro and f_macro.exists()):
        print(f"[wl_06] ERROR: Missing Options or Macro data.", file=sys.stderr)
        return 1
        
    # Load Data
    df_trade = pd.read_csv(f_trade)

    try:
        df_feat = pd.read_parquet(f_features)
    except Exception:
        f_feat_csv = INPUT_DIR / f"features_{date_str}.csv"
        if not f_feat_csv.exists():
            raise
        df_feat = pd.read_csv(f_feat_csv)

    with open(f_macro, 'r') as f:
        macro_data = json.load(f)
        
    macro_mult = macro_data.get('sizer_multiplier', 0.5)
    print(f"[wl_06] Macro Regime: {macro_data.get('regime')} (Mult: {macro_mult})")
    
    if macro_mult == 0.0:
        print("[wl_06] RISK_OFF. No signals generated.")
        pd.DataFrame(columns=['ticker', 'direction']).to_csv(OUTPUT_DIR / f"signals_{date_str}.csv", index=False)
        return 0

    # 2. Merge Dataframes
    df_merged = pd.merge(df_trade, df_feat, on='ticker', how='inner', suffixes=("_x", "_y"))

    # 2.1 Reconcile any merge-suffixed columns so Step 1 options signals actually wire into scoring
    df_merged = reconcile_post_merge_columns(df_merged)

    if args.debug:
        debug_options_wiring(df_merged, label="post_merge")

    # 2.5 Add cross-sectional ranks and normalize expected columns
    df_merged = build_cross_sectional_ranks(df_merged)

    if args.debug:
        # If these are all 0.5, the options signals are still not wired.
        dbg_cols = ["p_fresh_flow", "p_vol_to_oi", "p_abs_gex", "p_abs_ndf"]
        stats = {}
        for c in dbg_cols:
            if c in df_merged.columns:
                stats[c] = float((df_merged[c] == 0.5).mean())
        if stats:
            pretty = ", ".join([f"{k}={v*100:.1f}%" for k, v in stats.items()])
            print(f"[wl_06] Debug(ranks): neutral_0.5% -> {pretty}")

    if df_merged.empty:
        print("[wl_06] No overlapping candidates found.")
        return 0

    # 3. Scoring + Direction + Plan
    signals = []
    scored_rows = []

    for _, row in df_merged.iterrows():
        base = row.to_dict()

        comps = compute_component_scores(base, macro_mult)
        base.update(comps)

        d = compute_direction(base)
        base.update(d)

        # Save diagnostics row (always collect; only write file if --save-scored)
        scored_rows.append({
            "ticker": base.get("ticker"),
            "score": base.get("score"),
            "direction": base.get("direction"),
            "dir_score": base.get("dir_score"),
            "p_fresh_flow": base.get("p_fresh_flow"),
            "p_vol_to_oi": base.get("p_vol_to_oi"),
            "p_abs_gex": base.get("p_abs_gex"),
            "p_abs_ndf": base.get("p_abs_ndf"),
            "p_mf": base.get("p_mf"),
            "p_rv_exp": base.get("p_rv_exp"),
            "lane_norm": base.get("lane_norm"),
            "trend": base.get("trend"),
            "ndf_source": base.get("ndf_source"),
        })

        plan = determine_trade_plan(
            base,
            macro_mult,
            min_score=args.min_score,
            min_score_riskoff=args.min_score_riskoff,
            min_dir_abs=args.min_dir_abs,
        )
        if plan:
            signals.append(plan)

    # 4. Save Output
    df_signals = pd.DataFrame(signals)
    out_file = OUTPUT_DIR / f"signals_{date_str}.csv"

    if args.save_scored and scored_rows:
        df_scored = pd.DataFrame(scored_rows).sort_values(by="score", ascending=False)
        scored_file = OUTPUT_DIR / f"scored_{date_str}.csv"
        df_scored.to_csv(scored_file, index=False)
        print(f"[wl_06] Saved scored universe: {scored_file}")

    if not df_signals.empty:
        df_signals = df_signals.sort_values(by='score', ascending=False)
        df_signals.to_csv(out_file, index=False)

        print(f"\n[wl_06] SUCCESS. Generated {len(df_signals)} signals.")
        print(f"        Output: {out_file}")

        # Display Top Signals
        print("\n--- TOP SIGNALS ---")
        cols = ['ticker', 'setup_type', 'score', 'dir_score', 'catalysts', 'entry_price']
        print(df_signals[cols].head(5).to_string(index=False))
    else:
        print(
            f"[wl_06] No candidates met the scoring threshold. "
            f"Try: --min-score {max(40.0, args.min_score - 5):.0f} --min-score-riskoff {max(45.0, args.min_score_riskoff - 5):.0f} --min-dir-abs {max(0.10, args.min_dir_abs - 0.05):.2f}"
        )
        pd.DataFrame(columns=[
            "ticker","direction","dir_score","score","setup_type","entry_price","stop_loss","take_profit","risk_per_share","macro_confidence","reason_codes","dir_reason_codes","catalysts"
        ]).to_csv(out_file, index=False)

    return 0

if __name__ == "__main__":
    sys.exit(main())
