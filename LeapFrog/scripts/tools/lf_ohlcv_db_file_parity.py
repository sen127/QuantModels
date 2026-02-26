#!/usr/bin/env python3
"""Parity harness for LeapFrog OHLCV: file mode vs DB mode."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Any, Optional

import numpy as np
import pandas as pd
import duckdb


ROOT_DIR = Path(__file__).resolve().parents[3]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from LeapFrog.lib import ohlcv  # noqa: E402


PARITY_ROOT = ROOT_DIR / "LeapFrog" / "data" / "processed" / "parity" / "lf_ohlcv"
DEFAULT_TICKERS_FILE = ROOT_DIR / "market_data" / "processed" / "tickers" / "ticker_universe.txt"
BY_TICKER_ROOT = ROOT_DIR / "market_data" / "raw" / "ohlcv_daily" / "tiingo" / "by_ticker"


def _read_tickers_file(path: Path) -> list[str]:
    if not path.exists():
        raise FileNotFoundError(f"Tickers file not found: {path}")
    if path.suffix.lower() == ".parquet":
        df = pd.read_parquet(path)
        col = "ticker" if "ticker" in df.columns else ("tic" if "tic" in df.columns else None)
        if col is None:
            raise ValueError(f"Ticker parquet missing ticker/tic column: {path}")
        s = df[col].dropna().astype(str).str.strip().str.upper()
        s = s[s.ne("")]
        return sorted(s.unique().tolist())
    out: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        t = str(line).strip().upper()
        if not t or t.startswith("#"):
            continue
        out.append(t)
    return sorted(set(out))


def _has_file_history(ticker: str) -> bool:
    t = str(ticker).strip().upper()
    cands = [
        BY_TICKER_ROOT / f"{t}.parquet",
        BY_TICKER_ROOT / f"{t.replace('.', '-')}.parquet",
    ]
    return any(p.exists() for p in cands)


def _coerce_date(value: Optional[str]) -> Optional[pd.Timestamp]:
    if value is None:
        return None
    txt = str(value).strip()
    if not txt:
        return None
    ts = pd.to_datetime(txt, errors="coerce")
    if pd.isna(ts):
        return None
    return ts.normalize()


def _resolve_window(start_date: Optional[str], end_date: Optional[str], days: int) -> tuple[str, str]:
    start_ts = _coerce_date(start_date)
    end_ts = _coerce_date(end_date)
    if start_ts is not None and end_ts is not None:
        if end_ts < start_ts:
            raise ValueError(f"end_date before start_date: {start_date} > {end_date}")
        return start_ts.date().isoformat(), end_ts.date().isoformat()

    # Deterministic trailing trading-day window from warehouse calendar.
    end_ts = end_ts if end_ts is not None else pd.Timestamp(dt.date.today()).normalize()
    try:
        con = duckdb.connect(str(ohlcv.SERVING_DB_PATH), read_only=True)
        try:
            rows = con.execute(
                """
                SELECT session_date
                FROM dim_calendar
                WHERE is_trading_day = TRUE
                  AND session_date <= ?
                ORDER BY session_date DESC
                LIMIT ?
                """,
                [end_ts.date(), max(1, int(days))],
            ).fetchall()
        finally:
            con.close()
        d = pd.to_datetime(pd.Series([r[0] for r in rows]), errors="coerce").dropna().sort_values()
        if not d.empty:
            return d.min().date().isoformat(), d.max().date().isoformat()
    except Exception:
        pass

    # Fallback: business days.
    bdays = pd.bdate_range(end=end_ts, periods=max(1, int(days)))
    return bdays.min().date().isoformat(), bdays.max().date().isoformat()


def _load_file_history(ticker: str, start_date: str, end_date: str) -> pd.DataFrame:
    t = str(ticker).strip().upper()
    candidates = [
        BY_TICKER_ROOT / f"{t}.parquet",
        BY_TICKER_ROOT / f"{t.replace('.', '-')}.parquet",
    ]
    src = next((p for p in candidates if p.exists()), None)
    if src is None:
        raise FileNotFoundError(f"Missing OHLCV file: {candidates[0]}")

    raw = pd.read_parquet(src)
    if raw is None or raw.empty:
        return pd.DataFrame()
    d = raw.copy()
    if "date" not in d.columns:
        raise ValueError(f"File OHLCV missing date column: {src}")
    d["date"] = pd.to_datetime(d["date"], errors="coerce").dt.normalize()
    for c in ["open", "high", "low", "close", "volume"]:
        if c not in d.columns:
            raise ValueError(f"File OHLCV missing column {c}: {src}")
        d[c] = pd.to_numeric(d[c], errors="coerce")
    d = d.dropna(subset=["date", "open", "high", "low", "close", "volume"])
    lo = pd.to_datetime(start_date, errors="coerce")
    hi = pd.to_datetime(end_date, errors="coerce")
    if pd.notna(lo):
        d = d[d["date"] >= lo.normalize()]
    if pd.notna(hi):
        d = d[d["date"] <= hi.normalize()]
    # Recompute derived columns to align with DB-side derivation logic.
    d = d.sort_values("date").reset_index(drop=True)
    d["prev_close"] = d["close"].shift(1)
    d["dollar_volume"] = d["close"] * d["volume"]
    tr1 = (d["high"] - d["low"]).abs()
    tr2 = (d["high"] - d["prev_close"]).abs()
    tr3 = (d["low"] - d["prev_close"]).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    d["atr_14"] = tr.rolling(window=14, min_periods=14).mean()
    ret = np.log(d["close"] / d["prev_close"])
    d["vol_20d"] = ret.rolling(window=20, min_periods=20).std()
    d["adv_usd_20d"] = d["dollar_volume"].rolling(window=20, min_periods=20).mean()
    return d


def _prepare(df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    if df is None or df.empty:
        return pd.DataFrame(), 0
    out = df.copy()
    if "date" not in out.columns:
        return pd.DataFrame(), 0
    out["date"] = pd.to_datetime(out["date"], errors="coerce").dt.normalize()
    out = out.dropna(subset=["date"]).sort_values("date")
    dup_count = int(out["date"].duplicated(keep=False).sum())
    out = out.drop_duplicates(subset=["date"], keep="last").reset_index(drop=True)
    return out, dup_count


def _compare_numeric(a: pd.DataFrame, b: pd.DataFrame, tol: float, include_derived: bool) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if a.empty or b.empty:
        return out
    merged = a.merge(b, on="date", how="inner", suffixes=("_file", "_db"))
    if merged.empty:
        return out
    cols = [
        "open",
        "high",
        "low",
        "close",
        "volume",
    ]
    if include_derived:
        cols.extend(["prev_close", "atr_14", "vol_20d", "adv_usd_20d"])
    for c in cols:
        c_file = f"{c}_file"
        c_db = f"{c}_db"
        if c_file not in merged.columns or c_db not in merged.columns:
            continue
        x = pd.to_numeric(merged[c_file], errors="coerce")
        y = pd.to_numeric(merged[c_db], errors="coerce")
        diff = (x - y).abs()
        both_nan = x.isna() & y.isna()
        mismatch = (~both_nan) & (diff > float(tol))
        finite = diff[np.isfinite(diff)].to_numpy(dtype=float)
        out[c] = {
            "mismatch_count": int(mismatch.sum()),
            "max_abs_diff": float(finite.max()) if finite.size else 0.0,
        }
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="LeapFrog OHLCV parity: file mode vs db mode")
    ap.add_argument("--tickers-file", default=str(DEFAULT_TICKERS_FILE))
    ap.add_argument("--tickers", default="", help="Optional comma-separated ticker list")
    ap.add_argument("--limit", "--max-tickers", dest="limit", type=int, default=10, help="Max tickers to check")
    ap.add_argument("--start-date", default="", help="YYYY-MM-DD")
    ap.add_argument("--end-date", default="", help="YYYY-MM-DD")
    ap.add_argument("--days", type=int, default=10, help="Fallback lookback in trading days")
    ap.add_argument("--tol", type=float, default=1e-9)
    ap.add_argument("--out-dir", default="")
    ap.add_argument(
        "--include-derived",
        action="store_true",
        help="Also compare derived columns (prev_close, atr_14, vol_20d, adv_usd_20d).",
    )
    ap.add_argument(
        "--enforce-file-no-dupes",
        action="store_true",
        help="Fail parity when legacy file source has duplicate session dates.",
    )
    ap.add_argument(
        "--strict-date-set",
        action="store_true",
        help="Require exact file/date equality; default allows DB to be a strict superset.",
    )
    args = ap.parse_args()

    if str(args.tickers).strip():
        tickers = [x.strip().upper() for x in str(args.tickers).split(",") if x.strip()]
    else:
        tickers = _read_tickers_file(Path(args.tickers_file))
        tickers = [t for t in tickers if _has_file_history(t)]
    if not tickers:
        print("[lf_ohlcv_parity] no tickers selected", file=sys.stderr)
        return 2
    tickers = tickers[: max(1, int(args.limit))]

    start_date, end_date = _resolve_window(
        start_date=str(args.start_date).strip() or None,
        end_date=str(args.end_date).strip() or None,
        days=int(args.days),
    )

    run_id = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = Path(args.out_dir) if str(args.out_dir).strip() else (PARITY_ROOT / f"lf_ohlcv_db_file_parity_{run_id}")
    out_dir.mkdir(parents=True, exist_ok=True)

    rows: list[dict[str, Any]] = []
    for ticker in tickers:
        rec: dict[str, Any] = {
            "ticker": ticker,
            "start_date": start_date,
            "end_date": end_date,
            "passed": False,
            "error": "",
        }
        try:
            df_file = _load_file_history(
                ticker,
                start_date=start_date,
                end_date=end_date,
            )
            df_db = ohlcv.load_ticker_history(
                ticker,
                start_date=start_date,
                end_date=end_date,
                source_override="db",
                db_min_coverage_override=0.0,
            )
        except Exception as exc:
            rec["error"] = f"{type(exc).__name__}: {exc}"
            rows.append(rec)
            continue

        df_file = pd.DataFrame() if df_file is None else df_file.copy()
        df_db = pd.DataFrame() if df_db is None else df_db.copy()
        file_prep, file_dup = _prepare(df_file)
        db_prep, db_dup = _prepare(df_db)

        file_dates = set(pd.to_datetime(file_prep["date"], errors="coerce").dropna().dt.date.tolist()) if not file_prep.empty else set()
        db_dates = set(pd.to_datetime(db_prep["date"], errors="coerce").dropna().dt.date.tolist()) if not db_prep.empty else set()
        only_file = sorted(file_dates - db_dates)
        only_db = sorted(db_dates - file_dates)

        num = _compare_numeric(
            file_prep,
            db_prep,
            tol=float(args.tol),
            include_derived=bool(args.include_derived),
        )
        numeric_mismatch_total = int(sum(int(v.get("mismatch_count", 0)) for v in num.values()))

        rec.update(
            {
                "rows_file_raw": int(len(df_file)),
                "rows_db_raw": int(len(df_db)),
                "rows_file_dedup": int(len(file_prep)),
                "rows_db_dedup": int(len(db_prep)),
                "duplicate_dates_file": int(file_dup),
                "duplicate_dates_db": int(db_dup),
                "date_set_equal": bool(file_dates == db_dates),
                "only_file_dates": int(len(only_file)),
                "only_db_dates": int(len(only_db)),
                "numeric_mismatch_total": numeric_mismatch_total,
            }
        )
        date_ok = bool(rec["date_set_equal"])
        if not bool(args.strict_date_set):
            # Migration mode: DB may legitimately have fresher/superset dates.
            date_ok = bool(rec["only_file_dates"] == 0)

        rec["passed"] = bool(
            date_ok
            and rec["duplicate_dates_db"] == 0
            and numeric_mismatch_total == 0
            and ((not bool(args.enforce_file_no_dupes)) or (rec["duplicate_dates_file"] == 0))
        )

        detail = {
            "ticker": ticker,
            "start_date": start_date,
            "end_date": end_date,
            "file_dates": sorted(str(x) for x in file_dates),
            "db_dates": sorted(str(x) for x in db_dates),
            "only_file_date_examples": [str(x) for x in only_file[:20]],
            "only_db_date_examples": [str(x) for x in only_db[:20]],
            "numeric_diffs": num,
        }
        (out_dir / f"{ticker}_compare.json").write_text(json.dumps(detail, indent=2), encoding="utf-8")
        rows.append(rec)

    summary = pd.DataFrame(rows)
    summary_path = out_dir / "summary.csv"
    summary.to_csv(summary_path, index=False)
    (out_dir / "summary.json").write_text(summary.to_json(orient="records", indent=2), encoding="utf-8")

    passed = bool((summary["passed"].fillna(False) == True).all()) if not summary.empty else False
    print(f"[lf_ohlcv_parity] summary={summary_path}")
    print(f"[lf_ohlcv_parity] pass={passed} tickers={len(summary)} start={start_date} end={end_date}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
