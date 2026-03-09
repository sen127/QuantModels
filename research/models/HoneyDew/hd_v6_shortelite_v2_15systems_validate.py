#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Dict, List

import numpy as np
import pandas as pd


SYSTEM_ORDER: List[str] = [
    "S1",
    "S2",
    "S3",
    "S4",
    "S5",
    "S6",
    "S7",
    "S8",
    "S9",
    "M1",
    "M2",
    "M3",
    "M4",
    "M5",
    "M6",
]

PRIORITY_ORDER: List[str] = [
    "S3",
    "S5",
    "S2",
    "S1",
    "S4",
    "S6",
    "M3",
    "M1",
    "S7",
    "M4",
    "S8",
    "M2",
    "M5",
    "S9",
    "M6",
]

DOC_SYSTEM_STATS: Dict[str, Dict[str, float]] = {
    "S1": {"N": 16, "wr": 100.0, "avg": 13.2, "maxW": 50.0, "maxL": 1.0},
    "S2": {"N": 12, "wr": 100.0, "avg": 14.9, "maxW": 50.0, "maxL": 4.0},
    "S3": {"N": 8, "wr": 100.0, "avg": 20.1, "maxW": 50.0, "maxL": 1.0},
    "S4": {"N": 11, "wr": 100.0, "avg": 12.9, "maxW": 49.0, "maxL": 2.0},
    "S5": {"N": 8, "wr": 100.0, "avg": 17.6, "maxW": 50.0, "maxL": 5.0},
    "S6": {"N": 12, "wr": 91.7, "avg": 10.2, "maxW": 23.0, "maxL": 0.0},
    "S7": {"N": 10, "wr": 90.0, "avg": 7.2, "maxW": 15.0, "maxL": 0.0},
    "S8": {"N": 9, "wr": 88.9, "avg": 7.3, "maxW": 15.0, "maxL": 0.0},
    "S9": {"N": 9, "wr": 88.9, "avg": 4.0, "maxW": 10.0, "maxL": 0.0},
    "M1": {"N": 10, "wr": 90.0, "avg": 6.2, "maxW": 13.0, "maxL": 0.0},
    "M2": {"N": 9, "wr": 88.9, "avg": 5.8, "maxW": 13.0, "maxL": 0.0},
    "M3": {"N": 9, "wr": 88.9, "avg": 13.6, "maxW": 25.0, "maxL": 0.0},
    "M4": {"N": 10, "wr": 90.0, "avg": 6.7, "maxW": 15.0, "maxL": 0.0},
    "M5": {"N": 9, "wr": 88.9, "avg": 6.7, "maxW": 16.0, "maxL": 0.0},
    "M6": {"N": 8, "wr": 87.5, "avg": 8.3, "maxW": 16.0, "maxL": 0.0},
}

DOC_COMBINED_REF: Dict[str, float] = {
    "N": 104,
    "wr": 94.2,
    "avg": 9.06,
    "maxW": 50.0,
    "maxL": 0.0,
}


def _to_num(df: pd.DataFrame, cols: List[str]) -> None:
    for c in cols:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")


def _ret_stats(pnl: pd.Series, win_cut: float = 0.0005) -> Dict[str, float]:
    r = pd.to_numeric(pnl, errors="coerce")
    r = r[np.isfinite(r)]
    if r.empty:
        return {
            "N": 0,
            "wins": 0,
            "losses": 0,
            "wr": np.nan,
            "avg": np.nan,
            "median": np.nan,
            "avgW": np.nan,
            "avgL": np.nan,
            "maxW": np.nan,
            "maxL": np.nan,
        }
    wins = int((r > win_cut).sum())
    losses = int((r <= win_cut).sum())
    avg_w = float(r[r > win_cut].mean()) if wins > 0 else np.nan
    avg_l = float(r[r <= win_cut].mean()) if losses > 0 else np.nan
    return {
        "N": int(len(r)),
        "wins": wins,
        "losses": losses,
        "wr": float((wins / len(r)) * 100.0),
        "avg": float(r.mean() * 100.0),
        "median": float(r.median() * 100.0),
        "avgW": float(avg_w * 100.0) if np.isfinite(avg_w) else np.nan,
        "avgL": float(avg_l * 100.0) if np.isfinite(avg_l) else np.nan,
        "maxW": float(r.max() * 100.0),
        "maxL": float(r.min() * 100.0),
    }


def _calc_tstat_5bar(df: pd.DataFrame) -> pd.Series:
    mats = np.column_stack(
        [
            pd.to_numeric(df["t_ret"], errors="coerce").to_numpy(dtype=float),
            pd.to_numeric(df["t_minus_1_ret"], errors="coerce").to_numpy(dtype=float),
            pd.to_numeric(df["t_minus_2_ret"], errors="coerce").to_numpy(dtype=float),
            pd.to_numeric(df["t_minus_3_ret"], errors="coerce").to_numpy(dtype=float),
            pd.to_numeric(df["t_minus_4_ret"], errors="coerce").to_numpy(dtype=float),
        ]
    )
    valid = np.isfinite(mats).sum(axis=1) == 5
    out = np.full(len(df), np.nan, dtype=float)
    if valid.any():
        x = mats[valid]
        mu = x.mean(axis=1)
        sd = x.std(axis=1, ddof=0)
        den = sd / np.sqrt(5.0)
        vals = np.full(len(mu), np.nan, dtype=float)
        np.divide(mu, den, out=vals, where=np.isfinite(den) & (den > 0))
        out[valid] = vals
    return pd.Series(out, index=df.index, dtype=float)


def _load_input(path: Path) -> pd.DataFrame:
    # Keep usecols tight for speed.
    cols = [
        "signal_key",
        "ticker",
        "signal_date",
        "step05__final_direction",
        "step05__tier_mode",
        "step05__lane",
        "step04__regime",
        "step04__is_peak_bull",
        "step05__sector",
        "step05__quality_score",
        "ats_phase_label",
        "5d_ret",
        "v6e_atr14",
        "step05__sma20_dist",
        "step05__sma50_vs_200",
        "step05__sma50_dist",
        "step05__ret_20d",
        "step05__ret_60d",
        "step05__sma200_slope_20d",
        "step05__vwap_dist_atr",
        "v6e_rsi14",
        "v6e_rsi_slope",
        "v6e_rsi_accel",
        "step01_history__z_score",
        "step05__step01_history__z_score",
        "ats_pct_off_peak_12w",
        "ats_pos_streak_weeks",
        "ats_pos_z_streak_weeks",
        "ats_z_slope_4w",
        "ats_ratio_to_8w",
        "ats_shares_ratio_prev8",
        "price_vs_52w_high",
        "t_ret",
        "t_minus_1_ret",
        "t_minus_2_ret",
        "t_minus_3_ret",
        "t_minus_4_ret",
        "t_minus_5_ret",
    ]
    return pd.read_csv(path, usecols=lambda c: c in set(cols), low_memory=False)


def _prepare(df: pd.DataFrame) -> pd.DataFrame:
    d = df.copy()
    _to_num(
        d,
        [
            "step05__sector",
            "step05__quality_score",
            "5d_ret",
            "v6e_atr14",
            "step05__sma20_dist",
            "step05__sma50_vs_200",
            "step05__sma50_dist",
            "step05__ret_20d",
            "step05__ret_60d",
            "step05__sma200_slope_20d",
            "step05__vwap_dist_atr",
            "v6e_rsi14",
            "v6e_rsi_slope",
            "v6e_rsi_accel",
            "step01_history__z_score",
            "step05__step01_history__z_score",
            "ats_pct_off_peak_12w",
            "ats_pos_streak_weeks",
            "ats_pos_z_streak_weeks",
            "ats_z_slope_4w",
            "ats_ratio_to_8w",
            "ats_shares_ratio_prev8",
            "price_vs_52w_high",
            "step04__is_peak_bull",
            "t_ret",
            "t_minus_1_ret",
            "t_minus_2_ret",
            "t_minus_3_ret",
            "t_minus_4_ret",
            "t_minus_5_ret",
        ],
    )
    d["step05__final_direction"] = d["step05__final_direction"].astype(str).str.upper().str.strip()
    d["step05__tier_mode"] = d["step05__tier_mode"].astype(str).str.upper().str.strip()
    d["step05__lane"] = d["step05__lane"].astype(str).str.upper().str.strip()
    d["step04__regime"] = d["step04__regime"].astype(str).str.upper().str.strip()
    d["ats_phase_label"] = d["ats_phase_label"].astype(str).str.upper().str.strip()
    d["signal_date"] = pd.to_datetime(d["signal_date"], errors="coerce")

    # Locked doc mapping for v2 short systems:
    # ATS z for short suite uses step01_history stream.
    z_step01 = pd.to_numeric(d["step01_history__z_score"], errors="coerce") if "step01_history__z_score" in d.columns else pd.Series(np.nan, index=d.index)
    d["v6s2_ats_z"] = z_step01
    ats_pos_raw = pd.to_numeric(d["ats_pos_streak_weeks"], errors="coerce") if "ats_pos_streak_weeks" in d.columns else pd.Series(np.nan, index=d.index)
    ats_pos_fallback = pd.to_numeric(d["ats_pos_z_streak_weeks"], errors="coerce") if "ats_pos_z_streak_weeks" in d.columns else pd.Series(np.nan, index=d.index)
    d["v6s2_ats_pos_streak"] = pd.to_numeric(ats_pos_raw.where(ats_pos_raw.notna(), ats_pos_fallback), errors="coerce")
    ats_ratio_raw = pd.to_numeric(d["ats_ratio_to_8w"], errors="coerce") if "ats_ratio_to_8w" in d.columns else pd.Series(np.nan, index=d.index)
    ats_ratio_fallback = pd.to_numeric(d["ats_shares_ratio_prev8"], errors="coerce") if "ats_shares_ratio_prev8" in d.columns else pd.Series(np.nan, index=d.index)
    d["v6s2_ats_ratio"] = pd.to_numeric(ats_ratio_raw.where(ats_ratio_raw.notna(), ats_ratio_fallback), errors="coerce")
    d["v6s2_tstat_5bar"] = _calc_tstat_5bar(d)
    d["short_pnl_5d"] = -pd.to_numeric(d["5d_ret"], errors="coerce")
    d["td_key"] = d["ticker"].astype(str).str.upper().str.strip() + "|" + d["signal_date"].dt.strftime("%Y-%m-%d").fillna("")
    return d


def _base_filter(d: pd.DataFrame) -> pd.DataFrame:
    m = d["step05__final_direction"].eq("SHORT")
    m &= d["5d_ret"].notna()
    m &= ~d["step05__sector"].isin([10, 15, 55])
    m &= ~d["step05__quality_score"].isin([9, 10])
    m &= d["ats_phase_label"].ne("SATURATED_HIGH")
    m &= d["step04__regime"].eq("BULL")
    return d[m].copy()


def _system_masks(d: pd.DataFrame) -> Dict[str, pd.Series]:
    tier = d["step05__tier_mode"]
    lane = d["step05__lane"]

    z = d["v6s2_ats_z"]
    ats_off = d["ats_pct_off_peak_12w"]
    ats_streak = d["v6s2_ats_pos_streak"]
    ats_ratio = d["v6s2_ats_ratio"]
    tstat = d["v6s2_tstat_5bar"]

    out: Dict[str, pd.Series] = {
        "S1": tier.eq("T1") & lane.eq("B_LATENT") & (d["v6e_atr14"] < 2.0) & (d["step05__sma20_dist"] < -0.10) & (d["step05__sma50_vs_200"] < -0.10),
        "S2": tier.eq("T1") & lane.eq("B_LATENT") & (d["step05__ret_20d"] < -0.15) & (z > 1.0) & (ats_off > 0.80),
        "S3": tier.eq("T1") & lane.eq("B_LATENT") & (d["v6e_atr14"] < 2.0) & (d["step05__ret_20d"] < -0.15) & (z > 4.0),
        "S4": tier.eq("T1") & lane.eq("B_LATENT") & (d["step05__sma20_dist"] < -0.05) & (d["step05__vwap_dist_atr"] < 1.0) & (z > 5.0),
        "S5": tier.eq("T1") & lane.eq("B_LATENT") & (d["v6e_atr14"] < 1.5) & (d["step05__sma20_dist"] < -0.10) & (d["step05__sma50_vs_200"] < -0.15),
        "S6": tier.eq("T2") & lane.eq("B_LATENT") & (d["v6e_rsi14"] < 35.0) & (d["step05__sma20_dist"] > -0.08) & (d["step05__sma50_vs_200"] < -0.20),
        "S7": tier.eq("T2") & lane.eq("B_LATENT") & (d["v6e_rsi_accel"] > 0.0) & (d["step05__sma50_vs_200"] < -0.30) & (d["v6e_atr14"] < 1.0),
        "S8": tier.eq("T2") & lane.eq("B_LATENT") & (d["v6e_rsi_accel"] > 1.0) & (d["v6e_rsi_slope"] > 0.0) & (d["step05__sma50_vs_200"] < -0.30),
        "S9": tier.eq("T2") & lane.eq("B_LATENT") & (d["v6e_rsi14"] > 40.0) & (d["step05__sma50_dist"] < -0.10) & (ats_streak > 3.0),
        "M1": tier.eq("T1") & lane.eq("MID") & (d["step05__ret_60d"] < -0.20) & (d["ats_z_slope_4w"] < 0.0) & (tstat > 0.5),
        "M2": tier.eq("T1") & lane.eq("MID") & (d["step05__sma20_dist"] > -0.08) & (d["ats_z_slope_4w"] < 0.0) & (tstat > 0.5),
        "M3": tier.eq("T1") & lane.eq("MID") & (d["step05__sma20_dist"] < -0.08) & (d["ats_z_slope_4w"] > 0.0) & (d["price_vs_52w_high"] < 0.40),
        "M4": tier.eq("T2") & lane.eq("MID") & (d["v6e_rsi14"] < 30.0) & (d["step05__sma20_dist"] < -0.12) & (ats_off > 0.70),
        "M5": tier.eq("T2") & lane.eq("MID") & (d["v6e_rsi14"] < 30.0) & (d["step05__sma200_slope_20d"] > 0.001) & (ats_off > 0.60),
        "M6": tier.eq("T2") & lane.eq("MID") & (d["v6e_rsi14"] < 32.0) & (d["step05__sma200_slope_20d"] > 0.002) & (ats_ratio < 0.60),
    }
    return out


def _by_system_independent(d: pd.DataFrame, masks: Dict[str, pd.Series], win_cut: float) -> pd.DataFrame:
    rows: List[Dict[str, float]] = []
    for sid in SYSTEM_ORDER:
        g = d[masks[sid]].copy()
        st = _ret_stats(g["short_pnl_5d"], win_cut=win_cut)
        row: Dict[str, float] = {"system_id": sid}
        row.update(st)
        doc = DOC_SYSTEM_STATS[sid]
        row["docN"] = int(doc["N"])
        row["docWR"] = float(doc["wr"])
        row["docAVG"] = float(doc["avg"])
        row["docMaxW"] = float(doc["maxW"])
        row["docMaxL"] = float(doc["maxL"])
        row["dN"] = row["N"] - row["docN"]
        row["dWR"] = row["wr"] - row["docWR"] if np.isfinite(row["wr"]) else np.nan
        row["dAVG"] = row["avg"] - row["docAVG"] if np.isfinite(row["avg"]) else np.nan
        row["dMaxW"] = row["maxW"] - row["docMaxW"] if np.isfinite(row["maxW"]) else np.nan
        row["dMaxL"] = row["maxL"] - row["docMaxL"] if np.isfinite(row["maxL"]) else np.nan
        rows.append(row)
    return pd.DataFrame(rows)


def _apply_priority(d: pd.DataFrame, masks: Dict[str, pd.Series]) -> pd.Series:
    assign = pd.Series([""] * len(d), index=d.index, dtype="object")
    for sid in PRIORITY_ORDER:
        m = masks[sid] & assign.eq("")
        assign.loc[m] = sid
    return assign


def _build_overlap_matrix(masks: Dict[str, pd.Series]) -> pd.DataFrame:
    rows: List[Dict[str, int]] = []
    for a in SYSTEM_ORDER:
        ma = masks[a]
        for b in SYSTEM_ORDER:
            mb = masks[b]
            both = int((ma & mb).sum())
            rows.append({"system_a": a, "system_b": b, "overlap_n": both})
    return pd.DataFrame(rows)


def _load_v1_signals(path: Path) -> pd.DataFrame:
    d = pd.read_csv(path, low_memory=False)
    if "short_pnl_5d" not in d.columns:
        d["short_pnl_5d"] = -pd.to_numeric(d["5d_ret"], errors="coerce")
    d["signal_date"] = pd.to_datetime(d["signal_date"], errors="coerce")
    d["td_key"] = d["ticker"].astype(str).str.upper().str.strip() + "|" + d["signal_date"].dt.strftime("%Y-%m-%d").fillna("")
    return d


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Validate HoneyDew v6e ShortElite v2 (15 systems) on research data.")
    ap.add_argument(
        "--input",
        default="research/models/HoneyDew/20260304_08/v6/ema_slope_accel/final_only_ema10_s5_theta025_rsi_deriv_w3/hd_parameter_analysis_live_v6e_annotated.csv",
        type=str,
    )
    ap.add_argument(
        "--v1-signals",
        default="research/models/HoneyDew/20260304_08/v6/ema_slope_accel/final_only_ema10_s5_theta025_rsi_deriv_w3/short_elite_validation_20260306/short_elite_docmatch_combined_unique_signals.csv",
        type=str,
    )
    ap.add_argument(
        "--out-dir",
        default="research/models/HoneyDew/20260304_08/v6/shortelite_v2_15systems_validation_20260308",
        type=str,
    )
    ap.add_argument("--win-cut", type=float, default=0.0005)
    return ap.parse_args()


def main() -> int:
    args = parse_args()
    inp = Path(args.input).expanduser().resolve()
    v1_path = Path(args.v1_signals).expanduser().resolve()
    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    raw = _load_input(inp)
    d_all = _prepare(raw)
    d = _base_filter(d_all)

    masks = _system_masks(d)
    by_sys = _by_system_independent(d, masks, win_cut=args.win_cut)
    by_sys.to_csv(out_dir / "v6_shortelite_v2_15systems_independent_stats.csv", index=False)

    hit_df = pd.DataFrame({sid: masks[sid].astype(int) for sid in SYSTEM_ORDER}, index=d.index)
    hit_df["matched_count"] = hit_df[SYSTEM_ORDER].sum(axis=1)
    hit_df["matched_systems"] = hit_df.apply(lambda r: ",".join([sid for sid in SYSTEM_ORDER if int(r[sid]) == 1]), axis=1)

    d_hits = d.copy()
    d_hits["matched_count"] = hit_df["matched_count"]
    d_hits["matched_systems"] = hit_df["matched_systems"]

    union = d_hits[d_hits["matched_count"] > 0].copy()
    union.to_csv(out_dir / "v6_shortelite_v2_15systems_union_signals.csv", index=False)

    assign = _apply_priority(d, masks)
    priority = d_hits[assign.ne("")].copy()
    priority["assigned_system"] = assign[assign.ne("")]
    priority.to_csv(out_dir / "v6_shortelite_v2_15systems_priority_signals.csv", index=False)

    by_assigned = []
    for sid in PRIORITY_ORDER:
        g = priority[priority["assigned_system"] == sid]
        st = _ret_stats(g["short_pnl_5d"], win_cut=args.win_cut)
        row: Dict[str, float] = {"system_id": sid}
        row.update(st)
        by_assigned.append(row)
    by_assigned_df = pd.DataFrame(by_assigned)
    by_assigned_df.to_csv(out_dir / "v6_shortelite_v2_15systems_priority_assigned_stats.csv", index=False)

    overlap_mx = _build_overlap_matrix(masks)
    overlap_mx.to_csv(out_dir / "v6_shortelite_v2_15systems_overlap_matrix.csv", index=False)

    # Version overlap and combine decision against v1 short suite.
    v1 = _load_v1_signals(v1_path)
    v1_unique = v1.sort_values(["td_key"]).drop_duplicates("td_key", keep="first").copy()
    v2_unique = priority.sort_values(["td_key"]).drop_duplicates("td_key", keep="first").copy()

    v1_set = set(v1_unique["td_key"].astype(str))
    v2_set = set(v2_unique["td_key"].astype(str))

    overlap_keys = v1_set & v2_set
    v2_new_keys = v2_set - v1_set
    v1_only_keys = v1_set - v2_set

    v2_overlap = v2_unique[v2_unique["td_key"].isin(overlap_keys)].copy()
    v2_new = v2_unique[v2_unique["td_key"].isin(v2_new_keys)].copy()
    v1_only = v1_unique[v1_unique["td_key"].isin(v1_only_keys)].copy()

    combined_pref_v2 = pd.concat(
        [
            v2_unique.assign(source_rank=0, source_version="v2"),
            v1_unique.assign(source_rank=1, source_version="v1"),
        ],
        ignore_index=True,
    )
    combined_pref_v2 = combined_pref_v2.sort_values(["td_key", "source_rank"]).drop_duplicates("td_key", keep="first")

    compare_rows = [
        {"portfolio": "v1_only", **_ret_stats(v1_unique["short_pnl_5d"], win_cut=args.win_cut), "N_unique_ticker_date": int(v1_unique["td_key"].nunique())},
        {"portfolio": "v2_only", **_ret_stats(v2_unique["short_pnl_5d"], win_cut=args.win_cut), "N_unique_ticker_date": int(v2_unique["td_key"].nunique())},
        {"portfolio": "combined_pref_v2", **_ret_stats(combined_pref_v2["short_pnl_5d"], win_cut=args.win_cut), "N_unique_ticker_date": int(combined_pref_v2["td_key"].nunique())},
        {"portfolio": "v2_overlap_with_v1", **_ret_stats(v2_overlap["short_pnl_5d"], win_cut=args.win_cut), "N_unique_ticker_date": int(v2_overlap["td_key"].nunique())},
        {"portfolio": "v2_new_not_in_v1", **_ret_stats(v2_new["short_pnl_5d"], win_cut=args.win_cut), "N_unique_ticker_date": int(v2_new["td_key"].nunique())},
        {"portfolio": "v1_only_not_in_v2", **_ret_stats(v1_only["short_pnl_5d"], win_cut=args.win_cut), "N_unique_ticker_date": int(v1_only["td_key"].nunique())},
    ]
    compare_df = pd.DataFrame(compare_rows)
    compare_df.to_csv(out_dir / "v6_shortelite_v2_vs_v1_comparison.csv", index=False)

    union_stats = _ret_stats(union["short_pnl_5d"], win_cut=args.win_cut)
    pri_stats = _ret_stats(priority["short_pnl_5d"], win_cut=args.win_cut)

    summary = {
        "input_path": str(inp),
        "v1_path": str(v1_path),
        "input_rows": int(len(raw)),
        "base_rows_after_prefilters": int(len(d)),
        "prefilters": {
            "direction": "step05__final_direction == SHORT",
            "horizon": "5d_ret not null",
            "regime": "step04__regime == BULL (includes PEAK_BULL rows under BULL)",
            "exclude_sector": [10, 15, 55],
            "exclude_quality_score": [9, 10],
            "exclude_ats_phase": "SATURATED_HIGH",
        },
        "locked_mapping": {
            "ats_z": "step01_history__z_score",
            "ats_off_peak": "ats_pct_off_peak_12w",
            "ats_pos_streak": "ats_pos_streak_weeks fallback ats_pos_z_streak_weeks",
            "ats_ratio": "ats_ratio_to_8w fallback ats_shares_ratio_prev8",
            "tstat": "v6s2_tstat_5bar from t_ret..t_minus_4_ret (ddof=0)",
            "pnl": "short_pnl_5d = -5d_ret",
            "win_cut": args.win_cut,
        },
        "doc_reference_combined": DOC_COMBINED_REF,
        "union_stats": union_stats,
        "priority_stats": pri_stats,
        "doc_delta_priority": {
            "dN": int(pri_stats["N"]) - int(DOC_COMBINED_REF["N"]),
            "dWR": float(pri_stats["wr"]) - float(DOC_COMBINED_REF["wr"]) if np.isfinite(pri_stats["wr"]) else None,
            "dAVG": float(pri_stats["avg"]) - float(DOC_COMBINED_REF["avg"]) if np.isfinite(pri_stats["avg"]) else None,
            "dMaxW": float(pri_stats["maxW"]) - float(DOC_COMBINED_REF["maxW"]) if np.isfinite(pri_stats["maxW"]) else None,
            "dMaxL": float(pri_stats["maxL"]) - float(DOC_COMBINED_REF["maxL"]) if np.isfinite(pri_stats["maxL"]) else None,
        },
        "overlap_with_v1": {
            "v1_unique": int(len(v1_set)),
            "v2_unique": int(len(v2_set)),
            "overlap_unique": int(len(overlap_keys)),
            "v2_new_not_in_v1": int(len(v2_new_keys)),
            "v1_only_not_in_v2": int(len(v1_only_keys)),
        },
        "within_v2_overlap": {
            "rows_matching_any_system": int((hit_df["matched_count"] > 0).sum()),
            "rows_matching_2plus_systems": int((hit_df["matched_count"] >= 2).sum()),
            "rows_matching_3plus_systems": int((hit_df["matched_count"] >= 3).sum()),
            "max_system_hits_single_row": int(hit_df["matched_count"].max()) if len(hit_df) else 0,
        },
        "priority_order": PRIORITY_ORDER,
        "output_files": {
            "independent_stats": str(out_dir / "v6_shortelite_v2_15systems_independent_stats.csv"),
            "union_signals": str(out_dir / "v6_shortelite_v2_15systems_union_signals.csv"),
            "priority_signals": str(out_dir / "v6_shortelite_v2_15systems_priority_signals.csv"),
            "priority_assigned_stats": str(out_dir / "v6_shortelite_v2_15systems_priority_assigned_stats.csv"),
            "overlap_matrix": str(out_dir / "v6_shortelite_v2_15systems_overlap_matrix.csv"),
            "v2_vs_v1_comparison": str(out_dir / "v6_shortelite_v2_vs_v1_comparison.csv"),
        },
    }
    (out_dir / "v6_shortelite_v2_15systems_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print(f"[v6-shortelite-v2] base={len(d)} union={union_stats['N']} priority={pri_stats['N']}")
    print(
        f"[v6-shortelite-v2] priority WR={pri_stats['wr']:.2f}% avg={pri_stats['avg']:.2f}% "
        f"maxW={pri_stats['maxW']:.2f}% maxL={pri_stats['maxL']:.2f}%"
    )
    print(f"[v6-shortelite-v2] outputs -> {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
