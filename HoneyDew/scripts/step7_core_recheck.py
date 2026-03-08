#!/usr/bin/env python3
"""HoneyDew Step7 Core intraday recheck engine.

Purpose:
- Re-evaluate Step5 signal rows intraday with fresh market prices.
- Maintain Step114-like state/ledger/tape outputs under data/live/step7_core.
- Entry policy: 1-pass (activate immediately when ready).
- Exit policy: 2-fail (remove after N consecutive recheck failures; default N=2).
"""

from __future__ import annotations

import argparse
import datetime as dt
import math
import os
import sys
import uuid
from pathlib import Path
from typing import Dict, Iterable, List, Tuple

import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from hd_pipeline import atomic_write_csv, atomic_write_json, ensure_columns, validate_table
from step7_rank_allocator import (
    Params as Step7Params,
    _safe_float,
    compute_alloc_risk_budget,
    compute_entry_price,
    compute_stop_price,
    compute_targets,
    infer_side,
    load_market_risk_mult,
    policy_gate_check,
    load_step5,
    per_trade_risk_budget,
    readiness_check,
)

try:
    from step5_signal_config import REPLACEMENT_POLICY
except Exception:
    REPLACEMENT_POLICY = {
        "enabled": True,
        "min_age_bdays": 3,
        "min_rr_edge": 0.50,
        "min_score_edge": 2,
        "same_side_only": True,
        "incoming_allowed_classes": [
            "LONG_ELITE",
            "SKIP_TIER_A",
            "SKIP_TIER_B",
            "SKIP_TIER_C",
            "COVERAGE_PREMIUM_B",
            "COVERAGE_PREMIUM_A",
            "SHORT_PREMIUM",
        ],
        "long_elite_protect_classes": ["LONG_ELITE", "SKIP_TIER_A", "SKIP_TIER_B"],
        "reason_code": "REP_ELITE_UPGRADE",
    }
from utilities.data_access.ohlcv_intraday import get_ohlcv_intraday_15m


STEP7_CORE_CANDIDATES_REQUIRED = ("ticker", "side", "signal_state")
STEP7_CORE_ACTIONS_REQUIRED = ("action", "ticker", "side")
STEP7_CORE_ACTIVE_REQUIRED = ("position_id", "ticker", "side")


def _now_ctx(asof_date: str = "", asof_hhmm: str = "") -> Tuple[str, str, pd.Timestamp]:
    now = pd.Timestamp.now().tz_localize(None)
    d = str(asof_date).strip() or now.strftime("%Y-%m-%d")
    h = str(asof_hhmm).strip() or now.strftime("%H%M")
    return d, h, now


def _append_csv(path: Path, df: pd.DataFrame) -> None:
    if df is None or df.empty:
        return
    old = pd.read_csv(path) if path.exists() and path.stat().st_size > 0 else pd.DataFrame()
    out = pd.concat([old, df], ignore_index=True) if not old.empty else df.copy()
    atomic_write_csv(out, path, index=False)


def _safe_int(x, default: int = 0) -> int:
    try:
        v = int(pd.to_numeric(x, errors="coerce"))
        return v
    except Exception:
        return int(default)


def _age_bdays(entry_date: str, asof_date: str) -> int:
    try:
        ed = np.datetime64(str(entry_date))
        ad = np.datetime64(str(asof_date))
        # business days between + current day bucket minimum 1
        n = int(np.busday_count(ed, ad)) + 1
        return max(1, n)
    except Exception:
        return 1


def _planned_exit_date(entry_date: str, hold_bdays: int) -> str:
    try:
        d0 = np.datetime64(str(entry_date))
        n = max(1, int(hold_bdays))
        # Entry day counts as day-1 hold.
        d1 = np.busday_offset(d0, n - 1, roll="forward")
        return str(pd.Timestamp(d1).date())
    except Exception:
        return ""


def _calc_redd(entry_px: float, mark_px: float, side: str) -> Tuple[float, float]:
    if not np.isfinite(entry_px) or entry_px <= 0 or not np.isfinite(mark_px) or mark_px <= 0:
        return np.nan, np.nan
    s = str(side).upper()
    if s == "SHORT":
        gross = (entry_px / mark_px) - 1.0
    else:
        gross = (mark_px / entry_px) - 1.0
    return float(gross), float(gross)


def _load_positions(path: Path) -> pd.DataFrame:
    if not path.exists() or path.stat().st_size == 0:
        return pd.DataFrame(
            columns=[
                "position_id",
                "ticker",
                "side",
                "entry_ts",
                "entry_date",
                "entry_hhmm",
                "entry_price",
                "entry_score",
                "size_usd",
                "sector",
                "peak_redd",
                "last_redd",
                "last_gross",
                "last_price",
                "last_score",
                "age_bdays",
                "signal_date",
                "stop_loss",
                "target_exit",
                "signal_class",
                "book",
                "quality_score",
                "class_priority",
                "v6_priority",
                "v6_system_id",
                "v6_system_name",
                "v6_system_scope",
                "v6_stop_loss_pct",
                "v6_wr_prior",
                "v6_version",
                "target_hold_bdays",
                "planned_exit_date",
                "rr_expected",
                "rr_final",
                "position_risk_cap_dollars",
                "kelly_fraction",
                "kelly_f_star",
                "kelly_dollar_raw",
                "alloc_risk_budget_dollars",
                "recheck_fail_count",
                "status",
                "entry_run_id",
                "last_update_ts",
                "entry_reason",
                "readiness_fail_reason",
            ]
        )
    df = pd.read_csv(path)
    for c in [
        "entry_price",
        "entry_score",
        "size_usd",
        "peak_redd",
        "last_redd",
        "last_gross",
        "last_price",
        "last_score",
        "age_bdays",
        "stop_loss",
        "target_exit",
        "recheck_fail_count",
        "quality_score",
        "class_priority",
        "v6_priority",
        "v6_stop_loss_pct",
        "v6_wr_prior",
        "target_hold_bdays",
        "rr_expected",
        "rr_final",
        "position_risk_cap_dollars",
        "kelly_fraction",
        "kelly_f_star",
        "kelly_dollar_raw",
        "alloc_risk_budget_dollars",
    ]:
        df[c] = pd.to_numeric(df.get(c), errors="coerce")
    return df


def _close_position_row(
    pos: pd.Series,
    asof_dt: pd.Timestamp,
    asof_date: str,
    asof_hhmm: str,
    reason: str,
) -> Dict[str, object]:
    size_usd = float(pd.to_numeric(pos.get("size_usd"), errors="coerce"))
    redd = float(pd.to_numeric(pos.get("last_redd"), errors="coerce"))
    if not np.isfinite(size_usd):
        size_usd = 0.0
    if not np.isfinite(redd):
        redd = 0.0
    pnl_usd = size_usd * redd
    return {
        "position_id": str(pos.get("position_id", "")),
        "ticker": str(pos.get("ticker", "")),
        "side": str(pos.get("side", "")),
        "v6_system_id": str(pos.get("v6_system_id", "")),
        "v6_system_name": str(pos.get("v6_system_name", "")),
        "v6_system_scope": str(pos.get("v6_system_scope", "")),
        "v6_priority": int(_safe_int(pos.get("v6_priority"), 9999)),
        "v6_wr_prior": float(pd.to_numeric(pos.get("v6_wr_prior"), errors="coerce")) if np.isfinite(pd.to_numeric(pos.get("v6_wr_prior"), errors="coerce")) else np.nan,
        "v6_stop_loss_pct": float(pd.to_numeric(pos.get("v6_stop_loss_pct"), errors="coerce")) if np.isfinite(pd.to_numeric(pos.get("v6_stop_loss_pct"), errors="coerce")) else np.nan,
        "v6_version": str(pos.get("v6_version", "")),
        "entry_ts": str(pos.get("entry_ts", "")),
        "entry_date": str(pos.get("entry_date", "")),
        "entry_hhmm": str(pos.get("entry_hhmm", "")),
        "entry_price": float(pd.to_numeric(pos.get("entry_price"), errors="coerce")),
        "exit_ts": asof_dt.isoformat(),
        "exit_date": asof_date,
        "exit_hhmm": asof_hhmm,
        "exit_price": float(pd.to_numeric(pos.get("last_price"), errors="coerce")),
        "exit_reason": str(reason),
        "age_bdays": int(pd.to_numeric(pos.get("age_bdays"), errors="coerce")),
        "redd": float(redd),
        "size_usd": float(size_usd),
        "pnl_usd": float(pnl_usd),
    }


def _ensure_dirs(root: Path) -> Dict[str, Path]:
    dirs = {
        "root": root,
        "state": root / "state",
        "tape": root / "tape",
        "signals": root / "signals",
        "ledger": root / "ledger",
        "reports": root / "reports",
    }
    for p in dirs.values():
        p.mkdir(parents=True, exist_ok=True)
    return dirs


def _build_params(args: argparse.Namespace, in_csv: Path) -> Step7Params:
    regime_csv = Path(args.regime_csv) if str(args.regime_csv).strip() else None
    disable_all_caps = bool(getattr(args, "disable_all_caps", False))
    disable_policy_gates = bool(getattr(args, "disable_policy_gates", False))
    disable_slippage_cap = bool(getattr(args, "disable_slippage_cap", False))
    disable_portfolio_risk_cap = bool(getattr(args, "disable_portfolio_risk_cap", False))
    return Step7Params(
        in_csv=in_csv,
        out_dir=Path(args.output_root),
        asof_date=str(args.asof_date),
        total_review=0,
        max_tier2=9999,
        max_tier1=9999,
        side=str(args.side).upper().strip(),
        min_trades=0,
        fill_min_trades_from="NONE",
        fill_risk_mult=0.0,
        show_all=True,
        equity=float(args.equity),
        risk_pct=float(args.risk_pct),
        risk_dollars=float(args.risk_dollars),
        regime_csv=regime_csv,
        strict_regime=False,
        portfolio_risk_pct=0.04,
        enforce_policy_gates=not bool(disable_all_caps or disable_policy_gates),
        enforce_slippage_cap=not bool(disable_all_caps or disable_slippage_cap),
        enforce_portfolio_risk_cap=not bool(disable_all_caps or disable_portfolio_risk_cap),
        max_positions=int(args.max_positions),
        max_long_positions=int(args.max_long_positions) if args.max_long_positions is not None else int(args.max_positions),
        max_short_positions=int(args.max_short_positions) if args.max_short_positions is not None else int(args.max_positions),
        slippage_cap_pct=float(args.slippage_cap_pct),
        slippage_atr_mult=float(args.slippage_atr_mult),
        stop_buffer_atr_mult=float(args.stop_buffer_atr_mult),
        stop_buffer_min_pct=float(args.stop_buffer_min_pct),
        entry_type="STOP",
        time_stop_days=int(args.time_stop_days),
        include_tier0=True,
        verbose=bool(args.verbose),
        skip_step7b=True,
        step7b_signals_parquet=None,
        no_step7b=True,
        step7b_script=None,
        strict_step7b=False,
    )


def _latest_intraday_mark_map(tickers: Iterable[str], asof_dt: pd.Timestamp, lookback_hours: int) -> Dict[str, float]:
    tickers = [str(t).upper().strip() for t in tickers if str(t).strip()]
    if not tickers:
        return {}
    start_ts = (asof_dt - pd.Timedelta(hours=max(1, int(lookback_hours)))).to_pydatetime()
    end_ts = asof_dt.to_pydatetime()
    # Keep intraday mark fetch deterministic for live rechecks:
    # prefer DB/cache only unless operator explicitly overrides via env.
    prev_order = os.environ.get("QM_INTRADAY_SOURCE_ORDER")
    if not str(prev_order or "").strip():
        os.environ["QM_INTRADAY_SOURCE_ORDER"] = "db,cache"
    try:
        raw = get_ohlcv_intraday_15m(
            tickers=tickers,
            start_ts=start_ts,
            end_ts=end_ts,
            session_type="REGULAR",
            bar_interval="15m",
        )
    finally:
        if prev_order is None:
            os.environ.pop("QM_INTRADAY_SOURCE_ORDER", None)
    if raw is None or raw.empty:
        return {}
    d = raw.copy()
    d["ticker"] = d["ticker"].astype(str).str.upper().str.strip()
    d["ts"] = pd.to_datetime(d.get("ts"), errors="coerce")
    d["close"] = pd.to_numeric(d.get("close"), errors="coerce")
    d = d.dropna(subset=["ticker", "ts", "close"]).sort_values(["ticker", "ts"])
    if d.empty:
        return {}
    latest = d.groupby("ticker", as_index=False).tail(1)
    return {str(r["ticker"]).upper(): float(r["close"]) for _, r in latest.iterrows() if np.isfinite(r["close"])}


def _compose_candidates(args: argparse.Namespace, asof_date: str, asof_hhmm: str, asof_dt: pd.Timestamp) -> pd.DataFrame:
    frames: List[pd.DataFrame] = []
    params_for_first: Step7Params | None = None
    for pth in args.in_csv:
        in_path = Path(pth)
        if not in_path.exists():
            continue
        p = _build_params(args, in_path)
        if params_for_first is None:
            params_for_first = p
        df = load_step5(p)
        if df.empty:
            continue
        df["source_file"] = str(in_path)
        df["tier_mode"] = str(in_path.stem).upper()[-2:] if str(in_path.stem).upper().endswith(("_T1", "_T2")) else ""
        frames.append(df)

    if not frames or params_for_first is None:
        return pd.DataFrame(columns=["ticker", "side", "signal_state", "candidate_pass", "candidate_reason"])

    base = pd.concat(frames, ignore_index=True)
    base["ticker"] = base.get("ticker", "").astype(str).str.upper().str.strip()
    base["side"] = base.apply(infer_side, axis=1)
    base = base[base["side"].isin(["LONG", "SHORT"])].copy()
    if base.empty:
        return pd.DataFrame(columns=["ticker", "side", "signal_state", "candidate_pass", "candidate_reason"])

    # Keep one best row per ticker+side from merged tier inputs.
    if "class_priority" not in base.columns:
        base["class_priority"] = 0
    if "quality_score" not in base.columns:
        base["quality_score"] = np.nan
    if "v6_priority" not in base.columns:
        base["v6_priority"] = np.nan
    base["v6_priority"] = pd.to_numeric(base["v6_priority"], errors="coerce")
    base = base.sort_values(
        ["v6_priority", "class_priority", "quality_score", "watch_score", "watch_rank"],
        ascending=[True, False, False, False, True],
        kind="mergesort",
        na_position="last",
    )
    base = base.drop_duplicates(subset=["ticker", "side"], keep="first").copy()

    mark_map = _latest_intraday_mark_map(base["ticker"].tolist(), asof_dt=asof_dt, lookback_hours=int(args.intraday_lookback_hours))

    risk_mult, risk_src = load_market_risk_mult(params_for_first)
    lane_guard_target = str(getattr(args, "lane_guard_long_only", "OFF") or "").upper().strip()
    lane_guard_enabled = lane_guard_target not in {"", "NONE", "OFF", "0"}

    rows: List[Dict[str, object]] = []
    for _, row in base.iterrows():
        row_live = row.copy()
        ticker = str(row_live.get("ticker", "")).upper().strip()
        side = str(row_live.get("side", "")).upper().strip()
        mark_px = float(mark_map.get(ticker, _safe_float(row_live.get("last_close"), default=np.nan)))
        if np.isfinite(mark_px) and mark_px > 0:
            row_live["last_close"] = mark_px

        entry_price, inferred_side, entry_src = compute_entry_price(row_live)
        if inferred_side in {"LONG", "SHORT"}:
            side = inferred_side
        stop_price, stop_rule = compute_stop_price(row_live, params_for_first, side, entry_price=entry_price)
        rps, tp1, tp2, _tp3 = compute_targets(entry_price, stop_price, side)
        lane_norm = str(row_live.get("lane_norm", "")).upper().strip()
        policy_pass, policy_reason = policy_gate_check(
            row_live,
            side,
            enforce_policy=bool(params_for_first.enforce_policy_gates),
        )
        if lane_guard_enabled and side == "LONG" and lane_norm != lane_guard_target:
            policy_pass, policy_reason = 0, f"lane_guard_long_not_{lane_guard_target.lower()}"

        readiness_pass, readiness_reason = readiness_check(
            row_live,
            params_for_first,
            entry_price,
            side,
            enforce_side_filter=True,
            enforce_slippage_cap=bool(params_for_first.enforce_slippage_cap),
        )
        gate_pass = int(policy_pass == 1 and readiness_pass == 1)

        kelly = compute_alloc_risk_budget(
            row=row_live,
            p=params_for_first,
            side=side,
            market_risk_mult=float(risk_mult),
        )
        alloc_risk = float(kelly.get("alloc_risk_budget_dollars", 0.0))
        shares = 0
        if gate_pass == 1 and np.isfinite(rps) and rps > 0 and alloc_risk > 0:
            shares = max(0, int(np.floor(float(alloc_risk) / float(rps))))
        notional = float(shares * entry_price) if shares > 0 and np.isfinite(entry_price) else 0.0

        rr = 0.0
        if np.isfinite(entry_price) and np.isfinite(stop_price) and np.isfinite(tp2):
            risk = abs(float(entry_price) - float(stop_price))
            reward = abs(float(tp2) - float(entry_price))
            rr = float(reward / risk) if risk > 0 else 0.0

        candidate_pass = int(gate_pass == 1 and shares > 0)
        reason = "aligned" if candidate_pass == 1 else str(policy_reason or readiness_reason or "readiness_fail")
        rows.append(
            {
                "ticker": ticker,
                "side": side,
                "entry_regime": str(row_live.get("entry_regime", "")).upper().strip(),
                "market_regime": str(row_live.get("market_regime", row_live.get("entry_regime", ""))).upper().strip(),
                "lane_norm": lane_norm,
                "signal_date": str(row_live.get("signal_date", "")),
                "source_file": str(row_live.get("source_file", "")),
                "tier_mode": str(row_live.get("tier_mode", "")),
                "entry_price": float(entry_price) if np.isfinite(entry_price) else np.nan,
                "mark_price": float(mark_px) if np.isfinite(mark_px) else np.nan,
                "stop_zone": float(stop_price) if np.isfinite(stop_price) else np.nan,
                "target_zone": float(tp2) if np.isfinite(tp2) else np.nan,
                "risk_per_share": float(rps) if np.isfinite(rps) else np.nan,
                "rr": float(rr),
                "side_score": float(rr),
                "action_tier": int(_safe_int(row_live.get("action_tier"), 0)),
                "watch_score": float(pd.to_numeric(row_live.get("watch_score"), errors="coerce")),
                "watch_rank": int(_safe_int(row_live.get("watch_rank"), 0)),
                "entry_signal": int(_safe_int(row_live.get("entry_signal"), 0)),
                "signal_class": str(row_live.get("signal_class", "")),
                "book": str(row_live.get("book", "")),
                "quality_score": float(pd.to_numeric(row_live.get("quality_score"), errors="coerce")),
                "class_priority": int(_safe_int(row_live.get("class_priority"), 0)),
                "v6_priority": int(_safe_int(row_live.get("v6_priority"), 9999)),
                "v6_system_id": str(row_live.get("v6_system_id", "")),
                "v6_system_name": str(row_live.get("v6_system_name", "")),
                "v6_system_scope": str(row_live.get("v6_system_scope", "")),
                "v6_stop_loss_pct": float(pd.to_numeric(row_live.get("v6_stop_loss_pct"), errors="coerce")) if np.isfinite(pd.to_numeric(row_live.get("v6_stop_loss_pct"), errors="coerce")) else np.nan,
                "v6_wr_prior": float(pd.to_numeric(row_live.get("v6_wr_prior"), errors="coerce")) if np.isfinite(pd.to_numeric(row_live.get("v6_wr_prior"), errors="coerce")) else np.nan,
                "v6_version": str(row_live.get("v6_version", "")),
                "target_hold_bdays": int(_safe_int(row_live.get("target_hold_bdays"), 0)),
                "rr_expected": float(pd.to_numeric(row_live.get("rr_expected"), errors="coerce")),
                "rr_final": float(pd.to_numeric(row_live.get("rr_expected"), errors="coerce")) if np.isfinite(pd.to_numeric(row_live.get("rr_expected"), errors="coerce")) else float(rr),
                "kelly_f_star": float(kelly.get("kelly_f_star", np.nan)),
                "kelly_fraction": float(kelly.get("kelly_fraction", np.nan)),
                "kelly_dollar_raw": float(kelly.get("kelly_dollar_raw", np.nan)),
                "position_risk_cap_dollars": float(kelly.get("position_risk_cap_dollars", per_trade_risk_budget(params_for_first))),
                "alloc_risk_budget_dollars": float(alloc_risk),
                "readiness_pass": int(gate_pass),
                "policy_pass": int(policy_pass),
                "policy_fail_reason": str(policy_reason or ""),
                "execution_pass": int(readiness_pass),
                "execution_fail_reason": str(readiness_reason or ""),
                "readiness_fail_reason": str(policy_reason or readiness_reason or ""),
                "candidate_pass": int(candidate_pass),
                "candidate_reason": reason,
                "signal_state": "CONFIRMED" if candidate_pass == 1 else "REJECTED",
                "shares": int(shares),
                "notional": float(notional),
                "entry_price_source": str(entry_src),
                "stop_rule": str(stop_rule),
                "asof_date": asof_date,
                "asof_hhmm": asof_hhmm,
                "asof_ts": asof_dt.isoformat(),
                "risk_mult": float(risk_mult),
                "risk_mult_source": str(risk_src),
                "lane_guard_long_only": lane_guard_target if lane_guard_enabled else "OFF",
            }
        )
    out = pd.DataFrame(rows)
    if out.empty:
        return pd.DataFrame(columns=["ticker", "side", "signal_state", "candidate_pass", "candidate_reason"])
    out = out.sort_values(
        ["candidate_pass", "v6_priority", "class_priority", "side_score", "quality_score", "watch_score"],
        ascending=[False, True, False, False, False, False],
        kind="mergesort",
    )
    return out


def _open_position(row: pd.Series, asof_dt: pd.Timestamp, asof_date: str, asof_hhmm: str, run_id: str) -> Dict[str, object]:
    pos_id = f"{str(row.get('ticker', '')).upper()}|{str(row.get('side', '')).upper()}|{uuid.uuid4().hex[:10]}"
    mark = float(pd.to_numeric(row.get("mark_price"), errors="coerce"))
    entry = float(pd.to_numeric(row.get("entry_price"), errors="coerce"))
    gross, net = _calc_redd(entry, mark, str(row.get("side", "")))
    hold_bdays = int(pd.to_numeric(row.get("target_hold_bdays"), errors="coerce")) if np.isfinite(pd.to_numeric(row.get("target_hold_bdays"), errors="coerce")) else 0
    planned_exit = _planned_exit_date(asof_date, hold_bdays) if hold_bdays > 0 else ""
    return {
        "position_id": pos_id,
        "ticker": str(row.get("ticker", "")).upper(),
        "side": str(row.get("side", "")).upper(),
        "entry_ts": asof_dt.isoformat(),
        "entry_date": asof_date,
        "entry_hhmm": asof_hhmm,
        "entry_price": entry,
        "entry_score": float(pd.to_numeric(row.get("side_score"), errors="coerce")),
        "size_usd": float(pd.to_numeric(row.get("notional"), errors="coerce")),
        "sector": "",
        "peak_redd": float(net) if np.isfinite(net) else np.nan,
        "last_redd": float(net) if np.isfinite(net) else np.nan,
        "last_gross": float(gross) if np.isfinite(gross) else np.nan,
        "last_price": mark if np.isfinite(mark) else np.nan,
        "last_score": float(pd.to_numeric(row.get("side_score"), errors="coerce")),
        "age_bdays": 1,
        "signal_date": str(row.get("signal_date", "")),
        "stop_loss": float(pd.to_numeric(row.get("stop_zone"), errors="coerce")),
        "target_exit": float(pd.to_numeric(row.get("target_zone"), errors="coerce")),
        "signal_class": str(row.get("signal_class", "")),
        "book": str(row.get("book", "")),
        "quality_score": float(pd.to_numeric(row.get("quality_score"), errors="coerce")),
        "class_priority": int(_safe_int(row.get("class_priority"), 0)),
        "v6_priority": int(_safe_int(row.get("v6_priority"), 9999)),
        "v6_system_id": str(row.get("v6_system_id", "")),
        "v6_system_name": str(row.get("v6_system_name", "")),
        "v6_system_scope": str(row.get("v6_system_scope", "")),
        "v6_stop_loss_pct": float(pd.to_numeric(row.get("v6_stop_loss_pct"), errors="coerce")) if np.isfinite(pd.to_numeric(row.get("v6_stop_loss_pct"), errors="coerce")) else np.nan,
        "v6_wr_prior": float(pd.to_numeric(row.get("v6_wr_prior"), errors="coerce")) if np.isfinite(pd.to_numeric(row.get("v6_wr_prior"), errors="coerce")) else np.nan,
        "v6_version": str(row.get("v6_version", "")),
        "target_hold_bdays": int(hold_bdays),
        "planned_exit_date": planned_exit,
        "rr_expected": float(pd.to_numeric(row.get("rr_expected"), errors="coerce")),
        "rr_final": float(pd.to_numeric(row.get("rr_final"), errors="coerce")),
        "position_risk_cap_dollars": float(pd.to_numeric(row.get("position_risk_cap_dollars"), errors="coerce")),
        "kelly_fraction": float(pd.to_numeric(row.get("kelly_fraction"), errors="coerce")),
        "kelly_f_star": float(pd.to_numeric(row.get("kelly_f_star"), errors="coerce")),
        "kelly_dollar_raw": float(pd.to_numeric(row.get("kelly_dollar_raw"), errors="coerce")),
        "alloc_risk_budget_dollars": float(pd.to_numeric(row.get("alloc_risk_budget_dollars"), errors="coerce")),
        "recheck_fail_count": 0,
        "status": "OPEN",
        "entry_run_id": run_id,
        "last_update_ts": asof_dt.isoformat(),
        "entry_reason": "ready_1x_15m",
        "readiness_fail_reason": "",
    }


def _apply_rechecks(
    active_prev: pd.DataFrame,
    candidates: pd.DataFrame,
    asof_dt: pd.Timestamp,
    asof_date: str,
    asof_hhmm: str,
    fail_windows: int,
    max_positions: int,
    max_long_positions: int,
    max_short_positions: int,
    run_id: str,
) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    by_key: Dict[Tuple[str, str], pd.Series] = {}
    for _, r in candidates.iterrows():
        key = (str(r.get("ticker", "")).upper(), str(r.get("side", "")).upper())
        by_key[key] = r

    kept: List[Dict[str, object]] = []
    entries: List[Dict[str, object]] = []
    exits: List[Dict[str, object]] = []
    seen_keys: set[Tuple[str, str]] = set()
    closed_keys: set[Tuple[str, str]] = set()

    # 1) Recheck existing active positions.
    for _, pos in active_prev.iterrows():
        ticker = str(pos.get("ticker", "")).upper().strip()
        side = str(pos.get("side", "")).upper().strip()
        key = (ticker, side)
        cand = by_key.get(key)
        seen_keys.add(key)
        pos_u = pos.to_dict()
        mark = float(pd.to_numeric(pos.get("last_price"), errors="coerce"))
        reason = "missing_candidate"
        pass_now = 0
        if cand is not None:
            mark = float(pd.to_numeric(cand.get("mark_price"), errors="coerce"))
            reason = str(cand.get("candidate_reason", "")).strip() or "recheck_fail"
            pass_now = int(pd.to_numeric(cand.get("candidate_pass"), errors="coerce"))
            cand_stop = float(pd.to_numeric(cand.get("stop_zone"), errors="coerce"))
            cand_target = float(pd.to_numeric(cand.get("target_zone"), errors="coerce"))
            if np.isfinite(cand_stop):
                pos_u["stop_loss"] = cand_stop
            if np.isfinite(cand_target):
                pos_u["target_exit"] = cand_target
            pos_u["last_score"] = float(pd.to_numeric(cand.get("side_score"), errors="coerce"))
            pos_u["signal_class"] = str(cand.get("signal_class", pos_u.get("signal_class", "")))
            pos_u["book"] = str(cand.get("book", pos_u.get("book", "")))
            pos_u["quality_score"] = float(pd.to_numeric(cand.get("quality_score"), errors="coerce"))
            pos_u["class_priority"] = int(_safe_int(cand.get("class_priority"), _safe_int(pos_u.get("class_priority"), 0)))
            pos_u["v6_priority"] = int(_safe_int(cand.get("v6_priority"), _safe_int(pos_u.get("v6_priority"), 9999)))
            pos_u["v6_system_id"] = str(cand.get("v6_system_id", pos_u.get("v6_system_id", "")))
            pos_u["v6_system_name"] = str(cand.get("v6_system_name", pos_u.get("v6_system_name", "")))
            pos_u["v6_system_scope"] = str(cand.get("v6_system_scope", pos_u.get("v6_system_scope", "")))
            pos_u["v6_stop_loss_pct"] = float(pd.to_numeric(cand.get("v6_stop_loss_pct"), errors="coerce")) if np.isfinite(pd.to_numeric(cand.get("v6_stop_loss_pct"), errors="coerce")) else float(pd.to_numeric(pos_u.get("v6_stop_loss_pct"), errors="coerce"))
            pos_u["v6_wr_prior"] = float(pd.to_numeric(cand.get("v6_wr_prior"), errors="coerce")) if np.isfinite(pd.to_numeric(cand.get("v6_wr_prior"), errors="coerce")) else float(pd.to_numeric(pos_u.get("v6_wr_prior"), errors="coerce"))
            pos_u["v6_version"] = str(cand.get("v6_version", pos_u.get("v6_version", "")))
            pos_u["rr_expected"] = float(pd.to_numeric(cand.get("rr_expected"), errors="coerce"))
            pos_u["rr_final"] = float(pd.to_numeric(cand.get("rr_final"), errors="coerce"))
            pos_u["position_risk_cap_dollars"] = float(pd.to_numeric(cand.get("position_risk_cap_dollars"), errors="coerce"))
            pos_u["kelly_fraction"] = float(pd.to_numeric(cand.get("kelly_fraction"), errors="coerce"))
            pos_u["kelly_f_star"] = float(pd.to_numeric(cand.get("kelly_f_star"), errors="coerce"))
            pos_u["kelly_dollar_raw"] = float(pd.to_numeric(cand.get("kelly_dollar_raw"), errors="coerce"))
            pos_u["alloc_risk_budget_dollars"] = float(pd.to_numeric(cand.get("alloc_risk_budget_dollars"), errors="coerce"))
            th = int(_safe_int(cand.get("target_hold_bdays"), _safe_int(pos_u.get("target_hold_bdays"), 0)))
            if th > 0:
                pos_u["target_hold_bdays"] = th
                pos_u["planned_exit_date"] = _planned_exit_date(str(pos_u.get("entry_date", asof_date)), th)
        pos_u["last_price"] = mark if np.isfinite(mark) else np.nan
        pos_u["last_update_ts"] = asof_dt.isoformat()
        pos_u["age_bdays"] = _age_bdays(str(pos.get("entry_date", "")), asof_date)

        entry_px = float(pd.to_numeric(pos.get("entry_price"), errors="coerce"))
        gross, net = _calc_redd(entry_px, mark, side)
        if np.isfinite(net):
            pos_u["last_redd"] = float(net)
            pos_u["last_gross"] = float(gross)
            peak_prev = float(pd.to_numeric(pos.get("peak_redd"), errors="coerce"))
            pos_u["peak_redd"] = max(peak_prev, net) if np.isfinite(peak_prev) else float(net)

        stop_loss = float(pd.to_numeric(pos_u.get("stop_loss"), errors="coerce"))
        target_exit = float(pd.to_numeric(pos_u.get("target_exit"), errors="coerce"))
        exit_reason = None
        if np.isfinite(mark) and np.isfinite(stop_loss):
            if side == "LONG" and mark <= stop_loss:
                exit_reason = "stop_loss_hit"
            elif side == "SHORT" and mark >= stop_loss:
                exit_reason = "stop_loss_hit"
        if exit_reason is None and np.isfinite(mark) and np.isfinite(target_exit):
            if side == "LONG" and mark >= target_exit:
                exit_reason = "target_hit"
            elif side == "SHORT" and mark <= target_exit:
                exit_reason = "target_hit"
        # Maturity exits by class-derived hold window.
        hold_bdays = int(_safe_int(pos_u.get("target_hold_bdays"), 0))
        age_bdays = int(_safe_int(pos_u.get("age_bdays"), 1))
        if exit_reason is None and hold_bdays > 0 and age_bdays >= hold_bdays:
            exit_reason = "maturity_exit"
        # If short thesis loses BULL regime, exit quickly.
        if exit_reason is None and side == "SHORT" and cand is not None:
            mr = str(cand.get("market_regime", cand.get("entry_regime", ""))).upper().strip()
            if mr and mr != "BULL":
                exit_reason = "regime_break"

        fail_prev = int(pd.to_numeric(pos.get("recheck_fail_count"), errors="coerce")) if np.isfinite(pd.to_numeric(pos.get("recheck_fail_count"), errors="coerce")) else 0
        fail_now = 0 if pass_now == 1 else (fail_prev + 1)
        pos_u["recheck_fail_count"] = int(fail_now)
        pos_u["readiness_fail_reason"] = "" if pass_now == 1 else str(reason)

        if exit_reason is None and fail_now >= int(fail_windows):
            exit_reason = f"soft_recheck_fail_{reason}"

        if exit_reason is not None:
            exits.append(_close_position_row(pd.Series(pos_u), asof_dt, asof_date, asof_hhmm, exit_reason))
            closed_keys.add(key)
            continue
        kept.append(pos_u)

    # 2) Open new entries in uncapped mode (no slot-cap replacement path).

    def _open_candidate(cand_row: pd.Series, reason: str) -> None:
        key_local = (str(cand_row.get("ticker", "")).upper(), str(cand_row.get("side", "")).upper())
        pos_new_local = _open_position(cand_row, asof_dt=asof_dt, asof_date=asof_date, asof_hhmm=asof_hhmm, run_id=run_id)
        kept.append(pos_new_local)
        active_keys.add(key_local)
        entries.append(
            {
                "ticker": key_local[0],
                "side": key_local[1],
                "v6_system_id": str(cand_row.get("v6_system_id", "")),
                "v6_system_name": str(cand_row.get("v6_system_name", "")),
                "v6_system_scope": str(cand_row.get("v6_system_scope", "")),
                "v6_priority": int(_safe_int(cand_row.get("v6_priority"), 9999)),
                "v6_wr_prior": float(pd.to_numeric(cand_row.get("v6_wr_prior"), errors="coerce")) if np.isfinite(pd.to_numeric(cand_row.get("v6_wr_prior"), errors="coerce")) else np.nan,
                "v6_stop_loss_pct": float(pd.to_numeric(cand_row.get("v6_stop_loss_pct"), errors="coerce")) if np.isfinite(pd.to_numeric(cand_row.get("v6_stop_loss_pct"), errors="coerce")) else np.nan,
                "v6_version": str(cand_row.get("v6_version", "")),
                "signal_class": str(cand_row.get("signal_class", "")),
                "target_hold_bdays": int(_safe_int(cand_row.get("target_hold_bdays"), 0)),
                "entry_ts": asof_dt.isoformat(),
                "entry_date": asof_date,
                "entry_hhmm": asof_hhmm,
                "entry_price": float(pd.to_numeric(cand_row.get("entry_price"), errors="coerce")),
                "entry_score": float(pd.to_numeric(cand_row.get("side_score"), errors="coerce")),
                "entry_reason": str(reason),
                "run_id": run_id,
            }
        )

    active_keys = {(str(r.get("ticker", "")).upper(), str(r.get("side", "")).upper()) for r in kept}

    openable = candidates[candidates["candidate_pass"].eq(1)].copy()
    openable = openable.sort_values(
        ["v6_priority", "class_priority", "side_score", "quality_score", "watch_score"],
        ascending=[True, False, False, False, False],
        kind="mergesort",
    )
    for _, cand in openable.iterrows():
        key = (str(cand.get("ticker", "")).upper(), str(cand.get("side", "")).upper())
        if key in closed_keys:
            continue
        if key in active_keys:
            continue
        # Uncapped mode: every passable candidate can open.
        _open_candidate(cand, reason="ready_1x_15m")

    return pd.DataFrame(kept), pd.DataFrame(entries), pd.DataFrame(exits)


def _build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Step7 core intraday recheck engine")
    ap.add_argument("--in-csv", nargs="+", required=True, help="One or more Step5 entry CSV files (use step5_entry_*).")
    ap.add_argument("--output-root", default="HoneyDew/data/live/step7_core", help="Output root for state/tape/ledger.")
    ap.add_argument("--asof-date", default="", help="YYYY-MM-DD (default: today).")
    ap.add_argument("--asof-hhmm", default="", help="HHMM (default: now).")

    ap.add_argument("--equity", type=float, default=50000.0)
    ap.add_argument("--risk-pct", type=float, default=0.0075)
    ap.add_argument("--risk-dollars", type=float, default=0.0)
    ap.add_argument("--regime-csv", default="", help="Optional Step4 CSV for risk_mult scaling.")

    ap.add_argument("--side", choices=["LONG", "SHORT", "BOTH"], default="BOTH")
    ap.add_argument("--disable-policy-gates", action="store_true", help="Disable Step7 policy gates for intraday recheck.")
    ap.add_argument("--disable-slippage-cap", action="store_true", help="Disable Step7 slippage-cap check for intraday recheck.")
    ap.add_argument("--disable-portfolio-risk-cap", action="store_true", help="Disable Step7 portfolio risk cap settings for intraday recheck.")
    ap.add_argument("--disable-all-caps", action="store_true", help="Disable policy/slippage/portfolio caps together for intraday recheck.")
    ap.add_argument("--slippage-cap-pct", type=float, default=0.03)
    ap.add_argument("--slippage-atr-mult", type=float, default=1.5)
    ap.add_argument("--stop-buffer-atr-mult", type=float, default=0.5)
    ap.add_argument("--stop-buffer-min-pct", type=float, default=0.002)
    ap.add_argument("--time-stop-days", type=int, default=10)
    ap.add_argument("--max-positions", type=int, default=5, help="Deprecated in uncapped mode (ignored).")
    ap.add_argument("--max-long-positions", type=int, default=5, help="Deprecated in uncapped mode (ignored).")
    ap.add_argument("--max-short-positions", type=int, default=2, help="Deprecated in uncapped mode (ignored).")
    ap.add_argument("--fail-windows", type=int, default=2, help="Consecutive recheck fails required before EXIT.")
    ap.add_argument("--intraday-lookback-hours", type=int, default=6)
    ap.add_argument(
        "--lane-guard-long-only",
        default="OFF",
        help="Optional global LONG lane guard (e.g., B_LATENT). Use OFF/NONE to disable.",
    )
    ap.add_argument("--verbose", action="store_true")
    return ap


def main() -> int:
    args = _build_arg_parser().parse_args()
    asof_date, asof_hhmm, asof_dt = _now_ctx(asof_date=args.asof_date, asof_hhmm=args.asof_hhmm)
    run_id = f"step7_core_{asof_date.replace('-', '')}{asof_hhmm}"

    out_root = Path(args.output_root)
    dirs = _ensure_dirs(out_root)

    cands = _compose_candidates(args=args, asof_date=asof_date, asof_hhmm=asof_hhmm, asof_dt=asof_dt)
    if cands.empty:
        cands = pd.DataFrame(columns=["ticker", "side", "signal_state", "candidate_pass", "candidate_reason"])
    cands["run_id"] = run_id

    active_path = dirs["state"] / "active_positions.csv"
    active_prev = _load_positions(active_path)
    active_final, entries_df, exits_df = _apply_rechecks(
        active_prev=active_prev,
        candidates=cands,
        asof_dt=asof_dt,
        asof_date=asof_date,
        asof_hhmm=asof_hhmm,
        fail_windows=int(args.fail_windows),
        max_positions=int(args.max_positions),
        max_long_positions=int(args.max_long_positions),
        max_short_positions=int(args.max_short_positions),
        run_id=run_id,
    )

    # Persist state and ledgers.
    active_final = ensure_columns(active_final, STEP7_CORE_ACTIVE_REQUIRED)
    validate_table(active_final, STEP7_CORE_ACTIVE_REQUIRED, "step7_core_active_positions", min_rows=0)
    atomic_write_csv(active_final, active_path, index=False)

    if not entries_df.empty:
        _append_csv(dirs["ledger"] / "entries.csv", entries_df)
    if not exits_df.empty:
        _append_csv(dirs["ledger"] / "exits.csv", exits_df)

    # Decision tape (append-only CSV)
    tape_df = cands.copy()
    tape_df["asof_date"] = asof_date
    tape_df["asof_hhmm"] = asof_hhmm
    tape_df["asof_ts"] = asof_dt.isoformat()
    _append_csv(dirs["tape"] / "decision_tape.csv", tape_df)

    # Latest signals/actions snapshots.
    cands_out = ensure_columns(cands.copy(), STEP7_CORE_CANDIDATES_REQUIRED)
    validate_table(cands_out, STEP7_CORE_CANDIDATES_REQUIRED, "step7_core_candidates", min_rows=0)
    atomic_write_csv(cands_out, dirs["signals"] / "latest_candidates.csv", index=False)

    if not entries_df.empty or not exits_df.empty:
        actions_rows = []
        if not entries_df.empty:
            e = entries_df.copy()
            e["action"] = "ENTER"
            actions_rows.append(e)
        if not exits_df.empty:
            x = exits_df.copy()
            x["action"] = "EXIT"
            actions_rows.append(x)
        actions_df = pd.concat(actions_rows, ignore_index=True)
    else:
        actions_df = pd.DataFrame(columns=["action", "ticker", "side"])
    actions_df = ensure_columns(actions_df, STEP7_CORE_ACTIONS_REQUIRED)
    validate_table(actions_df, STEP7_CORE_ACTIONS_REQUIRED, "step7_core_actions", min_rows=0)
    atomic_write_csv(actions_df, dirs["signals"] / "latest_actions.csv", index=False)

    summary = {
        "run_id": run_id,
        "asof_date": asof_date,
        "asof_hhmm": asof_hhmm,
        "asof_ts": asof_dt.isoformat(),
        "input_files": [str(x) for x in args.in_csv],
        "candidates_total": int(len(cands)),
        "confirmed_total": int((pd.to_numeric(cands.get("candidate_pass"), errors="coerce").fillna(0).astype(int) == 1).sum()),
        "entries": int(len(entries_df)),
        "exits": int(len(exits_df)),
        "active_positions": int(len(active_final)),
        "soft_recheck_exits": int((exits_df.get("exit_reason", pd.Series(dtype=str)).astype(str).str.startswith("soft_recheck_fail")).sum()) if not exits_df.empty else 0,
        "stop_exits": int((exits_df.get("exit_reason", pd.Series(dtype=str)).astype(str) == "stop_loss_hit").sum()) if not exits_df.empty else 0,
        "target_exits": int((exits_df.get("exit_reason", pd.Series(dtype=str)).astype(str) == "target_hit").sum()) if not exits_df.empty else 0,
        "maturity_exits": int((exits_df.get("exit_reason", pd.Series(dtype=str)).astype(str) == "maturity_exit").sum()) if not exits_df.empty else 0,
        "regime_break_exits": int((exits_df.get("exit_reason", pd.Series(dtype=str)).astype(str) == "regime_break").sum()) if not exits_df.empty else 0,
        "replacement_exits": int((exits_df.get("exit_reason", pd.Series(dtype=str)).astype(str) == str(REPLACEMENT_POLICY.get("reason_code", "REP_ELITE_UPGRADE"))).sum()) if not exits_df.empty else 0,
        "config": {
            "fail_windows": int(args.fail_windows),
            "slippage_cap_pct": float(args.slippage_cap_pct),
            "slippage_atr_mult": float(args.slippage_atr_mult),
            "intraday_lookback_hours": int(args.intraday_lookback_hours),
            "lane_guard_long_only": str(args.lane_guard_long_only),
            "max_positions": int(args.max_positions),
            "max_long_positions": int(args.max_long_positions),
            "max_short_positions": int(args.max_short_positions),
            "disable_policy_gates": bool(args.disable_policy_gates),
            "disable_slippage_cap": bool(args.disable_slippage_cap),
            "disable_portfolio_risk_cap": bool(args.disable_portfolio_risk_cap),
            "disable_all_caps": bool(args.disable_all_caps),
        },
    }
    _append_csv(dirs["ledger"] / "run_summary.csv", pd.DataFrame([summary]))
    atomic_write_json(summary, dirs["reports"] / "latest_summary.json", indent=2)
    atomic_write_json({k: v for k, v in vars(args).items()}, dirs["reports"] / "config_active.json", indent=2)

    print("[step7-core] run complete")
    for k in ("run_id", "asof_date", "asof_hhmm", "candidates_total", "confirmed_total", "entries", "exits", "active_positions"):
        print(f"[step7-core] {k}: {summary.get(k)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
