#!/usr/bin/env python3
"""Options snapshot coverage report: DB vs filesystem (report-only)."""

from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from pathlib import Path
from typing import Iterable, Optional

import duckdb
import pandas as pd


DB_PATH = Path("/Users/bhimmishra/code_with_bhim/QuantModels/market_data/warehouse/QuantModels.db")
RAW_ROOT = Path("/Users/bhimmishra/code_with_bhim/QuantModels/market_data/raw/options/alphavantage")
PROCESSED_ROOT = Path("/Users/bhimmishra/code_with_bhim/QuantModels/market_data/processed/options/alphavantage")

OPTIONS_SNAPSHOT_RE = re.compile(r"^options_(\d{4}-\d{2}-\d{2})_(\d{4})\.(parquet|csv)$", re.IGNORECASE)
RAW_CHAIN_RE = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})(?:/(?P<hhmm>\d{4}))?/(?:.*?/)?chain_(?P<ticker>[^/]+)\.json$",
    re.IGNORECASE,
)


def _parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Build options snapshot DB-vs-file coverage reports.")
    ap.add_argument("--days", type=int, default=10, help="Latest N dates to include when start/end are not provided.")
    ap.add_argument("--start-date", default="", help="Optional start date (YYYY-MM-DD).")
    ap.add_argument("--end-date", default="", help="Optional end date (YYYY-MM-DD).")
    ap.add_argument("--hhmm", default="", help="Optional HHMM filter (e.g. 1200).")
    ap.add_argument("--out-dir", default="", help="Optional output directory override.")
    return ap.parse_args()


def _parse_date(value: str) -> Optional[dt.date]:
    txt = str(value or "").strip()
    if not txt:
        return None
    return dt.date.fromisoformat(txt)


def _normalize_hhmm(value: str) -> str:
    txt = str(value or "").strip()
    if not txt:
        return ""
    if not txt.isdigit():
        raise ValueError(f"Invalid HHMM value: {value}")
    if len(txt) > 4:
        raise ValueError(f"Invalid HHMM value: {value}")
    return txt.zfill(4)


def _extract_tickers_from_frame(df: pd.DataFrame) -> list[str]:
    if df.empty:
        return []
    col = None
    for c in ["ticker", "symbol", "underlying", "underlying_symbol"]:
        if c in df.columns:
            col = c
            break
    if col is None:
        return []
    s = df[col].astype(str).str.upper().str.strip()
    s = s[s.ne("") & s.ne("NAN") & s.ne("NONE")]
    if s.empty:
        return []
    return sorted(s.drop_duplicates().tolist())


def _read_tickers_from_snapshot_file(path: Path) -> list[tuple[str, int]]:
    suffix = path.suffix.lower()
    try:
        if suffix == ".parquet":
            try:
                df = pd.read_parquet(path, columns=["ticker"])
            except Exception:
                df = pd.read_parquet(path)
        elif suffix == ".csv":
            try:
                df = pd.read_csv(path, usecols=["ticker"])
            except Exception:
                df = pd.read_csv(path)
        else:
            return []
    except Exception:
        return []

    if df.empty:
        return []
    col = None
    for c in ["ticker", "symbol", "underlying", "underlying_symbol"]:
        if c in df.columns:
            col = c
            break
    if col is None:
        return []
    
    df[col] = df[col].astype(str).str.upper().str.strip()
    df = df[df[col].ne("") & df[col].ne("NAN") & df[col].ne("NONE")]
    if df.empty:
        return []
    
    counts = df.groupby(col).size().to_dict()
    return sorted(counts.items())


def _discover_processed_snapshot_files(root: Path) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    if not root.exists():
        return rows
    for p in root.rglob("options_*"):
        if not p.is_file():
            continue
        m = OPTIONS_SNAPSHOT_RE.match(p.name)
        if not m:
            continue
        rows.append(
            {
                "asof_date": str(m.group(1)),
                "hhmm": str(m.group(2)).zfill(4),
                "source_file": str(p.resolve()),
                "source_kind": "processed",
                "source_priority": "0",
            }
        )
    return rows


def _discover_raw_chain_rows(root: Path) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    if not root.exists():
        return rows
    for p in root.rglob("chain_*.json"):
        if not p.is_file():
            continue
        try:
            rel = p.relative_to(root).as_posix()
        except Exception:
            continue
        m = RAW_CHAIN_RE.match(rel)
        if not m:
            continue
        ticker = str(m.group("ticker") or "").strip().upper()
        if not ticker:
            continue
        hhmm = str(m.group("hhmm") or "").strip()
        if not hhmm:
            # Legacy raw chains without HHMM folder are treated as end-of-session snapshots.
            hhmm = "1600"
        rows.append(
            {
                "asof_date": str(m.group("date")),
                "hhmm": str(hhmm).zfill(4),
                "ticker": ticker,
                "source_file": str(p.resolve()),
                "source_kind": "raw_chain",
                "source_priority": "1",
            }
        )
    return rows


def _discover_raw_snapshot_files(root: Path) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    if not root.exists():
        return rows
    for p in root.rglob("options_*"):
        if not p.is_file():
            continue
        m = OPTIONS_SNAPSHOT_RE.match(p.name)
        if not m:
            continue
        rows.append(
            {
                "asof_date": str(m.group(1)),
                "hhmm": str(m.group(2)).zfill(4),
                "source_file": str(p.resolve()),
                "source_kind": "raw_snapshot",
                "source_priority": "1",
            }
        )
    return rows


def _filter_dates(
    dates: Iterable[str],
    *,
    days: int,
    start_date: Optional[dt.date],
    end_date: Optional[dt.date],
) -> list[str]:
    parsed: list[dt.date] = []
    for d in dates:
        try:
            parsed.append(dt.date.fromisoformat(str(d)))
        except Exception:
            continue
    parsed = sorted(set(parsed))
    if start_date is not None:
        parsed = [d for d in parsed if d >= start_date]
    if end_date is not None:
        parsed = [d for d in parsed if d <= end_date]
    if start_date is None and end_date is None:
        parsed = parsed[-max(1, int(days)) :]
    return [d.isoformat() for d in parsed]


def _db_distinct_dates(con: duckdb.DuckDBPyConnection) -> list[str]:
    try:
        rows = con.execute(
            """
            SELECT DISTINCT CAST(session_date AS VARCHAR) AS asof_date
            FROM md_options_contract_snapshot
            """
        ).fetchall()
    except Exception:
        return []
    return sorted({str(r[0]) for r in rows if r and r[0]})


def _load_db_ticker_rows(
    con: duckdb.DuckDBPyConnection,
    *,
    selected_dates: list[str],
    hhmm_filter: str,
) -> pd.DataFrame:
    if not selected_dates:
        return pd.DataFrame(columns=["asof_date", "hhmm", "ticker", "n_contracts"])
    min_d = min(selected_dates)
    max_d = max(selected_dates)
    q = """
        SELECT
            CAST(s.session_date AS VARCHAR) AS asof_date,
            strftime(s.asof_ts, '%H%M') AS hhmm,
            UPPER(i.ticker) AS ticker,
            COUNT(*) AS n_contracts
        FROM md_options_contract_snapshot s
        JOIN dim_instrument i
          ON i.instrument_id = s.instrument_id
        WHERE s.session_date BETWEEN ? AND ?
          AND CAST(s.asof_ts AS DATE) = s.session_date
    """
    params: list[object] = [min_d, max_d]
    if hhmm_filter:
        q += " AND strftime(s.asof_ts, '%H%M') = ?"
        params.append(hhmm_filter)
    q += " GROUP BY 1, 2, 3"
    df = con.execute(q, params).df()
    if df.empty:
        return pd.DataFrame(columns=["asof_date", "hhmm", "ticker", "n_contracts"])
    df["asof_date"] = df["asof_date"].astype(str)
    df["hhmm"] = df["hhmm"].astype(str).str.zfill(4)
    df["ticker"] = df["ticker"].astype(str).str.upper().str.strip()
    df = df[df["asof_date"].isin(selected_dates)]
    df = df[df["ticker"].ne("")]
    return df


def _coverage_from_tickers(df: pd.DataFrame, ticker_count_col: str, contract_count_col: str) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame(columns=["asof_date", "hhmm", ticker_count_col, contract_count_col])
    out = (
        df.groupby(["asof_date", "hhmm"], as_index=False)
        .agg(
            n_tickers=("ticker", "nunique"),
            n_contracts=("n_contracts", "sum"),
        )
        .rename(columns={"n_tickers": ticker_count_col, "n_contracts": contract_count_col})
    )
    return out.sort_values(["asof_date", "hhmm"], ascending=[False, False]).reset_index(drop=True)


def _build_output_dir(out_dir_arg: str) -> Path:
    if str(out_dir_arg or "").strip():
        out = Path(out_dir_arg).expanduser().resolve()
    else:
        run_id = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        out = (
            Path("/Users/bhimmishra/code_with_bhim/QuantModels/HoneyDew/data/processed/options_features/coverage")
            / run_id
        )
    out.mkdir(parents=True, exist_ok=True)
    return out


def _print_summary(diff_summary: pd.DataFrame, missing_manifest: pd.DataFrame) -> None:
    print("\n[coverage] worst 5 timestamps by db_coverage_ratio")
    if diff_summary.empty:
        print("  (no rows)")
    else:
        cand = diff_summary[diff_summary["n_file"] > 0].copy()
        if cand.empty:
            print("  (no file-backed rows)")
        else:
            cand = cand.sort_values(
                ["db_coverage_ratio", "missing_in_db_count", "asof_date", "hhmm"],
                ascending=[True, False, False, False],
            )
            show = cand.head(5)[
                ["asof_date", "hhmm", "n_file", "n_db", "db_coverage_ratio", "missing_in_db_count"]
            ]
            print(show.to_string(index=False))
    total_missing = int(len(missing_manifest))
    print(f"\n[coverage] total missing tickers (file present, DB missing): {total_missing}")


def main() -> int:
    args = _parse_args()
    hhmm_filter = _normalize_hhmm(args.hhmm)
    start_date = _parse_date(args.start_date) if str(args.start_date).strip() else None
    end_date = _parse_date(args.end_date) if str(args.end_date).strip() else None

    if start_date and end_date and start_date > end_date:
        raise ValueError("--start-date must be <= --end-date")

    if not DB_PATH.exists():
        raise FileNotFoundError(f"DB not found: {DB_PATH}")

    processed_meta = _discover_processed_snapshot_files(PROCESSED_ROOT)
    raw_snapshot_meta = _discover_raw_snapshot_files(RAW_ROOT)
    raw_chain_rows = _discover_raw_chain_rows(RAW_ROOT)

    file_dates = {r["asof_date"] for r in processed_meta}
    file_dates.update(r["asof_date"] for r in raw_snapshot_meta)
    file_dates.update(r["asof_date"] for r in raw_chain_rows)

    with duckdb.connect(str(DB_PATH), read_only=True) as con:
        db_dates = set(_db_distinct_dates(con))
        selected_dates = _filter_dates(
            file_dates.union(db_dates),
            days=int(args.days),
            start_date=start_date,
            end_date=end_date,
        )
        if not selected_dates:
            out_dir = _build_output_dir(args.out_dir)
            for name in [
                "db_coverage.csv",
                "file_coverage.csv",
                "diff_summary.csv",
                "missing_in_db_manifest.csv",
            ]:
                pd.DataFrame().to_csv(out_dir / name, index=False)
            print(f"[coverage] no dates selected; empty reports written to {out_dir}")
            return 0

        db_tickers = _load_db_ticker_rows(
            con,
            selected_dates=selected_dates,
            hhmm_filter=hhmm_filter,
        )

    # Build file ticker rows from snapshot files (processed + raw snapshot files).
    snapshot_meta = processed_meta + raw_snapshot_meta
    file_ticker_rows: list[dict[str, Any]] = []

    for rec in sorted(snapshot_meta, key=lambda r: (r["asof_date"], r["hhmm"], r["source_kind"], r["source_file"])):
        asof_date = rec["asof_date"]
        hhmm = rec["hhmm"]
        if asof_date not in selected_dates:
            continue
        if hhmm_filter and hhmm != hhmm_filter:
            continue
        path = Path(rec["source_file"])
        ticker_counts = _read_tickers_from_snapshot_file(path)
        for t, count in ticker_counts:
            file_ticker_rows.append(
                {
                    "asof_date": asof_date,
                    "hhmm": hhmm,
                    "ticker": t,
                    "n_contracts": count,
                    "source_file": rec["source_file"],
                    "source_priority": int(rec["source_priority"]),
                    "source_kind": rec["source_kind"],
                }
            )

    # Add raw chain rows (ticker encoded in file name).
    for rec in raw_chain_rows:
        asof_date = rec["asof_date"]
        hhmm = rec["hhmm"]
        if asof_date not in selected_dates:
            continue
        if hhmm_filter and hhmm != hhmm_filter:
            continue
        file_ticker_rows.append(
            {
                "asof_date": asof_date,
                "hhmm": hhmm,
                "ticker": rec["ticker"],
                "n_contracts": 1, # Raw chains are usually 1 row per ticker per file.
                "source_file": rec["source_file"],
                "source_priority": int(rec["source_priority"]),
                "source_kind": rec["source_kind"],
            }
        )

    if file_ticker_rows:
        file_tickers = pd.DataFrame(file_ticker_rows)
        file_tickers["ticker"] = file_tickers["ticker"].astype(str).str.upper().str.strip()
        file_tickers = file_tickers[file_tickers["ticker"].ne("")]
        file_tickers = file_tickers.sort_values(
            ["asof_date", "hhmm", "ticker", "source_priority", "source_file"],
            ascending=[False, False, True, True, True],
        )
        # Deterministic union: keep best source per (asof_date, hhmm, ticker).
        file_tickers = file_tickers.drop_duplicates(
            subset=["asof_date", "hhmm", "ticker"], keep="first"
        ).reset_index(drop=True)
    else:
        file_tickers = pd.DataFrame(
            columns=["asof_date", "hhmm", "ticker", "n_contracts", "source_file", "source_priority", "source_kind"]
        )

    db_coverage = _coverage_from_tickers(db_tickers, "n_tickers_db", "n_contracts_db")
    file_coverage = _coverage_from_tickers(file_tickers[["asof_date", "hhmm", "ticker", "n_contracts"]], "n_tickers_file", "n_contracts_file")

    db_keys = db_coverage[["asof_date", "hhmm"]].copy()
    file_keys = file_coverage[["asof_date", "hhmm"]].copy()
    all_keys = pd.concat([db_keys, file_keys], ignore_index=True).drop_duplicates()
    all_keys = all_keys.sort_values(["asof_date", "hhmm"], ascending=[False, False]).reset_index(drop=True)

    diff_summary = all_keys.merge(
        file_coverage.rename(columns={"n_tickers_file": "n_file", "n_contracts_file": "nc_file"}),
        on=["asof_date", "hhmm"],
        how="left",
    ).merge(
        db_coverage.rename(columns={"n_tickers_db": "n_db", "n_contracts_db": "nc_db"}),
        on=["asof_date", "hhmm"],
        how="left",
    )
    diff_summary["n_file"] = pd.to_numeric(diff_summary["n_file"], errors="coerce").fillna(0).astype(int)
    diff_summary["nc_file"] = pd.to_numeric(diff_summary["nc_file"], errors="coerce").fillna(0).astype(int)
    diff_summary["n_db"] = pd.to_numeric(diff_summary["n_db"], errors="coerce").fillna(0).astype(int)
    diff_summary["nc_db"] = pd.to_numeric(diff_summary["nc_db"], errors="coerce").fillna(0).astype(int)
    diff_summary["db_coverage_ratio"] = diff_summary.apply(
        lambda r: (float(r["n_db"]) / float(r["n_file"])) if int(r["n_file"]) > 0 else float("nan"),
        axis=1,
    )
    diff_summary["contract_coverage_ratio"] = diff_summary.apply(
        lambda r: (float(r["nc_db"]) / float(r["nc_file"])) if int(r["nc_file"]) > 0 else float("nan"),
        axis=1,
    )

    # Missing in DB manifest includes tickers missing OR tickers with contract count mismatch.
    missing_in_db_manifest = file_tickers.merge(
        db_tickers[["asof_date", "hhmm", "ticker", "n_contracts"]],
        on=["asof_date", "hhmm", "ticker"],
        how="left",
        suffixes=("", "_db"),
        indicator=True,
    )
    
    # Missing if ticker is not in DB.
    is_missing = missing_in_db_manifest["_merge"].eq("left_only")
    # Contract-count mismatch is meaningful for snapshot files, but NOT for raw chain JSON files
    # (raw chains are one file per ticker, not one row per contract).
    is_contract_comparable = missing_in_db_manifest["source_kind"].ne("raw_chain")
    is_partial = (
        missing_in_db_manifest["_merge"].eq("both")
        & is_contract_comparable
        & missing_in_db_manifest["n_contracts"].ne(missing_in_db_manifest["n_contracts_db"])
    )
    
    missing_in_db_manifest = missing_in_db_manifest[is_missing | is_partial].copy()
    missing_in_db_manifest = missing_in_db_manifest.drop(columns=["_merge", "source_priority", "source_kind"])
    missing_in_db_manifest = missing_in_db_manifest[
        ["asof_date", "hhmm", "ticker", "n_contracts", "n_contracts_db", "source_file"]
    ].sort_values(["asof_date", "hhmm", "ticker"], ascending=[False, False, True]).reset_index(drop=True)

    missing_counts = (
        missing_in_db_manifest.groupby(["asof_date", "hhmm"], as_index=False)["ticker"]
        .count()
        .rename(columns={"ticker": "missing_in_db_count"})
    )
    diff_summary = diff_summary.merge(missing_counts, on=["asof_date", "hhmm"], how="left")
    diff_summary["missing_in_db_count"] = (
        pd.to_numeric(diff_summary["missing_in_db_count"], errors="coerce").fillna(0).astype(int)
    )
    diff_summary = diff_summary[
        ["asof_date", "hhmm", "n_file", "n_db", "db_coverage_ratio", "nc_file", "nc_db", "contract_coverage_ratio", "missing_in_db_count"]
    ].sort_values(["asof_date", "hhmm"], ascending=[False, False]).reset_index(drop=True)

    out_dir = _build_output_dir(args.out_dir)
    db_coverage.to_csv(out_dir / "db_coverage.csv", index=False)
    file_coverage.to_csv(out_dir / "file_coverage.csv", index=False)
    diff_summary.to_csv(out_dir / "diff_summary.csv", index=False)
    missing_in_db_manifest.to_csv(out_dir / "missing_in_db_manifest.csv", index=False)

    print(f"[coverage] output_dir: {out_dir}")
    print(f"[coverage] db_coverage rows: {len(db_coverage)}")
    print(f"[coverage] file_coverage rows: {len(file_coverage)}")
    print(f"[coverage] diff_summary rows: {len(diff_summary)}")
    print(f"[coverage] missing_manifest rows: {len(missing_in_db_manifest)}")
    _print_summary(diff_summary, missing_in_db_manifest)
    return 0

    out_dir = _build_output_dir(args.out_dir)
    db_coverage.to_csv(out_dir / "db_coverage.csv", index=False)
    file_coverage.to_csv(out_dir / "file_coverage.csv", index=False)
    diff_summary.to_csv(out_dir / "diff_summary.csv", index=False)
    missing_in_db_manifest.to_csv(out_dir / "missing_in_db_manifest.csv", index=False)

    print(f"[coverage] output_dir: {out_dir}")
    print(f"[coverage] db_coverage rows: {len(db_coverage)}")
    print(f"[coverage] file_coverage rows: {len(file_coverage)}")
    print(f"[coverage] diff_summary rows: {len(diff_summary)}")
    print(f"[coverage] missing_manifest rows: {len(missing_in_db_manifest)}")
    _print_summary(diff_summary, missing_in_db_manifest)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as e:
        print(f"[coverage] ERROR: {e}", file=sys.stderr)
        raise
