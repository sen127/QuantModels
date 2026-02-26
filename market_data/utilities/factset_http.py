from __future__ import annotations
import random
import time
from typing import Any, Dict, Optional, Tuple
import requests
from requests.auth import HTTPBasicAuth
from utilities.env_loader import require_env
from market_data.utilities.factset_rate_limiter import get_rate_limiter

def auth() -> HTTPBasicAuth:
    return HTTPBasicAuth(require_env('FACTSET_USERNAME'), require_env('FACTSET_API_KEY'))

def request_with_retry(
    url: str, 
    params: Dict[str, Any], 
    timeout: int = 30, 
    retries: int = 3
) -> Tuple[Optional[Dict[str, Any]], Optional[str], Optional[int], Optional[str]]:
    
    backoff = 0.5
    for attempt in range(retries + 1):
        limiter = get_rate_limiter()
        if limiter:
            limiter.acquire()
        
        try:
            resp = requests.get(url, auth=auth(), params=params, timeout=timeout, headers={'Accept': 'application/json'})
            
            if resp.status_code == 200:
                return (resp.json(), None, 200, None)
            
            if resp.status_code == 400:
                snippet = resp.text[:200] if resp.text else ''
                return (None, 'http_error', 400, f'HTTP 400: {snippet}')
            
            if resp.status_code in (429, 500, 502, 503, 504):
                if attempt < retries:
                    time.sleep(backoff + random.random() * 0.25)
                    backoff *= 2
                    continue
            
            snippet = resp.text[:200] if resp.text else ''
            return (None, 'http_error', resp.status_code, f'HTTP {resp.status_code}: {snippet}')
            
        except requests.Timeout as exc:
            if attempt < retries:
                time.sleep(backoff + random.random() * 0.25)
                backoff *= 2
                continue
            return (None, 'timeout', None, f'{type(exc).__name__}: {str(exc)[:200]}')
            
        except Exception as exc:
            if attempt < retries:
                time.sleep(backoff + random.random() * 0.25)
                backoff *= 2
                continue
            return (None, 'unknown', None, f'{type(exc).__name__}: {str(exc)[:200]}')

    return (None, 'unknown', None, 'unknown')
