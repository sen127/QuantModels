"""Step 01: Event Normalize + Dedupe
Reads LeapFrog/data/outputs/step00_latest.parquet
Outputs: LeapFrog/data/outputs/step01_latest.parquet
"""

import argparse
import pandas as pd
from pathlib import Path
from datetime import datetime, timezone
import time

from LeapFrog.lib import io_utils, logging_utils, ticker_resolver

def normalize_ticker(identifiers: str) -> str:
    """Normalizes 'MKC-US,MKC,MKC.V' or 'TICKER-US' to 'TICKER'"""
    if not identifiers or identifiers == 'nan':
        return ""
    
    parts = [p.strip().upper() for p in identifiers.split(',')]
    
    for p in parts:
        if p.endswith("-US"):
            return p.replace("-US", "")
            
    first = parts[0]
    if "-" in first:
        return first.split("-")[0]
    return first


def _is_blank(series: pd.Series) -> pd.Series:
    s = series.astype(str).str.strip()
    return series.isna() | s.eq("") | s.str.lower().isin({"nan", "none", "null"})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=str, default="LeapFrog/data/outputs/step00_latest.parquet")
    parser.add_argument("--output", type=str, default="LeapFrog/data/outputs/step01_latest.parquet")
    args = parser.parse_args()

    log = logging_utils.get_logger("LeapFrog/data/logs/01_event_normalize.log")

    t0_all = time.perf_counter()
    input_path = Path(args.input)
    input_size = input_path.stat().st_size if input_path.exists() else 0
    print(f"[step01] input={args.input} bytes={input_size}")
    log(message=f"start input={args.input} bytes={input_size}")

    t_read = time.perf_counter()
    df = io_utils.read_parquet(args.input)
    dt_read = time.perf_counter() - t_read
    if df is None or df.empty:
        log(message="Input step00_latest is empty.")
        empty_df = pd.DataFrame()
        io_utils.write_parquet(empty_df, args.output)
        io_utils.write_step_artifacts(empty_df, "step01")
        print("[step01] input empty; exiting")
        return
    print(f"[step01] read rows={len(df)} cols={len(df.columns)} in {dt_read:.2f}s")
    log(message=f"read rows={len(df)} cols={len(df.columns)} secs={dt_read:.2f}")

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    for col in ("ticker", "ticker_raw", "cik"):
        if col not in df.columns:
            df[col] = ""

    t_norm = time.perf_counter()
    missing_ticker_mask = _is_blank(df["ticker"])
    if missing_ticker_mask.any():
        df.loc[missing_ticker_mask, "ticker"] = (
            df.loc[missing_ticker_mask, "ticker_raw"].fillna("").astype(str).map(normalize_ticker)
        )

    ticker_key = df["ticker"].fillna("").astype(str).str.strip().str.upper()
    missing_cik_mask = _is_blank(df["cik"]) & ticker_key.ne("")
    lookup_tickers = sorted(set(ticker_key[missing_cik_mask].tolist()))
    cik_map = ticker_resolver.resolve_cik_map_from_tickers(lookup_tickers) if lookup_tickers else {}
    if missing_cik_mask.any() and cik_map:
        resolved = ticker_key[missing_cik_mask].map(cik_map)
        df.loc[missing_cik_mask, "cik"] = resolved.where(
            resolved.notna(), df.loc[missing_cik_mask, "cik"]
        )
    df["last_updated_utc"] = now
    dt_norm = time.perf_counter() - t_norm

    t_dedupe = time.perf_counter()
    df = df.drop_duplicates(subset=["event_id"])
    dt_dedupe = time.perf_counter() - t_dedupe

    print(
        f"[step01] normalized in {dt_norm:.2f}s "
        f"(missing_ticker={int(missing_ticker_mask.sum())}, missing_cik={int(missing_cik_mask.sum())}, "
        f"lookup_tickers={len(lookup_tickers)}, resolved={len(cik_map)})"
    )
    print(f"[step01] deduped rows={len(df)} in {dt_dedupe:.2f}s")
    log(message=f"Normalized {len(df)} events.")

    t_write = time.perf_counter()
    io_utils.write_parquet(df, args.output)
    io_utils.write_step_artifacts(df, "step01")
    dt_write = time.perf_counter() - t_write
    print(f"[step01] wrote output={args.output} rows={len(df)} in {dt_write:.2f}s")
    log(message=f"wrote output={args.output} rows={len(df)} secs={dt_write:.2f}")
    
    # Update event_state
    state_path = "LeapFrog/data/processed/event_state.parquet"
    t_state = time.perf_counter()
    existing_state = io_utils.read_parquet(state_path)
    
    if existing_state is None or existing_state.empty:
        state_df = pd.DataFrame(
            {
                "event_id": df["event_id"].astype(str).tolist(),
                "status": "NORMALIZED",
                "last_updated_utc": now,
            }
        )
    else:
        existing_ids = set(existing_state["event_id"].astype(str).tolist())
        new_ids = [
            str(eid)
            for eid in df["event_id"].astype(str).tolist()
            if str(eid) not in existing_ids
        ]
        if new_ids:
            new_rows = pd.DataFrame(
                {
                    "event_id": new_ids,
                    "status": "NORMALIZED",
                    "last_updated_utc": now,
                }
            )
            state_df = pd.concat([existing_state, new_rows], ignore_index=True)
        else:
            state_df = existing_state
            
    io_utils.write_parquet(state_df, state_path)
    dt_state = time.perf_counter() - t_state
    dt_all = time.perf_counter() - t0_all
    print(f"[step01] event_state rows={len(state_df)} write in {dt_state:.2f}s")
    print(f"[step01] done total={dt_all:.2f}s")
    log(message=f"done total_secs={dt_all:.2f}")

if __name__ == "__main__":
    main()
