"""Event ID helpers (idempotent keys).
SEC:   sec:{cik}:{accession}:{primary_doc}
INDEX: index:{provider}:{index_name}:{ticker}:{effective_date}
ETF:   etf:{fund}:{ticker}:{asof_date}
"""

from __future__ import annotations

import hashlib


def _norm(value: str) -> str:
    return "".join(value.strip().lower().split())


def _sha1(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def sec_event_id(cik: str, accession: str, primary_doc: str) -> str:
    raw = f"sec:{_norm(cik)}:{_norm(accession)}:{_norm(primary_doc)}"
    return f"sec:{_sha1(raw)}"


def index_event_id(provider: str, index_name: str, ticker: str, effective_date: str) -> str:
    raw = f"index:{_norm(provider)}:{_norm(index_name)}:{_norm(ticker)}:{_norm(effective_date)}"
    return f"index:{_sha1(raw)}"


def etf_event_id(fund: str, ticker: str, asof_date: str) -> str:
    raw = f"etf:{_norm(fund)}:{_norm(ticker)}:{_norm(asof_date)}"
    return f"etf:{_sha1(raw)}"


def factset_event_id(source: str, ticker: str, timestamp: str, headline: str) -> str:
    raw = f"factset:{_norm(source)}:{_norm(ticker)}:{_norm(timestamp)}:{_norm(headline)}"
    return f"fs:{_sha1(raw)}"
