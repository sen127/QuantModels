#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

try:
    from utilities.data_access.ohlcv_daily import get_ohlcv_daily
except Exception:
    get_ohlcv_daily = None


SYSTEM_COLS = [
    "v6_system_id",
    "v6_system_name",
    "v6_system_scope",
    "v6_system_hits",
    "v6_priority",
    "v6_priority_source",
    "v6_wr_prior",
    "v6_stop_loss_pct",
    "v6_target_hold_bdays",
    "v6_gate_pass",
    "v6_gate_reason",
    "v6_direction",
    "v6_version",
]

FEATURE_COLS = [
    "v6_sma20_dist",
    "v6_sma200_slope_20d",
    "v6_atr14",
    "v6_rsi14",
    "v6_rsi_slope",
    "v6_rsi_accel",
    "v6_ats_z",
    "v6_ats_z_slope_4w",
    "v6_t_ret",
    "v6_t_minus_1_ret",
    "v6_t_minus_2_ret",
    "v6_t_minus_3_ret",
    "v6_t_minus_4_ret",
    "v6_t_minus_5_ret",
    "v6_tstat",
    "v6_mom_5d",
]


@dataclass(frozen=True)
class SystemRule:
    system_id: str
    system_name: str
    scope: str
    lane: str
    conds: Tuple[Tuple[str, str, float], ...]
    stop_loss_pct: float
    wr_prior: float
    priority: int


@dataclass(frozen=True)
class ShortSystemRule:
    system_id: str
    system_name: str
    lane: str
    conds: Tuple[Tuple[str, str, float], ...]
    stop_loss_pct: float
    wr_prior: float
    avg_5d: float
    max_win_5d: float
    max_loss_5d: float
    priority: int


SYSTEM_RULES: Tuple[SystemRule, ...] = (
    SystemRule("S1", "NEUT|B_LAT ATR Coil", "NEUTRAL", "B_LATENT", (("v6_atr14", "<", 0.30), ("v6_rsi_accel", "<", -3.0), ("v6_rsi14", "<", 50.0)), 0.05, 1.000, 10),
    SystemRule("S2", "NEUT|B_LAT Macro+ATS", "NEUTRAL", "B_LATENT", (("v6_sma200_slope_20d", ">", 0.004), ("v6_sma20_dist", "<", 0.03), ("v6_ats_z", "<", -0.5)), 0.08, 0.944, 30),
    SystemRule("S3", "NEUT|B_LAT Coil+Trend", "NEUTRAL", "B_LATENT", (("v6_atr14", "<", 0.30), ("v6_sma200_slope_20d", ">", 0.003), ("v6_rsi14", "<", 50.0)), 0.05, 0.923, 40),
    SystemRule("S4", "NEUT|A_EXP RSI+ATS", "NEUTRAL", "A_EXPANDED", (("v6_rsi14", "<", 60.0), ("v6_ats_z", "<", 0.5), ("ret_20d", "<", 0.18)), 0.07, 0.917, 50),
    SystemRule("S5", "BULL|A_EXP VWAP+ATR", "BULL_LEGACY", "A_EXPANDED", (("v6_atr14", "<", 0.80), ("vwap_dist_pct", "<", 0.03), ("v6_rsi_accel", "<", 1.5)), 0.04, 1.000, 11),
    SystemRule("S6", "BULL|A_EXP VWAP+ATS", "BULL_LEGACY", "A_EXPANDED", (("v6_atr14", "<", 0.80), ("vwap_dist_pct", "<", 0.03), ("v6_ats_z", "<", 1.0)), 0.04, 0.909, 70),
    SystemRule("S7", "BULL|B_LAT Macro+Flat", "BULL_LEGACY", "B_LATENT", (("v6_sma200_slope_20d", ">", 0.003), ("v6_sma20_dist", "<", 0.02), ("ret_20d", "<", 0.05)), 0.08, 0.889, 80),
    SystemRule("S8", "BULL|B_LAT Macro+ATS", "BULL_LEGACY", "B_LATENT", (("v6_sma200_slope_20d", ">", 0.003), ("v6_sma20_dist", "<", 0.02), ("v6_ats_z", "<", -0.5)), 0.08, 0.880, 90),
    SystemRule("S9", "BULL|B_LAT Macro+Accel", "BULL_LEGACY", "B_LATENT", (("v6_sma200_slope_20d", ">", 0.004), ("v6_sma20_dist", "<", 0.05), ("v6_rsi_accel", "<", -3.0)), 0.08, 0.913, 60),
    SystemRule("S10A", "BULL+PB|B_LAT Coil", "BULL_PB", "B_LATENT", (("v6_sma20_dist", "<", 0.015), ("v6_sma200_slope_20d", ">", 0.003), ("v6_atr14", "<", 0.30)), 0.05, 1.000, 12),
    SystemRule("S10B", "BULL+PB|B_LAT Accel", "BULL_PB", "B_LATENT", (("v6_sma20_dist", "<", 0.02), ("v6_sma200_slope_20d", ">", 0.004), ("v6_rsi_accel", "<", -1.5)), 0.05, 1.000, 13),
    SystemRule("S10C", "PB|B_LAT ATS Rising", "PB_ONLY", "B_LATENT", (("v6_sma20_dist", "<", 0.015), ("v6_ats_z", "<", 0.5), ("v6_ats_z_slope_4w", ">", 0.5)), 0.06, 0.947, 21),
    SystemRule("S10D", "PB|B_LAT Coil Special", "PB_ONLY", "B_LATENT", (("v6_sma20_dist", "<", 0.02), ("v6_sma200_slope_20d", ">", 0.003), ("ret_20d", "<", 0.05)), 0.06, 0.957, 20),
    SystemRule("S10E", "PB|B_LAT Macro+ATR", "PB_ONLY", "B_LATENT", (("v6_sma20_dist", "<", 0.015), ("v6_sma200_slope_20d", ">", 0.002), ("v6_atr14", "<", 0.80)), 0.05, 1.000, 14),
    SystemRule("S10F", "B_LAT T-Stat Oversold", "ANY_NON_BEAR", "B_LATENT", (("v6_tstat", "<", -1.5), ("v6_rsi_slope", "<", -1.0), ("v6_sma200_slope_20d", ">", 0.002)), 0.07, 0.941, 32),
    SystemRule("S10G", "B_LAT 5d Mom Reversal", "ANY_NON_BEAR", "B_LATENT", (("v6_mom_5d", "<", -0.03), ("v6_sma20_dist", "<", 0.03), ("v6_sma200_slope_20d", ">", 0.004)), 0.08, 0.933, 33),
    SystemRule("S10H", "B_LAT Deep RSI Coil", "ANY_NON_BEAR", "B_LATENT", (("v6_rsi_accel", "<", -3.0), ("v6_rsi14", "<", 48.0), ("v6_atr14", "<", 0.30)), 0.05, 0.929, 34),
    SystemRule("S10I", "B_LAT ATS Surge+Slope", "ANY_NON_BEAR", "B_LATENT", (("v6_rsi_slope", "<", -0.5), ("v6_sma200_slope_20d", ">", 0.004), ("v6_ats_z_slope_4w", ">", 1.0)), 0.07, 0.944, 31),
)

SYSTEM_BY_ID = {r.system_id: r for r in SYSTEM_RULES}
SYSTEM_ORDER = [r.system_id for r in SYSTEM_RULES]

# Doc-matched short suite from HoneyDew_v6e_Short_Elite_Suite:
# - Scope: BULL regime only
# - Lane mapping uses raw lane (step05__lane), not lane_norm
SHORT_SYSTEM_RULES: Tuple[ShortSystemRule, ...] = (
    ShortSystemRule("SHS5", "BULL|MID Compression+ATS+Bounce", "MID", (("v6_compression_score", "<", 8.0), ("v6_ats_pct_off_peak_12w", ">", 0.6), ("v6_mom_5d", ">", 0.02)), 0.06, 1.000, 0.0702, 0.2406, 0.0029, 210),
    ShortSystemRule("SHS1", "BULL|B_LAT ATS Distribution+Trend", "B_LATENT", (("v6_ats_pct_off_peak_12w", ">", 0.8), ("v6_ats_z", ">", 1.0), ("ret_20d", "<", -0.15)), 0.08, 0.955, 0.1264, 0.4952, -0.0297, 220),
    ShortSystemRule("SHS6", "BULL|MID Compression+ATS+Tstat", "MID", (("v6_compression_score", "<", 10.0), ("v6_ats_pct_off_peak_12w", ">", 0.5), ("v6_tstat", ">", 0.5)), 0.07, 0.917, 0.0573, 0.2406, -0.0543, 230),
    ShortSystemRule("SHS8", "BULL|MID ATS+Downtrend+Drop", "MID", (("v6_ats_pct_off_peak_12w", ">", 0.8), ("v6_ats_z", ">", 1.0), ("ret_20d", "<", -0.15)), 0.08, 0.875, 0.0551, 0.1476, -0.0891, 240),
    ShortSystemRule("SHS7", "BULL|MID ATS+FlatMacro+Active", "MID", (("v6_ats_pct_off_peak_12w", ">", 0.8), ("v6_ats_z", ">", 1.0), ("v6_sma200_slope_20d", "<", 0.0)), 0.07, 0.864, 0.0613, 0.2425, -0.0412, 250),
    ShortSystemRule("SHS2", "BULL|B_LAT MacroBear+SMA Stack", "B_LATENT", (("v6_ats_pct_off_peak_12w", ">", 0.8), ("v6_sma200_slope_20d", "<", -0.002), ("v6_sma50_dist", "<", -0.12)), 0.08, 0.857, 0.0480, 0.2535, -0.0920, 260),
    ShortSystemRule("SHS3", "BULL|B_LAT HighATS+DeathCross+Deep", "B_LATENT", (("v6_ats_z", ">", 2.0), ("v6_sma50_vs_200", "<", -0.1), ("v6_sma20_dist", "<", -0.08)), 0.09, 0.833, 0.0800, 0.4952, -0.0740, 270),
    ShortSystemRule("SHS4", "BULL|B_LAT ATS+Bounce HiFreq", "B_LATENT", (("v6_ats_pct_off_peak_12w", ">", 0.7), ("v6_ats_z", ">", 1.0), ("ret_20d", "<", -0.15)), 0.08, 0.833, 0.0931, 0.4952, -0.1031, 280),
)
SHORT_SYSTEM_BY_ID = {r.system_id: r for r in SHORT_SYSTEM_RULES}
SHORT_SYSTEM_ORDER = [r.system_id for r in SHORT_SYSTEM_RULES]

SYSTEM2_CONVERTED_ID = "S2_SHORT_TO_LONG"
SYSTEM2_CONVERTED_STOP = 0.08
SYSTEM2_CONVERTED_PRIORITY = 95
SYSTEM2_CONVERTED_WR = 0.80
SHORT_BASE_ID = "SHORT_BASE_V4_V2"


def _safe_num(x: Any) -> float:
    try:
        v = float(pd.to_numeric(x, errors="coerce"))
        return v
    except Exception:
        return float("nan")


def _norm_dir_set(v: Any) -> set[str]:
    s = str(v or "").upper().strip()
    if s in {"LONG", "L", "BUY"}:
        return {"LONG"}
    if s in {"SHORT", "S", "SELL"}:
        return {"SHORT"}
    if s == "BOTH":
        return {"LONG", "SHORT"}
    return set()


def _normalize_text(v: Any) -> str:
    return str(v or "").strip()


def _norm_ticker(v: Any) -> str:
    return str(v or "").strip().upper()


def _to_ts(v: Any) -> pd.Timestamp:
    t = pd.to_datetime(v, errors="coerce")
    if pd.isna(t):
        return pd.NaT
    return pd.Timestamp(t).normalize()


def _get_first_present(df: pd.DataFrame, candidates: Iterable[str], default: Any = "") -> pd.Series:
    out = pd.Series([default] * len(df), index=df.index, dtype="object")
    for c in candidates:
        if c in df.columns:
            src = df[c]
            src_obj = src.astype("object")
            src_clean = src_obj.where(src_obj.notna(), default)
            src_clean = src_clean.mask(src_clean.astype(str).str.strip().eq(""), default)
            missing_mask = out.eq(default) | out.isna()
            out = out.mask(missing_mask, src_clean)
    return out


def _load_input(path: Path) -> pd.DataFrame:
    if not path.exists():
        raise FileNotFoundError(f"Input file not found: {path}")
    if path.suffix.lower() == ".parquet":
        df = pd.read_parquet(path).copy()
    else:
        df = pd.read_csv(path).copy()
    if df.empty:
        return df

    df["ticker"] = _get_first_present(df, ["ticker", "step05__ticker"]).map(_norm_ticker)
    df["signal_date"] = _get_first_present(df, ["signal_date", "step05__signal_date"]).map(_to_ts)
    df["final_direction"] = _get_first_present(df, ["final_direction", "step05__final_direction"]).astype(str).str.upper().str.strip()
    df["entry_direction"] = _get_first_present(df, ["entry_direction", "step05__entry_direction"]).astype(str).str.upper().str.strip()
    df["entry_signal"] = pd.to_numeric(_get_first_present(df, ["entry_signal", "step05__entry_signal"], default=0), errors="coerce").fillna(0).astype(int)
    df["lane_norm"] = _get_first_present(df, ["lane_norm", "step05__lane_norm", "lane", "step05__lane"]).astype(str).str.upper().str.strip()
    df["v6_lane_raw"] = _get_first_present(df, ["v6_lane_raw", "lane", "step05__lane", "lane_norm", "step05__lane_norm"]).astype(str).str.upper().str.strip()
    df["entry_regime"] = _get_first_present(df, ["entry_regime", "step05__entry_regime", "market_regime", "step04__regime"]).astype(str).str.upper().str.strip()
    df["market_regime"] = _get_first_present(df, ["market_regime", "step04__regime", "entry_regime", "step05__entry_regime"]).astype(str).str.upper().str.strip()
    df["is_peak_bull"] = pd.to_numeric(_get_first_present(df, ["is_peak_bull", "step04__is_peak_bull"], default=0), errors="coerce").fillna(0).astype(int)
    df["anomaly_week_end_date"] = _get_first_present(df, ["anomaly_week_end_date", "step05__anomaly_week_end_date"]).map(_to_ts)
    df["ret_20d"] = pd.to_numeric(_get_first_present(df, ["ret_20d", "step05__ret_20d"], default=np.nan), errors="coerce")
    df["vwap_dist_pct"] = pd.to_numeric(_get_first_present(df, ["vwap_dist_pct", "step05__vwap_dist_pct"], default=np.nan), errors="coerce")
    df["target_hold_bdays"] = pd.to_numeric(_get_first_present(df, ["target_hold_bdays", "step05__target_hold_bdays"], default=np.nan), errors="coerce")

    # Seed V6 features from Step5 output when available (preferred for live parity).
    df["v6_sma20_dist"] = pd.to_numeric(
        _get_first_present(df, ["v6_sma20_dist", "sma20_dist", "step05__sma20_dist"], default=np.nan),
        errors="coerce",
    )
    df["v6_sma200_slope_20d"] = pd.to_numeric(
        _get_first_present(df, ["v6_sma200_slope_20d", "sma200_slope_20d", "step05__sma200_slope_20d"], default=np.nan),
        errors="coerce",
    )
    atr_abs_seed = pd.to_numeric(
        _get_first_present(df, ["v6_atr14", "v6e_atr14"], default=np.nan),
        errors="coerce",
    )
    atr_pct_seed = pd.to_numeric(
        _get_first_present(df, ["atr_pct", "step05__atr_pct"], default=np.nan),
        errors="coerce",
    )
    last_close_seed = pd.to_numeric(
        _get_first_present(df, ["last_close", "step05__last_close"], default=np.nan),
        errors="coerce",
    )
    atr_from_pct = np.where(
        np.isfinite(atr_pct_seed) & np.isfinite(last_close_seed),
        atr_pct_seed * last_close_seed,
        np.where(np.isfinite(atr_pct_seed), atr_pct_seed * 100.0, np.nan),
    )
    df["v6_atr14"] = np.where(np.isfinite(atr_abs_seed), atr_abs_seed, atr_from_pct)
    df["v6_rsi14"] = pd.to_numeric(
        _get_first_present(df, ["v6_rsi14", "v6e_rsi14", "rsi14", "rsi_14", "step05__rsi14"], default=np.nan),
        errors="coerce",
    )
    df["v6_rsi_slope"] = pd.to_numeric(
        _get_first_present(df, ["v6_rsi_slope", "v6e_rsi_slope", "rsi_slope", "step05__rsi_slope"], default=np.nan),
        errors="coerce",
    )
    df["v6_rsi_accel"] = pd.to_numeric(
        _get_first_present(df, ["v6_rsi_accel", "v6e_rsi_accel", "rsi_accel", "step05__rsi_accel"], default=np.nan),
        errors="coerce",
    )
    z_explicit = pd.to_numeric(_get_first_present(df, ["v6_ats_z"], default=np.nan), errors="coerce")
    z_step01 = pd.to_numeric(_get_first_present(df, ["step01_history__z_score"], default=np.nan), errors="coerce")
    z_step05 = pd.to_numeric(_get_first_present(df, ["step05__step01_history__z_score"], default=np.nan), errors="coerce")
    dir_u = df["final_direction"].astype(str).str.upper().str.strip()
    # Preserve historical doc-matched behavior:
    # - LONG research systems use Step5 point-in-time z-score when available.
    # - SHORT elite systems use step01_history z-score stream.
    z_dir = np.where(
        dir_u.eq("LONG"),
        np.where(np.isfinite(z_step05), z_step05, z_step01),
        np.where(
            dir_u.eq("SHORT"),
            np.where(np.isfinite(z_step01), z_step01, z_step05),
            np.where(np.isfinite(z_step05), z_step05, z_step01),
        ),
    )
    df["v6_ats_z"] = np.where(np.isfinite(z_explicit), z_explicit, z_dir)
    df["v6_ats_z_slope_4w"] = pd.to_numeric(
        _get_first_present(df, ["v6_ats_z_slope_4w", "ats_z_slope_4w", "step05__ats_z_slope_4w"], default=np.nan),
        errors="coerce",
    )
    df["v6_compression_score"] = pd.to_numeric(
        _get_first_present(df, ["v6_compression_score", "compression_score", "step05__compression_score"], default=np.nan),
        errors="coerce",
    )
    df["v6_sma50_dist"] = pd.to_numeric(
        _get_first_present(df, ["v6_sma50_dist", "sma50_dist", "step05__sma50_dist"], default=np.nan),
        errors="coerce",
    )
    df["v6_sma50_vs_200"] = pd.to_numeric(
        _get_first_present(df, ["v6_sma50_vs_200", "sma50_vs_200", "step05__sma50_vs_200"], default=np.nan),
        errors="coerce",
    )
    df["v6_ats_pct_off_peak_12w"] = pd.to_numeric(
        _get_first_present(df, ["v6_ats_pct_off_peak_12w", "ats_pct_off_peak_12w"], default=np.nan),
        errors="coerce",
    )
    df["v6_t_ret"] = pd.to_numeric(_get_first_present(df, ["v6_t_ret", "t_ret", "step05__t_ret"], default=np.nan), errors="coerce")
    df["v6_t_minus_1_ret"] = pd.to_numeric(_get_first_present(df, ["v6_t_minus_1_ret", "t_minus_1_ret", "step05__t_minus_1_ret"], default=np.nan), errors="coerce")
    df["v6_t_minus_2_ret"] = pd.to_numeric(_get_first_present(df, ["v6_t_minus_2_ret", "t_minus_2_ret", "step05__t_minus_2_ret"], default=np.nan), errors="coerce")
    df["v6_t_minus_3_ret"] = pd.to_numeric(_get_first_present(df, ["v6_t_minus_3_ret", "t_minus_3_ret", "step05__t_minus_3_ret"], default=np.nan), errors="coerce")
    df["v6_t_minus_4_ret"] = pd.to_numeric(_get_first_present(df, ["v6_t_minus_4_ret", "t_minus_4_ret", "step05__t_minus_4_ret"], default=np.nan), errors="coerce")
    df["v6_t_minus_5_ret"] = pd.to_numeric(_get_first_present(df, ["v6_t_minus_5_ret", "t_minus_5_ret", "step05__t_minus_5_ret"], default=np.nan), errors="coerce")
    mats = np.column_stack(
        [
            df["v6_t_ret"].to_numpy(dtype=float),
            df["v6_t_minus_1_ret"].to_numpy(dtype=float),
            df["v6_t_minus_2_ret"].to_numpy(dtype=float),
            df["v6_t_minus_3_ret"].to_numpy(dtype=float),
            df["v6_t_minus_4_ret"].to_numpy(dtype=float),
            df["v6_t_minus_5_ret"].to_numpy(dtype=float),
        ]
    )
    valid_n = np.sum(np.isfinite(mats), axis=1)
    full_mask = valid_n == 6
    tstat_seed = np.full(len(df), np.nan, dtype=float)
    mom_seed = np.full(len(df), np.nan, dtype=float)
    if np.any(full_mask):
        mats_full = mats[full_mask]
        mean6 = np.mean(mats_full, axis=1)
        std6 = np.std(mats_full, axis=1, ddof=0)
        denom = std6 / math.sqrt(6.0)
        tvals = np.full(mean6.shape[0], np.nan, dtype=float)
        np.divide(mean6, denom, out=tvals, where=np.isfinite(denom) & (denom > 0))
        tstat_seed[full_mask] = tvals
        mom_seed[full_mask] = np.sum(mats_full, axis=1)
    df["v6_tstat"] = pd.to_numeric(
        _get_first_present(df, ["v6_tstat", "tstat", "calc_tstat", "step05__tstat"], default=np.nan),
        errors="coerce",
    )
    df["v6_mom_5d"] = pd.to_numeric(
        _get_first_present(df, ["v6_mom_5d", "mom_5d", "calc_mom_5d", "step05__mom_5d"], default=np.nan),
        errors="coerce",
    )
    df["v6_tstat"] = df["v6_tstat"].where(df["v6_tstat"].notna(), tstat_seed)
    df["v6_mom_5d"] = df["v6_mom_5d"].where(df["v6_mom_5d"].notna(), mom_seed)

    if "signal_key" not in df.columns:
        df["signal_key"] = df.index.astype(str)
    df["signal_key"] = df["signal_key"].astype(str)

    # Drop malformed rows early; they cannot be traded and can poison downstream sorting/sizing.
    bad_ticker = df["ticker"].astype(str).str.strip().str.upper().isin({"", "NAN", "NONE", "NULL"})
    if bad_ticker.any():
        df = df.loc[~bad_ticker].copy()

    return df


def _load_step1_like(path: Optional[Path]) -> pd.DataFrame:
    empty = pd.DataFrame(columns=["ticker", "week", "z_score", "percentile", "ats_weekly_shares"])
    if path is None or (not path.exists()):
        return empty
    if path.suffix.lower() == ".parquet":
        d = pd.read_parquet(path).copy()
    else:
        d = pd.read_csv(path).copy()
    if d.empty:
        return empty
    tcol = "issueSymbolIdentifier" if "issueSymbolIdentifier" in d.columns else ("ticker" if "ticker" in d.columns else "")
    if not tcol:
        return empty
    wcol = "week" if "week" in d.columns else ""
    if not wcol:
        return empty
    zcol = "z_score" if "z_score" in d.columns else None
    pcol = "percentile" if "percentile" in d.columns else None
    acol = "ats_weekly_shares" if "ats_weekly_shares" in d.columns else None
    keep = [tcol, wcol] + [c for c in [zcol, pcol, acol] if c]
    out = d[keep].copy()
    rename_map = {tcol: "ticker", wcol: "week"}
    if zcol:
        rename_map[zcol] = "z_score"
    if pcol:
        rename_map[pcol] = "percentile"
    if acol:
        rename_map[acol] = "ats_weekly_shares"
    out = out.rename(columns=rename_map)
    for c in ["z_score", "percentile", "ats_weekly_shares"]:
        if c not in out.columns:
            out[c] = np.nan
    out["ticker"] = out["ticker"].map(_norm_ticker)
    out["week"] = pd.to_datetime(out["week"], errors="coerce").dt.normalize()
    out["z_score"] = pd.to_numeric(out["z_score"], errors="coerce")
    out["percentile"] = pd.to_numeric(out["percentile"], errors="coerce")
    out["ats_weekly_shares"] = pd.to_numeric(out["ats_weekly_shares"], errors="coerce")
    out = out.dropna(subset=["ticker", "week"]).sort_values(["ticker", "week"], kind="mergesort")
    return out


def _build_ats_history(step1_curr: pd.DataFrame, step1_tape: pd.DataFrame) -> pd.DataFrame:
    frames = []
    if step1_tape is not None and not step1_tape.empty:
        frames.append(step1_tape)
    if step1_curr is not None and not step1_curr.empty:
        frames.append(step1_curr)
    if not frames:
        return pd.DataFrame(columns=["ticker", "week", "z_score", "percentile", "ats_weekly_shares"])
    out = pd.concat(frames, ignore_index=True)
    for c in ["z_score", "percentile", "ats_weekly_shares"]:
        if c not in out.columns:
            out[c] = np.nan
    out = out.sort_values(["ticker", "week"], kind="mergesort")
    out = out.drop_duplicates(subset=["ticker", "week"], keep="last")
    return out.reset_index(drop=True)


def _attach_ats_features(df: pd.DataFrame, step1_curr: pd.DataFrame, step1_hist: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    if "v6_ats_z" not in out.columns:
        out["v6_ats_z"] = np.nan
    if "v6_ats_z_slope_4w" not in out.columns:
        out["v6_ats_z_slope_4w"] = np.nan
    if "v6_ats_pct_off_peak_12w" not in out.columns:
        out["v6_ats_pct_off_peak_12w"] = np.nan
    if out.empty:
        return out

    hist = _build_ats_history(step1_curr=step1_curr, step1_tape=step1_hist)
    if hist.empty:
        return out
    hist["z_score"] = pd.to_numeric(hist["z_score"], errors="coerce")
    hist["percentile"] = pd.to_numeric(hist["percentile"], errors="coerce")
    hist = hist.sort_values(["ticker", "week"], kind="mergesort").copy()
    hist["pct_peak_12"] = hist.groupby("ticker", sort=False)["percentile"].transform(
        lambda s: s.rolling(12, min_periods=1).max()
    )
    hist["ats_pct_off_peak_12w"] = np.where(
        np.isfinite(hist["pct_peak_12"])
        & np.isfinite(hist["percentile"])
        & (hist["pct_peak_12"] > 0),
        1.0 - (hist["percentile"] / hist["pct_peak_12"]),
        np.nan,
    )
    hist["ats_pct_off_peak_12w"] = pd.to_numeric(hist["ats_pct_off_peak_12w"], errors="coerce").clip(lower=0.0, upper=1.0)

    # Use anomaly week when present; fallback to signal_date for Step5 files that don't carry anomaly date.
    ats_ref_date = out["anomaly_week_end_date"].copy()
    if "signal_date" in out.columns:
        ats_ref_date = ats_ref_date.where(ats_ref_date.notna(), out["signal_date"])

    # Current-week ATS features on exact reference week where available.
    left = pd.DataFrame({"ticker": out["ticker"], "ats_ref_date": ats_ref_date})
    left["_ix"] = np.arange(len(left))
    right = hist.rename(
        columns={
            "week": "ats_ref_date",
            "z_score": "v6_ats_z_tmp",
            "ats_pct_off_peak_12w": "v6_ats_pct_off_peak_12w_tmp",
        }
    )
    right = right[["ticker", "ats_ref_date", "v6_ats_z_tmp", "v6_ats_pct_off_peak_12w_tmp"]]
    j = left.merge(right, on=["ticker", "ats_ref_date"], how="left")
    z_join = pd.to_numeric(j["v6_ats_z_tmp"], errors="coerce")
    off_peak_join = pd.to_numeric(j["v6_ats_pct_off_peak_12w_tmp"], errors="coerce")
    out.loc[j["_ix"].values, "v6_ats_z"] = out.loc[j["_ix"].values, "v6_ats_z"].where(
        out.loc[j["_ix"].values, "v6_ats_z"].notna(), z_join.values
    )
    out.loc[j["_ix"].values, "v6_ats_pct_off_peak_12w"] = out.loc[j["_ix"].values, "v6_ats_pct_off_peak_12w"].where(
        out.loc[j["_ix"].values, "v6_ats_pct_off_peak_12w"].notna(), off_peak_join.values
    )

    # Fallback for missing ATS values: latest <= anomaly week.
    missing = (out["v6_ats_z"].isna() | out["v6_ats_pct_off_peak_12w"].isna()) & ats_ref_date.notna()
    if missing.any():
        fallback_rows = []
        for tkr, grp in out[missing].groupby("ticker", sort=False):
            hh = hist[hist["ticker"].eq(tkr)][["week", "z_score", "ats_pct_off_peak_12w"]].sort_values("week")
            if hh.empty:
                continue
            q = pd.DataFrame(
                {
                    "signal_key": grp["signal_key"].astype(str),
                    "ats_ref_date": ats_ref_date.loc[grp.index],
                }
            ).sort_values("ats_ref_date")
            m = pd.merge_asof(
                q,
                hh.rename(columns={"week": "ats_ref_date"}),
                on="ats_ref_date",
                direction="backward",
            )
            fallback_rows.append(m)
        if fallback_rows:
            fb = pd.concat(fallback_rows, ignore_index=True)
            z_map = dict(zip(fb["signal_key"].astype(str), pd.to_numeric(fb["z_score"], errors="coerce")))
            off_peak_map = dict(
                zip(
                    fb["signal_key"].astype(str),
                    pd.to_numeric(fb["ats_pct_off_peak_12w"], errors="coerce"),
                )
            )
            out.loc[missing, "v6_ats_z"] = out.loc[missing, "signal_key"].astype(str).map(z_map)
            out.loc[missing, "v6_ats_pct_off_peak_12w"] = out.loc[missing, "signal_key"].astype(str).map(off_peak_map)

    # Build 4w slope per ticker+week.
    hist = hist.dropna(subset=["z_score"]).copy()
    if hist.empty:
        return out
    hist = hist.sort_values(["ticker", "week"], kind="mergesort")
    by_ticker: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}
    for tkr, g in hist.groupby("ticker", sort=False):
        by_ticker[tkr] = (
            g["week"].to_numpy(dtype="datetime64[ns]"),
            g["z_score"].to_numpy(dtype=float),
        )

    slope_vals = np.full(len(out), np.nan, dtype=float)
    for i, r in out.iterrows():
        tkr = str(r.get("ticker", "")).upper()
        wk = _to_ts(r.get("anomaly_week_end_date"))
        if pd.isna(wk):
            wk = _to_ts(r.get("signal_date"))
        if not tkr or pd.isna(wk):
            continue
        rec = by_ticker.get(tkr)
        if rec is None:
            continue
        weeks, z = rec
        idx = int(np.searchsorted(weeks, np.datetime64(wk), side="right"))
        if idx <= 0:
            continue
        vals = z[:idx]
        vals = vals[np.isfinite(vals)]
        if len(vals) < 2:
            continue
        vals = vals[-4:]
        x = np.arange(len(vals), dtype=float)
        try:
            slope = float(np.polyfit(x, vals, 1)[0])
        except Exception:
            slope = np.nan
        slope_vals[i] = slope
    # Keep upstream/annotated slope when already present; compute only as fallback.
    prev_slope = pd.to_numeric(out["v6_ats_z_slope_4w"], errors="coerce")
    out["v6_ats_z_slope_4w"] = prev_slope.where(prev_slope.notna(), slope_vals)
    return out


def _compute_rsi14(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    rsi = rsi.where(avg_loss > 0, 100.0)
    return rsi


def _compute_price_features_for_ticker(g: pd.DataFrame) -> pd.DataFrame:
    d = g.sort_values("date", kind="mergesort").copy()
    for c in ["open", "high", "low", "close", "volume"]:
        d[c] = pd.to_numeric(d.get(c), errors="coerce")
    d = d.dropna(subset=["date", "close"]).copy()
    if d.empty:
        return d

    close = d["close"]
    high = pd.to_numeric(d["high"], errors="coerce")
    low = pd.to_numeric(d["low"], errors="coerce")
    prev_close = close.shift(1)

    tr = pd.concat(
        [
            (high - low).abs(),
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr14 = tr.rolling(14, min_periods=14).mean()
    d["v6_atr14"] = atr14

    sma20 = close.rolling(20, min_periods=20).mean()
    sma200 = close.rolling(200, min_periods=200).mean()
    d["v6_sma20_dist"] = (close - sma20) / sma20.replace(0.0, np.nan)
    # Align with Step5 trend guardrail: 20-day pct change in SMA200, then normalized per day.
    sma200_ratio_20d = (sma200 / sma200.shift(20).replace(0.0, np.nan)) - 1.0
    d["v6_sma200_slope_20d"] = sma200_ratio_20d / 20.0

    d["v6_rsi14"] = _compute_rsi14(close, period=14)
    d["v6_rsi_slope"] = d["v6_rsi14"].diff()
    d["v6_rsi_accel"] = d["v6_rsi_slope"].diff()

    ret = close.pct_change()
    d["v6_t_ret"] = ret
    d["v6_t_minus_1_ret"] = ret.shift(1)
    d["v6_t_minus_2_ret"] = ret.shift(2)
    d["v6_t_minus_3_ret"] = ret.shift(3)
    d["v6_t_minus_4_ret"] = ret.shift(4)
    d["v6_t_minus_5_ret"] = ret.shift(5)

    mats = np.column_stack(
        [
            d["v6_t_ret"].to_numpy(dtype=float),
            d["v6_t_minus_1_ret"].to_numpy(dtype=float),
            d["v6_t_minus_2_ret"].to_numpy(dtype=float),
            d["v6_t_minus_3_ret"].to_numpy(dtype=float),
            d["v6_t_minus_4_ret"].to_numpy(dtype=float),
            d["v6_t_minus_5_ret"].to_numpy(dtype=float),
        ]
    )
    valid_n = np.sum(np.isfinite(mats), axis=1)
    row_n = mats.shape[0]
    tstat = np.full(row_n, np.nan, dtype=float)
    mom5 = np.full(row_n, np.nan, dtype=float)

    full_mask = valid_n == 6
    if np.any(full_mask):
        mats_full = mats[full_mask]
        mean6 = np.mean(mats_full, axis=1)
        std6 = np.std(mats_full, axis=1, ddof=0)
        denom = std6 / math.sqrt(6.0)

        tvals = np.full(mean6.shape[0], np.nan, dtype=float)
        np.divide(mean6, denom, out=tvals, where=np.isfinite(denom) & (denom > 0))

        tstat[full_mask] = tvals
        mom5[full_mask] = np.sum(mats_full, axis=1)

    d["v6_tstat"] = tstat
    d["v6_mom_5d"] = mom5
    return d


def _attach_price_features(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    for c in FEATURE_COLS:
        if c not in out.columns:
            out[c] = np.nan
    if out.empty or get_ohlcv_daily is None:
        return out

    tickers = sorted({t for t in out["ticker"].astype(str) if t})
    if not tickers:
        return out

    s0 = out["signal_date"].dropna()
    if s0.empty:
        return out
    start_date = (s0.min() - pd.Timedelta(days=420)).date()
    end_date = (s0.max() + pd.Timedelta(days=3)).date()
    try:
        raw = get_ohlcv_daily(
            tickers,
            start_date=start_date,
            end_date=end_date,
            source_order_override=["cache", "db"],
            allow_db_writes=False,
        )
    except Exception:
        raw = pd.DataFrame()
    if raw is None or raw.empty:
        return out

    d = raw.copy()
    d["ticker"] = d["ticker"].map(_norm_ticker)
    d["date"] = pd.to_datetime(d["date"], errors="coerce").dt.normalize()
    d = d.dropna(subset=["ticker", "date"]).copy()
    if d.empty:
        return out

    feats = []
    for tkr, g in d.groupby("ticker", sort=False):
        gg = _compute_price_features_for_ticker(g)
        if gg.empty:
            continue
        gg = gg[["ticker", "date"] + [c for c in FEATURE_COLS if c in gg.columns]].copy()
        feats.append(gg)
    if not feats:
        return out
    feat = pd.concat(feats, ignore_index=True)
    feat = feat.sort_values(["ticker", "date"], kind="mergesort")

    merged_parts = []
    out = out.sort_values(["ticker", "signal_date"], kind="mergesort").reset_index(drop=True)
    for tkr, g in out.groupby("ticker", sort=False):
        ff = feat[feat["ticker"].eq(tkr)].copy()
        if ff.empty:
            merged_parts.append(g.copy())
            continue
        ff = ff.drop(columns=["ticker"], errors="ignore")
        # Avoid left/right feature name collisions; merge as *_feat then fill missing left values.
        rename_map = {c: f"{c}__feat" for c in FEATURE_COLS if c in ff.columns}
        ff = ff.rename(columns=rename_map)
        m = pd.merge_asof(
            g.sort_values("signal_date"),
            ff.sort_values("date"),
            left_on="signal_date",
            right_on="date",
            direction="backward",
        )
        m = m.drop(columns=["date"], errors="ignore")
        for c in FEATURE_COLS:
            rc = f"{c}__feat"
            if rc in m.columns:
                m[c] = m[c].where(m[c].notna(), m[rc])
                m = m.drop(columns=[rc], errors="ignore")
        merged_parts.append(m)
    out2 = pd.concat(merged_parts, ignore_index=True)
    return out2


def _scope_ok(scope: str, regime: str, is_peak_bull: bool) -> bool:
    r = str(regime or "").upper().strip()
    pb = bool(is_peak_bull) or r == "PEAK_BULL"
    if scope == "NEUTRAL":
        return r == "NEUTRAL"
    if scope in {"BULL_LEGACY", "BULL_PB"}:
        return r in {"BULL", "PEAK_BULL"} or pb
    if scope == "PB_ONLY":
        return pb
    if scope == "ANY_NON_BEAR":
        return r != "BEAR"
    return False


def _eval_cond(val: float, op: str, threshold: float) -> bool:
    if not np.isfinite(val):
        return False
    if op == "<":
        return bool(val < threshold)
    if op == "<=":
        return bool(val <= threshold)
    if op == ">":
        return bool(val > threshold)
    if op == ">=":
        return bool(val >= threshold)
    return False


def _rule_match(rule: SystemRule, row: pd.Series) -> bool:
    lane = str(row.get("lane_norm", "")).upper().strip()
    regime = str(row.get("market_regime", "")).upper().strip()
    is_pb = bool(pd.to_numeric(row.get("is_peak_bull"), errors="coerce") == 1)
    if lane != rule.lane:
        return False
    if not _scope_ok(rule.scope, regime, is_pb):
        return False
    if regime == "BEAR":
        return False
    for col, op, thr in rule.conds:
        v = _safe_num(row.get(col))
        if not _eval_cond(v, op, thr):
            return False
    return True


def _short_rule_match(rule: ShortSystemRule, row: pd.Series) -> bool:
    lane_raw = str(row.get("v6_lane_raw", "")).upper().strip()
    regime = str(row.get("market_regime", "")).upper().strip()
    if lane_raw != rule.lane:
        return False
    # Short elite suite is calibrated on BULL rows only.
    if regime != "BULL":
        return False
    for col, op, thr in rule.conds:
        v = _safe_num(row.get(col))
        if not _eval_cond(v, op, thr):
            return False
    return True


def _load_priority_overrides(path: Path) -> Dict[str, int]:
    if not path.exists() or path.stat().st_size <= 0:
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    out: Dict[str, int] = {}
    if isinstance(payload, dict):
        direct = payload.get("priority_overrides")
        if isinstance(direct, dict):
            for k, v in direct.items():
                sid = str(k or "").strip().upper()
                vv = pd.to_numeric(v, errors="coerce")
                if sid and np.isfinite(vv):
                    out[sid] = int(vv)
        systems = payload.get("systems")
        if isinstance(systems, list):
            for row in systems:
                if not isinstance(row, dict):
                    continue
                sid = str(row.get("system_id", "")).strip().upper()
                vv = pd.to_numeric(row.get("new_priority"), errors="coerce")
                if sid and np.isfinite(vv):
                    out[sid] = int(vv)
    return out


def _priority_for(system_id: str, static_priority: int, overrides: Dict[str, int]) -> Tuple[int, str]:
    sid = str(system_id or "").strip().upper()
    if sid and sid in overrides:
        return int(overrides[sid]), "dynamic_override"
    return int(static_priority), "static"


def _pick_primary_system(matched_ids: Sequence[str]) -> str:
    if not matched_ids:
        return ""
    # When multiple systems match, choose the best explicit priority
    # (lower number = higher priority). Tie-break by rule declaration order.
    pos = {sid: i for i, sid in enumerate(SYSTEM_ORDER)}
    return sorted(
        matched_ids,
        key=lambda s: (
            int(getattr(SYSTEM_BY_ID.get(s), "priority", 9999)),
            int(pos.get(s, 9999)),
        ),
    )[0]


def _pick_primary_short_system(matched_ids: Sequence[str]) -> str:
    if not matched_ids:
        return ""
    pos = {sid: i for i, sid in enumerate(SHORT_SYSTEM_ORDER)}
    return sorted(
        matched_ids,
        key=lambda s: (
            int(getattr(SHORT_SYSTEM_BY_ID.get(s), "priority", 9999)),
            int(pos.get(s, 9999)),
        ),
    )[0]


def _build_block_reason(row: pd.Series, matched: Sequence[str], has_long: bool) -> str:
    if matched:
        return ""
    if not has_long:
        return "not_long_candidate"
    miss = []
    for c in ["v6_sma20_dist", "v6_sma200_slope_20d", "v6_atr14", "v6_rsi14", "v6_rsi_slope", "v6_rsi_accel", "v6_ats_z"]:
        if not np.isfinite(_safe_num(row.get(c))):
            miss.append(c)
    if miss:
        return "missing_features:" + ",".join(miss)
    return "no_system_match"


def _build_short_block_reason(row: pd.Series, matched: Sequence[str], has_short: bool) -> str:
    if matched:
        return ""
    if not has_short:
        return "not_short_candidate"
    miss = []
    for c in [
        "v6_lane_raw",
        "v6_compression_score",
        "v6_ats_pct_off_peak_12w",
        "v6_mom_5d",
        "v6_ats_z",
        "v6_tstat",
        "v6_sma200_slope_20d",
        "v6_sma50_dist",
        "v6_sma50_vs_200",
        "v6_sma20_dist",
        "ret_20d",
    ]:
        v = row.get(c)
        if c == "v6_lane_raw":
            if str(v or "").strip() == "":
                miss.append(c)
            continue
        if not np.isfinite(_safe_num(v)):
            miss.append(c)
    if miss:
        return "missing_features:" + ",".join(miss)
    regime = str(row.get("market_regime", "")).upper().strip()
    if regime != "BULL":
        return "short_regime_not_bull"
    return "no_short_system_match"


def _apply_systems(
    df: pd.DataFrame, include_short_converted: bool = True, priority_overrides: Optional[Dict[str, int]] = None
) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    p_overrides = priority_overrides or {}
    allowed_long_rows: List[Dict[str, Any]] = []
    allowed_short_rows: List[Dict[str, Any]] = []
    blocked_rows: List[Dict[str, Any]] = []
    decision_rows: List[Dict[str, Any]] = []

    for _, r in df.iterrows():
        dset = _norm_dir_set(r.get("final_direction"))
        has_long = "LONG" in dset
        has_short = "SHORT" in dset
        matched = [rule.system_id for rule in SYSTEM_RULES if has_long and _rule_match(rule, r)]
        short_matched = [rule.system_id for rule in SHORT_SYSTEM_RULES if has_short and _short_rule_match(rule, r)]
        converted = False
        converted_match = False
        if include_short_converted and (not has_long) and has_short:
            # Use System2 conditions on SHORT rows and convert to LONG if matched.
            s2 = SYSTEM_BY_ID["S2"]
            converted_match = _rule_match(s2, r)
            converted = bool(converted_match)
        primary = _pick_primary_system(matched)
        short_primary = _pick_primary_short_system(short_matched)
        block_reason = _build_block_reason(r, matched, has_long)
        short_block_reason = _build_short_block_reason(r, short_matched, has_short)

        base = r.to_dict()
        base["v6_system_hits"] = ",".join(matched)
        base["v6_short_system_hits"] = ",".join(short_matched)
        base["v6_version"] = "v6e_system10_18plus_shortconv"

        if primary:
            rule = SYSTEM_BY_ID[primary]
            use_prio, prio_src = _priority_for(rule.system_id, int(rule.priority), p_overrides)
            row_out = dict(base)
            row_out["v6_system_id"] = rule.system_id
            row_out["v6_system_name"] = rule.system_name
            row_out["v6_system_scope"] = rule.scope
            row_out["v6_priority"] = int(use_prio)
            row_out["v6_priority_source"] = prio_src
            row_out["v6_wr_prior"] = float(rule.wr_prior)
            row_out["v6_stop_loss_pct"] = float(rule.stop_loss_pct)
            row_out["v6_target_hold_bdays"] = 5
            row_out["v6_gate_pass"] = 1
            row_out["v6_gate_reason"] = "matched_system"
            row_out["v6_direction"] = "LONG"
            row_out["entry_direction"] = "LONG"
            row_out["entry_signal"] = 1
            row_out["final_direction"] = "LONG"
            row_out["target_hold_bdays"] = 5
            row_out["v6_avg_5d"] = np.nan
            row_out["v6_max_win_5d"] = np.nan
            row_out["v6_max_loss_5d"] = np.nan
            allowed_long_rows.append(row_out)
        elif converted:
            use_prio, prio_src = _priority_for(SYSTEM2_CONVERTED_ID, int(SYSTEM2_CONVERTED_PRIORITY), p_overrides)
            row_out = dict(base)
            row_out["v6_system_id"] = SYSTEM2_CONVERTED_ID
            row_out["v6_system_name"] = "NEUT|B_LAT SHORT->LONG Macro+ATS"
            row_out["v6_system_scope"] = "NEUTRAL_SHORT_CONVERTED"
            row_out["v6_priority"] = int(use_prio)
            row_out["v6_priority_source"] = prio_src
            row_out["v6_wr_prior"] = float(SYSTEM2_CONVERTED_WR)
            row_out["v6_stop_loss_pct"] = float(SYSTEM2_CONVERTED_STOP)
            row_out["v6_target_hold_bdays"] = 5
            row_out["v6_gate_pass"] = 1
            row_out["v6_gate_reason"] = "short_converted_to_long_s2"
            row_out["v6_direction"] = "LONG"
            row_out["entry_direction"] = "LONG"
            row_out["entry_signal"] = 1
            row_out["final_direction"] = "LONG"
            row_out["target_hold_bdays"] = 5
            row_out["v6_system_hits"] = "S2_SHORT_CONVERTED"
            row_out["v6_avg_5d"] = np.nan
            row_out["v6_max_win_5d"] = np.nan
            row_out["v6_max_loss_5d"] = np.nan
            allowed_long_rows.append(row_out)
        else:
            if has_long:
                row_blocked = dict(base)
                row_blocked["v6_gate_pass"] = 0
                row_blocked["v6_gate_reason"] = block_reason
                row_blocked["v6_direction"] = "LONG"
                blocked_rows.append(row_blocked)

        if has_short and (not converted):
            if short_primary:
                srule = SHORT_SYSTEM_BY_ID[short_primary]
                use_prio, prio_src = _priority_for(srule.system_id, int(srule.priority), p_overrides)
                row_short = dict(base)
                row_short["v6_system_id"] = srule.system_id
                row_short["v6_system_name"] = srule.system_name
                row_short["v6_system_scope"] = "BULL"
                row_short["v6_priority"] = int(use_prio)
                row_short["v6_priority_source"] = prio_src
                row_short["v6_wr_prior"] = float(srule.wr_prior)
                row_short["v6_stop_loss_pct"] = float(srule.stop_loss_pct)
                row_short["v6_target_hold_bdays"] = 5
                row_short["v6_gate_pass"] = 1
                row_short["v6_gate_reason"] = "matched_short_system"
                row_short["v6_direction"] = "SHORT"
                row_short["entry_direction"] = "SHORT"
                row_short["entry_signal"] = 1
                row_short["final_direction"] = "SHORT"
                row_short["short_allowed"] = 1
                row_short["target_hold_bdays"] = 5
                row_short["v6_avg_5d"] = float(srule.avg_5d)
                row_short["v6_max_win_5d"] = float(srule.max_win_5d)
                row_short["v6_max_loss_5d"] = float(srule.max_loss_5d)
                allowed_short_rows.append(row_short)
            else:
                row_short_blocked = dict(base)
                row_short_blocked["v6_gate_pass"] = 0
                row_short_blocked["v6_gate_reason"] = short_block_reason
                row_short_blocked["v6_direction"] = "SHORT"
                blocked_rows.append(row_short_blocked)

        dec = dict(base)
        dec["v6_matched_systems"] = ",".join(matched)
        dec["v6_short_matched_systems"] = ",".join(short_matched)
        dec["v6_primary_system"] = primary
        dec["v6_primary_short_system"] = short_primary
        dec["v6_short_converted"] = int(converted)
        dec["v6_has_long_base"] = int(has_long)
        dec["v6_has_short_base"] = int(has_short)
        dec["v6_block_reason"] = block_reason
        dec["v6_short_block_reason"] = short_block_reason
        decision_rows.append(dec)

    allowed_long = pd.DataFrame(allowed_long_rows)
    allowed_short = pd.DataFrame(allowed_short_rows)
    blocked = pd.DataFrame(blocked_rows)
    decisions = pd.DataFrame(decision_rows)

    if not allowed_long.empty or not allowed_short.empty:
        combined = pd.concat([allowed_long, allowed_short], ignore_index=True)
    else:
        # Keep schema when no systems match, so downstream Step7 can still read
        # a valid Step5-like CSV without crashing on missing headers.
        combined = df.iloc[0:0].copy()
        for c in SYSTEM_COLS + ["v6_avg_5d", "v6_max_win_5d", "v6_max_loss_5d", "v6_short_system_hits"]:
            if c not in combined.columns:
                combined[c] = np.nan
        if "v6_version" in combined.columns:
            combined["v6_version"] = combined["v6_version"].astype(object)
    if not combined.empty:
        combined = combined.copy()
        # Defensive defaults so unexpected sparse inputs never crash sort.
        if "ticker" not in combined.columns:
            combined["ticker"] = ""
        combined["ticker"] = combined["ticker"].astype(str).str.upper().str.strip()
        if "v6_direction" not in combined.columns:
            combined["v6_direction"] = ""
        combined["v6_direction"] = combined["v6_direction"].astype(str).str.upper().str.strip()
        if "v6_priority" not in combined.columns:
            combined["v6_priority"] = 9999
        combined["v6_priority"] = pd.to_numeric(combined["v6_priority"], errors="coerce").fillna(9999).astype(int)
        if "class_priority" not in combined.columns:
            combined["class_priority"] = 0
        combined["class_priority"] = pd.to_numeric(combined["class_priority"], errors="coerce").fillna(0).astype(int)
        if "watch_score" not in combined.columns:
            combined["watch_score"] = 0.0
        combined["watch_score"] = pd.to_numeric(combined["watch_score"], errors="coerce").fillna(0.0).astype(float)

        combined = combined.sort_values(
            ["v6_direction", "v6_priority", "class_priority", "watch_score", "ticker"],
            ascending=[True, True, False, False, True],
            kind="mergesort",
        ).reset_index(drop=True)
    return combined, allowed_long, allowed_short, blocked, decisions


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Step5 V6E System10 gate (18 systems + optional short->long conversion).")
    ap.add_argument("--input", required=True, type=str, help="Step5 input CSV/Parquet path.")
    ap.add_argument("--output-combined", default="", type=str, help="Output combined V6 file.")
    ap.add_argument("--output-long", default="", type=str, help="Output LONG V6 file.")
    ap.add_argument("--output-short", default="", type=str, help="Output SHORT V6 file.")
    ap.add_argument("--output-blocked", default="", type=str, help="Output blocked candidates file.")
    ap.add_argument("--output-decisions", default="", type=str, help="Optional output decision log CSV.")
    ap.add_argument("--output-summary", default="", type=str, help="Optional summary JSON path.")
    ap.add_argument(
        "--no-aux-outputs",
        action="store_true",
        help="Write only --output-combined (skip long/short/blocked/decisions/summary sidecar outputs).",
    )
    ap.add_argument("--step1-csv", default="", type=str, help="Optional Step1 candidates CSV for current run/tier.")
    ap.add_argument(
        "--step01-history",
        default="",
        type=str,
        help="Optional Step01 history parquet or csv for ATS features (default: HoneyDew/data/tape/step01_history.parquet).",
    )
    ap.add_argument(
        "--priority-override-json",
        default="",
        type=str,
        help="Optional JSON file with dynamic v6 priority overrides.",
    )
    ap.add_argument("--no-short-convert", action="store_true", help="Disable S2 short-to-long conversion.")
    ap.add_argument("--verbose", action="store_true")
    return ap.parse_args()


def _default_output(inp: Path, suffix: str) -> Path:
    return inp.parent / f"{inp.stem}{suffix}.csv"


def main() -> int:
    args = parse_args()
    inp = Path(args.input).expanduser().resolve()
    df = _load_input(inp)
    if df.empty:
        print("[v6e-gate] Input is empty; nothing to do.")
        return 0

    step1_csv = Path(args.step1_csv).expanduser().resolve() if str(args.step1_csv).strip() else None
    step1_hist = Path(args.step01_history).expanduser().resolve() if str(args.step01_history).strip() else (ROOT_DIR / "HoneyDew/data/tape/step01_history.parquet")

    s1_curr = _load_step1_like(step1_csv)
    s1_hist = _load_step1_like(step1_hist)
    work = _attach_ats_features(df, step1_curr=s1_curr, step1_hist=s1_hist)
    work = _attach_price_features(work)
    priority_override_path = Path(args.priority_override_json).expanduser().resolve() if str(args.priority_override_json).strip() else None
    priority_overrides = _load_priority_overrides(priority_override_path) if priority_override_path is not None else {}

    combined, allowed_long, allowed_short, blocked, decisions = _apply_systems(
        work,
        include_short_converted=(not bool(args.no_short_convert)),
        priority_overrides=priority_overrides,
    )

    out_combined = Path(args.output_combined).expanduser().resolve() if str(args.output_combined).strip() else _default_output(inp, "_v6e")
    out_long = Path(args.output_long).expanduser().resolve() if str(args.output_long).strip() else _default_output(inp, "_v6e_long")
    out_short = Path(args.output_short).expanduser().resolve() if str(args.output_short).strip() else _default_output(inp, "_v6e_short")
    out_blocked = Path(args.output_blocked).expanduser().resolve() if str(args.output_blocked).strip() else _default_output(inp, "_v6e_blocked")
    out_decisions = Path(args.output_decisions).expanduser().resolve() if str(args.output_decisions).strip() else _default_output(inp, "_v6e_decisions")
    out_summary = Path(args.output_summary).expanduser().resolve() if str(args.output_summary).strip() else (inp.parent / f"{inp.stem}_v6e_summary.json")

    out_combined.parent.mkdir(parents=True, exist_ok=True)
    if not bool(args.no_aux_outputs):
        for p in [out_long, out_short, out_blocked, out_decisions, out_summary]:
            p.parent.mkdir(parents=True, exist_ok=True)

    combined.to_csv(out_combined, index=False)
    if not bool(args.no_aux_outputs):
        allowed_long.to_csv(out_long, index=False)
        allowed_short.to_csv(out_short, index=False)
        blocked.to_csv(out_blocked, index=False)
        decisions.to_csv(out_decisions, index=False)

    summary = {
        "input_rows": int(len(df)),
        "combined_rows": int(len(combined)),
        "allowed_long_rows": int(len(allowed_long)),
        "allowed_short_rows": int(len(allowed_short)),
        "blocked_rows": int(len(blocked)),
        "blocked_long_rows": int((blocked.get("v6_direction", pd.Series(dtype=str)).astype(str).str.upper() == "LONG").sum()) if not blocked.empty else 0,
        "blocked_short_rows": int((blocked.get("v6_direction", pd.Series(dtype=str)).astype(str).str.upper() == "SHORT").sum()) if not blocked.empty else 0,
        "short_converted_rows": int((allowed_long.get("v6_system_id", pd.Series(dtype=str)) == SYSTEM2_CONVERTED_ID).sum()) if not allowed_long.empty else 0,
        "priority_overrides_loaded": int(len(priority_overrides)),
        "priority_override_json": str(priority_override_path) if priority_override_path is not None else "",
        "systems_breakdown": (
            combined.get("v6_system_id", pd.Series(dtype=str)).astype(str).value_counts().to_dict() if not combined.empty else {}
        ),
        "paths": {
            "combined": str(out_combined),
            "long": str(out_long),
            "short": str(out_short),
            "blocked": str(out_blocked),
            "decisions": str(out_decisions),
        },
    }
    if not bool(args.no_aux_outputs):
        out_summary.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print(f"[v6e-gate] input={len(df)} combined={len(combined)} long={len(allowed_long)} short={len(allowed_short)} blocked={len(blocked)}")
    print(f"[v6e-gate] outputs: {out_combined}")
    if bool(args.no_aux_outputs):
        print("[v6e-gate] aux outputs disabled (--no-aux-outputs).")
    if args.verbose:
        print(f"[v6e-gate] systems: {summary['systems_breakdown']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
