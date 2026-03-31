from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Optional

import requests

try:
    from utilities.alpha_vantage import fetch_raw as av_fetch_raw
except Exception:  # pragma: no cover - optional runtime dependency
    av_fetch_raw = None

try:
    from utilities.env_loader import load_env
except Exception:  # pragma: no cover - optional runtime dependency
    load_env = None


def _normalize_symbol(symbol: str) -> str:
    return str(symbol or "").strip().upper()


def _safe_json_dumps(payload: Dict[str, Any]) -> str:
    try:
        return json.dumps(payload, sort_keys=True, default=str)
    except Exception:
        return str(payload)


class AlphaVantageClient:
    BASE = "https://www.alphavantage.co/query"

    def __init__(
        self,
        api_key: Optional[str] = None,
        cache_root: Optional[Path] = None,
        cache_ttl_seconds: int = 4 * 3600,
    ) -> None:
        if load_env is not None:
            try:
                load_env()
            except Exception:
                pass

        self.api_key = (
            str(api_key or "").strip()
            or str(os.getenv("ALPHA_VANTAGE_API_KEY", "")).strip()
            or str(os.getenv("ALPHAVANTAGE_API_KEY", "")).strip()
        )
        self.cache_ttl_seconds = max(60, int(cache_ttl_seconds))
        self._mem_cache: Dict[str, Dict[str, Any]] = {}
        self.cache_root = Path(cache_root) if cache_root else None
        user_agent = str(os.getenv("QM_HTTP_USER_AGENT", "QuantModels/1.0")).strip() or "QuantModels/1.0"
        self._session = requests.Session()
        self._session.headers.update({"User-Agent": user_agent})
        if self.cache_root is not None:
            self.cache_root.mkdir(parents=True, exist_ok=True)

    def _cache_key(self, function: str, symbol: str, params: Optional[Dict[str, Any]]) -> str:
        payload = {
            "function": str(function or "").strip().upper(),
            "symbol": _normalize_symbol(symbol),
            "params": params or {},
        }
        return _safe_json_dumps(payload)

    def _cache_path(self, key: str) -> Optional[Path]:
        if self.cache_root is None:
            return None
        digest = hashlib.sha1(key.encode("utf-8")).hexdigest()
        return self.cache_root / f"{digest}.json"

    def _load_disk_cache(self, key: str) -> Optional[Dict[str, Any]]:
        path = self._cache_path(key)
        if path is None or not path.exists():
            return None
        try:
            age = time.time() - path.stat().st_mtime
            if age > self.cache_ttl_seconds:
                return None
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return raw
        except Exception:
            return None
        return None

    def _write_disk_cache(self, key: str, payload: Dict[str, Any]) -> None:
        path = self._cache_path(key)
        if path is None:
            return
        try:
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            tmp.replace(path)
        except Exception:
            return

    def _request_via_requests(self, function: str, symbol: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if not self.api_key:
            return {}
        query: Dict[str, Any] = {
            "function": str(function or "").strip().upper(),
            "apikey": self.api_key,
        }
        if symbol:
            query["symbol"] = _normalize_symbol(symbol)
        if params:
            query.update(params)

        try:
            r = self._session.get(self.BASE, params=query, timeout=30)
            r.raise_for_status()
            data = r.json()
            if not isinstance(data, dict):
                return {}
            if "Error Message" in data:
                return {}
            return data
        except Exception:
            return {}

    def _request(self, function: str, symbol: str = "", params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        key = self._cache_key(function, symbol, params)
        if key in self._mem_cache:
            return self._mem_cache[key]

        disk = self._load_disk_cache(key)
        if disk is not None:
            self._mem_cache[key] = disk
            return disk

        data: Dict[str, Any] = {}
        if av_fetch_raw is not None:
            try:
                av_params = dict(params or {})
                if symbol:
                    av_params.setdefault("symbol", _normalize_symbol(symbol))
                raw = av_fetch_raw(
                    function=str(function or "").strip().upper(),
                    params=av_params,
                    api_key=(self.api_key or None),
                )
                if isinstance(raw, dict):
                    data = raw
            except Exception:
                data = {}

        if not data:
            data = self._request_via_requests(function=function, symbol=symbol, params=params)

        if isinstance(data, dict) and data:
            self._mem_cache[key] = data
            self._write_disk_cache(key, data)
            return data
        return {}

    def overview(self, symbol: str) -> Dict[str, Any]:
        return self._request("OVERVIEW", symbol=symbol)

    def global_quote(self, symbol: str) -> Dict[str, Any]:
        return self._request("GLOBAL_QUOTE", symbol=symbol).get("Global Quote", {})

    def income_statement(self, symbol: str) -> Dict[str, Any]:
        return self._request("INCOME_STATEMENT", symbol=symbol)

    def balance_sheet(self, symbol: str) -> Dict[str, Any]:
        return self._request("BALANCE_SHEET", symbol=symbol)

    def cash_flow(self, symbol: str) -> Dict[str, Any]:
        return self._request("CASH_FLOW", symbol=symbol)

    def earnings(self, symbol: str) -> Dict[str, Any]:
        return self._request("EARNINGS", symbol=symbol)


class SECClient:
    TICKER_MAP_URL = "https://www.sec.gov/files/company_tickers.json"
    FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
    SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"

    def __init__(self) -> None:
        if load_env is not None:
            try:
                load_env()
            except Exception:
                pass

        user_agent = str(
            os.getenv(
                "SEC_USER_AGENT",
                os.getenv("QM_SEC_USER_AGENT", "QuantModels/1.0 (contact@example.com)"),
            )
        ).strip()
        self.headers = {"User-Agent": user_agent or "QuantModels/1.0 (contact@example.com)"}
        self._ticker_map: Dict[str, str] = {}
        self._facts_cache: Dict[str, Dict[str, Any]] = {}
        self._submissions_cache: Dict[str, Dict[str, Any]] = {}

    def _load_ticker_map(self) -> None:
        if self._ticker_map:
            return
        try:
            r = requests.get(self.TICKER_MAP_URL, headers=self.headers, timeout=20)
            r.raise_for_status()
            data = r.json()
            out: Dict[str, str] = {}
            if isinstance(data, dict):
                for row in data.values():
                    if not isinstance(row, dict):
                        continue
                    t = str(row.get("ticker", "")).upper().strip()
                    cik = str(row.get("cik_str", "")).strip()
                    if t and cik:
                        out[t] = cik.zfill(10)
            self._ticker_map = out
        except Exception:
            self._ticker_map = {}

    def get_cik(self, ticker: str) -> Optional[str]:
        t = _normalize_symbol(ticker)
        if not t:
            return None
        self._load_ticker_map()
        return self._ticker_map.get(t)

    def get_company_facts(self, cik: Optional[str]) -> Dict[str, Any]:
        c = str(cik or "").strip().zfill(10)
        if not c:
            return {}
        if c in self._facts_cache:
            return self._facts_cache[c]
        try:
            r = requests.get(self.FACTS_URL.format(cik=c), headers=self.headers, timeout=20)
            r.raise_for_status()
            data = r.json()
            if isinstance(data, dict):
                self._facts_cache[c] = data
                return data
        except Exception:
            return {}
        return {}

    def get_submissions(self, cik: Optional[str]) -> Dict[str, Any]:
        c = str(cik or "").strip().zfill(10)
        if not c:
            return {}
        if c in self._submissions_cache:
            return self._submissions_cache[c]
        try:
            r = requests.get(self.SUBMISSIONS_URL.format(cik=c), headers=self.headers, timeout=20)
            r.raise_for_status()
            data = r.json()
            if isinstance(data, dict):
                self._submissions_cache[c] = data
                return data
        except Exception:
            return {}
        return {}

    @staticmethod
    def extract_latest_fact(
        company_facts: Dict[str, Any],
        tags: list[str],
        taxonomy: str = "us-gaap",
        preferred_units: tuple[str, ...] = ("USD", "shares"),
    ) -> tuple[Optional[float], Optional[str], Optional[str]]:
        facts = company_facts.get("facts", {}) if isinstance(company_facts, dict) else {}
        if not isinstance(facts, dict):
            return None, None, None
        tax = facts.get(taxonomy, {})
        if not isinstance(tax, dict):
            return None, None, None

        def _to_float(v: Any) -> Optional[float]:
            try:
                if v is None or v == "":
                    return None
                return float(v)
            except Exception:
                return None

        best: tuple[Optional[float], Optional[Any], Optional[str], Optional[str]] = (None, None, None, None)

        try:
            import pandas as pd
        except Exception:  # pragma: no cover
            return None, None, None

        for tag in tags:
            entry = tax.get(tag, {})
            if not isinstance(entry, dict):
                continue
            units = entry.get("units", {})
            if not isinstance(units, dict):
                continue

            ordered_units = [u for u in preferred_units if u in units] + [u for u in units.keys() if u not in preferred_units]
            for unit in ordered_units:
                points = units.get(unit, [])
                if not isinstance(points, list):
                    continue
                for pt in points:
                    if not isinstance(pt, dict):
                        continue
                    v = _to_float(pt.get("val"))
                    if v is None:
                        continue
                    ts = pd.to_datetime(pt.get("end") or pt.get("filed"), errors="coerce")
                    if pd.isna(ts):
                        continue
                    if best[1] is None or ts > best[1]:
                        best = (v, ts, tag, unit)

        if best[0] is None:
            return None, None, None
        ts_s = None if best[1] is None else pd.Timestamp(best[1]).date().isoformat()
        return best[0], ts_s, best[2]


class ClinicalTrialsClient:
    BASE = "https://clinicaltrials.gov/api/v2/studies"

    def __init__(self) -> None:
        self._session = requests.Session()
        user_agent = str(os.getenv("QM_HTTP_USER_AGENT", "QuantModels/1.0")).strip() or "QuantModels/1.0"
        self._session.headers.update({"User-Agent": user_agent})

    def search(
        self,
        *,
        sponsor: Optional[str] = None,
        intervention: Optional[str] = None,
        condition: Optional[str] = None,
        page_size: int = 100,
        max_pages: int = 4,
    ) -> list[dict[str, Any]]:
        params: Dict[str, Any] = {
            "format": "json",
            "pageSize": max(10, min(1000, int(page_size))),
        }
        if sponsor:
            params["query.spons"] = str(sponsor).strip()
        if intervention:
            params["query.intr"] = str(intervention).strip()
        if condition:
            params["query.cond"] = str(condition).strip()

        out: list[dict[str, Any]] = []
        page_token: Optional[str] = None
        for _ in range(max(1, int(max_pages))):
            q = dict(params)
            if page_token:
                q["pageToken"] = page_token
            try:
                r = self._session.get(self.BASE, params=q, timeout=30)
                r.raise_for_status()
                payload = r.json()
            except Exception:
                break

            studies = payload.get("studies", []) if isinstance(payload, dict) else []
            if isinstance(studies, list):
                out.extend([s for s in studies if isinstance(s, dict)])

            page_token = None
            if isinstance(payload, dict):
                page_token = (
                    payload.get("nextPageToken")
                    or payload.get("next_page_token")
                    or payload.get("nextPage")
                )
            if not page_token:
                break

        return out


class OpenFDAClient:
    BASE = "https://api.fda.gov/drug"

    def __init__(self) -> None:
        self._session = requests.Session()
        user_agent = str(os.getenv("QM_HTTP_USER_AGENT", "QuantModels/1.0")).strip() or "QuantModels/1.0"
        self._session.headers.update({"User-Agent": user_agent})

    def _search(self, endpoint: str, search_expr: str, limit: int = 100, max_pages: int = 3) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        page_limit = max(1, min(100, int(limit)))
        skip = 0
        for _ in range(max(1, int(max_pages))):
            try:
                r = self._session.get(
                    f"{self.BASE}/{endpoint}",
                    params={"search": search_expr, "limit": page_limit, "skip": skip},
                    timeout=30,
                )
                if r.status_code != 200:
                    break
                payload = r.json()
            except Exception:
                break

            results = payload.get("results", []) if isinstance(payload, dict) else []
            if not isinstance(results, list) or not results:
                break
            out.extend([x for x in results if isinstance(x, dict)])
            if len(results) < page_limit:
                break
            skip += page_limit
        return out

    @staticmethod
    def _clean_alias(name: str) -> str:
        raw = str(name or "").strip()
        if not raw:
            return ""
        raw = re.sub(r"\b(inc|inc\.|corp|corporation|ltd|limited|plc|llc)\b", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"\s+", " ", raw).strip()
        return raw

    def search_by_manufacturer(self, manufacturer: str, limit: int = 100) -> list[dict[str, Any]]:
        alias = self._clean_alias(manufacturer)
        if not alias:
            return []
        expr = f'openfda.manufacturer_name:"{alias}"'
        return self._search("drugsfda.json", expr, limit=limit)

    def search_by_product_name(self, name: str, limit: int = 100) -> list[dict[str, Any]]:
        alias = self._clean_alias(name)
        if not alias:
            return []
        expr = f'(openfda.brand_name:"{alias}"+OR+openfda.generic_name:"{alias}")'
        return self._search("drugsfda.json", expr, limit=limit)
