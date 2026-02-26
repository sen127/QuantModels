#!/usr/bin/env python3
"""Diagnose gamma data coverage and failure reasons across layers.

Checks:
1) reason counts from maturity panel
2) no_snapshot / core_missing decomposition at Step99 layer
3) raw JSON presence across intraday snapshots
4) processed options presence across intraday snapshots
5) core-field missing patterns for rows present in Step99 snap

Outputs CSVs into --out-dir.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Dict, Optional, Tuple

import numpy as np
import pandas as pd


def safe_float(x):
    try:
        v = float(x)
        return v if np.isfinite(v) else np.nan
    except Exception:
        return np.nan


def diagnose(
    panel_path: Path,
    step99_root: Path,
    raw_root: Path,
    processed_root: Path,
    out_dir: Path,
    enforce_thresholds: bool = False,
    max_missing_from_step98_rate: float = 0.0,
    max_core_null_rate: float = 0.05,
    max_ticker_missing_rate: float = 0.02,
    max_spot_missing_rate: float = 0.02,
    min_eligible_rate: Optional[float] = None,
    baseline_reason_counts_csv: Optional[Path] = None,
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)

    df = pd.read_parquet(panel_path)
    if "gamma_eligibility_reason_signal" not in df.columns:
        raise ValueError("Missing column gamma_eligibility_reason_signal in panel")
    if "signal_date" not in df.columns or "ticker" not in df.columns:
        raise ValueError("Panel must include signal_date and ticker")

    df["reason"] = df["gamma_eligibility_reason_signal"].fillna("NA")

    reason_counts = df["reason"].value_counts().rename_axis("reason").reset_index(name="count")
    reason_counts["pct"] = reason_counts["count"] / len(df)
    reason_counts.to_csv(out_dir / "reason_counts.csv", index=False)

    focus_reasons = {
        "no_snapshot",
        "core_missing",
        "no_step99_dir",
        "no_step99_snap",
        "ticker_missing_in_snap",
        "core_columns_missing",
        "core_null",
    }
    focus = df[df["reason"].isin(focus_reasons)].copy()

    step99_cache: Dict[str, Tuple[Path | None, pd.DataFrame | None]] = {}
    processed_files_cache: Dict[str, list[Path]] = {}
    raw_dirs_cache: Dict[str, list[Path]] = {}
    processed_ticker_cache: Dict[tuple[str, str], tuple[bool, int]] = {}

    rows = []
    for _, r in focus.iterrows():
        date_str = str(pd.to_datetime(r["signal_date"]).date())
        ticker = str(r["ticker"]).upper().strip()
        reason = str(r["reason"])

        rec = {"signal_date": date_str, "ticker": ticker, "reason": reason}

        if date_str not in step99_cache:
            day_dir = step99_root / date_str
            if day_dir.exists():
                snaps = sorted(day_dir.glob("snap_*.parquet"))
                if snaps:
                    snap_path = snaps[-1]
                    try:
                        snap_df = pd.read_parquet(snap_path)
                        if "ticker" in snap_df.columns:
                            snap_df["ticker_norm"] = snap_df["ticker"].astype(str).str.upper().str.strip()
                        step99_cache[date_str] = (snap_path, snap_df)
                    except Exception:
                        step99_cache[date_str] = (snap_path, None)
                else:
                    step99_cache[date_str] = (None, None)
            else:
                step99_cache[date_str] = (None, None)

        snap_path, snap_df = step99_cache[date_str]
        rec["step99_snap_exists"] = snap_path is not None
        rec["step99_snap_path"] = str(snap_path) if snap_path else ""

        ticker_in_snap = False
        step99_core_valid = np.nan

        if snap_df is not None and "ticker_norm" in snap_df.columns:
            s = snap_df[snap_df["ticker_norm"] == ticker]
            ticker_in_snap = not s.empty
            if ticker_in_snap:
                g = s.iloc[0]
                net = safe_float(g.get("net_gex"))
                cw = safe_float(g.get("call_wall_strength"))
                pw = safe_float(g.get("put_wall_strength"))
                regime = str(g.get("gamma_regime", "")).strip().upper()
                reg_ok = regime not in {"", "NAN", "NONE", "MISSING", "NULL"}
                step99_core_valid = bool(np.isfinite(net) and np.isfinite(cw) and np.isfinite(pw) and reg_ok)
                rec["net_gex"] = net
                rec["call_wall_strength"] = cw
                rec["put_wall_strength"] = pw
                rec["gamma_regime"] = regime

        rec["ticker_in_step99_snap"] = ticker_in_snap
        rec["step99_core_valid"] = step99_core_valid

        if date_str not in processed_files_cache:
            pday = processed_root / date_str
            processed_files_cache[date_str] = sorted(pday.glob(f"options_{date_str}_*.parquet")) if pday.exists() else []
        pfiles = processed_files_cache[date_str]
        rec["processed_date_has_files"] = len(pfiles) > 0

        key = (date_str, ticker)
        if key not in processed_ticker_cache:
            found = False
            nrows = 0
            for pf in pfiles:
                try:
                    pdf = pd.read_parquet(pf, columns=["ticker"])
                    mask = pdf["ticker"].astype(str).str.upper().str.strip() == ticker
                    c = int(mask.sum())
                    if c > 0:
                        found = True
                        nrows += c
                except Exception:
                    continue
            processed_ticker_cache[key] = (found, nrows)
        found, nrows = processed_ticker_cache[key]
        rec["ticker_in_processed_any_snapshot"] = found
        rec["processed_ticker_rows_total"] = nrows

        if date_str not in raw_dirs_cache:
            rday = raw_root / date_str
            raw_dirs_cache[date_str] = sorted([d for d in rday.iterdir() if d.is_dir()]) if rday.exists() else []

        raw_found = False
        raw_path = ""
        for hhmm_dir in raw_dirs_cache[date_str][::-1]:
            for name in (f"chain_{ticker}.json", f"{ticker}.json"):
                f = hhmm_dir / name
                if f.exists():
                    raw_found = True
                    raw_path = str(f)
                    break
            if raw_found:
                break

        rec["raw_json_exists_any_snapshot"] = raw_found
        rec["raw_json_path"] = raw_path

        if not rec["step99_snap_exists"]:
            rec["layer_cause"] = "step99_missing_snapshot_date"
        elif not rec["ticker_in_step99_snap"]:
            rec["layer_cause"] = "step99_ticker_not_in_snapshot"
        elif reason in {"core_missing", "core_null"} and rec["step99_core_valid"] is False:
            rec["layer_cause"] = "step99_core_fields_missing"
        elif reason in {"no_snapshot", "ticker_missing_in_snap"} and rec["ticker_in_step99_snap"]:
            rec["layer_cause"] = "panel_label_mismatch"
        else:
            rec["layer_cause"] = "other"

        rows.append(rec)

    layer_df = pd.DataFrame(rows)
    expected_layer_cols = [
        "signal_date",
        "ticker",
        "reason",
        "step99_snap_exists",
        "step99_snap_path",
        "ticker_in_step99_snap",
        "step99_core_valid",
        "net_gex",
        "call_wall_strength",
        "put_wall_strength",
        "gamma_regime",
        "processed_date_has_files",
        "ticker_in_processed_any_snapshot",
        "processed_ticker_rows_total",
        "raw_json_exists_any_snapshot",
        "raw_json_path",
        "layer_cause",
    ]
    for col in expected_layer_cols:
        if col not in layer_df.columns:
            layer_df[col] = np.nan
    layer_df = layer_df[expected_layer_cols]
    layer_df.to_csv(out_dir / "step99_layer_diagnostics.csv", index=False)

    cross = pd.crosstab(layer_df["reason"], layer_df["layer_cause"]) if len(layer_df) else pd.DataFrame()
    cross.to_csv(out_dir / "reason_x_layer_crosstab.csv")

    cm = layer_df[
        (layer_df["reason"].isin(["core_missing", "core_null", "core_columns_missing"]))
        & (layer_df["ticker_in_step99_snap"] == True)
    ].copy()
    miss_rows = []
    for _, r in cm.iterrows():
        missing = []
        if not np.isfinite(safe_float(r.get("net_gex"))):
            missing.append("net_gex")
        if not np.isfinite(safe_float(r.get("call_wall_strength"))):
            missing.append("call_wall_strength")
        if not np.isfinite(safe_float(r.get("put_wall_strength"))):
            missing.append("put_wall_strength")
        regime = str(r.get("gamma_regime", "")).strip().upper()
        if regime in {"", "NAN", "NONE", "MISSING", "NULL"}:
            missing.append("gamma_regime")
        miss_rows.append(
            {
                "signal_date": r["signal_date"],
                "ticker": r["ticker"],
                "missing_fields": "|".join(missing),
            }
        )

    miss_df = pd.DataFrame(miss_rows)
    miss_df.to_csv(out_dir / "core_missing_step99_missing_fields.csv", index=False)

    reason_count_map = dict(zip(reason_counts["reason"], reason_counts["count"]))
    total = float(len(df))

    missing_from_step98_rate = float(reason_count_map.get("missing_from_step98", 0)) / total if total else 0.0
    core_null_count = (
        float(reason_count_map.get("core_null", 0))
        + float(reason_count_map.get("core_missing", 0))
        + float(reason_count_map.get("core_columns_missing", 0))
    )
    core_null_rate = core_null_count / total if total else 0.0
    ticker_missing_rate = float(reason_count_map.get("ticker_missing_in_snap", 0)) / total if total else 0.0
    spot_missing_rate = float(reason_count_map.get("spot_missing", 0)) / total if total else 0.0
    eligible_rate = float(reason_count_map.get("eligible", 0)) / total if total else 0.0

    baseline_eligible_rate = np.nan
    if baseline_reason_counts_csv is not None and baseline_reason_counts_csv.exists():
        try:
            base = pd.read_csv(baseline_reason_counts_csv)
            if {"reason", "count"}.issubset(set(base.columns)):
                base_total = float(base["count"].sum())
                base_eligible = float(base.loc[base["reason"] == "eligible", "count"].sum())
                baseline_eligible_rate = base_eligible / base_total if base_total else np.nan
            elif {"reason", "pct"}.issubset(set(base.columns)):
                rows_eligible = base.loc[base["reason"] == "eligible", "pct"]
                baseline_eligible_rate = float(rows_eligible.iloc[0]) if len(rows_eligible) else np.nan
        except Exception:
            baseline_eligible_rate = np.nan

    threshold_rows = [
        {
            "metric": "missing_from_step98_rate",
            "value": missing_from_step98_rate,
            "threshold": max_missing_from_step98_rate,
            "pass": missing_from_step98_rate <= max_missing_from_step98_rate,
        },
        {
            "metric": "core_null_rate",
            "value": core_null_rate,
            "threshold": max_core_null_rate,
            "pass": core_null_rate <= max_core_null_rate,
        },
        {
            "metric": "ticker_missing_in_snap_rate",
            "value": ticker_missing_rate,
            "threshold": max_ticker_missing_rate,
            "pass": ticker_missing_rate <= max_ticker_missing_rate,
        },
        {
            "metric": "spot_missing_rate",
            "value": spot_missing_rate,
            "threshold": max_spot_missing_rate,
            "pass": spot_missing_rate <= max_spot_missing_rate,
        },
    ]
    if min_eligible_rate is not None:
        threshold_rows.append(
            {
                "metric": "eligible_rate_vs_min",
                "value": eligible_rate,
                "threshold": float(min_eligible_rate),
                "pass": eligible_rate >= float(min_eligible_rate),
            }
        )
    if np.isfinite(baseline_eligible_rate):
        threshold_rows.append(
            {
                "metric": "eligible_rate_vs_baseline",
                "value": eligible_rate,
                "threshold": float(baseline_eligible_rate),
                "pass": eligible_rate >= float(baseline_eligible_rate),
            }
        )

    thresholds_df = pd.DataFrame(threshold_rows)
    thresholds_df.to_csv(out_dir / "coverage_thresholds.csv", index=False)

    print("Reason counts:")
    print(reason_counts.to_string(index=False))
    print("\nLayer cause counts:")
    print(layer_df["layer_cause"].value_counts().to_string())
    print("\nReason x layer:")
    if not cross.empty:
        print(cross.to_string())
    else:
        print("(empty)")
    if len(layer_df):
        print("\nUpstream availability on focus rows:")
        print("raw_json_exists_any_snapshot rate =", float(layer_df["raw_json_exists_any_snapshot"].mean()))
        print("ticker_in_processed_any_snapshot rate =", float(layer_df["ticker_in_processed_any_snapshot"].mean()))

    print("\nCoverage threshold checks:")
    print(thresholds_df.to_string(index=False))

    print("\nWrote diagnostics to", out_dir)

    if enforce_thresholds:
        failed = thresholds_df[~thresholds_df["pass"]]
        if not failed.empty:
            failed_metrics = ", ".join(failed["metric"].astype(str).tolist())
            raise SystemExit(f"Coverage threshold check failed: {failed_metrics}")


def parse_args():
    ap = argparse.ArgumentParser(description="Diagnose gamma data gaps across Step99/raw/processed layers")
    ap.add_argument("--panel", required=True, help="Path to maturity panel parquet")
    ap.add_argument(
        "--step99-root",
        default="/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/data/gates/step99",
        help="Step99 gates root",
    )
    ap.add_argument(
        "--raw-root",
        default="/Users/bhimmishra/code_with_bhim/QuantModels/market_data/raw/options/alphavantage",
        help="Raw options root",
    )
    ap.add_argument(
        "--processed-root",
        default="/Users/bhimmishra/code_with_bhim/QuantModels/market_data/processed/options/alphavantage",
        help="Processed options root",
    )
    ap.add_argument(
        "--out-dir",
        default="/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/data/backtests/reports/phase_6m/diagnostics_gamma_coverage",
        help="Output directory for diagnostics CSV",
    )
    ap.add_argument(
        "--enforce-thresholds",
        action="store_true",
        help="Fail with non-zero exit if any coverage threshold is violated",
    )
    ap.add_argument(
        "--max-missing-from-step98-rate",
        type=float,
        default=0.0,
        help="Maximum allowed missing_from_step98 rate",
    )
    ap.add_argument(
        "--max-core-null-rate",
        type=float,
        default=0.05,
        help="Maximum allowed core_null/core_missing/core_columns_missing combined rate",
    )
    ap.add_argument(
        "--max-ticker-missing-rate",
        type=float,
        default=0.02,
        help="Maximum allowed ticker_missing_in_snap rate",
    )
    ap.add_argument(
        "--max-spot-missing-rate",
        type=float,
        default=0.02,
        help="Maximum allowed spot_missing rate",
    )
    ap.add_argument(
        "--min-eligible-rate",
        type=float,
        default=None,
        help="Minimum eligible rate required for pass/fail checks",
    )
    ap.add_argument(
        "--baseline-reason-counts-csv",
        default=None,
        help="Optional prior reason_counts.csv to enforce non-decreasing eligible rate",
    )
    return ap.parse_args()


if __name__ == "__main__":
    a = parse_args()
    diagnose(
        panel_path=Path(a.panel),
        step99_root=Path(a.step99_root),
        raw_root=Path(a.raw_root),
        processed_root=Path(a.processed_root),
        out_dir=Path(a.out_dir),
        enforce_thresholds=bool(a.enforce_thresholds),
        max_missing_from_step98_rate=float(a.max_missing_from_step98_rate),
        max_core_null_rate=float(a.max_core_null_rate),
        max_ticker_missing_rate=float(a.max_ticker_missing_rate),
        max_spot_missing_rate=float(a.max_spot_missing_rate),
        min_eligible_rate=(float(a.min_eligible_rate) if a.min_eligible_rate is not None else None),
        baseline_reason_counts_csv=(Path(a.baseline_reason_counts_csv) if a.baseline_reason_counts_csv else None),
    )
