"""Tiingo helper functions for time series data."""

from __future__ import annotations

import os
import time
from typing import Dict, List, Optional, Union

import pandas as pd
import requests
from requests.exceptions import RequestException

try:
    from utilities.rate_limiter import limiter_from_env
except Exception:
    limiter_from_env = None

TIINGO_IEX_URL = "https://api.tiingo.com/iex/{}/prices"
TIINGO_DAILY_URL = "https://api.tiingo.com/tiingo/daily/{}/prices"
TIINGO_FUND_DAILY_URL = "https://api.tiingo.com/tiingo/fundamentals/{}/daily"
TIINGO_FUND_STMT_URL = "https://api.tiingo.com/tiingo/fundamentals/{}/statements"

_TIINGO_LIMITER = None
_TIINGO_LIMITER_INIT = False


def _get_tiingo_limiter():
    global _TIINGO_LIMITER, _TIINGO_LIMITER_INIT
    if not _TIINGO_LIMITER_INIT:
        _TIINGO_LIMITER_INIT = True
        if limiter_from_env is not None:
            try:
                _TIINGO_LIMITER = limiter_from_env("tiingo")
            except Exception:
                _TIINGO_LIMITER = None
    return _TIINGO_LIMITER


def get_token() -> str:
    token = os.environ.get("TIINGO_TOKEN", "").strip()
    if not token:
        token = os.environ.get("TIINGO_API_KEY", "").strip()
    if not token:
        raise RuntimeError("TIINGO_TOKEN missing")
    return token


def _request(url: str, params: Dict[str, str], timeout: int = 30) -> Union[Dict, List]:
    lim = _get_tiingo_limiter()
    if lim is not None:
        lim.acquire()
    
    r = requests.get(url, params=params, timeout=timeout)
    
    if r.status_code in (401, 403):
        raise RuntimeError("tiingo_auth_error: check TIINGO_TOKEN")
    if r.status_code == 429:
        raise RuntimeError("tiingo_rate_limited_429")
    if r.status_code == 404:
        return []
    
    r.raise_for_status()
    return r.json()


def fetch_intraday(
    ticker: str,
    start_date: str,
    end_date: str,
    interval: str = "15min",
    token: Optional[str] = None,
    max_retries: int = 3,
    backoff_base_s: float = 1.0,
    backoff_max_s: float = 60.0,
) -> pd.DataFrame:
    if token is None:
        token = get_token()
        
    params = {
        "startDate": start_date,
        "endDate": end_date,
        "resampleFreq": interval,
        "token": token,
    }
    
    attempt = 0
    while True:
        try:
            data = _request(TIINGO_IEX_URL.format(ticker), params)
            if not data:
                return pd.DataFrame()
            df = pd.DataFrame(data)
            
            rename = {
                "date": "ts",
                "open": "open",
                "high": "high",
                "low": "low",
                "close": "close",
                "volume": "volume",
                "vwap": "vwap",
            }
            df = df.rename(columns=rename)
            if "ts" in df.columns:
                df["ts"] = pd.to_datetime(df["ts"], errors="coerce", utc=True).dt.tz_convert("UTC").dt.tz_localize(None)
            df["ticker"] = ticker
            return df
            
        except RuntimeError as e:
            if "rate_limited" in str(e):
                attempt += 1
                if attempt > max_retries:
                    raise
                time.sleep(min(backoff_max_s, backoff_base_s * (2 ** (attempt - 1))))
                continue
            raise
        except RequestException as e:
            attempt += 1
            if attempt > max_retries:
                raise RuntimeError(f"tiingo_request_error: {e}") from e
            time.sleep(min(backoff_max_s, backoff_base_s * (2 ** (attempt - 1))))
            continue


def fetch_fundamentals_daily(
    ticker: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    token: Optional[str] = None,
) -> List[Dict]:
    if token is None:
        token = get_token()
        
    params = {"token": token}
    if start_date:
        params["startDate"] = start_date
    if end_date:
        params["endDate"] = end_date
        
    data = _request(TIINGO_FUND_DAILY_URL.format(ticker), params)
    return data if isinstance(data, list) else []


def fetch_fundamentals_statements(
    ticker: str,
    token: Optional[str] = None,
) -> List[Dict]:
    if token is None:
        token = get_token()
        
    params = {"token": token}
    data = _request(TIINGO_FUND_STMT_URL.format(ticker), params)
    return data if isinstance(data, list) else []


def fetch_daily(
    ticker: str,
    start_date: str,
    end_date: str,
    token: Optional[str] = None,
    max_retries: int = 3,
    backoff_base_s: float = 1.0,
    backoff_max_s: float = 60.0,
) -> pd.DataFrame:
    if token is None:
        token = get_token()
        
    params = {
        "startDate": start_date,
        "endDate": end_date,
        "token": token,
    }
    
    attempt = 0
    while True:
        try:
            data = _request(TIINGO_DAILY_URL.format(ticker), params)
            if not data:
                return pd.DataFrame()
            df = pd.DataFrame(data)
            
            # Tiingo daily returns: date, close, high, low, open, volume, adjClose, adjHigh, adjLow, adjOpen, adjVolume, divCash, splitFactor
            rename = {
                "date": "date",
                "open": "open",
                "high": "high",
                "low": "low",
                "close": "close",
                "volume": "volume",
                "adjClose": "adj_close",
                "splitFactor": "split_factor",
                "divCash": "dividend_amount"
            }
            df = df.rename(columns=rename)
            if "date" in df.columns:
                df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.date
            df["ticker"] = ticker
            return df
            
        except RuntimeError as e:
            if "rate_limited" in str(e):
                attempt += 1
                if attempt > max_retries:
                    raise
                time.sleep(min(backoff_max_s, backoff_base_s * (2 ** (attempt - 1))))
                continue
            raise
        except RequestException as e:
            attempt += 1
            if attempt > max_retries:
                raise RuntimeError(f"tiingo_request_error: {e}") from e
            time.sleep(min(backoff_max_s, backoff_base_s * (2 ** (attempt - 1))))
            continue
