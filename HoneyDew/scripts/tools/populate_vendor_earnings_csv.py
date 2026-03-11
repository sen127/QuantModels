#!/usr/bin/env python3
from __future__ import annotations

import argparse
import io
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
import sys

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utilities.alpha_vantage import fetch_raw
from utilities.env_loader import load_env


def _pick_col(df: pd.DataFrame, preferred: list[str]) -> Optional[str]:
    for c in preferred:
        if c in df.columns:
            return c
    return None


def _normalize_ticker(s: pd.Series) -> pd.Series:
    return s.astype(str).str.upper().str.strip()


def _normalize_date(s: pd.Series) -> pd.Series:
    return pd.to_datetime(s, errors="coerce").dt.normalize()


def _build_earnings_calendar(horizon: str) -> pd.DataFrame:
    raw = fetch_raw("EARNINGS_CALENDAR", {"horizon": horizon}, datatype="csv")
    cal = pd.read_csv(io.StringIO(str(raw)))
    if cal.empty:
        return pd.DataFrame(columns=["ticker_norm", "report_date"])
    if "symbol" not in cal.columns or "reportDate" not in cal.columns:
        return pd.DataFrame(columns=["ticker_norm", "report_date"])
    out = pd.DataFrame(
        {
            "ticker_norm": _normalize_ticker(cal["symbol"]),
            "report_date": _normalize_date(cal["reportDate"]),
        }
    )
    out = out.dropna(subset=["ticker_norm", "report_date"]).drop_duplicates().sort_values(
        ["ticker_norm", "report_date"], ascending=[True, True]
    )
    return out


def _build_earnings_history_for_tickers(tickers: List[str]) -> pd.DataFrame:
    rows: List[Dict[str, object]] = []
    uniq = sorted({str(t).upper().strip() for t in tickers if str(t).strip()})
    for i, t in enumerate(uniq, start=1):
        try:
            payload = fetch_raw("EARNINGS", {"symbol": t})
        except Exception:
            continue
        if not isinstance(payload, dict):
            continue
        q = payload.get("quarterlyEarnings", [])
        if not isinstance(q, list) or not q:
            continue
        for r in q:
            if not isinstance(r, dict):
                continue
            rd = pd.to_datetime(r.get("reportedDate"), errors="coerce")
            if pd.isna(rd):
                continue
            rows.append({"ticker_norm": t, "report_date": pd.Timestamp(rd).normalize()})
        if i % 250 == 0:
            print(f"Fetched EARNINGS history: {i}/{len(uniq)} tickers")
    if not rows:
        return pd.DataFrame(columns=["ticker_norm", "report_date"])
    out = pd.DataFrame(rows).dropna(subset=["ticker_norm", "report_date"]).drop_duplicates()
    out = out.sort_values(["ticker_norm", "report_date"], ascending=[True, True])
    return out


def _next_earnings_by_row(
    df: pd.DataFrame, ticker_col: str, date_col: str, cal: pd.DataFrame
) -> Tuple[pd.Series, pd.Series]:
    left = pd.DataFrame(
        {
            "_row_id": df.index,
            "ticker_norm": _normalize_ticker(df[ticker_col]),
            "signal_date": _normalize_date(df[date_col]),
        }
    )
    left = left.dropna(subset=["ticker_norm", "signal_date"]).sort_values(
        ["signal_date", "ticker_norm"], ascending=[True, True]
    )
    if left.empty or cal.empty:
        return pd.Series(pd.NaT, index=df.index), pd.Series(pd.NA, index=df.index, dtype="Int64")

    # Keep only tickers present in input for speed.
    in_tickers = set(left["ticker_norm"].unique().tolist())
    right = cal[cal["ticker_norm"].isin(in_tickers)].copy()
    if right.empty:
        return pd.Series(pd.NaT, index=df.index), pd.Series(pd.NA, index=df.index, dtype="Int64")

    joined = pd.merge_asof(
        left,
        right.sort_values(["report_date", "ticker_norm"]),
        by="ticker_norm",
        left_on="signal_date",
        right_on="report_date",
        direction="forward",
        allow_exact_matches=True,
    )
    next_dt = pd.Series(pd.NaT, index=df.index)
    days = pd.Series(pd.NA, index=df.index, dtype="Int64")
    next_dt.loc[joined["_row_id"].values] = joined["report_date"].values
    d = (joined["report_date"] - joined["signal_date"]).dt.days
    days.loc[joined["_row_id"].values] = d.astype("Int64").values
    return next_dt, days


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="Populate next_earnings_date and days_to_earnings on a CSV using Alpha Vantage EARNINGS_CALENDAR."
    )
    ap.add_argument("--input", required=True, help="Input CSV path.")
    ap.add_argument(
        "--output",
        default=None,
        help="Output CSV path. If omitted, writes in-place to --input.",
    )
    ap.add_argument(
        "--horizon",
        default="12month",
        choices=["3month", "6month", "12month"],
        help="Alpha Vantage earnings calendar horizon.",
    )
    ap.add_argument(
        "--mode",
        default="hybrid",
        choices=["hybrid", "earnings-history", "calendar"],
        help="Vendor source mode: hybrid(history+calendar), historical quarterly reportedDate, or upcoming calendar only.",
    )
    ap.add_argument(
        "--overwrite-existing",
        action="store_true",
        help="Overwrite existing next_earnings_date/days_to_earnings values instead of only filling missing.",
    )
    return ap.parse_args()


def main() -> int:
    args = parse_args()
    load_env()

    inp = Path(args.input).expanduser().resolve()
    if not inp.exists():
        raise SystemExit(f"Input not found: {inp}")
    out = Path(args.output).expanduser().resolve() if args.output else inp

    df = pd.read_csv(inp, low_memory=False)
    if df.empty:
        if out != inp:
            df.to_csv(out, index=False)
        print("Input is empty; nothing to populate.")
        return 0

    ticker_col = _pick_col(df, ["step05__ticker", "ticker", "symbol"])
    date_col = _pick_col(df, ["step05__signal_date", "signal_date", "date"])
    if not ticker_col or not date_col:
        raise SystemExit(
            f"Required columns not found. ticker_col={ticker_col}, date_col={date_col}. "
            "Expected ticker in [step05__ticker, ticker, symbol] and date in [step05__signal_date, signal_date, date]."
        )

    ticker_values = _normalize_ticker(df[ticker_col]).tolist()
    if args.mode == "calendar":
        cal = _build_earnings_calendar(args.horizon)
        src_value = f"alphavantage:EARNINGS_CALENDAR:{args.horizon}"
    elif args.mode == "earnings-history":
        cal = _build_earnings_history_for_tickers(ticker_values)
        src_value = "alphavantage:EARNINGS:quarterly_reportedDate"
    else:
        h = _build_earnings_history_for_tickers(ticker_values)
        c = _build_earnings_calendar(args.horizon)
        cal = pd.concat([h, c], ignore_index=True)
        if not cal.empty:
            cal = cal.dropna(subset=["ticker_norm", "report_date"]).drop_duplicates()
            cal = cal.sort_values(["ticker_norm", "report_date"], ascending=[True, True])
        src_value = f"alphavantage:EARNINGS+CALENDAR:{args.horizon}"
    next_dt, days = _next_earnings_by_row(df, ticker_col=ticker_col, date_col=date_col, cal=cal)
    existing_next = "next_earnings_date" in df.columns
    existing_days = "days_to_earnings" in df.columns
    existing_src = "earnings_source" in df.columns

    if not existing_next:
        df["next_earnings_date"] = pd.NaT
    if not existing_days:
        df["days_to_earnings"] = pd.Series(pd.NA, index=df.index, dtype="Int64")
    if not existing_src:
        df["earnings_source"] = ""

    if args.overwrite_existing:
        df["next_earnings_date"] = next_dt
        df["days_to_earnings"] = days
        df["earnings_source"] = src_value
        df.loc[next_dt.isna(), "earnings_source"] = df.loc[next_dt.isna(), "earnings_source"].replace(src_value, "")
    else:
        cur_next = _normalize_date(df["next_earnings_date"])
        cur_days = pd.to_numeric(df["days_to_earnings"], errors="coerce").astype("Int64")

        fill_next_mask = cur_next.isna() & next_dt.notna()
        fill_days_mask = cur_days.isna() & days.notna()

        df.loc[fill_next_mask, "next_earnings_date"] = next_dt.loc[fill_next_mask]
        df.loc[fill_days_mask, "days_to_earnings"] = days.loc[fill_days_mask]

        fill_src_mask = df["next_earnings_date"].notna() & df["earnings_source"].astype(str).str.strip().eq("")
        df.loc[fill_src_mask, "earnings_source"] = src_value

    # Normalize date formatting for csv.
    dt_out = _normalize_date(df["next_earnings_date"])
    df["next_earnings_date"] = dt_out.dt.strftime("%Y-%m-%d")
    df.loc[dt_out.isna(), "next_earnings_date"] = ""

    # Ensure nullable integer looks clean in csv.
    df["days_to_earnings"] = pd.to_numeric(df["days_to_earnings"], errors="coerce").astype("Int64")

    tmp = out.with_suffix(out.suffix + ".tmp")
    df.to_csv(tmp, index=False)
    tmp.replace(out)

    non_null = int(df["next_earnings_date"].astype(str).str.strip().ne("").sum())
    total = int(len(df))
    print(f"Input: {inp}")
    print(f"Output: {out}")
    print(f"Ticker col: {ticker_col} | Date col: {date_col}")
    print(f"Rows with populated next_earnings_date: {non_null}/{total}")
    print(f"Calendar rows fetched: {len(cal)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
