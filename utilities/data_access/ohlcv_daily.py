"""Shared HoneyDew OHLCV accessor with cache -> Postgres -> vendor flow."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
import os
from pathlib import Path
from typing import Iterable, Optional, Sequence

import pandas as pd

try:
    import yfinance as yf
except Exception:
    yf = None

try:
    from psycopg2.extras import execute_values
except Exception:
    execute_values = None

from utilities.data_policy import (
    YAHOO_RATE_LIMITER,
    normalize_source_order,
)
from utilities.postgres import connect_postgres, postgres_available, query_postgres_df

try:
    from utilities.alpha_vantage import (
        fetch_raw as av_fetch_raw,
        _parse_time_series as av_parse_time_series,
    )
except Exception:
    av_fetch_raw = None
    av_parse_time_series = None
try:
    from utilities.env_loader import load_env as _load_env
except Exception:
    _load_env = None


_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_CACHE_DIR = _ROOT / "HoneyDew" / "data" / "cache" / "ohlcv"
_CENTRAL_AV_DIR = _ROOT / "market_data" / "raw" / "ohlcv_daily" / "alphavantage" / "by_ticker"
_CANONICAL_COLUMNS = ["ticker", "date", "open", "high", "low", "close", "volume"]
_DEFAULT_SOURCE_ORDER = ["cache", "db", "vendor"]
_ENV_LOADED = False


def _ensure_env_loaded() -> None:
    global _ENV_LOADED
    if _ENV_LOADED:
        return
    _ENV_LOADED = True
    if _load_env is None:
        return
    try:
        _load_env()
    except Exception:
        return


def _ensure_date(v: date | datetime | str | pd.Timestamp) -> date:
    ts = pd.to_datetime(v, errors="coerce")
    if pd.isna(ts):
        raise ValueError(f"invalid date value: {v!r}")
    return ts.date()


def _normalize_ticker(t: str) -> str:
    return str(t).strip().upper()


def _safe_ticker_for_filename(ticker: str) -> str:
    return _normalize_ticker(ticker).replace("/", "_").replace("^", "_").replace(":", "_")


def _effective_cache_dir() -> Path:
    raw = str(
        os.getenv(
            "QM_LEAPFROG_OHLCV_CACHE_DIR",
            os.getenv("QM_OHLCV_DAILY_CACHE_DIR", ""),
        )
    ).strip()
    if raw:
        return Path(raw).expanduser()
    return _DEFAULT_CACHE_DIR


def _effective_workers() -> int:
    _ensure_env_loaded()
    try:
        raw = os.getenv("QM_MAX_WORKERS")
        if raw is None or not str(raw).strip():
            raw = os.getenv("QM_WORKERS", "4")
        return max(1, int(str(raw).strip()))
    except Exception:
        return 4


def _vendor_refresh_max_gap_bdays() -> int:
    _ensure_env_loaded()
    raw = os.getenv("QM_OHLCV_VENDOR_REFRESH_MAX_GAP_BDAYS", "5")
    try:
        return max(0, int(str(raw).strip()))
    except Exception:
        return 5


def _cache_candidates(ticker: str) -> list[Path]:
    t = _normalize_ticker(ticker)
    safe = _safe_ticker_for_filename(t)
    dash = t.replace(".", "-")
    cache_dir = _effective_cache_dir()
    out: list[Path] = []

    out.extend(
        [
            cache_dir / f"ohlcv_{safe}.parquet",
            cache_dir / f"ohlcv_{safe}.csv",
            cache_dir / f"{safe}.parquet",
            cache_dir / f"{safe}.csv",
            cache_dir / f"{t}.parquet",
            cache_dir / f"{t}.csv",
        ]
    )
    out.extend(
        [
            _CENTRAL_AV_DIR / f"{t}.parquet",
            _CENTRAL_AV_DIR / f"{dash}.parquet",
        ]
    )
    return out


def _normalize_ohlcv_frame(df: pd.DataFrame, ticker: str) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=_CANONICAL_COLUMNS)

    d = df.copy()
    d.columns = [str(c).strip().lower().replace(" ", "_") for c in d.columns]

    if "date" not in d.columns:
        if "datetime" in d.columns:
            d = d.rename(columns={"datetime": "date"})
        elif "timestamp" in d.columns:
            d = d.rename(columns={"timestamp": "date"})

    if "adjusted_close" in d.columns and "close" not in d.columns:
        d = d.rename(columns={"adjusted_close": "close"})

    alias = {
        "adj_open": "open",
        "adj_high": "high",
        "adj_low": "low",
        "adj_close": "close",
        "adj_volume": "volume",
    }
    for src, dst in alias.items():
        if dst not in d.columns and src in d.columns:
            d = d.rename(columns={src: dst})

    required = {"date", "open", "high", "low", "close", "volume"}
    if not required.issubset(set(d.columns)):
        return pd.DataFrame(columns=_CANONICAL_COLUMNS)

    d["date"] = pd.to_datetime(d["date"], errors="coerce")
    try:
        d["date"] = d["date"].dt.tz_localize(None)
    except Exception:
        pass
    d["date"] = d["date"].dt.normalize()

    for c in ["open", "high", "low", "close", "volume"]:
        d[c] = pd.to_numeric(d[c], errors="coerce")

    d = d.dropna(subset=["date", "open", "high", "low", "close", "volume"])
    d = d.sort_values("date").drop_duplicates(subset=["date"], keep="last")
    d["ticker"] = _normalize_ticker(ticker)
    return d[_CANONICAL_COLUMNS].reset_index(drop=True)


def _read_cache_frame(path: Path, ticker: str) -> pd.DataFrame:
    if path.suffix.lower() in {".parquet", ".pq"}:
        raw = pd.read_parquet(path)
    else:
        raw = pd.read_csv(path)
    return _normalize_ohlcv_frame(raw, ticker)


def _write_canonical_cache(df: pd.DataFrame, ticker: str) -> None:
    cache_dir = _effective_cache_dir()
    cache_dir.mkdir(parents=True, exist_ok=True)
    safe = _safe_ticker_for_filename(ticker)
    path = cache_dir / f"ohlcv_{safe}.parquet"
    payload = df.copy()
    payload["date"] = pd.to_datetime(payload["date"], errors="coerce").dt.normalize()
    payload = payload.dropna(subset=["date"]).sort_values("date")
    payload = payload[["date", "open", "high", "low", "close", "volume"]]
    payload.to_parquet(path, index=False, compression="zstd")


def _slice_by_ticker(df: pd.DataFrame) -> dict[str, pd.DataFrame]:
    if df is None or df.empty:
        return {}
    out: dict[str, pd.DataFrame] = {}
    for ticker, g in df.groupby("ticker", sort=False):
        out[str(ticker).upper()] = g.reset_index(drop=True)
    return out


def _merge_frames(frames: Iterable[pd.DataFrame], ticker: str, start_date: date, end_date: date) -> pd.DataFrame:
    parts = [f for f in frames if f is not None and not f.empty]
    if not parts:
        return pd.DataFrame(columns=_CANONICAL_COLUMNS)
    d = pd.concat(parts, ignore_index=True)
    d = _normalize_ohlcv_frame(d, ticker)
    if d.empty:
        return d
    m = (d["date"] >= pd.Timestamp(start_date)) & (d["date"] <= pd.Timestamp(end_date))
    d = d.loc[m].copy()
    d = d.sort_values("date")
    d = d.drop_duplicates(subset=["date"], keep="last")
    d["ticker"] = _normalize_ticker(ticker)
    return d[_CANONICAL_COLUMNS].reset_index(drop=True)


def _db_read_ohlcv(tickers: Sequence[str], start_date: date, end_date: date) -> pd.DataFrame:
    if not tickers or not postgres_available():
        return pd.DataFrame(columns=_CANONICAL_COLUMNS)

    query = f"""
        SELECT
            ticker::text AS ticker,
            session_date AS date,
            open::double precision AS open,
            high::double precision AS high,
            low::double precision AS low,
            close::double precision AS close,
            volume::double precision AS volume
        FROM av_ohlcv_daily
        WHERE ticker = ANY(%s)
          AND session_date BETWEEN %s AND %s
        ORDER BY ticker, session_date
    """
    params = [list(tickers), start_date, end_date]

    try:
        out = query_postgres_df(query, params=params)
    except Exception:
        return pd.DataFrame(columns=_CANONICAL_COLUMNS)

    if out is None or out.empty:
        return pd.DataFrame(columns=_CANONICAL_COLUMNS)
    out["ticker"] = out["ticker"].astype(str).str.upper().str.strip()
    out["date"] = pd.to_datetime(out["date"], errors="coerce").dt.normalize()
    for c in ["open", "high", "low", "close", "volume"]:
        out[c] = pd.to_numeric(out[c], errors="coerce")
    out = out.dropna(subset=["ticker", "date", "open", "high", "low", "close", "volume"])
    out = out.sort_values(["ticker", "date"]).drop_duplicates(subset=["ticker", "date"], keep="last")
    return out[_CANONICAL_COLUMNS].reset_index(drop=True)


def _db_upsert_ohlcv(vendor_rows: pd.DataFrame) -> None:
    if vendor_rows is None or vendor_rows.empty:
        return
    if not postgres_available() or execute_values is None:
        return

    d = vendor_rows.copy()
    d["ticker"] = d["ticker"].astype(str).str.upper().str.strip()
    d["session_date"] = pd.to_datetime(d["date"], errors="coerce").dt.date
    for c in ["open", "high", "low", "close", "volume"]:
        d[c] = pd.to_numeric(d[c], errors="coerce")
    d = d.dropna(subset=["ticker", "session_date", "open", "high", "low", "close", "volume"])
    if d.empty:
        return

    rows = []
    for r in d.itertuples(index=False):
        rows.append(
            (
                str(r.ticker).upper(),
                r.session_date,
                float(r.open),
                float(r.high),
                float(r.low),
                float(r.close),
                float(r.close),
                int(max(0, round(float(r.volume)))),
                0.0,
                1.0,
                r.session_date,
                "full",
                "US/Eastern",
            )
        )

    query = """
        INSERT INTO av_ohlcv_daily (
            ticker, session_date, open, high, low, close,
            adj_close, volume, dividend_amount, split_coefficient,
            last_refreshed, output_size, time_zone
        ) VALUES %s
        ON CONFLICT (ticker, session_date) DO UPDATE SET
            open = EXCLUDED.open,
            high = EXCLUDED.high,
            low = EXCLUDED.low,
            close = EXCLUDED.close,
            adj_close = EXCLUDED.adj_close,
            volume = EXCLUDED.volume,
            dividend_amount = EXCLUDED.dividend_amount,
            split_coefficient = EXCLUDED.split_coefficient,
            last_refreshed = EXCLUDED.last_refreshed,
            output_size = EXCLUDED.output_size,
            time_zone = EXCLUDED.time_zone,
            pulled_at = NOW()
    """

    try:
        with connect_postgres() as con:
            with con.cursor() as cur:
                execute_values(cur, query, rows, page_size=500)
            con.commit()
    except Exception:
        return


def _db_read_ticker_status(tickers: Sequence[str]) -> dict[str, dict[str, object]]:
    if not tickers or not postgres_available():
        return {}
    query = f"""
        SELECT
            ticker::text AS ticker,
            LOWER(COALESCE(status, '')) AS status,
            last_success,
            last_attempt
        FROM av_ohlcv_ticker_status
        WHERE ticker = ANY(%s)
    """
    try:
        df = query_postgres_df(query, params=[list(tickers)])
    except Exception:
        return {}
    if df is None or df.empty:
        return {}
    out: dict[str, dict[str, object]] = {}
    for r in df.itertuples(index=False):
        t = str(getattr(r, "ticker", "")).upper().strip()
        if not t:
            continue
        out[t] = {
            "status": str(getattr(r, "status", "") or "").lower(),
            "last_success": pd.to_datetime(getattr(r, "last_success", None), errors="coerce"),
            "last_attempt": pd.to_datetime(getattr(r, "last_attempt", None), errors="coerce"),
        }
    return out


def _db_upsert_ticker_status(
    status_rows: list[tuple[str, str, Optional[date], datetime, Optional[str], datetime]]
) -> None:
    if not status_rows or not postgres_available() or execute_values is None:
        return
    query = """
        INSERT INTO av_ohlcv_ticker_status (
            ticker, status, last_success, last_attempt, last_error, updated_at
        )
        VALUES %s
        ON CONFLICT (ticker) DO UPDATE SET
            status = EXCLUDED.status,
            last_success = CASE
                WHEN EXCLUDED.status = 'ok' THEN EXCLUDED.last_success
                ELSE av_ohlcv_ticker_status.last_success
            END,
            last_attempt = EXCLUDED.last_attempt,
            last_error = EXCLUDED.last_error,
            updated_at = EXCLUDED.updated_at
    """
    try:
        with connect_postgres() as con:
            with con.cursor() as cur:
                execute_values(cur, query, status_rows, page_size=500)
            con.commit()
    except Exception:
        return


def _should_skip_vendor_for_ticker(
    ticker: str,
    status_map: dict[str, dict[str, object]],
    end_date: date,
) -> bool:
    rec = status_map.get(str(ticker).upper())
    if not rec:
        return False
    status = str(rec.get("status", "") or "").lower()
    if status not in {"not_found", "no_data"}:
        return False
    last_attempt = pd.to_datetime(rec.get("last_attempt"), errors="coerce")
    if pd.isna(last_attempt):
        return False
    if last_attempt.date() < (end_date - timedelta(days=1)):
        return False
    last_success = pd.to_datetime(rec.get("last_success"), errors="coerce")
    if pd.isna(last_success):
        return True
    return last_success.date() < last_attempt.date()


def _classify_vendor_error(err: Exception) -> str:
    msg = str(err or "").lower()
    if "bad_symbol" in msg or "not found" in msg or "quote not found" in msg:
        return "not_found"
    if "throttle" in msg or "rate limit" in msg:
        return "rate_limited"
    return "error"


def _provider_attempt_order(provider_preference: Optional[str]) -> list[str]:
    p = str(provider_preference or "").strip().lower()
    if p in {"alpha_vantage", "alpha-vantage"}:
        p = "alphavantage"
    if p == "yahoo":
        return ["yahoo", "alphavantage"]
    return ["alphavantage", "yahoo"]


def _fetch_vendor_alphavantage(ticker: str, start_date: date, end_date: date) -> pd.DataFrame:
    if av_fetch_raw is None or av_parse_time_series is None:
        raise RuntimeError("alphavantage helper unavailable")
    raw = av_fetch_raw(
        "TIME_SERIES_DAILY",
        {
            "symbol": ticker,
            "outputsize": "compact",
        },
    )
    if raw is None:
        return pd.DataFrame(columns=_CANONICAL_COLUMNS)
    series = av_parse_time_series(raw)
    if series is None or series.empty:
        return pd.DataFrame(columns=_CANONICAL_COLUMNS)
    d = series.reset_index().rename(columns={"index": "date"})
    out = _normalize_ohlcv_frame(d, ticker)
    if out.empty:
        return out
    m = (out["date"] >= pd.Timestamp(start_date)) & (out["date"] <= pd.Timestamp(end_date))
    return out.loc[m].reset_index(drop=True)


def _to_yahoo_symbol(ticker: str) -> str:
    return _normalize_ticker(ticker).replace("$", "-")


def _fetch_vendor_yahoo(ticker: str, start_date: date, end_date: date) -> pd.DataFrame:
    if yf is None:
        raise RuntimeError("yfinance unavailable")
    if YAHOO_RATE_LIMITER is not None:
        YAHOO_RATE_LIMITER.acquire()
    sym = _to_yahoo_symbol(ticker)
    raw = yf.download(
        sym,
        start=start_date.isoformat(),
        end=(end_date + timedelta(days=1)).isoformat(),
        interval="1d",
        auto_adjust=False,
        progress=False,
        threads=False,
    )
    if raw is None or raw.empty:
        return pd.DataFrame(columns=_CANONICAL_COLUMNS)
    if isinstance(raw.columns, pd.MultiIndex):
        raw.columns = [c[0] for c in raw.columns]
    raw = raw.reset_index()
    out = _normalize_ohlcv_frame(raw, ticker)
    if out.empty:
        return out
    m = (out["date"] >= pd.Timestamp(start_date)) & (out["date"] <= pd.Timestamp(end_date))
    return out.loc[m].reset_index(drop=True)


def _download_vendor_window(
    ticker: str,
    start_date: date,
    end_date: date,
    provider_preference: Optional[str],
) -> pd.DataFrame:
    last_error: Optional[Exception] = None
    for provider in _provider_attempt_order(provider_preference):
        try:
            if provider == "alphavantage":
                out = _fetch_vendor_alphavantage(ticker, start_date, end_date)
            else:
                out = _fetch_vendor_yahoo(ticker, start_date, end_date)
            if out is not None and not out.empty:
                return out
        except Exception as exc:
            last_error = exc
            continue
    if last_error is not None:
        raise last_error
    return pd.DataFrame(columns=_CANONICAL_COLUMNS)


def _expected_business_dates(start_date: date, end_date: date) -> set[date]:
    idx = pd.bdate_range(start=start_date, end=end_date, freq="B")
    return {x.date() for x in idx}


def get_ohlcv_daily(
    tickers: Sequence[str],
    start_date: date | datetime | str | pd.Timestamp,
    end_date: date | datetime | str | pd.Timestamp,
    provider_preference: Optional[str] = None,
    source_order_override: Optional[Sequence[str] | str] = None,
    allow_db_writes: bool = True,
) -> pd.DataFrame:
    """Get daily OHLCV for tickers through cache -> Postgres -> vendor flow."""

    start_d = _ensure_date(start_date)
    end_d = _ensure_date(end_date)
    if end_d < start_d:
        return pd.DataFrame(columns=_CANONICAL_COLUMNS)

    ticker_list = sorted({_normalize_ticker(t) for t in tickers if str(t).strip()})
    if not ticker_list:
        return pd.DataFrame(columns=_CANONICAL_COLUMNS)

    source_order = (
        normalize_source_order(source_order_override)
        if source_order_override is not None
        else list(_DEFAULT_SOURCE_ORDER)
    )
    use_cache = "cache" in source_order
    use_db = "db" in source_order
    vendor_enabled = "vendor" in source_order

    cache_by_ticker: dict[str, pd.DataFrame] = {}
    if use_cache:
        for ticker in ticker_list:
            loaded: Optional[pd.DataFrame] = None
            for path in _cache_candidates(ticker):
                if not path.exists():
                    continue
                try:
                    loaded = _read_cache_frame(path, ticker)
                except Exception:
                    loaded = None
                if loaded is not None and not loaded.empty:
                    break
            if loaded is None:
                loaded = pd.DataFrame(columns=_CANONICAL_COLUMNS)
            cache_by_ticker[ticker] = _merge_frames([loaded], ticker, start_d, end_d)

    db_by_ticker: dict[str, pd.DataFrame] = {}
    status_map: dict[str, dict[str, object]] = {}
    if use_db:
        db_all = _db_read_ohlcv(ticker_list, start_d, end_d)
        db_by_ticker = _slice_by_ticker(db_all)
        status_map = _db_read_ticker_status(ticker_list)

    vendor_tasks: list[tuple[str, date, date]] = []
    if vendor_enabled:
        max_gap_bdays = _vendor_refresh_max_gap_bdays()
        for ticker in ticker_list:
            if _should_skip_vendor_for_ticker(ticker, status_map, end_d):
                continue

            existing = _merge_frames(
                [
                    cache_by_ticker.get(ticker, pd.DataFrame(columns=_CANONICAL_COLUMNS)),
                    db_by_ticker.get(ticker, pd.DataFrame(columns=_CANONICAL_COLUMNS)),
                ],
                ticker,
                start_d,
                end_d,
            )
            if existing is None or existing.empty:
                vendor_tasks.append((ticker, start_d, end_d))
                continue
            last_have = pd.to_datetime(existing["date"], errors="coerce").dropna().max()
            if pd.isna(last_have):
                vendor_tasks.append((ticker, start_d, end_d))
                continue
            # Refresh only when we are actually missing the end_date bar.
            if last_have.date() < end_d:
                gap_start = (pd.Timestamp(last_have.date()) + pd.tseries.offsets.BDay(1)).date()
                gap_bdays = len(pd.bdate_range(start=gap_start, end=end_d)) if gap_start <= end_d else 0
                if gap_bdays > max_gap_bdays:
                    continue
                refresh_start = max(start_d, (pd.Timestamp(last_have.date()) - pd.tseries.offsets.BDay(2)).date())
                vendor_tasks.append((ticker, refresh_start, end_d))

    vendor_frames: list[pd.DataFrame] = []
    vendor_status_rows: list[tuple[str, str, Optional[date], str]] = []
    if vendor_tasks:
        workers = _effective_workers()
        with ThreadPoolExecutor(max_workers=workers) as ex:
            future_map = {
                ex.submit(_download_vendor_window, ticker, rng_start, rng_end, provider_preference): (ticker, rng_start, rng_end)
                for ticker, rng_start, rng_end in vendor_tasks
            }
            for fut in as_completed(future_map):
                ticker, _, _ = future_map[fut]
                try:
                    got = fut.result()
                    err: Optional[Exception] = None
                except Exception as exc:
                    err = exc
                    got = pd.DataFrame(columns=_CANONICAL_COLUMNS)
                if got is None or got.empty:
                    if err is None:
                        vendor_status_rows.append((ticker, "no_data", None, "vendor_empty"))
                    else:
                        vendor_status_rows.append(
                            (ticker, _classify_vendor_error(err), None, str(err)[:500])
                        )
                    continue
                got = _normalize_ohlcv_frame(got, ticker)
                if got.empty:
                    vendor_status_rows.append((ticker, "no_data", None, "normalized_empty"))
                    continue
                vendor_frames.append(got)
                max_dt = pd.to_datetime(got["date"], errors="coerce").dropna().max()
                success_date = None if pd.isna(max_dt) else max_dt.date()
                vendor_status_rows.append((ticker, "ok", success_date, ""))

    vendor_all = pd.concat(vendor_frames, ignore_index=True) if vendor_frames else pd.DataFrame(columns=_CANONICAL_COLUMNS)

    db_writes_enabled = bool(allow_db_writes)

    if not vendor_all.empty and use_db and db_writes_enabled:
        _db_upsert_ohlcv(vendor_all)
        db_all = _db_read_ohlcv(ticker_list, start_d, end_d)
        db_by_ticker = _slice_by_ticker(db_all)
    if use_db and vendor_status_rows and db_writes_enabled:
        now_ts = datetime.utcnow().replace(microsecond=0)
        payload: list[tuple[str, str, Optional[date], datetime, Optional[str], datetime]] = []
        for ticker, status, last_success, last_error in vendor_status_rows:
            payload.append(
                (
                    str(ticker).upper(),
                    str(status).lower(),
                    last_success,
                    now_ts,
                    (str(last_error)[:500] if last_error else None),
                    now_ts,
                )
            )
        _db_upsert_ticker_status(payload)

    vendor_by_ticker = _slice_by_ticker(vendor_all)

    final_parts: list[pd.DataFrame] = []
    for ticker in ticker_list:
        frames: list[pd.DataFrame] = []
        if use_cache:
            frames.append(cache_by_ticker.get(ticker, pd.DataFrame(columns=_CANONICAL_COLUMNS)))
        if use_db:
            frames.append(db_by_ticker.get(ticker, pd.DataFrame(columns=_CANONICAL_COLUMNS)))
        if vendor_enabled:
            frames.append(vendor_by_ticker.get(ticker, pd.DataFrame(columns=_CANONICAL_COLUMNS)))
        merged = _merge_frames(frames, ticker, start_d, end_d)
        if merged.empty:
            continue
        final_parts.append(merged)
        if use_cache:
            try:
                _write_canonical_cache(merged, ticker)
            except Exception:
                pass

    if not final_parts:
        return pd.DataFrame(columns=_CANONICAL_COLUMNS)

    out = pd.concat(final_parts, ignore_index=True)
    out = out.sort_values(["ticker", "date"]).reset_index(drop=True)
    return out[_CANONICAL_COLUMNS]
