import argparse
from pathlib import Path
from typing import Optional

import pandas as pd


DEFAULT_INPUT = "research/models/HoneyDew/20260302_02/hd_parameter_analysis_with_industry.csv"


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


def _coalesce_direction(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    final_candidates = [c for c in ["step05__final_direction", "final_direction"] if c in out.columns]
    legacy_candidates = [c for c in ["step05__legacy_direction", "legacy_direction"] if c in out.columns]

    final_dir = pd.Series([""] * len(out), index=out.index, dtype="object")
    for c in final_candidates:
        final_dir = final_dir.mask(final_dir.eq(""), out[c].map(_norm_direction))

    legacy_dir = pd.Series([""] * len(out), index=out.index, dtype="object")
    for c in legacy_candidates:
        legacy_dir = legacy_dir.mask(legacy_dir.eq(""), out[c].map(_norm_direction))

    eff = final_dir.where(final_dir.ne(""), legacy_dir)
    conflict = final_dir.ne("") & legacy_dir.ne("") & final_dir.ne(legacy_dir)
    # Conflict override requested: if legacy says SHORT, prefer legacy SHORT.
    prefer_legacy_short = conflict & legacy_dir.eq("SHORT")
    eff = eff.mask(prefer_legacy_short, "SHORT")

    source = pd.Series(["none"] * len(out), index=out.index, dtype="object")
    source = source.mask(final_dir.ne("") & legacy_dir.eq(""), "current_final")
    source = source.mask(final_dir.eq("") & legacy_dir.ne(""), "legacy")
    source = source.mask(final_dir.ne("") & legacy_dir.ne("") & final_dir.eq(legacy_dir), "both_same")
    source = source.mask(conflict, "both_conflict_prefer_final")
    source = source.mask(prefer_legacy_short, "both_conflict_prefer_legacy_short")

    out["v5_direction"] = eff
    out["v5_final_direction"] = final_dir
    out["v5_legacy_direction"] = legacy_dir
    out["v5_direction_source"] = source
    return out


def _load_input(path: Path) -> pd.DataFrame:
    if not path.exists():
        raise FileNotFoundError(f"Input file not found: {path}")
    if path.suffix.lower() == ".parquet":
        df = pd.read_parquet(path).copy()
    else:
        df = pd.read_csv(path).copy()

    if "ticker" not in df.columns:
        if "step05__ticker" in df.columns:
            df["ticker"] = df["step05__ticker"]
        else:
            raise ValueError("Input is missing ticker column (ticker / step05__ticker)")
    if "signal_date" not in df.columns:
        if "step05__signal_date" in df.columns:
            df["signal_date"] = df["step05__signal_date"]
        else:
            raise ValueError("Input is missing signal_date column (signal_date / step05__signal_date)")

    if "signal_key" not in df.columns:
        df["signal_key"] = (
            df["ticker"].astype(str).str.upper().str.strip()
            + "|"
            + pd.to_datetime(df["signal_date"], errors="coerce").astype(str)
            + "|"
            + df.index.astype(str)
        )

    df["ticker"] = df["ticker"].astype(str).str.upper().str.strip()
    df["signal_date"] = pd.to_datetime(df["signal_date"], errors="coerce").dt.normalize()
    return df


def _run_filter(
    df: pd.DataFrame,
    *,
    direction: str,
    perf_col: str,
    perf_threshold: float,
    cooldown_days: int,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    if perf_col not in df.columns:
        raise ValueError(f"Performance column not found: {perf_col}")

    work = _coalesce_direction(df)
    work["v5_perf_value"] = pd.to_numeric(work[perf_col], errors="coerce")

    work = work[(work["ticker"] != "") & work["signal_date"].notna() & work["v5_direction"].eq(direction)].copy()
    work = work.sort_values(["ticker", "signal_date", "signal_key"]).reset_index(drop=True)

    allowed_rows: list[pd.Series] = []
    blocked_perm_rows: list[dict[str, object]] = []
    blocked_cd_rows: list[pd.Series] = []
    cooldown_rows: list[dict[str, object]] = []

    for ticker, grp in work.groupby("ticker", sort=False):
        g = grp.sort_values(["signal_date", "signal_key"]).copy()
        if g.empty:
            continue

        first_idx = g.index[0]
        first_row = g.loc[first_idx]
        first_perf = float(first_row["v5_perf_value"]) if pd.notna(first_row["v5_perf_value"]) else float("nan")
        first_ok = pd.notna(first_row["v5_perf_value"]) and float(first_row["v5_perf_value"]) >= float(perf_threshold)

        if not first_ok:
            blocked_perm_rows.append(
                {
                    "ticker": ticker,
                    "first_signal_date": first_row["signal_date"],
                    "first_signal_key": first_row.get("signal_key"),
                    "first_perf_col": perf_col,
                    "first_perf_value": first_perf,
                    "threshold": float(perf_threshold),
                    "block_reason": "first_signal_under_threshold",
                }
            )
            g = g.copy()
            g["v5_decision"] = "blocked_permanent_first_underperform"
            blocked_cd_rows.extend([r for _, r in g.iterrows()])
            continue

        next_allowed = first_row["signal_date"] + pd.Timedelta(days=int(cooldown_days))
        r0 = first_row.copy()
        r0["v5_decision"] = "allowed_first_signal_passed_threshold"
        r0["v5_next_allowed_date"] = next_allowed
        allowed_rows.append(r0)
        cooldown_rows.append(
            {
                "ticker": ticker,
                "signal_key": first_row.get("signal_key"),
                "signal_date": first_row["signal_date"],
                "cooldown_days": int(cooldown_days),
                "block_until_exclusive": next_allowed,
            }
        )

        for i in range(1, len(g)):
            row = g.iloc[i].copy()
            sig_dt = row["signal_date"]
            if sig_dt < next_allowed:
                row["v5_decision"] = "blocked_cooldown"
                row["v5_next_allowed_date"] = next_allowed
                blocked_cd_rows.append(row)
                continue

            next_allowed = sig_dt + pd.Timedelta(days=int(cooldown_days))
            row["v5_decision"] = "allowed_after_cooldown"
            row["v5_next_allowed_date"] = next_allowed
            allowed_rows.append(row)
            cooldown_rows.append(
                {
                    "ticker": ticker,
                    "signal_key": row.get("signal_key"),
                    "signal_date": sig_dt,
                    "cooldown_days": int(cooldown_days),
                    "block_until_exclusive": next_allowed,
                }
            )

    allowed_df = pd.DataFrame(allowed_rows).copy()
    perm_df = pd.DataFrame(blocked_perm_rows).copy()
    blocked_df = pd.DataFrame(blocked_cd_rows).copy()
    cooldown_df = pd.DataFrame(cooldown_rows).copy()

    if not allowed_df.empty:
        allowed_df = allowed_df.sort_values(["signal_date", "ticker", "signal_key"]).reset_index(drop=True)
    if not blocked_df.empty:
        blocked_df = blocked_df.sort_values(["signal_date", "ticker", "signal_key"]).reset_index(drop=True)
    if not perm_df.empty:
        perm_df = perm_df.sort_values(["first_signal_date", "ticker"]).reset_index(drop=True)
    if not cooldown_df.empty:
        cooldown_df = cooldown_df.sort_values(["signal_date", "ticker"]).reset_index(drop=True)

    return allowed_df, perm_df, blocked_df, cooldown_df


def _default_outputs(input_path: Path) -> tuple[Path, Path, Path, Path]:
    stem = input_path.stem
    parent = input_path.parent
    return (
        parent / f"{stem}_v5_signals.csv",
        parent / f"{stem}_v5_permanent_blocklist.csv",
        parent / f"{stem}_v5_cooldown_blocked.csv",
        parent / f"{stem}_v5_cooldown_windows.csv",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Build v5 HoneyDew signal CSV with permanent and cooldown blocks.")
    parser.add_argument("--input", type=str, default=DEFAULT_INPUT, help="Input hd_parameter_analysis CSV/Parquet path.")
    parser.add_argument("--output-signals", type=str, default="", help="Filtered v5 signals CSV path.")
    parser.add_argument("--output-perm-block", type=str, default="", help="Permanent blocklist CSV path.")
    parser.add_argument("--output-cooldown-blocked", type=str, default="", help="Cooldown-blocked signals CSV path.")
    parser.add_argument("--output-cooldown-windows", type=str, default="", help="Cooldown windows CSV path.")
    parser.add_argument("--direction", type=str, default="LONG", help="Direction to filter (LONG or SHORT).")
    parser.add_argument("--perf-col", type=str, default="4d_ret", help="Column used to assess first-signal quality.")
    parser.add_argument("--perf-threshold", type=float, default=0.07, help="First-signal pass threshold (e.g., 0.07 = 7%).")
    parser.add_argument("--cooldown-days", type=int, default=30, help="Min days before same ticker can emit again.")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[3]
    input_path = _resolve_path(args.input, repo_root)
    out_default = _default_outputs(input_path)
    output_signals = _resolve_path(args.output_signals, repo_root) if str(args.output_signals).strip() else out_default[0]
    output_perm = _resolve_path(args.output_perm_block, repo_root) if str(args.output_perm_block).strip() else out_default[1]
    output_cd_blocked = (
        _resolve_path(args.output_cooldown_blocked, repo_root) if str(args.output_cooldown_blocked).strip() else out_default[2]
    )
    output_cd_windows = (
        _resolve_path(args.output_cooldown_windows, repo_root) if str(args.output_cooldown_windows).strip() else out_default[3]
    )

    output_signals.parent.mkdir(parents=True, exist_ok=True)
    output_perm.parent.mkdir(parents=True, exist_ok=True)
    output_cd_blocked.parent.mkdir(parents=True, exist_ok=True)
    output_cd_windows.parent.mkdir(parents=True, exist_ok=True)

    direction = _norm_direction(args.direction)
    if direction == "":
        raise ValueError(f"Unsupported --direction value: {args.direction}")

    df = _load_input(input_path)
    allowed, perm, blocked, cooldown = _run_filter(
        df,
        direction=direction,
        perf_col=str(args.perf_col),
        perf_threshold=float(args.perf_threshold),
        cooldown_days=int(args.cooldown_days),
    )

    allowed.to_csv(output_signals, index=False)
    perm.to_csv(output_perm, index=False)
    blocked.to_csv(output_cd_blocked, index=False)
    cooldown.to_csv(output_cd_windows, index=False)

    print(f"Input rows: {len(df)}")
    print(f"Direction: {direction}")
    print(f"Allowed rows: {len(allowed)} -> {output_signals}")
    print(f"Permanent block tickers: {len(perm)} -> {output_perm}")
    print(f"Blocked rows (cooldown/permanent): {len(blocked)} -> {output_cd_blocked}")
    print(f"Cooldown windows: {len(cooldown)} -> {output_cd_windows}")


if __name__ == "__main__":
    main()
