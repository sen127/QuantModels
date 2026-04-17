

#!/usr/bin/env python3
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import sys
import subprocess
from pathlib import Path
from typing import List, Tuple, Optional

import numpy as np
import pandas as pd

try:
    from utilities.data_access.fundamentals import get_latest_fundamentals
except Exception:
    get_latest_fundamentals = None


@dataclass
class Params:
    in_csv: Path
    out_dir: Path
    asof_date: str

    # Daily review selection
    total_review: int
    max_tier2: int
    max_tier1: int
    comparison_mode: bool
    watch_tail_if_no_entry: int
    max_long_signals: int
    max_short_signals: int
    rank_model: str
    rank_w_watch: float
    rank_w_qr: float
    rank_w_timing: float
    rank_vol_boost: float
    rank_w_squeeze: float
    squeeze_turnover_cap: float
    squeeze_min_dollar_vol: float
    squeeze_max_atr_pct: float

    # Side filtering and minimum-trades logic
    side: str  # LONG, SHORT, BOTH
    min_trades: int
    fill_min_trades_from: str  # NONE, WATCH, RESEARCH
    fill_risk_mult: float
    show_all: bool

    # Risk sizing
    equity: float
    risk_pct: float
    risk_dollars: float
    regime_csv: Optional[Path]
    strict_regime: bool

    # Readiness
    slippage_cap_pct: float
    slippage_atr_mult: float

    # Stops
    stop_buffer_atr_mult: float
    stop_buffer_min_pct: float

    # Execution
    entry_type: str
    time_stop_days: int

    # Output
    include_tier0: bool
    verbose: bool

    # Optional Step 7b post-processing
    skip_step7b: bool
    step7b_signals_parquet: Optional[Path]
    no_step7b: bool
    step7b_script: Optional[str]
    strict_step7b: bool


REQUIRED_COLS = [
    "ticker",
    "entry_regime",
    "lane_norm",
    "entry_direction",
    "action_tier",
    "watch_score",
    "watch_rank",
    "last_close",
    "atr_pct",
    "long_trigger",
    "short_trigger",
    "anchored_vwap",
    "vwap_unpinned",
    "range_high",
    "range_low",
    "why",
]

OPTIONAL_COLS = [
    "behavior_bias",
    "watch_direction",
    "signal_date",
    "last_date",
    "quick_ratio",
    "quick_ratio_fiscal_date",
    "vol_persist_60d",
    "last_volume",
    "float_shares",
    "vwap_dist_pct",
]


def _empty_step5_frame() -> pd.DataFrame:
    cols = list(dict.fromkeys(REQUIRED_COLS + OPTIONAL_COLS))
    return pd.DataFrame({c: pd.Series(dtype="object") for c in cols})


def _safe_float(x, default=np.nan) -> float:
    try:
        if x is None:
            return float(default)
        if pd.isna(x):
            return float(default)
        v = float(x)
        if np.isfinite(v):
            return v
        return float(default)
    except Exception:
        return float(default)


def _clip_nonneg(x: float) -> float:
    if not np.isfinite(x):
        return 0.0
    return max(0.0, float(x))


def _rank_metric_col(p: Params) -> str:
    return "final_score" if str(p.rank_model).strip().lower() == "watch_qr_timing" else "watch_score"


def _sort_best_first(df: pd.DataFrame, p: Params, *, include_review_rank: bool = False) -> pd.DataFrame:
    rank_col = _rank_metric_col(p)
    cols: List[str] = []
    asc: List[bool] = []
    for c, a in [("action_tier", False), (rank_col, False), ("watch_score", False), ("watch_rank", True)]:
        if c in df.columns:
            cols.append(c)
            asc.append(a)
    if include_review_rank and "review_rank" in df.columns and "review_rank" not in cols:
        cols.append("review_rank")
        asc.append(True)
    if "ticker" in df.columns and "ticker" not in cols:
        cols.append("ticker")
        asc.append(True)
    if not cols:
        return df
    return df.sort_values(cols, ascending=asc, kind="mergesort")


def _compute_priority_features(df: pd.DataFrame, p: Params) -> pd.DataFrame:
    out = df.copy()
    out["watch_score"] = pd.to_numeric(out.get("watch_score"), errors="coerce").fillna(0.0).astype(float)
    out["watch_score_norm"] = out["watch_score"] / 100.0

    sig = pd.to_datetime(out.get("signal_date"), errors="coerce")
    if ("last_date" in out.columns) and sig.isna().all():
        sig = pd.to_datetime(out.get("last_date"), errors="coerce")
    asof = pd.to_datetime(getattr(p, "asof_date", ""), errors="coerce")
    if pd.isna(asof):
        asof = pd.Timestamp(datetime.now().date())
    days = (asof.normalize() - sig.dt.normalize()).dt.days
    days = pd.to_numeric(days, errors="coerce")
    out["days_since_signal"] = days.fillna(9999.0).astype(float)

    tscore = np.where(out["days_since_signal"] <= 30, 1.0, np.where(out["days_since_signal"] <= 90, 0.3, -0.5))
    out["timing_score"] = tscore.astype(float)

    ed = out.get("entry_direction", "").astype(str).str.upper().str.strip()
    wd = out.get("watch_direction", "").astype(str).str.upper().str.strip()
    bb = out.get("behavior_bias", "").astype(str).str.upper().str.strip()
    direction = np.where(
        ed.isin(["LONG", "SHORT"]),
        ed,
        np.where(wd.str.contains("LONG"), "LONG", np.where(wd.str.contains("SHORT"), "SHORT", np.where(bb.eq("BULL"), "LONG", np.where(bb.eq("BEAR"), "SHORT", "SKIP")))),
    )
    out["rank_side"] = direction

    qr = pd.to_numeric(out.get("quick_ratio"), errors="coerce")
    qrs = np.zeros(len(out), dtype=float)

    m_long = direction == "LONG"
    m_short = direction == "SHORT"

    qrs[m_long & qr.ge(4.0) & qr.le(10.0)] = 1.0
    qrs[m_long & qr.gt(10.0)] = 0.7
    qrs[m_long & qr.ge(2.0) & qr.lt(4.0)] = 0.3
    qrs[m_long & qr.lt(2.0)] = -1.0

    qrs[m_short & qr.lt(2.0)] = 1.0
    qrs[m_short & qr.ge(2.0) & qr.lt(3.0)] = 0.5
    qrs[m_short & qr.ge(3.0)] = -0.5

    out["qr_score"] = qrs

    vol = pd.to_numeric(out.get("vol_persist_60d"), errors="coerce")
    vb = float(getattr(p, "rank_vol_boost", 0.0))
    if vb != 0.0:
        out["vol_boost"] = np.where(vol > 0.85, vb, 0.0).astype(float)
    else:
        out["vol_boost"] = 0.0

    # Explosive-swing score bump: turnover/float pressure (additive-only, no hard gate).
    out["squeeze_score"] = 0.0
    out["squeeze_boost"] = 0.0
    w_sq = float(getattr(p, "rank_w_squeeze", 0.0))
    if w_sq != 0.0:
        fs = pd.to_numeric(out.get("float_shares"), errors="coerce")
        if fs is None:
            fs = pd.Series(np.nan, index=out.index, dtype=float)

        # Fill missing float shares from shared fundamentals accessor (DB/cache/API fallback).
        if fs.isna().any() and get_latest_fundamentals is not None and "ticker" in out.columns:
            miss = out.loc[fs.isna(), "ticker"].astype(str).str.upper().str.strip()
            miss = [t for t in miss.tolist() if t]
            if miss:
                try:
                    fdf = get_latest_fundamentals(miss, asof_date=asof)
                    if fdf is not None and not fdf.empty:
                        fmap = fdf.set_index("ticker")["float_shares"].to_dict()
                        fs = fs.combine_first(out["ticker"].astype(str).str.upper().str.strip().map(fmap))
                except Exception:
                    pass

        last_volume = pd.to_numeric(out.get("last_volume"), errors="coerce")
        last_close = pd.to_numeric(out.get("last_close"), errors="coerce")
        atr_pct = pd.to_numeric(out.get("atr_pct"), errors="coerce")
        turnover = last_volume / fs.replace(0, np.nan)

        cap = max(1e-6, float(getattr(p, "squeeze_turnover_cap", 0.12)))
        turn_norm = np.clip(turnover / cap, 0.0, 1.0)

        ln_turn = np.log(turnover.replace(0, np.nan))
        valid_ln = pd.to_numeric(ln_turn, errors="coerce").replace([np.inf, -np.inf], np.nan).dropna()
        if len(valid_ln) >= 2:
            mu = float(valid_ln.mean())
            sd = float(valid_ln.std(ddof=0))
        else:
            mu = np.nan
            sd = np.nan
        if np.isfinite(mu) and np.isfinite(sd) and sd > 0:
            z_turn = (ln_turn - mu) / sd
        else:
            z_turn = pd.Series(0.0, index=out.index)
        z_turn_pos = np.clip(z_turn / 3.0, 0.0, 1.0)

        dv = pd.to_numeric(last_close * last_volume, errors="coerce").fillna(0.0)
        liq_ok = dv.ge(float(getattr(p, "squeeze_min_dollar_vol", 1_500_000.0)))
        atr_ok = atr_pct.isna() | atr_pct.le(float(getattr(p, "squeeze_max_atr_pct", 0.18)))
        elig = liq_ok & atr_ok

        sq = (0.60 * pd.to_numeric(turn_norm, errors="coerce").fillna(0.0)) + (
            0.40 * pd.to_numeric(z_turn_pos, errors="coerce").fillna(0.0)
        )
        sq = np.where(elig, sq, 0.0)
        sq = pd.Series(sq, index=out.index, dtype=float)

        out["squeeze_score"] = sq.fillna(0.0).astype(float)
        out["squeeze_boost"] = (w_sq * out["squeeze_score"]).astype(float)

    out["final_score"] = (
        float(getattr(p, "rank_w_watch", 0.60)) * out["watch_score_norm"]
        + float(getattr(p, "rank_w_qr", 0.25)) * out["qr_score"]
        + float(getattr(p, "rank_w_timing", 0.15)) * out["timing_score"]
        + out["vol_boost"]
        + out["squeeze_boost"]
    )
    return out


def parse_args() -> Params:
    ap = argparse.ArgumentParser(description="Step 7: Trade sheet and risk sizing from Step 5 output")

    ap.add_argument("--in-csv", required=True, type=str, help="Input step5_entry_*.csv")
    ap.add_argument("--out-dir", required=True, type=str, help="Output folder")
    ap.add_argument(
        "--asof-date",
        default="today",
        type=str,
        help="YYYY-MM-DD for filenames and reference (default: today)",
    )

    ap.add_argument("--total-review", default=10, type=int, help="Total rows to output for manual review")
    ap.add_argument(
        "--top-k",
        type=int,
        default=None,
        help="Number of rows to keep for review/output (0 = keep all). Overrides --total-review if set.",
    )
    ap.add_argument("--max-tier2", default=8, type=int, help="Cap on action_tier=2 rows")
    ap.add_argument("--max-tier1", default=5, type=int, help="Cap on action_tier=1 rows")
    ap.add_argument("--include-tier0", action="store_true", help="Include tier0 to fill total-review")
    ap.add_argument(
        "--comparison-mode",
        action="store_true",
        help=(
            "Signal-first compare mode: include all entry signals, no tier0, "
            "optional watch tail only when no entries, and disable VWAP/slippage gates."
        ),
    )
    ap.add_argument(
        "--watch-tail-if-no-entry",
        default=5,
        type=int,
        help="When --comparison-mode and no entry signals exist, include up to this many watch rows.",
    )
    ap.add_argument(
        "--max-long-signals",
        default=5,
        type=int,
        help="In --comparison-mode, cap LONG review rows at this value.",
    )
    ap.add_argument(
        "--max-short-signals",
        default=5,
        type=int,
        help="In --comparison-mode, cap SHORT review rows at this value.",
    )
    ap.add_argument(
        "--rank-model",
        default="watch_score",
        choices=["watch_score", "watch_qr_timing"],
        help="Ranking model for Step7 prioritization.",
    )
    ap.add_argument("--rank-w-watch", default=0.60, type=float, help="Weight for watch_score_norm in watch_qr_timing model.")
    ap.add_argument("--rank-w-qr", default=0.25, type=float, help="Weight for qr_score in watch_qr_timing model.")
    ap.add_argument("--rank-w-timing", default=0.15, type=float, help="Weight for timing_score in watch_qr_timing model.")
    ap.add_argument("--rank-vol-boost", default=0.10, type=float, help="Optional additive boost when vol_persist_60d>0.85 in watch_qr_timing model.")
    ap.add_argument("--rank-w-squeeze", default=0.10, type=float, help="Additive weight for turnover/float squeeze score (score bump only).")
    ap.add_argument("--squeeze-turnover-cap", default=0.12, type=float, help="Turnover cap where squeeze normalization saturates.")
    ap.add_argument("--squeeze-min-dollar-vol", default=1500000.0, type=float, help="Minimum dollar volume guardrail for squeeze bump.")
    ap.add_argument("--squeeze-max-atr-pct", default=0.18, type=float, help="Maximum ATR%% guardrail for squeeze bump eligibility.")

    # Side filtering and minimum-trades logic
    ap.add_argument("--side", default="BOTH", choices=["LONG", "SHORT", "BOTH"], help="Filter allocation by side. STILL computes plans for all rows.")
    ap.add_argument("--min-trades", default=0, type=int, help="If >0, ensure at least this many allocated trades (optionally filled from WATCH/RESEARCH).")
    ap.add_argument("--fill-min-trades-from", default="NONE", choices=["NONE", "WATCH", "RESEARCH"], help="If allocated trades < min-trades, optionally fill from WATCH (tier1) or RESEARCH (tier0).")
    ap.add_argument("--fill-risk-mult", default=0.25, type=float, help="When filling (non-tier2), risk budget multiplier (e.g., 0.25 = quarter size).")
    ap.add_argument("--show-all", action="store_true", help="Ignore review caps and output a plan for ALL rows.")

    ap.add_argument("--equity", default=0.0, type=float, help="Account equity; used if risk-dollars is 0")
    ap.add_argument("--risk-pct", default=0.0, type=float, help="Per-trade risk as fraction of equity (0.01 = 1%%)")
    ap.add_argument("--risk-dollars", default=0.0, type=float, help="Per-trade fixed risk dollars (overrides equity*risk-pct)")
    ap.add_argument("--regime-csv", default="", type=str, help="Optional Step 4 market regime CSV. If provided, risk budget is scaled by risk_mult.")
    ap.add_argument("--strict-regime", action="store_true", help="If set and --regime-csv is provided but cannot be read, exit with error instead of falling back to risk_mult=1.0")

    ap.add_argument("--slippage-cap-pct", default=0.03, type=float, help="Max allowed trigger distance as pct of last_close")
    ap.add_argument("--slippage-atr-mult", default=1.5, type=float, help="Max allowed trigger distance as atr_mult*atr_pct*last_close")

    ap.add_argument("--stop-buffer-atr-mult", default=0.5, type=float, help="Stop buffer = max(mult*atr_pct*last_close, min_pct*last_close)")
    ap.add_argument("--stop-buffer-min-pct", default=0.002, type=float, help="Minimum stop buffer as pct of last_close")

    ap.add_argument("--entry-type", default="STOP", choices=["STOP", "MARKET", "LIMIT"], help="Entry type label")
    ap.add_argument("--time-stop-days", default=10, type=int, help="Time stop (calendar trading days target)")

    ap.add_argument("--verbose", action="store_true")

    # Optional Step 7b post-processing
    ap.add_argument(
        "--skip-step7b",
        action="store_true",
        help="Do not auto-run Step 7b post-processing (default: Step 7b runs if a step7b_*.py script is found).",
    )
    ap.add_argument(
        "--step7b-signals-parquet",
        default="",
        type=str,
        help="Optional signals parquet for step7b (defaults to auto-detect).",
    )
    ap.add_argument(
        "--no-step7b",
        action="store_true",
        help="Disable auto-running step7b after step7 completes.",
    )
    ap.add_argument(
        "--step7b-script",
        default="",
        type=str,
        help="Optional Step 7b script filename to run (relative to this scripts folder). If empty, auto-detects step7b_*.py.",
    )
    ap.add_argument(
        "--strict-step7b",
        action="store_true",
        help="If Step 7b is enabled and fails, exit with error instead of continuing.",
    )

    a = ap.parse_args()

    asof = str(a.asof_date).strip()
    if not asof or asof.lower() == "today":
        # Default to today for filenames (local time)
        asof = datetime.now().date().isoformat()
    else:
        # Validate format early to avoid silently producing odd filenames
        try:
            datetime.strptime(asof, "%Y-%m-%d")
        except Exception:
            raise SystemExit(f"Invalid --asof-date '{asof}'. Expected YYYY-MM-DD or 'today'.")

    top_k = a.top_k if a.top_k is not None else a.total_review

    return Params(
        in_csv=Path(a.in_csv),
        out_dir=Path(a.out_dir),
        asof_date=asof,
        total_review=int(top_k),
        max_tier2=int(a.max_tier2),
        max_tier1=int(a.max_tier1),
        comparison_mode=bool(a.comparison_mode),
        watch_tail_if_no_entry=int(a.watch_tail_if_no_entry),
        max_long_signals=int(a.max_long_signals),
        max_short_signals=int(a.max_short_signals),
        rank_model=str(a.rank_model).strip().lower(),
        rank_w_watch=float(a.rank_w_watch),
        rank_w_qr=float(a.rank_w_qr),
        rank_w_timing=float(a.rank_w_timing),
        rank_vol_boost=float(a.rank_vol_boost),
        rank_w_squeeze=float(a.rank_w_squeeze),
        squeeze_turnover_cap=float(a.squeeze_turnover_cap),
        squeeze_min_dollar_vol=float(a.squeeze_min_dollar_vol),
        squeeze_max_atr_pct=float(a.squeeze_max_atr_pct),
        side=str(a.side).upper(),
        min_trades=int(a.min_trades),
        fill_min_trades_from=str(a.fill_min_trades_from).upper(),
        fill_risk_mult=float(a.fill_risk_mult),
        show_all=bool(a.show_all),
        equity=float(a.equity),
        risk_pct=float(a.risk_pct),
        risk_dollars=float(a.risk_dollars),
        regime_csv=Path(a.regime_csv) if str(a.regime_csv).strip() else None,
        strict_regime=bool(a.strict_regime),
        slippage_cap_pct=float(a.slippage_cap_pct),
        slippage_atr_mult=float(a.slippage_atr_mult),
        stop_buffer_atr_mult=float(a.stop_buffer_atr_mult),
        stop_buffer_min_pct=float(a.stop_buffer_min_pct),
        entry_type=str(a.entry_type).upper(),
        time_stop_days=int(a.time_stop_days),
        include_tier0=bool(a.include_tier0),
        verbose=bool(a.verbose),
        skip_step7b=bool(a.skip_step7b),
        step7b_signals_parquet=Path(a.step7b_signals_parquet) if str(a.step7b_signals_parquet).strip() else None,
        no_step7b=bool(a.no_step7b),
        step7b_script=str(a.step7b_script).strip() if str(a.step7b_script).strip() else None,
        strict_step7b=bool(a.strict_step7b),
    )


def load_step5(p: Params) -> pd.DataFrame:
    if not p.in_csv.exists():
        if p.verbose:
            print(f"[step7] WARN: Step 5 CSV not found: {p.in_csv}; emitting empty Step7 outputs.")
        return _empty_step5_frame()

    try:
        df = pd.read_csv(p.in_csv)
    except pd.errors.EmptyDataError:
        if p.verbose:
            print(f"[step7] WARN: Step 5 CSV is empty: {p.in_csv}; emitting empty Step7 outputs.")
        return _empty_step5_frame()

    missing = [c for c in REQUIRED_COLS if c not in df.columns]
    if missing:
        if p.verbose:
            print(
                f"[step7] WARN: Step 5 CSV missing required columns: {missing}; "
                "emitting empty Step7 outputs."
            )
        return _empty_step5_frame()

    # Coerce important fields
    df["action_tier"] = pd.to_numeric(df["action_tier"], errors="coerce").fillna(0).astype(int)
    df["watch_score"] = pd.to_numeric(df["watch_score"], errors="coerce").fillna(0.0).astype(float)
    df["watch_rank"] = pd.to_numeric(df["watch_rank"], errors="coerce").fillna(0).astype(int)

    for c in ["last_close", "atr_pct", "long_trigger", "short_trigger", "anchored_vwap", "range_high", "range_low", "vwap_unpinned"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")

    # Normalize strings
    for c in ["ticker", "entry_regime", "lane_norm", "entry_direction", "why"]:
        df[c] = df[c].astype(str)
    if "behavior_bias" not in df.columns:
        df["behavior_bias"] = ""
    else:
        df["behavior_bias"] = df["behavior_bias"].astype(str)

    df["entry_regime"] = df["entry_regime"].str.upper().str.strip()
    df["lane_norm"] = df["lane_norm"].str.upper().str.strip()
    df["entry_direction"] = df["entry_direction"].str.upper().str.strip()

    # Ensure watch_direction exists and is string
    if "watch_direction" not in df.columns:
        df["watch_direction"] = ""
    else:
        df["watch_direction"] = df["watch_direction"].astype(str)

    # Optional ranking/enrichment columns.
    if "signal_date" not in df.columns:
        if "last_date" in df.columns:
            df["signal_date"] = pd.to_datetime(df["last_date"], errors="coerce").dt.strftime("%Y-%m-%d")
        else:
            df["signal_date"] = ""
    else:
        df["signal_date"] = df["signal_date"].astype(str)
    if "quick_ratio" not in df.columns:
        df["quick_ratio"] = np.nan
    df["quick_ratio"] = pd.to_numeric(df["quick_ratio"], errors="coerce")
    if "quick_ratio_fiscal_date" not in df.columns:
        df["quick_ratio_fiscal_date"] = ""
    else:
        df["quick_ratio_fiscal_date"] = df["quick_ratio_fiscal_date"].astype(str)
    if "vol_persist_60d" not in df.columns:
        df["vol_persist_60d"] = np.nan
    df["vol_persist_60d"] = pd.to_numeric(df["vol_persist_60d"], errors="coerce")
    if "last_volume" not in df.columns:
        df["last_volume"] = np.nan
    df["last_volume"] = pd.to_numeric(df["last_volume"], errors="coerce")
    if "float_shares" not in df.columns:
        df["float_shares"] = np.nan
    df["float_shares"] = pd.to_numeric(df["float_shares"], errors="coerce")

    # Ensure vwap_dist_pct exists and is numeric
    if "vwap_dist_pct" not in df.columns:
        df["vwap_dist_pct"] = np.nan
    df["vwap_dist_pct"] = pd.to_numeric(df["vwap_dist_pct"], errors="coerce")

    # Compute rank features and enforce deterministic best-first ordering.
    df = _compute_priority_features(df, p)
    df = _sort_best_first(df, p, include_review_rank=False)

    return df


def select_review_universe(df: pd.DataFrame, p: Params) -> pd.DataFrame:
    if p.comparison_mode:
        # Comparison mode:
        # 1) prefer entry signals,
        # 2) apply side caps (LONG/SHORT),
        # 3) fill short side from watchlist of same side,
        # 4) never include tier0 SKIP rows.
        work = df.copy()
        work = work.assign(_side=work.apply(infer_side, axis=1).values)
        work = work[work["_side"].isin(["LONG", "SHORT"])].copy()
        work = _sort_best_first(work, p, include_review_rank=False)
        work = work.drop_duplicates(subset=["ticker", "_side"], keep="first").copy()

        entry_mask = (
            pd.to_numeric(work.get("entry_signal", pd.Series(index=work.index, data=np.nan)), errors="coerce")
            .fillna(0)
            .astype(int)
            .eq(1)
        )
        if not entry_mask.any():
            entry_mask = work["action_tier"].astype(int).eq(2)

        watch_mask = (
            pd.to_numeric(work.get("watch_signal", pd.Series(index=work.index, data=np.nan)), errors="coerce")
            .fillna(0)
            .astype(int)
            .eq(1)
        )
        if not watch_mask.any():
            watch_mask = work["action_tier"].astype(int).eq(1)

        entry_df = work[entry_mask].copy()
        watch_df = work[watch_mask].copy()

        selected_parts = []
        for side, cap in (("LONG", max(0, int(p.max_long_signals))), ("SHORT", max(0, int(p.max_short_signals)))):
            if cap <= 0:
                continue
            side_entry = entry_df[entry_df["_side"] == side].copy().head(cap)
            selected_parts.append(side_entry)
            need = cap - len(side_entry)
            if need > 0:
                taken = set(side_entry["ticker"].astype(str).str.upper().tolist())
                side_watch = watch_df[watch_df["_side"] == side].copy()
                if taken:
                    side_watch = side_watch[~side_watch["ticker"].astype(str).str.upper().isin(taken)].copy()
                selected_parts.append(side_watch.head(need))

        out = (
            pd.concat(selected_parts, axis=0, ignore_index=False)
            if selected_parts
            else work.iloc[0:0].copy()
        )
        out = out.drop_duplicates(subset=["ticker", "_side"], keep="first").copy()
        out = _sort_best_first(out, p, include_review_rank=False)
        out = out.drop(columns=["_side"], errors="ignore")
        out["review_rank"] = np.arange(1, len(out) + 1)
        return out

    # Tier 2 first, then tier 1, then optionally tier 0
    t2 = df[df["action_tier"] == 2].copy().head(max(0, p.max_tier2))
    t1 = df[df["action_tier"] == 1].copy().head(max(0, p.max_tier1))

    out = pd.concat([t2, t1], axis=0)

    if len(out) < p.total_review and p.include_tier0:
        need = p.total_review - len(out)
        t0 = df[df["action_tier"] == 0].copy().head(max(0, need))
        out = pd.concat([out, t0], axis=0)

    # If still short (no tier0 requested or no rows), keep what we have
    dedupe_side = out.apply(infer_side, axis=1)
    out = out.assign(_dedupe_side=dedupe_side.values)
    out = out.drop_duplicates(subset=["ticker", "_dedupe_side"], keep="first")
    out = out.head(max(0, p.total_review)).copy()

    # Re-rank within the review subset
    out = _sort_best_first(out, p, include_review_rank=False)
    out = out.drop(columns=["_dedupe_side"], errors="ignore")
    out["review_rank"] = np.arange(1, len(out) + 1)

    return out


def per_trade_risk_budget(p: Params) -> float:
    if p.risk_dollars and p.risk_dollars > 0:
        return float(p.risk_dollars)
    if p.equity and p.equity > 0 and p.risk_pct and p.risk_pct > 0:
        return float(p.equity * p.risk_pct)
    # Default conservative if nothing provided
    return 50.0


def load_market_risk_mult(p: Params) -> Tuple[float, str]:
    """Return (risk_mult, source).

    If a Step 4 regime CSV is provided, attempt to read `risk_mult` from it.
    On failure:
      - if --strict-regime, raise SystemExit
      - else, clamp floor to 0.25
    """
    if p.regime_csv is None:
        return 1.0, "none"

    try:
        if not p.regime_csv.exists():
            raise FileNotFoundError(str(p.regime_csv))

        rg = pd.read_csv(p.regime_csv)
        if len(rg) == 0:
            raise ValueError("empty regime csv")

        # Step 4 outputs one-row summary. Use the first row.
        row0 = rg.iloc[0]
        rm = _safe_float(row0.get("risk_mult"), default=np.nan)
        if not np.isfinite(rm):
            raise ValueError("missing/invalid risk_mult")
        if rm <= 0:
            return 0.25, f"{p.regime_csv} (nonpositive risk_mult clamped to 0.25)"

        # Optional context string for logs
        asof = str(row0.get("asof", "")).strip()
        regime = str(row0.get("regime", "")).strip()
        src = f"{p.regime_csv}"
        if asof or regime:
            src = f"{src} (asof={asof}, regime={regime})"

        return float(rm), src
    except Exception as e:
        if p.strict_regime:
            raise SystemExit(f"Failed to load regime CSV '{p.regime_csv}': {e}")
        return 0.25, f"fallback(0.25) due to: {e}"



def infer_side(row: pd.Series) -> str:
    ed = str(row.get("entry_direction", "")).upper().strip()
    if ed in {"LONG", "SHORT"}:
        return ed

    wd = str(row.get("watch_direction", "")).upper().strip()
    if "LONG" in wd:
        return "LONG"
    if "SHORT" in wd:
        return "SHORT"

    bb = str(row.get("behavior_bias", "")).upper().strip()
    if bb == "BULL":
        return "LONG"
    if bb == "BEAR":
        return "SHORT"

    return "SKIP"


def compute_entry_price(row: pd.Series) -> Tuple[float, str, str]:
    """Return (entry_price, side, entry_price_source).

    We always try to produce a planable entry for manual review:
      - Prefer triggers if present
      - Else fall back to last_close

    Side preference order:
      1) entry_direction
      2) watch_direction
      3) sign(vwap_dist_pct)
    """
    side = infer_side(row)
    last_close = _safe_float(row.get("last_close"), default=np.nan)

    if side == "LONG":
        lt = _safe_float(row.get("long_trigger"), default=np.nan)
        if np.isfinite(lt) and lt > 0:
            return float(lt), "LONG", "long_trigger"
        if np.isfinite(last_close) and last_close > 0:
            return float(last_close), "LONG", "last_close"
        return float("nan"), "LONG", "missing"

    if side == "SHORT":
        st = _safe_float(row.get("short_trigger"), default=np.nan)
        if np.isfinite(st) and st > 0:
            return float(st), "SHORT", "short_trigger"
        if np.isfinite(last_close) and last_close > 0:
            return float(last_close), "SHORT", "last_close"
        return float("nan"), "SHORT", "missing"

    return float("nan"), "SKIP", "missing"


def stop_buffer(row: pd.Series, p: Params) -> float:
    last_close = _safe_float(row.get("last_close"))
    atr_pct = _safe_float(row.get("atr_pct"))
    if not np.isfinite(last_close) or last_close <= 0:
        return float("nan")

    b1 = p.stop_buffer_atr_mult * (_clip_nonneg(atr_pct)) * last_close
    b2 = p.stop_buffer_min_pct * last_close
    return float(max(b1, b2))


def compute_stop_price(row: pd.Series, p: Params, side: str) -> Tuple[float, str]:
    regime = str(row.get("entry_regime", "")).upper().strip()
    avwap = _safe_float(row.get("anchored_vwap"))
    rhi = _safe_float(row.get("range_high"))
    rlo = _safe_float(row.get("range_low"))
    buf = stop_buffer(row, p)

    if not np.isfinite(buf):
        return float("nan"), "stop_missing_buffer"

    # Fallback: if VWAP missing, use range; if range missing, use VWAP.
    if side == "LONG":
        if regime == "BREAKOUT":
            base = np.nan
            if np.isfinite(rlo) and np.isfinite(avwap):
                base = min(rlo, avwap)
            elif np.isfinite(rlo):
                base = rlo
            elif np.isfinite(avwap):
                base = avwap
            if not np.isfinite(base):
                return float("nan"), "stop_missing_levels"
            return float(base - buf), "stop_breakout"
        else:
            # LATENT or unknown treated as latent style
            if not np.isfinite(avwap):
                return float("nan"), "stop_missing_vwap"
            return float(avwap - buf), "stop_latent"

    if side == "SHORT":
        if regime == "BREAKOUT":
            base = np.nan
            if np.isfinite(rhi) and np.isfinite(avwap):
                base = max(rhi, avwap)
            elif np.isfinite(rhi):
                base = rhi
            elif np.isfinite(avwap):
                base = avwap
            if not np.isfinite(base):
                return float("nan"), "stop_missing_levels"
            return float(base + buf), "stop_breakout"
        else:
            if not np.isfinite(avwap):
                return float("nan"), "stop_missing_vwap"
            return float(avwap + buf), "stop_latent"

    return float("nan"), "stop_bad_side"


def readiness_check(row: pd.Series, p: Params, entry_price: float, side: str, *, enforce_side_filter: bool = True) -> Tuple[int, str]:
    # Hard filters for trade-now rows. We still output all rows for review.
    if str(row.get("why", "")).strip().lower() == "download_fail":
        return 0, "download_fail"

    # Must have basic fields
    last_close = _safe_float(row.get("last_close"))
    atr_pct = _safe_float(row.get("atr_pct"))
    vwap_unpinned = _safe_float(row.get("vwap_unpinned"))

    if not np.isfinite(entry_price) or entry_price <= 0:
        return 0, "missing_entry_price"
    if not np.isfinite(last_close) or last_close <= 0:
        return 0, "missing_last_close"

    if not p.comparison_mode:
        if int(vwap_unpinned) != 1:
            return 0, "vwap_pinned"

    if side not in {"LONG", "SHORT"}:
        return 0, "bad_direction"

    if enforce_side_filter:
        sf = str(p.side or "BOTH").upper().strip()
        if sf in {"LONG", "SHORT"} and side != sf:
            return 0, "side_filter"

    if not p.comparison_mode:
        # Slippage cap
        absdiff = abs(entry_price - last_close)
        cap1 = p.slippage_cap_pct * last_close
        cap2 = p.slippage_atr_mult * _clip_nonneg(atr_pct) * last_close

        cap = min(cap1, cap2) if (cap2 and cap2 > 0) else cap1
        if absdiff > cap:
            return 0, "slippage_cap"

    return 1, ""


def compute_targets(entry_price: float, stop_price: float, side: str) -> Tuple[float, float, float, float]:
    if not (np.isfinite(entry_price) and np.isfinite(stop_price)):
        return (float("nan"), float("nan"), float("nan"), float("nan"))

    r = abs(entry_price - stop_price)
    if r <= 0:
        return (float("nan"), float("nan"), float("nan"), float("nan"))

    if side == "LONG":
        tp1 = entry_price + 1.0 * r
        tp2 = entry_price + 2.0 * r
        tp3 = entry_price + 3.0 * r
    else:
        tp1 = entry_price - 1.0 * r
        tp2 = entry_price - 2.0 * r
        tp3 = entry_price - 3.0 * r

    return (r, tp1, tp2, tp3)


def build_trade_sheet(df: pd.DataFrame, p: Params) -> pd.DataFrame:
    base_risk_budget = per_trade_risk_budget(p)
    market_risk_mult, market_risk_src = load_market_risk_mult(p)
    effective_risk_budget = float(base_risk_budget) * float(market_risk_mult)
    fill_risk_budget = float(effective_risk_budget) * float(max(0.0, p.fill_risk_mult))

    rows = []
    for _, row in df.iterrows():
        entry_price, side, entry_price_source = compute_entry_price(row)
        stop_price, stop_rule = compute_stop_price(row, p, side)

        rps, tp1, tp2, tp3 = compute_targets(entry_price, stop_price, side)
        stop_side_ok = bool(
            np.isfinite(entry_price)
            and np.isfinite(stop_price)
            and (
                (side == "LONG" and stop_price < entry_price)
                or (side == "SHORT" and stop_price > entry_price)
            )
        )
        if stop_side_ok:
            readiness_pass, readiness_fail_reason = readiness_check(row, p, entry_price, side, enforce_side_filter=True)
        else:
            readiness_pass, readiness_fail_reason = 0, "invalid_stop_side"

        shares = 0
        notional = 0.0
        alloc_risk = float(effective_risk_budget)

        # Default: only allocate to trade-now (tier2) rows that pass readiness.
        if int(row.get("action_tier", 0)) == 2 and np.isfinite(rps) and rps > 0 and readiness_pass == 1:
            shares = int(np.floor(alloc_risk / rps))
            shares = max(0, shares)
            if np.isfinite(entry_price):
                notional = float(shares * entry_price)

        rows.append(
            {
                "ticker": str(row.get("ticker", "")).upper().strip(),
                "side": side,
                "entry_type": p.entry_type,
                "entry_price": float(entry_price) if np.isfinite(entry_price) else np.nan,
                "entry_price_source": entry_price_source,
                "stop_price": float(stop_price) if np.isfinite(stop_price) else np.nan,
                "stop_rule": stop_rule,
                "risk_per_share": float(rps) if np.isfinite(rps) else np.nan,
                "risk_budget_dollars": float(base_risk_budget),
                "market_risk_mult": float(market_risk_mult),
                "effective_risk_budget_dollars": float(effective_risk_budget),
                "alloc_risk_budget_dollars": float(effective_risk_budget),
                "shares": int(shares),
                "notional": float(notional),
                "tp1": float(tp1) if np.isfinite(tp1) else np.nan,
                "tp2": float(tp2) if np.isfinite(tp2) else np.nan,
                "tp3": float(tp3) if np.isfinite(tp3) else np.nan,
                "time_stop_days": int(p.time_stop_days),
                "regime": str(row.get("entry_regime", "")).upper().strip(),
                "lane_norm": str(row.get("lane_norm", "")).upper().strip(),
                "watch_score": float(_safe_float(row.get("watch_score"), 0.0)),
                "final_score": float(_safe_float(row.get("final_score"), 0.0)),
                "qr_score": float(_safe_float(row.get("qr_score"), 0.0)),
                "timing_score": float(_safe_float(row.get("timing_score"), 0.0)),
                "squeeze_score": float(_safe_float(row.get("squeeze_score"), 0.0)),
                "squeeze_boost": float(_safe_float(row.get("squeeze_boost"), 0.0)),
                "days_since_signal": float(_safe_float(row.get("days_since_signal"), np.nan)),
                "action_tier": int(row.get("action_tier", 0)),
                "review_rank": int(row.get("review_rank", 0)),
                "readiness_pass": int(readiness_pass),
                "readiness_fail_reason": str(readiness_fail_reason),
                "why": str(row.get("why", "")),
                "fill_reason": "",
            }
        )

    out = pd.DataFrame(rows)
    if out.empty:
        return pd.DataFrame(
            columns=[
                "ticker",
                "side",
                "entry_type",
                "entry_price",
                "entry_price_source",
                "stop_price",
                "stop_rule",
                "risk_per_share",
                "risk_budget_dollars",
                "market_risk_mult",
                "effective_risk_budget_dollars",
                "alloc_risk_budget_dollars",
                "shares",
                "notional",
                "tp1",
                "tp2",
                "tp3",
                "time_stop_days",
                "regime",
                "lane_norm",
                "watch_score",
                "final_score",
                "qr_score",
                "timing_score",
                "squeeze_score",
                "squeeze_boost",
                "days_since_signal",
                "action_tier",
                "review_rank",
                "readiness_pass",
                "readiness_fail_reason",
                "why",
                "fill_reason",
                "action_ready_rank",
            ]
        )
    # Best-first ordering using selected rank model.
    out = _sort_best_first(out, p, include_review_rank=True)

    # Action-ready subset ordering within file
    out["action_ready_rank"] = 0
    m = (out["action_tier"] == 2) & (out["readiness_pass"] == 1) & (out["shares"] > 0)
    if m.any():
        out.loc[m, "action_ready_rank"] = np.arange(1, int(m.sum()) + 1)

    # Optional: ensure at least N allocated trades by filling from WATCH or RESEARCH.
    # This is opt-in and sizes smaller via fill_risk_mult.
    min_trades = int(max(0, p.min_trades))
    fill_from = str(p.fill_min_trades_from or "NONE").upper().strip()
    side_filter = str(p.side or "BOTH").upper().strip()

    def _eligible_fill_mask(frame: pd.DataFrame) -> pd.Series:
        m0 = frame["shares"].fillna(0).astype(int) == 0
        m0 = m0 & frame["readiness_pass"].fillna(0).astype(int).eq(1)
        m0 = m0 & frame["side"].isin(["LONG", "SHORT"])
        if side_filter in {"LONG", "SHORT"}:
            m0 = m0 & frame["side"].eq(side_filter)
        # Never fill rows that have no computed plan
        m0 = m0 & pd.to_numeric(frame["entry_price"], errors="coerce").notna()
        m0 = m0 & pd.to_numeric(frame["stop_price"], errors="coerce").notna()
        m0 = m0 & pd.to_numeric(frame["risk_per_share"], errors="coerce").gt(0)
        return m0

    # Count currently allocated trades (tier2 only by default)
    allocated_mask = (out["shares"].fillna(0).astype(int) > 0)
    allocated_count = int(allocated_mask.sum())

    if (not p.comparison_mode) and min_trades > 0 and allocated_count < min_trades and fill_from in {"WATCH", "RESEARCH"}:
        need = min_trades - allocated_count

        if fill_from == "WATCH":
            pool = out[out["action_tier"].astype(int) == 1].copy()
            fill_tag = "FILL_WATCH"
        else:
            pool = out[out["action_tier"].astype(int) == 0].copy()
            fill_tag = "FILL_RESEARCH"

        pool = pool[_eligible_fill_mask(pool)].copy()
        # Best-first by same ordering already present
        rank_col = _rank_metric_col(p)
        sort_cols = [c for c in [rank_col, "watch_score", "review_rank", "ticker"] if c in pool.columns]
        sort_asc = []
        for c in sort_cols:
            if c in {"review_rank", "ticker"}:
                sort_asc.append(True)
            else:
                sort_asc.append(False)
        pool = pool.sort_values(sort_cols, ascending=sort_asc, kind="mergesort")

        to_fill = pool.head(max(0, need))

        # Apply reduced-risk sizing to fills
        for idx, r in to_fill.iterrows():
            rps = float(pd.to_numeric(r.get("risk_per_share"), errors="coerce"))
            ep = float(pd.to_numeric(r.get("entry_price"), errors="coerce"))
            if not (np.isfinite(rps) and rps > 0 and np.isfinite(ep) and ep > 0):
                continue
            alloc_risk = float(fill_risk_budget)
            sh = int(np.floor(alloc_risk / rps))
            sh = max(0, sh)
            out.loc[idx, "shares"] = sh
            out.loc[idx, "notional"] = float(sh * ep) if sh > 0 else 0.0
            out.loc[idx, "alloc_risk_budget_dollars"] = alloc_risk
            out.loc[idx, "fill_reason"] = fill_tag

        # Recompute action_ready_rank including fills (still best-first)
        out["action_ready_rank"] = 0
        m2 = (out["readiness_pass"].fillna(0).astype(int) == 1) & (out["shares"].fillna(0).astype(int) > 0)
        if m2.any():
            out.loc[m2, "action_ready_rank"] = np.arange(1, int(m2.sum()) + 1)

    return out


def build_execution_orders(trade_sheet: pd.DataFrame, p: Params) -> pd.DataFrame:
    # Only orders that pass readiness and have shares (including fills)
    t = trade_sheet.copy()
    m = (t["readiness_pass"] == 1) & (t["shares"] > 0)
    t = t[m].copy()

    if len(t) == 0:
        return pd.DataFrame(columns=["ticker", "side", "qty", "order_type", "stop_or_entry", "stop_price"])

    order_type = t["entry_type"].astype(str).str.upper()
    side = t["side"].astype(str)

    # Convert to broker-like sides
    broker_side = np.where(side.eq("LONG"), "BUY", np.where(side.eq("SHORT"), "SELL_SHORT", ""))

    out = pd.DataFrame(
        {
            "ticker": t["ticker"],
            "side": broker_side,
            "qty": t["shares"].astype(int),
            "order_type": order_type,
            "entry_price": pd.to_numeric(t["entry_price"], errors="coerce"),
            "stop_price": pd.to_numeric(t["stop_price"], errors="coerce"),
        }
    )

    # Keep deterministic priority ordering using selected rank model.
    rank_col = _rank_metric_col(p)
    if rank_col in t.columns:
        pri = pd.to_numeric(t[rank_col], errors="coerce").fillna(0.0).astype(float).values
    else:
        pri = pd.to_numeric(t["watch_score"], errors="coerce").fillna(0.0).astype(float).values
    out = out.assign(_pri=pri)
    out = out.sort_values(["_pri", "ticker"], ascending=[False, True], kind="mergesort").drop(columns=["_pri"])
    out["order_rank"] = np.arange(1, len(out) + 1)

    return out


def _run_step7b(step7b_script: Path, trade_csv: Path, signals_parquet: Optional[Path], *, verbose: bool) -> int:
    cmd = [sys.executable, str(step7b_script), "--step7-csv", str(trade_csv)]

    if signals_parquet is not None:
        cmd += ["--signals-parquet", str(signals_parquet)]
    if verbose:
        cmd.append("--verbose")
    print(f"[step7] Auto-running step7b: {' '.join(cmd)}")
    return subprocess.call(cmd)


def maybe_run_step7b(p: Params, trade_path: Path) -> None:
    """Best-effort runner for Step 7b (post-processing)."""
    if getattr(p, "no_step7b", False):
        if p.verbose:
            print("[step7] Step7b auto-run disabled via --no-step7b")
        return
    if bool(p.skip_step7b):
        if p.verbose:
            print("[step7] skip_step7b enabled; not running step7b")
        return

    scripts_dir = Path(__file__).resolve().parent

    # Resolve candidate script
    candidate: Optional[Path] = None
    if p.step7b_script:
        candidate = (scripts_dir / p.step7b_script).resolve()
        if not candidate.exists():
            msg = f"Step7b script not found: {candidate}"
            if p.strict_step7b:
                raise SystemExit(msg)
            if p.verbose:
                print(f"[step7] {msg}; skipping step7b")
            return
    else:
        cands = sorted(scripts_dir.glob("step7b_*.py"))
        if len(cands) == 0:
            if p.verbose:
                print("[step7] step7b script not found; continuing")
            return
        candidate = cands[0].resolve()
        if len(cands) > 1 and p.verbose:
            more = ", ".join([c.name for c in cands[1:]])
            print(f"[step7] Multiple step7b scripts found. Using {candidate.name}. Others: {more}")

    # Highest priority: explicit CLI override
    sig = p.step7b_signals_parquet

    # Else auto-detect in a safe order
    if sig is None:
        candidates = [
            Path("HoneyDew/data/signals/step5b_enriched_history.parquet"),
            Path("HoneyDew/data/signals/step5_universe_history.parquet"),
        ]
        for c in candidates:
            if c.exists():
                sig = c
                break

    rc = _run_step7b(candidate, trade_path, sig, verbose=p.verbose)
    if rc != 0:
        msg = f"[step7] Step7b failed (exit={rc}): {candidate.name}"
        if p.strict_step7b:
            raise SystemExit(msg)
        print(msg + "; continuing")


def main() -> int:
    p = parse_args()
    p.out_dir.mkdir(parents=True, exist_ok=True)

    # Determine tier suffix from input CSV filename
    tier = ""
    name = str(p.in_csv)
    if "T1" in name.upper():
        tier = "_T1"
    elif "T2" in name.upper():
        tier = "_T2"

    df = load_step5(p)
    review = df.copy() if (p.show_all or p.total_review <= 0) else select_review_universe(df, p)
    if p.show_all or p.total_review <= 0:
        review = review.copy()
        review["review_rank"] = np.arange(1, len(review) + 1)

    market_risk_mult, market_risk_src = load_market_risk_mult(p)
    trade_sheet = build_trade_sheet(review, p)
    orders = build_execution_orders(trade_sheet, p)

    trade_path = p.out_dir / f"step7_trade_sheet_{p.asof_date}{tier}.csv"
    orders_path = p.out_dir / f"step7_orders_{p.asof_date}{tier}.csv"

    trade_sheet.to_csv(trade_path, index=False)
    orders.to_csv(orders_path, index=False)

    # Optional: auto-run Step 7b post-processing
    maybe_run_step7b(p, trade_path=trade_path)

    if p.verbose:
        print(f"Input: {p.in_csv}")
        print(f"Rows in Step 5: {len(df)}")
        print(f"Rows selected for review: {len(review)}")
        base_rb = per_trade_risk_budget(p)
        print(f"Market risk_mult: {market_risk_mult} (source: {market_risk_src})")
        print(f"Per-trade risk budget: base={base_rb:.2f} effective={base_rb * market_risk_mult:.2f}")
        n_ready = int(((trade_sheet["action_tier"] == 2) & (trade_sheet["readiness_pass"] == 1) & (trade_sheet["shares"] > 0)).sum())
        print(f"Trade-now rows ready: {n_ready}")
        print(f"Trade sheet written: {trade_path}")
        print(f"Orders written: {orders_path}")

        cols = [
            "ticker",
            "side",
            "action_tier",
            "watch_score",
            "final_score",
            "qr_score",
            "timing_score",
            "squeeze_score",
            "squeeze_boost",
            "days_since_signal",
            "entry_price",
            "stop_price",
            "shares",
            "notional",
            "market_risk_mult",
            "effective_risk_budget_dollars",
            "alloc_risk_budget_dollars",
            "fill_reason",
            "entry_price_source",
            "readiness_pass",
            "readiness_fail_reason",
            "why",
        ]
        cols = [c for c in cols if c in trade_sheet.columns]
        print("\nTop (trade sheet):")
        print(trade_sheet[cols].head(min(25, len(trade_sheet))).to_string(index=False))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
