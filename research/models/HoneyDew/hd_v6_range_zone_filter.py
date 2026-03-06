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


def _coalesce_direction(
    df: pd.DataFrame,
    *,
    mode: str,
) -> tuple[pd.Series, pd.Series, pd.Series, pd.Series, str]:
    final_col = next((c for c in ["step05__final_direction", "final_direction"] if c in df.columns), "")
    legacy_col = next((c for c in ["step05__legacy_direction", "legacy_direction"] if c in df.columns), "")

    final_dir = df[final_col].map(_norm_direction) if final_col else pd.Series("", index=df.index, dtype="object")
    legacy_dir = df[legacy_col].map(_norm_direction) if legacy_col else pd.Series("", index=df.index, dtype="object")

    eff = pd.Series("", index=df.index, dtype="object")
    source = pd.Series("none", index=df.index, dtype="object")

    m = str(mode).strip().lower()
    if m == "legacy_only":
        eff = legacy_dir.copy()
        source = source.mask(legacy_dir.ne(""), "legacy")
        return eff, final_dir, legacy_dir, source, legacy_col

    if m == "final_only":
        eff = final_dir.copy()
        source = source.mask(final_dir.ne(""), "current_final")
        return eff, final_dir, legacy_dir, source, final_col

    # mix_legacy_short_wins
    eff = final_dir.where(final_dir.ne(""), legacy_dir)
    conflict = final_dir.ne("") & legacy_dir.ne("") & final_dir.ne(legacy_dir)
    prefer_legacy_short = conflict & legacy_dir.eq("SHORT")
    eff = eff.mask(prefer_legacy_short, "SHORT")

    source = source.mask(final_dir.ne("") & legacy_dir.eq(""), "current_final")
    source = source.mask(final_dir.eq("") & legacy_dir.ne(""), "legacy")
    source = source.mask(final_dir.ne("") & legacy_dir.ne("") & final_dir.eq(legacy_dir), "both_same")
    source = source.mask(conflict, "both_conflict_prefer_final")
    source = source.mask(prefer_legacy_short, "both_conflict_prefer_legacy_short")
    return eff, final_dir, legacy_dir, source, final_col


def _compute_hl6_table(
    signal_df: pd.DataFrame,
    *,
    window_bars: int,
    min_history_bars: int,
    atr_period: int,
    liq_window: int,
    source_order_override: list[str],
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
                "v6z_close",
                f"v6z_low_{int(window_bars)}",
                f"v6z_high_{int(window_bars)}",
                f"v6z_atr_{int(atr_period)}",
                "v6z_med_dollar_vol20",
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
                "v6z_close",
                f"v6z_low_{int(window_bars)}",
                f"v6z_high_{int(window_bars)}",
                f"v6z_atr_{int(atr_period)}",
                "v6z_med_dollar_vol20",
            ]
        )

    preload = int(max(window_bars, liq_window) + 40)
    start_fetch = (min_sig - pd.tseries.offsets.BDay(preload)).date()
    end_fetch = max_sig.date()

    bars = get_ohlcv_daily(
        tickers=tickers,
        start_date=start_fetch,
        end_date=end_fetch,
        provider_preference=None,
        source_order_override=source_order_override,
        allow_db_writes=False,
    )
    if bars is None or bars.empty:
        return pd.DataFrame(
            columns=[
                "ticker",
                "signal_date",
                "v6z_close",
                f"v6z_low_{int(window_bars)}",
                f"v6z_high_{int(window_bars)}",
                f"v6z_atr_{int(atr_period)}",
                "v6z_med_dollar_vol20",
            ]
        )

    bars = bars.copy()
    bars["ticker"] = bars["ticker"].astype(str).str.upper().str.strip()
    bars["date"] = pd.to_datetime(bars["date"], errors="coerce").dt.normalize()
    bars["high"] = pd.to_numeric(bars["high"], errors="coerce")
    bars["low"] = pd.to_numeric(bars["low"], errors="coerce")
    bars["close"] = pd.to_numeric(bars["close"], errors="coerce")
    bars["volume"] = pd.to_numeric(bars["volume"], errors="coerce")
    bars = bars[
        bars["ticker"].ne("")
        & bars["date"].notna()
        & bars["high"].notna()
        & bars["low"].notna()
        & bars["close"].gt(0.0)
        & bars["volume"].notna()
    ].copy()
    bars = bars.sort_values(["ticker", "date"], kind="mergesort")
    bars = bars.drop_duplicates(["ticker", "date"], keep="last")

    low_col = f"v6z_low_{int(window_bars)}"
    high_col = f"v6z_high_{int(window_bars)}"
    atr_col = f"v6z_atr_{int(atr_period)}"
    parts: list[pd.DataFrame] = []
    for _, grp in bars.groupby("ticker", sort=False):
        g = grp.copy()
        g[low_col] = g["low"].rolling(window=int(window_bars), min_periods=int(min_history_bars)).min()
        g[high_col] = g["high"].rolling(window=int(window_bars), min_periods=int(min_history_bars)).max()
        prev_close = g["close"].shift(1)
        tr = pd.concat(
            [
                (g["high"] - g["low"]).abs(),
                (g["high"] - prev_close).abs(),
                (g["low"] - prev_close).abs(),
            ],
            axis=1,
        ).max(axis=1)
        g[atr_col] = tr.rolling(window=int(atr_period), min_periods=int(atr_period)).mean()
        dollar_vol = g["close"] * g["volume"]
        g["v6z_med_dollar_vol20"] = dollar_vol.rolling(window=int(liq_window), min_periods=int(liq_window)).median()
        parts.append(g[["ticker", "date", "close", low_col, high_col, atr_col, "v6z_med_dollar_vol20"]])

    if not parts:
        return pd.DataFrame(
            columns=[
                "ticker",
                "signal_date",
                "v6z_close",
                low_col,
                high_col,
                atr_col,
                "v6z_med_dollar_vol20",
            ]
        )

    out = pd.concat(parts, ignore_index=True)
    out = out.rename(columns={"date": "signal_date", "close": "v6z_close"})
    out = out[out["signal_date"].between(min_sig, max_sig, inclusive="both")]
    return out


def _signed_ret(frame: pd.DataFrame, horizon: int) -> pd.Series:
    col = f"{horizon}d_ret"
    raw = pd.to_numeric(frame[col], errors="coerce")
    signed = raw.copy()
    signed[frame["v6z_direction"].eq("SHORT")] = -raw[frame["v6z_direction"].eq("SHORT")]
    return signed


def _perf_payload(frame: pd.DataFrame) -> dict[str, Any]:
    payload: dict[str, Any] = {"rows": int(len(frame))}
    if frame.empty:
        return payload
    for h in [4, 5, 10]:
        col = f"{h}d_ret"
        if col not in frame.columns:
            payload[f"n_{h}d"] = 0
            payload[f"win_{h}d_pct"] = None
            payload[f"avg_{h}d_pct"] = None
            continue
        s = _signed_ret(frame, h).dropna()
        payload[f"n_{h}d"] = int(len(s))
        payload[f"win_{h}d_pct"] = float((s > 0).mean() * 100.0) if len(s) else None
        payload[f"avg_{h}d_pct"] = float(s.mean() * 100.0) if len(s) else None
        payload[f"max_win_{h}d_pct"] = float(s.max() * 100.0) if len(s) else None
        payload[f"max_loss_{h}d_pct"] = float(s.min() * 100.0) if len(s) else None
    return payload


def _build_v6z(
    df: pd.DataFrame,
    *,
    direction_mode: str,
    window_bars: int,
    min_history_bars: int,
    atr_period: int,
    zone_model: str,
    atr_near_mult: float,
    atr_breakout_mult: float,
    pos_low_thresh: float,
    pos_high_thresh: float,
    long_low_kill_mult: float,
    long_high_kill_low_mult: float,
    long_high_kill_high_mult: float,
    short_mid_low_mult: float,
    short_mid_high_mult: float,
    liq_window: int,
    use_liquidity_gate: bool,
    min_med_dollar_vol: float,
    source_order_override: list[str],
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

    eff, final_dir, legacy_dir, source, direction_col = _coalesce_direction(out, mode=str(direction_mode).strip().lower())
    out["v6z_final_direction"] = eff
    out["v6z_final_direction_source"] = source
    out["v6z_final_direction_raw"] = final_dir
    out["v6z_legacy_direction_raw"] = legacy_dir

    entry_col = ""
    if "step05__entry_signal_effective" in out.columns:
        entry_col = "step05__entry_signal_effective"
    elif "entry_signal_effective" in out.columns:
        entry_col = "entry_signal_effective"
    elif "step05__entry_signal" in out.columns:
        entry_col = "step05__entry_signal"
    elif "entry_signal" in out.columns:
        entry_col = "entry_signal"

    if entry_col:
        entry_mask = pd.to_numeric(out[entry_col], errors="coerce").fillna(0).eq(1)
    else:
        entry_mask = pd.Series(True, index=out.index)

    base_mask = entry_mask & out["v6z_final_direction"].isin(["LONG", "SHORT"]) & out["ticker"].ne("") & out["signal_date"].notna()
    candidates = out[base_mask].copy()

    hl_tbl = _compute_hl6_table(
        candidates,
        window_bars=int(window_bars),
        min_history_bars=int(min_history_bars),
        atr_period=int(atr_period),
        liq_window=int(liq_window),
        source_order_override=source_order_override,
    )
    out = out.merge(hl_tbl, on=["ticker", "signal_date"], how="left")

    low_col = f"v6z_low_{int(window_bars)}"
    high_col = f"v6z_high_{int(window_bars)}"
    atr_col = f"v6z_atr_{int(atr_period)}"

    low = pd.to_numeric(out.get(low_col), errors="coerce")
    high = pd.to_numeric(out.get(high_col), errors="coerce")
    px = pd.to_numeric(out.get("v6z_close"), errors="coerce")
    atr = pd.to_numeric(out.get(atr_col), errors="coerce")

    near_low_long_kill = px.le(low * float(long_low_kill_mult))
    near_high_long_kill = px.ge(high * float(long_high_kill_low_mult)) & px.le(high * float(long_high_kill_high_mult))
    short_mid_kill = px.ge(low * float(short_mid_low_mult)) & px.le(high * float(short_mid_high_mult))

    mode = str(zone_model).strip().lower()
    use_atr = mode in {"atr_range", "atr_breakout"}
    have_hl = low.notna() & high.notna() & px.notna() & high.gt(0.0) & low.gt(0.0)
    have_zone = have_hl & ((atr.notna() & atr.gt(0.0)) if use_atr else True)
    span = high - low
    pos = (px - low) / span.replace(0.0, np.nan)
    out["v6z_range_pos"] = pos
    if bool(use_liquidity_gate):
        liq_ok = pd.to_numeric(out["v6z_med_dollar_vol20"], errors="coerce").ge(float(min_med_dollar_vol))
    else:
        liq_ok = pd.Series(True, index=out.index)

    if mode == "atr_range":
        long_cond = px.le(low + float(atr_near_mult) * atr)
        short_cond = px.ge(high - float(atr_near_mult) * atr)
    elif mode == "atr_breakout":
        long_cond = px.gt(high + float(atr_breakout_mult) * atr)
        short_cond = px.lt(low - float(atr_breakout_mult) * atr)
    elif mode == "range_pos":
        long_cond = pos.le(float(pos_low_thresh))
        short_cond = pos.ge(float(pos_high_thresh))
    elif mode == "range_pos_follow":
        long_cond = pos.ge(float(pos_high_thresh))
        short_cond = pos.le(float(pos_low_thresh))
    else:
        long_cond = ~(near_low_long_kill | near_high_long_kill)
        short_cond = ~short_mid_kill

    long_allow = base_mask & have_zone & liq_ok & out["v6z_final_direction"].eq("LONG") & long_cond
    short_allow = base_mask & have_zone & liq_ok & out["v6z_final_direction"].eq("SHORT") & short_cond
    allowed_mask = long_allow | short_allow

    out["v6z_signal"] = allowed_mask
    out["v6z_direction"] = ""
    out.loc[long_allow, "v6z_direction"] = "LONG"
    out.loc[short_allow, "v6z_direction"] = "SHORT"
    out["v6z_rule_name"] = "RANGE_ZONE_HL6M"
    out["v6z_block_reason"] = ""

    blocked = base_mask & (~allowed_mask)
    out.loc[blocked & (~have_zone), "v6z_block_reason"] = "zone_inputs_missing"
    if mode == "user_percent":
        out.loc[blocked & have_zone & out["v6z_final_direction"].eq("LONG") & near_low_long_kill, "v6z_block_reason"] = (
            out["v6z_block_reason"].mask(out["v6z_block_reason"].eq(""), "long_near_or_below_6m_low")
        )
        out.loc[blocked & have_zone & out["v6z_final_direction"].eq("LONG") & near_high_long_kill, "v6z_block_reason"] = (
            out["v6z_block_reason"].mask(out["v6z_block_reason"].eq(""), "long_near_or_above_6m_high")
        )
        out.loc[blocked & have_zone & out["v6z_final_direction"].eq("SHORT") & short_mid_kill, "v6z_block_reason"] = (
            out["v6z_block_reason"].mask(out["v6z_block_reason"].eq(""), "short_in_mid_6m_range")
        )
    else:
        out.loc[blocked & have_zone & out["v6z_final_direction"].eq("LONG") & (~long_cond), "v6z_block_reason"] = (
            out["v6z_block_reason"].mask(out["v6z_block_reason"].eq(""), "long_zone_fail")
        )
        out.loc[blocked & have_zone & out["v6z_final_direction"].eq("SHORT") & (~short_cond), "v6z_block_reason"] = (
            out["v6z_block_reason"].mask(out["v6z_block_reason"].eq(""), "short_zone_fail")
        )
    out.loc[blocked & (~liq_ok), "v6z_block_reason"] = (
        out["v6z_block_reason"].mask(out["v6z_block_reason"].eq(""), "low_liquidity")
    )
    out.loc[blocked & out["v6z_block_reason"].eq(""), "v6z_block_reason"] = "zone_block_other"

    candidates = out[base_mask].copy().sort_values(["signal_date", "ticker", "signal_key"], kind="mergesort")
    allowed = candidates[candidates["v6z_signal"]].copy()
    rejected = candidates[~candidates["v6z_signal"]].copy()

    summary = {
        "input_rows": int(len(df)),
        "candidate_rows": int(len(candidates)),
        "allowed_rows": int(len(allowed)),
        "blocked_rows": int(len(rejected)),
        "allowed_long": int(allowed["v6z_direction"].eq("LONG").sum()),
        "allowed_short": int(allowed["v6z_direction"].eq("SHORT").sum()),
        "direction_mode": str(direction_mode).strip().lower(),
        "direction_col": direction_col,
        "entry_col": entry_col,
        "window_bars": int(window_bars),
        "min_history_bars": int(min_history_bars),
        "atr_period": int(atr_period),
        "zone_model": mode,
        "atr_near_mult": float(atr_near_mult),
        "atr_breakout_mult": float(atr_breakout_mult),
        "pos_low_thresh": float(pos_low_thresh),
        "pos_high_thresh": float(pos_high_thresh),
        "long_low_kill_mult": float(long_low_kill_mult),
        "long_high_kill_low_mult": float(long_high_kill_low_mult),
        "long_high_kill_high_mult": float(long_high_kill_high_mult),
        "short_mid_low_mult": float(short_mid_low_mult),
        "short_mid_high_mult": float(short_mid_high_mult),
        "liq_window": int(liq_window),
        "use_liquidity_gate": bool(use_liquidity_gate),
        "min_med_dollar_vol": float(min_med_dollar_vol),
        "source_order": list(source_order_override),
        "block_reason_counts": rejected["v6z_block_reason"].value_counts(dropna=False).to_dict() if not rejected.empty else {},
        "performance_all_allowed": _perf_payload(allowed),
        "performance_long_allowed": _perf_payload(allowed[allowed["v6z_direction"].eq("LONG")].copy()),
        "performance_short_allowed": _perf_payload(allowed[allowed["v6z_direction"].eq("SHORT")].copy()),
    }
    return out, allowed, rejected, summary


def main() -> None:
    parser = argparse.ArgumentParser(description="V6 range-zone filter using 6M rolling high/low.")
    parser.add_argument("--input", required=True, type=str, help="Input hd_parameter_analysis CSV/Parquet.")
    parser.add_argument("--output-annotated", type=str, default="", help="Output CSV for full input rows + V6 zone columns.")
    parser.add_argument("--output-signals", type=str, default="", help="Output CSV for allowed V6 zone signals.")
    parser.add_argument("--output-blocked", type=str, default="", help="Output CSV for blocked V6 zone candidates.")
    parser.add_argument("--output-summary", type=str, default="", help="Output JSON summary path.")
    parser.add_argument(
        "--direction-mode",
        type=str,
        default="final_only",
        choices=["mix_legacy_short_wins", "final_only", "legacy_only"],
        help="Direction stream mode.",
    )
    parser.add_argument("--window-bars", type=int, default=126, help="Rolling bars for 6M high/low.")
    parser.add_argument(
        "--min-history-bars",
        type=int,
        default=40,
        help="Minimum bars required to compute rolling high/low within the window.",
    )
    parser.add_argument(
        "--zone-model",
        type=str,
        default="user_percent",
        choices=["user_percent", "atr_range", "atr_breakout", "range_pos", "range_pos_follow"],
        help="Zone model: user_percent (your original), atr_range (mean-revert near boundaries), atr_breakout (outside range).",
    )
    parser.add_argument("--atr-period", type=int, default=14, help="ATR lookback used by ATR zone models.")
    parser.add_argument("--atr-near-mult", type=float, default=1.0, help="For atr_range: near-boundary buffer in ATR units.")
    parser.add_argument("--atr-breakout-mult", type=float, default=0.5, help="For atr_breakout: breakout distance in ATR units.")
    parser.add_argument("--pos-low-thresh", type=float, default=0.15, help="For range_pos: LONG allowed when range position <= this.")
    parser.add_argument("--pos-high-thresh", type=float, default=0.85, help="For range_pos: SHORT allowed when range position >= this.")
    parser.add_argument("--long-low-kill-mult", type=float, default=1.05, help="Kill LONG when close <= low * this.")
    parser.add_argument(
        "--long-high-kill-low-mult",
        type=float,
        default=0.95,
        help="Kill LONG near high lower bound: close >= high * this.",
    )
    parser.add_argument(
        "--long-high-kill-high-mult",
        type=float,
        default=1.25,
        help="Kill LONG near high upper bound: close <= high * this.",
    )
    parser.add_argument("--short-mid-low-mult", type=float, default=1.10, help="Kill SHORT middle band low: close >= low * this.")
    parser.add_argument("--short-mid-high-mult", type=float, default=0.90, help="Kill SHORT middle band high: close <= high * this.")
    parser.add_argument("--liq-window", type=int, default=20, help="Rolling window for median dollar volume.")
    parser.add_argument("--no-liquidity-gate", action="store_true", help="Disable median-dollar-volume filter.")
    parser.add_argument("--min-med-dollar-vol", type=float, default=10_000_000.0, help="Minimum rolling median dollar volume.")
    parser.add_argument(
        "--source-order",
        type=str,
        default="db,cache",
        help="Comma-separated OHLCV source priority for accessor (e.g. db,cache or db,cache,vendor).",
    )
    args = parser.parse_args()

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

    annotated, allowed, blocked, summary = _build_v6z(
        inp,
        direction_mode=str(args.direction_mode).strip().lower(),
        window_bars=int(args.window_bars),
        min_history_bars=int(args.min_history_bars),
        atr_period=int(args.atr_period),
        zone_model=str(args.zone_model).strip().lower(),
        atr_near_mult=float(args.atr_near_mult),
        atr_breakout_mult=float(args.atr_breakout_mult),
        pos_low_thresh=float(args.pos_low_thresh),
        pos_high_thresh=float(args.pos_high_thresh),
        long_low_kill_mult=float(args.long_low_kill_mult),
        long_high_kill_low_mult=float(args.long_high_kill_low_mult),
        long_high_kill_high_mult=float(args.long_high_kill_high_mult),
        short_mid_low_mult=float(args.short_mid_low_mult),
        short_mid_high_mult=float(args.short_mid_high_mult),
        liq_window=int(args.liq_window),
        use_liquidity_gate=not bool(args.no_liquidity_gate),
        min_med_dollar_vol=float(args.min_med_dollar_vol),
        source_order_override=source_order,
    )

    default_annotated = input_path.parent / f"{input_path.stem}_v6z_annotated.csv"
    default_signals = input_path.parent / f"{input_path.stem}_v6z_signals.csv"
    default_blocked = input_path.parent / f"{input_path.stem}_v6z_blocked.csv"
    default_summary = input_path.parent / f"{input_path.stem}_v6z_summary.json"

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
    print(f"Direction mode: {summary['direction_mode']}")
    print(f"Candidates (direction + entry): {summary['candidate_rows']}")
    print(f"Allowed V6Z rows: {summary['allowed_rows']} (LONG={summary['allowed_long']}, SHORT={summary['allowed_short']})")
    print(f"Blocked V6Z rows: {summary['blocked_rows']}")
    print(f"Direction source: {summary['direction_col']}")
    print(f"Entry source: {summary['entry_col']}")
    print(f"Zone model: {summary.get('zone_model')}")
    if summary.get("zone_model") == "user_percent":
        print(
            "Long kill zones: "
            f"close <= low*{summary['long_low_kill_mult']} "
            f"OR (close between high*{summary['long_high_kill_low_mult']} and high*{summary['long_high_kill_high_mult']})"
        )
        print(
            "Short kill zone: "
            f"close between low*{summary['short_mid_low_mult']} and high*{summary['short_mid_high_mult']}"
        )
    elif summary.get("zone_model") == "atr_range":
        print(f"ATR range model: LONG near low <= low + {summary.get('atr_near_mult')}*ATR, SHORT near high >= high - {summary.get('atr_near_mult')}*ATR")
    elif summary.get("zone_model") == "range_pos":
        print(f"Range-position model: LONG pos <= {summary.get('pos_low_thresh')}, SHORT pos >= {summary.get('pos_high_thresh')}")
    elif summary.get("zone_model") == "range_pos_follow":
        print(f"Range-position follow model: LONG pos >= {summary.get('pos_high_thresh')}, SHORT pos <= {summary.get('pos_low_thresh')}")
    else:
        print(f"ATR breakout model: LONG > high + {summary.get('atr_breakout_mult')}*ATR, SHORT < low - {summary.get('atr_breakout_mult')}*ATR")
    print(f"OHLCV source order: {','.join(summary.get('source_order', []))}")
    print(f"Liquidity gate: {summary.get('use_liquidity_gate', False)} (med_dollar_vol{summary.get('liq_window')} >= {summary.get('min_med_dollar_vol')})")
    print(f"Wrote annotated: {out_annotated}")
    print(f"Wrote signals: {out_signals}")
    print(f"Wrote blocked: {out_blocked}")
    print(f"Wrote summary: {out_summary}")


if __name__ == "__main__":
    main()
