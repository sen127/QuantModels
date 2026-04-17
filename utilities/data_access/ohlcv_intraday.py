"""Intraday OHLCV accessor with cache -> Postgres -> vendor flow."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as FuturesTimeoutError
from datetime import datetime, timedelta
import os
from pathlib import Path
from typing import Any, Iterable, Optional

import pandas as pd

try:
    from psycopg2.extras import execute_values
except Exception:
    execute_values = None

try:
    import yfinance as yf
except Exception:
    yf = None

from utilities.postgres import connect_postgres, postgres_available, query_postgres_df

try:
    from utilities.alpha_vantage import fetch_intraday as av_fetch_intraday
except Exception:
    av_fetch_intraday = None


_CANONICAL_COLS = ["ticker", "ts", "open", "high", "low", "close", "volume"]
_ROOT = Path(__file__).resolve().parents[2]
_INTRADAY_ROOT = _ROOT / "market_data" / "raw" / "ohlcv_intraday"


def _normalize_tickers(tickers: Iterable[Any]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for t in tickers:
        sym = str(t or "").strip().upper()
        if not sym or sym in seen:
            continue
        seen.add(sym)
        out.append(sym)
    return out


def _normalize_interval(interval: str) -> str:
    txt = str(interval or "15m").strip().lower().replace(" ", "")
    if txt in {"15m", "15min", "15mins", "15minute", "15minutes"}:
        return "15min"
    return txt


def _interval_aliases(interval: str) -> list[str]:
    norm = _normalize_interval(interval)
    out = {norm}
    if norm.endswith("min"):
        out.add(norm.replace("min", "m"))
    elif norm.endswith("m"):
        out.add(norm[:-1] + "min")
    return sorted(out)


def _source_order_from_env() -> list[str]:
    raw = str(os.environ.get("QM_INTRADAY_SOURCE_ORDER", "cache,db,vendor")).strip().lower()
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    out: list[str] = []
    for p in parts:
        token = "cache" if p == "file" else p
        if token in {"cache", "db", "vendor"} and token not in out:
            out.append(token)
    if not out:
        out = ["cache", "db", "vendor"]
    return out


def _providers_from_env() -> list[str]:
    raw = str(os.environ.get("QM_INTRADAY_PROVIDERS", "alphavantage,yahoo")).strip().lower()
    out: list[str] = []
    for p in [x.strip() for x in raw.split(",") if x.strip()]:
        if p in {"alphavantage", "yahoo"} and p not in out:
            out.append(p)
    if not out:
        out = ["alphavantage", "yahoo"]
    return out


def _candidate_files(start_dt: datetime, end_dt: datetime, providers: list[str], bar_interval: str) -> list[Path]:
    dates = pd.date_range(start=start_dt.date(), end=end_dt.date(), freq="D")
    interval_txt = str(bar_interval).strip().lower()
    names = {
        f"ohlcv_{interval_txt}.parquet",
        f"ohlcv_{interval_txt.replace('m', 'min')}.parquet",
        "ohlcv_15m.parquet",
        "ohlcv_15min.parquet",
    }
    out: list[Path] = []
    for prov in providers:
        for d in dates:
            day = d.strftime("%Y-%m-%d")
            base = _INTRADAY_ROOT / prov / day
            for name in names:
                p = base / name
                if p.exists():
                    out.append(p)
    return out


def _normalize_intraday_frame(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=_CANONICAL_COLS)

    d = df.copy()
    rename_map = {}
    for c in d.columns:
        low = str(c).strip().lower()
        if low in {"symbol", "underlying", "issueidentifier", "issuesymbolidentifier"}:
            rename_map[c] = "ticker"
        elif low in {"datetime", "date", "bar_start_ts", "bar_ts", "timestamp"}:
            rename_map[c] = "ts"
    if rename_map:
        d = d.rename(columns=rename_map)

    if "ticker" not in d.columns or "ts" not in d.columns:
        return pd.DataFrame(columns=_CANONICAL_COLS)

    d["ticker"] = d["ticker"].astype(str).str.upper().str.strip()
    d["ts"] = pd.to_datetime(d["ts"], errors="coerce")
    try:
        d["ts"] = d["ts"].dt.tz_localize(None)
    except Exception:
        pass

    for c in ["open", "high", "low", "close", "volume"]:
        d[c] = pd.to_numeric(d.get(c), errors="coerce")

    d = d.dropna(subset=["ticker", "ts"]).reset_index(drop=True)
    for c in _CANONICAL_COLS:
        if c not in d.columns:
            d[c] = pd.NA
    d = d[_CANONICAL_COLS]
    d = d.drop_duplicates(subset=["ticker", "ts"], keep="last")
    d = d.sort_values(["ticker", "ts"]).reset_index(drop=True)
    return d


def _merge_intraday_frames(frames: list[pd.DataFrame]) -> pd.DataFrame:
    parts = [f for f in frames if f is not None and not f.empty]
    if not parts:
        return pd.DataFrame(columns=_CANONICAL_COLS)
    out = pd.concat(parts, ignore_index=True)
    out = _normalize_intraday_frame(out)
    if out.empty:
        return out
    return out


def _read_cache_intraday(
    tickers: list[str],
    start_dt: datetime,
    end_dt: datetime,
    bar_interval: str,
) -> pd.DataFrame:
    providers = _providers_from_env()
    cands = _candidate_files(start_dt, end_dt, providers, bar_interval=bar_interval)
    if not cands:
        return pd.DataFrame(columns=_CANONICAL_COLS)

    wanted = set(tickers)
    frames: list[pd.DataFrame] = []
    for p in cands:
        try:
            raw = pd.read_parquet(p)
        except Exception:
            continue
        d = _normalize_intraday_frame(raw)
        if d.empty:
            continue
        d = d[d["ticker"].isin(wanted)]
        d = d[(d["ts"] >= pd.Timestamp(start_dt)) & (d["ts"] <= pd.Timestamp(end_dt))]
        if d.empty:
            continue
        frames.append(d)

    return _merge_intraday_frames(frames)


def _db_read_intraday(
    tickers: list[str],
    start_dt: datetime,
    end_dt: datetime,
    bar_interval: str,
) -> pd.DataFrame:
    if not tickers or not postgres_available():
        return pd.DataFrame(columns=_CANONICAL_COLS)

    aliases = _interval_aliases(bar_interval)
    query = f"""
        SELECT
            ticker::text AS ticker,
            bar_ts AS ts,
            open::double precision AS open,
            high::double precision AS high,
            low::double precision AS low,
            close::double precision AS close,
            volume::double precision AS volume
        FROM av_ohlcv_intraday
        WHERE ticker = ANY(%s)
          AND bar_ts BETWEEN %s AND %s
          AND interval = ANY(%s)
        ORDER BY ticker, ts
    """
    params = [list(tickers), start_dt, end_dt, [x.lower() for x in aliases]]

    try:
        out = query_postgres_df(query, params=params)
    except Exception:
        return pd.DataFrame(columns=_CANONICAL_COLS)

    return _normalize_intraday_frame(out)


def _db_upsert_intraday(df: pd.DataFrame, bar_interval: str) -> None:
    if df is None or df.empty:
        return
    if not postgres_available() or execute_values is None:
        return

    d = _normalize_intraday_frame(df)
    if d.empty:
        return

    interval_value = _normalize_interval(bar_interval)
    rows = []
    for r in d.itertuples(index=False):
        rows.append(
            (
                str(r.ticker).upper(),
                interval_value,
                pd.to_datetime(r.ts, errors="coerce").to_pydatetime().replace(tzinfo=None),
                float(r.open),
                float(r.high),
                float(r.low),
                float(r.close),
                int(max(0, round(float(r.volume)))) if pd.notna(r.volume) else 0,
                pd.to_datetime(r.ts, errors="coerce").to_pydatetime().replace(tzinfo=None),
            )
        )

    query = """
        INSERT INTO av_ohlcv_intraday (
            ticker, interval, bar_ts, open, high, low, close, volume, last_refreshed
        ) VALUES %s
        ON CONFLICT (ticker, interval, bar_ts) DO UPDATE SET
            open = EXCLUDED.open,
            high = EXCLUDED.high,
            low = EXCLUDED.low,
            close = EXCLUDED.close,
            volume = EXCLUDED.volume,
            last_refreshed = EXCLUDED.last_refreshed,
            pulled_at = NOW()
    """

    try:
        with connect_postgres() as con:
            with con.cursor() as cur:
                execute_values(cur, query, rows, page_size=1000)
            con.commit()
    except Exception:
        return


def _fetch_vendor_alphavantage(
    ticker: str,
    start_dt: datetime,
    end_dt: datetime,
    bar_interval: str,
) -> pd.DataFrame:
    if av_fetch_intraday is None:
        raise RuntimeError("alphavantage intraday helper unavailable")
    raw = av_fetch_intraday(ticker, interval=_normalize_interval(bar_interval), outputsize="full")
    if raw is None or raw.empty:
        return pd.DataFrame(columns=_CANONICAL_COLS)

    d = raw.reset_index().rename(columns={"index": "ts"})
    d["ticker"] = str(ticker).upper()
    out = _normalize_intraday_frame(d)
    if out.empty:
        return out
    out = out[(out["ts"] >= pd.Timestamp(start_dt)) & (out["ts"] <= pd.Timestamp(end_dt))]
    return out.reset_index(drop=True)


def _to_yahoo_symbol(ticker: str) -> str:
    return str(ticker).strip().upper().replace("$", "-")


def _fetch_vendor_yahoo(
    ticker: str,
    start_dt: datetime,
    end_dt: datetime,
    bar_interval: str,
) -> pd.DataFrame:
    if yf is None:
        raise RuntimeError("yfinance unavailable")

    interval = "15m" if _normalize_interval(bar_interval).startswith("15") else _normalize_interval(bar_interval)
    # Use date-only boundaries for Yahoo to avoid parser failures like:
    # "ValueError: unconverted data remains: T00:00:00"
    # observed when datetime ISO strings are passed for intraday pulls.
    start_txt = start_dt.date().isoformat()
    end_txt = (end_dt + timedelta(days=1)).date().isoformat()
    raw = yf.download(
        _to_yahoo_symbol(ticker),
        start=start_txt,
        end=end_txt,
        interval=interval,
        auto_adjust=False,
        progress=False,
        threads=False,
        timeout=float(os.environ.get("QM_INTRADAY_YF_TIMEOUT_SEC", "20")),
    )
    if raw is None or raw.empty:
        return pd.DataFrame(columns=_CANONICAL_COLS)

    if isinstance(raw.columns, pd.MultiIndex):
        raw.columns = [c[0] for c in raw.columns]
    d = raw.reset_index().rename(columns={"Datetime": "ts", "Date": "ts"})
    d["ticker"] = str(ticker).upper()
    out = _normalize_intraday_frame(d)
    if out.empty:
        return out
    out = out[(out["ts"] >= pd.Timestamp(start_dt)) & (out["ts"] <= pd.Timestamp(end_dt))]
    return out.reset_index(drop=True)


def _download_vendor_intraday(
    ticker: str,
    start_dt: datetime,
    end_dt: datetime,
    bar_interval: str,
) -> pd.DataFrame:
    last_error: Optional[Exception] = None
    for provider in _providers_from_env():
        try:
            if provider == "alphavantage":
                out = _fetch_vendor_alphavantage(ticker, start_dt, end_dt, bar_interval)
            else:
                out = _fetch_vendor_yahoo(ticker, start_dt, end_dt, bar_interval)
            if out is not None and not out.empty:
                return out
        except Exception as exc:
            last_error = exc
            continue
    if last_error is not None:
        raise last_error
    return pd.DataFrame(columns=_CANONICAL_COLS)


def get_ohlcv_intraday_15m(
    tickers: Iterable[Any],
    start_ts: datetime | str | pd.Timestamp,
    end_ts: datetime | str | pd.Timestamp,
    *,
    session_type: str = "REGULAR",
    bar_interval: str = "15m",
) -> pd.DataFrame:
    """Read intraday OHLCV for a ticker universe and time window."""
    _ = session_type  # retained for backward-compatible signature

    ticker_list = _normalize_tickers(tickers)
    if not ticker_list:
        return pd.DataFrame(columns=_CANONICAL_COLS)

    start_dt = pd.to_datetime(start_ts, errors="coerce")
    end_dt = pd.to_datetime(end_ts, errors="coerce")
    if pd.isna(start_dt) or pd.isna(end_dt):
        return pd.DataFrame(columns=_CANONICAL_COLS)
    start_dt = start_dt.to_pydatetime().replace(tzinfo=None)
    end_dt = end_dt.to_pydatetime().replace(tzinfo=None)
    if end_dt < start_dt:
        return pd.DataFrame(columns=_CANONICAL_COLS)

    source_order = _source_order_from_env()
    per_source_frames: list[pd.DataFrame] = []

    cache_df = pd.DataFrame(columns=_CANONICAL_COLS)
    if "cache" in source_order:
        cache_df = _read_cache_intraday(
            tickers=ticker_list,
            start_dt=start_dt,
            end_dt=end_dt,
            bar_interval=str(bar_interval),
        )
        if not cache_df.empty:
            per_source_frames.append(cache_df)

    db_df = pd.DataFrame(columns=_CANONICAL_COLS)
    if "db" in source_order:
        db_df = _db_read_intraday(
            tickers=ticker_list,
            start_dt=start_dt,
            end_dt=end_dt,
            bar_interval=str(bar_interval),
        )
        if not db_df.empty:
            per_source_frames.append(db_df)

    vendor_df = pd.DataFrame(columns=_CANONICAL_COLS)
    if "vendor" in source_order:
        merged_pre_vendor = _merge_intraday_frames(per_source_frames)
        missing: list[str] = []
        if merged_pre_vendor.empty:
            missing = list(ticker_list)
        else:
            for ticker in ticker_list:
                tdf = merged_pre_vendor[merged_pre_vendor["ticker"].eq(ticker)]
                if tdf.empty:
                    missing.append(ticker)
                    continue
                last_ts = pd.to_datetime(tdf["ts"], errors="coerce").dropna().max()
                if pd.isna(last_ts):
                    missing.append(ticker)
                    continue
                stale_limit = pd.Timestamp(end_dt) - pd.Timedelta(minutes=30)
                if pd.Timestamp(last_ts) < stale_limit:
                    missing.append(ticker)

        if missing:
            frames: list[pd.DataFrame] = []
            workers = max(1, int(os.getenv("QM_WORKERS", "4")))
            vendor_total_timeout_sec = max(
                10.0,
                float(os.environ.get("QM_INTRADAY_VENDOR_TOTAL_TIMEOUT_SEC", "90")),
            )
            with ThreadPoolExecutor(max_workers=workers) as ex:
                future_map = {
                    ex.submit(
                        _download_vendor_intraday,
                        ticker=ticker,
                        start_dt=start_dt,
                        end_dt=end_dt,
                        bar_interval=str(bar_interval),
                    ): ticker
                    for ticker in missing
                }
                timed_out = False
                try:
                    for fut in as_completed(future_map, timeout=vendor_total_timeout_sec):
                        try:
                            got = fut.result()
                        except Exception:
                            got = pd.DataFrame(columns=_CANONICAL_COLS)
                        if got is not None and not got.empty:
                            frames.append(got)
                except FuturesTimeoutError:
                    timed_out = True

                if timed_out:
                    for fut in future_map:
                        if not fut.done():
                            fut.cancel()
            vendor_df = _merge_intraday_frames(frames)
            if not vendor_df.empty:
                per_source_frames.append(vendor_df)
                if "db" in source_order:
                    _db_upsert_intraday(vendor_df, str(bar_interval))

    out = _merge_intraday_frames(per_source_frames)
    if out.empty:
        return out
    out = out[(out["ts"] >= pd.Timestamp(start_dt)) & (out["ts"] <= pd.Timestamp(end_dt))]
    out = out.sort_values(["ticker", "ts"]).reset_index(drop=True)
    return out[_CANONICAL_COLS]
