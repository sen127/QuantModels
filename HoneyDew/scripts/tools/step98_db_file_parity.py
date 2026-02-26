#!/usr/bin/env python3
"""Run Step98 in file mode vs DB mode and compare outputs over recent days."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

import duckdb
import numpy as np
import pandas as pd


ROOT_DIR = Path(__file__).resolve().parents[3]
HONEYDEW_DIR = ROOT_DIR / "HoneyDew"
STEP98_SCRIPT = HONEYDEW_DIR / "scripts" / "step98_hd_options_scan.py"
SNAPSHOT_ROOT = ROOT_DIR / "market_data" / "processed" / "options" / "alphavantage"
FEATURES_ROOT = HONEYDEW_DIR / "data" / "processed" / "options_features" / "alphavantage"
PARITY_ROOT = HONEYDEW_DIR / "data" / "processed" / "options_features" / "parity"
SERVING_DB_PATH = ROOT_DIR / "market_data" / "warehouse" / "QuantModels.db"

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SNAP_RE = re.compile(r"^options_(\d{4}-\d{2}-\d{2})_(\d{4})\.(parquet|csv)$")


def _discover_file_snapshots() -> list[tuple[str, str, Path]]:
    rows: list[tuple[str, str, Path]] = []
    if not SNAPSHOT_ROOT.exists():
        return rows

    for day_dir in SNAPSHOT_ROOT.iterdir():
        if not day_dir.is_dir() or not _DATE_RE.match(day_dir.name):
            continue
        cands: list[tuple[str, Path]] = []
        for p in day_dir.iterdir():
            if not p.is_file():
                continue
            m = _SNAP_RE.match(p.name)
            if not m:
                continue
            hhmm = str(m.group(2)).zfill(4)
            cands.append((hhmm, p))
        if not cands:
            continue
        hhmm, snap = sorted(cands)[-1]
        rows.append((day_dir.name, hhmm, snap))

    return sorted(rows, key=lambda x: (x[0], x[1]), reverse=True)


def _discover_db_snapshot_keys() -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    if not SERVING_DB_PATH.exists():
        return out
    try:
        con = duckdb.connect(str(SERVING_DB_PATH), read_only=True)
        try:
            rows = con.execute(
                """
                SELECT CAST(session_date AS VARCHAR) AS d, strftime(asof_ts, '%H%M') AS hhmm
                FROM md_options_contract_snapshot
                GROUP BY 1, 2
                """
            ).fetchall()
            for d, hhmm in rows:
                out.add((str(d), str(hhmm).zfill(4)))
        finally:
            con.close()
    except Exception:
        return set()
    return out


def _discover_latest_common_snapshots(days: int) -> list[tuple[str, str, Path]]:
    file_rows = _discover_file_snapshots()
    db_keys = _discover_db_snapshot_keys()
    if not file_rows or not db_keys:
        return []

    by_date: dict[str, list[tuple[str, Path]]] = {}
    for d, hhmm, path in file_rows:
        by_date.setdefault(d, []).append((hhmm, path))

    out: list[tuple[str, str, Path]] = []
    for d in sorted(by_date.keys(), reverse=True):
        cands = sorted(by_date[d], key=lambda x: x[0], reverse=True)
        pick = None
        for hhmm, p in cands:
            if (d, str(hhmm).zfill(4)) in db_keys:
                pick = (d, str(hhmm).zfill(4), p)
                break
        if pick is not None:
            out.append(pick)
        if len(out) >= max(1, int(days)):
            break
    return out


def _resolve_features_path(asof_date: str, hhmm: str) -> Optional[Path]:
    day_dir = FEATURES_ROOT / asof_date
    exact = day_dir / f"features_{asof_date}_{str(hhmm).zfill(4)}.parquet"
    if exact.exists():
        return exact
    cands = sorted(day_dir.glob(f"features_{asof_date}_*.parquet")) if day_dir.exists() else []
    if not cands:
        return None
    return cands[-1]


def _run_step98(
    *,
    mode: str,
    asof_date: str,
    hhmm: str,
    snapshot_file: Optional[Path],
    intraday_provider: str,
) -> tuple[int, str]:
    snapshot_mode = "db"
    env = os.environ.copy()
    # Parity compares DB vs file snapshot plumbing; disable vendor side effects for deterministic reads.
    env["QM_SOURCE_ORDER"] = "cache,db"
    env["QM_ENABLE_YF_FALLBACK"] = "0"
    if str(mode).lower() == "file":
        # Step98 no longer exposes --snapshot-source=file; use auto plus a parity-only env flag.
        snapshot_mode = "auto"
        env["QM_STEP98_FORCE_FILE_SOURCE"] = "1"
    else:
        env.pop("QM_STEP98_FORCE_FILE_SOURCE", None)

    cmd = [
        sys.executable,
        str(STEP98_SCRIPT),
        "--asof-date",
        str(asof_date),
        "--asof-hhmm",
        str(hhmm).zfill(4),
        "--snapshot-source",
        str(snapshot_mode),
        "--intraday-provider",
        str(intraday_provider),
    ]
    if snapshot_file is not None:
        cmd += ["--options-snapshot", str(snapshot_file)]

    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
    return int(proc.returncode), str(proc.stdout or "")


def _to_ticker_map(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    if "ticker" not in out.columns:
        out["ticker"] = ""
    out["ticker"] = out["ticker"].astype(str).str.upper().str.strip()
    out = out[out["ticker"].ne("")]
    out = out.sort_values("ticker").drop_duplicates(subset=["ticker"], keep="last")
    return out.reset_index(drop=True)


def _compare_frames(df_file: pd.DataFrame, df_db: pd.DataFrame, tol: float) -> dict[str, Any]:
    a = _to_ticker_map(df_file)
    b = _to_ticker_map(df_db)
    a_t = set(a["ticker"].tolist())
    b_t = set(b["ticker"].tolist())
    only_file = sorted(a_t - b_t)
    only_db = sorted(b_t - a_t)

    merged = a.merge(b, on="ticker", how="inner", suffixes=("_file", "_db"))
    numeric_cols = [
        "spot",
        "net_gex",
        "gross_gex",
        "call_wall",
        "put_wall",
        "call_wall_strength",
        "put_wall_strength",
        "gamma_strength",
        "flow_imbalance",
        "oi_imbalance",
        "fresh_flow",
        "px_last",
    ]
    categorical_cols = [
        "gamma_regime",
        "gamma_bias",
        "market_regime",
        "gamma_core_valid",
    ]

    numeric_diffs: dict[str, Any] = {}
    for c in numeric_cols:
        c_file = f"{c}_file"
        c_db = f"{c}_db"
        if c_file not in merged.columns or c_db not in merged.columns:
            continue
        x = pd.to_numeric(merged[c_file], errors="coerce")
        y = pd.to_numeric(merged[c_db], errors="coerce")
        diff = (x - y).abs()
        both_nan = x.isna() & y.isna()
        mismatch = (~both_nan) & (diff > float(tol))
        numeric_diffs[c] = {
            "mismatch_count": int(mismatch.sum()),
            "max_abs_diff": float(np.nanmax(diff.to_numpy(dtype=float))) if len(diff) else 0.0,
        }

    categorical_diffs: dict[str, Any] = {}
    for c in categorical_cols:
        c_file = f"{c}_file"
        c_db = f"{c}_db"
        if c_file not in merged.columns or c_db not in merged.columns:
            continue
        x = merged[c_file].fillna("").astype(str)
        y = merged[c_db].fillna("").astype(str)
        mismatch = x.ne(y)
        categorical_diffs[c] = {"mismatch_count": int(mismatch.sum())}

    numeric_bad = sum(int(v.get("mismatch_count", 0)) for v in numeric_diffs.values())
    categorical_bad = sum(int(v.get("mismatch_count", 0)) for v in categorical_diffs.values())
    passed = not only_file and not only_db and numeric_bad == 0 and categorical_bad == 0

    return {
        "rows_file": int(len(a)),
        "rows_db": int(len(b)),
        "common_tickers": int(len(merged)),
        "only_file_count": int(len(only_file)),
        "only_db_count": int(len(only_db)),
        "only_file_examples": only_file[:10],
        "only_db_examples": only_db[:10],
        "numeric_diffs": numeric_diffs,
        "categorical_diffs": categorical_diffs,
        "passed": bool(passed),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Step98 parity check: DB snapshot read vs file snapshot read")
    ap.add_argument("--days", type=int, default=10, help="Number of recent dates to compare (latest per date).")
    ap.add_argument("--session-date", default="", help="Optional specific date to compare (YYYY-MM-DD).")
    ap.add_argument("--intraday-provider", default="alphavantage")
    ap.add_argument("--tol", type=float, default=1e-9, help="Absolute tolerance for numeric columns.")
    args = ap.parse_args()

    if args.session_date:
        file_rows = _discover_file_snapshots()
        db_keys = _discover_db_snapshot_keys()
        runs = []
        for d, hhmm, path in file_rows:
            if d == args.session_date and (d, hhmm) in db_keys:
                runs.append((d, hhmm, path))
    else:
        runs = _discover_latest_common_snapshots(days=int(args.days))

    if not runs:
        print(
            "[parity] no common file+DB snapshots found under market_data/processed/options/alphavantage",
            file=sys.stderr,
        )
        return 2

    run_id = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = PARITY_ROOT / f"step98_db_file_parity_{run_id}"
    out_dir.mkdir(parents=True, exist_ok=True)

    summary_rows: list[dict[str, Any]] = []
    for asof_date, hhmm, snap_path in runs:
        day_key = f"{asof_date}_{hhmm}"
        print(f"[parity] run file mode {day_key}")
        rc_file, out_file = _run_step98(
            mode="file",
            asof_date=asof_date,
            hhmm=hhmm,
            snapshot_file=snap_path,
            intraday_provider=str(args.intraday_provider),
        )
        if rc_file != 0:
            summary_rows.append(
                {
                    "asof_date": asof_date,
                    "hhmm": hhmm,
                    "passed": False,
                    "error": f"file_mode_rc_{rc_file}",
                }
            )
            (out_dir / f"{day_key}_file.log").write_text(out_file, encoding="utf-8")
            continue

        feat_path = _resolve_features_path(asof_date, hhmm)
        if feat_path is None or not feat_path.exists():
            summary_rows.append(
                {
                    "asof_date": asof_date,
                    "hhmm": hhmm,
                    "passed": False,
                    "error": "file_features_missing",
                }
            )
            (out_dir / f"{day_key}_file.log").write_text(out_file, encoding="utf-8")
            continue
        feat_file_copy = out_dir / f"{day_key}_features_file.parquet"
        shutil.copy2(feat_path, feat_file_copy)
        (out_dir / f"{day_key}_file.log").write_text(out_file, encoding="utf-8")

        print(f"[parity] run db mode   {day_key}")
        rc_db, out_db = _run_step98(
            mode="db",
            asof_date=asof_date,
            hhmm=hhmm,
            snapshot_file=None,
            intraday_provider=str(args.intraday_provider),
        )
        if rc_db != 0:
            summary_rows.append(
                {
                    "asof_date": asof_date,
                    "hhmm": hhmm,
                    "passed": False,
                    "error": f"db_mode_rc_{rc_db}",
                }
            )
            (out_dir / f"{day_key}_db.log").write_text(out_db, encoding="utf-8")
            continue

        feat_path_db = _resolve_features_path(asof_date, hhmm)
        if feat_path_db is None or not feat_path_db.exists():
            summary_rows.append(
                {
                    "asof_date": asof_date,
                    "hhmm": hhmm,
                    "passed": False,
                    "error": "db_features_missing",
                }
            )
            (out_dir / f"{day_key}_db.log").write_text(out_db, encoding="utf-8")
            continue
        feat_db_copy = out_dir / f"{day_key}_features_db.parquet"
        shutil.copy2(feat_path_db, feat_db_copy)
        (out_dir / f"{day_key}_db.log").write_text(out_db, encoding="utf-8")

        df_file = pd.read_parquet(feat_file_copy)
        df_db = pd.read_parquet(feat_db_copy)
        cmp = _compare_frames(df_file, df_db, tol=float(args.tol))
        cmp_row = {
            "asof_date": asof_date,
            "hhmm": hhmm,
            "passed": bool(cmp["passed"]),
            "rows_file": int(cmp["rows_file"]),
            "rows_db": int(cmp["rows_db"]),
            "common_tickers": int(cmp["common_tickers"]),
            "only_file_count": int(cmp["only_file_count"]),
            "only_db_count": int(cmp["only_db_count"]),
            "numeric_mismatch_total": int(sum(int(v["mismatch_count"]) for v in cmp["numeric_diffs"].values())),
            "categorical_mismatch_total": int(sum(int(v["mismatch_count"]) for v in cmp["categorical_diffs"].values())),
            "error": "",
        }
        summary_rows.append(cmp_row)
        (out_dir / f"{day_key}_compare.json").write_text(json.dumps(cmp, indent=2), encoding="utf-8")

    summary_df = pd.DataFrame(summary_rows)
    summary_csv = out_dir / "summary.csv"
    summary_json = out_dir / "summary.json"
    summary_df.to_csv(summary_csv, index=False)
    summary_json.write_text(summary_df.to_json(orient="records", indent=2), encoding="utf-8")

    passed = bool((~summary_df.get("passed", pd.Series(dtype=bool)).fillna(False)).sum() == 0) if not summary_df.empty else False
    print(f"[parity] summary: {summary_csv}")
    print(f"[parity] pass={passed} rows={len(summary_df)}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
