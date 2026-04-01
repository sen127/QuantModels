#!/usr/bin/env python3
"""Legacy Step7c intraday execution engine (cache-first, AV primary with Yahoo fallback).

Design goals:
- Keep HoneyDew legacy direction as the directional prior (from Step7 orders/active positions).
- Evaluate intraday acceptance/failure on 5m bars with 15m structural confirmation.
- Require 30-minute persistence for entries; allow faster exits on hard failure.
- Maintain local state/tape files for active positions, watchlist, recent exits, and audit logs.

This module intentionally does not modify main HoneyDew paths.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import re
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from utilities.alpha_vantage import fetch_intraday

try:
    import yfinance as yf
except Exception:
    yf = None


# -----------------------------
# Helpers
# -----------------------------

def _now_ts(asof_ts: str = "") -> pd.Timestamp:
    if str(asof_ts).strip():
        ts = pd.to_datetime(asof_ts, errors="coerce")
        if pd.notna(ts):
            return ts.tz_localize(None) if getattr(ts, "tzinfo", None) is not None else ts
    return pd.Timestamp.now().tz_localize(None)


def _safe_float(x: Any, default: float = float("nan")) -> float:
    try:
        v = float(pd.to_numeric(x, errors="coerce"))
        if np.isfinite(v):
            return v
    except Exception:
        pass
    return float(default)


def _safe_int(x: Any, default: int = 0) -> int:
    try:
        v = int(pd.to_numeric(x, errors="coerce"))
        return int(v)
    except Exception:
        return int(default)


def _ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def _read_csv(path: Path, columns: List[str]) -> pd.DataFrame:
    if not path.exists() or path.stat().st_size == 0:
        return pd.DataFrame(columns=columns)
    try:
        df = pd.read_csv(path)
    except Exception:
        return pd.DataFrame(columns=columns)
    for c in columns:
        if c not in df.columns:
            df[c] = np.nan
    return df[columns].copy()


def _write_csv(df: pd.DataFrame, path: Path) -> None:
    _ensure_dir(path.parent)
    df.to_csv(path, index=False)


def _append_csv(df: pd.DataFrame, path: Path) -> None:
    if df is None or df.empty:
        return
    _ensure_dir(path.parent)
    if not path.exists() or path.stat().st_size == 0:
        df.to_csv(path, index=False)
        return
    old = pd.read_csv(path)
    cols = list(old.columns)
    for c in df.columns:
        if c not in cols:
            cols.append(c)
    old = old.reindex(columns=cols)
    new = df.reindex(columns=cols)
    out = pd.concat([old, new], ignore_index=True)
    out.to_csv(path, index=False)


def _write_json(payload: Dict[str, Any], path: Path) -> None:
    _ensure_dir(path.parent)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _ema(series: pd.Series, span: int) -> pd.Series:
    return pd.to_numeric(series, errors="coerce").ewm(span=max(1, int(span)), adjust=False).mean()


def _rsi(close: pd.Series, period: int = 14) -> pd.Series:
    c = pd.to_numeric(close, errors="coerce")
    d = c.diff()
    up = d.clip(lower=0.0)
    dn = -d.clip(upper=0.0)
    up_ema = up.ewm(alpha=1 / max(1, int(period)), adjust=False, min_periods=max(2, int(period))).mean()
    dn_ema = dn.ewm(alpha=1 / max(1, int(period)), adjust=False, min_periods=max(2, int(period))).mean()
    rs = up_ema / dn_ema.replace(0, np.nan)
    out = 100 - (100 / (1 + rs))
    return out


def _z_latest(series: pd.Series, window: int = 60) -> float:
    s = pd.to_numeric(series, errors="coerce").dropna()
    if s.empty:
        return 0.0
    w = s.tail(max(10, int(window)))
    mu = float(w.mean())
    sd = float(w.std(ddof=0))
    if not np.isfinite(sd) or sd <= 1e-12:
        return 0.0
    return float((float(s.iloc[-1]) - mu) / sd)


def _last_valid(series: pd.Series, default: float = float("nan")) -> float:
    s = pd.to_numeric(series, errors="coerce").dropna()
    if s.empty:
        return float(default)
    try:
        return float(s.iloc[-1])
    except Exception:
        return float(default)


def _latest_mark_from_bars(
    bars: pd.DataFrame,
    asof_ts: pd.Timestamp,
    max_age_minutes: int,
) -> Tuple[float, Optional[pd.Timestamp], float, int]:
    """Return (price, ts, age_min, is_fresh_int)."""
    if bars is None or bars.empty:
        return (float("nan"), None, float("nan"), 0)
    z = bars.sort_values("ts").copy()
    z["ts"] = pd.to_datetime(z["ts"], errors="coerce")
    z = z[z["ts"].notna()]
    z = z[z["ts"] <= asof_ts]
    if z.empty:
        return (float("nan"), None, float("nan"), 0)
    last = z.iloc[-1]
    ts = pd.Timestamp(last["ts"])
    px = _safe_float(last.get("close"), float("nan"))
    age_min = float((asof_ts - ts).total_seconds() / 60.0)
    is_fresh = int(np.isfinite(age_min) and age_min >= 0 and age_min <= max(1, int(max_age_minutes)))
    if not is_fresh:
        return (float("nan"), ts, age_min, 0)
    return (px, ts, age_min, 1)


def _latest_bar_freshness(
    bars: pd.DataFrame,
    asof_ts: pd.Timestamp,
    max_age_minutes: int,
) -> Tuple[Optional[pd.Timestamp], float, int]:
    """Return (last_bar_ts, age_minutes, is_fresh_int)."""
    if bars is None or bars.empty:
        return (None, float("nan"), 0)
    z = bars.sort_values("ts").copy()
    z["ts"] = pd.to_datetime(z["ts"], errors="coerce")
    z = z[z["ts"].notna()]
    z = z[z["ts"] <= asof_ts]
    if z.empty:
        return (None, float("nan"), 0)
    ts = pd.Timestamp(z["ts"].iloc[-1])
    age_min = float((asof_ts - ts).total_seconds() / 60.0)
    is_fresh = int(np.isfinite(age_min) and age_min >= 0 and age_min <= max(1, int(max_age_minutes)))
    return (ts, age_min, is_fresh)


def _z_series(series: pd.Series, window: int = 60) -> pd.Series:
    s = pd.to_numeric(series, errors="coerce")
    mu = s.rolling(max(10, int(window)), min_periods=10).mean()
    sd = s.rolling(max(10, int(window)), min_periods=10).std(ddof=0)
    z = (s - mu) / sd.replace(0, np.nan)
    return z.replace([np.inf, -np.inf], np.nan).fillna(0.0)


def _rolling_lin_slope(series: pd.Series, window: int = 6) -> pd.Series:
    """Rolling OLS slope using equally spaced x in [0..window-1]."""
    s = pd.to_numeric(series, errors="coerce")
    w = max(3, int(window))
    x = np.arange(w, dtype=float)

    def _slope(y: np.ndarray) -> float:
        if y is None or len(y) != w:
            return float("nan")
        if np.any(~np.isfinite(y)):
            return float("nan")
        return float(np.polyfit(x, y, 1)[0])

    return s.rolling(w, min_periods=w).apply(_slope, raw=True)


def _side_sign(side: str) -> float:
    return 1.0 if str(side).upper().strip() == "LONG" else -1.0


def _score_to_prob(score: float) -> float:
    x = max(-12.0, min(12.0, float(score)))
    return float(1.0 / (1.0 + math.exp(-x)))


# -----------------------------
# Step7 orders intake / universe
# -----------------------------

_ORDER_RE = re.compile(r"^step7_orders_(\d{4}-\d{2}-\d{2})_(T1|T2)\.csv$")


def _pick_orders_file(out_dir: Path, tier: str, asof_date: str) -> Optional[Path]:
    exact = out_dir / f"step7_orders_{asof_date}_{tier}.csv"
    if exact.exists():
        return exact

    cand: List[Tuple[pd.Timestamp, float, Path]] = []
    for p in out_dir.glob(f"step7_orders_*_{tier}.csv"):
        m = _ORDER_RE.match(p.name)
        if not m:
            continue
        d = pd.to_datetime(m.group(1), errors="coerce")
        if pd.isna(d):
            continue
        if str(asof_date).strip() and str(d.date()) > str(asof_date):
            continue
        cand.append((d, p.stat().st_mtime, p))
    if not cand:
        return None
    cand.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return cand[0][2]


def _load_step7_orders(out_dir: Path, asof_date: str) -> pd.DataFrame:
    rows: List[pd.DataFrame] = []
    for tier in ("T1", "T2"):
        p = _pick_orders_file(out_dir, tier=tier, asof_date=asof_date)
        if p is None:
            continue
        try:
            d = pd.read_csv(p)
        except Exception:
            continue
        if d.empty:
            continue
        d["source_tier"] = tier
        d["source_file"] = str(p)
        rows.append(d)

    if not rows:
        return pd.DataFrame(
            columns=[
                "ticker",
                "side",
                "qty",
                "entry_price",
                "stop_price",
                "order_rank",
                "source_tier",
                "source_file",
            ]
        )

    x = pd.concat(rows, ignore_index=True)
    side_map = {"BUY": "LONG", "SELL_SHORT": "SHORT", "SELL": "SHORT"}
    x["side"] = x.get("side", "").astype(str).str.upper().map(side_map).fillna(x.get("side", "").astype(str).str.upper())
    x["ticker"] = x.get("ticker", "").astype(str).str.upper().str.strip()
    for c in ["qty", "entry_price", "stop_price", "order_rank"]:
        x[c] = pd.to_numeric(x.get(c), errors="coerce")
    x = x[(x["ticker"] != "") & (x["side"].isin(["LONG", "SHORT"]))]
    x = x.sort_values(["source_tier", "order_rank", "ticker"], ascending=[True, True, True], kind="mergesort")
    x = x.drop_duplicates(subset=["ticker", "side", "source_tier"], keep="first")
    x = x.reset_index(drop=True)
    return x[["ticker", "side", "qty", "entry_price", "stop_price", "order_rank", "source_tier", "source_file"]]


# -----------------------------
# Intraday cache / fetch
# -----------------------------

def _cache_path(cache_root: Path, interval: str, ticker: str) -> Path:
    return cache_root / interval / f"{ticker}.parquet"


def _normalize_intraday(df: pd.DataFrame, ticker: str) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=["ticker", "ts", "open", "high", "low", "close", "volume"])
    d = df.copy()
    d.columns = [str(c).strip().lower() for c in d.columns]
    if "ts" not in d.columns:
        d = d.reset_index().rename(columns={"index": "ts"})
    d["ts"] = pd.to_datetime(d["ts"], errors="coerce")
    try:
        d["ts"] = d["ts"].dt.tz_localize(None)
    except Exception:
        pass
    d["ticker"] = str(ticker).upper().strip()
    for c in ["open", "high", "low", "close", "volume"]:
        d[c] = pd.to_numeric(d.get(c), errors="coerce")
    d = d.dropna(subset=["ticker", "ts", "close"]).sort_values("ts")
    d = d.drop_duplicates(subset=["ticker", "ts"], keep="last")
    return d[["ticker", "ts", "open", "high", "low", "close", "volume"]]


def _load_cached_intraday(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame(columns=["ticker", "ts", "open", "high", "low", "close", "volume"])
    try:
        d = pd.read_parquet(path)
    except Exception:
        return pd.DataFrame(columns=["ticker", "ts", "open", "high", "low", "close", "volume"])
    return _normalize_intraday(d, ticker=str(d.get("ticker", pd.Series([""])).astype(str).iloc[0]))


def _fetch_intraday_yahoo(
    ticker: str,
    interval: str,
    asof_ts: pd.Timestamp,
    retain_days: int,
) -> Tuple[pd.DataFrame, str]:
    """Best-effort Yahoo intraday fallback for stale AV snapshots."""
    empty = pd.DataFrame(columns=["ticker", "ts", "open", "high", "low", "close", "volume"])
    if yf is None:
        return empty, "yahoo_unavailable"
    yf_interval = "15m" if str(interval).strip().lower().startswith("15") else "5m"
    start_ts = pd.Timestamp(asof_ts) - pd.Timedelta(days=max(7, int(retain_days)))
    end_ts = pd.Timestamp(asof_ts) + pd.Timedelta(days=1)
    try:
        raw = yf.download(
            str(ticker).upper().strip(),
            start=start_ts.isoformat(),
            end=end_ts.isoformat(),
            interval=yf_interval,
            auto_adjust=False,
            progress=False,
            threads=False,
        )
        if raw is None or raw.empty:
            return empty, "yahoo_empty_response"
        if isinstance(raw.columns, pd.MultiIndex):
            raw.columns = [c[0] for c in raw.columns]
        d = raw.reset_index().rename(columns={"Datetime": "ts", "Date": "ts"})
        d["ticker"] = str(ticker).upper().strip()
        out = _normalize_intraday(d, ticker=ticker)
        if out.empty:
            return empty, "yahoo_empty_normalized"
        return out, ""
    except Exception as exc:
        msg = str(exc).replace("\n", " ").replace(",", ";").strip()
        if len(msg) > 120:
            msg = msg[:120]
        return empty, f"yahoo_fetch_failed:{type(exc).__name__}:{msg}"


def _refresh_intraday_one(
    ticker: str,
    interval: str,
    asof_ts: pd.Timestamp,
    cache_root: Path,
    retain_days: int,
    stale_minutes: int,
    use_vendor: bool,
) -> Tuple[pd.DataFrame, str]:
    p = _cache_path(cache_root, interval, ticker)
    _ensure_dir(p.parent)

    cached = _load_cached_intraday(p)
    last_ts = pd.to_datetime(cached["ts"], errors="coerce").max() if not cached.empty else pd.NaT
    fresh_limit = asof_ts - pd.Timedelta(minutes=max(1, int(stale_minutes)))
    is_fresh = bool(pd.notna(last_ts) and pd.Timestamp(last_ts) >= fresh_limit)

    got = cached.copy()
    fetch_error = ""
    if use_vendor and (not is_fresh):
        av_status = ""
        try:
            raw = fetch_intraday(ticker, interval=interval, outputsize="full")
            vend = _normalize_intraday(raw, ticker=ticker)
            if not vend.empty:
                got = pd.concat([cached, vend], ignore_index=True)
                got = got.drop_duplicates(subset=["ticker", "ts"], keep="last").sort_values("ts")
            else:
                av_status = "av_empty_response"
        except Exception as exc:
            # Cache-only fallback
            got = cached
            msg = str(exc).replace("\n", " ").replace(",", ";").strip()
            if len(msg) > 120:
                msg = msg[:120]
            av_status = f"av_fetch_failed:{type(exc).__name__}:{msg}"

        # If AV still leaves us stale, try Yahoo fallback for this ticker.
        last_ts_post = pd.to_datetime(got["ts"], errors="coerce").max() if not got.empty else pd.NaT
        is_fresh_post = bool(pd.notna(last_ts_post) and pd.Timestamp(last_ts_post) >= fresh_limit)
        if not is_fresh_post:
            ydf, y_status = _fetch_intraday_yahoo(
                ticker=ticker,
                interval=interval,
                asof_ts=asof_ts,
                retain_days=retain_days,
            )
            if not ydf.empty:
                got = pd.concat([got, ydf], ignore_index=True)
                got = got.drop_duplicates(subset=["ticker", "ts"], keep="last").sort_values("ts")
                fetch_error = "av_stale_yahoo_fallback_used"
            else:
                fetch_error = av_status or y_status or "vendor_stale_no_fallback"
        elif av_status:
            fetch_error = av_status
    elif (not use_vendor) and (not is_fresh):
        fetch_error = "vendor_disabled_stale_cache"

    if got.empty:
        return got, fetch_error

    floor_ts = asof_ts - pd.Timedelta(days=max(7, int(retain_days)))
    got = got[(got["ts"] >= floor_ts) & (got["ts"] <= asof_ts)].copy()
    got = got.sort_values("ts").drop_duplicates(subset=["ticker", "ts"], keep="last")

    try:
        got.to_parquet(p, index=False)
    except Exception:
        pass
    return got, fetch_error


def _fetch_intraday_universe(
    tickers: List[str],
    interval: str,
    asof_ts: pd.Timestamp,
    cache_root: Path,
    retain_days: int,
    stale_minutes: int,
    workers: int,
    use_vendor: bool,
) -> Tuple[Dict[str, pd.DataFrame], Dict[str, str]]:
    out: Dict[str, pd.DataFrame] = {}
    errs: Dict[str, str] = {}
    if not tickers:
        return out, errs

    w = max(1, int(workers))
    with ThreadPoolExecutor(max_workers=w) as ex:
        fut_map = {
            ex.submit(
                _refresh_intraday_one,
                ticker=t,
                interval=interval,
                asof_ts=asof_ts,
                cache_root=cache_root,
                retain_days=retain_days,
                stale_minutes=stale_minutes,
                use_vendor=use_vendor,
            ): t
            for t in tickers
        }
        for fut in as_completed(fut_map):
            t = fut_map[fut]
            try:
                df, err = fut.result()
                out[t] = df
                if str(err).strip():
                    errs[t] = str(err).strip()
            except Exception:
                out[t] = pd.DataFrame(columns=["ticker", "ts", "open", "high", "low", "close", "volume"])
                errs[t] = "executor_failed"
    return out, errs


# -----------------------------
# Feature engineering / scoring
# -----------------------------

def _build_intraday_features(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()
    d = df.sort_values("ts").copy()
    for c in ["open", "high", "low", "close", "volume"]:
        d[c] = pd.to_numeric(d.get(c), errors="coerce")

    d["ret"] = np.log(d["close"] / d["close"].shift(1).replace(0, np.nan))
    d["realized_vol"] = d["ret"].rolling(20, min_periods=8).std(ddof=0)

    # Slope as rolling OLS slope (not plain pct_change), then smooth and vol-normalize.
    d["price_slope_raw"] = _rolling_lin_slope(np.log(d["close"].replace(0, np.nan)), window=6)
    d["price_slope"] = _ema(d["price_slope_raw"], 3)
    d["price_slope_voladj"] = d["price_slope"] / d["realized_vol"].replace(0, np.nan)
    d["price_accel"] = d["price_slope"].diff(1)

    # RSI process
    d["rsi14"] = _rsi(d["close"], period=14)
    d["rsi_slope"] = d["rsi14"].diff(3)
    d["rsi_accel"] = d["rsi_slope"].diff(1)

    # Intraday VWAP process
    trade_day = d["ts"].dt.date
    typical = (d["high"] + d["low"] + d["close"]) / 3.0
    pv = typical * d["volume"].fillna(0)
    d["vwap"] = pv.groupby(trade_day).cumsum() / d["volume"].fillna(0).groupby(trade_day).cumsum().replace(0, np.nan)
    d["vwap_dist"] = (d["close"] - d["vwap"]) / d["close"].replace(0, np.nan)
    d["vwap_dist_slope"] = d["vwap_dist"].diff(3)

    # Time-of-day volume baseline (from previous sessions same slot)
    d["slot"] = d["ts"].dt.strftime("%H:%M")
    today = pd.Timestamp(d["ts"].max()).date()
    hist = d[d["ts"].dt.date < today].copy()
    if not hist.empty:
        slot_mu = hist.groupby("slot")["volume"].mean()
        slot_sd = hist.groupby("slot")["volume"].std(ddof=0).replace(0, np.nan)
        d["exp_volume_slot"] = d["slot"].map(slot_mu)
        d["exp_volume_slot_sd"] = d["slot"].map(slot_sd)
    else:
        d["exp_volume_slot"] = np.nan
        d["exp_volume_slot_sd"] = np.nan
    d["tod_rvol"] = (d["volume"] - d["exp_volume_slot"]) / d["exp_volume_slot_sd"]
    vol_mu = d["volume"].rolling(20, min_periods=8).mean()
    vol_sd = d["volume"].rolling(20, min_periods=8).std(ddof=0).replace(0, np.nan)
    d["tod_rvol"] = d["tod_rvol"].where(d["tod_rvol"].notna(), (d["volume"] - vol_mu) / vol_sd)
    d["tod_rvol"] = d["tod_rvol"].replace([np.inf, -np.inf], np.nan).fillna(0.0)
    d["tod_rvol_accel"] = d["tod_rvol"].diff(1)

    # Acceptance / fragility helpers
    rng = (d["high"] - d["low"]).replace(0, np.nan)
    d["close_loc"] = ((d["close"] - d["low"]) / rng).clip(0, 1)
    d["lower_wick_ratio"] = (np.minimum(d["open"], d["close"]) - d["low"]) / rng
    d["upper_wick_ratio"] = (d["high"] - np.maximum(d["open"], d["close"])) / rng

    net_move = (d["close"] - d["close"].shift(10)).abs()
    path_len = d["close"].diff().abs().rolling(10, min_periods=5).sum()
    d["trend_eff"] = net_move / path_len.replace(0, np.nan)

    dir_now = np.sign(d["close"].diff())
    dir_prev = np.sign(d["close"].diff().shift(1))
    d["reversal_freq"] = (dir_now != dir_prev).astype(float).rolling(6, min_periods=3).mean()
    d["divergence"] = d["price_slope_voladj"] - d["rsi_slope"]

    # Build bar-level directional scores for persistence checks
    d["d_comp_series"] = (
        0.30 * _z_series(d["price_slope_voladj"], 50)
        + 0.15 * _z_series(d["price_accel"], 50)
        + 0.15 * _z_series(d["rsi_slope"], 50)
        + 0.10 * _z_series(d["rsi_accel"], 50)
        + 0.15 * _z_series(d["tod_rvol"], 50)
        + 0.10 * _z_series(d["tod_rvol_accel"], 50)
        + 0.10 * _z_series(d["vwap_dist_slope"], 50)
        - 0.05 * _z_series(d["divergence"], 50)
    )
    d["d_comp_series"] = _ema(d["d_comp_series"], 3)

    d = d.replace([np.inf, -np.inf], np.nan)
    return d


def _state_label(aligned_h: float, fragility: float, acceptance: float, direction_pressure: float) -> str:
    if aligned_h >= 0.90 and fragility <= 0.20 and acceptance >= 0.40:
        return "Aligned continuation"
    if aligned_h >= 0.35 and fragility <= 0.75:
        return "Weak continuation"
    if abs(aligned_h) <= 0.20:
        return "Compression"
    if aligned_h <= -0.85:
        return "Failure reversal"
    if fragility >= 1.00 and aligned_h > 0 and direction_pressure < 0.15 and acceptance < 0.20:
        return "Exhaustion"
    if aligned_h < 0 and fragility > 0.60:
        return "Redistribution"
    return "Neutral drift"


def _score_ticker(
    ticker: str,
    side: str,
    bars5: pd.DataFrame,
    bars15: pd.DataFrame,
    asof_ts: pd.Timestamp,
    stale_minutes_5m: int,
    stale_minutes_15m: int,
) -> Dict[str, Any]:
    sgn = _side_sign(side)

    if bars5 is None or bars5.empty or len(bars5) < 20:
        return {
            "ticker": ticker,
            "side": side,
            "score_5m": np.nan,
            "score_15m": np.nan,
            "score_composite": np.nan,
            "agreement": 0,
            "confirm_mode": "none",
            "confirm_pass": 0,
            "fragility": np.nan,
            "acceptance": np.nan,
            "direction_pressure": np.nan,
            "state_label": "Insufficient data",
            "reasons": "insufficient_intraday_bars",
        }

    bar5_ts, bar5_age_min, bar5_fresh = _latest_bar_freshness(
        bars=bars5,
        asof_ts=asof_ts,
        max_age_minutes=int(stale_minutes_5m),
    )
    if int(bar5_fresh) != 1:
        return {
            "ticker": ticker,
            "side": side,
            "score_5m": np.nan,
            "score_15m": np.nan,
            "score_composite": np.nan,
            "agreement": 0,
            "confirm_mode": "none",
            "confirm_pass": 0,
            "fragility": np.nan,
            "acceptance": np.nan,
            "direction_pressure": np.nan,
            "state_label": "Stale 5m bars",
            "reasons": "stale_5m_bars",
            "bars5_last_ts": (bar5_ts.isoformat() if bar5_ts is not None else ""),
            "bars5_age_min": float(bar5_age_min),
            "bars15_last_ts": "",
            "bars15_age_min": float("nan"),
            "bars15_is_fresh": 0,
        }

    bar15_ts: Optional[pd.Timestamp] = None
    bar15_age_min = float("nan")
    bar15_fresh = 0
    stale_15m = True
    if bars15 is not None and not bars15.empty:
        bar15_ts, bar15_age_min, bar15_fresh = _latest_bar_freshness(
            bars=bars15,
            asof_ts=asof_ts,
            max_age_minutes=int(stale_minutes_15m),
        )
        stale_15m = int(bar15_fresh) != 1
    if stale_15m:
        bars15 = pd.DataFrame(columns=["ticker", "ts", "open", "high", "low", "close", "volume"])

    f5 = _build_intraday_features(bars5)
    if f5.empty:
        return {
            "ticker": ticker,
            "side": side,
            "score_5m": np.nan,
            "score_15m": np.nan,
            "score_composite": np.nan,
            "agreement": 0,
            "confirm_mode": "none",
            "confirm_pass": 0,
            "fragility": np.nan,
            "acceptance": np.nan,
            "direction_pressure": np.nan,
            "state_label": "Insufficient data",
            "reasons": "feature_build_failed",
        }

    # 5m scalar components
    z_px_slope = _z_latest(sgn * f5["price_slope_voladj"], 60)
    z_px_accel = _z_latest(sgn * f5["price_accel"], 60)
    z_rsi_slope = _z_latest(sgn * f5["rsi_slope"], 60)
    z_rsi_accel = _z_latest(sgn * f5["rsi_accel"], 60)
    z_rvol = _z_latest(f5["tod_rvol"], 60)
    z_rvol_acc = _z_latest(f5["tod_rvol_accel"], 60)
    z_vwap_slope = _z_latest(sgn * f5["vwap_dist_slope"], 60)
    z_div = _z_latest(f5["divergence"], 60)

    d_score = (
        0.30 * z_px_slope
        + 0.15 * z_px_accel
        + 0.15 * z_rsi_slope
        + 0.10 * z_rsi_accel
        + 0.15 * z_rvol
        + 0.10 * z_rvol_acc
        + 0.10 * z_vwap_slope
        - 0.05 * z_div
    )
    # Signal decay tracking: how long directional pressure has been weakening.
    d_comp_series = pd.to_numeric(f5.get("d_comp_series"), errors="coerce").dropna()
    if len(d_comp_series) >= 3:
        d_comp_signed = sgn * d_comp_series
        d_comp_delta = d_comp_signed.diff(1)
        weakening_mask = (d_comp_delta < 0).astype(int)
    else:
        weakening_mask = pd.Series([0], dtype=int)
    weakening_streak = 0
    for v in weakening_mask.iloc[::-1].tolist():
        if int(v) == 1:
            weakening_streak += 1
        else:
            break

    wick = f5["upper_wick_ratio"] if side == "LONG" else f5["lower_wick_ratio"]
    z_vol_shock = _z_latest(f5["ret"].abs(), 40)
    fragility = (
        0.30 * _z_latest(wick, 60)
        + 0.30 * _z_latest(f5["reversal_freq"], 60)
        + 0.25 * z_vol_shock
        - 0.25 * _z_latest(f5["trend_eff"], 60)
    )

    close_loc_aligned = (f5["close_loc"] * 2.0 - 1.0) * sgn
    vwap_side = np.where((f5["vwap_dist"] * sgn) > 0, 1.0, 0.0)
    vwap_side_streak = pd.Series(vwap_side, index=f5.index).rolling(6, min_periods=3).sum()
    z_vwap_dist = _z_latest(sgn * f5["vwap_dist"], 60)
    acceptance = (
        0.35 * _z_latest(sgn * f5["vwap_dist_slope"], 60)
        + 0.25 * _z_latest(close_loc_aligned, 60)
        + 0.20 * _z_latest(vwap_side_streak, 60)
        + 0.20 * z_vwap_dist
    )

    e5 = 0.50 * d_score + 0.30 * acceptance - 0.20 * fragility
    last_ret = _last_valid(f5["ret"], np.nan)

    # 15m confirmation score
    e15 = np.nan
    f15 = pd.DataFrame()
    e15_series = pd.Series(dtype=float)
    if bars15 is not None and not bars15.empty and len(bars15) >= 12:
        f15 = _build_intraday_features(bars15)
        if not f15.empty:
            z15_px = _z_latest(sgn * f15["price_slope_voladj"], 40)
            z15_acc = _z_latest(sgn * f15["price_accel"], 40)
            z15_rsi = _z_latest(sgn * f15["rsi_slope"], 40)
            z15_vwap = _z_latest(sgn * f15["vwap_dist_slope"], 40)
            z15_rvol = _z_latest(f15["tod_rvol"], 40)
            z15_vwap_dist = _z_latest(sgn * f15["vwap_dist"], 40)
            z15_eff = _z_latest(f15["trend_eff"], 40)
            e15 = (
                0.28 * z15_px
                + 0.14 * z15_acc
                + 0.14 * z15_rsi
                + 0.14 * z15_vwap
                + 0.12 * z15_rvol
                + 0.10 * z15_vwap_dist
                + 0.08 * z15_eff
            )

            e15_series = (
                0.28 * _z_series(sgn * f15["price_slope_voladj"], 40)
                + 0.14 * _z_series(sgn * f15["price_accel"], 40)
                + 0.14 * _z_series(sgn * f15["rsi_slope"], 40)
                + 0.14 * _z_series(sgn * f15["vwap_dist_slope"], 40)
                + 0.12 * _z_series(f15["tod_rvol"], 40)
                + 0.10 * _z_series(sgn * f15["vwap_dist"], 40)
                + 0.08 * _z_series(f15["trend_eff"], 40)
            )

    if not np.isfinite(e15):
        e15 = 0.0

    h = 0.65 * float(e5) + 0.35 * float(e15)
    agreement = int(np.sign(e5) == np.sign(e15) and np.sign(e5) != 0)

    # Persistence checks
    e5_series = pd.to_numeric(f5.get("d_comp_series"), errors="coerce")
    f5_valid = f5[["ts", "d_comp_series"]].copy().dropna()
    f15_valid = pd.DataFrame(columns=["ts", "d_comp_series"])
    if not f15.empty and len(e15_series) == len(f15):
        try:
            f15_valid = f15[["ts"]].copy()
            f15_valid["d_comp_series"] = pd.to_numeric(e15_series, errors="coerce").to_numpy()
            f15_valid = f15_valid.dropna()
        except Exception:
            f15_valid = pd.DataFrame(columns=["ts", "d_comp_series"])
    persist_strength = float((sgn * e5_series.tail(6)).mean()) if len(e5_series.dropna()) >= 6 else float("nan")
    persist_recent = float((sgn * e5_series.tail(3)).mean()) if len(e5_series.dropna()) >= 3 else float("nan")
    span_5m_ok = False
    if len(f5_valid) >= 6:
        span_5m = pd.Timestamp(f5_valid["ts"].iloc[-1]) - pd.Timestamp(f5_valid["ts"].iloc[-6])
        span_5m_ok = bool(span_5m >= pd.Timedelta(minutes=25))
    span_15m_ok = False
    if len(f15_valid) >= 2:
        span_15m = pd.Timestamp(f15_valid["ts"].iloc[-1]) - pd.Timestamp(f15_valid["ts"].iloc[-2])
        span_15m_ok = bool(span_15m >= pd.Timedelta(minutes=15))
    mode_a = bool(
        len(e5_series.dropna()) >= 6
        and span_5m_ok
        and np.isfinite(persist_strength)
        and np.isfinite(persist_recent)
        and persist_strength > 0.15
        and persist_recent >= (persist_strength - 0.05)
    )
    mode_b = bool(
        len(e15_series.dropna()) >= 2
        and span_15m_ok
        and ((sgn * e15_series.tail(2)) > 0).all()
        and (sgn * e5) > 0.05
    )
    mode_c = bool(
        abs(e5) >= 1.5
        and agreement == 1
        and float(acceptance) > 0.0
        and len(e5_series.dropna()) >= 2
        and ((sgn * e5_series.tail(2)) > 0).all()
    )

    confirm_mode = "mode_a" if mode_a else ("mode_b" if mode_b else ("mode_c" if mode_c else "none"))
    confirm_pass = int(mode_a or mode_b or mode_c)
    if stale_15m:
        agreement = 0
        confirm_mode = "none"
        confirm_pass = 0

    aligned_h = float(sgn * h)
    state_label = _state_label(
        aligned_h=aligned_h,
        fragility=float(fragility),
        acceptance=float(acceptance),
        direction_pressure=float(d_score),
    )

    contrib = {
        "price_slope": 0.30 * z_px_slope,
        "price_accel": 0.15 * z_px_accel,
        "rsi_slope": 0.15 * z_rsi_slope,
        "rsi_accel": 0.10 * z_rsi_accel,
        "tod_rvol": 0.15 * z_rvol,
        "tod_rvol_accel": 0.10 * z_rvol_acc,
        "vwap_slope": 0.10 * z_vwap_slope,
    }
    top = sorted(contrib.items(), key=lambda kv: abs(kv[1]), reverse=True)[:3]
    reasons = ", ".join([f"{k}:{v:+.2f}" for k, v in top])
    if stale_15m:
        reasons = f"{reasons}, stale_15m_bars" if reasons else "stale_15m_bars"

    spread = (f5["high"] - f5["low"]) / f5["close"].replace(0, np.nan)
    range_med = spread.rolling(20, min_periods=8).median()

    return {
        "ticker": ticker,
        "side": side,
        "score_5m": float(e5),
        "score_15m": float(e15),
        "score_composite": float(h),
        "agreement": int(agreement),
        "confirm_mode": confirm_mode,
        "confirm_pass": int(confirm_pass),
        "fragility": float(fragility),
        "acceptance": float(acceptance),
        "direction_pressure": float(d_score),
        "weakening_streak": int(weakening_streak),
        "last_ret": float(last_ret),
        "state_label": state_label,
        "reasons": reasons,
        "confidence": float(_score_to_prob(aligned_h)),
        "aligned_score": float(aligned_h),
        "persist_strength": persist_strength,
        "tod_rvol_accel_last": _last_valid(f5["tod_rvol_accel"], 0.0),
        "bars5_last_ts": (bar5_ts.isoformat() if bar5_ts is not None else ""),
        "bars5_age_min": float(bar5_age_min),
        "bars15_last_ts": (bar15_ts.isoformat() if bar15_ts is not None else ""),
        "bars15_age_min": float(bar15_age_min),
        "bars15_is_fresh": int(bar15_fresh),
        "liquidity_dollar_bar_med20": _last_valid((f5["close"] * f5["volume"]).rolling(20, min_periods=8).median()),
        "liquidity_bar_volume_med20": _last_valid(f5["volume"].rolling(20, min_periods=8).median()),
        "liquidity_spread_proxy_med20": _last_valid(((f5["high"] - f5["low"]) / f5["close"].replace(0, np.nan)).rolling(20, min_periods=8).median()),
        "spread_to_range_med20": _last_valid(spread / range_med),
    }


# -----------------------------
# State transitions
# -----------------------------

_ACTIVE_COLS = [
    "position_id",
    "ticker",
    "side",
    "source_tier",
    "entry_ts",
    "entry_price",
    "stop_price",
    "qty",
    "order_rank",
    "last_price",
    "last_price_ts",
    "last_price_age_min",
    "last_price_is_fresh",
    "last_score",
    "last_state",
    "last_action",
    "age_minutes",
    "update_ts",
]

_EXIT_COLS = [
    "exit_ts",
    "position_id",
    "ticker",
    "side",
    "source_tier",
    "entry_ts",
    "entry_price",
    "exit_price",
    "qty",
    "order_rank",
    "pnl_pct",
    "exit_reason",
    "state_label",
]

_WATCH_COLS = [
    "asof_ts",
    "ticker",
    "side",
    "source_tier",
    "qty",
    "entry_price",
    "stop_price",
    "order_rank",
    "score_5m",
    "score_15m",
    "score_composite",
    "state_label",
    "action",
    "confirm_mode",
    "confirm_pass",
    "agreement",
    "reasons",
]

_ROLLING_COLS = ["ticker", "last_seen_ts", "source"]

_TAPE_COLS = [
    "asof_ts",
    "ticker",
    "side",
    "source_tier",
    "entry_price",
    "stop_price",
    "mark_price",
    "mark_ts",
    "mark_age_min",
    "mark_is_fresh",
    "stop_dist_pct",
    "stop_breached",
    "entry_dist_pct",
    "qty",
    "order_rank",
    "score_5m",
    "score_15m",
    "score_composite",
    "score_composite_prev",
    "score_composite_delta",
    "score_composite_smooth",
    "aligned_score",
    "aligned_score_raw",
    "direction_pressure",
    "direction_pressure_delta",
    "weakening_streak",
    "last_ret",
    "spread_to_range_med20",
    "acceptance",
    "fragility",
    "confidence",
    "agreement",
    "confirm_mode",
    "confirm_pass",
    "state_label",
    "action",
    "reasons",
]

_SCORE_STATE_COLS = [
    "ticker",
    "side",
    "score_composite_last",
    "direction_pressure_last",
    "update_ts",
]


def _rolling_update(rolling: pd.DataFrame, ticker_source: pd.DataFrame, asof_ts: pd.Timestamp, keep_days: int) -> pd.DataFrame:
    r = rolling.copy()
    if r.empty:
        r = pd.DataFrame(columns=_ROLLING_COLS)
    for c in _ROLLING_COLS:
        if c not in r.columns:
            r[c] = ""
    r["ticker"] = r["ticker"].astype(str).str.upper().str.strip()

    now_txt = asof_ts.isoformat()
    u = ticker_source.copy()
    if u.empty:
        u = pd.DataFrame(columns=["ticker", "source"])
    if "source" not in u.columns:
        u["source"] = ""
    u["ticker"] = u["ticker"].astype(str).str.upper().str.strip()
    u = u[u["ticker"] != ""].drop_duplicates(subset=["ticker"], keep="first")

    for _, row in u.iterrows():
        t = str(row.get("ticker", ""))
        src = str(row.get("source", ""))
        m = r["ticker"].eq(t)
        if bool(m.any()):
            r.loc[m, "last_seen_ts"] = now_txt
            if src:
                r.loc[m, "source"] = src
        else:
            r = pd.concat(
                [
                    r,
                    pd.DataFrame(
                        [{"ticker": t, "last_seen_ts": now_txt, "source": src}],
                        columns=_ROLLING_COLS,
                    ),
                ],
                ignore_index=True,
            )

    cutoff = asof_ts - pd.Timedelta(days=max(1, int(keep_days)))
    seen_ts = pd.to_datetime(r["last_seen_ts"], errors="coerce")
    r = r[seen_ts >= cutoff].copy()
    r = r.sort_values(["last_seen_ts", "ticker"], ascending=[False, True], kind="mergesort")
    return r[_ROLLING_COLS]


def _choose_action(score_row: Dict[str, Any], is_active: bool, age_minutes: int) -> str:
    aligned = _safe_float(score_row.get("aligned_score"), 0.0)
    frag = _safe_float(score_row.get("fragility"), 0.0)
    agree = int(_safe_int(score_row.get("agreement"), 0))
    conf = int(_safe_int(score_row.get("confirm_pass"), 0))
    score_delta = _safe_float(score_row.get("score_composite_delta"), float("nan"))
    dp_delta = _safe_float(score_row.get("direction_pressure_delta"), float("nan"))
    acc = _safe_float(score_row.get("acceptance"), 0.0)
    rvol_acc = _safe_float(score_row.get("tod_rvol_accel_last"), 0.0)
    liq_dol = _safe_float(score_row.get("liquidity_dollar_bar_med20"), float("nan"))
    liq_vol = _safe_float(score_row.get("liquidity_bar_volume_med20"), float("nan"))
    liq_spread = _safe_float(score_row.get("liquidity_spread_proxy_med20"), float("nan"))
    spread_to_range = _safe_float(score_row.get("spread_to_range_med20"), float("nan"))
    liquid_ok = bool(
        np.isfinite(liq_dol) and liq_dol >= 20000
        and np.isfinite(liq_vol) and liq_vol >= 5000
        and np.isfinite(liq_spread) and liq_spread <= 0.02
        and (not np.isfinite(spread_to_range) or spread_to_range <= 1.25)
    )
    dp_delta_ok = (not np.isfinite(dp_delta)) or (dp_delta >= -0.05)

    stop_dist_pct = _safe_float(score_row.get("stop_dist_pct"), float("nan"))
    stop_breached = int(_safe_int(score_row.get("stop_breached"), 0))
    weakening_streak = int(_safe_int(score_row.get("weakening_streak"), 0))
    last_ret = _safe_float(score_row.get("last_ret"), float("nan"))

    # Hard stop logic comes first.
    if stop_breached == 1:
        return "EXIT_HARD" if is_active else "SKIP"

    # Require enough room to the stop for new entries.
    min_entry_stop_buffer = 0.0075
    near_stop = bool(np.isfinite(stop_dist_pct) and stop_dist_pct <= min_entry_stop_buffer)

    if not is_active:
        if near_stop:
            return "SKIP"
        side = str(score_row.get("side", "")).upper().strip()
        if side == "LONG":
            micro_pullback_ok = (not np.isfinite(last_ret)) or (last_ret <= 0.002)
        else:
            micro_pullback_ok = (not np.isfinite(last_ret)) or (last_ret >= -0.002)
        if (
            conf == 1
            and aligned > 0.30
            and frag < 1.00
            and np.isfinite(score_delta)
            and score_delta > 0
            and dp_delta_ok
            and liquid_ok
            and weakening_streak < 3
            and micro_pullback_ok
        ):
            return "ENTER"
        if aligned > 0 and liquid_ok:
            return "WATCH"
        return "SKIP"

    # Active position lifecycle
    if near_stop and (aligned < 0.15 or acc < 0.0):
        return "EXIT_HARD"
    if weakening_streak >= 3 and (aligned < 0.25 or acc < 0.10):
        return "EXIT_SOFT"
    if acc < -0.50 and _safe_float(score_row.get("direction_pressure"), 0.0) < -0.20 and rvol_acc > 0.30:
        return "EXIT_HARD"
    if aligned < -0.65 and agree == 1:
        return "EXIT_HARD"
    if aligned < 0 or frag > 1.10:
        return "EXIT_SOFT"
    if age_minutes >= 45 and aligned < 0.20:
        return "EXIT_TIME"
    return "HOLD"


# -----------------------------
# Engine
# -----------------------------

def run(args: argparse.Namespace) -> int:
    t0 = time.perf_counter()
    asof_ts = _now_ts(args.asof_ts)
    asof_date = asof_ts.strftime("%Y-%m-%d")

    out_dir = Path(args.orders_dir).expanduser().resolve()
    live_dir = Path(args.live_dir).expanduser().resolve()
    cache_root = Path(args.cache_dir).expanduser().resolve()

    state_dir = live_dir / "state"
    tape_dir = live_dir / "tape"
    reports_dir = live_dir / "reports"
    _ensure_dir(state_dir)
    _ensure_dir(tape_dir)
    _ensure_dir(reports_dir)
    _ensure_dir(cache_root)

    active_path = state_dir / "active_positions.csv"
    exits_path = state_dir / "recent_exits.csv"
    watch_path = state_dir / "watchlist_candidates.csv"
    rolling_path = state_dir / "rolling_tickers.csv"
    score_state_path = state_dir / "score_state.csv"
    tape_path = tape_dir / "decision_tape.csv"

    orders = _load_step7_orders(out_dir=out_dir, asof_date=asof_date)
    active = _read_csv(active_path, _ACTIVE_COLS)
    exits = _read_csv(exits_path, _EXIT_COLS)
    rolling = _read_csv(rolling_path, _ROLLING_COLS)
    score_state = _read_csv(score_state_path, _SCORE_STATE_COLS)

    # Universe: current orders + active + rolling(2d)
    order_universe = orders[["ticker", "source_tier"]].copy() if not orders.empty else pd.DataFrame(columns=["ticker", "source_tier"])
    if not order_universe.empty:
        order_universe["source"] = "step7_orders"
    active_universe = active[["ticker"]].copy() if not active.empty else pd.DataFrame(columns=["ticker"])
    if not active_universe.empty:
        active_universe["source"] = "active_positions"

    rolling = _rolling_update(
        rolling=rolling,
        ticker_source=pd.concat([order_universe[["ticker", "source"]] if not order_universe.empty else pd.DataFrame(columns=["ticker", "source"]), active_universe[["ticker", "source"]] if not active_universe.empty else pd.DataFrame(columns=["ticker", "source"])], ignore_index=True),
        asof_ts=asof_ts,
        keep_days=int(args.rolling_days),
    )
    _write_csv(rolling, rolling_path)

    universe = sorted(
        set(orders["ticker"].astype(str).str.upper().tolist() if not orders.empty else [])
        | set(active["ticker"].astype(str).str.upper().tolist() if not active.empty else [])
        | set(rolling["ticker"].astype(str).str.upper().tolist() if not rolling.empty else [])
    )

    if not universe:
        summary = {
            "asof_ts": asof_ts.isoformat(),
            "status": "no_universe",
            "orders_rows": int(len(orders)),
            "active_rows": int(len(active)),
            "rolling_rows": int(len(rolling)),
        }
        _write_json(summary, reports_dir / f"step7c_intraday_summary_{asof_date}.json")
        if args.verbose:
            print("[step7c] no tickers in universe")
        return 0

    bars5_map, fetch_errs_5m = _fetch_intraday_universe(
        tickers=universe,
        interval="5min",
        asof_ts=asof_ts,
        cache_root=cache_root,
        retain_days=int(args.retain_days),
        stale_minutes=int(args.stale_minutes_5m),
        workers=int(args.workers),
        use_vendor=not bool(args.cache_only),
    )

    bars15_map, fetch_errs_15m = _fetch_intraday_universe(
        tickers=universe,
        interval="15min",
        asof_ts=asof_ts,
        cache_root=cache_root,
        retain_days=int(args.retain_days),
        stale_minutes=int(args.stale_minutes_15m),
        workers=max(1, int(args.workers // 2) or 1),
        use_vendor=not bool(args.cache_only),
    )
    fetch_fail_5m = int(sum(1 for t in universe if bars5_map.get(t, pd.DataFrame()).empty))
    fetch_fail_15m = int(sum(1 for t in universe if bars15_map.get(t, pd.DataFrame()).empty))

    # Build side/context map from orders then active
    context_rows: List[Dict[str, Any]] = []
    if not orders.empty:
        for _, r in orders.iterrows():
            context_rows.append(
                {
                    "ticker": str(r.get("ticker", "")).upper().strip(),
                    "side": str(r.get("side", "")).upper().strip(),
                    "source_tier": str(r.get("source_tier", "")),
                    "qty": _safe_int(r.get("qty"), 0),
                    "entry_price": _safe_float(r.get("entry_price"), np.nan),
                    "stop_price": _safe_float(r.get("stop_price"), np.nan),
                    "order_rank": _safe_int(r.get("order_rank"), 9999),
                }
            )
    if not active.empty:
        for _, r in active.iterrows():
            context_rows.append(
                {
                    "ticker": str(r.get("ticker", "")).upper().strip(),
                    "side": str(r.get("side", "")).upper().strip(),
                    "source_tier": str(r.get("source_tier", "")),
                    "qty": _safe_int(r.get("qty"), 0),
                    "entry_price": _safe_float(r.get("entry_price"), np.nan),
                    "stop_price": _safe_float(r.get("stop_price"), np.nan),
                    "order_rank": _safe_int(r.get("order_rank"), 9999),
                }
            )

    ctx = pd.DataFrame(context_rows)
    if ctx.empty:
        # Default: if no side from orders, skip ticker.
        ctx = pd.DataFrame(columns=["ticker", "side", "source_tier", "qty", "entry_price", "stop_price", "order_rank"])
    ctx = ctx[(ctx["ticker"] != "") & (ctx["side"].isin(["LONG", "SHORT"]))]
    ctx = ctx.sort_values(["order_rank", "ticker"], ascending=[True, True], kind="mergesort")
    ctx = ctx.drop_duplicates(subset=["ticker", "side"], keep="first")

    score_rows: List[Dict[str, Any]] = []
    for _, r in ctx.iterrows():
        t = str(r["ticker"])
        s = str(r["side"])
        sc = _score_ticker(
            ticker=t,
            side=s,
            bars5=bars5_map.get(t, pd.DataFrame()),
            bars15=bars15_map.get(t, pd.DataFrame()),
            asof_ts=asof_ts,
            stale_minutes_5m=int(args.stale_minutes_5m),
            stale_minutes_15m=int(args.stale_minutes_15m),
        )
        sc.update(
            {
                "source_tier": str(r.get("source_tier", "")),
                "qty": _safe_int(r.get("qty"), 0),
                "entry_price": _safe_float(r.get("entry_price"), np.nan),
                "stop_price": _safe_float(r.get("stop_price"), np.nan),
                "order_rank": _safe_int(r.get("order_rank"), 9999),
            }
        )
        if not score_state.empty:
            prev_m = score_state["ticker"].astype(str).str.upper().eq(t) & score_state["side"].astype(str).str.upper().eq(s)
            if bool(prev_m.any()):
                prev = score_state[prev_m].iloc[-1]
                prev_score = _safe_float(prev.get("score_composite_last"), np.nan)
                prev_dp = _safe_float(prev.get("direction_pressure_last"), np.nan)
            else:
                prev_score = np.nan
                prev_dp = np.nan
        else:
            prev_score = np.nan
            prev_dp = np.nan

        raw_score = _safe_float(sc.get("score_composite"), np.nan)
        smooth_score = raw_score
        if np.isfinite(prev_score):
            smooth_score = 0.70 * raw_score + 0.30 * prev_score
        sc["score_composite_prev"] = prev_score
        sc["score_composite_delta"] = (raw_score - prev_score) if np.isfinite(prev_score) and np.isfinite(raw_score) else np.nan
        sc["score_composite_smooth"] = smooth_score
        sc["aligned_score_raw"] = _safe_float(sc.get("aligned_score"), np.nan)
        sc["aligned_score"] = _side_sign(s) * smooth_score if np.isfinite(smooth_score) else sc["aligned_score_raw"]
        dp = _safe_float(sc.get("direction_pressure"), np.nan)
        sc["direction_pressure_delta"] = (dp - prev_dp) if np.isfinite(dp) and np.isfinite(prev_dp) else np.nan
        score_rows.append(sc)

    scores = pd.DataFrame(score_rows)
    if scores.empty:
        summary = {
            "asof_ts": asof_ts.isoformat(),
            "status": "no_scores",
            "universe_count": len(universe),
            "ctx_rows": int(len(ctx)),
        }
        _write_json(summary, reports_dir / f"step7c_intraday_summary_{asof_date}.json")
        if args.verbose:
            print("[step7c] no score rows")
        return 0

    # Evaluate actions and transition state
    active_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
    if not active.empty:
        for _, r in active.iterrows():
            key = (str(r.get("ticker", "")).upper().strip(), str(r.get("side", "")).upper().strip())
            active_map[key] = r.to_dict()

    new_active_rows: List[Dict[str, Any]] = []
    exits_rows: List[Dict[str, Any]] = []
    watch_rows: List[Dict[str, Any]] = []
    tape_rows: List[Dict[str, Any]] = []

    for _, r in scores.sort_values(["source_tier", "order_rank", "ticker"], ascending=[True, True, True], kind="mergesort").iterrows():
        ticker = str(r.get("ticker", "")).upper().strip()
        side = str(r.get("side", "")).upper().strip()
        key = (ticker, side)
        pos = active_map.get(key)
        is_active = pos is not None
        age_minutes = 0
        if is_active:
            et = pd.to_datetime(pos.get("entry_ts"), errors="coerce")
            if pd.notna(et):
                age_minutes = max(0, int((asof_ts - et).total_seconds() // 60))

        state_label = str(r.get("state_label", ""))
        score_h = _safe_float(r.get("score_composite"), np.nan)

        # live mark for PnL from latest fresh 5m bar only
        b5 = bars5_map.get(ticker, pd.DataFrame())
        mark, mark_ts, mark_age_min, mark_is_fresh = _latest_mark_from_bars(
            bars=b5,
            asof_ts=asof_ts,
            max_age_minutes=int(args.market_max_age_minutes),
        )

        stop_px = _safe_float(r.get("stop_price"), np.nan)
        entry_px_ref = _safe_float(r.get("entry_price"), np.nan)
        stop_dist_pct = np.nan
        entry_dist_pct = np.nan
        stop_breached = 0
        if np.isfinite(mark) and mark > 0:
            if np.isfinite(stop_px) and stop_px > 0:
                if side == "LONG":
                    stop_dist_pct = (mark - stop_px) / mark
                    stop_breached = int(mark <= stop_px)
                else:
                    stop_dist_pct = (stop_px - mark) / mark
                    stop_breached = int(mark >= stop_px)
            if np.isfinite(entry_px_ref) and entry_px_ref > 0:
                if side == "LONG":
                    entry_dist_pct = (mark - entry_px_ref) / entry_px_ref
                else:
                    entry_dist_pct = (entry_px_ref - mark) / entry_px_ref

        row_dict = r.to_dict()
        row_dict.update(
            {
                "mark_price": mark,
                "stop_dist_pct": stop_dist_pct,
                "stop_breached": stop_breached,
                "entry_dist_pct": entry_dist_pct,
            }
        )
        action = _choose_action(row_dict, is_active=is_active, age_minutes=age_minutes)
        if mark_is_fresh != 1:
            # Never trade on stale mark snapshots.
            if is_active:
                action = "HOLD"
            else:
                action = "SKIP"
            stale_reason = "stale_market_mark"
            prev_reasons = str(r.get("reasons", "")).strip()
            if prev_reasons:
                r["reasons"] = f"{prev_reasons}, {stale_reason}"
            else:
                r["reasons"] = stale_reason
            state_label = "Stale market mark"

        if is_active and action.startswith("EXIT"):
            entry_px = _safe_float(pos.get("entry_price"), np.nan)
            qty = _safe_int(pos.get("qty"), 0)
            pnl_pct = np.nan
            if np.isfinite(entry_px) and entry_px > 0 and np.isfinite(mark) and mark > 0:
                if side == "LONG":
                    pnl_pct = (mark / entry_px) - 1.0
                else:
                    pnl_pct = (entry_px / mark) - 1.0
            exits_rows.append(
                {
                    "exit_ts": asof_ts.isoformat(),
                    "position_id": str(pos.get("position_id", "")),
                    "ticker": ticker,
                    "side": side,
                    "source_tier": str(pos.get("source_tier", "")),
                    "entry_ts": str(pos.get("entry_ts", "")),
                    "entry_price": entry_px,
                    "exit_price": mark,
                    "qty": qty,
                    "order_rank": _safe_int(pos.get("order_rank"), 9999),
                    "pnl_pct": pnl_pct,
                    "exit_reason": action,
                    "state_label": state_label,
                }
            )
            # do not carry position forward

        elif is_active:
            # HOLD/continue active
            p = dict(pos)
            p.update(
                {
                    "last_price": mark,
                    "last_price_ts": (mark_ts.isoformat() if mark_ts is not None else ""),
                    "last_price_age_min": mark_age_min,
                    "last_price_is_fresh": mark_is_fresh,
                    "last_score": score_h,
                    "last_state": state_label,
                    "last_action": action,
                    "age_minutes": age_minutes,
                    "update_ts": asof_ts.isoformat(),
                }
            )
            new_active_rows.append(p)

        else:
            # Not active
            if action == "ENTER":
                entry_px = _safe_float(r.get("entry_price"), np.nan)
                if not np.isfinite(entry_px) and np.isfinite(mark):
                    entry_px = mark
                new_active_rows.append(
                    {
                        "position_id": str(uuid.uuid4()),
                        "ticker": ticker,
                        "side": side,
                        "source_tier": str(r.get("source_tier", "")),
                        "entry_ts": asof_ts.isoformat(),
                        "entry_price": entry_px,
                        "stop_price": _safe_float(r.get("stop_price"), np.nan),
                        "qty": _safe_int(r.get("qty"), 0),
                        "order_rank": _safe_int(r.get("order_rank"), 9999),
                        "last_price": mark,
                        "last_price_ts": (mark_ts.isoformat() if mark_ts is not None else ""),
                        "last_price_age_min": mark_age_min,
                        "last_price_is_fresh": mark_is_fresh,
                        "last_score": score_h,
                        "last_state": state_label,
                        "last_action": action,
                        "age_minutes": 0,
                        "update_ts": asof_ts.isoformat(),
                    }
                )
            elif action == "WATCH":
                watch_rows.append(
                    {
                        "asof_ts": asof_ts.isoformat(),
                        "ticker": ticker,
                        "side": side,
                        "source_tier": str(r.get("source_tier", "")),
                        "qty": _safe_int(r.get("qty"), 0),
                        "entry_price": _safe_float(r.get("entry_price"), np.nan),
                        "stop_price": _safe_float(r.get("stop_price"), np.nan),
                        "order_rank": _safe_int(r.get("order_rank"), 9999),
                        "score_5m": _safe_float(r.get("score_5m"), np.nan),
                        "score_15m": _safe_float(r.get("score_15m"), np.nan),
                        "score_composite": _safe_float(r.get("score_composite"), np.nan),
                        "state_label": state_label,
                        "action": action,
                        "confirm_mode": str(r.get("confirm_mode", "")),
                        "confirm_pass": _safe_int(r.get("confirm_pass"), 0),
                        "agreement": _safe_int(r.get("agreement"), 0),
                        "reasons": str(r.get("reasons", "")),
                    }
                )

        tape_rows.append(
            {
                "asof_ts": asof_ts.isoformat(),
                "ticker": ticker,
                "side": side,
                "source_tier": str(r.get("source_tier", "")),
                "entry_price": _safe_float(r.get("entry_price"), np.nan),
                "stop_price": _safe_float(r.get("stop_price"), np.nan),
                "mark_price": mark,
                "mark_ts": (mark_ts.isoformat() if mark_ts is not None else ""),
                "mark_age_min": mark_age_min,
                "mark_is_fresh": mark_is_fresh,
                "stop_dist_pct": stop_dist_pct,
                "stop_breached": stop_breached,
                "entry_dist_pct": entry_dist_pct,
                "qty": _safe_int(r.get("qty"), 0),
                "order_rank": _safe_int(r.get("order_rank"), 9999),
                "score_5m": _safe_float(r.get("score_5m"), np.nan),
                "score_15m": _safe_float(r.get("score_15m"), np.nan),
                "score_composite": _safe_float(r.get("score_composite"), np.nan),
                "score_composite_prev": _safe_float(r.get("score_composite_prev"), np.nan),
                "score_composite_delta": _safe_float(r.get("score_composite_delta"), np.nan),
                "score_composite_smooth": _safe_float(r.get("score_composite_smooth"), np.nan),
                "aligned_score": _safe_float(r.get("aligned_score"), np.nan),
                "aligned_score_raw": _safe_float(r.get("aligned_score_raw"), np.nan),
                "direction_pressure": _safe_float(r.get("direction_pressure"), np.nan),
                "direction_pressure_delta": _safe_float(r.get("direction_pressure_delta"), np.nan),
                "weakening_streak": _safe_int(r.get("weakening_streak"), 0),
                "last_ret": _safe_float(r.get("last_ret"), np.nan),
                "spread_to_range_med20": _safe_float(r.get("spread_to_range_med20"), np.nan),
                "acceptance": _safe_float(r.get("acceptance"), np.nan),
                "fragility": _safe_float(r.get("fragility"), np.nan),
                "confidence": _safe_float(r.get("confidence"), np.nan),
                "agreement": _safe_int(r.get("agreement"), 0),
                "confirm_mode": str(r.get("confirm_mode", "")),
                "confirm_pass": _safe_int(r.get("confirm_pass"), 0),
                "state_label": state_label,
                "action": action,
                "reasons": str(r.get("reasons", "")),
            }
        )

    # Persist state files
    new_active = pd.DataFrame(new_active_rows, columns=_ACTIVE_COLS)
    new_active = new_active.sort_values(["source_tier", "order_rank", "ticker"], ascending=[True, True, True], kind="mergesort") if not new_active.empty else new_active
    _write_csv(new_active, active_path)

    exits_delta = pd.DataFrame(exits_rows, columns=_EXIT_COLS)
    if not exits_delta.empty:
        _append_csv(exits_delta, exits_path)

    watch_df = pd.DataFrame(watch_rows, columns=_WATCH_COLS)
    if not watch_df.empty:
        watch_df = watch_df.sort_values(["source_tier", "order_rank", "ticker"], ascending=[True, True, True], kind="mergesort")
        watch_df = watch_df.head(max(0, int(args.max_watch)))
    _write_csv(watch_df, watch_path)

    tape_df = pd.DataFrame(tape_rows, columns=_TAPE_COLS)
    _append_csv(tape_df, tape_path)
    action_counts = (
        tape_df["action"].value_counts(dropna=False).to_dict()
        if not tape_df.empty and "action" in tape_df.columns
        else {}
    )
    insuff_rows = int(
        tape_df["reasons"].astype(str).str.contains("insufficient_", na=False).sum()
        if not tape_df.empty and "reasons" in tape_df.columns
        else 0
    )

    summary = {
        "asof_ts": asof_ts.isoformat(),
        "asof_date": asof_date,
        "universe_count": int(len(universe)),
        "orders_count": int(len(orders)),
        "active_before": int(len(active)),
        "active_after": int(len(new_active)),
        "new_entries": int(sum(1 for r in tape_rows if r.get("action") == "ENTER")),
        "new_exits": int(len(exits_rows)),
        "watch_count": int(len(watch_df)),
        "cache_only": bool(args.cache_only),
        "workers": int(args.workers),
        "retain_days": int(args.retain_days),
        "runtime_seconds": round(float(time.perf_counter() - t0), 3),
        "fetch_fail_5m": fetch_fail_5m,
        "fetch_fail_15m": fetch_fail_15m,
        "fetch_error_count_5m": int(len(fetch_errs_5m)),
        "fetch_error_count_15m": int(len(fetch_errs_15m)),
        "fetch_errors_5m": {str(k): str(v) for k, v in sorted(fetch_errs_5m.items())},
        "fetch_errors_15m": {str(k): str(v) for k, v in sorted(fetch_errs_15m.items())},
        "insufficient_data_rows": insuff_rows,
        "action_counts": action_counts,
        "stale_mark_rows": int(
            (tape_df["mark_is_fresh"] == 0).sum()
            if not tape_df.empty and "mark_is_fresh" in tape_df.columns
            else 0
        ),
    }
    _write_json(summary, reports_dir / f"step7c_intraday_summary_{asof_date}.json")

    # Persist rolling score state for delta/smoothing on next run.
    score_state_rows: List[Dict[str, Any]] = []
    for _, r in scores.iterrows():
        score_state_rows.append(
            {
                "ticker": str(r.get("ticker", "")).upper().strip(),
                "side": str(r.get("side", "")).upper().strip(),
                "score_composite_last": _safe_float(r.get("score_composite_smooth"), np.nan),
                "direction_pressure_last": _safe_float(r.get("direction_pressure"), np.nan),
                "update_ts": asof_ts.isoformat(),
            }
        )
    score_state_df = pd.DataFrame(score_state_rows, columns=_SCORE_STATE_COLS)
    if not score_state_df.empty:
        score_state_df = score_state_df.sort_values(["ticker", "side"], ascending=[True, True], kind="mergesort")
        score_state_df = score_state_df.drop_duplicates(subset=["ticker", "side"], keep="last")
    _write_csv(score_state_df, score_state_path)

    if args.verbose:
        print(
            f"[step7c] asof={asof_ts} universe={len(universe)} orders={len(orders)} "
            f"active_before={len(active)} active_after={len(new_active)} entries={summary['new_entries']} exits={summary['new_exits']} watch={len(watch_df)}"
        )
        if fetch_errs_5m:
            print(f"[step7c] fetch_errors_5m={fetch_errs_5m}")
        if fetch_errs_15m:
            print(f"[step7c] fetch_errors_15m={fetch_errs_15m}")

    return 0


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Legacy Step7c intraday execution engine")
    ap.add_argument("--orders-dir", default="HoneyDew-Legacy/data/outputs", help="Directory containing step7_orders_* CSV files.")
    ap.add_argument("--live-dir", default="HoneyDew-Legacy/data/live/step7c", help="Output live state directory for step7c.")
    ap.add_argument("--cache-dir", default="HoneyDew-Legacy/data/live/step7c/cache/intraday", help="Local intraday cache root.")
    ap.add_argument("--asof-ts", default="", help="As-of timestamp (YYYY-MM-DD HH:MM[:SS]); default now.")
    ap.add_argument("--workers", type=int, default=int(os.getenv("LEGACY_STEP7C_WORKERS", "3") or "3"))
    ap.add_argument("--retain-days", type=int, default=30, help="Retain intraday cache horizon in days.")
    ap.add_argument("--rolling-days", type=int, default=2, help="Rolling ticker universe retention (days).")
    ap.add_argument("--stale-minutes-5m", type=int, default=10)
    ap.add_argument("--stale-minutes-15m", type=int, default=20)
    ap.add_argument("--market-max-age-minutes", type=int, default=5, help="Latest acceptable age for mark price.")
    ap.add_argument("--max-watch", type=int, default=20)
    ap.add_argument("--cache-only", action="store_true", help="Do not call vendor; read local cache only.")
    ap.add_argument("--verbose", action="store_true")
    return ap


def main() -> int:
    args = _build_parser().parse_args()
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
