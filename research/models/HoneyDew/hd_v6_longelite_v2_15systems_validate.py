#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Dict, List, Tuple

import numpy as np
import pandas as pd


SYSTEM_ORDER: List[str] = [
    "N1",
    "N2",
    "N3",
    "N4",
    "B1",
    "B2",
    "B3",
    "P1",
    "P2",
    "QS1",
    "M1",
    "T1B1",
    "T1B2",
    "A1",
    "A2",
]

PRIORITY_ORDER: List[str] = [
    "N3",
    "N1",
    "B1",
    "P1",
    "P2",
    "N2",
    "B3",
    "N4",
    "QS1",
    "B2",
    "T1B1",
    "T1B2",
    "M1",
    "A2",
    "A1",
]

DOC_STATS: Dict[str, Dict[str, float]] = {
    "N1": {"N": 16, "wr": 93.8, "avg": 7.5, "maxW": 19.0, "maxL": 0.0},
    "N2": {"N": 10, "wr": 90.0, "avg": 8.1, "maxW": 17.0, "maxL": 0.0},
    "N3": {"N": 11, "wr": 90.9, "avg": 18.6, "maxW": 41.0, "maxL": 0.0},
    "N4": {"N": 10, "wr": 90.0, "avg": 9.9, "maxW": 21.0, "maxL": 0.0},
    "B1": {"N": 12, "wr": 91.7, "avg": 9.5, "maxW": 21.0, "maxL": 0.0},
    "B2": {"N": 34, "wr": 82.4, "avg": 6.9, "maxW": 26.0, "maxL": -13.0},
    "B3": {"N": 10, "wr": 90.0, "avg": 8.7, "maxW": 22.0, "maxL": 0.0},
    "P1": {"N": 14, "wr": 92.9, "avg": 9.1, "maxW": 26.0, "maxL": 0.0},
    "P2": {"N": 10, "wr": 90.0, "avg": 9.9, "maxW": 26.0, "maxL": 0.0},
    "QS1": {"N": 11, "wr": 90.9, "avg": 9.5, "maxW": 18.0, "maxL": 0.0},
    "M1": {"N": 9, "wr": 100.0, "avg": 3.0, "maxW": 4.0, "maxL": 2.0},
    "T1B1": {"N": 10, "wr": 90.0, "avg": 3.5, "maxW": 9.0, "maxL": 0.0},
    "T1B2": {"N": 11, "wr": 90.9, "avg": 2.5, "maxW": 7.0, "maxL": 0.0},
    "A1": {"N": 8, "wr": 87.5, "avg": 4.3, "maxW": 8.0, "maxL": 0.0},
    "A2": {"N": 10, "wr": 90.0, "avg": 4.1, "maxW": 11.0, "maxL": 0.0},
}


def _to_num(df: pd.DataFrame, cols: List[str]) -> None:
    for c in cols:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")


def _calc_tstat_5bar(df: pd.DataFrame) -> pd.Series:
    mats = np.column_stack(
        [
            pd.to_numeric(df["t_ret"], errors="coerce").to_numpy(float),
            pd.to_numeric(df["t_minus_1_ret"], errors="coerce").to_numpy(float),
            pd.to_numeric(df["t_minus_2_ret"], errors="coerce").to_numpy(float),
            pd.to_numeric(df["t_minus_3_ret"], errors="coerce").to_numpy(float),
            pd.to_numeric(df["t_minus_4_ret"], errors="coerce").to_numpy(float),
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


def _base_filter(df: pd.DataFrame) -> pd.DataFrame:
    d = df.copy()
    d["final_direction"] = d["step05__final_direction"].astype(str).str.upper().str.strip()
    d = d[d["final_direction"].eq("LONG")].copy()
    d = d[d["5d_ret"].notna()].copy()
    m = pd.to_numeric(d["step05__sector"], errors="coerce").ne(40)
    m &= pd.to_numeric(d["step05__quality_score"], errors="coerce").ne(10)
    m &= d["ats_phase_label"].astype(str).str.upper().ne("SATURATED_HIGH")
    d = d[m].copy()
    return d


def _system_masks(d: pd.DataFrame) -> Dict[str, pd.Series]:
    reg = d["step04__regime"].astype(str).str.upper()
    tier = d["step05__tier_mode"].astype(str).str.upper()
    lane = d["step05__lane_norm"].astype(str).str.upper()
    pb = pd.to_numeric(d["step04__is_peak_bull"], errors="coerce").fillna(0).astype(int).eq(1)

    # Locked mappings (doc-match on counts in this dataset):
    # - BULL systems include PB rows where regime is BULL
    # - ATS z uses step05__step01_history__z_score
    # - tstat uses 5 bars: t_ret..t_minus_4_ret (ddof=0)
    z = pd.to_numeric(d["step05__step01_history__z_score"], errors="coerce")
    tstat = pd.to_numeric(d["v6l2_tstat_5bar"], errors="coerce")
    vwap = pd.to_numeric(d["step05__vwap_dist_pct"], errors="coerce")

    masks: Dict[str, pd.Series] = {
        "N1": tier.eq("T2") & reg.eq("NEUTRAL") & lane.eq("B_LATENT") & (d["v6e_rsi14"] < 50) & (d["v6e_rsi_accel"] < -2) & (d["v6e_atr14"] < 0.3),
        "N2": tier.eq("T2") & reg.eq("NEUTRAL") & lane.eq("B_LATENT") & (d["v6e_rsi14"] < 50) & (d["step05__sma200_slope_20d"] > 0.005) & (vwap < 0.01),
        "N3": tier.eq("T2") & reg.eq("NEUTRAL") & lane.eq("B_LATENT") & (d["v6e_rsi14"] < 42) & (d["step05__vwap_dist_atr"] < 0.5) & (d["ats_quiet_streak_weeks"] > 7),
        "N4": tier.eq("T2") & reg.eq("NEUTRAL") & lane.eq("B_LATENT") & (d["v6e_rsi_accel"] < -2) & (z < -1) & (d["price_vs_52w_high"] < 0.8),
        "B1": tier.eq("T2") & reg.eq("BULL") & lane.eq("B_LATENT") & (d["v6e_rsi14"] < 50) & (d["v6e_rsi_accel"] < -3) & (z < -0.5),
        "B2": tier.eq("T2") & reg.eq("BULL") & lane.eq("B_LATENT") & (d["v6e_rsi14"] < 52) & (d["step05__sma20_dist"] < 0.02) & (d["step05__sma200_slope_20d"] > 0.003),
        "B3": tier.eq("T2") & reg.eq("BULL") & lane.eq("B_LATENT") & (d["v6e_rsi14"] < 58) & (d["step05__sma200_slope_20d"] > 0.004) & (tstat < -1),
        "P1": tier.eq("T2") & pb & lane.eq("B_LATENT") & (d["v6e_rsi14"] < 52) & (d["step05__sma20_dist"] < 0.015) & (d["step05__sma200_slope_20d"] > 0.003),
        "P2": tier.eq("T2") & pb & lane.eq("B_LATENT") & (d["v6e_rsi14"] < 50) & (d["step05__sma20_dist"] < 0.01) & (d["price_vs_52w_high"] < 0.85),
        "QS1": tier.eq("T2") & reg.eq("NEUTRAL") & lane.eq("B_LATENT") & (d["v6e_rsi14"] < 45) & (d["v6e_atr14"] < 0.2) & (d["ats_quiet_streak_weeks"] > 4),
        "M1": tier.eq("T1") & reg.eq("BULL") & lane.eq("MID") & (d["v6e_rsi_accel"] < -1.5) & (d["step05__ret_20d"] < 0.1) & (d["ats_z_slope_4w"] > 0),
        "T1B1": tier.eq("T1") & reg.eq("BULL") & lane.eq("B_LATENT") & (d["v6e_rsi_accel"] < -3) & (d["v6e_rsi_slope"] < -1) & (d["ats_quiet_streak_weeks"] > 4),
        "T1B2": tier.eq("T1") & reg.eq("BULL") & lane.eq("B_LATENT") & (d["v6e_rsi_accel"] < -1.5) & (d["step05__compression_score"] < 3) & (tstat < -0.5),
        "A1": tier.eq("T1") & reg.eq("NEUTRAL") & lane.eq("A_EXPANDED") & (d["v6e_rsi_accel"] < -1.5) & (d["v6e_rsi_slope"] < 0) & (d["ats_z_slope_4w"] > 0),
        "A2": tier.eq("T2") & reg.eq("NEUTRAL") & lane.eq("A_EXPANDED") & (d["step05__sma20_dist"] < 0.05) & (z < 0.5) & (d["ats_z_slope_4w"] > 1.0),
    }
    return masks


def _ret_stats(ret: pd.Series, win_cut: float = 0.0005) -> Dict[str, float]:
    r = pd.to_numeric(ret, errors="coerce")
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
            "wl_ratio": np.nan,
        }
    wins = int((r > win_cut).sum())
    losses = int((r <= win_cut).sum())
    avg_w = float(r[r > win_cut].mean()) if wins > 0 else np.nan
    avg_l = float(r[r <= win_cut].mean()) if losses > 0 else np.nan
    wl = np.nan
    if np.isfinite(avg_w) and np.isfinite(avg_l) and avg_l != 0:
        wl = abs(avg_w / avg_l)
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
        "wl_ratio": float(wl) if np.isfinite(wl) else np.nan,
    }


def _by_system_independent(d: pd.DataFrame, masks: Dict[str, pd.Series]) -> pd.DataFrame:
    rows: List[Dict[str, float]] = []
    for sid in SYSTEM_ORDER:
        g = d[masks[sid]].copy()
        st = _ret_stats(g["5d_ret"])
        row: Dict[str, float] = {"system_id": sid}
        row.update(st)
        doc = DOC_STATS[sid]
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
    assign = pd.Series([""] * len(d), index=d.index, dtype=object)
    for sid in PRIORITY_ORDER:
        m = masks[sid] & assign.eq("")
        assign.loc[m] = sid
    return assign


def _weekly_calendar(df_union: pd.DataFrame) -> pd.DataFrame:
    x = df_union.copy()
    x["signal_date"] = pd.to_datetime(x["signal_date"], errors="coerce")
    x["week"] = x["signal_date"].dt.strftime("%G-W%V")
    out = (
        x.groupby("week", dropna=False)
        .agg(
            N=("ticker", "size"),
            wr=("5d_ret", lambda s: float((pd.to_numeric(s, errors="coerce") > 0.0005).mean() * 100.0)),
            avg=("5d_ret", lambda s: float(pd.to_numeric(s, errors="coerce").mean() * 100.0)),
            pb=("step04__is_peak_bull", lambda s: int(pd.to_numeric(s, errors="coerce").fillna(0).astype(int).eq(1).sum())),
        )
        .reset_index()
        .sort_values("week")
    )
    return out


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Validate HoneyDew v6e LongElite v2 (15 systems) on research data.")
    ap.add_argument(
        "--input",
        default="research/models/HoneyDew/20260304_08/v6/ema_slope_accel/final_only_ema10_s5_theta025_rsi_deriv_w3/hd_parameter_analysis_live_v6e_annotated.csv",
        type=str,
    )
    ap.add_argument(
        "--out-dir",
        default="research/models/HoneyDew/20260304_08/v6/longelite_v2_15systems_validation_20260308",
        type=str,
    )
    return ap.parse_args()


def main() -> int:
    args = parse_args()
    inp = Path(args.input).expanduser().resolve()
    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    df = pd.read_csv(inp, low_memory=False)
    d = _base_filter(df)

    _to_num(
        d,
        [
            "step05__sma20_dist",
            "step05__sma200_slope_20d",
            "step05__vwap_dist_pct",
            "step05__vwap_dist_atr",
            "step05__ret_20d",
            "step05__step01_history__z_score",
            "step01_history__z_score",
            "step05__compression_score",
            "step05__vol_persist_60d",
            "v6e_rsi14",
            "v6e_rsi_accel",
            "v6e_rsi_slope",
            "v6e_atr14",
            "ats_z_slope_4w",
            "price_vs_52w_high",
            "ats_quiet_streak_weeks",
            "step04__is_peak_bull",
            "5d_ret",
        ],
    )

    d["v6l2_tstat_5bar"] = _calc_tstat_5bar(d)
    masks = _system_masks(d)

    by_sys = _by_system_independent(d, masks)
    by_sys.to_csv(out_dir / "v6_longelite_v2_15systems_independent_stats.csv", index=False)

    hit_df = pd.DataFrame({sid: masks[sid].astype(int) for sid in SYSTEM_ORDER}, index=d.index)
    hit_df["matched_systems"] = hit_df.apply(lambda r: ",".join([sid for sid in SYSTEM_ORDER if int(r[sid]) == 1]), axis=1)
    hit_df["matched_count"] = hit_df[SYSTEM_ORDER].sum(axis=1)

    d_hits = d.copy()
    d_hits["matched_systems"] = hit_df["matched_systems"]
    d_hits["matched_count"] = hit_df["matched_count"]
    union_mask = hit_df["matched_count"].gt(0)
    d_union = d_hits[union_mask].copy()
    d_union.to_csv(out_dir / "v6_longelite_v2_15systems_union_signals.csv", index=False)

    assign = _apply_priority(d, masks)
    d_priority = d_hits[assign.ne("")].copy()
    d_priority["assigned_system"] = assign[assign.ne("")]
    d_priority.to_csv(out_dir / "v6_longelite_v2_15systems_priority_signals.csv", index=False)

    by_assigned = []
    for sid in PRIORITY_ORDER:
        g = d_priority[d_priority["assigned_system"] == sid]
        st = _ret_stats(g["5d_ret"])
        row = {"system_id": sid}
        row.update(st)
        by_assigned.append(row)
    by_assigned_df = pd.DataFrame(by_assigned)
    by_assigned_df.to_csv(out_dir / "v6_longelite_v2_15systems_priority_assigned_stats.csv", index=False)

    weekly = _weekly_calendar(d_union)
    weekly.to_csv(out_dir / "v6_longelite_v2_15systems_weekly_calendar.csv", index=False)

    union_stats = _ret_stats(d_union["5d_ret"])
    pri_stats = _ret_stats(d_priority["5d_ret"])
    ndiff_sum = float(pd.to_numeric(by_sys["dN"], errors="coerce").abs().sum())

    summary = {
        "input_path": str(inp),
        "input_rows": int(len(df)),
        "base_rows_after_prefilters_5d": int(len(d)),
        "prefilter_notes": {
            "direction": "step05__final_direction == LONG",
            "horizon": "5d_ret not null",
            "exclude_sector": "step05__sector != 40",
            "exclude_quality": "step05__quality_score != 10",
            "exclude_phase": "ats_phase_label != SATURATED_HIGH",
        },
        "locked_mapping": {
            "lane_col": "step05__lane_norm",
            "bull_scope": "step04__regime == BULL (includes peak bull rows)",
            "peak_bull_scope": "step04__is_peak_bull == 1",
            "ats_z_col": "step05__step01_history__z_score",
            "vwap_col": "step05__vwap_dist_pct (raw, not abs)",
            "tstat_col": "v6l2_tstat_5bar from t_ret..t_minus_4_ret, ddof=0",
        },
        "independent_systems": {
            "sum_N": int(pd.to_numeric(by_sys["N"], errors="coerce").fillna(0).sum()),
            "sum_abs_N_delta_vs_doc": ndiff_sum,
        },
        "union_combined": union_stats,
        "priority_combined": pri_stats,
        "doc_combined_reference": {
            "N": 147,
            "wr": 88.4,
            "avg": 7.01,
            "avgW": 8.15,
            "avgL": -1.71,
            "maxW": 41.0,
            "maxL": -13.0,
            "wins": 130,
            "losses": 17,
        },
        "doc_delta_union": {
            "dN": int(union_stats["N"]) - 147,
            "dWR": float(union_stats["wr"]) - 88.4 if np.isfinite(union_stats["wr"]) else None,
            "dAVG": float(union_stats["avg"]) - 7.01 if np.isfinite(union_stats["avg"]) else None,
            "dMaxW": float(union_stats["maxW"]) - 41.0 if np.isfinite(union_stats["maxW"]) else None,
            "dMaxL": float(union_stats["maxL"]) - (-13.0) if np.isfinite(union_stats["maxL"]) else None,
            "dWins": int(union_stats["wins"]) - 130,
            "dLosses": int(union_stats["losses"]) - 17,
        },
        "priority_order": PRIORITY_ORDER,
        "output_files": {
            "independent_stats": str(out_dir / "v6_longelite_v2_15systems_independent_stats.csv"),
            "union_signals": str(out_dir / "v6_longelite_v2_15systems_union_signals.csv"),
            "priority_signals": str(out_dir / "v6_longelite_v2_15systems_priority_signals.csv"),
            "priority_assigned_stats": str(out_dir / "v6_longelite_v2_15systems_priority_assigned_stats.csv"),
            "weekly_calendar": str(out_dir / "v6_longelite_v2_15systems_weekly_calendar.csv"),
        },
    }
    (out_dir / "v6_longelite_v2_15systems_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print(f"[v6-longelite-v2] base={len(d)} union={union_stats['N']} priority={pri_stats['N']}")
    print(
        f"[v6-longelite-v2] union WR={union_stats['wr']:.2f}% avg={union_stats['avg']:.2f}% "
        f"maxW={union_stats['maxW']:.2f}% maxL={union_stats['maxL']:.2f}%"
    )
    print(f"[v6-longelite-v2] outputs -> {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

