from pathlib import Path
import argparse
import os
import datetime as dt
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import List, Dict, Any, Optional

import requests
import json
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
try:
    from utilities.env_loader import load_env
except Exception:
    load_env = None
if load_env is not None:
    load_env()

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

def write_parquet(path: str, rows: List[Dict[str, Any]]) -> None:
    """Write parquet matching FINRA manual download schema."""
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

    # Normalize rows to expected schema
    norm_rows: List[Dict[str, Any]] = []
    for r in rows:
        rr = dict(r)
        mpid = rr.get("MPID") or rr.get("marketParticipantIdentifier") or rr.get("mpid")
        norm_rows.append(
            {
                "tierDescription": rr.get("tierDescription"),
                "issueSymbolIdentifier": rr.get("issueSymbolIdentifier"),
                "issueName": rr.get("issueName"),
                "marketParticipantName": rr.get("marketParticipantName"),
                "MPID": mpid,
                "totalWeeklyShareQuantity": rr.get("totalWeeklyShareQuantity"),
                "totalWeeklyTradeCount": rr.get("totalWeeklyTradeCount"),
                "lastUpdateDate": rr.get("lastUpdateDate"),
            }
        )

    df = pd.DataFrame(norm_rows)
    if df.empty:
        # Still create an empty parquet with expected columns
        df = pd.DataFrame(columns=fields)
    else:
        for col in fields:
            if col not in df.columns:
                df[col] = pd.NA
        df = df[fields].copy()

        # Deterministic row order similar to the website export.
        df = df.sort_values(
            ["tierDescription", "issueSymbolIdentifier", "issueName", "marketParticipantName", "MPID"],
            kind="mergesort",
        )

    df.to_parquet(path, index=False, compression="zstd")

def _download_one_week(
    *,
    out_dir_path: Path,
    tier: str,
    week_start: str,
    pause: float,
    force: bool,
) -> tuple[bool, str]:
    out_path = out_dir_path / f"ATS_{tier}_{week_start}.parquet"

    # Skip if already downloaded (unless force)
    if (not force) and out_path.exists() and out_path.stat().st_size > 0:
        return True, f"SKIP exists: {out_path}"

    try:
        rows = fetch_week(tier=tier, week_start=week_start, pause=pause)
    except Exception as e:
        return False, f"ERROR {tier} {week_start}: {e}"

    if not rows:
        # This can happen because publication is delayed; some weeks may have no data yet.
        return True, f"NO DATA {tier} {week_start}"

    try:
        write_parquet(str(out_path), rows)
    except Exception as e:
        return False, f"ERROR write {tier} {week_start}: {e}"

    return True, f"WROTE {len(rows):6d} rows -> {out_path}"


def main(out_dir: str, weeks: int = 52, pause: float = 0.25, force: bool = False, workers: int = 4) -> None:
    out_dir_path = Path(out_dir).expanduser()
    # If user passed a relative path, resolve it relative to the repo root to avoid writing elsewhere.
    if not out_dir_path.is_absolute():
        # This file lives in HoneyDew/scripts; repo root is two parents up from HoneyDew
        repo_root = Path(__file__).resolve().parents[2]
        out_dir_path = (repo_root / out_dir_path).resolve()
    out_dir_path.mkdir(parents=True, exist_ok=True)

    mondays = list(reversed(last_n_mondays(weeks)))  # oldest -> newest
    tasks: list[tuple[str, str]] = []
    for week_date in mondays:
        week_start = week_date.isoformat()
        for tier in ("T1", "T2"):
            tasks.append((tier, week_start))

    errors = 0
    with ThreadPoolExecutor(max_workers=int(max(1, workers))) as ex:
        futs = [
            ex.submit(
                _download_one_week,
                out_dir_path=out_dir_path,
                tier=tier,
                week_start=week_start,
                pause=pause,
                force=force,
            )
            for tier, week_start in tasks
        ]
        for fut in as_completed(futs):
            ok, msg = fut.result()
            print(msg)
            if not ok:
                errors += 1

    if errors:
        print(f"WARN: FINRA ATS downloader failed for {errors} task(s). Continuing run.")

if __name__ == "__main__":
    default_workers = max(1, int(os.getenv("QM_WORKERS", "4")))
    p = argparse.ArgumentParser(description="Download FINRA ATS weekly summary Parquet files (T1/T2) for the last N weeks.")
    p.add_argument(
        "--out-dir",
        type=str,
        default=str(ROOT_DIR / "market_data" / "raw" / "ats" / "finra"),
        help="Output directory for ATS_*.parquet (default: market_data/raw/ats/finra)",
    )
    p.add_argument("--weeks", type=int, default=52, help="Number of weeks (Mondays) to download (default: 52)")
    p.add_argument("--pause", type=float, default=0.25, help="Pause between requests in seconds (default: 0.25)")
    p.add_argument("--workers", type=int, default=default_workers, help="Number of concurrent workers (default: QM_WORKERS or 4)")
    p.add_argument("--force", action="store_true", help="Re-download even if output file already exists")
    args = p.parse_args()

    main(out_dir=args.out_dir, weeks=args.weeks, pause=args.pause, force=args.force, workers=args.workers)
