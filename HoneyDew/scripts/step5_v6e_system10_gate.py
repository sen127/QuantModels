#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from dataclasses import dataclass, replace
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
    "v6_wr_live",
    "v6_avg_live_5d",
    "v6_max_win_live_5d",
    "v6_max_loss_live_5d",
    "v6_perf_health",
    "v6_live_n",
    "v6_stop_loss_pct",
    "v6_target_hold_bdays",
    "v6_gate_pass",
    "v6_gate_reason",
    "v6_direction",
    "v6_version",
    "is_short_to_long_converted",
]

READABLE_LEAD_COLS = [
    "signal_key",
    "ticker",
    "signal_date",
    "v6_direction",
    "v6_signal_side",
    "v6_system_id",
    "v6_system_name",
    "v6_system_scope",
    "v6_system_tag",
    "v6_regime8",
    "v6_priority",
    "v6_priority_source",
    "v6_wr_prior",
    "v6_wr_live",
    "v6_avg_live_5d",
    "v6_max_win_live_5d",
    "v6_max_loss_live_5d",
    "v6_perf_health",
    "v6_live_n",
    "v6_avg_5d",
    "v6_max_win_5d",
    "v6_max_loss_5d",
    "v6_gate_reason",
    "is_short_to_long_converted",
    "v6_tier_mode",
    "v6_lane_raw",
    "market_regime",
    "v6_days_to_earnings",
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
    "v6_tstat_5",
    "v6_mom_5d",
    "v6_price_vs_52w_high",
    "v6_dd_52w",
    "v6_latent_score",
]


def _format_pct_for_label(v: Any) -> str:
    x = pd.to_numeric(v, errors="coerce")
    if not np.isfinite(x):
        return "na"
    return f"{float(x) * 100.0:.1f}%"


def _apply_readable_layout(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    out = df.copy()
    if "v6_direction" in out.columns and "v6_signal_side" not in out.columns:
        out["v6_signal_side"] = out["v6_direction"]
    if "v6_system_tag" not in out.columns:
        sid = out.get("v6_system_id", pd.Series("", index=out.index)).astype(str).str.strip()
        scope = out.get("v6_system_scope", pd.Series("", index=out.index)).astype(str).str.strip()
        side = out.get("v6_direction", pd.Series("", index=out.index)).astype(str).str.strip()
        out["v6_system_tag"] = sid + "|" + scope + "|" + side
    if "v6_signal_label" not in out.columns:
        sid = out.get("v6_system_id", pd.Series("", index=out.index)).astype(str).str.strip()
        side = out.get("v6_direction", pd.Series("", index=out.index)).astype(str).str.strip()
        wr_live = pd.to_numeric(out.get("v6_wr_live", pd.Series(np.nan, index=out.index)), errors="coerce")
        wr_prior = pd.to_numeric(out.get("v6_wr_prior", pd.Series(np.nan, index=out.index)), errors="coerce")
        wr = wr_live.where(wr_live.notna(), wr_prior).map(_format_pct_for_label)
        mxw_live = pd.to_numeric(out.get("v6_max_win_live_5d", pd.Series(np.nan, index=out.index)), errors="coerce")
        mxw_prior = pd.to_numeric(out.get("v6_max_win_5d", pd.Series(np.nan, index=out.index)), errors="coerce")
        mxw = mxw_live.where(mxw_live.notna(), mxw_prior).map(_format_pct_for_label)
        mxl_live = pd.to_numeric(out.get("v6_max_loss_live_5d", pd.Series(np.nan, index=out.index)), errors="coerce")
        mxl_prior = pd.to_numeric(out.get("v6_max_loss_5d", pd.Series(np.nan, index=out.index)), errors="coerce")
        mxl = mxl_live.where(mxl_live.notna(), mxl_prior).map(_format_pct_for_label)
        out["v6_signal_label"] = sid + " | " + side + " | WR " + wr + " | MaxW " + mxw + " | MaxL " + mxl
    lead = [c for c in READABLE_LEAD_COLS if c in out.columns]
    # Keep all original columns, only move key decision fields to the front.
    tail = [c for c in out.columns if c not in lead]
    return out[lead + tail]


@dataclass(frozen=True)
class SystemRule:
    system_id: str
    system_name: str
    scope: str
    tier_mode: str
    lane: str
    conds: Tuple[Tuple[str, str, float], ...]
    stop_loss_pct: float
    wr_prior: float
    avg_5d: float
    max_win_5d: float
    max_loss_5d: float
    priority: int
    version: str
    prefilter_v62: bool = False


@dataclass(frozen=True)
class ShortSystemRule:
    system_id: str
    system_name: str
    version: str
    scope: str
    tier_mode: str
    lane: str
    conds: Tuple[Tuple[str, str, float], ...]
    stop_loss_pct: float
    wr_prior: float
    avg_5d: float
    max_win_5d: float
    max_loss_5d: float
    priority: int


V61_LONG_RULES: Tuple[SystemRule, ...] = (
    SystemRule("S1", "NEUT|B_LAT ATR Coil", "NEUTRAL", "ANY", "B_LATENT", (("v6_atr14", "<", 0.30), ("v6_rsi_accel", "<", -3.0), ("v6_rsi14", "<", 50.0)), 0.05, 1.000, 0.06402849, 0.18360656, 0.00641029, 0, "v6.1"),
    SystemRule("S2", "NEUT|B_LAT Macro+ATS", "NEUTRAL", "ANY", "B_LATENT", (("v6_sma200_slope_20d", ">", 0.004), ("v6_sma20_dist", "<", 0.03), ("v6_ats_z", "<", -0.5)), 0.08, 0.944, 0.07187527, 0.16720257, -0.06914894, 0, "v6.1"),
    SystemRule("S3", "NEUT|B_LAT Coil+Trend", "NEUTRAL", "ANY", "B_LATENT", (("v6_atr14", "<", 0.30), ("v6_sma200_slope_20d", ">", 0.003), ("v6_rsi14", "<", 50.0)), 0.05, 0.923, 0.13722408, 0.39104473, -0.01362398, 0, "v6.1"),
    SystemRule("S4", "NEUT|A_EXP RSI+ATS", "NEUTRAL", "ANY", "A_EXPANDED", (("v6_rsi14", "<", 60.0), ("v6_ats_z", "<", 0.5), ("ret_20d", "<", 0.18)), 0.07, 0.917, 0.03803931, 0.16875000, -0.05590062, 0, "v6.1"),
    SystemRule("S5", "BULL|A_EXP VWAP+ATR", "BULL_LEGACY", "ANY", "A_EXPANDED", (("v6_atr14", "<", 0.80), ("vwap_dist_pct", "<", 0.03), ("v6_rsi_accel", "<", 1.5)), 0.04, 1.000, 0.03684927, 0.09983897, 0.01172227, 0, "v6.1"),
    SystemRule("S6", "BULL|A_EXP VWAP+ATS", "BULL_LEGACY", "ANY", "A_EXPANDED", (("v6_atr14", "<", 0.80), ("vwap_dist_pct", "<", 0.03), ("v6_ats_z", "<", 1.0)), 0.04, 0.909, 0.01294844, 0.03515625, -0.01449275, 0, "v6.1"),
    SystemRule("S7", "BULL|B_LAT Macro+Flat", "BULL_LEGACY", "ANY", "B_LATENT", (("v6_sma200_slope_20d", ">", 0.003), ("v6_sma20_dist", "<", 0.02), ("ret_20d", "<", 0.05)), 0.08, 0.889, 0.06065671, 0.19342136, -0.06679547, 0, "v6.1"),
    SystemRule("S8", "BULL|B_LAT Macro+ATS", "BULL_LEGACY", "ANY", "B_LATENT", (("v6_sma200_slope_20d", ">", 0.003), ("v6_sma20_dist", "<", 0.02), ("v6_ats_z", "<", -0.5)), 0.08, 0.880, 0.06854940, 0.44040084, -0.05233775, 0, "v6.1"),
    SystemRule("S9", "BULL|B_LAT Macro+Accel", "BULL_LEGACY", "ANY", "B_LATENT", (("v6_sma200_slope_20d", ">", 0.004), ("v6_sma20_dist", "<", 0.05), ("v6_rsi_accel", "<", -3.0)), 0.08, 0.913, 0.04769187, 0.18376186, -0.10880829, 0, "v6.1"),
    SystemRule("S10A", "BULL+PB|B_LAT Coil", "BULL_PB", "ANY", "B_LATENT", (("v6_sma20_dist", "<", 0.015), ("v6_sma200_slope_20d", ">", 0.003), ("v6_atr14", "<", 0.30)), 0.05, 1.000, 0.10120606, 0.27407407, 0.04651166, 0, "v6.1"),
    SystemRule("S10B", "BULL+PB|B_LAT Accel", "BULL_PB", "ANY", "B_LATENT", (("v6_sma20_dist", "<", 0.02), ("v6_sma200_slope_20d", ">", 0.004), ("v6_rsi_accel", "<", -1.5)), 0.05, 1.000, 0.07841511, 0.25646259, 0.02117839, 0, "v6.1"),
    SystemRule("S10C", "PB|B_LAT ATS Rising", "PB_ONLY", "ANY", "B_LATENT", (("v6_sma20_dist", "<", 0.015), ("v6_ats_z", "<", 0.5), ("v6_ats_z_slope_4w", ">", 0.5)), 0.06, 0.947, 0.05888344, 0.13326512, -0.03695537, 0, "v6.1"),
    SystemRule("S10D", "PB|B_LAT Coil Special", "PB_ONLY", "ANY", "B_LATENT", (("v6_sma20_dist", "<", 0.02), ("v6_sma200_slope_20d", ">", 0.003), ("ret_20d", "<", 0.05)), 0.06, 0.957, 0.07887908, 0.21056106, -0.01622791, 0, "v6.1"),
    SystemRule("S10E", "PB|B_LAT Macro+ATR", "PB_ONLY", "ANY", "B_LATENT", (("v6_sma20_dist", "<", 0.015), ("v6_sma200_slope_20d", ">", 0.002), ("v6_atr14", "<", 0.80)), 0.05, 1.000, 0.12227430, 0.21969697, 0.02188184, 0, "v6.1"),
    SystemRule("S10F", "B_LAT T-Stat Oversold", "ANY_NON_BEAR", "ANY", "B_LATENT", (("v6_tstat", "<", -1.5), ("v6_rsi_slope", "<", -1.0), ("v6_sma200_slope_20d", ">", 0.002)), 0.07, 0.941, 0.05526557, 0.19114133, -0.06355300, 0, "v6.1"),
    SystemRule("S10G", "B_LAT 5d Mom Reversal", "ANY_NON_BEAR", "ANY", "B_LATENT", (("v6_mom_5d", "<", -0.03), ("v6_sma20_dist", "<", 0.03), ("v6_sma200_slope_20d", ">", 0.004)), 0.08, 0.933, 0.04359973, 0.11967546, -0.12114285, 0, "v6.1"),
    SystemRule("S10H", "B_LAT Deep RSI Coil", "ANY_NON_BEAR", "ANY", "B_LATENT", (("v6_rsi_accel", "<", -3.0), ("v6_rsi14", "<", 48.0), ("v6_atr14", "<", 0.30)), 0.05, 0.929, 0.06214923, 0.18849840, -0.01310044, 0, "v6.1"),
    SystemRule("S10I", "B_LAT ATS Surge+Slope", "ANY_NON_BEAR", "ANY", "B_LATENT", (("v6_rsi_slope", "<", -0.5), ("v6_sma200_slope_20d", ">", 0.004), ("v6_ats_z_slope_4w", ">", 1.0)), 0.07, 0.944, 0.06723173, 0.15949749, -0.11228814, 0, "v6.1"),
)

V62_LONG_RULES: Tuple[SystemRule, ...] = (
    SystemRule("N1", "V62 NEUT T2 B_LAT ATR Coil", "NEUTRAL", "T2", "B_LATENT", (("v6_rsi14", "<", 50.0), ("v6_rsi_accel", "<", -2.0), ("v6_atr14", "<", 0.30)), 0.05, 0.9375, 0.07456680, 0.19004525, 0.00011050, 0, "v6.2", True),
    SystemRule("N2", "V62 NEUT T2 B_LAT Macro+VWAP", "NEUTRAL", "T2", "B_LATENT", (("v6_rsi14", "<", 50.0), ("v6_sma200_slope_20d", ">", 0.005), ("vwap_dist_pct", "<", 0.01)), 0.05, 1.0000, 0.08242242, 0.16720257, 0.00406872, 0, "v6.2", True),
    SystemRule("N3", "V62 NEUT T2 B_LAT Quiet Drift", "NEUTRAL", "T2", "B_LATENT", (("v6_rsi14", "<", 42.0), ("v6_vwap_dist_atr", "<", 0.50), ("v6_ats_quiet_streak_weeks", ">", 7.0)), 0.05, 0.9091, 0.18506544, 0.40543365, -0.00317125, 0, "v6.2", True),
    SystemRule("N4", "V62 NEUT T2 B_LAT Deep MeanRevert", "NEUTRAL", "T2", "B_LATENT", (("v6_rsi_accel", "<", -2.0), ("v6_ats_z", "<", -1.0), ("v6_price_vs_52w_high", "<", 0.80)), 0.05, 1.0000, 0.09581769, 0.20819595, 0.00366748, 0, "v6.2", True),
    SystemRule("B1", "V62 BULL T2 B_LAT Oversold ATS", "BULL_STRICT", "T2", "B_LATENT", (("v6_rsi14", "<", 50.0), ("v6_rsi_accel", "<", -3.0), ("v6_ats_z", "<", -0.5)), 0.05, 1.0000, 0.09492690, 0.21013133, 0.00217503, 0, "v6.2", True),
    SystemRule("B2", "V62 BULL T2 B_LAT Trend Pullback", "BULL_STRICT", "T2", "B_LATENT", (("v6_rsi14", "<", 52.0), ("v6_sma20_dist", "<", 0.02), ("v6_sma200_slope_20d", ">", 0.003)), 0.05, 0.6667, 0.04413775, 0.19062500, -0.12944231, 0, "v6.2", True),
    SystemRule("B3", "V62 BULL T2 B_LAT Tstat Oversold", "BULL_STRICT", "T2", "B_LATENT", (("v6_rsi14", "<", 58.0), ("v6_sma200_slope_20d", ">", 0.004), ("v6_tstat_5", "<", -1.0)), 0.05, 1.0000, 0.09313494, 0.21649485, 0.02705100, 0, "v6.2", True),
    SystemRule("P1", "V62 PEAK T2 B_LAT Coil", "PB_ONLY", "T2", "B_LATENT", (("v6_rsi14", "<", 52.0), ("v6_sma20_dist", "<", 0.015), ("v6_sma200_slope_20d", ">", 0.003)), 0.05, 0.9167, 0.09173548, 0.25646259, 0.00013537, 0, "v6.2", True),
    SystemRule("P2", "V62 PEAK T2 B_LAT Tight Coil", "PB_ONLY", "T2", "B_LATENT", (("v6_rsi14", "<", 50.0), ("v6_sma20_dist", "<", 0.01), ("v6_price_vs_52w_high", "<", 0.85)), 0.05, 0.6667, 0.01341160, 0.02948718, 0.00000000, 0, "v6.2", True),
    SystemRule("QS1", "V62 NEUT T2 B_LAT Quiet Special", "NEUTRAL", "T2", "B_LATENT", (("v6_rsi14", "<", 45.0), ("v6_atr14", "<", 0.20), ("v6_ats_quiet_streak_weeks", ">", 4.0)), 0.05, 0.8571, 0.06247267, 0.17142857, 0.00000000, 0, "v6.2", True),
    SystemRule("M1", "V62 BULL T1 MID Momentum", "BULL_STRICT", "T1", "MID", (("v6_rsi_accel", "<", -1.5), ("ret_20d", "<", 0.10), ("v6_ats_z_slope_4w", ">", 0.0)), 0.05, 1.0000, 0.02989188, 0.04330494, 0.01698671, 0, "v6.2", True),
    SystemRule("T1B1", "V62 BULL T1 B_LAT Deep Coil", "BULL_STRICT", "T1", "B_LATENT", (("v6_rsi_accel", "<", -3.0), ("v6_rsi_slope", "<", -1.0), ("v6_ats_quiet_streak_weeks", ">", 4.0)), 0.05, 0.9000, 0.03565795, 0.09489294, -0.00429069, 0, "v6.2", True),
    SystemRule("T1B2", "V62 BULL T1 B_LAT Compression+Tstat", "BULL_STRICT", "T1", "B_LATENT", (("v6_rsi_accel", "<", -1.5), ("v6_compression_score", "<", 3.0), ("v6_tstat_5", "<", -0.5)), 0.05, 0.9091, 0.02459704, 0.07073494, -0.00053167, 0, "v6.2", True),
    SystemRule("A1", "V62 NEUT T1 A_EXP RSI Transition", "NEUTRAL", "T1", "A_EXPANDED", (("v6_rsi_accel", "<", -1.5), ("v6_rsi_slope", "<", 0.0), ("v6_ats_z_slope_4w", ">", 0.0)), 0.05, 0.8750, 0.04213576, 0.07672945, -0.00092035, 0, "v6.2", True),
    SystemRule("A2", "V62 NEUT T2 A_EXP ATS Lift", "NEUTRAL", "T2", "A_EXPANDED", (("v6_sma20_dist", "<", 0.05), ("v6_ats_z", "<", 0.5), ("v6_ats_z_slope_4w", ">", 1.0)), 0.05, 0.9000, 0.04072963, 0.10598255, -0.00252313, 0, "v6.2", True),
)

V63_LONG_RULES: Tuple[SystemRule, ...] = (
    SystemRule("BL1", "V63 BEAR T2 B_LAT RSI Slide + Not Extended", "BEAR", "T2", "B_LATENT", (("v6_rsi_slope", "<", -1.0), ("ret_60d", ">", 0.0), ("v6_dd_52w", ">", -0.30)), 0.05, 1.0000, 0.1330, 0.5000, 0.0000, 0, "v6.3"),
    SystemRule("BL2", "V63 BEAR T2 A_EXP Golden Cross + Quiet ATS", "BEAR", "T2", "A_EXPANDED", (("v6_sma50_vs_200", ">", 0.0), ("v6_ats_z", "<", 0.5), ("ret_60d", ">", -0.10)), 0.05, 1.0000, 0.0620, 0.1800, 0.0000, 0, "v6.3"),
    SystemRule("BL3", "V63 BEAR BL Steep RSI Decline + Shallow DD", "BEAR", "ANY", "B_LATENT", (("v6_rsi_slope", "<", -1.5), ("ret_60d", ">", 0.0), ("v6_dd_52w", ">", -0.20)), 0.05, 1.0000, 0.0820, 0.2200, 0.0000, 0, "v6.3"),
)


def _rank_long_rules_by_quality(rules: Sequence[SystemRule]) -> Tuple[SystemRule, ...]:
    # Global ranking policy requested by research:
    # 1) higher win-rate prior, 2) higher max winner, 3) less-severe max loss.
    ranked = sorted(
        list(rules),
        key=lambda r: (
            -float(r.wr_prior),
            -float(r.max_win_5d),
            -float(r.max_loss_5d),
            str(r.system_id),
        ),
    )
    return tuple(replace(r, priority=(idx + 1) * 10) for idx, r in enumerate(ranked))


SYSTEM_RULES: Tuple[SystemRule, ...] = _rank_long_rules_by_quality(
    tuple(list(V61_LONG_RULES) + list(V62_LONG_RULES) + list(V63_LONG_RULES))
)

SYSTEM_BY_ID = {r.system_id: r for r in SYSTEM_RULES}
SYSTEM_ORDER = [r.system_id for r in SYSTEM_RULES]

# v6.1 short suite (kept as fallback; not active by default).
V61_SHORT_RULES: Tuple[ShortSystemRule, ...] = (
    ShortSystemRule("SHS5", "V61 BULL|MID Compression+ATS+Bounce", "6.1", "BULL", "ANY", "MID", (("v6_compression_score", "<", 8.0), ("v6_ats_pct_off_peak_12w", ">", 0.6), ("v6_mom_5d", ">", 0.02)), 0.06, 1.000, 0.0702, 0.2406, 0.0029, 210),
    ShortSystemRule("SHS1", "V61 BULL|B_LAT ATS Distribution+Trend", "6.1", "BULL", "ANY", "B_LATENT", (("v6_ats_pct_off_peak_12w", ">", 0.8), ("v6_ats_z", ">", 1.0), ("ret_20d", "<", -0.15)), 0.08, 0.955, 0.1264, 0.4952, -0.0297, 220),
    ShortSystemRule("SHS6", "V61 BULL|MID Compression+ATS+Tstat", "6.1", "BULL", "ANY", "MID", (("v6_compression_score", "<", 10.0), ("v6_ats_pct_off_peak_12w", ">", 0.5), ("v6_tstat", ">", 0.5)), 0.07, 0.917, 0.0573, 0.2406, -0.0543, 230),
    ShortSystemRule("SHS8", "V61 BULL|MID ATS+Downtrend+Drop", "6.1", "BULL", "ANY", "MID", (("v6_ats_pct_off_peak_12w", ">", 0.8), ("v6_ats_z", ">", 1.0), ("ret_20d", "<", -0.15)), 0.08, 0.875, 0.0551, 0.1476, -0.0891, 240),
    ShortSystemRule("SHS7", "V61 BULL|MID ATS+FlatMacro+Active", "6.1", "BULL", "ANY", "MID", (("v6_ats_pct_off_peak_12w", ">", 0.8), ("v6_ats_z", ">", 1.0), ("v6_sma200_slope_20d", "<", 0.0)), 0.07, 0.864, 0.0613, 0.2425, -0.0412, 250),
    ShortSystemRule("SHS2", "V61 BULL|B_LAT MacroBear+SMA Stack", "6.1", "BULL", "ANY", "B_LATENT", (("v6_ats_pct_off_peak_12w", ">", 0.8), ("v6_sma200_slope_20d", "<", -0.002), ("v6_sma50_dist", "<", -0.12)), 0.08, 0.857, 0.0480, 0.2535, -0.0920, 260),
    ShortSystemRule("SHS3", "V61 BULL|B_LAT HighATS+DeathCross+Deep", "6.1", "BULL", "ANY", "B_LATENT", (("v6_ats_z", ">", 2.0), ("v6_sma50_vs_200", "<", -0.1), ("v6_sma20_dist", "<", -0.08)), 0.09, 0.833, 0.0800, 0.4952, -0.0740, 270),
    ShortSystemRule("SHS4", "V61 BULL|B_LAT ATS+Bounce HiFreq", "6.1", "BULL", "ANY", "B_LATENT", (("v6_ats_pct_off_peak_12w", ">", 0.7), ("v6_ats_z", ">", 1.0), ("ret_20d", "<", -0.15)), 0.08, 0.833, 0.0931, 0.4952, -0.1031, 280),
)

# v6.2 short suite from HoneyDew_v6e_ShortElite_v2_15Systems.
# Note: sector/quality/phase exclusions are intentionally enforced in Step7 policy gates.
V62_SHORT_RULES: Tuple[ShortSystemRule, ...] = (
    ShortSystemRule("SS2_S3", "V62 SHORT S3 T1 B_LAT ATR+Drop+HighATS", "6.2", "BULL", "T1", "B_LATENT", (("v6_atr14", "<", 2.0), ("ret_20d", "<", -0.15), ("v6_ats_z", ">", 4.0)), 0.08, 1.000, 0.2010, 0.5000, 0.0100, 210),
    ShortSystemRule("SS2_S5", "V62 SHORT S5 T1 B_LAT TightTrend", "6.2", "BULL", "T1", "B_LATENT", (("v6_atr14", "<", 1.5), ("v6_sma20_dist", "<", -0.10), ("v6_sma50_vs_200", "<", -0.15)), 0.08, 1.000, 0.1760, 0.5000, 0.0500, 220),
    ShortSystemRule("SS2_S2", "V62 SHORT S2 T1 B_LAT Drop+ATS+OffPeak", "6.2", "BULL", "T1", "B_LATENT", (("ret_20d", "<", -0.15), ("v6_ats_z", ">", 1.0), ("v6_ats_pct_off_peak_12w", ">", 0.80)), 0.08, 1.000, 0.1490, 0.5000, 0.0400, 230),
    ShortSystemRule("SS2_S1", "V62 SHORT S1 T1 B_LAT ATR+SMA Stack", "6.2", "BULL", "T1", "B_LATENT", (("v6_atr14", "<", 2.0), ("v6_sma20_dist", "<", -0.10), ("v6_sma50_vs_200", "<", -0.10)), 0.08, 1.000, 0.1320, 0.5000, 0.0100, 240),
    ShortSystemRule("SS2_S4", "V62 SHORT S4 T1 B_LAT Deep+VWAP+ATS", "6.2", "BULL", "T1", "B_LATENT", (("v6_sma20_dist", "<", -0.05), ("v6_vwap_dist_atr", "<", 1.0), ("v6_ats_z", ">", 5.0)), 0.08, 1.000, 0.1290, 0.4900, 0.0200, 250),
    ShortSystemRule("SS2_S6", "V62 SHORT S6 T2 B_LAT LowRSI+Stack", "6.2", "BULL", "T2", "B_LATENT", (("v6_rsi14", "<", 35.0), ("v6_sma20_dist", ">", -0.08), ("v6_sma50_vs_200", "<", -0.20)), 0.08, 0.917, 0.1020, 0.2300, 0.0000, 260),
    ShortSystemRule("SS2_M3", "V62 SHORT M3 T1 MID Deep+ATSslope+52w", "6.2", "BULL", "T1", "MID", (("v6_sma20_dist", "<", -0.08), ("v6_ats_z_slope_4w", ">", 0.0), ("v6_price_vs_52w_high", "<", 0.40)), 0.08, 0.889, 0.1360, 0.2500, 0.0000, 270),
    ShortSystemRule("SS2_M1", "V62 SHORT M1 T1 MID 60dDrop+ATSslope+Tstat", "6.2", "BULL", "T1", "MID", (("ret_60d", "<", -0.20), ("v6_ats_z_slope_4w", "<", 0.0), ("v6_tstat_5", ">", 0.5)), 0.08, 0.900, 0.0620, 0.1300, 0.0000, 280),
    ShortSystemRule("SS2_S7", "V62 SHORT S7 T2 B_LAT RSIAccel+Stack+ATR", "6.2", "BULL", "T2", "B_LATENT", (("v6_rsi_accel", ">", 0.0), ("v6_sma50_vs_200", "<", -0.30), ("v6_atr14", "<", 1.0)), 0.08, 0.900, 0.0720, 0.1500, 0.0000, 290),
    ShortSystemRule("SS2_M4", "V62 SHORT M4 T2 MID RSI+Deep+OffPeak", "6.2", "BULL", "T2", "MID", (("v6_rsi14", "<", 30.0), ("v6_sma20_dist", "<", -0.12), ("v6_ats_pct_off_peak_12w", ">", 0.70)), 0.08, 0.900, 0.0670, 0.1500, 0.0000, 300),
    ShortSystemRule("SS2_S8", "V62 SHORT S8 T2 B_LAT RSIAccel+Slope+Stack", "6.2", "BULL", "T2", "B_LATENT", (("v6_rsi_accel", ">", 1.0), ("v6_rsi_slope", ">", 0.0), ("v6_sma50_vs_200", "<", -0.30)), 0.08, 0.889, 0.0730, 0.1500, 0.0000, 310),
    ShortSystemRule("SS2_M2", "V62 SHORT M2 T1 MID Shallow+ATSslope+Tstat", "6.2", "BULL", "T1", "MID", (("v6_sma20_dist", ">", -0.08), ("v6_ats_z_slope_4w", "<", 0.0), ("v6_tstat_5", ">", 0.5)), 0.08, 0.889, 0.0580, 0.1300, 0.0000, 320),
    ShortSystemRule("SS2_M5", "V62 SHORT M5 T2 MID RSI+Slope200+OffPeak", "6.2", "BULL", "T2", "MID", (("v6_rsi14", "<", 30.0), ("v6_sma200_slope_20d", ">", 0.001), ("v6_ats_pct_off_peak_12w", ">", 0.60)), 0.08, 0.889, 0.0670, 0.1600, 0.0000, 330),
    ShortSystemRule("SS2_S9", "V62 SHORT S9 T2 B_LAT HighRSI+Deep50+ATSpos", "6.2", "BULL", "T2", "B_LATENT", (("v6_rsi14", ">", 40.0), ("v6_sma50_dist", "<", -0.10), ("v6_ats_pos_streak", ">", 3.0)), 0.08, 0.889, 0.0400, 0.1000, 0.0000, 340),
    ShortSystemRule("SS2_M6", "V62 SHORT M6 T2 MID RSI+Slope200+ATSratio", "6.2", "BULL", "T2", "MID", (("v6_rsi14", "<", 32.0), ("v6_sma200_slope_20d", ">", 0.002), ("v6_ats_ratio_to_8w", "<", 0.60)), 0.08, 0.875, 0.0830, 0.1600, 0.0000, 350),
)

V63_NEUTRAL_SHORT_ADDS: Tuple[ShortSystemRule, ...] = (
    ShortSystemRule("SN4", "V63 SHORT SN4 NEUTRAL T2 B_LAT RSI Fall+OffPeak+WeakLat", "6.3", "NEUTRAL", "T2", "B_LATENT", (("v6_rsi_slope", "<", 0.0), ("v6_ats_pct_off_peak_12w", ">", 0.50), ("v6_latent_score", "<", 10.0)), 0.08, 0.857, 0.0433, 0.1252, -0.0336, 360),
    ShortSystemRule("SN1", "V63 SHORT SN1 NEUTRAL T1 B_LAT RSI Bounce+VWAP+WeakLat (VIX_DN)", "6.3", "NEUTRAL", "T1", "B_LATENT", (("v6_rsi_accel", ">", 3.0), ("v6_vwap_dist_atr", "<", 1.0), ("v6_latent_score", "<", 15.0)), 0.08, 0.627, 0.0142, 0.1096, -0.1025, 370),
)


def _short_suite_rules(short_suite: str) -> Tuple[ShortSystemRule, ...]:
    s = str(short_suite or "").strip().lower()
    if s == "v6.1":
        return V61_SHORT_RULES
    if s in {"v6.3", "v6.3hybrid", "v6.2_plus_v63"}:
        return tuple(list(V62_SHORT_RULES) + list(V63_NEUTRAL_SHORT_ADDS))
    return V62_SHORT_RULES


SHORT_SYSTEM_RULES: Tuple[ShortSystemRule, ...] = _short_suite_rules("v6.2")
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


def _norm_version(v: Any) -> str:
    s = str(v or "").strip().lower()
    if s.startswith("v"):
        s = s[1:]
    return s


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
    df["entry_regime"] = _get_first_present(
        df,
        ["entry_regime", "step05__entry_regime", "step05__market_regime", "step04__regime", "market_regime"],
    ).astype(str).str.upper().str.strip()
    # Prefer step05/step04 macro regime fields over generic market_regime aliases.
    df["market_regime"] = _get_first_present(
        df,
        ["step05__market_regime", "step04__regime", "market_regime", "entry_regime", "step05__entry_regime"],
    ).astype(str).str.upper().str.strip()
    df["is_peak_bull"] = pd.to_numeric(
        _get_first_present(df, ["step05__is_peak_bull", "is_peak_bull", "step04__is_peak_bull"], default=0),
        errors="coerce",
    ).fillna(0).astype(int)
    df["anomaly_week_end_date"] = _get_first_present(df, ["anomaly_week_end_date", "step05__anomaly_week_end_date"]).map(_to_ts)
    df["ret_20d"] = pd.to_numeric(_get_first_present(df, ["ret_20d", "step05__ret_20d"], default=np.nan), errors="coerce")
    df["ret_60d"] = pd.to_numeric(_get_first_present(df, ["ret_60d", "step05__ret_60d"], default=np.nan), errors="coerce")
    df["vwap_dist_pct"] = pd.to_numeric(_get_first_present(df, ["vwap_dist_pct", "step05__vwap_dist_pct"], default=np.nan), errors="coerce")
    df["v6_vwap_dist_atr"] = pd.to_numeric(_get_first_present(df, ["v6_vwap_dist_atr", "vwap_dist_atr", "step05__vwap_dist_atr"], default=np.nan), errors="coerce")
    df["v6_tier_mode"] = _get_first_present(df, ["v6_tier_mode", "tier_mode", "step05__tier_mode"], default="").astype(str).str.upper().str.strip()
    df["v6_sector"] = pd.to_numeric(_get_first_present(df, ["v6_sector", "sector", "step05__sector"], default=np.nan), errors="coerce")
    df["v6_quality_score"] = pd.to_numeric(_get_first_present(df, ["v6_quality_score", "quality_score", "step05__quality_score"], default=np.nan), errors="coerce")
    df["v6_ats_phase_label"] = _get_first_present(df, ["v6_ats_phase_label", "ats_phase_label"], default="").astype(str).str.upper().str.strip()
    df["target_hold_bdays"] = pd.to_numeric(_get_first_present(df, ["target_hold_bdays", "step05__target_hold_bdays"], default=np.nan), errors="coerce")
    df["v6_days_to_earnings"] = pd.to_numeric(
        _get_first_present(df, ["v6_days_to_earnings", "days_to_earnings", "step05__days_to_earnings"], default=np.nan),
        errors="coerce",
    )
    df["v6_vix_close"] = pd.to_numeric(
        _get_first_present(df, ["v6_vix_close", "step04__vix_close", "vix_close"], default=np.nan),
        errors="coerce",
    )
    df["v6_vix_sma"] = pd.to_numeric(
        _get_first_present(df, ["v6_vix_sma", "step04__vix_sma", "vix_sma"], default=np.nan),
        errors="coerce",
    )
    vix_state = np.where(
        np.isfinite(df["v6_vix_close"]) & np.isfinite(df["v6_vix_sma"]),
        np.where(df["v6_vix_close"] >= df["v6_vix_sma"], "VIX_UP", "VIX_DN"),
        "VIX_NA",
    )
    regime_base = df["market_regime"].astype(str).str.upper().str.strip()
    regime_base = np.where((regime_base == "BULL") & (df["is_peak_bull"] == 1), "PEAK_BULL", regime_base)
    regime_base = np.where(pd.Series(regime_base, index=df.index).str.len() > 0, regime_base, "UNKNOWN")
    df["v6_vix_state"] = pd.Series(vix_state, index=df.index, dtype="object")
    df["v6_regime8"] = pd.Series(regime_base, index=df.index, dtype="object") + "_" + df["v6_vix_state"]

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
    px52_seed = pd.to_numeric(
        _get_first_present(df, ["v6_price_vs_52w_high", "price_vs_52w_high"], default=np.nan),
        errors="coerce",
    )
    dd52 = pd.to_numeric(
        _get_first_present(df, ["dd_52w", "step05__dd_52w"], default=np.nan),
        errors="coerce",
    )
    df["v6_dd_52w"] = dd52
    px52_from_dd = np.where(np.isfinite(dd52), 1.0 - dd52, np.nan)
    df["v6_price_vs_52w_high"] = np.where(np.isfinite(px52_seed), px52_seed, px52_from_dd)
    df["v6_ats_quiet_streak_weeks"] = pd.to_numeric(
        _get_first_present(df, ["v6_ats_quiet_streak_weeks", "ats_quiet_streak_weeks"], default=np.nan),
        errors="coerce",
    )
    df["v6_ats_pct_off_peak_12w"] = pd.to_numeric(
        _get_first_present(df, ["v6_ats_pct_off_peak_12w", "ats_pct_off_peak_12w", "step05__ats_pct_off_peak_12w"], default=np.nan),
        errors="coerce",
    )
    df["v6_ats_pos_streak"] = pd.to_numeric(
        _get_first_present(
            df,
            ["v6_ats_pos_streak", "ats_pos_streak_weeks", "step05__ats_pos_streak_weeks", "ats_pos_z_streak_weeks", "step05__ats_pos_z_streak_weeks"],
            default=np.nan,
        ),
        errors="coerce",
    )
    df["v6_ats_ratio_to_8w"] = pd.to_numeric(
        _get_first_present(
            df,
            ["v6_ats_ratio_to_8w", "ats_ratio_to_8w", "step05__ats_ratio_to_8w", "ats_shares_ratio_prev8", "step05__ats_shares_ratio_prev8"],
            default=np.nan,
        ),
        errors="coerce",
    )
    df["v6_latent_score"] = pd.to_numeric(
        _get_first_present(df, ["v6_latent_score", "latent_score", "step05__latent_score"], default=np.nan),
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
    mats5 = np.column_stack(
        [
            df["v6_t_ret"].to_numpy(dtype=float),
            df["v6_t_minus_1_ret"].to_numpy(dtype=float),
            df["v6_t_minus_2_ret"].to_numpy(dtype=float),
            df["v6_t_minus_3_ret"].to_numpy(dtype=float),
            df["v6_t_minus_4_ret"].to_numpy(dtype=float),
        ]
    )
    valid_n5 = np.sum(np.isfinite(mats5), axis=1)
    full_mask5 = valid_n5 == 5
    tstat5_seed = np.full(len(df), np.nan, dtype=float)
    if np.any(full_mask5):
        mats5_full = mats5[full_mask5]
        mean5 = np.mean(mats5_full, axis=1)
        std5 = np.std(mats5_full, axis=1, ddof=0)
        denom5 = std5 / math.sqrt(5.0)
        tvals5 = np.full(mean5.shape[0], np.nan, dtype=float)
        np.divide(mean5, denom5, out=tvals5, where=np.isfinite(denom5) & (denom5 > 0))
        tstat5_seed[full_mask5] = tvals5
    df["v6_tstat"] = pd.to_numeric(
        _get_first_present(df, ["v6_tstat", "tstat", "calc_tstat", "step05__tstat"], default=np.nan),
        errors="coerce",
    )
    df["v6_tstat_5"] = pd.to_numeric(
        _get_first_present(df, ["v6_tstat_5", "v6l2_tstat_5bar"], default=np.nan),
        errors="coerce",
    )
    df["v6_mom_5d"] = pd.to_numeric(
        _get_first_present(df, ["v6_mom_5d", "mom_5d", "calc_mom_5d", "step05__mom_5d"], default=np.nan),
        errors="coerce",
    )
    df["v6_tstat"] = df["v6_tstat"].where(df["v6_tstat"].notna(), tstat_seed)
    df["v6_tstat_5"] = df["v6_tstat_5"].where(df["v6_tstat_5"].notna(), tstat5_seed)
    df["v6_mom_5d"] = df["v6_mom_5d"].where(df["v6_mom_5d"].notna(), mom_seed)

    if "signal_key" not in df.columns:
        df["signal_key"] = df.index.astype(str)
    df["signal_key"] = df["signal_key"].astype(str)

    # Drop malformed rows early; they cannot be traded and can poison downstream sorting/sizing.
    bad_ticker = df["ticker"].astype(str).str.strip().str.upper().isin({"", "NAN", "NONE", "NULL"})
    if bad_ticker.any():
        df = df.loc[~bad_ticker].copy()

    return df


def _load_step4_regime_row(path: Optional[Path]) -> Dict[str, Any]:
    if path is None:
        return {}
    try:
        p = Path(path).expanduser().resolve()
    except Exception:
        return {}
    if (not p.exists()) or p.stat().st_size <= 0:
        return {}
    try:
        df = pd.read_csv(p)
    except Exception:
        return {}
    if df is None or df.empty:
        return {}
    row = df.iloc[0]

    regime = str(row.get("regime", "")).upper().strip()
    is_peak_raw = pd.to_numeric(row.get("is_peak_bull"), errors="coerce")
    vix_close = pd.to_numeric(row.get("vix_close"), errors="coerce")
    vix_sma = pd.to_numeric(row.get("vix_sma"), errors="coerce")

    return {
        "regime": regime if regime else "",
        "is_peak_bull": int(is_peak_raw) if np.isfinite(is_peak_raw) else None,
        "vix_close": float(vix_close) if np.isfinite(vix_close) else np.nan,
        "vix_sma": float(vix_sma) if np.isfinite(vix_sma) else np.nan,
    }


def _attach_step4_regime_fields(df: pd.DataFrame, step4_row: Dict[str, Any]) -> pd.DataFrame:
    if df.empty or (not step4_row):
        return df
    out = df.copy()

    regime = str(step4_row.get("regime", "")).upper().strip()
    if regime:
        for col in ["market_regime", "entry_regime"]:
            if col not in out.columns:
                out[col] = ""
            cur = out[col].astype(str).str.upper().str.strip()
            miss = cur.eq("") | cur.eq("NAN")
            if miss.any():
                out.loc[miss, col] = regime

    step4_is_peak = step4_row.get("is_peak_bull", None)
    if "is_peak_bull" not in out.columns:
        out["is_peak_bull"] = 0
    if step4_is_peak is not None:
        cur_pb = pd.to_numeric(out["is_peak_bull"], errors="coerce")
        miss_pb = ~np.isfinite(cur_pb)
        if miss_pb.any():
            out.loc[miss_pb, "is_peak_bull"] = int(step4_is_peak)
    out["is_peak_bull"] = pd.to_numeric(out["is_peak_bull"], errors="coerce").fillna(0).astype(int)

    for col, key in [("v6_vix_close", "vix_close"), ("v6_vix_sma", "vix_sma")]:
        if col not in out.columns:
            out[col] = np.nan
        cur = pd.to_numeric(out[col], errors="coerce")
        val = pd.to_numeric(step4_row.get(key), errors="coerce")
        if np.isfinite(val):
            miss = ~np.isfinite(cur)
            if miss.any():
                out.loc[miss, col] = float(val)
        out[col] = pd.to_numeric(out[col], errors="coerce")

    vix_state = np.where(
        np.isfinite(out["v6_vix_close"]) & np.isfinite(out["v6_vix_sma"]),
        np.where(out["v6_vix_close"] >= out["v6_vix_sma"], "VIX_UP", "VIX_DN"),
        "VIX_NA",
    )
    regime_base = out["market_regime"].astype(str).str.upper().str.strip()
    regime_base = np.where((regime_base == "BULL") & (out["is_peak_bull"] == 1), "PEAK_BULL", regime_base)
    regime_base = np.where(pd.Series(regime_base, index=out.index).str.len() > 0, regime_base, "UNKNOWN")
    out["v6_vix_state"] = pd.Series(vix_state, index=out.index, dtype="object")
    out["v6_regime8"] = pd.Series(regime_base, index=out.index, dtype="object") + "_" + out["v6_vix_state"]
    return out


def _load_step1_like(path: Optional[Path]) -> pd.DataFrame:
    empty = pd.DataFrame(columns=["ticker", "week", "z_score", "percentile", "ats_weekly_shares"])
    if path is None or (not path.exists()):
        return empty
    if path.suffix.lower() == ".parquet":
        # Read only columns needed by this gate to reduce IO.
        try:
            d = pd.read_parquet(
                path,
                columns=["issueSymbolIdentifier", "ticker", "week", "z_score", "percentile", "ats_weekly_shares"],
            ).copy()
        except Exception:
            d = pd.read_parquet(path).copy()
    else:
        # CSV inputs can vary; ask for usecols opportunistically and fallback to full read.
        try:
            d = pd.read_csv(
                path,
                usecols=["issueSymbolIdentifier", "ticker", "week", "z_score", "percentile", "ats_weekly_shares"],
            ).copy()
        except Exception:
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
    if "v6_ats_quiet_streak_weeks" not in out.columns:
        out["v6_ats_quiet_streak_weeks"] = np.nan
    if "v6_ats_pos_streak" not in out.columns:
        out["v6_ats_pos_streak"] = np.nan
    if "v6_ats_ratio_to_8w" not in out.columns:
        out["v6_ats_ratio_to_8w"] = np.nan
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
    quiet_thr = 0.583
    hist["is_quiet"] = pd.to_numeric(hist["percentile"], errors="coerce") <= float(quiet_thr)
    hist["is_pos_z"] = pd.to_numeric(hist["z_score"], errors="coerce") > 0.0

    def _run_streak(vals: pd.Series) -> pd.Series:
        arr = vals.fillna(False).to_numpy(dtype=bool)
        out_arr = np.zeros(len(arr), dtype=float)
        run = 0.0
        for i, ok in enumerate(arr):
            if bool(ok):
                run += 1.0
            else:
                run = 0.0
            out_arr[i] = run
        return pd.Series(out_arr, index=vals.index)

    hist["ats_quiet_streak_weeks"] = hist.groupby("ticker", sort=False)["is_quiet"].transform(_run_streak)
    hist["ats_pos_streak_weeks"] = hist.groupby("ticker", sort=False)["is_pos_z"].transform(_run_streak)
    prev8_mean = (
        hist.groupby("ticker", sort=False)["ats_weekly_shares"]
        .transform(lambda s: s.shift(1).rolling(8, min_periods=3).mean())
    )
    hist["ats_ratio_to_8w"] = np.where(
        np.isfinite(prev8_mean)
        & np.isfinite(hist["ats_weekly_shares"])
        & (np.abs(prev8_mean) > 1e-12),
        hist["ats_weekly_shares"] / prev8_mean,
        np.nan,
    )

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
            "ats_quiet_streak_weeks": "v6_ats_quiet_streak_weeks_tmp",
            "ats_pos_streak_weeks": "v6_ats_pos_streak_tmp",
            "ats_ratio_to_8w": "v6_ats_ratio_to_8w_tmp",
        }
    )
    right = right[
        [
            "ticker",
            "ats_ref_date",
            "v6_ats_z_tmp",
            "v6_ats_pct_off_peak_12w_tmp",
            "v6_ats_quiet_streak_weeks_tmp",
            "v6_ats_pos_streak_tmp",
            "v6_ats_ratio_to_8w_tmp",
        ]
    ]
    j = left.merge(right, on=["ticker", "ats_ref_date"], how="left")
    z_join = pd.to_numeric(j["v6_ats_z_tmp"], errors="coerce")
    off_peak_join = pd.to_numeric(j["v6_ats_pct_off_peak_12w_tmp"], errors="coerce")
    quiet_join = pd.to_numeric(j["v6_ats_quiet_streak_weeks_tmp"], errors="coerce")
    pos_join = pd.to_numeric(j["v6_ats_pos_streak_tmp"], errors="coerce")
    ratio_join = pd.to_numeric(j["v6_ats_ratio_to_8w_tmp"], errors="coerce")
    out.loc[j["_ix"].values, "v6_ats_z"] = out.loc[j["_ix"].values, "v6_ats_z"].where(
        out.loc[j["_ix"].values, "v6_ats_z"].notna(), z_join.values
    )
    out.loc[j["_ix"].values, "v6_ats_pct_off_peak_12w"] = out.loc[j["_ix"].values, "v6_ats_pct_off_peak_12w"].where(
        out.loc[j["_ix"].values, "v6_ats_pct_off_peak_12w"].notna(), off_peak_join.values
    )
    out.loc[j["_ix"].values, "v6_ats_quiet_streak_weeks"] = out.loc[j["_ix"].values, "v6_ats_quiet_streak_weeks"].where(
        out.loc[j["_ix"].values, "v6_ats_quiet_streak_weeks"].notna(), quiet_join.values
    )
    out.loc[j["_ix"].values, "v6_ats_pos_streak"] = out.loc[j["_ix"].values, "v6_ats_pos_streak"].where(
        out.loc[j["_ix"].values, "v6_ats_pos_streak"].notna(), pos_join.values
    )
    out.loc[j["_ix"].values, "v6_ats_ratio_to_8w"] = out.loc[j["_ix"].values, "v6_ats_ratio_to_8w"].where(
        out.loc[j["_ix"].values, "v6_ats_ratio_to_8w"].notna(), ratio_join.values
    )

    # Fallback for missing ATS values: latest <= anomaly week.
    missing = (
        out["v6_ats_z"].isna()
        | out["v6_ats_pct_off_peak_12w"].isna()
        | out["v6_ats_quiet_streak_weeks"].isna()
        | out["v6_ats_pos_streak"].isna()
        | out["v6_ats_ratio_to_8w"].isna()
    ) & ats_ref_date.notna()
    if missing.any():
        fallback_rows = []
        for tkr, grp in out[missing].groupby("ticker", sort=False):
            hh = hist[hist["ticker"].eq(tkr)][
                [
                    "week",
                    "z_score",
                    "ats_pct_off_peak_12w",
                    "ats_quiet_streak_weeks",
                    "ats_pos_streak_weeks",
                    "ats_ratio_to_8w",
                ]
            ].sort_values("week")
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
            quiet_map = dict(zip(fb["signal_key"].astype(str), pd.to_numeric(fb["ats_quiet_streak_weeks"], errors="coerce")))
            pos_map = dict(zip(fb["signal_key"].astype(str), pd.to_numeric(fb["ats_pos_streak_weeks"], errors="coerce")))
            ratio_map = dict(zip(fb["signal_key"].astype(str), pd.to_numeric(fb["ats_ratio_to_8w"], errors="coerce")))
            out.loc[missing, "v6_ats_z"] = out.loc[missing, "signal_key"].astype(str).map(z_map)
            out.loc[missing, "v6_ats_pct_off_peak_12w"] = out.loc[missing, "signal_key"].astype(str).map(off_peak_map)
            out.loc[missing, "v6_ats_quiet_streak_weeks"] = out.loc[missing, "signal_key"].astype(str).map(quiet_map)
            out.loc[missing, "v6_ats_pos_streak"] = out.loc[missing, "signal_key"].astype(str).map(pos_map)
            out.loc[missing, "v6_ats_ratio_to_8w"] = out.loc[missing, "signal_key"].astype(str).map(ratio_map)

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
    mats5 = np.column_stack(
        [
            d["v6_t_ret"].to_numpy(dtype=float),
            d["v6_t_minus_1_ret"].to_numpy(dtype=float),
            d["v6_t_minus_2_ret"].to_numpy(dtype=float),
            d["v6_t_minus_3_ret"].to_numpy(dtype=float),
            d["v6_t_minus_4_ret"].to_numpy(dtype=float),
        ]
    )
    valid_n5 = np.sum(np.isfinite(mats5), axis=1)
    tstat5 = np.full(row_n, np.nan, dtype=float)
    full_mask5 = valid_n5 == 5
    if np.any(full_mask5):
        mats5_full = mats5[full_mask5]
        mean5 = np.mean(mats5_full, axis=1)
        std5 = np.std(mats5_full, axis=1, ddof=0)
        denom5 = std5 / math.sqrt(5.0)
        tvals5 = np.full(mean5.shape[0], np.nan, dtype=float)
        np.divide(mean5, denom5, out=tvals5, where=np.isfinite(denom5) & (denom5 > 0))
        tstat5[full_mask5] = tvals5
    d["v6_tstat_5"] = tstat5

    high_52w = high.rolling(252, min_periods=20).max()
    d["v6_price_vs_52w_high"] = close / high_52w.replace(0.0, np.nan)
    return d


def _attach_price_features(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    for c in FEATURE_COLS:
        if c not in out.columns:
            out[c] = np.nan
    if out.empty or get_ohlcv_daily is None:
        return out

    # Fast path: only fetch OHLCV for rows that actually need fallback feature fill.
    feat_missing = out[FEATURE_COLS].isna().any(axis=1)
    if not feat_missing.any():
        return out

    sub = out.loc[feat_missing].copy()
    tickers = sorted({t for t in sub["ticker"].astype(str) if t})
    if not tickers:
        return out

    s0 = sub["signal_date"].dropna()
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


def _prefilter_gate_rows(df: pd.DataFrame) -> pd.DataFrame:
    """Keep only rows with directional base state (LONG/SHORT/BOTH)."""
    if df.empty:
        return df.copy()
    out = df.copy()
    keep_mask = out.get("final_direction", pd.Series(index=out.index, dtype=object)).apply(
        lambda x: bool(_norm_dir_set(x) & {"LONG", "SHORT"})
    )
    return out.loc[keep_mask].copy()


def _scope_ok(scope: str, regime: str, is_peak_bull: bool) -> bool:
    r = str(regime or "").upper().strip()
    pb = bool(is_peak_bull) or r == "PEAK_BULL"
    if scope == "NEUTRAL":
        return r == "NEUTRAL"
    if scope == "BULL_STRICT":
        return r == "BULL"
    if scope in {"BULL_LEGACY", "BULL_PB"}:
        return r in {"BULL", "PEAK_BULL"} or pb
    if scope == "PB_ONLY":
        return pb
    if scope == "ANY_NON_BEAR":
        return r != "BEAR"
    if scope == "BEAR":
        return r == "BEAR"
    return False


def _is_vix_dn(row: pd.Series) -> bool:
    vix_close = _safe_num(row.get("v6_vix_close", np.nan))
    vix_sma = _safe_num(row.get("v6_vix_sma", np.nan))
    if np.isfinite(vix_close) and np.isfinite(vix_sma):
        return bool(vix_close < vix_sma)
    return False


def _is_neutral_vix_dn(row: pd.Series) -> bool:
    regime = str(row.get("market_regime", row.get("entry_regime", ""))).upper().strip()
    return bool(regime == "NEUTRAL" and _is_vix_dn(row))


def _is_n2_earnings_veto(row: pd.Series, matched: Sequence[str]) -> bool:
    if "N2" not in matched:
        return False
    dte = _safe_num(row.get("v6_days_to_earnings", np.nan))
    return bool(np.isfinite(dte) and dte >= 0 and dte <= 5)


def _apply_bl_earnings_prune(row: pd.Series, matched: Sequence[str]) -> Tuple[List[str], bool]:
    dte = _safe_num(row.get("v6_days_to_earnings", np.nan))
    dte_finite = bool(np.isfinite(dte))
    earnings_optional = str(os.getenv("HD_V6_OPTIONAL_EARNINGS", "1")).strip().lower() in {"1", "true", "yes", "y", "on"}

    keep: List[str] = []
    dropped_any = False
    for sid in matched:
        ok = True
        if sid in {"BL1", "BL3"}:
            # Earnings are optional in nightly core; do not prune purely because vendor data is absent.
            ok = True if (earnings_optional and not dte_finite) else dte_finite
        elif sid == "BL2":
            # Final spec: allow [0,5] or NA; block other finite values.
            ok = (not dte_finite) or (0 <= dte <= 5)
        if ok:
            keep.append(sid)
        else:
            dropped_any = True
    return keep, dropped_any


def _apply_long_post_match_policies(row: pd.Series, matched: Sequence[str]) -> Tuple[List[str], str]:
    ids = list(matched)
    if not ids:
        return ids, ""

    if "S10G" in ids:
        keep = [sid for sid in ids if sid != "S10G"]
        if keep:
            ids = keep
        else:
            return [], "s10g_pure_block"

    if _is_neutral_vix_dn(row):
        ids = [sid for sid in ids if sid in {"N1", "S4"}]
        if not ids:
            return [], "neutral_vix_dn_not_n1_s4"

    if _is_n2_earnings_veto(row, ids):
        return [], "n2_earnings_veto_0_5d"

    ids, bl_pruned = _apply_bl_earnings_prune(row, ids)
    if not ids and bl_pruned:
        return [], "bl_earnings_prune"

    return ids, ""


def _is_short_t2_bull_nonpeak_blatent_veto(row: pd.Series) -> bool:
    lane_raw = str(row.get("v6_lane_raw", "")).upper().strip()
    regime = str(row.get("market_regime", "")).upper().strip()
    tier_mode = str(row.get("v6_tier_mode", "")).upper().strip()
    is_pb = int(pd.to_numeric(row.get("is_peak_bull"), errors="coerce") == 1)
    return bool(tier_mode == "T2" and lane_raw == "B_LATENT" and regime == "BULL" and is_pb == 0)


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


def _v62_long_prefilter_ok(row: pd.Series) -> bool:
    q = _safe_num(row.get("v6_quality_score"))
    if np.isfinite(q) and int(round(q)) == 10:
        return False
    phase = str(row.get("v6_ats_phase_label", "")).upper().strip()
    if phase == "SATURATED_HIGH":
        return False
    return True


def _v62_short_prefilter_ok(row: pd.Series) -> bool:
    q = _safe_num(row.get("v6_quality_score"))
    if np.isfinite(q) and int(round(q)) in {9, 10}:
        return False
    phase = str(row.get("v6_ats_phase_label", "")).upper().strip()
    if phase == "SATURATED_HIGH":
        return False
    return True


def _rule_match(rule: SystemRule, row: pd.Series) -> bool:
    lane = str(row.get("lane_norm", "")).upper().strip()
    tier_mode = str(row.get("v6_tier_mode", "")).upper().strip()
    regime = str(row.get("market_regime", "")).upper().strip()
    is_pb = bool(pd.to_numeric(row.get("is_peak_bull"), errors="coerce") == 1)
    if lane != rule.lane:
        return False
    if str(rule.tier_mode).upper().strip() not in {"", "ANY"} and tier_mode != str(rule.tier_mode).upper().strip():
        return False
    if not _scope_ok(rule.scope, regime, is_pb):
        return False
    if regime == "BEAR" and str(rule.scope).upper().strip() != "BEAR":
        return False
    if bool(rule.prefilter_v62) and (not _v62_long_prefilter_ok(row)):
        return False
    for col, op, thr in rule.conds:
        v = _safe_num(row.get(col))
        if not _eval_cond(v, op, thr):
            return False
    return True


def _short_rule_match(rule: ShortSystemRule, row: pd.Series) -> bool:
    lane_raw = str(row.get("v6_lane_raw", "")).upper().strip()
    regime = str(row.get("market_regime", "")).upper().strip()
    tier_mode = str(row.get("v6_tier_mode", "")).upper().strip()
    if str(rule.tier_mode).upper().strip() not in {"", "ANY"} and tier_mode != str(rule.tier_mode).upper().strip():
        return False
    if lane_raw != rule.lane:
        return False
    scope = str(rule.scope).upper().strip()
    if scope == "BULL" and regime != "BULL":
        return False
    if scope == "NEUTRAL" and regime != "NEUTRAL":
        return False
    if _is_short_t2_bull_nonpeak_blatent_veto(row):
        return False
    if rule.system_id == "SN1" and (not _is_vix_dn(row)):
        return False
    if str(rule.version).strip() == "6.2" and (not _v62_short_prefilter_ok(row)):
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


def _load_live_system_stats(path: Path) -> Dict[str, Dict[str, Any]]:
    if not path.exists() or path.stat().st_size <= 0:
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    if not isinstance(payload, dict):
        return out
    systems = payload.get("systems")
    if not isinstance(systems, list):
        return out
    for row in systems:
        if not isinstance(row, dict):
            continue
        sid = str(row.get("system_id", "")).strip().upper()
        if not sid:
            continue
        wr = pd.to_numeric(row.get("wr_live"), errors="coerce")
        avg = pd.to_numeric(row.get("avg_live"), errors="coerce")
        mxw = pd.to_numeric(row.get("max_win_live"), errors="coerce")
        mxl = pd.to_numeric(row.get("max_loss_live"), errors="coerce")
        n_live = pd.to_numeric(row.get("n"), errors="coerce")
        health = str(row.get("health_live", "AMBER")).strip().upper() or "AMBER"
        out[sid] = {
            "v6_wr_live": float(wr) if np.isfinite(wr) else np.nan,
            "v6_avg_live_5d": float(avg) if np.isfinite(avg) else np.nan,
            "v6_max_win_live_5d": float(mxw) if np.isfinite(mxw) else np.nan,
            "v6_max_loss_live_5d": float(mxl) if np.isfinite(mxl) else np.nan,
            "v6_live_n": int(n_live) if np.isfinite(n_live) else 0,
            "v6_perf_health": health,
        }
    return out


def _priority_for(system_id: str, static_priority: int, overrides: Dict[str, int]) -> Tuple[int, str]:
    sid = str(system_id or "").strip().upper()
    if sid and sid in overrides:
        return int(overrides[sid]), "dynamic_override"
    return int(static_priority), "static"


def _apply_live_system_stats(
    row_out: Dict[str, Any],
    system_id: str,
    live_stats: Dict[str, Dict[str, Any]],
) -> None:
    sid = str(system_id or "").strip().upper()
    info = live_stats.get(sid, {})
    row_out["v6_wr_live"] = pd.to_numeric(info.get("v6_wr_live"), errors="coerce")
    row_out["v6_avg_live_5d"] = pd.to_numeric(info.get("v6_avg_live_5d"), errors="coerce")
    row_out["v6_max_win_live_5d"] = pd.to_numeric(info.get("v6_max_win_live_5d"), errors="coerce")
    row_out["v6_max_loss_live_5d"] = pd.to_numeric(info.get("v6_max_loss_live_5d"), errors="coerce")
    row_out["v6_live_n"] = int(pd.to_numeric(info.get("v6_live_n"), errors="coerce")) if np.isfinite(pd.to_numeric(info.get("v6_live_n"), errors="coerce")) else 0
    row_out["v6_perf_health"] = str(info.get("v6_perf_health", "AMBER")).strip().upper() or "AMBER"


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


def _pick_primary_short_system(
    matched_ids: Sequence[str],
    short_order: Sequence[str],
    short_by_id: Dict[str, ShortSystemRule],
) -> str:
    if not matched_ids:
        return ""
    pos = {sid: i for i, sid in enumerate(short_order)}
    return sorted(
        matched_ids,
        key=lambda s: (
            int(getattr(short_by_id.get(s), "priority", 9999)),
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


def _build_short_block_reason(
    row: pd.Series,
    matched: Sequence[str],
    has_short: bool,
    short_rules: Sequence[ShortSystemRule],
) -> str:
    if matched:
        return ""
    if not has_short:
        return "not_short_candidate"
    required = {"v6_lane_raw", "v6_tier_mode", "market_regime"}
    for rule in short_rules:
        for col, _, _ in rule.conds:
            required.add(col)
    miss = []
    for c in sorted(required):
        v = row.get(c)
        if c in {"v6_lane_raw", "v6_tier_mode", "market_regime"}:
            if str(v or "").strip() == "":
                miss.append(c)
            continue
        if not np.isfinite(_safe_num(v)):
            miss.append(c)
    if miss:
        return "missing_features:" + ",".join(miss)
    regime = str(row.get("market_regime", "")).upper().strip()
    if _is_short_t2_bull_nonpeak_blatent_veto(row):
        return "short_t2_bull_nonpeak_blatent_veto"
    if any(str(r.scope).upper().strip() == "BULL" for r in short_rules) and regime not in {"BULL", "NEUTRAL"}:
        return "short_regime_not_bull"
    return "no_short_system_match"


def _apply_systems(
    df: pd.DataFrame,
    include_short_converted: bool = True,
    priority_overrides: Optional[Dict[str, int]] = None,
    live_system_stats: Optional[Dict[str, Dict[str, Any]]] = None,
    short_rules: Sequence[ShortSystemRule] = SHORT_SYSTEM_RULES,
    collect_aux: bool = True,
) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    p_overrides = priority_overrides or {}
    ls_stats = live_system_stats or {}
    short_order = [r.system_id for r in short_rules]
    short_by_id = {r.system_id: r for r in short_rules}
    allowed_long_rows: List[Dict[str, Any]] = []
    allowed_short_rows: List[Dict[str, Any]] = []
    blocked_rows: List[Dict[str, Any]] = []
    decision_rows: List[Dict[str, Any]] = []

    for _, r in df.iterrows():
        dset = _norm_dir_set(r.get("final_direction"))
        has_long = "LONG" in dset
        has_short = "SHORT" in dset
        matched = [rule.system_id for rule in SYSTEM_RULES if has_long and _rule_match(rule, r)]
        long_policy_reason = ""
        if has_long:
            matched, long_policy_reason = _apply_long_post_match_policies(r, matched)
        short_matched = [rule.system_id for rule in short_rules if has_short and _short_rule_match(rule, r)]
        converted = False
        converted_match = False
        if include_short_converted and (not has_long) and has_short:
            # Use System2 conditions on SHORT rows and convert to LONG if matched.
            s2 = SYSTEM_BY_ID["S2"]
            converted_match = _rule_match(s2, r)
            converted = bool(converted_match)
            # Long-side NEUTRAL_VIX_DN policy applies to converted longs too.
            if converted and _is_neutral_vix_dn(r):
                converted = False
                converted_match = False
        primary = _pick_primary_system(matched)
        short_primary = _pick_primary_short_system(short_matched, short_order=short_order, short_by_id=short_by_id)
        block_reason = long_policy_reason or _build_block_reason(r, matched, has_long)
        short_block_reason = _build_short_block_reason(r, short_matched, has_short, short_rules=short_rules)

        base = r.to_dict()
        base["v6_system_hits"] = ",".join(matched)
        base["v6_short_system_hits"] = ",".join(short_matched)
        base["v6_version"] = ""
        base["is_short_to_long_converted"] = 0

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
            row_out["v6_avg_5d"] = float(rule.avg_5d)
            row_out["v6_max_win_5d"] = float(rule.max_win_5d)
            row_out["v6_max_loss_5d"] = float(rule.max_loss_5d)
            row_out["v6_version"] = _norm_version(rule.version)
            row_out["is_short_to_long_converted"] = 0
            _apply_live_system_stats(row_out, rule.system_id, ls_stats)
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
            row_out["v6_version"] = _norm_version("6.1")
            row_out["is_short_to_long_converted"] = 1
            _apply_live_system_stats(row_out, SYSTEM2_CONVERTED_ID, ls_stats)
            allowed_long_rows.append(row_out)
        else:
            if has_long and collect_aux:
                row_blocked = dict(base)
                row_blocked["v6_gate_pass"] = 0
                row_blocked["v6_gate_reason"] = block_reason
                row_blocked["v6_direction"] = "LONG"
                row_blocked["is_short_to_long_converted"] = 0
                blocked_rows.append(row_blocked)

        if has_short and (not converted):
            if short_primary:
                srule = short_by_id[short_primary]
                use_prio, prio_src = _priority_for(srule.system_id, int(srule.priority), p_overrides)
                row_short = dict(base)
                row_short["v6_system_id"] = srule.system_id
                row_short["v6_system_name"] = srule.system_name
                row_short["v6_system_scope"] = srule.scope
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
                row_short["v6_version"] = _norm_version(srule.version)
                row_short["is_short_to_long_converted"] = 0
                _apply_live_system_stats(row_short, srule.system_id, ls_stats)
                allowed_short_rows.append(row_short)
            else:
                if collect_aux:
                    row_short_blocked = dict(base)
                    row_short_blocked["v6_gate_pass"] = 0
                    row_short_blocked["v6_gate_reason"] = short_block_reason
                    row_short_blocked["v6_direction"] = "SHORT"
                    row_short_blocked["is_short_to_long_converted"] = 0
                    blocked_rows.append(row_short_blocked)

        if collect_aux:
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
    ap = argparse.ArgumentParser(description="Step5 V6 gate (v6.1+v6.2 long systems + selectable short suite + optional short->long conversion).")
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
    ap.add_argument(
        "--prod-minimal",
        action="store_true",
        help="Production fast path: prefilter to directional base rows before gate evaluation (after feature attachment).",
    )
    ap.add_argument("--step1-csv", default="", type=str, help="Optional Step1 candidates CSV for current run/tier.")
    ap.add_argument(
        "--step01-history",
        default="",
        type=str,
        help="Optional Step01 history parquet or csv for ATS features (default: HoneyDew/data/tape/step01_history.parquet).",
    )
    ap.add_argument(
        "--regime-csv",
        default="",
        type=str,
        help="Optional Step4 regime CSV. Used to backfill missing v6_vix_close/v6_vix_sma and regime metadata.",
    )
    ap.add_argument(
        "--priority-override-json",
        default="",
        type=str,
        help="Optional JSON file with dynamic v6 priority overrides.",
    )
    ap.add_argument(
        "--short-suite",
        default="v6.2",
        choices=["v6.1", "v6.2", "v6.3", "v6.3hybrid", "v6.2_plus_v63"],
        help="Short system suite version to run (default: v6.2). v6.3/v6.3hybrid adds SN1(VIX_DN)+SN4 on top of v6.2.",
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

    regime_csv = Path(args.regime_csv).expanduser().resolve() if str(args.regime_csv).strip() else None
    step4_row = _load_step4_regime_row(regime_csv)
    if step4_row:
        df = _attach_step4_regime_fields(df, step4_row)

    step1_csv = Path(args.step1_csv).expanduser().resolve() if str(args.step1_csv).strip() else None
    step1_hist = Path(args.step01_history).expanduser().resolve() if str(args.step01_history).strip() else (ROOT_DIR / "HoneyDew/data/tape/step01_history.parquet")

    s1_curr = _load_step1_like(step1_csv)
    s1_hist = _load_step1_like(step1_hist)
    work = _attach_ats_features(df, step1_curr=s1_curr, step1_hist=s1_hist)
    work = _attach_price_features(work)
    gate_input = _prefilter_gate_rows(work) if bool(args.prod_minimal) else work.copy()
    priority_override_path = Path(args.priority_override_json).expanduser().resolve() if str(args.priority_override_json).strip() else None
    priority_overrides = _load_priority_overrides(priority_override_path) if priority_override_path is not None else {}
    live_system_stats = _load_live_system_stats(priority_override_path) if priority_override_path is not None else {}
    short_rules = _short_suite_rules(args.short_suite)

    combined, allowed_long, allowed_short, blocked, decisions = _apply_systems(
        gate_input,
        include_short_converted=(not bool(args.no_short_convert)),
        priority_overrides=priority_overrides,
        live_system_stats=live_system_stats,
        short_rules=short_rules,
        collect_aux=(not bool(args.no_aux_outputs)),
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

    combined_out = _apply_readable_layout(combined)
    combined_out.to_csv(out_combined, index=False)
    if not bool(args.no_aux_outputs):
        _apply_readable_layout(allowed_long).to_csv(out_long, index=False)
        _apply_readable_layout(allowed_short).to_csv(out_short, index=False)
        _apply_readable_layout(blocked).to_csv(out_blocked, index=False)
        decisions.to_csv(out_decisions, index=False)

    summary = {
        "input_rows": int(len(df)),
        "gate_input_rows": int(len(gate_input)),
        "prefilter_enabled": bool(args.prod_minimal),
        "prefilter_dropped_rows": int(max(0, len(df) - len(gate_input))),
        "combined_rows": int(len(combined)),
        "allowed_long_rows": int(len(allowed_long)),
        "allowed_short_rows": int(len(allowed_short)),
        "blocked_rows": int(len(blocked)),
        "blocked_long_rows": int((blocked.get("v6_direction", pd.Series(dtype=str)).astype(str).str.upper() == "LONG").sum()) if not blocked.empty else 0,
        "blocked_short_rows": int((blocked.get("v6_direction", pd.Series(dtype=str)).astype(str).str.upper() == "SHORT").sum()) if not blocked.empty else 0,
        "short_converted_rows": int((allowed_long.get("v6_system_id", pd.Series(dtype=str)) == SYSTEM2_CONVERTED_ID).sum()) if not allowed_long.empty else 0,
        "short_suite": str(args.short_suite),
        "priority_overrides_loaded": int(len(priority_overrides)),
        "live_system_stats_loaded": int(len(live_system_stats)),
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
