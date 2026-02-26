"""SEC daily index ingest helpers.
- Download daily index
- Normalize fields
- Keyword gating utilities
"""

from __future__ import annotations

import random
import time
from typing import Iterable

import os
import requests
from urllib.parse import urlparse
from utilities.env_loader import load_env

load_env()

SEC_HEADERS = {
    # IMPORTANT: put your real email here
    "User-Agent": "BhimSenMishra (bhim@example.com)",
    "Accept-Encoding": "gzip, deflate, br",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Connection": "keep-alive",
}


def _get_with_retry(url: str, session: requests.Session, max_tries: int = 2) -> requests.Response:
    last = None
    for i in range(max_tries):
        # small jitter to avoid burst blocking
        time.sleep(0.35 + random.random() * 0.35)

        r = session.get(url, headers=SEC_HEADERS, timeout=10)
        last = r

        if r.status_code in (200,):
            return r

        # rate-limit or soft-block: back off
        if r.status_code in (403, 429):
            time.sleep(1.0 + (i * 1.5))

    # raise with last response
    last.raise_for_status()
    return last


def fetch_daily_index(date_yyyy_mm_dd: str) -> str:
    # date like "2026-02-06"
    y, m, d = date_yyyy_mm_dd.split("-")
    q = (int(m) - 1) // 3 + 1
    suffix = f"/Archives/edgar/daily-index/{y}/QTR{q}/master.{y}{m}{d}.idx"

    # small polite delay
    time.sleep(0.25)

    headers = SEC_HEADERS
    debug = os.getenv("SEC_DEBUG", "").strip() == "1"
    resp = None
    for base in ("https://www.sec.gov", "https://data.sec.gov"):
        url = f"{base}{suffix}"
        resp = requests.get(url, headers=headers, timeout=30)
        if debug:
            print(f"SEC_DEBUG url={url} status={resp.status_code} headers={headers}")
        if resp.status_code != 403:
            break
        time.sleep(1.5)
    resp.raise_for_status()
    return resp.text


def fetch_filing_text(archive_path: str) -> str:
    """
    archive_path example: '/Archives/edgar/data/0000320193/000032019324000123/a424b5.htm'
    """
    if archive_path.startswith("http://") or archive_path.startswith("https://"):
        archive_path = urlparse(archive_path).path
    if not archive_path.startswith("/Archives/"):
        raise ValueError(f"Expected /Archives/... got: {archive_path}")

    session = requests.Session()

    # primary: data.sec.gov
    url_primary = "https://data.sec.gov" + archive_path
    try:
        resp = _get_with_retry(url_primary, session=session, max_tries=3)
        return resp.text
    except Exception:
        pass

    # fallback: www.sec.gov
    url_fallback = "https://www.sec.gov" + archive_path
    resp = _get_with_retry(url_fallback, session=session, max_tries=3)
    return resp.text


def parse_master_idx(text: str) -> list[dict]:
    rows = []
    lines = text.splitlines()
    start = 0
    for i, line in enumerate(lines):
        if line.strip().startswith("-----"):
            start = i + 1
            break
    for line in lines[start:]:
        parts = line.split("|")
        if len(parts) < 5:
            continue
        cik, company, form_type, filed_at, filename = parts[:5]
        rows.append(
            {
                "cik": cik.strip(),
                "company_name": company.strip(),
                "form_type": form_type.strip(),
                "filed_at_utc": filed_at.strip(),
                "filename": filename.strip(),
            }
        )
    return rows


def keyword_gate(text: str, group_a: Iterable[str], group_b: Iterable[str]) -> tuple[bool, list[str]]:
    lower = (text or "").lower()
    hits = []
    hit_a = False
    hit_b = False
    for k in group_a:
        if k in lower:
            hit_a = True
            hits.append(k)
    for k in group_b:
        if k in lower:
            hit_b = True
            hits.append(k)
    return hit_a and hit_b, hits
