"""Alpha Vantage helper functions for time series data and options."""

from __future__ import annotations

import os
import hashlib
from typing import Dict, List, Optional, Union

import pandas as pd
import requests

try:
    from utilities.rate_limiter import limiter_from_env
except Exception:
    limiter_from_env = None


ALPHA_VANTAGE_URL = "https://www.alphavantage.co/query"

# Build a shared limiter instance lazily per process.
# Important: many scripts call load_env() after importing this module.
# Lazy init ensures RPM env vars loaded at runtime are honored.
_AV_LIMITER = None
_AV_LIMITER_INIT = False
_DEFAULT_AV_RPM = 55


def _get_av_limiter():
    global _AV_LIMITER, _AV_LIMITER_INIT
    if not _AV_LIMITER_INIT:
        _AV_LIMITER_INIT = True
        if limiter_from_env is not None:
            try:
                _AV_LIMITER = limiter_from_env("alphavantage", rpm=_DEFAULT_AV_RPM)
            except Exception:
                _AV_LIMITER = None
    return _AV_LIMITER


def _get_api_key() -> str:
    key = os.environ.get("ALPHA_VANTAGE_API_KEY", "").strip()
    if not key:
        key = os.environ.get("ALPHAVANTAGE_API_KEY", "").strip()
    if not key:
        raise RuntimeError("ALPHA_VANTAGE_API_KEY missing")
    return key


def _request(params: Dict[str, str]) -> Dict:
    lim = _get_av_limiter()
    if lim is not None:
        lim.acquire()
    r = requests.get(ALPHA_VANTAGE_URL, params=params, timeout=30)
    r.raise_for_status()
    data = r.json()
    if "Error Message" in data:
        # Standardize as bad symbol if error message indicates invalid symbol
        msg = data["Error Message"]
        if "invalid" in msg.lower() or "symbol" in msg.lower():
            raise RuntimeError(f"alphavantage_bad_symbol: {msg}")
        raise RuntimeError(f"alphavantage_error: {msg}")
    if "Note" in data:
        raise RuntimeError(f"alphavantage_throttle: {data['Note']}")
    if "Information" in data:
        info_val = str(data["Information"]).lower()
        if "premium" in info_val:
            raise RuntimeError(f"alphavantage_info: {data['Information']}")
        if "burst" in info_val or "rate limit" in info_val:
            raise RuntimeError(f"alphavantage_throttle: {data['Information']}")
    return data


def fetch_raw(
    function: str,
    params: Dict[str, str],
    api_key: Optional[str] = None,
    datatype: str = "json",
) -> Union[Dict, str]:
    key = api_key or _get_api_key()
    payload = {"function": function, "apikey": key}
    for k, v in params.items():
        if v is None:
            continue
        payload[k] = str(v)

    if datatype and str(datatype).lower() == "csv":
        lim = _get_av_limiter()
        if lim is not None:
            lim.acquire()
        r = requests.get(ALPHA_VANTAGE_URL, params=payload, timeout=30)
        r.raise_for_status()
        return r.text

    return _request(payload)


def _parse_time_series(data: Dict) -> pd.DataFrame:
    series_key = None
    for k in data.keys():
        if "Time Series" in k:
            series_key = k
            break
    if series_key is None:
        keys_found = list(data.keys())
        raise RuntimeError(f"alphavantage_missing_series: expected Time Series key, found keys={keys_found}")
    raw = data.get(series_key, {})
    if not isinstance(raw, dict) or not raw:
        raise RuntimeError("alphavantage_empty_series")
    df = pd.DataFrame.from_dict(raw, orient="index")
    # Normalize column names like "1. open" -> "open"
    rename = {}
    for c in df.columns:
        s = str(c)
        if "." in s:
            rename[c] = s.split(".", 1)[1].strip().lower().replace(" ", "_")
        else:
            rename[c] = s.strip().lower().replace(" ", "_")
    df = df.rename(columns=rename)
    df.index = pd.to_datetime(df.index, errors="coerce")
    df = df[~df.index.isna()].sort_index()
    return df


def fetch_daily(
    symbol: str,
    outputsize: str = "full",
    api_key: Optional[str] = None,
) -> pd.DataFrame:
    key = api_key or _get_api_key()
    params = {
        "function": "TIME_SERIES_DAILY_ADJUSTED",
        "symbol": symbol,
        "outputsize": outputsize,
        "apikey": key,
    }
    data = _request(params)
    df = _parse_time_series(data)
    # Expected columns: open, high, low, close, adjusted_close, volume, dividend_amount, split_coefficient
    return df


def fetch_intraday(
    symbol: str,
    interval: str = "15min",
    outputsize: str = "compact",
    api_key: Optional[str] = None,
) -> pd.DataFrame:
    key = api_key or _get_api_key()
    params = {
        "function": "TIME_SERIES_INTRADAY",
        "symbol": symbol,
        "interval": interval,
        "outputsize": outputsize,
        "apikey": key,
    }
    data = _request(params)
    df = _parse_time_series(data)
    # Expected columns: open, high, low, close, volume
    return df


def fetch_intraday_extended(
    symbol: str,
    interval: str = "15min",
    month: str = None,
    api_key: Optional[str] = None,
) -> pd.DataFrame:
    """Fetch historical intraday data from Alpha Vantage using the month parameter (YYYY-MM)."""
    key = api_key or _get_api_key()
    params = {
        "function": "TIME_SERIES_INTRADAY",
        "symbol": symbol,
        "interval": interval,
        "month": month,
        "outputsize": "full",
        "apikey": key,
    }
    data = _request(params)
    df = _parse_time_series(data)
    # Expected columns: open, high, low, close, volume
    return df

def fetch_news_sentiment(
    tickers: Optional[str] = None,
    topics: Optional[str] = None,
    time_from: Optional[str] = None,
    limit: int = 50,
    api_key: Optional[str] = None,
) -> List[Dict]:
    """Fetch news sentiment from Alpha Vantage."""
    key = api_key or _get_api_key()
    params = {
        "function": "NEWS_SENTIMENT",
        "limit": str(limit),
        "apikey": key
    }
    if tickers:
        params["tickers"] = tickers
    if topics:
        params["topics"] = topics
    if time_from:
        params["time_from"] = time_from
    
    data = _request(params)
    return data.get("feed", [])


def contract_id_to_symbol_id(contract_id: str) -> int:
    """Create a stable Int64-compatible id from an Alpha Vantage contractID string."""
    if contract_id is None:
        return 0
    s = str(contract_id).strip().encode("utf-8")
    if not s:
        return 0
    # 8-byte digest -> 64-bit unsigned int, then clamp into signed range if needed.
    digest = hashlib.blake2b(s, digest_size=8).digest()
    val = int.from_bytes(digest, "big", signed=False)
    if val > 2**63 - 1:
        val = val - 2**63
    return int(val)


def fetch_realtime_options_raw(
    symbol: str,
    require_greeks: bool = True,
    contract: Optional[str] = None,
    api_key: Optional[str] = None,
) -> Dict:
    key = api_key or _get_api_key()
    params: Dict[str, str] = {
        "function": "REALTIME_OPTIONS",
        "symbol": symbol,
        "apikey": key,
    }
    if require_greeks:
        params["require_greeks"] = "true"
    if contract:
        params["contract"] = contract
    return _request(params)


def fetch_realtime_options(
    symbol: str,
    require_greeks: bool = True,
    contract: Optional[str] = None,
    api_key: Optional[str] = None,
) -> List[Dict]:
    data = fetch_realtime_options_raw(
        symbol=symbol,
        require_greeks=require_greeks,
        contract=contract,
        api_key=api_key,
    )
    return extract_options_rows(data)


def fetch_historical_options_raw(
    symbol: str,
    date: Optional[str] = None,
    api_key: Optional[str] = None,
) -> Dict:
    key = api_key or _get_api_key()
    params: Dict[str, str] = {
        "function": "HISTORICAL_OPTIONS",
        "symbol": symbol,
        "apikey": key,
    }
    if date:
        params["date"] = date
    return _request(params)


def fetch_historical_options(
    symbol: str,
    date: Optional[str] = None,
    api_key: Optional[str] = None,
) -> List[Dict]:
    data = fetch_historical_options_raw(symbol=symbol, date=date, api_key=api_key)
    return extract_options_rows(data)


def extract_options_rows(data: Dict) -> List[Dict]:
    rows = data.get("data")
    if isinstance(rows, list):
        return rows
    # Fallback to common variants returned by different AV endpoints.
    for k in [
        "options",
        "option_chain",
        "realtime_options",
        "historical_options",
        "chains",
        "contracts",
        "option",
    ]:
        v = data.get(k)
        if isinstance(v, list):
            return v
    raise RuntimeError(f"alphavantage_options_missing_data: keys={list(data.keys())}")
