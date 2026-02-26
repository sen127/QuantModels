#!/usr/bin/env python3
"""Build a consolidated HoneyDew backtest ledger across heterogeneous run artifacts.

Outputs under HoneyDew/data/backtests/reports:
- consolidated_backtest_ledger.csv
- consolidated_backtest_ledger.parquet
- consolidated_param_effects.csv
- parameter_sensitivity_summary.csv
- consolidated_registry_with_run_metrics.csv
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
BACKTESTS = ROOT / "HoneyDew/data/backtests"
STEP100 = BACKTESTS / "step100"
MATURITY = BACKTESTS / "maturity"
REGISTRY = BACKTESTS / "strategy_registry/best_outcomes_log.parquet"
REPORTS = BACKTESTS / "reports"


RUN_TS_PATTERN = re.compile(r"^(\d{8}_\d{6})(?:_([0-9a-f]{6}))?$")


def _safe_read_parquet(path: Path) -> Optional[pd.DataFrame]:
    if not path.exists():
        return None
    try:
        return pd.read_parquet(path)
    except Exception:
        return None


def _safe_read_csv(path: Path) -> Optional[pd.DataFrame]:
    if not path.exists():
        return None
    try:
        return pd.read_csv(path)
    except Exception:
        return None


def _run_meta_from_name(name: str) -> Dict[str, object]:
    m = RUN_TS_PATTERN.match(name)
    out: Dict[str, object] = {
        "run_id": name,
        "run_family": "unknown",
        "run_ts": pd.NaT,
        "run_hash": None,
    }
    if m:
        out["run_ts"] = pd.to_datetime(m.group(1), format="%Y%m%d_%H%M%S", errors="coerce")
        out["run_hash"] = m.group(2)
    if name.startswith("research_run_v3"):
        out["run_family"] = "matrix_v3"
    elif name.startswith("research_run_"):
        out["run_family"] = "legacy_research"
    elif (STEP100 / name / "step100_summary_by_day.parquet").exists():
        out["run_family"] = "gate_eval_v1"
    elif (STEP100 / name / "summary_daily.csv").exists():
        out["run_family"] = "gamma_gate_intraday"
    return out


def _best_param_row(df: pd.DataFrame, score_col: str) -> Dict[str, object]:
    if df.empty or score_col not in df.columns:
        return {}
    x = df.copy()
    x[score_col] = pd.to_numeric(x[score_col], errors="coerce")
    x = x.dropna(subset=[score_col])
    if x.empty:
        return {}
    row = x.sort_values(score_col, ascending=False).iloc[0].to_dict()
    return {f"best_{k}": v for k, v in row.items()}


def _summarize_step100_run(run_dir: Path) -> Dict[str, object]:
    meta = _run_meta_from_name(run_dir.name)
    row: Dict[str, object] = {
        **meta,
        "source_dir": str(run_dir),
        "has_param_sweep": False,
        "n_rows": np.nan,
        "n_days": np.nan,
        "win_rate": np.nan,
        "mean_ret": np.nan,
        "median_ret": np.nan,
        "total_pnl_dollars": np.nan,
        "account_return": np.nan,
        "fee_rate": np.nan,
        "z_win_rate": np.nan,
        "z_mean_ret": np.nan,
        "quality_score": np.nan,
        "artifact_signature": None,
    }

    # Family 1: gate_eval_v1
    by_day = _safe_read_parquet(run_dir / "step100_summary_by_day.parquet")
    by_day_action = _safe_read_parquet(run_dir / "step100_summary_by_day_actionable.parquet")
    eval_rows = _safe_read_parquet(run_dir / "step100_eval_rows.parquet")

    if by_day is not None:
        row["artifact_signature"] = "step100_summary_by_day"
        if len(by_day):
            row["n_days"] = int(len(by_day))
            if "n" in by_day.columns:
                row["n_rows"] = int(pd.to_numeric(by_day["n"], errors="coerce").fillna(0).sum())
            if "avg_pnl_1d" in by_day.columns:
                r = pd.to_numeric(by_day["avg_pnl_1d"], errors="coerce")
                row["mean_ret"] = float(r.mean())
                row["median_ret"] = float(r.median())
            if "accuracy_1d" in by_day.columns:
                row["win_rate"] = float(pd.to_numeric(by_day["accuracy_1d"], errors="coerce").mean())

        if by_day_action is not None and len(by_day_action):
            # Prefer actionable performance when available.
            if "n" in by_day_action.columns:
                row["n_rows"] = int(pd.to_numeric(by_day_action["n"], errors="coerce").fillna(0).sum())
            if "avg_ret_1d_adj" in by_day_action.columns:
                r = pd.to_numeric(by_day_action["avg_ret_1d_adj"], errors="coerce")
                row["mean_ret"] = float(r.mean())
                row["median_ret"] = float(r.median())
            if "accuracy_1d" in by_day_action.columns:
                row["win_rate"] = float(pd.to_numeric(by_day_action["accuracy_1d"], errors="coerce").mean())

        if eval_rows is not None and "pnl_1d" in eval_rows.columns:
            pnl = pd.to_numeric(eval_rows["pnl_1d"], errors="coerce")
            pnl = pnl.dropna()
            if len(pnl):
                if pd.isna(row["mean_ret"]):
                    row["mean_ret"] = float(pnl.mean())
                if pd.isna(row["median_ret"]):
                    row["median_ret"] = float(pnl.median())
                if pd.isna(row["win_rate"]):
                    row["win_rate"] = float((pnl > 0).mean())

    # Family 2: gamma_gate_intraday
    daily = _safe_read_csv(run_dir / "summary_daily.csv")
    trades = _safe_read_parquet(run_dir / "step100_trades.parquet")
    if daily is not None and len(daily):
        row["artifact_signature"] = "summary_daily"
        row["n_days"] = int(len(daily))
        if "trades" in daily.columns:
            row["n_rows"] = int(pd.to_numeric(daily["trades"], errors="coerce").fillna(0).sum())
        if "net_ret" in daily.columns:
            ret = pd.to_numeric(daily["net_ret"], errors="coerce")
            row["mean_ret"] = float(ret.mean())
            row["median_ret"] = float(ret.median())
        if "win_rate" in daily.columns:
            row["win_rate"] = float(pd.to_numeric(daily["win_rate"], errors="coerce").mean())
        if "pnl_dollars" in daily.columns:
            row["total_pnl_dollars"] = float(pd.to_numeric(daily["pnl_dollars"], errors="coerce").sum())
        if "account_ret" in daily.columns:
            row["account_return"] = float(pd.to_numeric(daily["account_ret"], errors="coerce").sum())

    if trades is not None and len(trades):
        if pd.isna(row["n_rows"]):
            row["n_rows"] = int(len(trades))
        if "pnl_net" in trades.columns and pd.isna(row["win_rate"]):
            pnl = pd.to_numeric(trades["pnl_net"], errors="coerce").dropna()
            if len(pnl):
                row["win_rate"] = float((pnl > 0).mean())
        if "fee_rate" in trades.columns:
            fee = pd.to_numeric(trades["fee_rate"], errors="coerce").dropna()
            if len(fee):
                row["fee_rate"] = float(fee.iloc[0])

    # Family 3: matrix_v3 / legacy research
    panel_v3 = _safe_read_parquet(run_dir / "panel_signals_v3.parquet")
    if panel_v3 is not None and len(panel_v3):
        row["artifact_signature"] = "panel_signals_v3"
        row["n_rows"] = int(len(panel_v3))
        if "signal_date" in panel_v3.columns:
            row["n_days"] = int(pd.to_datetime(panel_v3["signal_date"], errors="coerce").dt.date.nunique())
        if "net_ret_2d" in panel_v3.columns:
            ret = pd.to_numeric(panel_v3["net_ret_2d"], errors="coerce").dropna()
            if len(ret):
                row["mean_ret"] = float(ret.mean())
                row["median_ret"] = float(ret.median())
                row["win_rate"] = float((ret > 0).mean())

    eq_curve = _safe_read_csv(run_dir / "summary_portfolio_50k_10k.csv")
    if eq_curve is not None and len(eq_curve):
        row["artifact_signature"] = "summary_portfolio_50k_10k"
        if "date" in eq_curve.columns:
            row["n_days"] = int(pd.to_datetime(eq_curve["date"], errors="coerce").dt.date.nunique())
        if "equity" in eq_curve.columns:
            eq = pd.to_numeric(eq_curve["equity"], errors="coerce").dropna()
            if len(eq) >= 2:
                row["account_return"] = float(eq.iloc[-1] / eq.iloc[0] - 1.0)
                row["mean_ret"] = float(eq.pct_change().dropna().mean())
                row["median_ret"] = float(eq.pct_change().dropna().median())

    # Parameter sweeps
    sweep = _safe_read_csv(run_dir / "param_sweep_fee_aware.csv")
    if sweep is not None and len(sweep):
        row["has_param_sweep"] = True
        row.update(_best_param_row(sweep, "net_mean"))
    sweep_d = _safe_read_csv(run_dir / "param_sweep_fee_aware_dedup.csv")
    if sweep_d is not None and len(sweep_d):
        row["has_param_sweep"] = True
        row.update(_best_param_row(sweep_d, "net"))

    return row


def _collect_param_effects(run_dir: Path) -> pd.DataFrame:
    frames: List[pd.DataFrame] = []
    run_id = run_dir.name

    sweep = _safe_read_csv(run_dir / "param_sweep_fee_aware.csv")
    if sweep is not None and len(sweep):
        x = sweep.copy()
        x["run_id"] = run_id
        x["sweep_type"] = "fee_aware"
        x["score"] = pd.to_numeric(x.get("net_mean"), errors="coerce")
        # Weight columns in this format
        for c in ["trend_w", "gamma_w", "flow_w", "pocket_w", "clearance_w", "th", "n"]:
            if c in x.columns:
                x[c] = pd.to_numeric(x[c], errors="coerce")
        frames.append(x)

    sweep_d = _safe_read_csv(run_dir / "param_sweep_fee_aware_dedup.csv")
    if sweep_d is not None and len(sweep_d):
        y = sweep_d.copy()
        y["run_id"] = run_id
        y["sweep_type"] = "fee_aware_dedup"
        y["score"] = pd.to_numeric(y.get("net"), errors="coerce")
        rename = {"tw": "trend_w", "gw": "gamma_w", "fw": "flow_w", "pw": "pocket_w", "cw": "clearance_w"}
        y = y.rename(columns=rename)
        for c in ["trend_w", "gamma_w", "flow_w", "pocket_w", "clearance_w", "th", "n"]:
            if c in y.columns:
                y[c] = pd.to_numeric(y[c], errors="coerce")
        frames.append(y)

    if not frames:
        return pd.DataFrame()

    out = pd.concat(frames, ignore_index=True)
    out["score_z_within_run"] = out.groupby(["run_id", "sweep_type"])["score"].transform(
        lambda s: (s - s.mean()) / s.std(ddof=0) if s.std(ddof=0) not in [0, np.nan] else np.nan
    )
    return out


def _summarize_maturity_conclusive() -> pd.DataFrame:
    rows: List[Dict[str, object]] = []
    for conclusive_dir in sorted(MATURITY.glob("conclusive_*")):
        if not conclusive_dir.is_dir():
            continue
        for analysis_dir in sorted(conclusive_dir.glob("analysis_*")):
            if not analysis_dir.is_dir():
                continue
            row: Dict[str, object] = {
                "run_id": f"{conclusive_dir.name}:{analysis_dir.name}",
                "run_family": "maturity_conclusive",
                "run_ts": pd.NaT,
                "run_hash": None,
                "source_dir": str(analysis_dir),
                "variant": analysis_dir.name,
                "n_rows": np.nan,
                "n_days": np.nan,
                "win_rate": np.nan,
                "mean_ret": np.nan,
                "median_ret": np.nan,
                "total_pnl_dollars": np.nan,
                "account_return": np.nan,
                "fee_rate": np.nan,
                "has_param_sweep": False,
                "artifact_signature": "maturity_meta+hold_horizon",
                "z_win_rate": np.nan,
                "z_mean_ret": np.nan,
                "quality_score": np.nan,
            }
            meta = analysis_dir / "meta_summary.json"
            if meta.exists():
                try:
                    m = json.loads(meta.read_text())
                    row["n_rows"] = m.get("panel_rows", np.nan)
                    row["fee_rate"] = m.get("fee_assumption", np.nan)
                except Exception:
                    pass

            horizon = _safe_read_csv(analysis_dir / "hold_horizon_summary.csv")
            if horizon is not None and len(horizon):
                horizon["hold_days"] = pd.to_numeric(horizon["hold_days"], errors="coerce")
                horizon["win_rate"] = pd.to_numeric(horizon["win_rate"], errors="coerce")
                horizon["mean"] = pd.to_numeric(horizon["mean"], errors="coerce")
                horizon["median"] = pd.to_numeric(horizon["median"], errors="coerce")
                # Prefer day 10 if available; fallback to max win rate day.
                day10 = horizon[horizon["hold_days"] == 10]
                hrow = day10.iloc[0] if not day10.empty else horizon.sort_values("win_rate", ascending=False).iloc[0]
                row["win_rate"] = float(hrow.get("win_rate", np.nan))
                row["mean_ret"] = float(hrow.get("mean", np.nan))
                row["median_ret"] = float(hrow.get("median", np.nan))
            rows.append(row)

    return pd.DataFrame(rows)


def _compute_quality_scores(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    # z-score within family so we compare like-for-like runs.
    out["z_win_rate"] = out.groupby("run_family")["win_rate"].transform(
        lambda s: (s - s.mean()) / s.std(ddof=0) if s.std(ddof=0) not in [0, np.nan] else np.nan
    )
    out["z_mean_ret"] = out.groupby("run_family")["mean_ret"].transform(
        lambda s: (s - s.mean()) / s.std(ddof=0) if s.std(ddof=0) not in [0, np.nan] else np.nan
    )
    # Sample-size penalty: use log(1+n_rows), normalized within family.
    out["size_score"] = np.log1p(pd.to_numeric(out["n_rows"], errors="coerce").fillna(0.0))
    out["z_size"] = out.groupby("run_family")["size_score"].transform(
        lambda s: (s - s.mean()) / s.std(ddof=0) if s.std(ddof=0) not in [0, np.nan] else np.nan
    )
    out["quality_score"] = 0.45 * out["z_win_rate"].fillna(0) + 0.45 * out["z_mean_ret"].fillna(0) + 0.10 * out["z_size"].fillna(0)
    return out


def _parameter_sensitivity(param_df: pd.DataFrame) -> pd.DataFrame:
    if param_df.empty:
        return pd.DataFrame(
            columns=["run_id", "sweep_type", "parameter", "corr_with_score", "cov_with_score", "var_parameter", "n"]
        )
    rows: List[Dict[str, object]] = []
    pcols = ["trend_w", "gamma_w", "flow_w", "pocket_w", "clearance_w", "th", "n"]
    for (run_id, sweep_type), g in param_df.groupby(["run_id", "sweep_type"], dropna=False):
        score = pd.to_numeric(g["score"], errors="coerce")
        for p in pcols:
            if p not in g.columns:
                continue
            x = pd.to_numeric(g[p], errors="coerce")
            m = score.notna() & x.notna()
            if int(m.sum()) < 3:
                continue
            xs = x[m]
            ys = score[m]
            rows.append(
                {
                    "run_id": run_id,
                    "sweep_type": sweep_type,
                    "parameter": p,
                    "corr_with_score": float(xs.corr(ys)),
                    "cov_with_score": float(np.cov(xs, ys, ddof=0)[0, 1]),
                    "var_parameter": float(np.var(xs, ddof=0)),
                    "n": int(m.sum()),
                }
            )
    return pd.DataFrame(rows)


def main() -> int:
    REPORTS.mkdir(parents=True, exist_ok=True)

    run_rows: List[Dict[str, object]] = []
    param_frames: List[pd.DataFrame] = []

    for run_dir in sorted(STEP100.iterdir()):
        if not run_dir.is_dir():
            continue
        run_rows.append(_summarize_step100_run(run_dir))
        p = _collect_param_effects(run_dir)
        if not p.empty:
            param_frames.append(p)

    step100_df = pd.DataFrame(run_rows)
    maturity_df = _summarize_maturity_conclusive()

    ledger = pd.concat([step100_df, maturity_df], ignore_index=True, sort=False)
    if not ledger.empty:
        ledger = _compute_quality_scores(ledger)
        ledger = ledger.sort_values(["run_family", "quality_score"], ascending=[True, False], na_position="last")

    param_df = pd.concat(param_frames, ignore_index=True) if param_frames else pd.DataFrame()
    sens_df = _parameter_sensitivity(param_df)

    ledger_csv = REPORTS / "consolidated_backtest_ledger.csv"
    ledger_pq = REPORTS / "consolidated_backtest_ledger.parquet"
    param_csv = REPORTS / "consolidated_param_effects.csv"
    sens_csv = REPORTS / "parameter_sensitivity_summary.csv"

    ledger.to_csv(ledger_csv, index=False)
    ledger.to_parquet(ledger_pq, index=False)
    if not param_df.empty:
        param_df.to_csv(param_csv, index=False)
    else:
        pd.DataFrame().to_csv(param_csv, index=False)
    sens_df.to_csv(sens_csv, index=False)

    if REGISTRY.exists():
        reg = pd.read_parquet(REGISTRY)
        # Join run-level quality metrics into registry for easier strategy-to-run diagnostics.
        join_cols = ["run_id", "run_family", "quality_score", "win_rate", "mean_ret", "n_rows"]
        merged = reg.merge(
            ledger[join_cols].drop_duplicates(subset=["run_id"]),
            on="run_id",
            how="left",
            suffixes=("_strategy", "_run"),
        )
        merged.to_csv(REPORTS / "consolidated_registry_with_run_metrics.csv", index=False)

    print(f"Wrote: {ledger_csv}")
    print(f"Wrote: {ledger_pq}")
    print(f"Wrote: {param_csv}")
    print(f"Wrote: {sens_csv}")
    print(f"Total ledger rows: {len(ledger)}")
    print(f"Total parameter rows: {len(param_df)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
