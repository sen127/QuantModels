from pathlib import Path
import argparse
import csv
import datetime as dt
import os
import time
from typing import List, Dict, Any, Optional

import requests
import json

API_URL = "https://api.finra.org/data/group/otcMarket/name/weeklySummary"

def monday_of_week(d: dt.date) -> dt.date:
    return d - dt.timedelta(days=d.weekday())

def last_n_mondays(n: int, end_date: Optional[dt.date] = None) -> List[dt.date]:
    end_date = end_date or dt.date.today()
    end_monday = monday_of_week(end_date)
    return [end_monday - dt.timedelta(days=7*i) for i in range(n)]

def fetch_week(tier: str, week_start: str, limit: int = 5000, pause: float = 0.2) -> List[Dict[str, Any]]:
    """
    Fetch all rows for a given tier + summaryStartDate (week_start) for ATS weekly summary.
    Uses pagination via 'offset'.
    """
    # FINRA expects yyyy-MM-dd
    if len(week_start) != 10:
        raise ValueError(f"week_start must be yyyy-MM-dd, got: {week_start}")

    rows: List[Dict[str, Any]] = []
    offset = 0

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        # FINRA may require OAuth2 Bearer token depending on environment/account.
        # If set, we send it; if not set, we try unauthenticated.
        **({"Authorization": f"Bearer {os.environ['FINRA_BEARER_TOKEN']}"} if os.environ.get("FINRA_BEARER_TOKEN") else {}),
        "User-Agent": "HoneyDew/1.0 (research; contact: local)",
    }

    while True:
        payload = {
            "compareFilters": [
                {"compareType": "EQUAL", "fieldName": "tierIdentifier", "fieldValue": tier},
                {"compareType": "EQUAL", "fieldName": "summaryTypeCode", "fieldValue": "ATS_W_SMBL_FIRM"},
                {"compareType": "EQUAL", "fieldName": "weekStartDate", "fieldValue": week_start},
            ],
            "limit": limit,
            "offset": offset,
        }

        r = requests.post(API_URL, headers=headers, json=payload, timeout=60)

        # FINRA sometimes returns HTTP 400 when offset == total record count:
        # "Offset of X is larger than the number of records for the query (X). Offset is zero based."
        # Treat that as an end-of-pagination condition.
        if r.status_code == 400:
            body_preview = r.text[:4000]
            try:
                j = r.json()
                msg = str(j.get("message", ""))
            except Exception:
                msg = ""

            if "Offset of" in msg and "larger than the number of records" in msg:
                break

            raise RuntimeError(
                f"HTTP {r.status_code} from FINRA for tier={tier} weekStartDate={week_start}. "
                f"Payload={payload}. Body (first 4000 chars)={body_preview}"
            )

        try:
            r.raise_for_status()
        except requests.HTTPError:
            body_preview = r.text[:4000]
            raise RuntimeError(
                f"HTTP {r.status_code} from FINRA for tier={tier} weekStartDate={week_start}. "
                f"Payload={payload}. Body (first 4000 chars)={body_preview}"
            )

        batch = r.json()
        if not batch:
            break

        rows.extend(batch)

        returned = len(batch)
        # KEY: if we got fewer than limit, that was the last page. Stop before offset hits total.
        if returned < limit:
            break

        offset += returned
        time.sleep(pause)

    return rows

def write_csv(path: str, rows: List[Dict[str, Any]]) -> None:
    """Write CSV matching FINRA manual download format.

    Manual format:
    tierDescription|issueSymbolIdentifier|issueName|marketParticipantName|MPID|totalWeeklyShareQuantity|totalWeeklyTradeCount|lastUpdateDate
    """
    os.makedirs(os.path.dirname(path), exist_ok=True)

    fields = [
        "tierDescription",
        "issueSymbolIdentifier",
        "issueName",
        "marketParticipantName",
        "MPID",
        "totalWeeklyShareQuantity",
        "totalWeeklyTradeCount",
        "lastUpdateDate",
    ]

    # Deterministic row order similar to the website export.
    def _k(r: Dict[str, Any]):
        mpid = r.get("MPID") or r.get("marketParticipantIdentifier") or r.get("mpid") or ""
        return (
            str(r.get("tierDescription", "")),
            str(r.get("issueSymbolIdentifier", "")),
            str(r.get("issueName", "")),
            str(r.get("marketParticipantName", "")),
            str(mpid),
        )

    rows_sorted = sorted(rows, key=_k)

    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(
            f,
            fieldnames=fields,
            delimiter="|",
            extrasaction="ignore",
            quoting=csv.QUOTE_MINIMAL,
        )
        w.writeheader()
        for r in rows_sorted:
            # Normalize / map FINRA fields to manual export schema
            rr = dict(r)
            # FINRA often uses marketParticipantIdentifier for the ATS venue code (manual export calls it MPID)
            if not rr.get("MPID"):
                rr["MPID"] = rr.get("marketParticipantIdentifier") or rr.get("mpid")
            w.writerow(rr)

def main(out_dir: str, weeks: int = 52, pause: float = 0.25, force: bool = False) -> None:
    out_dir_path = Path(out_dir).expanduser()
    # If user passed a relative path, resolve it relative to the repo root to avoid writing elsewhere.
    if not out_dir_path.is_absolute():
        # This file lives in HoneyDew/scripts; repo root is two parents up from HoneyDew
        repo_root = Path(__file__).resolve().parents[2]
        out_dir_path = (repo_root / out_dir_path).resolve()
    out_dir_path.mkdir(parents=True, exist_ok=True)

    mondays = list(reversed(last_n_mondays(weeks)))  # oldest -> newest
    for week_date in mondays:
        week_start = week_date.isoformat()

        for tier in ("T1", "T2"):
            out_path = out_dir_path / f"ATS_{tier}_{week_start}.csv"

            # Skip if already downloaded (unless force)
            if (not force) and out_path.exists() and out_path.stat().st_size > 0:
                print(f"SKIP exists: {out_path}")
                continue

            try:
                rows = fetch_week(tier=tier, week_start=week_start, pause=pause)
            except Exception as e:
                print(f"ERROR {tier} {week_start}: {e}")
                continue

            if not rows:
                # This can happen because publication is delayed; some weeks may have no data yet.
                print(f"NO DATA {tier} {week_start}")
                continue

            write_csv(str(out_path), rows)
            print(f"WROTE {len(rows):6d} rows -> {out_path}")

            time.sleep(pause)

if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Download FINRA ATS weekly summary CSVs (T1/T2) for the last N weeks.")
    p.add_argument("--out-dir", type=str, default="HoneyDew/data/ats_raw", help="Output directory for ATS_*.csv (default: HoneyDew/data/ats_raw)")
    p.add_argument("--weeks", type=int, default=52, help="Number of weeks (Mondays) to download (default: 52)")
    p.add_argument("--pause", type=float, default=0.25, help="Pause between requests in seconds (default: 0.25)")
    p.add_argument("--force", action="store_true", help="Re-download even if output file already exists")
    args = p.parse_args()

    main(out_dir=args.out_dir, weeks=args.weeks, pause=args.pause, force=args.force)