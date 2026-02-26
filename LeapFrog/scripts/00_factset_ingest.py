"""Step 00: FactSet Ingest (Excel + Email)
Scans Excel drops and (eventually) Outlook mailbox for FactSet alerts.
Outputs: LeapFrog/data/outputs/step00_latest.parquet
"""

import argparse
import os
from pathlib import Path
import pandas as pd
from datetime import datetime, timezone, timedelta
import re
import json
import numpy as np
from typing import Optional

from LeapFrog.lib import io_utils, logging_utils, event_id


def _resolve_events_source(raw_source: str) -> str:
    source = str(raw_source or "").strip().lower() or "file"
    if source != "file":
        raise ValueError(
            f"Unsupported --events-source {source!r}. LeapFrog now supports filesystem mode only (`file`)."
        )
    return source

def parse_factset_datetime(dt_str: str) -> Optional[datetime]:
    """Parses FactSet datetime format like '02:24 10 Feb \'26' or '02:24 10 Feb '26'"""
    try:
        # Example: 02:24 10 Feb '26
        # Remove the ' before year
        clean_str = dt_str.replace("'", "")
        # Now: 02:24 10 Feb 26
        # If it's like 10-Feb-26, we need a different format
        if '-' in clean_str:
            return datetime.strptime(clean_str, "%d-%b-%y").replace(tzinfo=timezone.utc)
        return datetime.strptime(clean_str, "%H:%M %d %b %y").replace(tzinfo=timezone.utc)
    except Exception:
        try:
             # Try just date if time missing
             return datetime.strptime(dt_str, "%d-%b-%y").replace(tzinfo=timezone.utc)
        except Exception:
             return None


def _parse_keywords(raw: str) -> list[str]:
    vals = [x.strip() for x in str(raw or "").split(",")]
    return [v for v in vals if v]


def scan_excel_files(
    dir_path: Path,
    lookback_cutoff: datetime,
    log,
    keywords: list[str] | None = None,
) -> pd.DataFrame:
    all_rows = []
    files = list(dir_path.glob("*.xlsx"))
    log(message=f"Scanning {len(files)} Excel files in {dir_path}")
    kw = [str(x).strip().lower() for x in (keywords or []) if str(x).strip()]
    
    for f in files:
        # Extract asof_date from filename if possible (e.g., 10-Feb-26)
        asof_date = None
        date_match = re.search(r'(\d{2}-\w{3}-\d{2})', f.name)
        if date_match:
            asof_date = date_match.group(1)

        try:
            df = pd.read_excel(f)
            for idx, row in df.iterrows():
                dt_str = str(row.get('Date/Time', ''))
                event_time = parse_factset_datetime(dt_str)
                if event_time is None:
                    continue
                
                if event_time < lookback_cutoff:
                    continue

                headline = str(row.get('Headline', ''))
                body_text = str(row.get('Body', ''))
                if kw:
                    blob = f"{headline} {body_text}".lower()
                    if not any(k in blob for k in kw):
                        continue
                identifiers = str(row.get('Identifier(s)', ''))
                
                eid = event_id.factset_event_id("EXCEL", identifiers, dt_str, headline)
                
                now_str = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                
                all_rows.append({
                    "event_id": eid,
                    "source": "FACTSET_EXCEL",
                    "source_ref": f"{f.name}:{idx}",
                    "received_at_utc": now_str,
                    "event_time_utc": event_time.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "ticker_raw": identifiers,
                    "ticker": None,
                    "cik": None,
                    "company_name": None,
                    "form_type": None,
                    "headline": headline,
                    "body_text": body_text,
                    "filing_text": None,
                    "asof_date": asof_date,
                    "keyword_hits": [],
                    "created_utc": now_str,
                    "last_updated_utc": now_str
                })
        except Exception as e:
            log(message=f"Error reading {f.name}: {e}")
            
    return pd.DataFrame(all_rows)


def _write_step00_source_marker(mode: str) -> None:
    marker_path = Path("LeapFrog/data/processed/step00_source.txt")
    marker_path.parent.mkdir(parents=True, exist_ok=True)
    marker_path.write_text(f"{mode}\n", encoding="utf-8")


def _parquet_compatible(df: pd.DataFrame) -> pd.DataFrame:
    nested_types = (list, dict, tuple, set, np.ndarray)
    out = df.copy()
    for col in out.columns:
        s = out[col]
        if not s.map(lambda v: isinstance(v, nested_types)).any():
            continue
        out[col] = s.map(
            lambda v: json.dumps(v.tolist(), ensure_ascii=True, default=str)
            if isinstance(v, np.ndarray)
            else json.dumps(v, ensure_ascii=True, default=str)
            if isinstance(v, nested_types)
            else v
        )
    return out

def main():
    default_output = "LeapFrog/data/outputs/step00_latest.parquet"
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["LIVE", "DEBUG", "BACKFILL"], default="LIVE")
    parser.add_argument("--lookback-days", type=int, help="Override lookback days")
    parser.add_argument(
        "--excel-dir",
        type=str,
        default=os.getenv("QM_LEAPFROG_EXCEL_DIR", "market_data/raw/news/manual"),
        help="Excel drop folder for filesystem ingest mode.",
    )
    parser.add_argument("--output", type=str, default=default_output)
    parser.add_argument(
        "--keywords",
        type=str,
        default=os.getenv("QM_LEAPFROG_EXCEL_KEYWORDS", "offering,pipe,placement,follow-on,follow on"),
        help="Comma-separated keyword filter for Excel rows (headline/body).",
    )
    parser.add_argument(
        "--events-source",
        choices=["file"],
        default=os.getenv("QM_LEAPFROG_EVENTS_SOURCE", "file"),
        help="Event acquisition source (filesystem only).",
    )
    args = parser.parse_args()

    log = logging_utils.get_logger("LeapFrog/data/logs/00_factset_ingest.log")
    
    lookback = args.lookback_days
    if lookback is None:
        lookback = {"LIVE": 3, "DEBUG": 3, "BACKFILL": 30}[args.mode]
        
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback)
    log(message=f"Starting ingest in mode {args.mode} with {lookback} days lookback (cutoff: {cutoff})")

    selected_source = _resolve_events_source(args.events_source)
    raw_df = pd.DataFrame()
    excel_keywords = _parse_keywords(args.keywords)

    def _load_from_file() -> pd.DataFrame:
        excel_dir = Path(str(args.excel_dir).strip()).expanduser()
        if not excel_dir.exists():
            log(message=f"Excel ingest folder missing: {excel_dir}")
            return pd.DataFrame()
        df = scan_excel_files(excel_dir, cutoff, log, keywords=excel_keywords)
        log(message=f"Loaded {len(df)} events from Excel drops in {excel_dir}")
        return df

    raw_df = _load_from_file()
    
    if raw_df.empty:
        _write_step00_source_marker(selected_source)
        log(message="No events found in specified window.")
        io_utils.write_step_artifacts(pd.DataFrame(), "step00")
        return

    # Keep Step00 deterministic per run window: do not re-accumulate prior output file rows.
    # We only keep rows discovered from current filesystem scan inside the configured lookback.
    raw_df = raw_df.drop_duplicates(subset=["event_id"], keep="last")
    
    raw_df = _parquet_compatible(raw_df)
    _write_step00_source_marker(selected_source)
    log(message=f"Writing {len(raw_df)} events to {args.output} and artifacts (source={selected_source}).")
    io_utils.write_step_artifacts(raw_df, "step00")
    if str(args.output).strip() != default_output:
        io_utils.write_parquet(raw_df, args.output)

if __name__ == "__main__":
    main()
