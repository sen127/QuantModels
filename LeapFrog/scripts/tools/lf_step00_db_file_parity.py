#!/usr/bin/env python3
"""Parity harness for LeapFrog Step00: file mode vs db mode outputs."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path
from typing import Any, Tuple

import pandas as pd


ROOT_DIR = Path(__file__).resolve().parents[3]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

PARITY_ROOT = ROOT_DIR / "LeapFrog" / "data" / "processed" / "parity" / "lf_step00"


def _parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Step00 parity report: file vs db outputs")
    ap.add_argument("--file-path", required=True, help="Path to Step00 parquet produced in file mode")
    ap.add_argument("--db-path", required=True, help="Path to Step00 parquet produced in db mode")
    ap.add_argument("--days", type=int, default=3, help="Recent day window to compare")
    ap.add_argument(
        "--compare-key-mode",
        choices=["auto", "event_id", "source_ref", "composite"],
        default="auto",
        help="Parity key mode: auto chooses the lowest mismatch mode.",
    )
    ap.add_argument("--out-dir", default="", help="Optional output dir override")
    return ap.parse_args()


def _ensure_parquet(path: Path) -> pd.DataFrame:
    if not path.exists():
        raise FileNotFoundError(f"missing parquet: {path}")
    return pd.read_parquet(path)


def _parse_ts(value: Any) -> pd.Timestamp:
    try:
        ts = pd.to_datetime(value, errors="coerce", utc=True)
    except Exception:
        ts = pd.NaT
    if pd.isna(ts):
        return pd.NaT
    return ts.tz_convert(None)


def _row_ts(df: pd.DataFrame) -> pd.Series:
    out = pd.Series(pd.NaT, index=df.index, dtype="datetime64[ns]")
    for col in ["event_time_utc", "received_at_utc", "received_at", "ingested_at", "last_updated_utc"]:
        if col in df.columns:
            ts = df[col].map(_parse_ts)
            out = out.fillna(ts)
    return out


def _norm_headline(value: Any) -> str:
    txt = str(value or "")
    txt = re.sub(r"^\s*sa:\s*", "", txt, flags=re.IGNORECASE)
    txt = re.sub(r"\s+", " ", txt).strip().lower()
    return txt


def _norm_ticker_token(tok: Any) -> str:
    txt = str(tok or "").strip().upper()
    if not txt or txt in {"NONE", "NAN", "NULL"}:
        return ""
    txt = txt.replace("*", "")
    if "-" in txt:
        txt = txt.split("-", 1)[0]
    txt = txt.replace(" ", "")
    return txt


def _parse_listish(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return [str(v) for v in value if str(v).strip()]
    txt = str(value).strip()
    if not txt:
        return []
    if txt.startswith("[") and txt.endswith("]"):
        try:
            parsed = json.loads(txt.replace("'", '"'))
            if isinstance(parsed, list):
                return [str(v) for v in parsed if str(v).strip()]
        except Exception:
            pass
    return [x.strip() for x in re.split(r"[,\s]+", txt) if x.strip()]


def _ticker_set(row: pd.Series) -> list[str]:
    items: list[str] = []
    for col in ["ticker", "ticker_raw", "tickers"]:
        if col not in row.index:
            continue
        items.extend(_parse_listish(row.get(col)))
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        tok = _norm_ticker_token(item)
        if not tok or tok in seen:
            continue
        seen.add(tok)
        out.append(tok)
    return sorted(out)


def _prepare(df: pd.DataFrame, days: int) -> pd.DataFrame:
    out = pd.DataFrame() if df is None else df.copy()
    if out.empty:
        out["event_key_cmp"] = []
        return out

    out["_row_ts"] = _row_ts(out)
    valid_ts = out["_row_ts"].dropna()
    if not valid_ts.empty:
        anchor = valid_ts.max().normalize()
        cutoff = anchor - pd.Timedelta(days=max(0, int(days) - 1))
        out = out[out["_row_ts"].isna() | (out["_row_ts"] >= cutoff)].copy()

    out["_event_date"] = out["_row_ts"].dt.date.astype(str)
    out["_headline_norm"] = out.get("headline", "").map(_norm_headline)
    out["_ticker_set"] = out.apply(_ticker_set, axis=1)
    out["_ticker_key"] = out["_ticker_set"].map(lambda x: ",".join(x))
    out["event_key_cmp"] = out.apply(
        lambda r: f"{r.get('_event_date','')}|{r.get('_headline_norm','')}|{r.get('_ticker_key','')}",
        axis=1,
    )
    out = out.sort_values(["_row_ts", "event_key_cmp"], ascending=[False, True]).reset_index(drop=True)
    return out


def _unique_tickers(df: pd.DataFrame) -> set[str]:
    if df is None or df.empty:
        return set()
    out: set[str] = set()
    for _, row in df.iterrows():
        out.update(_ticker_set(row))
    return out


def _top_headlines(df: pd.DataFrame, n: int = 20) -> list[str]:
    if df is None or df.empty:
        return []
    s = df.get("headline", pd.Series(dtype="object")).map(_norm_headline)
    s = s[s.ne("")]
    if s.empty:
        return []
    vc = s.value_counts().head(n)
    return [str(x) for x in vc.index.tolist()]


def _best_col(df: pd.DataFrame, candidates: list[str]) -> str:
    for col in candidates:
        if col in df.columns:
            return col
    return ""


def _source_col(df: pd.DataFrame) -> str:
    return _best_col(df, ["source", "source_best"])


def _event_id_col(df: pd.DataFrame) -> str:
    return _best_col(df, ["event_id", "event_id_best"])


def _key_series(df: pd.DataFrame, col: str) -> pd.Series:
    if not col or col not in df.columns:
        return pd.Series(dtype="object")
    s = df[col].fillna("").astype(str).str.strip()
    return s[s.ne("")]


def _join_key_source_ref(df: pd.DataFrame) -> pd.Series:
    src_col = _source_col(df)
    if "source_ref" not in df.columns or not src_col:
        return pd.Series(dtype="object")
    src = df[src_col].fillna("").astype(str).str.strip()
    ref = df["source_ref"].fillna("").astype(str).str.strip()
    k = src + "|" + ref
    return k[(src.ne("")) & (ref.ne(""))]


def _choose_compare_keys(df_file: pd.DataFrame, df_db: pd.DataFrame, mode: str = "auto") -> Tuple[str, set[str], set[str]]:
    file_event_id_col = _event_id_col(df_file)
    db_event_id_col = _event_id_col(df_db)
    file_event_keys = set(_key_series(df_file, file_event_id_col).tolist())
    db_event_keys = set(_key_series(df_db, db_event_id_col).tolist())
    file_src_ref = set(_join_key_source_ref(df_file).tolist())
    db_src_ref = set(_join_key_source_ref(df_db).tolist())
    file_cmp = set(df_file.get("event_key_cmp", pd.Series(dtype="object")).dropna().astype(str).tolist())
    db_cmp = set(df_db.get("event_key_cmp", pd.Series(dtype="object")).dropna().astype(str).tolist())

    candidates: list[tuple[str, set[str], set[str]]] = []
    if file_event_keys and db_event_keys:
        candidates.append(("event_id", file_event_keys, db_event_keys))
    if file_src_ref and db_src_ref:
        candidates.append(("source_ref", file_src_ref, db_src_ref))
    if file_cmp and db_cmp:
        candidates.append(("composite", file_cmp, db_cmp))

    if not candidates:
        return ("composite", file_cmp, db_cmp)

    mode = str(mode or "auto").strip().lower()
    if mode in {"event_id", "source_ref", "composite"}:
        for m, fk, dk in candidates:
            if m == mode:
                return (m, fk, dk)
        # Requested mode unavailable; fall back to first available.
        return candidates[0]

    # auto: choose the mode with lowest total symmetric mismatch.
    def _score(entry: tuple[str, set[str], set[str]]) -> tuple[int, int]:
        _, fk, dk = entry
        mismatches = len(fk - dk) + len(dk - fk)
        # Prefer more stable key styles in ties.
        tie_rank = {"event_id": 0, "source_ref": 1, "composite": 2}[entry[0]]
        return (mismatches, tie_rank)

    candidates = sorted(candidates, key=_score)
    return candidates[0]


def main() -> int:
    args = _parse_args()
    file_path = Path(args.file_path).expanduser().resolve()
    db_path = Path(args.db_path).expanduser().resolve()
    days = max(1, int(args.days))

    df_file_raw = _ensure_parquet(file_path)
    df_db_raw = _ensure_parquet(db_path)
    df_file = _prepare(df_file_raw, days=days)
    df_db = _prepare(df_db_raw, days=days)

    file_tickers = _unique_tickers(df_file)
    db_tickers = _unique_tickers(df_db)
    top_file = _top_headlines(df_file, n=20)
    top_db = _top_headlines(df_db, n=20)

    compare_key_mode, file_keys, db_keys = _choose_compare_keys(
        df_file, df_db, mode=args.compare_key_mode
    )
    missing_in_db = sorted(file_keys - db_keys)
    missing_in_file = sorted(db_keys - file_keys)

    headline_overlap = sorted(set(top_file).intersection(set(top_db)))

    summary = {
        "file_path": str(file_path),
        "db_path": str(db_path),
        "days": days,
        "compare_key_mode": compare_key_mode,
        "rows_file": int(len(df_file)),
        "rows_db": int(len(df_db)),
        "unique_tickers_file": int(len(file_tickers)),
        "unique_tickers_db": int(len(db_tickers)),
        "headline_overlap_top20_count": int(len(headline_overlap)),
        "headline_overlap_top20": headline_overlap,
        "missing_keys_in_db_count": int(len(missing_in_db)),
        "missing_keys_in_file_count": int(len(missing_in_file)),
        "missing_keys_in_db_examples": missing_in_db[:20],
        "missing_keys_in_file_examples": missing_in_file[:20],
        "pass": bool(len(missing_in_db) == 0 and len(missing_in_file) == 0),
    }

    run_id = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = Path(args.out_dir).expanduser().resolve() if str(args.out_dir).strip() else (PARITY_ROOT / run_id)
    out_dir.mkdir(parents=True, exist_ok=True)

    summary_path = out_dir / "summary.json"
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    pd.DataFrame(
        {
            "missing_in_db": missing_in_db[:2000],
        }
    ).to_csv(out_dir / "missing_in_db.csv", index=False)
    pd.DataFrame(
        {
            "missing_in_file": missing_in_file[:2000],
        }
    ).to_csv(out_dir / "missing_in_file.csv", index=False)

    print(f"[lf_step00_parity] summary={summary_path}")
    print(
        "[lf_step00_parity] "
        f"pass={summary['pass']} rows_file={summary['rows_file']} rows_db={summary['rows_db']} "
        f"tickers_file={summary['unique_tickers_file']} tickers_db={summary['unique_tickers_db']} "
        f"headline_overlap_top20={summary['headline_overlap_top20_count']} "
        f"missing_in_db={summary['missing_keys_in_db_count']} missing_in_file={summary['missing_keys_in_file_count']}"
    )
    return 0 if summary["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
