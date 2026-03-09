

#!/usr/bin/env python3
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import sys
import subprocess
from pathlib import Path
from typing import Dict, List, Tuple, Optional

import numpy as np
import pandas as pd

try:
    from step5_signal_config import (
        CLASS_PRIORITY as STEP5_CLASS_PRIORITY,
        KELLY_PRIORS as STEP5_KELLY_PRIORS,
        RISK_SETTINGS as STEP5_RISK_SETTINGS,
    )
except Exception:
    STEP5_CLASS_PRIORITY = {
        "LONG_ELITE": 700,
        "SKIP_TIER_A": 690,
        "SKIP_TIER_B": 680,
        "SKIP_TIER_C": 670,
        "COVERAGE_PREMIUM_B": 660,
        "COVERAGE_PREMIUM_A": 650,
        "COVERAGE": 500,
        "SHORT_PREMIUM": 450,
        "SHORT_STD": 100,
        "SKIP": 0,
        "UNCLASSIFIED": 0,
    }
    STEP5_KELLY_PRIORS = {
        "LONG_ELITE": {"p": 0.919, "avg_win": 0.0634, "avg_loss": 0.0162},
        "LONG_ELITE_SIZEUP": {"p": 0.919, "avg_win": 0.0751, "avg_loss": 0.0162},
        "SKIP_TIER_A": {"p": 0.950, "avg_win": 0.0360, "avg_loss": 0.0100},
        "SKIP_TIER_B": {"p": 0.950, "avg_win": 0.0440, "avg_loss": 0.0100},
        "SKIP_TIER_C": {"p": 0.900, "avg_win": 0.0470, "avg_loss": 0.0150},
        "COVERAGE_PREMIUM_A": {"p": 0.917, "avg_win": 0.0617, "avg_loss": 0.0158},
        "COVERAGE_PREMIUM_B": {"p": 0.941, "avg_win": 0.0673, "avg_loss": 0.0035},
        "COVERAGE": {"p": 0.587, "avg_win": 0.0950, "avg_loss": 0.0800},
        "SHORT_PREMIUM": {"p": 0.900, "avg_win": 0.0400, "avg_loss": 0.0200},
        "SHORT_STD": {"p": 0.600, "avg_win": 0.0118, "avg_loss": 0.0190},
    }
    STEP5_RISK_SETTINGS = {
        "kelly_fraction": 0.25,
        "kelly_clip_max": 0.15,
        "default_p": 0.50,
        "default_avg_win": 0.03,
        "default_avg_loss": 0.03,
    }


@dataclass
class Params:
    in_csv: Path
    out_dir: Path
    asof_date: str

    # Daily review selection
    total_review: int
    max_tier2: int
    max_tier1: int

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
    portfolio_risk_pct: float
    enforce_policy_gates: bool
    enforce_slippage_cap: bool
    enforce_portfolio_risk_cap: bool
    max_positions: int
    max_long_positions: int
    max_short_positions: int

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
    write_trade_sheet_output: bool
    write_blocked_output: bool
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
    "entry_signal",
    "watch_signal",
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


SHIPPING_CLUSTER_TICKERS = {
    "FRO",
    "TRMD",
    "ASC",
    "STNG",
    "TNK",
    "LPG",
    "EURN",
    "DHT",
    "HAFNI",
}


LONG_CLASS_PRIORITY = {
    "LONG_ELITE",
    "SKIP_TIER_A",
    "SKIP_TIER_B",
    "SKIP_TIER_C",
    "COVERAGE_PREMIUM_B",
    "COVERAGE_PREMIUM_A",
    "COVERAGE",
}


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

    ap.add_argument("--total-review", default=10, type=int, help="Deprecated in uncapped mode (ignored).")
    ap.add_argument(
        "--top-k",
        type=int,
        default=None,
        help="Deprecated in uncapped mode (ignored).",
    )
    ap.add_argument("--max-tier2", default=8, type=int, help="Deprecated in uncapped mode (ignored).")
    ap.add_argument("--max-tier1", default=5, type=int, help="Watchlist cap in review sheet (entry signals remain uncapped).")
    ap.add_argument("--include-tier0", action="store_true", help="Deprecated in uncapped mode (ignored).")
    ap.add_argument("--no-trade-sheet-output", action="store_true", help="Do not write step7_trade_sheet_*.csv output file.")
    ap.add_argument("--no-blocked-output", action="store_true", help="Do not write step7_blocked_*.csv output file.")

    # Side filtering and minimum-trades logic
    ap.add_argument("--side", default="BOTH", choices=["LONG", "SHORT", "BOTH"], help="Filter allocation by side. STILL computes plans for all rows.")
    ap.add_argument("--min-trades", default=0, type=int, help="If >0, ensure at least this many allocated trades (optionally filled from WATCH/RESEARCH).")
    ap.add_argument("--fill-min-trades-from", default="NONE", choices=["NONE", "WATCH", "RESEARCH"], help="If allocated trades < min-trades, optionally fill from WATCH (tier1) or RESEARCH (tier0).")
    ap.add_argument("--fill-risk-mult", default=0.25, type=float, help="When filling (non-tier2), risk budget multiplier (e.g., 0.25 = quarter size).")
    ap.add_argument("--show-all", action="store_true", help="Deprecated in uncapped mode (always full review universe).")

    ap.add_argument("--equity", default=50000.0, type=float, help="Account equity; used if risk-dollars is 0")
    ap.add_argument("--risk-pct", default=0.0075, type=float, help="Per-trade risk as fraction of equity (0.0075 = 0.75%%)")
    ap.add_argument("--risk-dollars", default=0.0, type=float, help="Per-trade fixed risk dollars (overrides equity*risk-pct)")
    ap.add_argument("--regime-csv", default="", type=str, help="Optional Step 4 market regime CSV. If provided, risk budget is scaled by risk_mult.")
    ap.add_argument("--strict-regime", action="store_true", help="If set and --regime-csv is provided but cannot be read, exit with error instead of falling back to risk_mult=1.0")
    ap.add_argument("--portfolio-risk-pct", default=0.04, type=float, help="Maximum aggregate risk budget as pct of equity.")
    ap.add_argument(
        "--disable-policy-gates",
        action="store_true",
        help="Disable Step7 policy gates (quality/lane/regime/short-class checks).",
    )
    ap.add_argument(
        "--disable-slippage-cap",
        action="store_true",
        help="Disable Step7 slippage-cap readiness check.",
    )
    ap.add_argument(
        "--disable-portfolio-risk-cap",
        action="store_true",
        help="Disable Step7 portfolio aggregate risk cap.",
    )
    ap.add_argument(
        "--disable-all-caps",
        action="store_true",
        help="Disable policy/slippage/portfolio caps together.",
    )
    ap.add_argument("--max-positions", default=5, type=int, help="Deprecated in uncapped mode (ignored).")
    ap.add_argument("--max-long-positions", default=None, type=int, help="Deprecated in uncapped mode (ignored).")
    ap.add_argument("--max-short-positions", default=None, type=int, help="Deprecated in uncapped mode (ignored).")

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
        portfolio_risk_pct=float(a.portfolio_risk_pct),
        enforce_policy_gates=not bool(a.disable_all_caps or a.disable_policy_gates),
        enforce_slippage_cap=not bool(a.disable_all_caps or a.disable_slippage_cap),
        enforce_portfolio_risk_cap=not bool(a.disable_all_caps or a.disable_portfolio_risk_cap),
        max_positions=int(a.max_positions),
        max_long_positions=int(a.max_long_positions) if a.max_long_positions is not None else int(a.max_positions),
        max_short_positions=int(a.max_short_positions) if a.max_short_positions is not None else int(a.max_positions),
        slippage_cap_pct=float(a.slippage_cap_pct),
        slippage_atr_mult=float(a.slippage_atr_mult),
        stop_buffer_atr_mult=float(a.stop_buffer_atr_mult),
        stop_buffer_min_pct=float(a.stop_buffer_min_pct),
        entry_type=str(a.entry_type).upper(),
        time_stop_days=int(a.time_stop_days),
        include_tier0=bool(a.include_tier0),
        write_trade_sheet_output=not bool(a.no_trade_sheet_output),
        write_blocked_output=not bool(a.no_blocked_output),
        verbose=bool(a.verbose),
        skip_step7b=bool(a.skip_step7b),
        step7b_signals_parquet=Path(a.step7b_signals_parquet) if str(a.step7b_signals_parquet).strip() else None,
        no_step7b=bool(a.no_step7b),
        step7b_script=str(a.step7b_script).strip() if str(a.step7b_script).strip() else None,
        strict_step7b=bool(a.strict_step7b),
    )


def load_step5(p: Params) -> pd.DataFrame:
    df = pd.read_csv(p.in_csv)

    # Guard against accidental duplicate headers from upstream CSV merges.
    if df.columns.duplicated().any():
        df = df.loc[:, ~df.columns.duplicated(keep="first")].copy()

    missing = [c for c in REQUIRED_COLS if c not in df.columns]
    if missing:
        raise SystemExit(f"Step 5 CSV missing required columns: {missing}")

    # Coerce important fields
    df["action_tier"] = pd.to_numeric(df["action_tier"], errors="coerce").fillna(0).astype(int)
    df["watch_score"] = pd.to_numeric(df["watch_score"], errors="coerce").fillna(0.0).astype(float)
    df["watch_rank"] = pd.to_numeric(df["watch_rank"], errors="coerce").fillna(0).astype(int)
    df["entry_signal"] = pd.to_numeric(df["entry_signal"], errors="coerce").fillna(0).astype(int)
    df["watch_signal"] = pd.to_numeric(df["watch_signal"], errors="coerce").fillna(0).astype(int)

    for c in ["last_close", "atr_pct", "long_trigger", "short_trigger", "anchored_vwap", "range_high", "range_low", "vwap_unpinned"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")

    # Normalize strings
    for c in ["ticker", "entry_regime", "lane_norm", "entry_direction", "why"]:
        df[c] = df[c].astype(str)

    df["ticker"] = df["ticker"].str.upper().str.strip()
    bad_ticker = df["ticker"].isin({"", "NAN", "NONE", "NULL"})
    if bad_ticker.any():
        df = df.loc[~bad_ticker].copy()

    df["entry_regime"] = df["entry_regime"].str.upper().str.strip()
    df["lane_norm"] = df["lane_norm"].str.upper().str.strip()
    df["entry_direction"] = df["entry_direction"].str.upper().str.strip()

    # Step5 classing fields (fallback-safe for older files).
    if "signal_class" not in df.columns:
        df["signal_class"] = "UNCLASSIFIED"
    df["signal_class"] = df["signal_class"].astype(str).str.upper().str.strip()

    if "book" not in df.columns:
        df["book"] = ""
    df["book"] = df["book"].astype(str).str.upper().str.strip()

    if "quality_score" not in df.columns:
        df["quality_score"] = np.nan
    df["quality_score"] = pd.to_numeric(df["quality_score"], errors="coerce")

    if "class_priority" not in df.columns:
        df["class_priority"] = df["signal_class"].map(STEP5_CLASS_PRIORITY).fillna(0)
    df["class_priority"] = pd.to_numeric(df["class_priority"], errors="coerce").fillna(0).astype(int)

    if "short_allowed" not in df.columns:
        # Conservative fallback: only SHORT_PREMIUM is short-eligible.
        df["short_allowed"] = (df["signal_class"] == "SHORT_PREMIUM").astype(int)
    df["short_allowed"] = pd.to_numeric(df["short_allowed"], errors="coerce").fillna(0).astype(int)

    if "size_mult" not in df.columns:
        df["size_mult"] = 1.0
    df["size_mult"] = pd.to_numeric(df["size_mult"], errors="coerce").fillna(1.0)

    if "target_hold_bdays" not in df.columns:
        df["target_hold_bdays"] = 0
    df["target_hold_bdays"] = pd.to_numeric(df["target_hold_bdays"], errors="coerce").fillna(0).astype(int)

    if "rr_expected" not in df.columns:
        df["rr_expected"] = np.nan
    df["rr_expected"] = pd.to_numeric(df["rr_expected"], errors="coerce")

    if "market_regime" not in df.columns:
        df["market_regime"] = df["entry_regime"]
    df["market_regime"] = df["market_regime"].astype(str).str.upper().str.strip()

    if "market_regime_score" not in df.columns:
        df["market_regime_score"] = np.nan
    df["market_regime_score"] = pd.to_numeric(df["market_regime_score"], errors="coerce")

    if "is_peak_bull" not in df.columns:
        df["is_peak_bull"] = ((df["market_regime"] == "BULL") & (df["market_regime_score"] >= 90)).astype(int)
    df["is_peak_bull"] = pd.to_numeric(df["is_peak_bull"], errors="coerce").fillna(0).astype(int)

    # Trend guardrail fields from Step5 (fallback-safe for older files).
    for c in ["sma20_dist", "sma50_dist", "sma200_dist", "sma50_vs_200", "dd_52w", "sma200_slope_20d"]:
        if c not in df.columns:
            df[c] = np.nan
        df[c] = pd.to_numeric(df[c], errors="coerce")
    for c in ["is_clear_downtrend", "is_strong_downtrend", "is_clear_uptrend", "is_strong_uptrend"]:
        if c not in df.columns:
            df[c] = 0
        df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0).astype(int)

    for c in ["sector", "gics_sector", "industry"]:
        if c not in df.columns:
            df[c] = ""
        df[c] = df[c].astype(str)

    # Ensure watch_direction exists and is string
    if "watch_direction" not in df.columns:
        df["watch_direction"] = ""
    else:
        df["watch_direction"] = df["watch_direction"].astype(str)

    # Ensure vwap_dist_pct exists and is numeric
    if "vwap_dist_pct" not in df.columns:
        df["vwap_dist_pct"] = np.nan
    df["vwap_dist_pct"] = pd.to_numeric(df["vwap_dist_pct"], errors="coerce")

    # V6 system metadata (fallback-safe for older files).
    if "v6_system_id" not in df.columns:
        df["v6_system_id"] = ""
    df["v6_system_id"] = df["v6_system_id"].astype(str).str.strip()
    if "v6_system_name" not in df.columns:
        df["v6_system_name"] = ""
    df["v6_system_name"] = df["v6_system_name"].astype(str).str.strip()
    if "v6_priority" not in df.columns:
        df["v6_priority"] = np.nan
    df["v6_priority"] = pd.to_numeric(df["v6_priority"], errors="coerce")
    if "v6_stop_loss_pct" not in df.columns:
        df["v6_stop_loss_pct"] = np.nan
    df["v6_stop_loss_pct"] = pd.to_numeric(df["v6_stop_loss_pct"], errors="coerce")
    if "v6_wr_prior" not in df.columns:
        df["v6_wr_prior"] = np.nan
    df["v6_wr_prior"] = pd.to_numeric(df["v6_wr_prior"], errors="coerce")
    if "v6_version" not in df.columns:
        df["v6_version"] = ""
    df["v6_version"] = df["v6_version"].astype(str).str.strip()
    if "is_short_to_long_converted" not in df.columns:
        sid_u = df.get("v6_system_id", "").astype(str).str.upper().str.strip()
        df["is_short_to_long_converted"] = sid_u.isin({"S2_SHORT_TO_LONG", "S2X_SHORT_TO_LONG"}).astype(int)
    df["is_short_to_long_converted"] = pd.to_numeric(df["is_short_to_long_converted"], errors="coerce").fillna(0).astype(int)
    if "v6_direction" not in df.columns:
        df["v6_direction"] = ""
    df["v6_direction"] = df["v6_direction"].astype(str).str.upper().str.strip()
    if "v6_sector" not in df.columns:
        df["v6_sector"] = np.nan
    df["v6_sector"] = pd.to_numeric(df["v6_sector"], errors="coerce")
    if "v6_quality_score" not in df.columns:
        df["v6_quality_score"] = np.nan
    df["v6_quality_score"] = pd.to_numeric(df["v6_quality_score"], errors="coerce")
    if "v6_ats_phase_label" not in df.columns:
        df["v6_ats_phase_label"] = ""
    df["v6_ats_phase_label"] = df["v6_ats_phase_label"].astype(str).str.upper().str.strip()
    df["v6_priority_sort"] = pd.to_numeric(df["v6_priority"], errors="coerce").fillna(9999.0)

    # Ensure best-first ordering exists even if file is not sorted.
    # class_priority is the primary driver after Step5 class tagging.
    df = df.sort_values(
        ["v6_priority_sort", "class_priority", "action_tier", "watch_score", "watch_rank"],
        ascending=[True, False, False, False, True],
        kind="mergesort",
    )

    return df


def select_review_universe(df: pd.DataFrame, p: Params) -> pd.DataFrame:
    # Keep all executable entry signals, and only a small watch tail for visibility.
    out = df.copy()
    out = out.sort_values(
        ["v6_priority_sort", "class_priority", "quality_score", "watch_score", "watch_rank"],
        ascending=[True, False, False, False, True],
        kind="mergesort",
    )
    out = out.drop_duplicates(subset=["ticker", "entry_direction"], keep="first")

    entry = out[out["entry_signal"].fillna(0).astype(int) == 1].copy()
    entry["review_source"] = "ENTRY"

    watch_cap = max(0, int(getattr(p, "max_tier1", 0)))
    watch = out[
        (out["entry_signal"].fillna(0).astype(int) != 1)
        & (out["watch_signal"].fillna(0).astype(int) == 1)
    ].copy()

    if not entry.empty and not watch.empty:
        entry_keys = entry[["ticker", "entry_direction"]].drop_duplicates().copy()
        entry_keys["_has_entry"] = 1
        watch = watch.merge(entry_keys, on=["ticker", "entry_direction"], how="left")
        watch = watch[watch["_has_entry"].isna()].drop(columns=["_has_entry"], errors="ignore")

    if watch_cap > 0 and not watch.empty:
        watch = watch.head(watch_cap).copy()
        watch["review_source"] = "WATCH"
    else:
        watch = watch.iloc[0:0].copy()

    review = pd.concat([entry, watch], ignore_index=True)
    review["review_rank"] = np.arange(1, len(review) + 1)
    return review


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
      - else, fall back to 1.0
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
        if not np.isfinite(rm) or rm <= 0:
            raise ValueError("missing/invalid risk_mult")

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
        return 1.0, f"fallback(1.0) due to: {e}"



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
    if "BULL" in bb:
        return "LONG"
    if "BEAR" in bb:
        return "SHORT"

    return "SKIP"


def _effective_regime(row: pd.Series) -> str:
    rg = str(row.get("market_regime", "")).upper().strip()
    if rg:
        return rg
    return str(row.get("entry_regime", "")).upper().strip()


def _regime_size_mult(row: pd.Series, side: str) -> float:
    # Requested long sizing policy: NEUTRAL=1.00, BULL=0.80, peak bull=0.65.
    # Shorts are already heavily filtered and keep 1.0 budget here.
    if str(side).upper().strip() != "LONG":
        return 1.0
    regime = _effective_regime(row)
    is_peak = int(pd.to_numeric(row.get("is_peak_bull"), errors="coerce")) == 1
    if regime == "BULL":
        return 0.65 if is_peak else 0.80
    return 1.0


def _sector_bucket(row: pd.Series) -> str:
    t = str(row.get("ticker", "")).upper().strip()
    if t in SHIPPING_CLUSTER_TICKERS:
        return "SHIPPING_CLUSTER"
    for c in ("gics_sector", "sector", "industry"):
        v = str(row.get(c, "")).strip().upper()
        if v and v not in {"NAN", "NONE"}:
            return v
    return ""


def _kelly_metrics_for_class(signal_class: str) -> Tuple[float, float, float, float, float]:
    sc = str(signal_class or "").upper().strip()
    pri = STEP5_KELLY_PRIORS.get(sc, {})
    p = _safe_float(pri.get("p"), default=_safe_float(STEP5_RISK_SETTINGS.get("default_p"), default=0.5))
    avg_win = _safe_float(pri.get("avg_win"), default=_safe_float(STEP5_RISK_SETTINGS.get("default_avg_win"), default=0.03))
    avg_loss = _safe_float(pri.get("avg_loss"), default=_safe_float(STEP5_RISK_SETTINGS.get("default_avg_loss"), default=0.03))

    if not np.isfinite(p):
        p = 0.5
    if not np.isfinite(avg_win) or avg_win <= 0:
        avg_win = 0.03
    if not np.isfinite(avg_loss) or avg_loss <= 0:
        avg_loss = 0.03

    b = float(avg_win / avg_loss) if avg_loss > 0 else 1.0
    f_star = float(p - ((1.0 - p) / b)) if b > 0 else 0.0
    deploy = _safe_float(STEP5_RISK_SETTINGS.get("kelly_fraction"), default=0.25)
    clip_max = _safe_float(STEP5_RISK_SETTINGS.get("kelly_clip_max"), default=0.15)
    frac_raw = float(max(0.0, deploy) * max(0.0, f_star))
    frac = float(min(max(0.0, frac_raw), max(0.0, clip_max)))
    return float(p), float(avg_win), float(avg_loss), float(f_star), float(frac)


def compute_alloc_risk_budget(
    row: pd.Series,
    p: Params,
    side: str,
    market_risk_mult: float,
) -> Dict[str, float]:
    equity = float(max(0.0, _safe_float(p.equity, default=0.0)))
    # Per-position hard cap remains the existing risk budget from CLI defaults.
    pos_risk_cap = float(max(0.0, per_trade_risk_budget(p)))
    signal_class = str(row.get("signal_class", "")).upper().strip()
    class_mult = float(pd.to_numeric(row.get("size_mult"), errors="coerce")) if np.isfinite(pd.to_numeric(row.get("size_mult"), errors="coerce")) else 1.0
    regime_mult = float(max(0.0, _regime_size_mult(row, side))) * float(max(0.0, market_risk_mult))

    p_prior, avg_win, avg_loss, f_star, kelly_fraction = _kelly_metrics_for_class(signal_class)
    kelly_dollar_raw = float(kelly_fraction) * float(equity) * float(max(0.0, class_mult)) * float(max(0.0, regime_mult))

    # Keep legacy fixed-risk cap as hard clip for safety.
    alloc_risk = min(float(pos_risk_cap), float(kelly_dollar_raw))
    alloc_risk = float(max(0.0, alloc_risk))
    return {
        "signal_class": signal_class,
        "p_prior": float(p_prior),
        "avg_win_prior": float(avg_win),
        "avg_loss_prior": float(avg_loss),
        "kelly_f_star": float(f_star),
        "kelly_fraction": float(kelly_fraction),
        "kelly_dollar_raw": float(kelly_dollar_raw),
        "position_risk_cap_dollars": float(pos_risk_cap),
        "class_mult": float(class_mult),
        "regime_mult": float(regime_mult),
        "alloc_risk_budget_dollars": float(alloc_risk),
    }


def compute_entry_price(row: pd.Series) -> Tuple[float, str, str]:
    """Return (entry_price, side, entry_price_source).

    We always try to produce a planable entry for manual review:
      - Prefer triggers if present
      - Else fall back to last_close

    Side preference order:
      1) entry_direction
      2) watch_direction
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


def _dynamic_stop_cap_pct(row: pd.Series) -> float:
    pct = _safe_float(row.get("v6_stop_loss_pct"), default=np.nan)
    if not np.isfinite(pct) or pct <= 0:
        return np.nan
    return float(pct)


def _apply_dynamic_stop_cap(row: pd.Series, side: str, entry_price: float, stop_price: float, stop_rule: str) -> Tuple[float, str]:
    pct = _dynamic_stop_cap_pct(row)
    if not np.isfinite(pct) or not np.isfinite(entry_price) or entry_price <= 0:
        return stop_price, stop_rule
    side_u = str(side).upper().strip()
    if side_u == "LONG":
        cap_stop = float(entry_price * (1.0 - pct))
        if np.isfinite(stop_price):
            if stop_price < cap_stop:
                return cap_stop, f"{stop_rule}+v6_cap_tightened"
            return stop_price, f"{stop_rule}+v6_cap_keep"
        return cap_stop, "v6_cap_only"
    if side_u == "SHORT":
        cap_stop = float(entry_price * (1.0 + pct))
        if np.isfinite(stop_price):
            if stop_price > cap_stop:
                return cap_stop, f"{stop_rule}+v6_cap_tightened"
            return stop_price, f"{stop_rule}+v6_cap_keep"
        return cap_stop, "v6_cap_only"
    return stop_price, stop_rule


def compute_stop_price(row: pd.Series, p: Params, side: str, entry_price: float = np.nan) -> Tuple[float, str]:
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
            return _apply_dynamic_stop_cap(row, side, entry_price, float(base - buf), "stop_breakout")
        else:
            # LATENT or unknown treated as latent style
            if not np.isfinite(avwap):
                return float("nan"), "stop_missing_vwap"
            return _apply_dynamic_stop_cap(row, side, entry_price, float(avwap - buf), "stop_latent")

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
            return _apply_dynamic_stop_cap(row, side, entry_price, float(base + buf), "stop_breakout")
        else:
            if not np.isfinite(avwap):
                return float("nan"), "stop_missing_vwap"
            return _apply_dynamic_stop_cap(row, side, entry_price, float(avwap + buf), "stop_latent")

    return float("nan"), "stop_bad_side"


def policy_gate_check(row: pd.Series, side: str, *, enforce_policy: bool = True) -> Tuple[int, str]:
    """Hard policy gates owned by Step7 (Step5 only tags)."""
    if side not in {"LONG", "SHORT"}:
        return 0, "bad_direction"
    if not bool(enforce_policy):
        return 1, ""

    signal_class = str(row.get("signal_class", "")).upper().strip()
    v6_system_id = str(row.get("v6_system_id", "")).upper().strip()
    v6_version = str(row.get("v6_version", "")).strip()
    is_v6_short_v61 = v6_system_id.startswith("SHS")
    is_v6_short_v62 = v6_system_id.startswith("SS2_") or (str(v6_version).strip() == "6.2" and side == "SHORT")
    book = str(row.get("book", "")).upper().strip()
    regime = _effective_regime(row)
    entry_regime = str(row.get("entry_regime", "")).upper().strip()
    lane = str(row.get("lane_norm", "")).upper().strip() or str(row.get("lane", "")).upper().strip()
    quality_score = _safe_float(row.get("quality_score"), default=np.nan)
    short_allowed = int(pd.to_numeric(row.get("short_allowed"), errors="coerce")) if np.isfinite(pd.to_numeric(row.get("short_allowed"), errors="coerce")) else 0
    is_clear_downtrend = int(pd.to_numeric(row.get("is_clear_downtrend"), errors="coerce")) if np.isfinite(pd.to_numeric(row.get("is_clear_downtrend"), errors="coerce")) else 0
    is_strong_uptrend = int(pd.to_numeric(row.get("is_strong_uptrend"), errors="coerce")) if np.isfinite(pd.to_numeric(row.get("is_strong_uptrend"), errors="coerce")) else 0

    # Watch-only rows never become executable orders.
    if book == "WATCH":
        return 0, "watch_only"

    if int(row.get("entry_signal", 0)) != 1:
        return 0, "not_entry_signal"

    if side == "SHORT":
        # V6 short suites are pre-gated in Step5. Keep Step7 checks minimal:
        # - v6.2 additionally enforces excluded sectors/quality/phase here.
        if is_v6_short_v61 or is_v6_short_v62:
            if regime != "BULL":
                return 0, "short_regime_not_bull"
            if is_v6_short_v62:
                sec = _safe_float(row.get("v6_sector"), default=np.nan)
                if not np.isfinite(sec):
                    sec = _safe_float(row.get("sector"), default=np.nan)
                if np.isfinite(sec) and int(round(sec)) in {10, 15, 55}:
                    return 0, "short_v62_sector_excluded"

                qv = _safe_float(row.get("v6_quality_score"), default=np.nan)
                if not np.isfinite(qv):
                    qv = quality_score
                if np.isfinite(qv) and int(round(qv)) in {9, 10}:
                    return 0, "short_v62_quality_excluded"

                phase = str(row.get("v6_ats_phase_label", "")).upper().strip()
                if not phase:
                    phase = str(row.get("ats_phase_label", "")).upper().strip()
                if phase == "SATURATED_HIGH":
                    return 0, "short_v62_phase_excluded"
            return 1, ""
        if short_allowed != 1:
            return 0, "short_policy_block"
        if signal_class != "SHORT_PREMIUM":
            return 0, "short_non_premium"
        if is_strong_uptrend == 1:
            return 0, "short_strong_uptrend"
        if regime != "BULL":
            return 0, "short_regime_not_bull"
        if lane and lane != "MID":
            return 0, "short_lane_not_mid"
    elif side == "LONG":
        if np.isfinite(quality_score) and quality_score <= 2:
            return 0, "quality_le_2"
        # Trend guardrail contract:
        # Downtrend flags constrain trend-following/breakout longs only.
        # Latent/reversal longs are allowed to pass.
        if entry_regime == "BREAKOUT" and is_clear_downtrend == 1:
            return 0, "trend_long_clear_downtrend"
        if signal_class in {"LONG_ELITE", "SKIP_TIER_A", "SKIP_TIER_B", "SKIP_TIER_C"}:
            if lane and lane != "B_LATENT":
                return 0, "precision_lane_not_b_latent"
    return 1, ""


def readiness_check(
    row: pd.Series,
    p: Params,
    entry_price: float,
    side: str,
    *,
    enforce_side_filter: bool = True,
    enforce_slippage_cap: bool = True,
) -> Tuple[int, str]:
    # Hard filters for trade-now rows. We still output all rows for review.
    if str(row.get("why", "")).strip().lower() == "download_fail":
        return 0, "download_fail"
    if int(row.get("entry_signal", 0)) != 1:
        return 0, "not_entry_signal"

    # Must have basic fields
    last_close = _safe_float(row.get("last_close"))
    atr_pct = _safe_float(row.get("atr_pct"))
    vwap_unpinned = _safe_float(row.get("vwap_unpinned"))

    if not np.isfinite(entry_price) or entry_price <= 0:
        return 0, "missing_entry_price"
    if not np.isfinite(last_close) or last_close <= 0:
        return 0, "missing_last_close"

    if int(vwap_unpinned) != 1:
        return 0, "vwap_pinned"

    if side not in {"LONG", "SHORT"}:
        return 0, "bad_direction"

    if enforce_side_filter:
        sf = str(p.side or "BOTH").upper().strip()
        if sf in {"LONG", "SHORT"} and side != sf:
            return 0, "side_filter"

    if bool(enforce_slippage_cap):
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
    rows = []
    for _, row in df.iterrows():
        entry_price, side, entry_price_source = compute_entry_price(row)
        stop_price, stop_rule = compute_stop_price(row, p, side, entry_price=entry_price)
        rps, tp1, tp2, tp3 = compute_targets(entry_price, stop_price, side)

        policy_pass, policy_reason = policy_gate_check(row, side, enforce_policy=p.enforce_policy_gates)
        readiness_pass, readiness_fail_reason = readiness_check(
            row,
            p,
            entry_price,
            side,
            enforce_side_filter=True,
            enforce_slippage_cap=p.enforce_slippage_cap,
        )
        gate_pass = int(policy_pass == 1 and readiness_pass == 1)
        blocked_reason = str(policy_reason or readiness_fail_reason or "")

        rr_computed = np.nan
        if np.isfinite(rps) and rps > 0 and np.isfinite(tp2) and np.isfinite(entry_price):
            rr_computed = abs(float(tp2) - float(entry_price)) / float(rps)
        rr_expected = _safe_float(row.get("rr_expected"), default=np.nan)
        rr_final = rr_expected if np.isfinite(rr_expected) else rr_computed

        kelly = compute_alloc_risk_budget(row=row, p=p, side=side, market_risk_mult=float(market_risk_mult))
        regime_mult = float(kelly.get("regime_mult", 1.0))
        class_mult = float(kelly.get("class_mult", 1.0))
        alloc_risk = float(kelly.get("alloc_risk_budget_dollars", 0.0))
        shares = 0
        notional = 0.0
        if gate_pass == 1 and np.isfinite(rps) and rps > 0 and alloc_risk > 0:
            shares = max(0, int(np.floor(alloc_risk / rps)))
            if shares > 0 and np.isfinite(entry_price):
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
                "regime_size_mult": float(_regime_size_mult(row, side)),
                "class_size_mult": float(class_mult),
                "kelly_p_prior": float(kelly.get("p_prior", np.nan)),
                "kelly_avg_win_prior": float(kelly.get("avg_win_prior", np.nan)),
                "kelly_avg_loss_prior": float(kelly.get("avg_loss_prior", np.nan)),
                "kelly_f_star": float(kelly.get("kelly_f_star", np.nan)),
                "kelly_fraction": float(kelly.get("kelly_fraction", np.nan)),
                "kelly_dollar_raw": float(kelly.get("kelly_dollar_raw", np.nan)),
                "position_risk_cap_dollars": float(kelly.get("position_risk_cap_dollars", base_risk_budget)),
                "effective_risk_budget_dollars": float(alloc_risk),
                "alloc_risk_budget_dollars": float(alloc_risk),
                "shares": int(shares),
                "notional": float(notional),
                "tp1": float(tp1) if np.isfinite(tp1) else np.nan,
                "tp2": float(tp2) if np.isfinite(tp2) else np.nan,
                "tp3": float(tp3) if np.isfinite(tp3) else np.nan,
                "time_stop_days": int(row.get("target_hold_bdays", p.time_stop_days) or p.time_stop_days),
                "target_hold_bdays": int(pd.to_numeric(row.get("target_hold_bdays"), errors="coerce")) if np.isfinite(pd.to_numeric(row.get("target_hold_bdays"), errors="coerce")) else int(p.time_stop_days),
                "regime": _effective_regime(row),
                "lane_norm": str(row.get("lane_norm", "")).upper().strip(),
                "watch_score": float(_safe_float(row.get("watch_score"), 0.0)),
                "action_tier": int(row.get("action_tier", 0)),
                "review_rank": int(row.get("review_rank", 0)),
                "signal_class": str(row.get("signal_class", "")).upper().strip(),
                "book": str(row.get("book", "")).upper().strip(),
                "quality_score": float(_safe_float(row.get("quality_score"), default=np.nan)),
                "quality_band": str(row.get("quality_band", "")),
                "class_priority": int(pd.to_numeric(row.get("class_priority"), errors="coerce")) if np.isfinite(pd.to_numeric(row.get("class_priority"), errors="coerce")) else 0,
                "v6_priority": int(pd.to_numeric(row.get("v6_priority"), errors="coerce")) if np.isfinite(pd.to_numeric(row.get("v6_priority"), errors="coerce")) else 9999,
                "v6_system_id": str(row.get("v6_system_id", "")),
                "v6_system_name": str(row.get("v6_system_name", "")),
                "v6_system_scope": str(row.get("v6_system_scope", "")),
                "v6_stop_loss_pct": float(pd.to_numeric(row.get("v6_stop_loss_pct"), errors="coerce")) if np.isfinite(pd.to_numeric(row.get("v6_stop_loss_pct"), errors="coerce")) else np.nan,
                "v6_wr_prior": float(pd.to_numeric(row.get("v6_wr_prior"), errors="coerce")) if np.isfinite(pd.to_numeric(row.get("v6_wr_prior"), errors="coerce")) else np.nan,
                "v6_avg_5d": float(pd.to_numeric(row.get("v6_avg_5d"), errors="coerce")) if np.isfinite(pd.to_numeric(row.get("v6_avg_5d"), errors="coerce")) else np.nan,
                "v6_max_win_5d": float(pd.to_numeric(row.get("v6_max_win_5d"), errors="coerce")) if np.isfinite(pd.to_numeric(row.get("v6_max_win_5d"), errors="coerce")) else np.nan,
                "v6_max_loss_5d": float(pd.to_numeric(row.get("v6_max_loss_5d"), errors="coerce")) if np.isfinite(pd.to_numeric(row.get("v6_max_loss_5d"), errors="coerce")) else np.nan,
                "v6_version": str(row.get("v6_version", "")),
                "is_short_to_long_converted": int(pd.to_numeric(row.get("is_short_to_long_converted"), errors="coerce")) if np.isfinite(pd.to_numeric(row.get("is_short_to_long_converted"), errors="coerce")) else 0,
                "v6_conversion_label": "SHORT_TO_LONG_CONVERTED" if int(pd.to_numeric(row.get("is_short_to_long_converted"), errors="coerce")) == 1 else "",
                "signal_key": str(row.get("signal_key", "")),
                "tier_mode": str(row.get("tier_mode", "")),
                "rr_expected": float(rr_expected) if np.isfinite(rr_expected) else np.nan,
                "rr_final": float(rr_final) if np.isfinite(rr_final) else np.nan,
                "short_allowed": int(pd.to_numeric(row.get("short_allowed"), errors="coerce")) if np.isfinite(pd.to_numeric(row.get("short_allowed"), errors="coerce")) else 0,
                "is_clear_downtrend": int(pd.to_numeric(row.get("is_clear_downtrend"), errors="coerce")) if np.isfinite(pd.to_numeric(row.get("is_clear_downtrend"), errors="coerce")) else 0,
                "is_strong_downtrend": int(pd.to_numeric(row.get("is_strong_downtrend"), errors="coerce")) if np.isfinite(pd.to_numeric(row.get("is_strong_downtrend"), errors="coerce")) else 0,
                "is_clear_uptrend": int(pd.to_numeric(row.get("is_clear_uptrend"), errors="coerce")) if np.isfinite(pd.to_numeric(row.get("is_clear_uptrend"), errors="coerce")) else 0,
                "is_strong_uptrend": int(pd.to_numeric(row.get("is_strong_uptrend"), errors="coerce")) if np.isfinite(pd.to_numeric(row.get("is_strong_uptrend"), errors="coerce")) else 0,
                "readiness_pass": int(gate_pass),
                "readiness_fail_reason": str(blocked_reason),
                "policy_pass": int(policy_pass),
                "policy_fail_reason": str(policy_reason),
                "execution_pass": int(readiness_pass),
                "execution_fail_reason": str(readiness_fail_reason),
                "blocked_reason_code": str(blocked_reason),
                "sector_bucket": _sector_bucket(row),
                "why": str(row.get("why", "")),
                "fill_reason": "",
            }
        )

    out = pd.DataFrame(rows)
    if out.empty:
        # Zero-signal day: keep minimal schema so downstream code can run safely.
        out = pd.DataFrame(
            {
                "ticker": pd.Series(dtype="object"),
                "side": pd.Series(dtype="object"),
                "entry_type": pd.Series(dtype="object"),
                "readiness_pass": pd.Series(dtype="int64"),
                "shares": pd.Series(dtype="int64"),
                "blocked_reason_code": pd.Series(dtype="object"),
            }
        )
        return out

    # Best-first ordering for allocation.
    out = out.sort_values(
        ["readiness_pass", "v6_priority", "class_priority", "rr_final", "quality_score", "watch_score", "review_rank"],
        ascending=[False, True, False, False, False, False, True],
        kind="mergesort",
    )

    # Portfolio-level controls and final allocation pass.
    portfolio_cap = float(max(0.0, p.equity) * max(0.0, p.portfolio_risk_pct)) if p.enforce_portfolio_risk_cap else 0.0
    used_risk = 0.0
    used_positions = 0
    used_long_positions = 0
    used_short_positions = 0
    action_rank = 0

    for idx, r in out.iterrows():
        if int(r.get("readiness_pass", 0)) != 1:
            out.at[idx, "shares"] = 0
            out.at[idx, "notional"] = 0.0
            if not str(r.get("blocked_reason_code", "")).strip():
                out.at[idx, "blocked_reason_code"] = "blocked"
            continue

        side = str(r.get("side", "")).upper().strip()

        alloc_risk = float(pd.to_numeric(r.get("alloc_risk_budget_dollars"), errors="coerce"))
        if not np.isfinite(alloc_risk) or alloc_risk <= 0:
            out.at[idx, "shares"] = 0
            out.at[idx, "notional"] = 0.0
            out.at[idx, "readiness_pass"] = 0
            out.at[idx, "blocked_reason_code"] = "no_risk_budget"
            continue

        if p.enforce_portfolio_risk_cap and portfolio_cap > 0 and (used_risk + alloc_risk) > portfolio_cap:
            out.at[idx, "shares"] = 0
            out.at[idx, "notional"] = 0.0
            out.at[idx, "readiness_pass"] = 0
            out.at[idx, "blocked_reason_code"] = "portfolio_risk_cap"
            continue

        shares = int(pd.to_numeric(r.get("shares"), errors="coerce"))
        if shares <= 0:
            out.at[idx, "readiness_pass"] = 0
            out.at[idx, "blocked_reason_code"] = "zero_shares"
            continue

        used_positions += 1
        if side == "LONG":
            used_long_positions += 1
        elif side == "SHORT":
            used_short_positions += 1
        used_risk += alloc_risk
        action_rank += 1
        out.at[idx, "action_ready_rank"] = action_rank

    if "action_ready_rank" not in out.columns:
        out["action_ready_rank"] = 0
    out["action_ready_rank"] = pd.to_numeric(out["action_ready_rank"], errors="coerce").fillna(0).astype(int)
    out["portfolio_risk_cap_dollars"] = float(portfolio_cap)
    out["portfolio_risk_used_dollars"] = float(used_risk)
    out["max_long_positions"] = 0
    out["max_short_positions"] = 0
    out["used_long_positions"] = int(used_long_positions)
    out["used_short_positions"] = int(used_short_positions)
    return out


def build_execution_orders(trade_sheet: pd.DataFrame) -> pd.DataFrame:
    # Only orders that pass readiness and have shares (including fills)
    t = trade_sheet.copy()
    m = (t["readiness_pass"] == 1) & (t["shares"] > 0)
    t = t[m].copy()

    if len(t) == 0:
        return pd.DataFrame(
            columns=[
                "ticker",
                "side",
                "qty",
                "order_type",
                "entry_price",
                "stop_price",
                "signal_key",
                "v6_system_id",
                "v6_version",
                "is_short_to_long_converted",
                "v6_conversion_label",
            ]
        )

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
            "signal_key": t["signal_key"].astype(str) if "signal_key" in t.columns else "",
            "v6_system_id": t["v6_system_id"].astype(str) if "v6_system_id" in t.columns else "",
            "v6_system_scope": t["v6_system_scope"].astype(str) if "v6_system_scope" in t.columns else "",
            "v6_version": t["v6_version"].astype(str) if "v6_version" in t.columns else "",
            "is_short_to_long_converted": pd.to_numeric(t["is_short_to_long_converted"], errors="coerce").fillna(0).astype(int) if "is_short_to_long_converted" in t.columns else 0,
            "v6_conversion_label": t["v6_conversion_label"].astype(str) if "v6_conversion_label" in t.columns else "",
            "signal_class": t["signal_class"].astype(str) if "signal_class" in t.columns else "",
            "book": t["book"].astype(str) if "book" in t.columns else "",
            "target_hold_bdays": pd.to_numeric(t["target_hold_bdays"], errors="coerce") if "target_hold_bdays" in t.columns else np.nan,
            "kelly_fraction": pd.to_numeric(t["kelly_fraction"], errors="coerce") if "kelly_fraction" in t.columns else np.nan,
            "alloc_risk_budget_dollars": pd.to_numeric(t["alloc_risk_budget_dollars"], errors="coerce") if "alloc_risk_budget_dollars" in t.columns else np.nan,
        }
    )

    # Keep deterministic priority ordering (system priority first, then class/watch).
    out = out.assign(
        _v6=t["v6_priority"].astype(float).values if "v6_priority" in t.columns else 9999.0,
        _cls=t["class_priority"].astype(float).values if "class_priority" in t.columns else 0.0,
        _ws=t["watch_score"].astype(float).values,
    )
    out = out.sort_values(["_v6", "_cls", "_ws", "ticker"], ascending=[True, False, False, True], kind="mergesort").drop(columns=["_v6", "_cls", "_ws"])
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
    review = select_review_universe(df, p)

    market_risk_mult, market_risk_src = load_market_risk_mult(p)
    trade_sheet = build_trade_sheet(review, p)
    orders = build_execution_orders(trade_sheet)

    trade_path = p.out_dir / f"step7_trade_sheet_{p.asof_date}{tier}.csv"
    orders_path = p.out_dir / f"step7_orders_{p.asof_date}{tier}.csv"
    blocked_path = p.out_dir / f"step7_blocked_{p.asof_date}{tier}.csv"

    if p.write_trade_sheet_output:
        trade_sheet.to_csv(trade_path, index=False)
    orders.to_csv(orders_path, index=False)
    blocked = trade_sheet[trade_sheet["readiness_pass"].fillna(0).astype(int) == 0].copy()
    if p.write_blocked_output:
        blocked.to_csv(blocked_path, index=False)

    # Optional: auto-run Step 7b post-processing
    if p.write_trade_sheet_output:
        maybe_run_step7b(p, trade_path=trade_path)
    elif p.verbose:
        print("[step7] Step7b auto-run skipped (trade sheet output disabled).")

    if p.verbose:
        print(f"Input: {p.in_csv}")
        print(f"Rows in Step 5: {len(df)}")
        print(f"Rows selected for review: {len(review)}")
        base_rb = per_trade_risk_budget(p)
        print(f"Market risk_mult: {market_risk_mult} (source: {market_risk_src})")
        print(f"Per-trade risk budget: base={base_rb:.2f} effective={base_rb * market_risk_mult:.2f}")
        n_ready = int(((trade_sheet["readiness_pass"] == 1) & (trade_sheet["shares"] > 0)).sum())
        print(f"Trade-now rows ready: {n_ready}")
        if p.write_trade_sheet_output:
            print(f"Trade sheet written: {trade_path}")
        print(f"Orders written: {orders_path}")
        if p.write_blocked_output:
            print(f"Blocked written: {blocked_path}")

        cols = [
            "ticker",
            "side",
            "action_tier",
            "watch_score",
            "signal_class",
            "quality_score",
            "rr_final",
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
            "blocked_reason_code",
            "readiness_fail_reason",
            "why",
        ]
        cols = [c for c in cols if c in trade_sheet.columns]
        print("\nTop (trade sheet):")
        print(trade_sheet[cols].head(min(25, len(trade_sheet))).to_string(index=False))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
