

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

    # Side filtering and minimum-trades logic
    ap.add_argument("--side", default="BOTH", choices=["LONG", "SHORT", "BOTH"], help="Filter allocation by side. STILL computes plans for all rows.")
    ap.add_argument("--min-trades", default=0, type=int, help="If >0, ensure at least this many allocated trades (optionally filled from WATCH/RESEARCH).")
    ap.add_argument("--fill-min-trades-from", default="NONE", choices=["NONE", "WATCH", "RESEARCH"], help="If allocated trades < min-trades, optionally fill from WATCH (tier1) or RESEARCH (tier0).")
    ap.add_argument("--fill-risk-mult", default=0.25, type=float, help="When filling (non-tier2), risk budget multiplier (e.g., 0.25 = quarter size).")
    ap.add_argument("--show-all", action="store_true", help="Ignore review caps and output a plan for ALL rows.")

    ap.add_argument("--equity", default=0.0, type=float, help="Account equity; used if risk-dollars is 0")
    ap.add_argument("--risk-pct", default=0.0, type=float, help="Per-trade risk as fraction of equity (0.01 = 1%)")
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

    df["entry_regime"] = df["entry_regime"].str.upper().str.strip()
    df["lane_norm"] = df["lane_norm"].str.upper().str.strip()
    df["entry_direction"] = df["entry_direction"].str.upper().str.strip()

    # Ensure watch_direction exists and is string
    if "watch_direction" not in df.columns:
        df["watch_direction"] = ""
    else:
        df["watch_direction"] = df["watch_direction"].astype(str)

    # Ensure vwap_dist_pct exists and is numeric
    if "vwap_dist_pct" not in df.columns:
        df["vwap_dist_pct"] = np.nan
    df["vwap_dist_pct"] = pd.to_numeric(df["vwap_dist_pct"], errors="coerce")

    # Ensure best-first ordering exists even if file is not sorted
    df = df.sort_values(["action_tier", "watch_score", "watch_rank"], ascending=[False, False, True], kind="mergesort")

    return df


def select_review_universe(df: pd.DataFrame, p: Params) -> pd.DataFrame:
    # Tier 2 first, then tier 1, then optionally tier 0
    t2_all = df[df["action_tier"] == 2].copy()

    def _pre_ready(r: pd.Series) -> int:
        entry_price, side, _ = compute_entry_price(r)
        last_close = _safe_float(r.get("last_close"))
        atr_pct = _safe_float(r.get("atr_pct"))
        vwap_unpinned = _safe_float(r.get("vwap_unpinned"))

        # Tier2 candidates must come from true Step 5 entry signals.
        if int(r.get("entry_signal", 0)) != 1:
            return 0

        if side not in {"LONG", "SHORT"}:
            return 0
        if int(vwap_unpinned) != 1:
            return 0
        if not (np.isfinite(entry_price) and entry_price > 0 and np.isfinite(last_close) and last_close > 0):
            return 0

        absdiff = abs(entry_price - last_close)
        cap1 = p.slippage_cap_pct * last_close
        cap2 = p.slippage_atr_mult * _clip_nonneg(atr_pct) * last_close
        cap = min(cap1, cap2) if (cap2 and cap2 > 0) else cap1
        if absdiff > cap:
            return 0
        return 1

    pre_ready = t2_all.apply(_pre_ready, axis=1)
    if isinstance(pre_ready, pd.DataFrame):
        # Defensive: some malformed inputs can cause row-apply to return frame-like output.
        pre_ready = pre_ready.iloc[:, 0]
    pre_ready = pd.to_numeric(pre_ready, errors="coerce").fillna(0).astype(int)
    tier2_limit = max(0, p.max_tier2)

    t2_ready = t2_all.loc[pre_ready == 1].copy().head(tier2_limit)
    if len(t2_ready) < tier2_limit:
        need = tier2_limit - len(t2_ready)
        remaining = t2_all[~t2_all.index.isin(t2_ready.index)].copy().head(max(0, need))
        t2 = pd.concat([t2_ready, remaining], axis=0)
    else:
        t2 = t2_ready

    t1 = df[df["action_tier"] == 1].copy().head(max(0, p.max_tier1))

    out = pd.concat([t2, t1], axis=0)

    if len(out) < p.total_review and p.include_tier0:
        need = p.total_review - len(out)
        t0 = df[df["action_tier"] == 0].copy().head(max(0, need))
        out = pd.concat([out, t0], axis=0)

    # If still short (no tier0 requested or no rows), keep what we have
    out = out.drop_duplicates(subset=["ticker"], keep="first")
    out = out.head(max(0, p.total_review)).copy()

    # Re-rank within the review subset
    out = out.sort_values(["action_tier", "watch_score", "watch_rank"], ascending=[False, False, True], kind="mergesort")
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
    if int(row.get("action_tier", 0)) == 2 and int(row.get("entry_signal", 0)) != 1:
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

        readiness_pass, readiness_fail_reason = readiness_check(row, p, entry_price, side, enforce_side_filter=True)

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
                "action_tier": int(row.get("action_tier", 0)),
                "review_rank": int(row.get("review_rank", 0)),
                "readiness_pass": int(readiness_pass),
                "readiness_fail_reason": str(readiness_fail_reason),
                "why": str(row.get("why", "")),
                "fill_reason": "",
            }
        )

    out = pd.DataFrame(rows)
    # Best-first ordering: action_tier desc, watch_score desc, review_rank asc
    out = out.sort_values(["action_tier", "watch_score", "review_rank"], ascending=[False, False, True], kind="mergesort")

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

    if min_trades > 0 and allocated_count < min_trades and fill_from in {"WATCH", "RESEARCH"}:
        need = min_trades - allocated_count

        if fill_from == "WATCH":
            pool = out[out["action_tier"].astype(int) == 1].copy()
            fill_tag = "FILL_WATCH"
        else:
            pool = out[out["action_tier"].astype(int) == 0].copy()
            fill_tag = "FILL_RESEARCH"

        pool = pool[_eligible_fill_mask(pool)].copy()
        # Best-first by same ordering already present
        pool = pool.sort_values(["watch_score", "review_rank"], ascending=[False, True], kind="mergesort")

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


def build_execution_orders(trade_sheet: pd.DataFrame) -> pd.DataFrame:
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

    # Keep deterministic priority ordering
    out = out.assign(_pri=t["watch_score"].astype(float).values)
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
    orders = build_execution_orders(trade_sheet)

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
