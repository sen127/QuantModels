#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

import numpy as np
import pandas as pd

# Ensure repo-root imports work when script is executed directly.
_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

try:
    from utilities.data_access.ohlcv_daily import get_ohlcv_daily
except Exception:
    get_ohlcv_daily = None


def _resolve_path(path_like: str, repo_root: Path) -> Path:
    p = Path(str(path_like)).expanduser()
    if not p.is_absolute():
        p = (repo_root / p).resolve()
    return p


def _norm_direction(value: object) -> str:
    s = str(value or "").strip().upper()
    if s in {"LONG", "L", "BUY"}:
        return "LONG"
    if s in {"SHORT", "S", "SELL"}:
        return "SHORT"
    return ""


def _signed_ret(frame: pd.DataFrame, horizon: int) -> pd.Series:
    col = f"{horizon}d_ret"
    raw = pd.to_numeric(frame[col], errors="coerce")
    signed = raw.copy()
    signed[frame["v6r_direction"].eq("SHORT")] = -raw[frame["v6r_direction"].eq("SHORT")]
    return signed


def _perf_payload(frame: pd.DataFrame) -> dict[str, Any]:
    payload: dict[str, Any] = {"rows": int(len(frame))}
    if frame.empty:
        return payload
    for h in [4, 5, 10]:
        s = _signed_ret(frame, h).dropna()
        payload[f"n_{h}d"] = int(len(s))
        payload[f"win_{h}d_pct"] = float((s > 0).mean() * 100.0) if len(s) else None
        payload[f"avg_{h}d_pct"] = float(s.mean() * 100.0) if len(s) else None
        payload[f"max_win_{h}d_pct"] = float(s.max() * 100.0) if len(s) else None
        payload[f"max_loss_{h}d_pct"] = float(s.min() * 100.0) if len(s) else None
    return payload


def _compute_response_table(
    signal_df: pd.DataFrame,
    *,
    atr_window: int,
    source_order: list[str],
) -> pd.DataFrame:
    if get_ohlcv_daily is None:
        raise RuntimeError("OHLCV accessor unavailable: utilities.data_access.ohlcv_daily.get_ohlcv_daily")

    px = signal_df[["ticker", "signal_date"]].copy()
    px["ticker"] = px["ticker"].astype(str).str.upper().str.strip()
    px["signal_date"] = pd.to_datetime(px["signal_date"], errors="coerce").dt.normalize()
    px = px[px["ticker"].ne("") & px["signal_date"].notna()].copy()
    px = px.drop_duplicates(["ticker", "signal_date"], keep="last")
    if px.empty:
        return pd.DataFrame(
            columns=[
                "ticker",
                "signal_date",
                "v6r_clv",
                "v6r_drift3",
                f"v6r_atr{int(atr_window)}",
            ]
        )

    tickers = sorted(px["ticker"].unique().tolist())
    min_sig = pd.to_datetime(px["signal_date"], errors="coerce").dropna().min()
    max_sig = pd.to_datetime(px["signal_date"], errors="coerce").dropna().max()
    if pd.isna(min_sig) or pd.isna(max_sig):
        return pd.DataFrame(
            columns=[
                "ticker",
                "signal_date",
                "v6r_clv",
                "v6r_drift3",
                f"v6r_atr{int(atr_window)}",
            ]
        )

    preload = int(max(atr_window, 10) + 10)
    start_fetch = (min_sig - pd.tseries.offsets.BDay(preload)).date()
    end_fetch = max_sig.date()

    bars = get_ohlcv_daily(
        tickers=tickers,
        start_date=start_fetch,
        end_date=end_fetch,
        provider_preference=None,
        source_order_override=source_order,
        allow_db_writes=False,
    )
    if bars is None or bars.empty:
        return pd.DataFrame(
            columns=[
                "ticker",
                "signal_date",
                "v6r_clv",
                "v6r_drift3",
                f"v6r_atr{int(atr_window)}",
            ]
        )

    bars = bars.copy()
    bars["ticker"] = bars["ticker"].astype(str).str.upper().str.strip()
    bars["date"] = pd.to_datetime(bars["date"], errors="coerce").dt.normalize()
    bars["open"] = pd.to_numeric(bars["open"], errors="coerce")
    bars["high"] = pd.to_numeric(bars["high"], errors="coerce")
    bars["low"] = pd.to_numeric(bars["low"], errors="coerce")
    bars["close"] = pd.to_numeric(bars["close"], errors="coerce")
    bars = bars[
        bars["ticker"].ne("")
        & bars["date"].notna()
        & bars["open"].notna()
        & bars["high"].notna()
        & bars["low"].notna()
        & bars["close"].notna()
    ].copy()
    bars = bars.sort_values(["ticker", "date"], kind="mergesort")
    bars = bars.drop_duplicates(["ticker", "date"], keep="last")

    atr_col = f"v6r_atr{int(atr_window)}"
    parts: list[pd.DataFrame] = []
    for _, grp in bars.groupby("ticker", sort=False):
        g = grp.copy()
        hl = g["high"] - g["low"]
        with np.errstate(divide="ignore", invalid="ignore"):
            g["v6r_clv"] = ((g["close"] - g["low"]) - (g["high"] - g["close"])) / hl.replace(0.0, np.nan)
        prev_close = g["close"].shift(1)
        tr = pd.concat(
            [
                (g["high"] - g["low"]).abs(),
                (g["high"] - prev_close).abs(),
                (g["low"] - prev_close).abs(),
            ],
            axis=1,
        ).max(axis=1)
        g[atr_col] = tr.rolling(window=int(atr_window), min_periods=int(atr_window)).mean()
        g["v6r_drift3"] = (g["close"] - g["close"].shift(3)) / g[atr_col].replace(0.0, np.nan)
        parts.append(g[["ticker", "date", "v6r_clv", "v6r_drift3", atr_col]])

    if not parts:
        return pd.DataFrame(columns=["ticker", "signal_date", "v6r_clv", "v6r_drift3", atr_col])
    out = pd.concat(parts, ignore_index=True)
    out = out.rename(columns={"date": "signal_date"})
    out = out[out["signal_date"].between(min_sig, max_sig, inclusive="both")]
    return out


def run_model(
    df: pd.DataFrame,
    *,
    atr_window: int,
    score_long_min: float,
    score_short_max: float,
    gate_by_step5_direction: bool,
    source_order: list[str],
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict[str, Any]]:
    out = df.copy()
    if "ticker" not in out.columns and "step05__ticker" in out.columns:
        out["ticker"] = out["step05__ticker"]
    if "signal_date" not in out.columns and "step05__signal_date" in out.columns:
        out["signal_date"] = out["step05__signal_date"]
    if "signal_key" not in out.columns:
        out["signal_key"] = out.index.astype(str)
    out["ticker"] = out["ticker"].astype(str).str.upper().str.strip()
    out["signal_date"] = pd.to_datetime(out["signal_date"], errors="coerce").dt.normalize()

    entry_col = "step05__entry_signal_effective" if "step05__entry_signal_effective" in out.columns else "step05__entry_signal"
    entry_mask = pd.to_numeric(out.get(entry_col, 0), errors="coerce").fillna(0).eq(1)
    candidate_mask = entry_mask & out["ticker"].ne("") & out["signal_date"].notna()
    candidates = out[candidate_mask].copy()

    resp = _compute_response_table(candidates, atr_window=int(atr_window), source_order=source_order)
    out = out.merge(resp, on=["ticker", "signal_date"], how="left")

    vwap_col = next((c for c in ["step05__vwap_drift_atr", "vwap_drift_atr", "step03__vwap_drift_atr"] if c in out.columns), "")
    if not vwap_col:
        out["v6r_vwap_drift_atr"] = np.nan
    else:
        out["v6r_vwap_drift_atr"] = pd.to_numeric(out[vwap_col], errors="coerce")

    out["v6r_dirscore"] = (
        0.5 * pd.to_numeric(out["v6r_drift3"], errors="coerce")
        + 0.3 * pd.to_numeric(out["v6r_clv"], errors="coerce")
        + 0.2 * pd.to_numeric(out["v6r_vwap_drift_atr"], errors="coerce")
    )

    out["v6r_direction_raw"] = "SKIP"
    out.loc[candidate_mask & out["v6r_dirscore"].gt(float(score_long_min)), "v6r_direction_raw"] = "LONG"
    out.loc[candidate_mask & out["v6r_dirscore"].lt(float(score_short_max)), "v6r_direction_raw"] = "SHORT"

    step5_dir_col = "step05__final_direction" if "step05__final_direction" in out.columns else ("final_direction" if "final_direction" in out.columns else "")
    if step5_dir_col:
        out["v6r_step5_direction"] = out[step5_dir_col].map(_norm_direction)
    else:
        out["v6r_step5_direction"] = ""

    out["v6r_direction"] = out["v6r_direction_raw"].copy()
    if bool(gate_by_step5_direction):
        agree = out["v6r_direction_raw"].eq(out["v6r_step5_direction"]) & out["v6r_direction_raw"].isin(["LONG", "SHORT"])
        out.loc[candidate_mask & (~agree), "v6r_direction"] = "SKIP"
    out["v6r_signal"] = candidate_mask & out["v6r_direction"].isin(["LONG", "SHORT"])
    out["v6r_block_reason"] = ""
    missing = candidate_mask & (
        out["v6r_clv"].isna() | out["v6r_drift3"].isna() | out["v6r_vwap_drift_atr"].isna() | out["v6r_dirscore"].isna()
    )
    out.loc[missing, "v6r_block_reason"] = "missing_response_feature"
    if bool(gate_by_step5_direction):
        mismatch = (
            candidate_mask
            & (~missing)
            & out["v6r_direction_raw"].isin(["LONG", "SHORT"])
            & out["v6r_step5_direction"].isin(["LONG", "SHORT"])
            & out["v6r_direction_raw"].ne(out["v6r_step5_direction"])
        )
        out.loc[mismatch, "v6r_block_reason"] = "v4_direction_mismatch"
    neutral = candidate_mask & (~missing) & out["v6r_direction"].eq("SKIP")
    out.loc[neutral, "v6r_block_reason"] = "dirscore_neutral"

    allowed = out[candidate_mask & out["v6r_signal"]].copy().sort_values(["signal_date", "ticker", "signal_key"], kind="mergesort")
    blocked = out[candidate_mask & (~out["v6r_signal"])].copy().sort_values(["signal_date", "ticker", "signal_key"], kind="mergesort")

    baseline = out[candidate_mask].copy()
    base_dir_col = "step05__final_direction" if "step05__final_direction" in baseline.columns else ""
    if base_dir_col:
        baseline["v6r_direction"] = baseline[base_dir_col].map(_norm_direction)
        baseline = baseline[baseline["v6r_direction"].isin(["LONG", "SHORT"])].copy()
    else:
        baseline = baseline.iloc[0:0].copy()

    summary = {
        "input_rows": int(len(df)),
        "candidate_rows": int(candidate_mask.sum()),
        "allowed_rows": int(len(allowed)),
        "blocked_rows": int(len(blocked)),
        "allowed_long": int(allowed["v6r_direction"].eq("LONG").sum()),
        "allowed_short": int(allowed["v6r_direction"].eq("SHORT").sum()),
        "atr_window": int(atr_window),
        "score_long_min": float(score_long_min),
        "score_short_max": float(score_short_max),
        "gate_by_step5_direction": bool(gate_by_step5_direction),
        "source_order": list(source_order),
        "vwap_drift_col": vwap_col,
        "step5_direction_col": step5_dir_col,
        "block_reason_counts": blocked["v6r_block_reason"].value_counts(dropna=False).to_dict() if not blocked.empty else {},
        "performance_all_allowed": _perf_payload(allowed),
        "performance_long_allowed": _perf_payload(allowed[allowed["v6r_direction"].eq("LONG")].copy()),
        "performance_short_allowed": _perf_payload(allowed[allowed["v6r_direction"].eq("SHORT")].copy()),
        "baseline_step05_final_direction_performance": _perf_payload(baseline),
    }
    return out, allowed, blocked, summary


def main() -> None:
    ap = argparse.ArgumentParser(description="V6 response-direction model using CLV + drift3 + vwap_drift_atr.")
    ap.add_argument("--input", required=True, type=str, help="Input hd_parameter_analysis CSV/Parquet.")
    ap.add_argument("--output-annotated", type=str, default="", help="Output CSV for full rows + v6r columns.")
    ap.add_argument("--output-signals", type=str, default="", help="Output CSV for allowed v6r signals.")
    ap.add_argument("--output-blocked", type=str, default="", help="Output CSV for blocked candidate rows.")
    ap.add_argument("--output-summary", type=str, default="", help="Output JSON summary path.")
    ap.add_argument("--atr-window", type=int, default=14, help="ATR window for drift normalization.")
    ap.add_argument("--score-long-min", type=float, default=0.25, help="LONG when dirscore > this.")
    ap.add_argument("--score-short-max", type=float, default=-0.25, help="SHORT when dirscore < this.")
    ap.add_argument(
        "--gate-by-step5-direction",
        action="store_true",
        help="Hybrid mode: only keep signal when DirScore side matches Step5 final direction (V4 side).",
    )
    ap.add_argument("--source-order", type=str, default="db,cache", help="OHLCV source order (comma-separated).")
    args = ap.parse_args()

    repo_root = Path(__file__).resolve().parents[3]
    input_path = _resolve_path(args.input, repo_root)
    if not input_path.exists():
        raise FileNotFoundError(f"Input not found: {input_path}")

    if input_path.suffix.lower() == ".parquet":
        inp = pd.read_parquet(input_path).copy()
    else:
        inp = pd.read_csv(input_path, low_memory=False).copy()

    source_order = [s.strip().lower() for s in str(args.source_order).split(",") if s.strip()]
    if not source_order:
        source_order = ["db", "cache"]

    annotated, allowed, blocked, summary = run_model(
        inp,
        atr_window=int(args.atr_window),
        score_long_min=float(args.score_long_min),
        score_short_max=float(args.score_short_max),
        gate_by_step5_direction=bool(args.gate_by_step5_direction),
        source_order=source_order,
    )

    default_annotated = input_path.parent / f"{input_path.stem}_v6r_annotated.csv"
    default_signals = input_path.parent / f"{input_path.stem}_v6r_signals.csv"
    default_blocked = input_path.parent / f"{input_path.stem}_v6r_blocked.csv"
    default_summary = input_path.parent / f"{input_path.stem}_v6r_summary.json"

    out_annotated = _resolve_path(args.output_annotated, repo_root) if str(args.output_annotated).strip() else default_annotated
    out_signals = _resolve_path(args.output_signals, repo_root) if str(args.output_signals).strip() else default_signals
    out_blocked = _resolve_path(args.output_blocked, repo_root) if str(args.output_blocked).strip() else default_blocked
    out_summary = _resolve_path(args.output_summary, repo_root) if str(args.output_summary).strip() else default_summary

    out_annotated.parent.mkdir(parents=True, exist_ok=True)
    out_signals.parent.mkdir(parents=True, exist_ok=True)
    out_blocked.parent.mkdir(parents=True, exist_ok=True)
    out_summary.parent.mkdir(parents=True, exist_ok=True)

    annotated.to_csv(out_annotated, index=False)
    allowed.to_csv(out_signals, index=False)
    blocked.to_csv(out_blocked, index=False)
    out_summary.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print(f"Input rows: {summary['input_rows']}")
    print(f"Candidates: {summary['candidate_rows']}")
    print(f"Allowed V6R rows: {summary['allowed_rows']} (LONG={summary['allowed_long']}, SHORT={summary['allowed_short']})")
    print(f"Blocked V6R rows: {summary['blocked_rows']}")
    print(f"DirScore: 0.5*drift3 + 0.3*CLV + 0.2*vwap_drift_atr")
    print(f"Thresholds: LONG>{summary['score_long_min']} SHORT<{summary['score_short_max']}")
    print(f"Gate by Step5 direction: {summary['gate_by_step5_direction']} ({summary.get('step5_direction_col','')})")
    print(f"OHLCV source order: {','.join(summary['source_order'])}")
    print(f"VWAP drift column: {summary['vwap_drift_col']}")
    print(f"Wrote annotated: {out_annotated}")
    print(f"Wrote signals: {out_signals}")
    print(f"Wrote blocked: {out_blocked}")
    print(f"Wrote summary: {out_summary}")


if __name__ == "__main__":
    main()
