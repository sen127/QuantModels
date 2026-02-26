#!/usr/bin/env python3
import json
import pandas as pd
from pathlib import Path
import argparse

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--enriched", required=True, help="Path to enriched_universe.parquet")
    ap.add_argument("--status", required=True, help="Path to enrich_status.json")
    args = ap.parse_args()

    enriched_path = Path(args.enriched)
    status_path = Path(args.status)

    if not enriched_path.exists():
        raise SystemExit(f"ERROR: enriched file not found {enriched_path}")

    if not status_path.exists():
        raise SystemExit(f"ERROR: status JSON not found {status_path}")

    df = pd.read_parquet(enriched_path)
    with open(status_path, "r") as f:
        status = json.load(f)

    print("Loaded enriched rows:", len(df))
    print("Loaded status entries:", len(status))

    tickers_missing = df[df["marketCap"].isna()]["ticker"].unique().tolist()
    print("Tickers with missing marketCap:", len(tickers_missing))

    updated = 0

    for t in tickers_missing:
        entry = status.get(t)
        # If new or error entry or permanent error -> reset to todo
        if entry is None or entry.get("status") != "ok":
            status[t] = {"status": "todo", "reason": "reset_missing_marketCap"}
            updated += 1

    print("Updated status entries:", updated)

    with open(status_path, "w") as f:
        json.dump(status, f, indent=2)

    print("Saved:", status_path)

if __name__ == "__main__":
    main()
