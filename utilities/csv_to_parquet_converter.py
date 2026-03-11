#!/usr/bin/env python3
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Iterable

import pandas as pd


def _iter_csvs(paths: Iterable[Path], recursive: bool) -> list[Path]:
    out: list[Path] = []
    for p in paths:
        if p.is_file() and p.suffix.lower() == ".csv":
            out.append(p)
        elif p.is_dir():
            it = p.rglob("*.csv") if recursive else p.glob("*.csv")
            out.extend([x for x in it if x.is_file()])
    return sorted(set(out))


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
        # Let pandas sniff the delimiter (python engine required).
        read_kwargs["sep"] = None
        read_kwargs["engine"] = "python"
    else:
        read_kwargs["sep"] = sep
        read_kwargs["low_memory"] = False

    if not infer_types:
        # Preserve values exactly as text (avoids type coercion issues).
        read_kwargs["dtype"] = str
        read_kwargs["keep_default_na"] = False
        read_kwargs["na_filter"] = False

    return pd.read_csv(path, **read_kwargs)


def _is_effectively_empty_csv(path: Path) -> bool:
    try:
        st = path.stat()
    except Exception:
        return False

    if st.st_size == 0:
        return True
    if st.st_size > 4096:
        return False

    try:
        txt = path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return False
    return txt.strip() == ""


def _hash_df(df: pd.DataFrame) -> pd.Series:
    # Stable row hashes; include index=False to avoid index differences.
    return pd.util.hash_pandas_object(df, index=False)


def _verify_roundtrip(csv_df: pd.DataFrame, pq_path: Path, verify_data: bool) -> tuple[bool, str]:
    try:
        pq_df = pd.read_parquet(pq_path)
    except Exception as exc:
        return False, f"parquet_read_error: {type(exc).__name__}: {exc}"

    if list(csv_df.columns) != list(pq_df.columns):
        return False, "column_mismatch"
    if len(csv_df) != len(pq_df):
        return False, "row_count_mismatch"

    if verify_data:
        try:
            csv_hash = _hash_df(csv_df)
            pq_hash = _hash_df(pq_df)
            if not csv_hash.equals(pq_hash):
                return False, "data_hash_mismatch"
        except Exception as exc:
            return False, f"hash_error: {type(exc).__name__}: {exc}"

    return True, "ok"


def _convert_one(
    csv_path: Path,
    output_path: Path | None,
    delete_csv: bool,
    compression: str,
    sep: str | None,
    infer_types: bool,
    verify_data: bool,
    overwrite: bool,
) -> tuple[bool, str]:
    pq_path = output_path if output_path is not None else csv_path.with_suffix(".parquet")
    if pq_path.exists() and not overwrite:
        return False, "exists"

    try:
        if _is_effectively_empty_csv(csv_path):
            df = pd.DataFrame()
        else:
            df = _read_csv_safe(csv_path, sep=sep, infer_types=infer_types)
        df.to_parquet(pq_path, index=False, compression=compression)
    except Exception as exc:
        return False, f"convert_error: {type(exc).__name__}: {exc}"

    ok, reason = _verify_roundtrip(df, pq_path, verify_data=verify_data)
    if not ok:
        try:
            pq_path.unlink(missing_ok=True)
        except Exception:
            pass
        return False, reason

    if delete_csv:
        try:
            csv_path.unlink(missing_ok=True)
        except Exception as exc:
            return True, f"ok (csv_delete_failed: {type(exc).__name__}: {exc})"
    return True, "ok"


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Universal CSV → Parquet converter with validation (columns + rows, optional data hash)."
    )
    ap.add_argument("inputs", nargs="+", help="CSV file(s) or directory(ies).")
    ap.add_argument("--recursive", action="store_true", help="Recurse into subfolders when input is a directory.")
    ap.add_argument("--out", type=str, default="", help="Output parquet path (single CSV input only).")
    ap.add_argument("--delete-csv", action="store_true", help="Delete CSV after successful conversion.")
    ap.add_argument("--compression", default="zstd", help="Parquet compression (default: zstd).")
    ap.add_argument("--sep", default=None, help="CSV delimiter. If omitted, sniff via python engine.")
    ap.add_argument(
        "--infer-types",
        action="store_true",
        help="Infer column types (default is string-preserving to avoid data loss).",
    )
    ap.add_argument(
        "--verify-data",
        action="store_true",
        help="Verify data by hashing rows (stronger but slower).",
    )
    ap.add_argument("--overwrite", action="store_true", help="Overwrite existing parquet output.")
    args = ap.parse_args()

    input_paths = [Path(p).expanduser().resolve() for p in args.inputs]
    csvs = _iter_csvs(input_paths, recursive=args.recursive)
    if not csvs:
        print("No CSV files found.", file=sys.stderr)
        return 1

    if args.out and len(csvs) != 1:
        print("--out is only valid when a single CSV input is provided.", file=sys.stderr)
        return 1

    out_path = Path(args.out).expanduser().resolve() if args.out else None

    converted = 0
    skipped = 0
    failed = 0
    for csv_path in csvs:
        op = out_path if out_path is not None else None
        ok, reason = _convert_one(
            csv_path=csv_path,
            output_path=op,
            delete_csv=args.delete_csv,
            compression=args.compression,
            sep=args.sep,
            infer_types=args.infer_types,
            verify_data=args.verify_data,
            overwrite=args.overwrite,
        )
        if ok:
            converted += 1
        else:
            if reason == "exists":
                skipped += 1
            else:
                failed += 1
                print(f"WARN: {csv_path}: {reason}", file=sys.stderr)

    print(f"Found: {len(csvs)} CSV files")
    print(f"Converted: {converted}")
    print(f"Skipped (exists): {skipped}")
    print(f"Failed: {failed}")
    return 0 if failed == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
