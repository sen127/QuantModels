#!/usr/bin/env python3
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Iterable

import pandas as pd

ROOT_DIR = Path(__file__).resolve().parents[3]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from utilities.data_access.ohlcv_snapshot import build_ohlcv_snapshot


def _load_tickers_from_csv(path: Path) -> list[str]:
    df = pd.read_csv(path)
    for col in ("ticker", "issueSymbolIdentifier"):
        if col in df.columns:
            vals = (
                df[col]
                .astype(str)
                .str.upper()
                .str.strip()
            )
            return [x for x in vals.tolist() if x]
    raise ValueError(f"No ticker column found in {path}; expected ticker or issueSymbolIdentifier")


def _dedupe_tickers(paths: Iterable[Path]) -> list[str]:
    out: set[str] = set()
    for path in paths:
        out.update(_load_tickers_from_csv(path))
    return sorted(out)


def main() -> int:
    ap = argparse.ArgumentParser(description="Build a run-scoped immutable OHLCV snapshot for HoneyDew core.")
    ap.add_argument("--ticker-csv", action="append", required=True, help="CSV with ticker or issueSymbolIdentifier column. Can be passed multiple times.")
    ap.add_argument("--out-parquet", required=True, help="Output snapshot parquet path.")
    ap.add_argument("--start-date", required=True, help="Inclusive start date (YYYY-MM-DD).")
    ap.add_argument("--end-date", required=True, help="Inclusive end date (YYYY-MM-DD).")
    ap.add_argument("--provider-preference", default="alphavantage")
    ap.add_argument("--source-order", default="cache,db,vendor", help="Comma-separated source order override.")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    csv_paths = [Path(p).expanduser().resolve() for p in args.ticker_csv]
    tickers = _dedupe_tickers(csv_paths)
    if not tickers:
        raise SystemExit("No tickers found in supplied CSVs.")

    source_order = [x.strip() for x in str(args.source_order).split(",") if x.strip()]
    out_path = build_ohlcv_snapshot(
        tickers=tickers,
        start_date=args.start_date,
        end_date=args.end_date,
        out_path=args.out_parquet,
        provider_preference=args.provider_preference,
        source_order_override=source_order,
    )
    if args.verbose:
        print(
            f"[shared-ohlcv] wrote {out_path} "
            f"tickers={len(tickers)} start={args.start_date} end={args.end_date} "
            f"source_order={','.join(source_order)}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
