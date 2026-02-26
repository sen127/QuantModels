#!/usr/bin/env python3
from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path

import pandas as pd


def _guess_sep(path: Path) -> str | None:
    name = path.name.upper()
    if name.startswith("ATS_") and (name.endswith(".CSV") or ".CSV" in name):
        return "|"
    return None


def _read_csv_safe(path: Path, sep: str | None, infer_types: bool) -> pd.DataFrame:
    read_kwargs: dict = {}
    if sep is None:
        sep = _guess_sep(path)
    if sep is None:
        read_kwargs["sep"] = None
        read_kwargs["engine"] = "python"
    else:
        read_kwargs["sep"] = sep
        read_kwargs["low_memory"] = False

    if not infer_types:
        read_kwargs["dtype"] = str
        read_kwargs["keep_default_na"] = False
        read_kwargs["na_filter"] = False

    return pd.read_csv(path, **read_kwargs)


def _now_stamp() -> tuple[str, str]:
    now = datetime.now()
    return now.strftime("%Y-%m-%d"), now.strftime("%H%M")


def _read_csv(path: Path, *, sep: str | None, infer_types: bool) -> pd.DataFrame:
    return _read_csv_safe(path, sep=sep, infer_types=infer_types)


def _append_parquet(path: Path, df: pd.DataFrame) -> None:
    if path.exists():
        try:
            old = pd.read_parquet(path)
            df = pd.concat([old, df], ignore_index=True)
        except Exception:
            pass
    # Dedupe on signal_key when present (keep newest row by available timestamp).
    # Non-signal tapes remain append-only by design.
    if "signal_key" in df.columns:
        keys = df["signal_key"].astype(str).str.strip()
        has_key = keys.ne("") & (~keys.str.lower().isin({"nan", "none", "<na>"}))

        with_key = df.loc[has_key].copy()
        without_key = df.loc[~has_key].copy()

        if not with_key.empty:
            # Prefer strongest runtime timestamp first; fall back to recorder metadata.
            ts = pd.Series(pd.NaT, index=with_key.index, dtype="datetime64[ns, UTC]")
            for c in ["run_ts", "step5b_run_ts", "asof_ts", "_record_asof_date"]:
                if c in with_key.columns:
                    parsed = pd.to_datetime(with_key[c], errors="coerce", utc=True)
                    ts = ts.where(ts.notna(), parsed)
            if {"_record_asof_date", "_record_asof_hhmm"}.issubset(set(with_key.columns)):
                rec_ts = pd.to_datetime(
                    with_key["_record_asof_date"].astype(str) + " " + with_key["_record_asof_hhmm"].astype(str),
                    errors="coerce",
                    utc=True,
                )
                ts = ts.where(ts.notna(), rec_ts)

            with_key["__dedupe_ts"] = ts
            with_key["__row_ord"] = range(len(with_key))
            with_key = with_key.sort_values(["__dedupe_ts", "__row_ord"], ascending=[True, True], kind="mergesort")
            with_key = with_key.drop_duplicates(subset=["signal_key"], keep="last")
            with_key = with_key.drop(columns=["__dedupe_ts", "__row_ord"], errors="ignore")

            df = pd.concat([with_key, without_key], ignore_index=True)

    df.to_parquet(path, index=False)


def main() -> int:
    ap = argparse.ArgumentParser(description="Record step tape artifacts from a CSV output.")
    ap.add_argument("--step", required=True, help="Step name (e.g., step01_candidates_T1).")
    ap.add_argument("--csv", required=True, help="Source CSV path.")
    ap.add_argument("--tape-root", required=True, help="Tape root dir (e.g., data/tape).")
    ap.add_argument("--asof-date", default="", help="YYYY-MM-DD (defaults to today).")
    ap.add_argument("--timestamp", default="", help="HHMM (defaults to now).")
    ap.add_argument("--sep", default=None, help="CSV delimiter (optional).")
    ap.add_argument("--infer-types", action="store_true", help="Infer column types (default: preserve as strings).")
    ap.add_argument("--tape-file", default="", help="Optional explicit tape file path.")
    args = ap.parse_args()

    csv_path = Path(args.csv).expanduser().resolve()
    if not csv_path.exists():
        print(f"[record_step_artifacts] missing csv: {csv_path}")
        return 1

    asof, ts = _now_stamp()
    if args.asof_date:
        asof = args.asof_date
    if args.timestamp:
        ts = args.timestamp

    df = _read_csv(csv_path, sep=args.sep, infer_types=bool(args.infer_types))

    tape_root = Path(args.tape_root).expanduser().resolve()

    # Normalize step key to reduce tape file count while keeping provenance in columns.
    step_key = args.step
    if step_key.endswith("_T1") or step_key.endswith("_T2"):
        step_key = step_key[:-3]
    if step_key in {"step01_history_T1", "step01_history_T2", "step01_history"}:
        step_key = "step01"
    if step_key in {"step07_orders_T1", "step07_orders_T2"}:
        step_key = "step07_orders"

    # Collapse Step01 into its history ledger, and drop orders tape
    # (orders are a subset of the plan and not needed as a separate tape).
    if step_key == "step01":
        step_key = "step01_history"
    if step_key == "step07_orders":
        print("[record_step_artifacts] skip tape for step07_orders (subset of step07 plan).")
        return 0

    df["_record_step"] = args.step
    df["_record_asof_date"] = asof
    df["_record_asof_hhmm"] = ts
    df["_record_source_csv"] = str(csv_path)

    if args.tape_file:
        tape_path = Path(args.tape_file).expanduser().resolve()
        tape_path.parent.mkdir(parents=True, exist_ok=True)
    else:
        tape_root.mkdir(parents=True, exist_ok=True)
        tape_path = tape_root / f"{step_key}.parquet"

    _append_parquet(tape_path, df)
    print(f"[record_step_artifacts] tape={tape_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
