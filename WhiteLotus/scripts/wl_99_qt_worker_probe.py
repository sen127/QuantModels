#!/usr/bin/env python3
"""
wl_99_qt_worker_probe.py

Lightweight probe to estimate a safe worker count against Questrade IQ.
Runs a small workload for each worker count and reports latency + error rate.

Note: This does NOT guarantee long-run stability; it's a quick sanity check.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

import requests

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
try:
    from utilities.env_loader import load_env, require_env, set_env
except Exception:
    load_env = None
try:
    from utilities.rate_limiter import limiter_from_env
except Exception:
    limiter_from_env = None
if load_env is not None:
    load_env()


def read_lines(p: Path) -> List[str]:
    if not p.exists():
        return []
    out = []
    for ln in p.read_text().splitlines():
        t = ln.strip()
        if not t or t.startswith("#"):
            continue
        out.append(t.upper())
    return out


def _qt_rate_limit() -> None:
    if limiter_from_env is None:
        return
    limiter = limiter_from_env("questrade")
    if limiter is not None:
        limiter.acquire()


@dataclass
class QTAuth:
    access_token: str
    api_server: str
    refresh_token: str
    expires_in: int


def redeem_refresh_token(refresh_token: str) -> QTAuth:
    url = "https://login.questrade.com/oauth2/token"
    rt = (refresh_token or "").strip().strip('"').strip("'")
    _qt_rate_limit()
    r = requests.get(url, params={"grant_type": "refresh_token", "refresh_token": rt}, timeout=30)
    r.raise_for_status()
    j = r.json()
    return QTAuth(
        access_token=j["access_token"],
        api_server=j["api_server"],
        refresh_token=j["refresh_token"],
        expires_in=int(j.get("expires_in", 0)),
    )


class QTClient:
    def __init__(self, auth: QTAuth):
        self.auth = auth
        self.base = auth.api_server.rstrip("/") + "/"
        self.h = {"Authorization": f"Bearer {auth.access_token}"}

    def quote_spot(self, symbol_id: int) -> float:
        url = self.base + "v1/markets/quotes"
        _qt_rate_limit()
        r = requests.get(url, headers=self.h, params={"ids": str(symbol_id)}, timeout=20)
        r.raise_for_status()
        j = r.json()
        q = (j.get("quotes") or [{}])[0]
        spot = q.get("lastTradePrice") or q.get("bidPrice") or q.get("askPrice")
        if spot is None:
            raise RuntimeError("no_spot")
        return float(spot)

    def symbol_id(self, ticker: str) -> int:
        url = self.base + "v1/symbols/search"
        _qt_rate_limit()
        r = requests.get(url, headers=self.h, params={"prefix": ticker}, timeout=20)
        r.raise_for_status()
        j = r.json()
        syms = j.get("symbols") or []
        for s in syms:
            if (s.get("symbol") or "").upper() == ticker.upper():
                return int(s["symbolId"])
        if syms:
            return int(syms[0]["symbolId"])
        raise RuntimeError("symbol_not_found")


def _task(client: QTClient, ticker: str) -> Tuple[str, bool, str]:
    try:
        sid = client.symbol_id(ticker)
        _ = client.quote_spot(sid)
        return ticker, True, ""
    except Exception as e:
        return ticker, False, str(e)[:200]


def run_probe(tickers: List[str], workers: int, sleep_s: float) -> dict:
    start = time.time()
    ok = 0
    failed = 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futures = []
        for t in tickers:
            futures.append(ex.submit(_task, _CLIENT, t))
            if sleep_s:
                time.sleep(sleep_s)
        for f in as_completed(futures):
            _, success, _ = f.result()
            if success:
                ok += 1
            else:
                failed += 1
    elapsed = time.time() - start
    return {
        "workers": workers,
        "tickers": len(tickers),
        "ok": ok,
        "failed": failed,
        "error_rate": (failed / max(1, len(tickers))),
        "elapsed_s": elapsed,
        "per_ticker_s": (elapsed / max(1, len(tickers))),
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--tickers-file",
        default=str(Path(__file__).resolve().parents[1] / "config" / "tickers.txt"),
        help="Ticker list file",
    )
    ap.add_argument("--sample", type=int, default=50, help="Sample N tickers for the probe")
    ap.add_argument("--workers", default="1,2,3", help="Comma-separated worker counts to test")
    ap.add_argument("--sleep", type=float, default=0.0, help="Sleep between task submissions")
    args = ap.parse_args()

    refresh = require_env("QT_REFRESH_TOKEN")
    auth = redeem_refresh_token(refresh)
    try:
        set_env("QT_REFRESH_TOKEN", auth.refresh_token)
    except Exception:
        pass

    _CLIENT = QTClient(auth)

    tickers = read_lines(Path(args.tickers_file))
    if not tickers:
        raise SystemExit(f"No tickers found in {args.tickers_file}")

    if args.sample and args.sample > 0 and args.sample < len(tickers):
        import random
        random.seed(f"{dt.date.today().isoformat()}:{os.getpid()}")
        tickers = random.sample(tickers, args.sample)

    workers_list = [int(x.strip()) for x in args.workers.split(",") if x.strip()]
    print(f"[probe] tickers={len(tickers)} workers={workers_list}")

    for w in workers_list:
        r = run_probe(tickers, w, args.sleep)
        print(
            f"[probe] workers={r['workers']} ok={r['ok']} failed={r['failed']} "
            f"error_rate={r['error_rate']:.3f} elapsed_s={r['elapsed_s']:.1f} "
            f"per_ticker_s={r['per_ticker_s']:.3f}"
        )
