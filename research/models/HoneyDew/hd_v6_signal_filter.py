#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd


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
) -> tuple[pd.Series, pd.Series, pd.Series, str, str]:
    final_col = next((c for c in ["step05__final_direction", "final_direction"] if c in df.columns), "")
    legacy_col = next((c for c in ["step05__legacy_direction", "legacy_direction"] if c in df.columns), "")

    final_dir = df[final_col].map(_norm_direction) if final_col else pd.Series("", index=df.index, dtype="object")
    legacy_dir = df[legacy_col].map(_norm_direction) if legacy_col else pd.Series("", index=df.index, dtype="object")

    eff = pd.Series("", index=df.index, dtype="object")
    source = pd.Series("none", index=df.index, dtype="object")

    if str(mode).strip().lower() == "legacy_only":
        eff = legacy_dir.copy()
        source = source.mask(legacy_dir.ne(""), "legacy")
        return eff, final_dir, legacy_dir, source, legacy_col

    if str(mode).strip().lower() == "final_only":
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


def _first_present_numeric(df: pd.DataFrame, candidates: list[str]) -> tuple[pd.Series, str]:
    for c in candidates:
        if c in df.columns:
            return pd.to_numeric(df[c], errors="coerce"), c
    return pd.Series(pd.NA, index=df.index, dtype="float64"), ""


def _build_v6(
    df: pd.DataFrame,
    *,
    long_rsi_min: float,
    short_rsi_max: float,
    direction_mode: str,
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

    v6_dir, final_dir, legacy_dir, source, direction_col = _coalesce_direction(
        out,
        mode=str(direction_mode).strip().lower(),
    )
    out["v6_final_direction"] = v6_dir
    out["v6_final_direction_source"] = source
    out["v6_final_direction_raw"] = final_dir
    out["v6_legacy_direction_raw"] = legacy_dir

    # Keep parity with Step5 executable rows when that flag exists.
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

    sma20, sma20_col = _first_present_numeric(out, ["close_vs_sma_20", "step05__sma20_dist", "sma20_dist"])
    sma50, sma50_col = _first_present_numeric(out, ["close_vs_sma_50", "step05__sma50_dist", "sma50_dist"])
    rsi14, rsi_col = _first_present_numeric(out, ["rsi_14", "step05__rsi_14", "rsi14", "rsi"])

    out["v6_sma20"] = sma20
    out["v6_sma50"] = sma50
    out["v6_rsi14"] = rsi14

    base_mask = out["v6_final_direction"].isin(["LONG", "SHORT"]) & entry_mask
    long_rule = (
        base_mask
        & out["v6_final_direction"].eq("LONG")
        & out["v6_sma20"].gt(0.0)
        & out["v6_sma50"].gt(0.0)
        & out["v6_rsi14"].gt(float(long_rsi_min))
    )
    short_rule = (
        base_mask
        & out["v6_final_direction"].eq("SHORT")
        & out["v6_sma20"].lt(0.0)
        & out["v6_sma50"].lt(0.0)
        & out["v6_rsi14"].lt(float(short_rsi_max))
    )
    signal_mask = long_rule | short_rule

    out["v6_long_rule_pass"] = long_rule
    out["v6_short_rule_pass"] = short_rule
    out["v6_signal"] = signal_mask
    out["v6_direction"] = ""
    out.loc[long_rule, "v6_direction"] = "LONG"
    out.loc[short_rule, "v6_direction"] = "SHORT"
    out["v6_rule_name"] = "SMA20_50_plus_RSI14"
    out["v6_block_reason"] = ""

    candidate_blocked = base_mask & (~signal_mask)
    long_blocked = candidate_blocked & out["v6_final_direction"].eq("LONG")
    short_blocked = candidate_blocked & out["v6_final_direction"].eq("SHORT")

    out.loc[long_blocked & out["v6_sma20"].le(0.0), "v6_block_reason"] = "long_sma20_non_positive"
    out.loc[long_blocked & out["v6_sma50"].le(0.0), "v6_block_reason"] = out["v6_block_reason"].mask(
        out["v6_block_reason"].eq(""),
        "long_sma50_non_positive",
    )
    out.loc[long_blocked & out["v6_rsi14"].le(float(long_rsi_min)), "v6_block_reason"] = out["v6_block_reason"].mask(
        out["v6_block_reason"].eq(""),
        f"long_rsi_le_{float(long_rsi_min):g}",
    )
    out.loc[long_blocked & out["v6_block_reason"].eq(""), "v6_block_reason"] = "long_missing_feature"

    out.loc[short_blocked & out["v6_sma20"].ge(0.0), "v6_block_reason"] = "short_sma20_non_negative"
    out.loc[short_blocked & out["v6_sma50"].ge(0.0), "v6_block_reason"] = out["v6_block_reason"].mask(
        out["v6_block_reason"].eq(""),
        "short_sma50_non_negative",
    )
    out.loc[short_blocked & out["v6_rsi14"].ge(float(short_rsi_max)), "v6_block_reason"] = out["v6_block_reason"].mask(
        out["v6_block_reason"].eq(""),
        f"short_rsi_ge_{float(short_rsi_max):g}",
    )
    out.loc[short_blocked & out["v6_block_reason"].eq(""), "v6_block_reason"] = "short_missing_feature"

    candidates = out[base_mask].copy().sort_values(["signal_date", "ticker", "signal_key"], kind="mergesort")
    allowed = candidates[candidates["v6_signal"]].copy()
    blocked = candidates[~candidates["v6_signal"]].copy()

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
            raw = pd.to_numeric(frame[col], errors="coerce")
            signed = np.where(frame["v6_direction"].eq("SHORT"), -raw, raw)
            signed = pd.Series(signed, index=frame.index).dropna()
            payload[f"n_{h}d"] = int(len(signed))
            payload[f"win_{h}d_pct"] = float((signed > 0).mean() * 100.0) if len(signed) else None
            payload[f"avg_{h}d_pct"] = float(signed.mean() * 100.0) if len(signed) else None
        return payload

    summary = {
        "input_rows": int(len(df)),
        "candidate_rows": int(len(candidates)),
        "allowed_rows": int(len(allowed)),
        "blocked_rows": int(len(blocked)),
        "allowed_long": int(allowed["v6_direction"].eq("LONG").sum()),
        "allowed_short": int(allowed["v6_direction"].eq("SHORT").sum()),
        "direction_col": direction_col,
        "entry_col": entry_col,
        "sma20_col": sma20_col,
        "sma50_col": sma50_col,
        "rsi_col": rsi_col,
        "direction_mode": str(direction_mode).strip().lower(),
        "long_rsi_min": float(long_rsi_min),
        "short_rsi_max": float(short_rsi_max),
        "performance_all_allowed": _perf_payload(allowed),
        "performance_long_allowed": _perf_payload(allowed[allowed["v6_direction"].eq("LONG")].copy()),
        "performance_short_allowed": _perf_payload(allowed[allowed["v6_direction"].eq("SHORT")].copy()),
    }
    return out, allowed, blocked, summary


def main() -> None:
    parser = argparse.ArgumentParser(description="V6 research filter: direction resolver + SMA20/50 + RSI(14) rules.")
    parser.add_argument("--input", required=True, type=str, help="Input hd_parameter_analysis CSV/Parquet.")
    parser.add_argument("--output-annotated", type=str, default="", help="Output CSV for full input rows + V6 columns.")
    parser.add_argument("--output-signals", type=str, default="", help="Output CSV for allowed V6 signals.")
    parser.add_argument("--output-blocked", type=str, default="", help="Output CSV for blocked V6 candidates.")
    parser.add_argument("--output-summary", type=str, default="", help="Output JSON summary path.")
    parser.add_argument(
        "--direction-mode",
        type=str,
        default="mix_legacy_short_wins",
        choices=["mix_legacy_short_wins", "final_only", "legacy_only"],
        help="Direction resolver: mix_legacy_short_wins matches V5 conflict behavior; final_only uses final_direction; legacy_only uses legacy_direction.",
    )
    parser.add_argument("--long-rsi-min", type=float, default=55.0, help="LONG rule: RSI must be > this value.")
    parser.add_argument("--short-rsi-max", type=float, default=30.0, help="SHORT rule: RSI must be < this value.")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[3]
    input_path = _resolve_path(args.input, repo_root)
    if not input_path.exists():
        raise FileNotFoundError(f"Input not found: {input_path}")

    if input_path.suffix.lower() == ".parquet":
        inp = pd.read_parquet(input_path).copy()
    else:
        inp = pd.read_csv(input_path).copy()

    annotated, allowed, blocked, summary = _build_v6(
        inp,
        long_rsi_min=float(args.long_rsi_min),
        short_rsi_max=float(args.short_rsi_max),
        direction_mode=str(args.direction_mode).strip().lower(),
    )

    default_annotated = input_path.parent / f"{input_path.stem}_v6_annotated.csv"
    default_signals = input_path.parent / f"{input_path.stem}_v6_signals.csv"
    default_blocked = input_path.parent / f"{input_path.stem}_v6_blocked.csv"
    default_summary = input_path.parent / f"{input_path.stem}_v6_summary.json"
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
    print(f"Allowed V6 rows: {summary['allowed_rows']} (LONG={summary['allowed_long']}, SHORT={summary['allowed_short']})")
    print(f"Blocked V6 rows: {summary['blocked_rows']}")
    print(f"Direction source: {summary['direction_col']}")
    print(f"SMA20 source: {summary['sma20_col']}")
    print(f"SMA50 source: {summary['sma50_col']}")
    print(f"RSI source: {summary['rsi_col']}")
    print(f"Wrote annotated: {out_annotated}")
    print(f"Wrote signals: {out_signals}")
    print(f"Wrote blocked: {out_blocked}")
    print(f"Wrote summary: {out_summary}")


if __name__ == "__main__":
    main()
