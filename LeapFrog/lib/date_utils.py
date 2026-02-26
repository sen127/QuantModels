"""Date/time utilities.
- Convert UTC timestamps to NYSE trading date
"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


def _next_weekday(d):
    while d.weekday() >= 5:
        d = d + timedelta(days=1)
    return d


def nyse_trade_date(ts_utc) -> str:
    if isinstance(ts_utc, str):
        ts = ts_utc.replace("Z", "+00:00")
        dt_utc = datetime.fromisoformat(ts)
    elif isinstance(ts_utc, datetime):
        dt_utc = ts_utc
    else:
        raise TypeError("ts_utc must be ISO string or datetime")

    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=ZoneInfo("UTC"))

    dt_ny = dt_utc.astimezone(ZoneInfo("America/New_York"))
    trade_date = dt_ny.date()
    # If filing after 16:00 ET, treat as next trading day (simple weekday rule)
    if dt_ny.hour >= 16:
        trade_date = _next_weekday(trade_date + timedelta(days=1))
    else:
        trade_date = _next_weekday(trade_date)
    return trade_date.isoformat()
