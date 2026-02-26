"""Fundamentals access (market cap)."""

from __future__ import annotations

from utilities.data_access.fundamentals import get_market_cap


def load_market_cap(ticker: str, asof_date: str):
    return get_market_cap(str(ticker or "").upper(), asof_date=asof_date)
