from __future__ import annotations

import argparse
import time
from dataclasses import dataclass
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
import requests
from io import StringIO

try:
    from pandas_datareader import data as pdr
except Exception:  # optional dependency
    pdr = None

try:
    import yfinance as yf
except Exception:  # optional dependency
    yf = None

try:
    from utilities.data_access.ohlcv_daily import get_ohlcv_daily
except Exception:  # optional dependency
    get_ohlcv_daily = None


@dataclass
class Params:
    in_csv: Path
    out_dir: Path
    asof_date: str
    lookback_days: int
    adv_window: int
    atr_window: int
    min_adv: float
    min_atr_pct: float
    max_atr_pct: float
    max_range_eff: float
    pause_sec: float
    latent_adv_mult: float
    vol_persist_window: int
    vol_persist_mult: float
    min_vol_persist: float
    capability_window: int
    min_capability: float
    min_adv_usd: float
    source_order: list[str]
    max_stale_bdays: int


def stooq_symbol(us_ticker: str) -> str:
    # FINRA symbols are uppercase like BRK.B; Stooq uses dash for classes like BRK-B.US
    t = us_ticker.strip().upper()
    t = t.replace(".", "-")
    return f"{t}.US".lower()


def _parse_source_order(raw: str) -> list[str]:
    parts = [x.strip().lower() for x in str(raw).split(",") if x.strip()]
    allowed = [x for x in parts if x in {"cache", "db", "vendor"}]
    if not allowed:
        return ["cache", "db", "vendor"]
    return allowed


def fetch_stooq_daily_csv(symbol: str, session: requests.Session) -> pd.DataFrame:
    """Fetch daily OHLCV from Stooq.

    If Stooq returns an HTML/rate-limit page or a non-standard payload, raise a ValueError
    with a short snippet for diagnosis. If pandas-datareader is installed, fall back to it.
    """
    url = f"https://stooq.com/q/d/l/?s={symbol}&i=d"
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36",
        "Accept": "text/csv,text/plain,*/*",
    }

    r = session.get(url, headers=headers, timeout=20)
    text = (r.text or "").strip()

    if r.status_code != 200:
        raise ValueError(f"HTTP {r.status_code} from Stooq")

    # Detect obvious HTML / bot-block pages
    if text[:1] == "<" or "<html" in text[:200].lower():
        snippet = text[:200].replace("\n", " ")
        raise ValueError(f"Stooq returned HTML (blocked/rate-limited). Snippet: {snippet}")

    # Parse CSV
    try:
        df = pd.read_csv(StringIO(text))
    except Exception as e:
        snippet = text[:200].replace("\n", " ")
        raise ValueError(f"CSV parse failed: {type(e).__name__}. Snippet: {snippet}")

    # Expected columns: Date, Open, High, Low, Close, Volume
    if "Date" not in df.columns:
        # Fallback if available
        if pdr is not None:
            try:
                d = pdr.DataReader(symbol, "stooq")
                d = d.reset_index()
                if "Date" in d.columns:
                    d["Date"] = pd.to_datetime(d["Date"])
                    d = d.sort_values("Date").reset_index(drop=True)
                    return d
            except Exception:
                pass

        snippet = text[:200].replace("\n", " ")
        raise ValueError(f"Unexpected Stooq response format. Snippet: {snippet}")

    df["Date"] = pd.to_datetime(df["Date"])
    df = df.sort_values("Date").reset_index(drop=True)
    return df


def fetch_yahoo_daily(symbol: str, period: str = "2y", start: str | None = None, end: str | None = None) -> pd.DataFrame:
    """Fetch daily OHLCV from Yahoo Finance via yfinance.

    Returns a DataFrame with columns: Date, Open, High, Low, Close, Volume.

    Notes:
    - yfinance can return MultiIndex columns in some versions.
    - the index name can be None (reset_index -> column named 'index').
    - columns can vary in casing; normalize defensively.
    """
    if yf is None:
        raise ValueError("yfinance not installed")

    t = symbol
    # Our pipeline uses stooq symbols like "aapl.us". Yahoo wants "AAPL".
    if t.endswith(".us"):
        t = t[:-3].upper()

    dl_kwargs = dict(
        tickers=t,
        interval="1d",
        auto_adjust=False,
        progress=False,
        threads=False,
    )
    # If start/end are provided, prefer range download (supports incremental refresh).
    if start is not None:
        dl_kwargs["start"] = start
        # yfinance end is exclusive; pass through if provided
        if end is not None:
            dl_kwargs["end"] = end
    else:
        dl_kwargs["period"] = period

    df = yf.download(**dl_kwargs)
    if df is None or len(df) == 0:
        raise ValueError("Yahoo returned no data")

    # Some yfinance versions return MultiIndex columns: ("Open", "AAPL")
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [c[0] for c in df.columns]

    df = df.reset_index()

    # Normalize the date column name
    if "Date" not in df.columns:
        if "Datetime" in df.columns:
            df = df.rename(columns={"Datetime": "Date"})
        elif "index" in df.columns:
            df = df.rename(columns={"index": "Date"})

    # Normalize OHLCV column names (case/space insensitive)
    rename_map: dict[str, str] = {}
    for c in list(df.columns):
        key = str(c).strip().lower().replace(" ", "")
        if key == "open":
            rename_map[c] = "Open"
        elif key == "high":
            rename_map[c] = "High"
        elif key == "low":
            rename_map[c] = "Low"
        elif key == "close":
            rename_map[c] = "Close"
        elif key == "volume":
            rename_map[c] = "Volume"

    if rename_map:
        df = df.rename(columns=rename_map)

    need = {"Date", "Open", "High", "Low", "Close", "Volume"}
    if not need.issubset(set(df.columns)):
        # Helpful error for debugging
        cols = ", ".join(map(str, df.columns))
        raise ValueError(f"Yahoo returned unexpected format. Columns: {cols}")

    df["Date"] = pd.to_datetime(df["Date"])
    df = df.sort_values("Date").reset_index(drop=True)
    return df[["Date", "Open", "High", "Low", "Close", "Volume"]]


def _safe_sym(ticker: str) -> str:
    return ticker.strip().upper().replace("/", "_").replace("^", "_").replace(":", "_")


def _cache_candidates(cache_dir: Path, ticker: str) -> list[Path]:
    """Return possible cached OHLCV paths for a ticker.

    We support HoneyDew naming: yahoo_<TICKER>_<PERIOD>_1d.csv plus legacy ohlcv_<TICKER>.csv.
    """
    safe = _safe_sym(ticker)
    cands: list[Path] = []
    # Prefer 1y then 2y then 6mo if multiple exist
    for period in ("1y", "2y", "6mo", "5y"):
        cands.append(cache_dir / f"yahoo_{safe}_{period}_1d.csv")
    cands.append(cache_dir / f"yahoo_{safe}_1y_1d.csv")
    cands.append(cache_dir / f"ohlcv_{safe}.csv")
    return [p for p in cands if p.exists()]


def _read_cached_ohlcv(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path)
    # Support both Date/Open/... and date/open/... formats
    if "date" in df.columns and "Date" not in df.columns:
        df = df.rename(columns={"date": "Date"})
    if "open" in df.columns and "Open" not in df.columns:
        df = df.rename(columns={"open": "Open", "high": "High", "low": "Low", "close": "Close", "volume": "Volume"})
    if "Date" in df.columns:
        df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    df = df.dropna(subset=["Date"]).sort_values("Date").reset_index(drop=True)
    # Keep only standard columns if present
    keep = [c for c in ["Date", "Open", "High", "Low", "Close", "Volume"] if c in df.columns]
    return df[keep].dropna().copy() if keep else df


def _is_cache_fresh(df: pd.DataFrame, max_age_days: int) -> bool:
    if df is None or df.empty or "Date" not in df.columns:
        return False
    maxd = pd.to_datetime(df["Date"]).max()
    if pd.isna(maxd):
        return False
    # Use UTC midnight for stability
    today = pd.Timestamp.now(tz="UTC").normalize()
    age_days = (today - pd.Timestamp(maxd).normalize()).days
    return age_days <= int(max_age_days)


def _apply_asof(df: pd.DataFrame, asof_date: str) -> pd.DataFrame:
    """Truncate OHLCV to rows with Date <= asof_date (YYYY-MM-DD)."""
    if not asof_date:
        return df
    a = pd.to_datetime(asof_date, errors="coerce")
    if pd.isna(a):
        raise ValueError(f"Invalid --asof-date '{asof_date}'. Expected YYYY-MM-DD")
    out = df.copy()
    out["Date"] = pd.to_datetime(out["Date"], errors="coerce")
    out = out[out["Date"] <= a.normalize()].copy()
    return out


def fetch_ohlcv_with_cache(
    ticker: str,
    source: str,
    lookback_days: int,
    cache_dir: Path | None,
    max_cache_age_days: int,
    refresh_buffer_bdays: int,
    session: requests.Session,
    source_order: list[str] | None = None,
) -> pd.DataFrame:
    """Fetch OHLCV with optional caching.

    If cache_dir is provided and cached data is fresh (<= max_cache_age_days), reuse it.
    Otherwise do an incremental refresh from (last_cached_date - refresh_buffer_bdays) to today and merge/dedupe into cache.
    """
    # Preferred path for legacy-modern parity:
    # Postgres first, vendor fallback.
    source_norm = str(source).strip().lower()
    if get_ohlcv_daily is not None:
        try:
            end_d = pd.Timestamp.now(tz="UTC").date()
            start_d = (pd.Timestamp(end_d) - pd.Timedelta(days=max(int(lookback_days), 365))).date()
            pref = "alphavantage" if source_norm == "alphavantage" else ("yahoo" if source_norm == "yahoo" else None)
            got = get_ohlcv_daily(
                [ticker],
                start_d,
                end_d,
                provider_preference=pref,
                source_order_override=(source_order if source_order else ["cache", "db", "vendor"]),
                allow_db_writes=False,
            )
            if got is not None and not got.empty:
                g = got.copy()
                g["ticker"] = g["ticker"].astype(str).str.upper().str.strip()
                g = g[g["ticker"] == str(ticker).strip().upper()].copy()
                if not g.empty:
                    g = g.rename(
                        columns={
                            "date": "Date",
                            "open": "Open",
                            "high": "High",
                            "low": "Low",
                            "close": "Close",
                            "volume": "Volume",
                        }
                    )
                    g["Date"] = pd.to_datetime(g["Date"], errors="coerce")
                    g = g.dropna(subset=["Date"]).sort_values("Date").drop_duplicates(subset=["Date"], keep="last")
                    g = g[["Date", "Open", "High", "Low", "Close", "Volume"]].copy()
                    if cache_dir is not None:
                        safe = _safe_sym(ticker)
                        period_name = "1y" if int(lookback_days) <= 400 else "2y"
                        out_path = cache_dir / f"yahoo_{safe}_{period_name}_1d.csv"
                        try:
                            g.to_csv(out_path, index=False)
                        except Exception:
                            pass
                    return g
        except Exception:
            pass

    cached_path: Path | None = None
    dfc: pd.DataFrame | None = None
    if cache_dir is not None:
        cands = _cache_candidates(cache_dir, ticker)
        if cands:
            cached_path = cands[0]
            try:
                dfc = _read_cached_ohlcv(cached_path)
                if _is_cache_fresh(dfc, max_cache_age_days):
                    return dfc
            except Exception:
                dfc = None

    # If we have stale cached data, do an incremental refresh instead of re-downloading the full history.
    if dfc is not None and not dfc.empty:
        try:
            last_dt = pd.to_datetime(dfc["Date"]).max()
            if pd.notna(last_dt):
                # Use a business-day buffer to handle revisions, missing bars, and corporate actions.
                buf = int(refresh_buffer_bdays)
                start_dt = (pd.Timestamp(last_dt).normalize() - pd.tseries.offsets.BDay(buf)).date().isoformat()
                # End is exclusive in yfinance; use tomorrow UTC date for a clean inclusive-today range.
                end_dt = (pd.Timestamp.now(tz="UTC").normalize() + pd.Timedelta(days=1)).date().isoformat()

                sym = stooq_symbol(ticker)
                if source_norm == "alphavantage":
                    # In AlphaVantage mode, do not call Yahoo fallback from legacy.
                    return dfc
                # Prefer Yahoo for incremental refresh stability.
                df_new = fetch_yahoo_daily(sym, start=start_dt, end=end_dt)

                # Merge, dedupe, and keep last observation per Date
                merged = pd.concat([dfc, df_new], ignore_index=True)
                merged["Date"] = pd.to_datetime(merged["Date"], errors="coerce")
                merged = merged.dropna(subset=["Date"]).sort_values("Date")
                merged = merged.drop_duplicates(subset=["Date"], keep="last").reset_index(drop=True)

                # Overwrite cache (canonical filename)
                if cache_dir is not None:
                    safe = _safe_sym(ticker)
                    period_name = "1y" if int(lookback_days) <= 400 else "2y"
                    out_path = cache_dir / f"yahoo_{safe}_{period_name}_1d.csv"
                    try:
                        merged.to_csv(out_path, index=False)
                    except Exception:
                        pass

                return merged
        except Exception:
            # If incremental refresh fails for any reason, fall back to full download below.
            pass

    # Download (prefer Yahoo for cache stability even if source is stooq)
    sym = stooq_symbol(ticker)
    if source_norm == "alphavantage":
        if dfc is not None and not dfc.empty:
            return dfc
        raise ValueError("No OHLCV rows from cache/db/vendor for source=alphavantage")
    if source_norm == "yahoo":
        df = fetch_yahoo_daily(sym, period="2y")
    else:
        # Stooq can rate-limit; fall back to Yahoo
        try:
            df = fetch_stooq_daily_csv(sym, session)
        except Exception:
            df = fetch_yahoo_daily(sym, period="2y")

    # Overwrite cache if enabled
    if cache_dir is not None:
        safe = _safe_sym(ticker)
        # Choose a canonical period name for filename (1y or 2y) based on lookback
        period_name = "1y" if int(lookback_days) <= 400 else "2y"
        out_path = cache_dir / f"yahoo_{safe}_{period_name}_1d.csv"
        try:
            df.to_csv(out_path, index=False)
        except Exception:
            pass

    return df


def true_range(high, low, prev_close):
    return np.maximum(high - low, np.maximum(np.abs(high - prev_close), np.abs(low - prev_close)))


def compute_metrics(df: pd.DataFrame, adv_window: int, atr_window: int, capability_window: int, vol_persist_window: int, vol_persist_mult: float) -> dict:
    df = df.copy()
    df["prev_close"] = df["Close"].shift(1)
    df["tr"] = true_range(df["High"].values, df["Low"].values, df["prev_close"].values)
    df["atr"] = df["tr"].rolling(atr_window).mean()

    adv = df["Volume"].rolling(adv_window).mean().iloc[-1]
    df["dollar_vol"] = df["Close"] * df["Volume"]
    adv_usd = df["dollar_vol"].rolling(adv_window).mean().iloc[-1]
    last_close = df["Close"].iloc[-1]
    atr = df["atr"].iloc[-1]
    atr_pct = float(atr / last_close) if (pd.notna(atr) and last_close > 0) else np.nan

    # Range efficiency proxy (simple): average daily range divided by ADV (scaled)
    daily_range = (df["High"] - df["Low"]).rolling(adv_window).mean().iloc[-1]
    range_eff = float(daily_range / adv) if (pd.notna(daily_range) and adv and adv > 0) else np.nan

    # Capability over last capability_window rows
    w = int(capability_window)
    tail = df.tail(w)
    hi = float(tail["High"].max())
    lo = float(tail["Low"].min())
    capability = float((hi - lo) / last_close) if last_close > 0 else np.nan

    # Volume persistence over last vol_persist_window rows
    vw = int(vol_persist_window)
    v_tail = df.tail(vw)
    thresh = float(adv * vol_persist_mult)
    vol_persist_60d = float((v_tail["Volume"] >= thresh).mean()) if (pd.notna(adv) and adv > 0 and len(v_tail) > 0) else np.nan

    return {
        "adv": float(adv) if pd.notna(adv) else np.nan,
        "adv_usd": float(adv_usd) if pd.notna(adv_usd) else np.nan,
        "atr_pct": float(atr_pct) if pd.notna(atr_pct) else np.nan,
        "range_eff": float(range_eff) if pd.notna(range_eff) else np.nan,
        "last_close": float(last_close),
        "last_date": df["Date"].iloc[-1].date().isoformat(),
        "capability": capability,
        "vol_persist_60d": vol_persist_60d,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--in-csv", required=True, type=str)
    ap.add_argument("--out-dir", required=True, type=str)
    ap.add_argument("--asof-date", type=str, default="", help="Optional as-of date (YYYY-MM-DD) for historical/parity runs. Truncates OHLCV to avoid lookahead.")
    ap.add_argument(
        "--cache-dir",
        type=str,
        default="",
        help="Optional OHLCV cache directory. If set, per-ticker Yahoo/Stooq OHLCV is reused when fresh and only refreshed when stale.",
    )
    ap.add_argument(
        "--max-cache-age-days",
        type=int,
        default=1,
        help="Max age (in days) of cached OHLCV allowed before forcing refresh. Default 1 keeps cache as close to live as possible.",
    )
    ap.add_argument(
        "--refresh-buffer-bdays",
        type=int,
        default=10,
        help="When cached OHLCV is stale, refresh only from (last_cached_date - this many business days) to today and merge/dedupe. Default 10.",
    )

    ap.add_argument("--lookback-days", type=int, default=120)
    ap.add_argument("--adv-window", type=int, default=20)
    ap.add_argument("--atr-window", type=int, default=14)

    ap.add_argument("--min-adv", type=float, default=2_000_000)     # liquidity floor
    ap.add_argument("--min-adv-usd", type=float, default=1_000_000, help="Minimum average daily dollar volume")
    ap.add_argument("--min-atr-pct", type=float, default=0.01)      # 1% ATR floor
    ap.add_argument("--max-atr-pct", type=float, default=0.08)      # 8% ATR cap
    ap.add_argument("--max-range-eff", type=float, default=5e-7)    # tune after 1 run

    ap.add_argument("--pause-sec", type=float, default=0.25)        # be polite to host
    ap.add_argument("--workers", type=int, default=1, help="Parallel workers for per-ticker OHLCV fetch/metric computation.")
    ap.add_argument("--max-stale-bdays", type=int, default=3, help="Drop ticker if last OHLCV bar is older than this many business days vs as-of date.")
    ap.add_argument("--dump-ohlcv-raw", type=int, default=1, choices=[0, 1], help="Write per-ticker OHLCV CSV snapshots to ohlcv_raw (1=yes, 0=no).")
    ap.add_argument(
        "--source",
        type=str,
        default="alphavantage",
        choices=["alphavantage", "stooq", "yahoo"],
        help="OHLCV source preference: 'alphavantage' (cache/db/vendor path), 'stooq', or 'yahoo'.",
    )
    ap.add_argument(
        "--source-order",
        type=str,
        default="cache,db,vendor",
        help="Shared accessor source order (comma list): cache,db,vendor",
    )
    ap.add_argument("--verbose", action="store_true")

    ap.add_argument("--latent-adv-mult", type=float, default=0.5, help="Allow ADV >= min_adv * latent_adv_mult if vol persistence also passes.")
    ap.add_argument("--vol-persist-window", type=int, default=60, help="Window (days) for volume persistence check.")
    ap.add_argument("--vol-persist-mult", type=float, default=0.6, help="Volume persistence threshold as a multiple of ADV.")
    ap.add_argument("--min-vol-persist", type=float, default=0.40, help="Minimum fraction of days in vol_persist_window where Volume >= ADV * vol_persist_mult.")
    ap.add_argument("--capability-window", type=int, default=60, help="Window (days) to estimate move capability via (high-low)/close.")
    ap.add_argument("--min-capability", type=float, default=0.25, help="Minimum capability over capability-window to avoid dead movers.")

    args = ap.parse_args()

    p = Params(
        in_csv=Path(args.in_csv).expanduser().resolve(),
        out_dir=Path(args.out_dir).expanduser().resolve(),
        asof_date=str(args.asof_date).strip(),
        lookback_days=args.lookback_days,
        adv_window=args.adv_window,
        atr_window=args.atr_window,
        min_adv=args.min_adv,
        min_atr_pct=args.min_atr_pct,
        max_atr_pct=args.max_atr_pct,
        max_range_eff=args.max_range_eff,
        pause_sec=args.pause_sec,
        latent_adv_mult=args.latent_adv_mult,
        vol_persist_window=args.vol_persist_window,
        vol_persist_mult=args.vol_persist_mult,
        min_vol_persist=args.min_vol_persist,
        capability_window=args.capability_window,
        min_capability=args.min_capability,
        min_adv_usd=args.min_adv_usd,
        source_order=_parse_source_order(args.source_order),
        max_stale_bdays=max(0, int(args.max_stale_bdays)),
    )

    cache_dir = Path(args.cache_dir).expanduser().resolve() if str(args.cache_dir).strip() else None
    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)

    p.out_dir.mkdir(parents=True, exist_ok=True)
    ohlcv_dir: Path | None = None
    if int(args.dump_ohlcv_raw) == 1:
        ohlcv_dir = p.out_dir.parent / "ohlcv_raw"
        ohlcv_dir.mkdir(parents=True, exist_ok=True)

    candidates = pd.read_csv(p.in_csv)
    if "issueSymbolIdentifier" not in candidates.columns:
        raise ValueError("Input CSV missing issueSymbolIdentifier")

    tickers = sorted(set(candidates["issueSymbolIdentifier"].astype(str).str.upper().str.strip()))
    carry_cols = [
        "week",
        "issueSymbolIdentifier",
        "ats_weekly_shares",
        "ats_weekly_trades",
        "avg_trade_size",
        "venue_count",
        "hist_mean",
        "hist_std_raw",
        "hist_std",
        "ats_conf",
        "ats_tier_used",
        "z_score",
        "percentile",
        "is_z_anomaly",
        "is_pct_anomaly",
        "insti_score",
        "signal_strength",
        "rv_score",
        "rv_long",
        "rv_short",
        "flow_state",
        "direction_bias",
        "part_score",
        "part_slope",
        "adv_usd20_prev",
        "market_cap",
        "atr20_pct",
        "relvol20",
        "relvol63",
        "week_rel_vol12",
        "week_z12",
        "wp4",
        "close",
        "volume",
        "rank",
    ]
    cand_meta = candidates.copy()
    cand_meta["ticker"] = cand_meta["issueSymbolIdentifier"].astype(str).str.upper().str.strip()
    keep_cols = ["ticker"] + [c for c in carry_cols if c in cand_meta.columns]
    cand_meta = cand_meta[keep_cols].drop_duplicates(subset=["ticker"], keep="first")
    rows = []

    def _process_one(inp: tuple[int, str]) -> dict | None:
        i, t = inp
        sym = stooq_symbol(t)
        try:
            with requests.Session() as sess:
                df = fetch_ohlcv_with_cache(
                    ticker=t,
                    source=args.source,
                    lookback_days=p.lookback_days,
                    cache_dir=cache_dir,
                    max_cache_age_days=args.max_cache_age_days,
                    refresh_buffer_bdays=args.refresh_buffer_bdays,
                    session=sess,
                    source_order=p.source_order,
                )
            df = _apply_asof(df, p.asof_date)
            if df is None or df.empty:
                return None
            if args.verbose and cache_dir is not None and i <= 30:
                try:
                    maxd = pd.to_datetime(df["Date"]).max().date().isoformat()
                    print(f"OHLCV {t}: max_date={maxd} (cache_dir={cache_dir})")
                except Exception:
                    pass

            # Hard stale-data guard: do not allow very old bars to flow into tradable universe.
            try:
                last_dt = pd.to_datetime(df["Date"], errors="coerce").max()
                asof_dt = pd.to_datetime(p.asof_date, errors="coerce") if p.asof_date else pd.Timestamp.now(tz="UTC").normalize()
                if pd.notna(last_dt) and pd.notna(asof_dt):
                    bdays = int(np.busday_count(np.datetime64(pd.Timestamp(last_dt).date()), np.datetime64(pd.Timestamp(asof_dt).date())))
                    bdays = max(0, bdays)
                    if bdays > int(p.max_stale_bdays):
                        if args.verbose and i <= 50:
                            print(f"DROP {t}: stale bars ({bdays} bdays > max {p.max_stale_bdays}), last_date={pd.Timestamp(last_dt).date()}, asof={pd.Timestamp(asof_dt).date()}")
                        return None
            except Exception:
                pass

            # Keep last N days only (speed + enough for ADV/ATR)
            df = df[df["Date"] >= (df["Date"].max() - pd.Timedelta(days=p.lookback_days))].copy()
            if len(df) < max(p.adv_window, p.atr_window) + 5:
                return None

            metrics = compute_metrics(df, p.adv_window, p.atr_window, p.capability_window, p.vol_persist_window, p.vol_persist_mult)
            metrics["ticker"] = t
            metrics["stooq_symbol"] = sym

            # Optional raw OHLCV dump for diagnostics.
            if ohlcv_dir is not None:
                df.to_csv(ohlcv_dir / f"{t}.csv", index=False)

            return metrics
        except Exception as e:
            if args.verbose and i <= 30:
                print(f"FAIL {t} -> {sym}: {type(e).__name__}: {e}")
            return None
        finally:
            if p.pause_sec > 0:
                time.sleep(p.pause_sec)

    work = list(enumerate(tickers, 1))
    workers = max(1, int(args.workers))
    if workers == 1:
        for it in work:
            m = _process_one(it)
            if m is not None:
                rows.append(m)
    else:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for m in ex.map(_process_one, work):
                if m is not None:
                    rows.append(m)

    out = pd.DataFrame(rows)
    if not out.empty and not cand_meta.empty:
        out["ticker"] = out["ticker"].astype(str).str.upper().str.strip()
        out = out.merge(cand_meta, on="ticker", how="left")

    # Ensure stable output schema even when no rows pass/download.
    base_cols = [
        "ticker",
        "stooq_symbol",
        "adv",
        "adv_usd",
        "atr_pct",
        "range_eff",
        "last_close",
        "last_date",
        "capability",
        "vol_persist_60d",
    ]
    for col in base_cols:
        if col not in out.columns:
            out[col] = np.nan

    # Output paths
    out_path_all = p.out_dir / f"step2_metrics_{p.in_csv.stem}.csv"
    out_path_pass = p.out_dir / f"step2_tradable_{p.in_csv.stem}.csv"

    # If nothing downloaded, write empty outputs and exit cleanly
    if out.empty:
        out.to_csv(out_path_all, index=False)
        out.to_csv(out_path_pass, index=False)
        print(f"Universe: {len(tickers)} tickers")
        print(f"No OHLCV data returned for this run (source={args.source}).")
        print("Likely causes: rate limit, network issue, or symbol mapping mismatch.")
        print(f"Metrics written: {out_path_all}")
        print(f"Tradable written: {out_path_pass}")
        return 0

    # Apply Step 2 filters with tiered liquidity and capability floor
    out["pass_adv_main"] = out["adv_usd"] >= p.min_adv_usd
    out["pass_adv_latent"] = (out["adv_usd"] >= (p.min_adv_usd * p.latent_adv_mult)) & (out["vol_persist_60d"] >= p.min_vol_persist)
    out["pass_adv"] = out["pass_adv_main"] | out["pass_adv_latent"]

    out["pass_atr"] = out["atr_pct"].between(p.min_atr_pct, p.max_atr_pct, inclusive="both")
    out["pass_eff"] = out["range_eff"] <= p.max_range_eff
    out["pass_capability"] = out["capability"] >= p.min_capability

    out["step2_pass"] = out["pass_adv"] & out["pass_atr"] & out["pass_eff"] & out["pass_capability"]
    tradable = out[out["step2_pass"]].copy()

    out.to_csv(out_path_all, index=False)
    tradable.to_csv(out_path_pass, index=False)

    print(f"Universe: {len(tickers)} tickers")
    print(f"Metrics written: {out_path_all}")
    print(f"Tradable written: {out_path_pass}")
    print(f"Pass ADV (main): {int(out['pass_adv_main'].sum())}")
    print(f"Pass ADV (latent): {int(out['pass_adv_latent'].sum())}")
    print(f"Pass ATR: {int(out['pass_atr'].sum())}")
    print(f"Pass Efficiency: {int(out['pass_eff'].sum())}")
    print(f"Pass Capability: {int(out['pass_capability'].sum())}")
    print(f"Tradable count: {len(tradable)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
