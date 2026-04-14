#!/usr/bin/env python3
"""Legacy Step7c intraday fast engine (v2).

Purpose:
- Keep HoneyDew side as the directional prior (LONG/SHORT from Step7 orders).
- Use simple 5m turn-detection with optional lightweight 15m confirmation.
- Protect against stale marks and stop breaches.
- Emit compact state files for legacy intraday email/reporting.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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
        return int(pd.to_numeric(x, errors="coerce"))
    except Exception:
        return int(default)


def _ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def _bootstrap_env_from_repo_dotenv() -> None:
    """Load API keys from repo .env if caller shell didn't source it."""
    if str(os.environ.get("ALPHA_VANTAGE_API_KEY", "")).strip() or str(os.environ.get("ALPHAVANTAGE_API_KEY", "")).strip():
        return
    env_path = ROOT_DIR / ".env"
    if not env_path.exists():
        return
    try:
        for raw in env_path.read_text(encoding="utf-8").splitlines():
            line = str(raw).strip()
            if (not line) or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export "):].strip()
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            key = str(k).strip()
            if not key:
                continue
            val = str(v).strip().strip('"').strip("'")
            if key not in os.environ or (not str(os.environ.get(key, "")).strip()):
                os.environ[key] = val
    except Exception:
        return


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


def _rolling_lin_slope(series: pd.Series, window: int = 6) -> pd.Series:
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


def _last_valid(series: pd.Series, default: float = float("nan")) -> float:
    s = pd.to_numeric(series, errors="coerce").dropna()
    if s.empty:
        return float(default)
    return float(s.iloc[-1])


def _side_sign(side: str) -> float:
    return 1.0 if str(side).upper().strip() == "LONG" else -1.0


def _latest_mark_from_bars(
    bars: pd.DataFrame,
    asof_ts: pd.Timestamp,
    max_age_minutes: int,
) -> Tuple[float, Optional[pd.Timestamp], float, int]:
    if bars is None or bars.empty:
        return (float("nan"), None, float("nan"), 0)
    z = bars.sort_values("ts").copy()
    z["ts"] = pd.to_datetime(z["ts"], errors="coerce")
    z = z[z["ts"].notna()]
    z = z[z["ts"] <= asof_ts]
    if z.empty:
        return (float("nan"), None, float("nan"), 0)
    z_mark = z
    if "volume" in z_mark.columns:
        zv = pd.to_numeric(z_mark["volume"], errors="coerce")
        z_nz = z_mark[zv > 0].copy()
        if not z_nz.empty:
            z_mark = z_nz
    last = z_mark.iloc[-1]
    ts = pd.Timestamp(last["ts"])
    px = _safe_float(last.get("close"), float("nan"))
    age_min = float((asof_ts - ts).total_seconds() / 60.0)
    is_fresh = int(np.isfinite(age_min) and age_min >= 0 and age_min <= max(1, int(max_age_minutes)))
    if not is_fresh:
        return (float("nan"), ts, age_min, 0)
    return (px, ts, age_min, 1)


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
        return pd.DataFrame(columns=["ticker", "side", "qty", "entry_price", "stop_price", "order_rank", "source_tier", "source_file"])

    x = pd.concat(rows, ignore_index=True)
    side_map = {"BUY": "LONG", "SELL_SHORT": "SHORT", "SELL": "SHORT"}
    x["side"] = x.get("side", "").astype(str).str.upper().map(side_map).fillna(x.get("side", "").astype(str).str.upper())
    x["ticker"] = x.get("ticker", "").astype(str).str.upper().str.strip()
    for c in ["qty", "entry_price", "stop_price", "order_rank"]:
        x[c] = pd.to_numeric(x.get(c), errors="coerce")
    x = x[(x["ticker"] != "") & (x["side"].isin(["LONG", "SHORT"]))]
    x = x.sort_values(["source_tier", "order_rank", "ticker"], ascending=[True, True, True], kind="mergesort")
    x = x.drop_duplicates(subset=["ticker", "side", "source_tier"], keep="first").reset_index(drop=True)
    return x[["ticker", "side", "qty", "entry_price", "stop_price", "order_rank", "source_tier", "source_file"]]


def _expand_side_spec(side_spec: Any, fallback: str = "LONG") -> List[str]:
    s = str(side_spec).upper().strip()
    if s in {"LONG", "L"}:
        return ["LONG"]
    if s in {"SHORT", "S"}:
        return ["SHORT"]
    if s in {"BOTH", "ALL", "LS", "LONGSHORT", "LONG_SHORT", "LONG+SHORT"}:
        return ["LONG", "SHORT"]
    fb = str(fallback).upper().strip()
    if fb in {"LONG", "SHORT", "BOTH"}:
        if fb == "BOTH":
            return ["LONG", "SHORT"]
        return [fb]
    return ["LONG"]


def _parse_manual_ticker_token(token: str) -> Tuple[str, str]:
    x = str(token).strip()
    if not x:
        return "", ""
    for sep in (":", "|", "/"):
        if sep in x:
            left, right = x.split(sep, 1)
            return str(left).upper().strip(), str(right).upper().strip()
    return str(x).upper().strip(), ""


def _collect_manual_ticker_lines(raw_text: str) -> List[Tuple[str, str]]:
    rows: List[Tuple[str, str]] = []
    for raw in str(raw_text).splitlines():
        line = str(raw).split("#", 1)[0].strip()
        if not line:
            continue
        if (":" in line) or ("|" in line) or ("/" in line):
            rows.append(_parse_manual_ticker_token(line))
            continue
        csv_parts = [p.strip() for p in line.split(",") if p.strip()]
        if len(csv_parts) == 2:
            rows.append((str(csv_parts[0]).upper().strip(), str(csv_parts[1]).upper().strip()))
            continue
        for token in re.split(r"[\s,;]+", line):
            t = str(token).strip()
            if t:
                rows.append(_parse_manual_ticker_token(t))
    return rows


def _load_manual_ticker_overlay(
    inline_tokens: str,
    manual_file: Path,
) -> pd.DataFrame:
    pairs: List[Tuple[str, str]] = []

    if str(inline_tokens).strip():
        for token in re.split(r"[\s,;]+", str(inline_tokens).strip()):
            t = str(token).strip()
            if t:
                pairs.append(_parse_manual_ticker_token(t))

    if manual_file.exists() and manual_file.is_file():
        try:
            if manual_file.suffix.lower() == ".csv":
                d = pd.read_csv(manual_file)
                if not d.empty:
                    cols = {str(c).strip().lower(): str(c) for c in d.columns}
                    if "ticker" in cols:
                        tcol = cols["ticker"]
                        scol = cols.get("side")
                        for _, r in d.iterrows():
                            tk = str(r.get(tcol, "")).upper().strip()
                            sd = str(r.get(scol, "")).upper().strip() if scol else ""
                            if tk:
                                pairs.append((tk, sd))
                    else:
                        # Headerless CSV support: include first row as data.
                        d2 = pd.read_csv(manual_file, header=None, names=["ticker", "side"], dtype=str)
                        if not d2.empty:
                            for _, r in d2.iterrows():
                                tk = str(r.get("ticker", "")).upper().strip()
                                sd = str(r.get("side", "")).upper().strip()
                                if tk and tk != "NAN":
                                    pairs.append((tk, sd if sd != "NAN" else ""))
                        else:
                            text_blob = "\n".join(d.astype(str).agg(",".join, axis=1).tolist())
                            pairs.extend(_collect_manual_ticker_lines(text_blob))
            else:
                pairs.extend(_collect_manual_ticker_lines(manual_file.read_text(encoding="utf-8")))
        except Exception:
            pass

    out_rows: List[Dict[str, str]] = []
    for tk, sd in pairs:
        ticker = str(tk).upper().strip()
        if not ticker:
            continue
        out_rows.append({"ticker": ticker, "side_spec": str(sd).upper().strip()})

    if not out_rows:
        return pd.DataFrame(columns=["ticker", "side_spec"])

    x = pd.DataFrame(out_rows, columns=["ticker", "side_spec"])
    x = x[x["ticker"] != ""].drop_duplicates(subset=["ticker", "side_spec"], keep="first").reset_index(drop=True)
    return x


def _resolve_manual_context(
    manual_overlay: pd.DataFrame,
    side_hint_map: Dict[str, List[str]],
    default_side: str,
) -> pd.DataFrame:
    if manual_overlay is None or manual_overlay.empty:
        return pd.DataFrame(columns=["ticker", "side", "source_tier", "qty", "entry_price", "stop_price", "order_rank"])

    rows: List[Dict[str, Any]] = []
    rank_seed = 20000
    for i, r in manual_overlay.iterrows():
        ticker = str(r.get("ticker", "")).upper().strip()
        if not ticker:
            continue
        side_spec = str(r.get("side_spec", "")).upper().strip()
        if side_spec:
            sides = _expand_side_spec(side_spec, fallback=default_side)
        else:
            hinted = side_hint_map.get(ticker, [])
            sides = hinted if hinted else _expand_side_spec(default_side, fallback="LONG")
        for side in sides:
            rows.append(
                {
                    "ticker": ticker,
                    "side": side,
                    "source_tier": "MANUAL",
                    "qty": 0,
                    "entry_price": np.nan,
                    "stop_price": np.nan,
                    "order_rank": rank_seed + i,
                }
            )

    if not rows:
        return pd.DataFrame(columns=["ticker", "side", "source_tier", "qty", "entry_price", "stop_price", "order_rank"])

    out = pd.DataFrame(rows, columns=["ticker", "side", "source_tier", "qty", "entry_price", "stop_price", "order_rank"])
    out = out[(out["ticker"] != "") & (out["side"].isin(["LONG", "SHORT"]))]
    out = out.drop_duplicates(subset=["ticker", "side"], keep="first").reset_index(drop=True)
    return out


def _cache_path(cache_root: Path, interval: str, ticker: str) -> Path:
    return cache_root / interval / f"{ticker}.parquet"


def _normalize_intraday(df: pd.DataFrame, ticker: str) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=["ticker", "ts", "open", "high", "low", "close", "volume"])
    d = df.copy()
    d.columns = [str(c).strip().lower() for c in d.columns]
    # yfinance responses can occasionally surface duplicate columns after reset/flatten.
    # Keep first occurrence to ensure scalar Series access downstream.
    d = d.loc[:, ~pd.Index(d.columns).duplicated(keep="first")]
    if "ts" not in d.columns:
        d = d.reset_index().rename(columns={"index": "ts"})
        d = d.loc[:, ~pd.Index(d.columns).duplicated(keep="first")]
    if "ts" in d.columns and isinstance(d["ts"], pd.DataFrame):
        d["ts"] = d["ts"].iloc[:, 0]
    d["ts"] = pd.to_datetime(d["ts"], errors="coerce")
    # Preserve local market-time semantics:
    # - If tz-aware (e.g. Yahoo UTC), convert to market tz then drop tz.
    # - If tz-naive (typical AV), keep as-is.
    market_tz = str(os.environ.get("QM_MARKET_TZ", "America/New_York")).strip() or "America/New_York"
    try:
        if hasattr(d["ts"].dt, "tz") and d["ts"].dt.tz is not None:
            d["ts"] = d["ts"].dt.tz_convert(market_tz).dt.tz_localize(None)
    except Exception:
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
    empty = pd.DataFrame(columns=["ticker", "ts", "open", "high", "low", "close", "volume"])
    if yf is None:
        return empty, "yahoo_unavailable"
    yf_interval = "15m" if str(interval).strip().lower().startswith("15") else "5m"
    start_ts = pd.Timestamp(asof_ts) - pd.Timedelta(days=max(7, int(retain_days)))
    end_ts = pd.Timestamp(asof_ts) + pd.Timedelta(days=1)
    # yfinance is sensitive to ISO timestamps with T/microseconds in some versions.
    start_arg = start_ts.strftime("%Y-%m-%d")
    end_arg = end_ts.strftime("%Y-%m-%d")
    try:
        raw = yf.download(
            str(ticker).upper().strip(),
            start=start_arg,
            end=end_arg,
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


def _provider_order(raw: str = "") -> List[str]:
    src = str(raw).strip()
    if not src:
        src = str(
            os.environ.get(
                "LEGACY_STEP7C_INTRADAY_PROVIDERS",
                os.environ.get("QM_INTRADAY_PROVIDERS", "alphavantage,yahoo"),
            )
        ).strip()
    out: List[str] = []
    for tok in src.replace(";", ",").split(","):
        p = str(tok).strip().lower()
        if p in {"yahoo", "alphavantage"} and p not in out:
            out.append(p)
    if not out:
        out = ["yahoo", "alphavantage"]
    return out


def _merge_bars(base: pd.DataFrame, add: pd.DataFrame) -> pd.DataFrame:
    if add is None or add.empty:
        return base.copy() if base is not None else pd.DataFrame(columns=["ticker", "ts", "open", "high", "low", "close", "volume"])
    if base is None or base.empty:
        return add.copy().sort_values("ts").drop_duplicates(subset=["ticker", "ts"], keep="last")
    got = pd.concat([base, add], ignore_index=True)
    got = got.drop_duplicates(subset=["ticker", "ts"], keep="last").sort_values("ts")
    return got


def _bars_fingerprint(df: pd.DataFrame, tail_n: int = 96) -> str:
    if df is None or df.empty:
        return ""
    z = df.copy()
    if "ts" not in z.columns:
        return ""
    z["ts"] = pd.to_datetime(z["ts"], errors="coerce")
    z["close"] = pd.to_numeric(z.get("close"), errors="coerce")
    z["volume"] = pd.to_numeric(z.get("volume"), errors="coerce")
    z = z.dropna(subset=["ts", "close"]).sort_values("ts").tail(max(16, int(tail_n)))
    if z.empty:
        return ""
    ts = z["ts"].dt.strftime("%Y-%m-%d %H:%M").fillna("")
    cl = z["close"].round(6).astype(str)
    vol = z["volume"].fillna(-1).round(0).astype(int).astype(str)
    payload = "|".join((ts + "@" + cl + "@" + vol).tolist())
    if not payload:
        return ""
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def _find_duplicate_series_groups(
    bars_map: Dict[str, pd.DataFrame],
    tail_n: int = 96,
    min_bars: int = 16,
    asof_ts: Optional[pd.Timestamp] = None,
) -> List[List[str]]:
    groups: Dict[str, List[str]] = {}
    for tk, df in bars_map.items():
        z = df.copy() if df is not None else pd.DataFrame()
        if z is None or z.empty:
            continue
        if asof_ts is not None and "ts" in z.columns:
            z["ts"] = pd.to_datetime(z["ts"], errors="coerce")
            z = z[z["ts"].notna() & (z["ts"] <= asof_ts)]
        if z is None or z.empty or len(z) < max(1, int(min_bars)):
            continue
        fp = _bars_fingerprint(z, tail_n=int(tail_n))
        if fp:
            groups.setdefault(fp, []).append(str(tk).upper().strip())
    out: List[List[str]] = []
    for vals in groups.values():
        uniq = sorted({v for v in vals if v})
        if len(uniq) > 1:
            out.append(uniq)
    return out


def _provider_last_ts_status(provider: str, bars: pd.DataFrame, fresh_limit: pd.Timestamp) -> str:
    p = str(provider).strip().lower()
    key = "av" if p == "alphavantage" else "yahoo"
    if bars is None or bars.empty:
        return f"{key}_empty_response"
    last_ts = pd.to_datetime(bars["ts"], errors="coerce").max()
    if pd.isna(last_ts):
        return f"{key}_stale_no_ts"
    if pd.Timestamp(last_ts) < fresh_limit:
        return f"{key}_stale_last_ts:{pd.Timestamp(last_ts).isoformat()}"
    return f"{key}_fresh_last_ts:{pd.Timestamp(last_ts).isoformat()}"


def _resample_15m_from_5m(bars5: pd.DataFrame, asof_ts: pd.Timestamp, ticker: str = "") -> pd.DataFrame:
    empty = pd.DataFrame(columns=["ticker", "ts", "open", "high", "low", "close", "volume"])
    if bars5 is None or bars5.empty:
        return empty
    d = bars5.copy()
    d["ts"] = pd.to_datetime(d["ts"], errors="coerce")
    d = d[d["ts"].notna()]
    d = d[d["ts"] <= asof_ts]
    if d.empty:
        return empty
    for c in ["open", "high", "low", "close", "volume"]:
        d[c] = pd.to_numeric(d[c], errors="coerce")
    d = d.dropna(subset=["ts", "close"]).sort_values("ts")
    if d.empty:
        return empty
    x = (
        d.set_index("ts")[["open", "high", "low", "close", "volume"]]
        .resample("15min", label="right", closed="right")
        .agg(
            {
                "open": "first",
                "high": "max",
                "low": "min",
                "close": "last",
                "volume": "sum",
            }
        )
        .dropna(subset=["close"])
        .reset_index()
    )
    if x.empty:
        return empty
    x["ticker"] = str(ticker).upper().strip()
    return x[["ticker", "ts", "open", "high", "low", "close", "volume"]]


def _shift_naive_utc_if_needed(df: pd.DataFrame, asof_ts: pd.Timestamp) -> pd.DataFrame:
    """
    AV can occasionally come as naive UTC-like timestamps. If we compare those
    directly to local asof_ts, same-day bars can be filtered out as "future",
    leaving only prior-day bars. Detect and shift to market-local when needed.
    """
    if df is None or df.empty or "ts" not in df.columns:
        return df
    d = df.copy()
    ts = pd.to_datetime(d["ts"], errors="coerce")
    if ts.isna().all():
        return d
    # Already tz-aware -> handled elsewhere.
    try:
        if hasattr(ts.dt, "tz") and ts.dt.tz is not None:
            return d
    except Exception:
        return d

    max_ts = pd.to_datetime(ts, errors="coerce").max()
    if pd.isna(max_ts):
        return d
    ahead_min = float((pd.Timestamp(max_ts) - pd.Timestamp(asof_ts)).total_seconds() / 60.0)
    # If naive timestamps are materially ahead of asof by a few hours, treat as UTC.
    if 30.0 < ahead_min <= 8.0 * 60.0:
        market_tz = str(os.environ.get("QM_MARKET_TZ", "America/New_York")).strip() or "America/New_York"
        try:
            d["ts"] = (
                pd.to_datetime(d["ts"], errors="coerce")
                .dt.tz_localize("UTC")
                .dt.tz_convert(market_tz)
                .dt.tz_localize(None)
            )
        except Exception:
            return d
    return d


def _refresh_intraday_one(
    ticker: str,
    interval: str,
    asof_ts: pd.Timestamp,
    cache_root: Path,
    retain_days: int,
    stale_minutes: int,
    use_vendor: bool,
    providers: List[str],
    force_vendor: bool = False,
) -> Tuple[pd.DataFrame, str]:
    cache_path = _cache_path(cache_root, interval, ticker)
    _ensure_dir(cache_path.parent)

    cached = _load_cached_intraday(cache_path)
    cached = _shift_naive_utc_if_needed(cached, asof_ts=asof_ts)
    last_ts = pd.to_datetime(cached["ts"], errors="coerce").max() if not cached.empty else pd.NaT
    fresh_limit = asof_ts - pd.Timedelta(minutes=max(1, int(stale_minutes)))
    is_fresh = bool(pd.notna(last_ts) and pd.Timestamp(last_ts) >= fresh_limit)

    got = cached.copy()
    fetch_error = ""
    if use_vendor and ((not is_fresh) or bool(force_vendor)):
        statuses: List[str] = []
        for provider in providers:
            provider_key = str(provider).strip().lower()
            if provider_key == "alphavantage":
                try:
                    raw = fetch_intraday(ticker, interval=interval, outputsize="full")
                    vend = _normalize_intraday(raw, ticker=ticker)
                    vend = _shift_naive_utc_if_needed(vend, asof_ts=asof_ts)
                    statuses.append(_provider_last_ts_status("alphavantage", vend, fresh_limit))
                except Exception as exc:
                    msg = str(exc).replace("\n", " ").replace(",", ";").strip()
                    if len(msg) > 120:
                        msg = msg[:120]
                    statuses.append(f"av_fetch_failed:{type(exc).__name__}:{msg}")
                    vend = pd.DataFrame(columns=["ticker", "ts", "open", "high", "low", "close", "volume"])
            elif provider_key == "yahoo":
                vend, y_status = _fetch_intraday_yahoo(ticker=ticker, interval=interval, asof_ts=asof_ts, retain_days=retain_days)
                vend = _shift_naive_utc_if_needed(vend, asof_ts=asof_ts)
                status = _provider_last_ts_status("yahoo", vend, fresh_limit) if vend is not None and not vend.empty else y_status
                statuses.append(str(status or "yahoo_empty_response"))
            else:
                continue

            got = _merge_bars(got, vend)
            last_ts_post = pd.to_datetime(got["ts"], errors="coerce").max() if not got.empty else pd.NaT
            is_fresh_post = bool(pd.notna(last_ts_post) and pd.Timestamp(last_ts_post) >= fresh_limit)
            if is_fresh_post:
                non_fresh = [s for s in statuses[:-1] if ("stale" in str(s).lower() or "failed" in str(s).lower() or "empty" in str(s).lower())]
                fetch_error = ";".join(non_fresh) if non_fresh else ""
                break

        if (not fetch_error) and statuses:
            all_status = ";".join([s for s in statuses if str(s).strip()])
            if any(("stale" in s.lower() or "failed" in s.lower() or "empty" in s.lower()) for s in statuses):
                fetch_error = all_status or "vendor_stale_no_fallback"
    elif (not use_vendor) and (not is_fresh):
        fetch_error = "vendor_disabled_stale_cache"

    if got.empty:
        return got, fetch_error

    floor_ts = asof_ts - pd.Timedelta(days=max(7, int(retain_days)))
    got = got[(got["ts"] >= floor_ts) & (got["ts"] <= asof_ts)].copy()
    got = got.sort_values("ts").drop_duplicates(subset=["ticker", "ts"], keep="last")

    try:
        got.to_parquet(cache_path, index=False)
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
    providers: List[str],
) -> Tuple[Dict[str, pd.DataFrame], Dict[str, str]]:
    out: Dict[str, pd.DataFrame] = {}
    errs: Dict[str, str] = {}
    if not tickers:
        return out, errs
    with ThreadPoolExecutor(max_workers=max(1, int(workers))) as ex:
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
                providers=providers,
                force_vendor=False,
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


def _fast_state(
    side: str,
    price_slope: float,
    price_slope_delta: float,
    rsi_slope: float,
    rvol_slope: float,
    compression: bool,
    last_ret: float,
) -> str:
    s = _side_sign(side)
    p = s * _safe_float(price_slope, 0.0)
    pdlt = s * _safe_float(price_slope_delta, 0.0)
    r = s * _safe_float(rsi_slope, 0.0)
    # Participation should expand in both directions; keep RVOL as magnitude.
    v = _safe_float(rvol_slope, 0.0)
    b = s * _safe_float(last_ret, 0.0)

    if p < -0.0008 and r < -0.20:
        return "FALLING"
    if p < 0 and pdlt > 0 and r > -0.30 and v > -0.30:
        return "SLOWING"
    if abs(p) <= 0.0008 and r >= -0.15 and bool(compression):
        return "STABILIZED"
    if r > 0.05 and v > 0.00 and pdlt > 0 and (bool(compression) or b > 0):
        return "TURNING"
    if p < -0.0012 and r < -0.25 and v > 0.20:
        return "FAILED"
    return "UNSET"


def _state_speed_labels(
    side: str,
    state: str,
    price_slope: float,
    price_slope_delta: float,
    rsi_slope: float,
    rvol_slope: float,
) -> Tuple[str, str, float]:
    s = _side_sign(side)
    ap = s * _safe_float(price_slope, 0.0)
    apd = s * _safe_float(price_slope_delta, 0.0)
    ars = s * _safe_float(rsi_slope, 0.0)
    vs = _safe_float(rvol_slope, 0.0)

    speed_score = float(0.45 * np.tanh(220.0 * apd) + 0.35 * np.tanh(ars / 3.0) + 0.20 * np.tanh(vs / 2.0))
    if speed_score >= 0.45:
        speed_label = "Fast Favorable"
    elif speed_score >= 0.15:
        speed_label = "Favorable"
    elif speed_score > -0.15:
        speed_label = "Neutral"
    elif speed_score > -0.45:
        speed_label = "Adverse"
    else:
        speed_label = "Fast Adverse"

    if state == "TURNING":
        state_text = "Directional Turn Building"
    elif state == "STABILIZED":
        state_text = "Base Stabilizing"
    elif state == "SLOWING":
        state_text = "Counter-Move Losing Speed"
    elif state == "FALLING":
        state_text = "Pressure Against Setup"
    elif state == "FAILED":
        state_text = "Setup Failure Risk"
    elif state == "NO_BARS_5M":
        state_text = "No Intraday Bars"
    else:
        state_text = "Mixed/Unclear"

    return state_text, speed_label, speed_score


def _score_ticker_fast(
    ticker: str,
    side: str,
    bars5: pd.DataFrame,
    bars15: pd.DataFrame,
    asof_ts: pd.Timestamp,
    stale_minutes_5m: int,
    stale_minutes_15m: int,
    use_15m_confirm: bool,
) -> Dict[str, Any]:
    mark, mark_ts, mark_age_min, mark_is_fresh = _latest_mark_from_bars(
        bars=bars5,
        asof_ts=asof_ts,
        max_age_minutes=int(stale_minutes_5m),
    )
    if bars5 is None or bars5.empty:
        state_text, speed_label, speed_score = _state_speed_labels(
            side=side,
            state="NO_BARS_5M",
            price_slope=np.nan,
            price_slope_delta=np.nan,
            rsi_slope=np.nan,
            rvol_slope=np.nan,
        )
        return {
            "ticker": ticker,
            "side": side,
            "state_label": "NO_BARS_5M",
            "state_text": state_text,
            "speed_label": speed_label,
            "speed_score": speed_score,
            "action_hint": "SKIP",
            "score_5m": np.nan,
            "score_15m": np.nan,
            "score_composite": np.nan,
            "confirm_pass": 0,
            "confirm_mode": "none",
            "agreement": 0,
            "reasons": "no_5m_bars",
            "mark_price": mark,
            "mark_ts": mark_ts,
            "mark_age_min": mark_age_min,
            "mark_is_fresh": mark_is_fresh,
            "price_slope": np.nan,
            "price_slope_delta": np.nan,
            "rsi14": np.nan,
            "rsi_slope": np.nan,
            "rvol": np.nan,
            "rvol_slope": np.nan,
            "last_ret": np.nan,
        }

    d = bars5.copy().sort_values("ts")
    d["close"] = pd.to_numeric(d["close"], errors="coerce")
    d["high"] = pd.to_numeric(d["high"], errors="coerce")
    d["low"] = pd.to_numeric(d["low"], errors="coerce")
    d["volume"] = pd.to_numeric(d["volume"], errors="coerce")
    d["ret"] = d["close"].pct_change()
    d["price_slope"] = _rolling_lin_slope(np.log(d["close"].replace(0, np.nan)), 6)
    d["price_slope_delta"] = d["price_slope"].diff(1)
    d["rsi14"] = _rsi(d["close"], 14)
    d["rsi_slope"] = d["rsi14"].diff(3)
    vol_num = pd.to_numeric(d["volume"], errors="coerce")
    d["volume_clean"] = vol_num.where(vol_num > 0, np.nan)
    d["rvol"] = d["volume_clean"] / d["volume_clean"].rolling(20, min_periods=8).median().replace(0, np.nan)
    rv = d.loc[d["volume_clean"].notna(), ["ts", "rvol"]].copy()
    rv["rvol_slope"] = rv["rvol"].diff(3)
    rv = rv.set_index("ts")
    d = d.set_index("ts")
    d["rvol_slope"] = rv["rvol_slope"]
    d = d.reset_index()
    d["range_pct"] = (d["high"] - d["low"]) / d["close"].replace(0, np.nan)

    p = _last_valid(d["price_slope"], 0.0)
    pdlt = _last_valid(d["price_slope_delta"], 0.0)
    rs = _last_valid(d["rsi_slope"], 0.0)
    vs = _last_valid(d["rvol_slope"], 0.0)
    last_ret = _last_valid(d["ret"], np.nan)

    rr = pd.to_numeric(d["range_pct"], errors="coerce")
    range_recent = _safe_float(rr.tail(3).median(), np.nan)
    range_prev = _safe_float(rr.tail(15).head(12).median(), np.nan)
    compression = bool(np.isfinite(range_recent) and np.isfinite(range_prev) and range_recent <= (0.8 * range_prev))

    state = _fast_state(
        side=side,
        price_slope=p,
        price_slope_delta=pdlt,
        rsi_slope=rs,
        rvol_slope=vs,
        compression=compression,
        last_ret=last_ret,
    )
    state_text, speed_label, speed_score = _state_speed_labels(
        side=side,
        state=state,
        price_slope=p,
        price_slope_delta=pdlt,
        rsi_slope=rs,
        rvol_slope=vs,
    )

    s = _side_sign(side)
    score_5m = float(0.5 * np.tanh(200.0 * (s * pdlt)) + 0.3 * np.tanh((s * rs) / 3.0) + 0.2 * np.tanh(vs / 2.0))

    confirm_pass = 0
    confirm_mode = "none"
    score_15m = np.nan
    agreement = 0
    if use_15m_confirm and bars15 is not None and not bars15.empty:
        b15 = bars15.copy().sort_values("ts")
        _, _, age15, fresh15 = _latest_mark_from_bars(b15, asof_ts=asof_ts, max_age_minutes=int(stale_minutes_15m))
        if int(fresh15) == 1 and len(b15) >= 12:
            b15["close"] = pd.to_numeric(b15["close"], errors="coerce")
            b15["price_slope"] = _rolling_lin_slope(np.log(b15["close"].replace(0, np.nan)), 4)
            b15["rsi14"] = _rsi(b15["close"], 14)
            b15["rsi_slope"] = b15["rsi14"].diff(2)
            s = _side_sign(side)
            p15 = s * _last_valid(b15["price_slope"], 0.0)
            r15 = s * _last_valid(b15["rsi_slope"], 0.0)
            score_15m = float(0.6 * np.tanh(250.0 * p15) + 0.4 * np.tanh(r15 / 3.0))
            confirm_pass = int(p15 > 0 and r15 > 0)
            confirm_mode = "15m_basic"
            agreement = int((score_5m > 0 and score_15m > 0) or (score_5m <= 0 and score_15m <= 0))
        else:
            confirm_mode = "15m_stale" if len(b15) > 0 else "15m_missing"

    score_composite = float(score_5m + (0.2 * score_15m if np.isfinite(score_15m) else 0.0))
    reasons = (
        f"state={state}, p_slope={p:+.6f}, p_delta={pdlt:+.6f}, "
        f"rsi_slope={rs:+.3f}, rvol_slope={vs:+.3f}, compress={int(compression)}"
    )

    return {
        "ticker": ticker,
        "side": side,
        "state_label": state,
        "state_text": state_text,
        "speed_label": speed_label,
        "speed_score": speed_score,
        "action_hint": "ENTER" if state == "TURNING" else ("WATCH" if state in {"SLOWING", "STABILIZED"} else "SKIP"),
        "score_5m": score_5m,
        "score_15m": score_15m,
        "score_composite": score_composite,
        "confirm_pass": int(confirm_pass),
        "confirm_mode": confirm_mode,
        "agreement": int(agreement),
        "reasons": reasons,
        "mark_price": mark,
        "mark_ts": mark_ts,
        "mark_age_min": mark_age_min,
        "mark_is_fresh": int(mark_is_fresh),
        "price_slope": float(p),
        "price_slope_delta": float(pdlt),
        "rsi14": float(_last_valid(d["rsi14"], np.nan)),
        "rsi_slope": float(rs),
        "rvol": float(_last_valid(d["rvol"], np.nan)),
        "rvol_slope": float(vs),
        "last_ret": float(last_ret),
    }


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

_MONITOR_COLS = [
    "asof_ts",
    "ticker",
    "side",
    "source_tier",
    "order_rank",
    "qty",
    "entry_price",
    "stop_price",
    "mark_price",
    "mark_ts",
    "mark_age_min",
    "mark_is_fresh",
    "state_label",
    "state_text",
    "speed_label",
    "speed_score",
    "price_slope",
    "price_slope_delta",
    "rsi14",
    "rsi_slope",
    "rvol",
    "rvol_slope",
    "score_5m",
    "score_15m",
    "score_composite",
    "reasons",
]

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
    "state_label",
    "state_text",
    "speed_label",
    "speed_score",
    "prev_state",
    "state_changed",
    "action",
    "score_5m",
    "score_15m",
    "score_composite",
    "price_slope",
    "price_slope_delta",
    "rsi14",
    "rsi_slope",
    "rvol",
    "rvol_slope",
    "confirm_mode",
    "confirm_pass",
    "agreement",
    "stop_dist_pct",
    "stop_breached",
    "reasons",
]

_ROLLING_COLS = ["ticker", "last_seen_ts", "source"]
_SCORE_STATE_COLS = ["ticker", "side", "last_state", "last_score", "update_ts"]
_ORDERS_SNAPSHOT_COLS = [
    "ticker",
    "side",
    "qty",
    "entry_price",
    "stop_price",
    "order_rank",
    "source_tier",
    "source_file",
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
            r = pd.concat([r, pd.DataFrame([{"ticker": t, "last_seen_ts": now_txt, "source": src}], columns=_ROLLING_COLS)], ignore_index=True)

    cutoff = asof_ts.normalize() - pd.Timedelta(days=max(1, int(keep_days)))
    seen_ts = pd.to_datetime(r["last_seen_ts"], errors="coerce")
    r = r[seen_ts >= cutoff].copy()
    r = r.sort_values(["last_seen_ts", "ticker"], ascending=[False, True], kind="mergesort")
    return r[_ROLLING_COLS]


def _recent_tickers_from_tape(tape_path: Path, asof_ts: pd.Timestamp, keep_days: int) -> pd.DataFrame:
    cols = ["ticker", "source", "last_seen_ts"]
    if (not tape_path.exists()) or tape_path.stat().st_size == 0:
        return pd.DataFrame(columns=cols)
    try:
        d = pd.read_csv(tape_path, usecols=["asof_ts", "ticker"])
    except Exception:
        return pd.DataFrame(columns=cols)
    if d.empty:
        return pd.DataFrame(columns=cols)
    d["ticker"] = d["ticker"].astype(str).str.upper().str.strip()
    d["asof_ts"] = pd.to_datetime(d["asof_ts"], errors="coerce")
    d = d[(d["ticker"] != "") & d["asof_ts"].notna()].copy()
    if d.empty:
        return pd.DataFrame(columns=cols)
    cutoff = asof_ts.normalize() - pd.Timedelta(days=max(1, int(keep_days)))
    d = d[d["asof_ts"] >= cutoff].copy()
    if d.empty:
        return pd.DataFrame(columns=cols)
    out = d.groupby("ticker", as_index=False)["asof_ts"].max()
    out["source"] = "tape_recent"
    out = out.rename(columns={"asof_ts": "last_seen_ts"})
    out["last_seen_ts"] = pd.to_datetime(out["last_seen_ts"], errors="coerce").dt.strftime("%Y-%m-%dT%H:%M:%S")
    return out[["ticker", "source", "last_seen_ts"]]


def _recent_side_hints_from_tape(tape_path: Path, asof_ts: pd.Timestamp, keep_days: int) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    if (not tape_path.exists()) or tape_path.stat().st_size == 0:
        return out
    try:
        d = pd.read_csv(tape_path, usecols=["asof_ts", "ticker", "side"])
    except Exception:
        return out
    if d.empty:
        return out
    d["ticker"] = d["ticker"].astype(str).str.upper().str.strip()
    d["side"] = d["side"].astype(str).str.upper().str.strip()
    d["asof_ts"] = pd.to_datetime(d["asof_ts"], errors="coerce")
    d = d[(d["ticker"] != "") & d["asof_ts"].notna() & d["side"].isin(["LONG", "SHORT"])].copy()
    if d.empty:
        return out
    cutoff = asof_ts.normalize() - pd.Timedelta(days=max(1, int(keep_days)))
    d = d[d["asof_ts"] >= cutoff].copy()
    if d.empty:
        return out
    d = d.sort_values("asof_ts", ascending=False, kind="mergesort")
    for tk, g in d.groupby("ticker", sort=False):
        sides = [s for s in g["side"].astype(str).tolist() if s in {"LONG", "SHORT"}]
        uniq: List[str] = []
        for s in sides:
            if s not in uniq:
                uniq.append(s)
        if uniq:
            out[str(tk)] = uniq
    return out


def _load_recent_step5_entry_overlay(
    out_dir: Path,
    asof_ts: pd.Timestamp,
    keep_days: int,
) -> pd.DataFrame:
    rows: List[Dict[str, Any]] = []
    cutoff = asof_ts.normalize() - pd.Timedelta(days=max(1, int(keep_days)))
    for p in sorted(out_dir.glob("step5_signals_*.csv")):
        try:
            d = pd.read_csv(p)
        except Exception:
            continue
        if d is None or d.empty:
            continue

        d["ticker"] = d.get("ticker", "").astype(str).str.upper().str.strip()
        d["entry_signal"] = pd.to_numeric(d.get("entry_signal"), errors="coerce").fillna(0).astype(int)
        d["watch_rank"] = pd.to_numeric(d.get("watch_rank"), errors="coerce")
        d["signal_date"] = pd.to_datetime(d.get("signal_date"), errors="coerce")
        d["asof_date"] = pd.to_datetime(d.get("asof_date"), errors="coerce")
        d["effective_dt"] = d["signal_date"]
        d.loc[d["effective_dt"].isna(), "effective_dt"] = d["asof_date"]
        d = d[(d["ticker"] != "") & d["effective_dt"].notna()].copy()
        if d.empty:
            continue
        d = d[d["effective_dt"] >= cutoff].copy()
        if d.empty:
            continue
        d = d[d["entry_signal"] == 1].copy()
        if d.empty:
            continue

        side = d.get("entry_direction", "").astype(str).str.upper().str.strip()
        watch_side = d.get("watch_direction", "").astype(str).str.upper().str.strip()
        d["side"] = side
        d.loc[~d["side"].isin(["LONG", "SHORT"]), "side"] = watch_side
        d = d[d["side"].isin(["LONG", "SHORT"])].copy()
        if d.empty:
            continue

        sig_key = d.get("signal_key", "").astype(str)
        d["tier"] = sig_key.str.split("|").str[2].fillna("")
        d.loc[~d["tier"].isin(["T1", "T2"]), "tier"] = "STEP5"
        d["source_tier"] = "STEP5_" + d["tier"].astype(str)
        d["order_rank"] = 12000 + d["watch_rank"].fillna(9999).astype(float)

        for _, r in d.iterrows():
            rows.append(
                {
                    "ticker": str(r.get("ticker", "")).upper().strip(),
                    "side": str(r.get("side", "")).upper().strip(),
                    "source_tier": str(r.get("source_tier", "STEP5")),
                    "qty": 0,
                    "entry_price": np.nan,
                    "stop_price": np.nan,
                    "order_rank": _safe_int(r.get("order_rank"), 21999),
                    "signal_dt": pd.to_datetime(r.get("effective_dt"), errors="coerce"),
                }
            )

    if not rows:
        return pd.DataFrame(columns=["ticker", "side", "source_tier", "qty", "entry_price", "stop_price", "order_rank", "signal_dt"])

    out = pd.DataFrame(rows)
    out = out[(out["ticker"] != "") & out["side"].isin(["LONG", "SHORT"])].copy()
    out = out.sort_values(["signal_dt", "order_rank", "ticker"], ascending=[False, True, True], kind="mergesort")
    out = out.drop_duplicates(subset=["ticker", "side"], keep="first")
    return out[["ticker", "side", "source_tier", "qty", "entry_price", "stop_price", "order_rank", "signal_dt"]].reset_index(drop=True)


def _decide_action(
    side: str,
    state: str,
    is_active: bool,
    confirm_pass: int,
    mark_is_fresh: int,
    stop_breached: int,
    near_stop: bool,
    use_15m_confirm: bool,
    last_ret: float,
) -> str:
    if int(stop_breached) == 1:
        return "EXIT_HARD" if is_active else "SKIP"

    if int(mark_is_fresh) != 1:
        return "HOLD" if is_active else "SKIP"

    if not is_active:
        if near_stop:
            return "SKIP"
        side_u = str(side).upper().strip()
        lr = _safe_float(last_ret, 0.0)
        entry_ret_ok = (lr > 0) if side_u == "LONG" else (lr < 0)
        if state == "TURNING" and ((not use_15m_confirm) or int(confirm_pass) == 1) and bool(entry_ret_ok):
            return "ENTER"
        if state in {"SLOWING", "STABILIZED"}:
            return "WATCH"
        return "SKIP"

    if state == "FAILED":
        return "EXIT_HARD"
    if state == "FALLING":
        return "EXIT_SOFT"
    return "HOLD"


def run(args: argparse.Namespace) -> int:
    t0 = time.perf_counter()
    asof_ts = _now_ts(args.asof_ts)
    asof_date = asof_ts.strftime("%Y-%m-%d")
    provider_order = _provider_order(str(getattr(args, "providers", "")).strip())
    persist_state = not bool(args.cache_only)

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
    monitor_path = state_dir / "continuous_monitor.csv"
    rolling_path = state_dir / "rolling_tickers.csv"
    score_state_path = state_dir / "score_state.csv"
    tape_path = tape_dir / "decision_tape.csv"
    orders_snapshot_path = state_dir / "last_orders_snapshot.csv"

    orders = _load_step7_orders(out_dir=out_dir, asof_date=asof_date)
    orders_source = "live"
    if orders.empty:
        snap = _read_csv(orders_snapshot_path, _ORDERS_SNAPSHOT_COLS)
        if not snap.empty:
            orders = snap[["ticker", "side", "qty", "entry_price", "stop_price", "order_rank", "source_tier", "source_file"]].copy()
            orders_source = "snapshot_fallback"
    else:
        if persist_state:
            snap = orders.copy()
            snap["update_ts"] = asof_ts.isoformat()
            _write_csv(snap.reindex(columns=_ORDERS_SNAPSHOT_COLS), orders_snapshot_path)

    active = _read_csv(active_path, _ACTIVE_COLS)
    rolling = _read_csv(rolling_path, _ROLLING_COLS)
    score_state = _read_csv(score_state_path, _SCORE_STATE_COLS)
    manual_file = (
        Path(str(args.manual_tickers_file)).expanduser().resolve()
        if str(getattr(args, "manual_tickers_file", "")).strip()
        else (state_dir / "manual_tickers.csv")
    )
    manual_overlay = _load_manual_ticker_overlay(
        inline_tokens=str(getattr(args, "manual_tickers", "")),
        manual_file=manual_file,
    )

    order_universe = orders[["ticker", "source_tier"]].copy() if not orders.empty else pd.DataFrame(columns=["ticker", "source_tier"])
    if not order_universe.empty:
        order_universe["source"] = "step7_orders"
    # Strict universe policy:
    # 1) Step7 orders rolling window (T1/T2 only)
    # 2) Manual overlay tickers
    manual_universe = manual_overlay[["ticker"]].copy() if not manual_overlay.empty else pd.DataFrame(columns=["ticker"])
    if not manual_universe.empty:
        manual_universe["source"] = "manual_overlay"

    rolling = _rolling_update(
        rolling=rolling,
        ticker_source=pd.concat([
            order_universe[["ticker", "source"]] if not order_universe.empty else pd.DataFrame(columns=["ticker", "source"]),
            manual_universe[["ticker", "source"]] if not manual_universe.empty else pd.DataFrame(columns=["ticker", "source"]),
        ], ignore_index=True),
        asof_ts=asof_ts,
        keep_days=int(args.rolling_days),
    )
    # Hard enforce rolling universe provenance:
    # keep only Step7 order-derived and manual overlay-derived names.
    rolling["source"] = rolling.get("source", "").astype(str).str.strip().str.lower()
    rolling = rolling[rolling["source"].isin({"step7_orders", "manual_overlay"})].copy()
    rolling = rolling.sort_values(["last_seen_ts", "ticker"], ascending=[False, True], kind="mergesort")
    if persist_state:
        _write_csv(rolling, rolling_path)

    side_hint_map: Dict[str, List[str]] = {}
    for df in (orders, active, score_state):
        if df is None or df.empty:
            continue
        for _, r in df.iterrows():
            tk = str(r.get("ticker", "")).upper().strip()
            sd = str(r.get("side", "")).upper().strip()
            if (not tk) or (sd not in {"LONG", "SHORT"}):
                continue
            side_hint_map.setdefault(tk, [])
            if sd not in side_hint_map[tk]:
                side_hint_map[tk].append(sd)
    tape_side_hints: Dict[str, List[str]] = {}

    manual_ctx = _resolve_manual_context(
        manual_overlay=manual_overlay,
        side_hint_map=side_hint_map,
        default_side=str(getattr(args, "manual_default_side", "LONG")).upper().strip(),
    )

    universe = sorted(
        set(orders["ticker"].astype(str).str.upper().tolist() if not orders.empty else [])
        | set(rolling["ticker"].astype(str).str.upper().tolist() if not rolling.empty else [])
        | set(manual_ctx["ticker"].astype(str).str.upper().tolist() if not manual_ctx.empty else [])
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
            print("[step7c-fast] no tickers in universe")
        return 0

    bars5_map, fetch_errs_5m = _fetch_intraday_universe(
        tickers=universe,
        interval="5min",
        asof_ts=asof_ts,
        cache_root=cache_root,
        retain_days=int(args.retain_days),
        stale_minutes=min(int(args.stale_minutes_5m), int(args.market_max_age_minutes)),
        workers=int(args.workers),
        use_vendor=not bool(args.cache_only),
        providers=provider_order,
    )

    duplicate_groups_full = _find_duplicate_series_groups(
        bars5_map,
        tail_n=96,
        min_bars=16,
        asof_ts=asof_ts,
    )
    duplicate_groups_recent = _find_duplicate_series_groups(
        bars5_map,
        tail_n=24,
        min_bars=12,
        asof_ts=asof_ts,
    )
    duplicate_groups = duplicate_groups_full
    duplicate_refetch_attempted = 0
    duplicate_quarantined_tickers: List[str] = []
    groups_for_refetch: List[List[str]] = []
    _seen_group_keys: set = set()
    for g in (duplicate_groups_recent + duplicate_groups_full):
        key = tuple(sorted({str(x).upper().strip() for x in g if str(x).strip()}))
        if len(key) < 2 or key in _seen_group_keys:
            continue
        _seen_group_keys.add(key)
        groups_for_refetch.append(list(key))

    if groups_for_refetch and (not bool(args.cache_only)):
        alt_order = list(provider_order)
        if len(alt_order) > 1:
            alt_order = alt_order[1:] + alt_order[:1]
        for group in groups_for_refetch:
            for tk in group:
                duplicate_refetch_attempted += 1
                try:
                    ref_df, ref_err = _refresh_intraday_one(
                        ticker=tk,
                        interval="5min",
                        asof_ts=asof_ts,
                        cache_root=cache_root,
                        retain_days=int(args.retain_days),
                        stale_minutes=min(int(args.stale_minutes_5m), int(args.market_max_age_minutes)),
                        use_vendor=True,
                        providers=alt_order,
                        force_vendor=True,
                    )
                    if ref_df is not None and (not ref_df.empty):
                        bars5_map[tk] = ref_df
                    if str(ref_err).strip():
                        fetch_errs_5m[tk] = str(ref_err).strip()
                except Exception:
                    fetch_errs_5m[tk] = "duplicate_refetch_failed"

    duplicate_groups_full = _find_duplicate_series_groups(
        bars5_map,
        tail_n=96,
        min_bars=16,
        asof_ts=asof_ts,
    )
    duplicate_groups_recent = _find_duplicate_series_groups(
        bars5_map,
        tail_n=24,
        min_bars=12,
        asof_ts=asof_ts,
    )
    duplicate_groups = duplicate_groups_full

    if duplicate_groups_full:
        for group in duplicate_groups_full:
            gtxt = ",".join(sorted(group))
            for tk in group:
                prior = str(fetch_errs_5m.get(tk, "")).strip()
                tag = f"duplicate_series_signature:{gtxt}"
                fetch_errs_5m[tk] = f"{prior};{tag}".strip(";")

    if duplicate_groups_recent:
        for group in duplicate_groups_recent:
            gtxt = ",".join(sorted(group))
            for tk in group:
                prior = str(fetch_errs_5m.get(tk, "")).strip()
                tag = f"duplicate_recent_series_signature:{gtxt}"
                fetch_errs_5m[tk] = f"{prior};{tag}".strip(";")
                duplicate_quarantined_tickers.append(str(tk).upper().strip())
        for tk in sorted({t for t in duplicate_quarantined_tickers if t}):
            bars5_map[tk] = pd.DataFrame(columns=["ticker", "ts", "open", "high", "low", "close", "volume"])

    bars15_map: Dict[str, pd.DataFrame] = {t: pd.DataFrame(columns=["ticker", "ts", "open", "high", "low", "close", "volume"]) for t in universe}
    fetch_errs_15m: Dict[str, str] = {}
    use_15m_confirm = not bool(args.disable_15m_confirm)
    if use_15m_confirm:
        for t in universe:
            b5 = bars5_map.get(t, pd.DataFrame())
            b15 = _resample_15m_from_5m(bars5=b5, asof_ts=asof_ts, ticker=t)
            bars15_map[t] = b15
            if b5 is None or b5.empty:
                fetch_errs_15m[t] = "derived_15m_missing_5m"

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
    # Keep rolling names in context for monitoring continuity (orders rolling window).
    passive_tickers = set(rolling["ticker"].astype(str).str.upper().tolist() if not rolling.empty else [])
    for tk in sorted(passive_tickers):
        for sd in side_hint_map.get(tk, []):
            context_rows.append(
                {
                    "ticker": tk,
                    "side": sd,
                    "source_tier": "ROLLING",
                    "qty": 0,
                    "entry_price": np.nan,
                    "stop_price": np.nan,
                    "order_rank": 15000,
                }
            )

    if not manual_ctx.empty:
        for _, r in manual_ctx.iterrows():
            context_rows.append(
                {
                    "ticker": str(r.get("ticker", "")).upper().strip(),
                    "side": str(r.get("side", "")).upper().strip(),
                    "source_tier": "MANUAL",
                    "qty": 0,
                    "entry_price": np.nan,
                    "stop_price": np.nan,
                    "order_rank": _safe_int(r.get("order_rank"), 20000),
                }
            )

    ctx = pd.DataFrame(context_rows)
    if ctx.empty:
        ctx = pd.DataFrame(columns=["ticker", "side", "source_tier", "qty", "entry_price", "stop_price", "order_rank"])
    ctx = ctx[(ctx["ticker"] != "") & (ctx["side"].isin(["LONG", "SHORT"]))]
    ctx = ctx.sort_values(["order_rank", "ticker"], ascending=[True, True], kind="mergesort")
    ctx = ctx.drop_duplicates(subset=["ticker", "side"], keep="first")

    active_index: Dict[Tuple[str, str], Dict[str, Any]] = {}
    if not active.empty:
        for _, r in active.iterrows():
            active_index[(str(r.get("ticker", "")).upper().strip(), str(r.get("side", "")).upper().strip())] = r.to_dict()

    prev_state_map: Dict[Tuple[str, str], str] = {}
    if not score_state.empty:
        for _, r in score_state.iterrows():
            prev_state_map[(str(r.get("ticker", "")).upper().strip(), str(r.get("side", "")).upper().strip())] = str(r.get("last_state", ""))

    new_active_rows: List[Dict[str, Any]] = []
    exits_rows: List[Dict[str, Any]] = []
    watch_rows: List[Dict[str, Any]] = []
    monitor_rows: List[Dict[str, Any]] = []
    tape_rows: List[Dict[str, Any]] = []
    score_state_rows: List[Dict[str, Any]] = []
    monitor_mode = True

    for _, row in ctx.iterrows():
        ticker = str(row.get("ticker", "")).upper().strip()
        side = str(row.get("side", "")).upper().strip()
        key = (ticker, side)

        sc = _score_ticker_fast(
            ticker=ticker,
            side=side,
            bars5=bars5_map.get(ticker, pd.DataFrame()),
            bars15=bars15_map.get(ticker, pd.DataFrame()),
            asof_ts=asof_ts,
            stale_minutes_5m=int(args.market_max_age_minutes),
            stale_minutes_15m=int(args.stale_minutes_15m),
            use_15m_confirm=use_15m_confirm,
        )

        mark = _safe_float(sc.get("mark_price"), np.nan)
        mark_ts = sc.get("mark_ts")
        mark_age_min = _safe_float(sc.get("mark_age_min"), np.nan)
        mark_is_fresh = _safe_int(sc.get("mark_is_fresh"), 0)

        entry_px = _safe_float(row.get("entry_price"), np.nan)
        stop_px = _safe_float(row.get("stop_price"), np.nan)
        stop_side_valid = bool(
            np.isfinite(entry_px)
            and np.isfinite(stop_px)
            and (
                (side == "LONG" and stop_px < entry_px)
                or (side == "SHORT" and stop_px > entry_px)
            )
        )
        stop_dist_pct = np.nan
        stop_breached = 0
        if np.isfinite(mark) and mark > 0 and np.isfinite(stop_px) and stop_px > 0 and stop_side_valid:
            if side == "LONG":
                stop_dist_pct = (mark - stop_px) / mark
                stop_breached = int(mark <= stop_px)
            else:
                stop_dist_pct = (stop_px - mark) / mark
                stop_breached = int(mark >= stop_px)

        near_stop = bool(np.isfinite(stop_dist_pct) and stop_dist_pct <= 0.0075)

        is_active = key in active_index
        prev = active_index.get(key, {})
        prev_state = str(prev.get("last_state", "")) or prev_state_map.get(key, "")
        state = str(sc.get("state_label", "UNSET"))
        state_changed = int(state != prev_state)

        action = "MONITOR"
        if not stop_side_valid:
            action = "MONITOR"
        reason_txt = str(sc.get("reasons", ""))
        if not stop_side_valid:
            reason_txt = f"{reason_txt}, invalid_stop_side".strip(", ").strip()

        # Manual overlay rows are for monitoring/watch only unless they are
        # backed by executable order fields.
        is_order_backed = bool(
            _safe_int(row.get("qty"), 0) > 0
            and np.isfinite(entry_px)
            and entry_px > 0
            and np.isfinite(stop_px)
            and stop_px > 0
        )
        if (not is_active) and action == "ENTER" and (not is_order_backed):
            action = "MONITOR"

        # Keep active if already active and no exit.
        if (not monitor_mode) and is_active and action not in {"EXIT_HARD", "EXIT_SOFT", "EXIT_TIME"}:
            pos = prev.copy()
            pos.update(
                {
                    "last_price": mark,
                    "last_price_ts": (mark_ts.isoformat() if mark_ts is not None else ""),
                    "last_price_age_min": mark_age_min,
                    "last_price_is_fresh": mark_is_fresh,
                    "last_score": _safe_float(sc.get("score_composite"), np.nan),
                    "last_state": state,
                    "last_action": action,
                    "age_minutes": max(0, int((asof_ts - pd.to_datetime(prev.get("entry_ts"), errors="coerce")).total_seconds() // 60)) if pd.notna(pd.to_datetime(prev.get("entry_ts"), errors="coerce")) else 0,
                    "update_ts": asof_ts.isoformat(),
                }
            )
            new_active_rows.append({c: pos.get(c, np.nan) for c in _ACTIVE_COLS})

        # Enter new active position.
        if (not monitor_mode) and (not is_active) and action == "ENTER":
            new_active_rows.append(
                {
                    "position_id": str(uuid.uuid4()),
                    "ticker": ticker,
                    "side": side,
                    "source_tier": str(row.get("source_tier", "")),
                    "entry_ts": asof_ts.isoformat(),
                    "entry_price": entry_px,
                    "stop_price": stop_px,
                    "qty": _safe_int(row.get("qty"), 0),
                    "order_rank": _safe_int(row.get("order_rank"), 9999),
                    "last_price": mark,
                    "last_price_ts": (mark_ts.isoformat() if mark_ts is not None else ""),
                    "last_price_age_min": mark_age_min,
                    "last_price_is_fresh": mark_is_fresh,
                    "last_score": _safe_float(sc.get("score_composite"), np.nan),
                    "last_state": state,
                    "last_action": action,
                    "age_minutes": 0,
                    "update_ts": asof_ts.isoformat(),
                }
            )

        # Exit existing active position.
        if (not monitor_mode) and is_active and action in {"EXIT_HARD", "EXIT_SOFT", "EXIT_TIME"}:
            epx = _safe_float(prev.get("entry_price"), np.nan)
            qty = _safe_int(prev.get("qty"), 0)
            pnl_pct = np.nan
            if np.isfinite(epx) and epx > 0 and np.isfinite(mark):
                if side == "LONG":
                    pnl_pct = (mark - epx) / epx
                else:
                    pnl_pct = (epx - mark) / epx
            exits_rows.append(
                {
                    "exit_ts": asof_ts.isoformat(),
                    "position_id": str(prev.get("position_id", "")),
                    "ticker": ticker,
                    "side": side,
                    "source_tier": str(prev.get("source_tier", row.get("source_tier", ""))),
                    "entry_ts": str(prev.get("entry_ts", "")),
                    "entry_price": epx,
                    "exit_price": mark,
                    "qty": qty,
                    "order_rank": _safe_int(prev.get("order_rank"), _safe_int(row.get("order_rank"), 9999)),
                    "pnl_pct": pnl_pct,
                    "exit_reason": action,
                    "state_label": state,
                }
            )

        # Watch rows: only meaningful change/interest states.
        if (not monitor_mode) and (not is_active) and action in {"WATCH", "ENTER"} and state_changed == 1:
            watch_rows.append(
                {
                    "asof_ts": asof_ts.isoformat(),
                    "ticker": ticker,
                    "side": side,
                    "source_tier": str(row.get("source_tier", "")),
                    "qty": _safe_int(row.get("qty"), 0),
                    "entry_price": entry_px,
                    "stop_price": stop_px,
                    "order_rank": _safe_int(row.get("order_rank"), 9999),
                    "score_5m": _safe_float(sc.get("score_5m"), np.nan),
                    "score_15m": _safe_float(sc.get("score_15m"), np.nan),
                    "score_composite": _safe_float(sc.get("score_composite"), np.nan),
                    "state_label": state,
                    "action": action,
                    "confirm_mode": str(sc.get("confirm_mode", "none")),
                    "confirm_pass": _safe_int(sc.get("confirm_pass"), 0),
                    "agreement": _safe_int(sc.get("agreement"), 0),
                    "reasons": reason_txt,
                }
            )

        monitor_rows.append(
            {
                "asof_ts": asof_ts.isoformat(),
                "ticker": ticker,
                "side": side,
                "source_tier": str(row.get("source_tier", "")),
                "order_rank": _safe_int(row.get("order_rank"), 9999),
                "qty": _safe_int(row.get("qty"), 0),
                "entry_price": entry_px,
                "stop_price": stop_px,
                "mark_price": mark,
                "mark_ts": (mark_ts.isoformat() if mark_ts is not None else ""),
                "mark_age_min": mark_age_min,
                "mark_is_fresh": mark_is_fresh,
                "state_label": state,
                "state_text": str(sc.get("state_text", "")),
                "speed_label": str(sc.get("speed_label", "")),
                "speed_score": _safe_float(sc.get("speed_score"), np.nan),
                "price_slope": _safe_float(sc.get("price_slope"), np.nan),
                "price_slope_delta": _safe_float(sc.get("price_slope_delta"), np.nan),
                "rsi14": _safe_float(sc.get("rsi14"), np.nan),
                "rsi_slope": _safe_float(sc.get("rsi_slope"), np.nan),
                "rvol": _safe_float(sc.get("rvol"), np.nan),
                "rvol_slope": _safe_float(sc.get("rvol_slope"), np.nan),
                "score_5m": _safe_float(sc.get("score_5m"), np.nan),
                "score_15m": _safe_float(sc.get("score_15m"), np.nan),
                "score_composite": _safe_float(sc.get("score_composite"), np.nan),
                "reasons": reason_txt,
            }
        )

        tape_rows.append(
            {
                "asof_ts": asof_ts.isoformat(),
                "ticker": ticker,
                "side": side,
                "source_tier": str(row.get("source_tier", "")),
                "entry_price": entry_px,
                "stop_price": stop_px,
                "mark_price": mark,
                "mark_ts": (mark_ts.isoformat() if mark_ts is not None else ""),
                "mark_age_min": mark_age_min,
                "mark_is_fresh": mark_is_fresh,
                "state_label": state,
                "state_text": str(sc.get("state_text", "")),
                "speed_label": str(sc.get("speed_label", "")),
                "speed_score": _safe_float(sc.get("speed_score"), np.nan),
                "prev_state": prev_state,
                "state_changed": state_changed,
                "action": action,
                "score_5m": _safe_float(sc.get("score_5m"), np.nan),
                "score_15m": _safe_float(sc.get("score_15m"), np.nan),
                "score_composite": _safe_float(sc.get("score_composite"), np.nan),
                "price_slope": _safe_float(sc.get("price_slope"), np.nan),
                "price_slope_delta": _safe_float(sc.get("price_slope_delta"), np.nan),
                "rsi14": _safe_float(sc.get("rsi14"), np.nan),
                "rsi_slope": _safe_float(sc.get("rsi_slope"), np.nan),
                "rvol": _safe_float(sc.get("rvol"), np.nan),
                "rvol_slope": _safe_float(sc.get("rvol_slope"), np.nan),
                "confirm_mode": str(sc.get("confirm_mode", "none")),
                "confirm_pass": _safe_int(sc.get("confirm_pass"), 0),
                "agreement": _safe_int(sc.get("agreement"), 0),
                "stop_dist_pct": stop_dist_pct,
                "stop_breached": stop_breached,
                "reasons": reason_txt,
            }
        )

        score_state_rows.append(
            {
                "ticker": ticker,
                "side": side,
                "last_state": state,
                "last_score": _safe_float(sc.get("score_composite"), np.nan),
                "update_ts": asof_ts.isoformat(),
            }
        )

    new_active = pd.DataFrame(new_active_rows, columns=_ACTIVE_COLS)
    if not new_active.empty:
        new_active = new_active.sort_values(["source_tier", "order_rank", "ticker"], ascending=[True, True, True], kind="mergesort")
    if persist_state:
        _write_csv(new_active, active_path)

    exits_delta = pd.DataFrame(exits_rows, columns=_EXIT_COLS)
    if persist_state and (not exits_delta.empty):
        _append_csv(exits_delta, exits_path)

    watch_df = pd.DataFrame(watch_rows, columns=_WATCH_COLS)
    if not watch_df.empty:
        watch_df = watch_df.sort_values(["source_tier", "order_rank", "ticker"], ascending=[True, True, True], kind="mergesort")
        watch_df = watch_df.head(max(0, int(args.max_watch)))
    if persist_state:
        _write_csv(watch_df, watch_path)

    monitor_df = pd.DataFrame(monitor_rows, columns=_MONITOR_COLS)
    if not monitor_df.empty:
        monitor_df = monitor_df.sort_values(
            ["side", "speed_score", "order_rank", "ticker"],
            ascending=[True, False, True, True],
            kind="mergesort",
        )
    if persist_state:
        _write_csv(monitor_df, monitor_path)

    tape_df = pd.DataFrame(tape_rows, columns=_TAPE_COLS)
    if persist_state:
        _append_csv(tape_df, tape_path)

    score_state_df = pd.DataFrame(score_state_rows, columns=_SCORE_STATE_COLS)
    if not score_state_df.empty:
        score_state_df = score_state_df.sort_values(["ticker", "side"], ascending=[True, True], kind="mergesort")
        score_state_df = score_state_df.drop_duplicates(subset=["ticker", "side"], keep="last")
    if persist_state:
        _write_csv(score_state_df, score_state_path)

    # Treat AV-stale + successful fallback as warning (not hard error) so stale email
    # counts represent unresolved issues only.
    ticker_fresh: Dict[str, int] = {}
    if not tape_df.empty and {"ticker", "mark_is_fresh"}.issubset(set(tape_df.columns)):
        z = tape_df[["ticker", "mark_is_fresh"]].copy()
        z["ticker"] = z["ticker"].astype(str).str.upper().str.strip()
        z["mark_is_fresh"] = pd.to_numeric(z["mark_is_fresh"], errors="coerce").fillna(0).astype(int)
        ticker_fresh = {str(r["ticker"]): int(r["mark_is_fresh"]) for _, r in z.iterrows()}

    hard_tokens = ("failed", "executor_failed", "vendor_disabled", "stale_no_fallback", "empty_response", "missing_5m")
    hard_fetch_errs_5m: Dict[str, str] = {}
    for tk, msg in fetch_errs_5m.items():
        s = str(msg).lower()
        fresh = int(ticker_fresh.get(str(tk).upper(), 0)) == 1
        is_hard = (not fresh) or any(tok in s for tok in hard_tokens)
        if is_hard:
            hard_fetch_errs_5m[str(tk)] = str(msg)

    hard_fetch_errs_15m: Dict[str, str] = {}
    for tk, msg in fetch_errs_15m.items():
        s = str(msg).lower()
        # 15m is confirmation-only; classify as hard only for explicit fetch failures.
        if any(tok in s for tok in hard_tokens):
            hard_fetch_errs_15m[str(tk)] = str(msg)

    summary = {
        "asof_ts": asof_ts.isoformat(),
        "asof_date": asof_date,
        "engine": "step7c_fast_v2",
        "universe_count": int(len(universe)),
        "orders_count": int(len(orders)),
        "active_before": int(len(active)),
        "active_after": int(len(new_active)),
        "new_entries": int(sum(1 for r in tape_rows if r.get("action") == "ENTER")),
        "new_exits": int(len(exits_rows)),
        "watch_count": int(len(watch_df)),
        "monitor_rows": int(len(monitor_df)),
        "cache_only": bool(args.cache_only),
        "persist_state": bool(persist_state),
        "providers": provider_order,
        "duplicate_series_groups": [sorted(g) for g in duplicate_groups_full],
        "duplicate_series_group_count": int(len(duplicate_groups_full)),
        "duplicate_recent_series_groups": [sorted(g) for g in duplicate_groups_recent],
        "duplicate_recent_series_group_count": int(len(duplicate_groups_recent)),
        "duplicate_quarantined_tickers": sorted({str(t).upper().strip() for t in duplicate_quarantined_tickers if str(t).strip()}),
        "duplicate_refetch_attempted": int(duplicate_refetch_attempted),
        "workers": int(args.workers),
        "retain_days": int(args.retain_days),
        "runtime_seconds": round(float(time.perf_counter() - t0), 3),
        "fetch_warning_count_5m": int(len(fetch_errs_5m)),
        "fetch_warning_count_15m": int(len(fetch_errs_15m)),
        "fetch_warnings_5m": {str(k): str(v) for k, v in sorted(fetch_errs_5m.items())},
        "fetch_warnings_15m": {str(k): str(v) for k, v in sorted(fetch_errs_15m.items())},
        "fetch_error_count_5m": int(len(hard_fetch_errs_5m)),
        "fetch_error_count_15m": int(len(hard_fetch_errs_15m)),
        "fetch_errors_5m": {str(k): str(v) for k, v in sorted(hard_fetch_errs_5m.items())},
        "fetch_errors_15m": {str(k): str(v) for k, v in sorted(hard_fetch_errs_15m.items())},
        "fetch_error_rows_5m": int(len(hard_fetch_errs_5m)),
        "fetch_error_rows_15m": int(len(hard_fetch_errs_15m)),
        "manual_overlay_file": str(manual_file),
        "manual_overlay_rows": int(len(manual_overlay)),
        "step5_overlay_rows": 0,
        "manual_context_rows": int(len(manual_ctx)),
        "tape_side_hint_tickers": int(len(tape_side_hints)),
        "orders_source": str(orders_source),
        "orders_snapshot_path": str(orders_snapshot_path),
        "stale_mark_rows": int((tape_df["mark_is_fresh"] == 0).sum() if not tape_df.empty and "mark_is_fresh" in tape_df.columns else 0),
        "scored_rows": int(len(tape_df)),
        "state_counts": (tape_df["state_label"].value_counts(dropna=False).to_dict() if not tape_df.empty and "state_label" in tape_df.columns else {}),
        "state_change_rows": int((tape_df["state_changed"] == 1).sum() if not tape_df.empty and "state_changed" in tape_df.columns else 0),
        "action_counts": (tape_df["action"].value_counts(dropna=False).to_dict() if not tape_df.empty and "action" in tape_df.columns else {}),
    }
    if bool(args.cache_only):
        # Do not overwrite the live summary consumed by scheduled email/reporting.
        _write_json(summary, reports_dir / f"step7c_intraday_cacheonly_summary_{asof_date}.json")
    else:
        _write_json(summary, reports_dir / f"step7c_intraday_summary_{asof_date}.json")

    if args.verbose:
        print(
            f"[step7c-fast] asof={asof_ts} universe={len(universe)} orders={len(orders)} "
            f"active_before={len(active)} active_after={len(new_active)} entries={summary['new_entries']} exits={summary['new_exits']} watch={len(watch_df)}"
        )
        if fetch_errs_5m:
            print(f"[step7c-fast] fetch_errors_5m={fetch_errs_5m}")
        if fetch_errs_15m:
            print(f"[step7c-fast] fetch_errors_15m={fetch_errs_15m}")

    return 0


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Legacy Step7c intraday fast engine")
    ap.add_argument("--orders-dir", default="HoneyDew-Legacy/data/outputs", help="Directory containing step7_orders_* CSV files.")
    ap.add_argument("--live-dir", default="HoneyDew-Legacy/data/live/step7c", help="Output live state directory for step7c.")
    ap.add_argument("--cache-dir", default="HoneyDew-Legacy/data/live/step7c/cache/intraday", help="Intraday cache root (parquet by interval/ticker).")
    ap.add_argument("--asof-ts", default="", help="As-of timestamp override (ISO).")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument(
        "--providers",
        default=str(os.environ.get("LEGACY_STEP7C_INTRADAY_PROVIDERS", "alphavantage,yahoo")).strip(),
        help="Comma-separated provider order for intraday refresh (supported: yahoo,alphavantage).",
    )
    ap.add_argument("--retain-days", type=int, default=30)
    ap.add_argument("--rolling-days", type=int, default=2)
    ap.add_argument("--stale-minutes-5m", type=int, default=10)
    ap.add_argument("--stale-minutes-15m", type=int, default=20)
    ap.add_argument("--market-max-age-minutes", type=int, default=15)
    ap.add_argument("--max-watch", type=int, default=20)
    ap.add_argument(
        "--manual-tickers",
        default=str(os.environ.get("LEGACY_STEP7C_MANUAL_TICKERS", "")).strip(),
        help="Additive manual overlay tickers (comma/space list; optional side as TICKER:LONG or TICKER:SHORT).",
    )
    ap.add_argument(
        "--manual-tickers-file",
        default=str(os.environ.get("LEGACY_STEP7C_MANUAL_TICKERS_FILE", "")).strip(),
        help="Optional manual overlay file (default: <live-dir>/state/manual_tickers.csv).",
    )
    ap.add_argument(
        "--manual-default-side",
        default=str(os.environ.get("LEGACY_STEP7C_MANUAL_DEFAULT_SIDE", "LONG")).upper().strip(),
        choices=["LONG", "SHORT", "BOTH"],
        help="Fallback side for manual ticker when side is omitted.",
    )
    ap.add_argument("--cache-only", action="store_true")
    ap.add_argument("--disable-15m-confirm", action="store_true", help="Use only 5m fast state logic (no 15m confirm requirement).")
    ap.add_argument("--verbose", action="store_true")
    return ap


def main() -> int:
    _bootstrap_env_from_repo_dotenv()
    parser = _build_parser()
    args = parser.parse_args()
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
