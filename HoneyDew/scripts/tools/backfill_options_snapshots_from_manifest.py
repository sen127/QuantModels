#!/usr/bin/env python3
"""Manifest-driven replay of options snapshots from filesystem into DuckDB."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any, Optional

import pandas as pd

ROOT_DIR = Path(__file__).resolve().parents[3]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
HONEYDEW_DIR = ROOT_DIR / "HoneyDew"
COVERAGE_ROOT = HONEYDEW_DIR / "data" / "processed" / "options_features" / "coverage"

from utilities.data_access.options_snapshot import persist_options_snapshot_frame

_extract_av_rows = None
normalize_av_quotes = None
_STEP97_DIR = ROOT_DIR / "HoneyDew" / "scripts"
if str(_STEP97_DIR) not in sys.path:
    sys.path.insert(0, str(_STEP97_DIR))
try:
    from step97_hd_download_options import _extract_av_rows as _extract_av_rows  # type: ignore
    from step97_hd_download_options import normalize_av_quotes as normalize_av_quotes  # type: ignore
except Exception:
    _extract_av_rows = None
    normalize_av_quotes = None


def _default_manifest() -> Optional[Path]:
    if not COVERAGE_ROOT.exists():
        return None
    runs = sorted([p for p in COVERAGE_ROOT.iterdir() if p.is_dir()], reverse=True)
    for run in runs:
        cand = run / "missing_in_db_manifest.csv"
        if cand.exists():
            return cand
    return None


def _parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Backfill Step97 snapshots into DB from missing_in_db_manifest.csv")
    ap.add_argument(
        "--manifest",
        default=str(_default_manifest() or ""),
        help="Path to missing_in_db_manifest.csv (default: latest coverage run).",
    )
    ap.add_argument("--start-date", default="", help="Optional start date filter (YYYY-MM-DD).")
    ap.add_argument("--end-date", default="", help="Optional end date filter (YYYY-MM-DD).")
    ap.add_argument("--hhmm", default="", help="Optional HHMM filter.")
    ap.add_argument("--limit-groups", type=int, default=0, help="Optional max snapshot groups to process.")
    ap.add_argument("--workers", type=int, default=1, help="Reserved for future use; current writer path is serial.")
    ap.add_argument(
        "--out-dir",
        default="",
        help="Optional output directory for audit files. Default: HoneyDew/data/processed/options_features/coverage_backfill/<run_id>",
    )
    ap.add_argument(
        "--execute",
        action="store_true",
        help="Apply DB writes. If omitted, script runs as dry-run and only emits audit plan.",
    )
    return ap.parse_args()


def _normalize_hhmm(value: str) -> str:
    txt = str(value or "").strip()
    if not txt:
        return ""
    if not txt.isdigit() or len(txt) > 4:
        raise ValueError(f"Invalid HHMM: {value}")
    return txt.zfill(4)


def _parse_date(value: str) -> Optional[dt.date]:
    txt = str(value or "").strip()
    if not txt:
        return None
    return dt.date.fromisoformat(txt)


def _build_out_dir(arg: str) -> Path:
    if str(arg or "").strip():
        out = Path(arg).expanduser().resolve()
    else:
        run_id = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        out = HONEYDEW_DIR / "data" / "processed" / "options_features" / "coverage_backfill" / run_id
    out.mkdir(parents=True, exist_ok=True)
    return out


def _load_manifest(path: Path) -> pd.DataFrame:
    if not path.exists():
        raise FileNotFoundError(f"manifest not found: {path}")
    df = pd.read_csv(path)
    req = {"asof_date", "hhmm", "ticker", "source_file"}
    missing = [c for c in req if c not in df.columns]
    if missing:
        raise ValueError(f"manifest missing columns: {missing}")
    df["asof_date"] = df["asof_date"].astype(str)
    df["hhmm"] = df["hhmm"].astype(str).str.zfill(4)
    df["ticker"] = df["ticker"].astype(str).str.upper().str.strip()
    df["source_file"] = df["source_file"].astype(str)
    df = df[df["ticker"].ne("")]
    return df.drop_duplicates(subset=["asof_date", "hhmm", "ticker", "source_file"], keep="first").reset_index(drop=True)


def _apply_filters(
    df: pd.DataFrame,
    *,
    start_date: Optional[dt.date],
    end_date: Optional[dt.date],
    hhmm: str,
) -> pd.DataFrame:
    out = df.copy()
    if start_date is not None:
        out = out[pd.to_datetime(out["asof_date"], errors="coerce").dt.date >= start_date]
    if end_date is not None:
        out = out[pd.to_datetime(out["asof_date"], errors="coerce").dt.date <= end_date]
    if hhmm:
        out = out[out["hhmm"].eq(hhmm)]
    return out.reset_index(drop=True)


def _load_snapshot_file(path: Path, asof_date: str, hhmm: str, ticker_hint: Optional[str] = None) -> pd.DataFrame:
    suffix = path.suffix.lower()
    if suffix == ".parquet":
        return pd.read_parquet(path)
    if suffix == ".csv":
        return pd.read_csv(path)
    if suffix == ".json":
        if _extract_av_rows is None or normalize_av_quotes is None:
            raise RuntimeError("step97 AV JSON normalization helpers unavailable")
        payload = json.loads(path.read_text(encoding="utf-8"))
        rows = _extract_av_rows(payload) if callable(_extract_av_rows) else []
        ts = f"{asof_date}T{hhmm[:2]}:{hhmm[2:]}:00"
        return normalize_av_quotes(rows, asof_date=asof_date, asof_ts=ts, ticker_override=ticker_hint)
    raise ValueError(f"Unsupported source file type: {path}")


def _normalize_for_persist(df: pd.DataFrame, *, asof_date: str, hhmm: str) -> pd.DataFrame:
    out = df.copy()
    if "ticker" not in out.columns:
        for c in ["symbol", "underlying", "underlying_symbol"]:
            if c in out.columns:
                out["ticker"] = out[c]
                break
    out["ticker"] = out.get("ticker", "").astype(str).str.upper().str.strip()

    # Force replay timestamp anchors from manifest key for deterministic HHMM coverage.
    out["asof_date"] = asof_date
    ts = f"{asof_date}T{hhmm[:2]}:{hhmm[2:]}:00"
    out["asof_ts"] = ts

    if "contractID" not in out.columns:
        if "contractId" in out.columns:
            out["contractID"] = out["contractId"]
        elif "contract_id" in out.columns:
            out["contractID"] = out["contract_id"]
        else:
            out["contractID"] = ""
    out["contractID"] = out["contractID"].astype(str).str.strip()

    if "cp" not in out.columns:
        if "type" in out.columns:
            out["cp"] = out["type"]
        elif "option_type" in out.columns:
            out["cp"] = out["option_type"]
        else:
            out["cp"] = ""
    out["cp"] = out["cp"].astype(str).str.upper().str.strip()
    out.loc[out["cp"].eq("CALL"), "cp"] = "C"
    out.loc[out["cp"].eq("PUT"), "cp"] = "P"
    out["cp"] = out["cp"].str[:1]

    if "open_interest" not in out.columns and "openInterest" in out.columns:
        out["open_interest"] = out["openInterest"]

    if "iv" not in out.columns and "implied_volatility" in out.columns:
        out["iv"] = out["implied_volatility"]

    if "multiplier" not in out.columns:
        out["multiplier"] = 100.0

    keep_cols = [
        "ticker",
        "asof_date",
        "asof_ts",
        "contractID",
        "expiry",
        "strike",
        "cp",
        "multiplier",
        "bid",
        "bid_size",
        "ask",
        "ask_size",
        "last",
        "mark",
        "volume",
        "open_interest",
        "iv",
        "delta",
        "gamma",
        "theta",
        "vega",
        "rho",
        "spot",
    ]
    for c in keep_cols:
        if c not in out.columns:
            out[c] = pd.NA
    out = out[keep_cols].copy()
    out = out[out["ticker"].ne("") & out["contractID"].ne("")]
    return out.reset_index(drop=True)


def main() -> int:
    args = _parse_args()
    if int(args.workers) > 1:
        print("[backfill] workers>1 requested, but writer path is currently serial to avoid DuckDB lock conflicts.")

    manifest_path = Path(str(args.manifest or "")).expanduser().resolve()
    if not str(manifest_path):
        raise ValueError("No manifest path provided and no default coverage manifest found.")

    start_date = _parse_date(args.start_date)
    end_date = _parse_date(args.end_date)
    hhmm_filter = _normalize_hhmm(args.hhmm)
    if start_date and end_date and start_date > end_date:
        raise ValueError("--start-date must be <= --end-date")

    df = _load_manifest(manifest_path)
    df = _apply_filters(df, start_date=start_date, end_date=end_date, hhmm=hhmm_filter)
    if df.empty:
        print("[backfill] no rows after filters.")
        return 0

    groups = (
        df.groupby(["asof_date", "hhmm", "source_file"], as_index=False)
        .agg(ticker_count=("ticker", "nunique"))
        .sort_values(["asof_date", "hhmm", "source_file"], ascending=[False, False, True])
        .reset_index(drop=True)
    )
    if int(args.limit_groups) > 0:
        groups = groups.head(int(args.limit_groups)).copy()

    ticker_lookup = (
        df.groupby(["asof_date", "hhmm", "source_file"])["ticker"]
        .apply(lambda s: sorted(set(s.astype(str).str.upper().str.strip().tolist())))
        .to_dict()
    )

    out_dir = _build_out_dir(args.out_dir)
    audit_rows: list[dict[str, Any]] = []
    execute = bool(args.execute)

    for _, rec in groups.iterrows():
        asof_date = str(rec["asof_date"])
        hhmm = str(rec["hhmm"]).zfill(4)
        source_file = str(rec["source_file"])
        key = (asof_date, hhmm, source_file)
        tickers_missing = ticker_lookup.get(key, [])
        source_path = Path(source_file)
        row: dict[str, Any] = {
            "asof_date": asof_date,
            "hhmm": hhmm,
            "source_file": source_file,
            "missing_tickers": int(len(tickers_missing)),
            "input_rows": 0,
            "filtered_rows": 0,
            "captured_tickers": 0,
            "raw_rows": 0,
            "contract_rows": 0,
            "gex_rows": 0,
            "status": "pending",
            "error": "",
        }

        try:
            if not source_path.exists():
                row["status"] = "file_missing"
                row["error"] = "source_file_not_found"
                audit_rows.append(row)
                continue

            ticker_hint = tickers_missing[0] if len(tickers_missing) == 1 else None
            src_df = _load_snapshot_file(source_path, asof_date=asof_date, hhmm=hhmm, ticker_hint=ticker_hint)
            row["input_rows"] = int(len(src_df))
            norm = _normalize_for_persist(src_df, asof_date=asof_date, hhmm=hhmm)
            if tickers_missing:
                norm = norm[norm["ticker"].isin(tickers_missing)].copy()
            row["filtered_rows"] = int(len(norm))

            if norm.empty:
                row["status"] = "empty_after_filter"
                audit_rows.append(row)
                continue

            if not execute:
                row["status"] = "planned"
                audit_rows.append(row)
                continue

            stats = persist_options_snapshot_frame(
                norm,
                provider_used="ALPHAVANTAGE",
                source_ref=source_file,
                run_id=f"backfill:{asof_date}:{hhmm}:manifest",
                expected_tickers=int(len(tickers_missing)) if tickers_missing else None,
                snapshot_hhmm=hhmm,
            )
            row["captured_tickers"] = int(stats.get("captured_tickers", 0))
            row["raw_rows"] = int(stats.get("raw_rows", 0))
            row["contract_rows"] = int(stats.get("contract_rows", 0))
            row["gex_rows"] = int(stats.get("gex_rows", 0))
            row["status"] = "written"
            audit_rows.append(row)
        except Exception as e:
            row["status"] = "failed"
            row["error"] = f"{type(e).__name__}: {e}"
            audit_rows.append(row)

    audit_df = pd.DataFrame(audit_rows)
    audit_csv = out_dir / "backfill_audit.csv"
    audit_df.to_csv(audit_csv, index=False)

    summary = {
        "manifest": str(manifest_path),
        "execute": execute,
        "groups_total": int(len(groups)),
        "groups_written": int((audit_df["status"] == "written").sum()) if not audit_df.empty else 0,
        "groups_planned": int((audit_df["status"] == "planned").sum()) if not audit_df.empty else 0,
        "groups_failed": int((audit_df["status"] == "failed").sum()) if not audit_df.empty else 0,
        "groups_file_missing": int((audit_df["status"] == "file_missing").sum()) if not audit_df.empty else 0,
        "groups_empty_after_filter": int((audit_df["status"] == "empty_after_filter").sum()) if not audit_df.empty else 0,
        "captured_tickers_total": int(audit_df["captured_tickers"].fillna(0).sum()) if not audit_df.empty else 0,
        "raw_rows_total": int(audit_df["raw_rows"].fillna(0).sum()) if not audit_df.empty else 0,
        "contract_rows_total": int(audit_df["contract_rows"].fillna(0).sum()) if not audit_df.empty else 0,
        "gex_rows_total": int(audit_df["gex_rows"].fillna(0).sum()) if not audit_df.empty else 0,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "audit_csv": str(audit_csv),
    }
    summary_json = out_dir / "backfill_summary.json"
    summary_json.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print(f"[backfill] output_dir: {out_dir}")
    print(f"[backfill] execute={execute} groups={summary['groups_total']}")
    print(f"[backfill] written={summary['groups_written']} planned={summary['groups_planned']} failed={summary['groups_failed']}")
    print(f"[backfill] captured_tickers_total={summary['captured_tickers_total']}")
    print(f"[backfill] audit_csv={audit_csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
