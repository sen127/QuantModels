#!/usr/bin/env python3
"""
Build one combined HoneyDew audit ledger (CSV + parquet), one row per signal.

Signal identity:
- source_engine + ticker + side + entry_ts

Data sources:
- Step7 Core active/entries/exits
- Step114 active/entries/exits
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
from typing import List

import numpy as np
import pandas as pd


def _read_csv(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    try:
        return pd.read_csv(path)
    except Exception:
        return pd.DataFrame()


def _clean_text(s: pd.Series) -> pd.Series:
    return s.fillna("").astype(str).str.strip()


def _to_num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s, errors="coerce")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _prep(df: pd.DataFrame, source_engine: str, record_source: str) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame()
    d = df.copy()
    d["source_engine"] = source_engine
    d["record_source"] = record_source

    # Core identity fields
    d["ticker"] = _clean_text(d.get("ticker", pd.Series(index=d.index))).str.upper()
    d["side"] = _clean_text(d.get("side", pd.Series(index=d.index))).str.upper()
    d["entry_ts"] = _clean_text(d.get("entry_ts", pd.Series(index=d.index)))
    d["signal_date"] = _clean_text(d.get("signal_date", pd.Series(index=d.index)))
    d["signal_date"] = pd.to_datetime(d["signal_date"], errors="coerce").dt.strftime("%Y-%m-%d").fillna("")

    # Fallback signal_date from entry/exit date if missing.
    if "entry_date" in d.columns:
        m = d["signal_date"].eq("")
        d.loc[m, "signal_date"] = pd.to_datetime(d.loc[m, "entry_date"], errors="coerce").dt.strftime("%Y-%m-%d").fillna("")
    if "exit_date" in d.columns:
        m = d["signal_date"].eq("")
        d.loc[m, "signal_date"] = pd.to_datetime(d.loc[m, "exit_date"], errors="coerce").dt.strftime("%Y-%m-%d").fillna("")

    # Event timestamp preference
    d["event_ts"] = ""
    if "exit_ts" in d.columns:
        d["event_ts"] = _clean_text(d["exit_ts"])
    m = d["event_ts"].eq("")
    d.loc[m, "event_ts"] = d.loc[m, "entry_ts"]
    if "last_update_ts" in d.columns:
        m = d["event_ts"].eq("")
        d.loc[m, "event_ts"] = _clean_text(d.loc[m, "last_update_ts"])
    if "asof_ts" in d.columns:
        m = d["event_ts"].eq("")
        d.loc[m, "event_ts"] = _clean_text(d.loc[m, "asof_ts"])

    d["position_id"] = _clean_text(d.get("position_id", pd.Series(index=d.index)))
    d["run_id"] = _clean_text(d.get("run_id", pd.Series(index=d.index)))
    if "entry_run_id" in d.columns:
        m = d["run_id"].eq("")
        d.loc[m, "run_id"] = _clean_text(d.loc[m, "entry_run_id"])

    d["status"] = _clean_text(d.get("status", pd.Series(index=d.index))).str.upper()
    if record_source == "entry":
        d["status"] = "OPEN"
    elif record_source == "exit":
        d["status"] = "CLOSED"
    else:
        m = d["status"].eq("")
        d.loc[m, "status"] = "OPEN"

    # Unified id: one row per signal.
    # Prefer entry_ts (shared by entry/active/exit), then position_id, then entry_date+entry_hhmm.
    uid_tail = d["entry_ts"].copy()
    m = uid_tail.eq("")
    uid_tail.loc[m] = d.loc[m, "position_id"]
    m = uid_tail.eq("")
    uid_tail.loc[m] = d.loc[m, "entry_date"] + " " + _clean_text(d.get("entry_hhmm", pd.Series(index=d.index)))
    d["signal_uid"] = d["source_engine"] + "|" + d["ticker"] + "|" + d["side"] + "|" + uid_tail

    # Normalize commonly used numeric fields if present.
    num_cols = [
        "entry_price", "entry_score", "size_usd", "peak_redd", "last_redd", "last_gross",
        "last_price", "last_score", "age_bdays", "stop_loss", "target_exit",
        "recheck_fail_count", "exit_price", "gross_ret", "redd", "pnl_usd",
    ]
    for c in num_cols:
        if c in d.columns:
            d[c] = _to_num(d[c])

    # Reason fields
    d["entry_reason"] = _clean_text(d.get("entry_reason", pd.Series(index=d.index)))
    d["exit_reason"] = _clean_text(d.get("exit_reason", pd.Series(index=d.index)))

    d["ingested_ts_utc"] = _utc_now_iso()
    return d


def _merge_one_signal(g: pd.DataFrame) -> pd.Series:
    g = g.copy()
    g["__ts"] = pd.to_datetime(g["event_ts"], errors="coerce", utc=True)
    g = g.sort_values("__ts", kind="mergesort")
    out = g.iloc[-1].copy()

    # Backfill non-null values from most recent to oldest.
    for c in g.columns:
        if c == "__ts":
            continue
        col = g[c]
        if col.dtype == object:
            good = col.notna() & (col.astype(str).str.strip() != "")
        else:
            good = col.notna()
        if good.any():
            out[c] = col.loc[good].iloc[-1]

    # If any exit row exists, force CLOSED.
    has_exit = (g["record_source"] == "exit").any()
    if has_exit:
        out["status"] = "CLOSED"
    elif str(out.get("status", "")).strip() == "":
        out["status"] = "OPEN"

    # Days held
    age = pd.to_numeric(out.get("age_bdays"), errors="coerce")
    if pd.notna(age):
        out["days_held"] = int(age)
    else:
        et = pd.to_datetime(out.get("entry_ts"), errors="coerce", utc=True)
        xt = pd.to_datetime(out.get("exit_ts"), errors="coerce", utc=True)
        if pd.isna(xt):
            xt = pd.Timestamp.now(tz="UTC")
        if pd.notna(et) and pd.notna(xt):
            out["days_held"] = max(0, int((xt - et).total_seconds() // 86400))
        else:
            out["days_held"] = np.nan

    return out.drop(labels=["__ts"], errors="ignore")


def _build_combined(frames: List[pd.DataFrame]) -> pd.DataFrame:
    non_empty = [x for x in frames if x is not None and not x.empty]
    if not non_empty:
        return pd.DataFrame()
    all_rows = pd.concat(non_empty, ignore_index=True, sort=False)
    all_rows = all_rows[all_rows["signal_uid"].astype(str).str.strip().ne("")].copy()
    merged = all_rows.groupby("signal_uid", sort=False).apply(_merge_one_signal, include_groups=False)
    out = merged if isinstance(merged, pd.DataFrame) else merged.to_frame().T
    # Keep signal_uid as an output column regardless of pandas groupby behavior.
    if "signal_uid" in out.columns:
        out = out.reset_index(drop=True)
    else:
        out = out.reset_index()
        if "level_0" in out.columns and "signal_uid" not in out.columns:
            out = out.rename(columns={"level_0": "signal_uid"})
        elif "index" in out.columns and "signal_uid" not in out.columns:
            out = out.rename(columns={"index": "signal_uid"})
    return out


def _write(df: pd.DataFrame, out_csv: Path, out_parquet: Path) -> None:
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out_csv, index=False)
    df.to_parquet(out_parquet, index=False)


def main() -> int:
    ap = argparse.ArgumentParser(description="Build combined HoneyDew signal audit ledger.")
    ap.add_argument("--out-csv", default="HoneyDew/data/signals/active_signals_combined.csv")
    ap.add_argument("--out-parquet", default="HoneyDew/data/signals/active_signals_combined.parquet")
    ap.add_argument("--step7-active", default="HoneyDew/data/live/step7_core/state/active_positions.csv")
    ap.add_argument("--step7-entries", default="HoneyDew/data/live/step7_core/ledger/entries.csv")
    ap.add_argument("--step7-exits", default="HoneyDew/data/live/step7_core/ledger/exits.csv")
    ap.add_argument("--step114-active", default="HoneyDew/data/live/step114/state/active_positions.csv")
    ap.add_argument("--step114-entries", default="HoneyDew/data/live/step114/ledger/entries.csv")
    ap.add_argument("--step114-exits", default="HoneyDew/data/live/step114/ledger/exits.csv")
    ap.add_argument("--open-only", action="store_true", help="Keep only OPEN rows in final combined ledger output.")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    frames = [
        _prep(_read_csv(Path(args.step7_active)), "step7_core", "active_position"),
        _prep(_read_csv(Path(args.step7_entries)), "step7_core", "entry"),
        _prep(_read_csv(Path(args.step7_exits)), "step7_core", "exit"),
        _prep(_read_csv(Path(args.step114_active)), "step114", "active_position"),
        _prep(_read_csv(Path(args.step114_entries)), "step114", "entry"),
        _prep(_read_csv(Path(args.step114_exits)), "step114", "exit"),
    ]

    out = _build_combined(frames)
    if out.empty:
        if args.verbose:
            print("[combined-ledger] no rows from sources; nothing written")
        return 0

    # Keep deterministic order.
    sort_cols = [c for c in ["source_engine", "ticker", "side", "entry_ts"] if c in out.columns]
    if sort_cols:
        out = out.sort_values(sort_cols, kind="mergesort").reset_index(drop=True)

    if args.open_only and "status" in out.columns:
        out = out[out["status"].astype(str).str.upper().eq("OPEN")].copy()

    _write(out, Path(args.out_csv), Path(args.out_parquet))
    if args.verbose:
        print(f"[combined-ledger] wrote rows={len(out)} csv={args.out_csv} parquet={args.out_parquet}")
        if "source_engine" in out.columns:
            print("[combined-ledger] source counts:\n" + out["source_engine"].value_counts(dropna=False).to_string())
        if "status" in out.columns:
            print("[combined-ledger] status counts:\n" + out["status"].value_counts(dropna=False).to_string())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
