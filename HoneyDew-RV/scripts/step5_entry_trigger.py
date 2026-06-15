#!/usr/bin/env python3
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, date
import os
import uuid
from datetime import timezone
from pathlib import Path
from typing import Dict, Any, List
import subprocess
import re
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

try:
    import yfinance as yf
except ImportError as e:
    raise SystemExit("Missing dependency yfinance. Install: /usr/local/bin/python3 -m pip install yfinance") from e

try:
    from utilities.data_access.ohlcv_daily import get_ohlcv_daily
except Exception:
    get_ohlcv_daily = None
try:
    from utilities.alpha_vantage import fetch_raw as av_fetch_raw
except Exception:
    av_fetch_raw = None
try:
    from utilities.postgres import postgres_available, query_postgres_df_readonly
except Exception:
    postgres_available = None
    query_postgres_df_readonly = None
try:
    from utilities.earnings_calendar import get_earnings_calendar_rows
except Exception:
    get_earnings_calendar_rows = None


@dataclass
class Params:
    in_csv: Path
    out_dir: Path
    tier_mode: str
    asof_date: str
    scan_days: int
    lookback_days: int
    cons_bars: int
    buffer_pct: float
    accept_closes: int
    vol_ma: int
    vol_mult: float
    vwap_pin_pct: float
    pause_sec: float
    workers: int
    verbose: bool
    show_top: int
    enable_watchlist: bool
    range_max_pct: float
    breakout_range_max_pct: float  # NEW: hard max for breakout regime
    edge_pct: float
    vol_build_mult: float
    latent_vwap_min: float
    latent_compression_min: float
    latent_volpersist_min: float
    latent_absorption_min: int
    latent_trigger_bps: int
    min_days_between_signals: int
    buffer_atr_mult: float
    buffer_cap_pct: float  # NEW: cap for effective breakout buffer
    cache_dir: Path
    source_order: list[str]
    signals_log: Path
    skip_5b: bool
    max_anomaly_age_bdays: int
    anomaly_anchor_pre_bdays: int
    anomaly_anchor_post_bdays: int
    respect_behavior_bias: bool


def _parse_source_order(raw: str) -> list[str]:
    parts = [x.strip().lower() for x in str(raw).split(",") if x.strip()]
    allowed = [x for x in parts if x in {"cache", "db", "vendor"}]
    if not allowed:
        return ["cache", "db", "vendor"]
    return allowed


def parse_args() -> Params:
    ap = argparse.ArgumentParser(description="Step 5: Direction confirmation trigger (entry)")

    ap.add_argument("--in-csv", type=str, required=True, help="Step 3 ranked CSV (or Step 2 tradable CSV).")
    ap.add_argument("--out-dir", type=str, required=True, help="Output folder for Step 5 files.")
    ap.add_argument("--tier-mode", type=str, default="", choices=["T1", "T2", "t1", "t2"], help="Optional: tier label for defaults (T1/T2). Used only when --max-anomaly-age-bdays is not explicitly set.")
    ap.add_argument("--asof-date", type=str, default=date.today().isoformat(), help="As-of date (YYYY-MM-DD). Defaults to today.")
    ap.add_argument("--scan-days", type=int, default=1, help="If >1, scan the last N trading days (ending at asof-date or latest) and emit signals per day.")

    ap.add_argument("--lookback-days", type=int, default=365, help="Yahoo lookback window in days.")
    ap.add_argument("--cons-bars", type=int, default=10, help="Consolidation window bars (recent).")
    ap.add_argument("--buffer-pct", type=float, default=0.001, help="Break buffer (0.001 = 0.1%%).")
    ap.add_argument("--buffer-atr-mult", type=float, default=0.0, help="If >0, expand breakout triggers by max(buffer_pct, atr_pct*buffer_atr_mult). atr_pct comes from Step 3 (ATR/price).")
    ap.add_argument("--min-days-between-signals", type=int, default=0, help="If >0 and scan-days>1, suppress same-ticker repeated entry signals within this many calendar days.")
    ap.add_argument("--accept-closes", type=int, default=2, help="Consecutive closes beyond range for acceptance.")
    ap.add_argument("--vol-ma", type=int, default=20, help="Volume MA window.")
    ap.add_argument("--vol-mult", type=float, default=1.25, help="Volume expansion multiple vs vol MA.")
    ap.add_argument("--vwap-pin-pct", type=float, default=0.003, help="Pinned if abs(close-vwap)/close < this.")
    ap.add_argument("--pause-sec", type=float, default=0.0, help="Pause between tickers.")
    ap.add_argument("--workers", type=int, default=1, help="Parallel workers for per-ticker OHLCV fetch + feature evaluation.")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--show-top", type=int, default=25, help="Print top N signals for spot check.")

    ap.add_argument("--enable-watchlist", action="store_true", help="Also produce pre-break watchlist rows.")
    ap.add_argument("--range-max-pct", type=float, default=0.12, help="Max consolidation range as pct of price for watchlist.")
    ap.add_argument("--breakout-range-max-pct", type=float, default=0.15, help="BREAKOUT regime: hard max consolidation range as pct of price for entry signals.")
    ap.add_argument("--edge-pct", type=float, default=0.02, help="How close to range edge (pct) for watchlist.")
    ap.add_argument("--vol-build-mult", type=float, default=1.05, help="Mild volume build multiple vs vol MA for watchlist.")

    ap.add_argument("--latent-vwap-min", type=float, default=0.01, help="LATENT regime: minimum abs(vwap_dist_pct) to allow signal.")
    ap.add_argument("--latent-compression-min", type=float, default=20.0, help="LATENT regime: minimum compression_score from Step 3 (if present).")
    ap.add_argument("--latent-volpersist-min", type=float, default=0.60, help="LATENT regime: minimum vol_persist_60d from Step 3 (if present).")
    ap.add_argument("--latent-absorption-min", type=int, default=0, help="LATENT regime: minimum absorption_count from Step 3 (0 disables).")
    ap.add_argument("--latent-trigger-bps", type=int, default=20, help="LATENT regime: trigger offset in basis points (20 = 0.20%%).")
    ap.add_argument("--respect-behavior-bias", type=int, default=1, choices=[0, 1], help="LATENT regime: enforce Step3 behavior_bias direction (1=yes, 0=no).")
    ap.add_argument("--buffer-cap-pct", type=float, default=0.02, help="Cap the effective breakout buffer (pct). Helps avoid late entries when ATR widening is large.")
    ap.add_argument("--cache-dir", type=str, default="", help="Optional cache folder for per-ticker OHLCV CSVs to stabilize repeated runs.")
    ap.add_argument("--source-order", type=str, default="cache,db,vendor", help="Shared accessor source order (comma list): cache,db,vendor")
    ap.add_argument("--signals-log", type=str, default="", help="Optional path to a single append-only signals log (Parquet preferred). If unset, defaults to HoneyDew/data/signals/step5_log.parquet.")
    ap.add_argument(
        "--skip-5b",
        action="store_true",
        help="If set, do not auto-run Step 5b enrichment after Step 5 completes.",
    )
    ap.add_argument("--max-anomaly-age-bdays", type=int, default=-1, help="Max business days since anomaly_week_end_date before suppressing signals (0 disables). Default -1 = AUTO: T1->25, T2->40.")
    ap.add_argument("--anomaly-anchor-pre-bdays", type=int, default=5, help="Business-day buffer before anomaly_week_end_date when building the anchor window.")
    ap.add_argument("--anomaly-anchor-post-bdays", type=int, default=25, help="Business-day window after anomaly_week_end_date allowed for entries before the anomaly is treated as stale.")

    a = ap.parse_args()
    p = Params(
        in_csv=Path(a.in_csv),
        out_dir=Path(a.out_dir),
        tier_mode=str(a.tier_mode).strip(),
        asof_date=str(a.asof_date).strip(),
        scan_days=int(a.scan_days),
        lookback_days=int(a.lookback_days),
        cons_bars=int(a.cons_bars),
        buffer_pct=float(a.buffer_pct),
        accept_closes=int(a.accept_closes),
        vol_ma=int(a.vol_ma),
        vol_mult=float(a.vol_mult),
        vwap_pin_pct=float(a.vwap_pin_pct),
        pause_sec=float(a.pause_sec),
        workers=max(1, int(a.workers)),
        verbose=bool(a.verbose),
        show_top=int(a.show_top),
        enable_watchlist=bool(a.enable_watchlist),
        range_max_pct=float(a.range_max_pct),
        breakout_range_max_pct=float(a.breakout_range_max_pct),
        edge_pct=float(a.edge_pct),
        vol_build_mult=float(a.vol_build_mult),
        latent_vwap_min=float(a.latent_vwap_min),
        latent_compression_min=float(a.latent_compression_min),
        latent_volpersist_min=float(a.latent_volpersist_min),
        latent_absorption_min=int(a.latent_absorption_min),
        latent_trigger_bps=int(a.latent_trigger_bps),
        min_days_between_signals=int(a.min_days_between_signals),
        buffer_atr_mult=float(a.buffer_atr_mult),
        buffer_cap_pct=float(a.buffer_cap_pct),
        cache_dir=Path(a.cache_dir) if str(a.cache_dir).strip() else Path(""),
        source_order=_parse_source_order(a.source_order),
        signals_log=Path(a.signals_log) if str(a.signals_log).strip() else Path(""),
        skip_5b=bool(a.skip_5b),
        max_anomaly_age_bdays=int(a.max_anomaly_age_bdays),
        anomaly_anchor_pre_bdays=int(a.anomaly_anchor_pre_bdays),
        anomaly_anchor_post_bdays=int(a.anomaly_anchor_post_bdays),
        respect_behavior_bias=bool(int(a.respect_behavior_bias)),
    )

    # Auto-detect tier_mode from the input CSV filename if not explicitly provided.
    # This prevents tier_mode from becoming UNK and avoids accidental dedupe collisions in the universe log.
    if not (p.tier_mode or "").strip():
        stem = (p.in_csv.stem or "").upper()
        # Prefer explicit tokens like _T1 / _T2, but fall back to any whole-word T1/T2.
        if "_T1" in stem or re.search(r"(^|[^A-Z0-9])T1([^A-Z0-9]|$)", stem):
            p.tier_mode = "T1"
        elif "_T2" in stem or re.search(r"(^|[^A-Z0-9])T2([^A-Z0-9]|$)", stem):
            p.tier_mode = "T2"

    # Tier-based defaulting for anomaly age (does NOT change scoring/ranking logic)
    if p.max_anomaly_age_bdays is None or int(p.max_anomaly_age_bdays) < 0:
        tm = (p.tier_mode or "").strip().upper()
        p.max_anomaly_age_bdays = 40 if tm == "T2" else 25

    # (Small safety) Ensure --scan-days 0 behaves like 1 (a single as-of snapshot)
    if p.scan_days is None or int(p.scan_days) <= 0:
        p.scan_days = 1

    return p


def _sleep(sec: float) -> None:
    if sec and sec > 0:
        import time
        time.sleep(sec)


def _safe_sql_ident(name: str, default: str) -> str:
    s = str(name or "").strip()
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", s):
        return s
    return default


def _query_earnings_calendar_rows(
    tickers: List[str],
    *,
    asof_date: str,
    min_signal_date: date,
    table_name: str,
) -> pd.DataFrame:
    cols = ["ticker", "report_date"]
    if not tickers or postgres_available is None or query_postgres_df_readonly is None:
        return pd.DataFrame(columns=cols)
    try:
        if not postgres_available():
            return pd.DataFrame(columns=cols)
    except Exception:
        return pd.DataFrame(columns=cols)

    uniq = sorted({str(t).strip().upper() for t in tickers if str(t).strip()})
    if not uniq:
        return pd.DataFrame(columns=cols)

    asof_ts = pd.to_datetime(asof_date, errors="coerce")
    asof_dt = pd.Timestamp(asof_ts).date() if not pd.isna(asof_ts) else date.today()
    table = _safe_sql_ident(table_name, "av_earnings_calendar_daily")
    q = f"""
        SELECT
            ticker,
            report_date
        FROM public.{table}
        WHERE ticker = ANY(%s)
          AND report_date >= %s
          AND first_seen_asof <= %s
          AND last_seen_asof >= %s
        ORDER BY ticker, report_date
    """
    try:
        got = query_postgres_df_readonly(q, params=[list(uniq), min_signal_date, asof_dt, asof_dt])
    except Exception:
        return pd.DataFrame(columns=cols)
    if got is None or got.empty:
        return pd.DataFrame(columns=cols)

    out = got.copy()
    out["ticker"] = out.get("ticker", "").astype(str).str.strip().str.upper()
    out["report_date"] = pd.to_datetime(out.get("report_date"), errors="coerce").dt.normalize()
    out = out.dropna(subset=["ticker", "report_date"]).drop_duplicates(subset=["ticker", "report_date"], keep="first")
    out = out.sort_values(["ticker", "report_date"], ascending=[True, True]).reset_index(drop=True)
    return out[["ticker", "report_date"]]


def _attach_next_earnings_date_from_db(df: pd.DataFrame, *, asof_date: str, verbose: bool = False) -> pd.DataFrame:
    out = df.copy()
    if "next_earnings_date" not in out.columns:
        out["next_earnings_date"] = ""
    if out.empty or "ticker" not in out.columns:
        return out

    signal_dt = pd.to_datetime(out.get("signal_date"), errors="coerce").dt.normalize()
    if signal_dt.isna().all() and "last_date" in out.columns:
        signal_dt = pd.to_datetime(out.get("last_date"), errors="coerce").dt.normalize()

    left = pd.DataFrame(
        {
            "_row_id": out.index,
            "ticker": out.get("ticker", "").astype(str).str.strip().str.upper(),
            "signal_date": signal_dt,
        }
    )
    left = left.dropna(subset=["ticker", "signal_date"]).sort_values(["signal_date", "ticker"], ascending=[True, True])
    if left.empty:
        return out

    min_signal_date = pd.Timestamp(left["signal_date"].min()).date()
    table_name = os.getenv("HD_EARNINGS_TABLE", "av_earnings_calendar_daily")
    if get_earnings_calendar_rows is not None:
        cal = get_earnings_calendar_rows(
            left["ticker"].dropna().astype(str).tolist(),
            asof_date=asof_date,
            min_signal_date=min_signal_date,
            table_name=table_name,
        )
    else:
        cal = _query_earnings_calendar_rows(
            tickers=left["ticker"].dropna().astype(str).tolist(),
            asof_date=asof_date,
            min_signal_date=min_signal_date,
            table_name=table_name,
        )
    if cal.empty:
        if verbose:
            print(f"Step5 earnings lookup: no rows from public.{_safe_sql_ident(table_name, 'av_earnings_calendar_daily')} for asof={asof_date}")
        return out

    joined = pd.merge_asof(
        left.sort_values(["signal_date", "ticker"]),
        cal.sort_values(["report_date", "ticker"]),
        by="ticker",
        left_on="signal_date",
        right_on="report_date",
        direction="forward",
        allow_exact_matches=True,
    )

    calc_next = pd.Series(pd.NaT, index=out.index, dtype="datetime64[ns]")
    ridx = joined["_row_id"].values
    calc_next.loc[ridx] = joined["report_date"].values

    cur_next = pd.to_datetime(out.get("next_earnings_date"), errors="coerce")
    final_next = cur_next.where(cur_next.notna(), calc_next)
    out["next_earnings_date"] = pd.to_datetime(final_next, errors="coerce").dt.strftime("%Y-%m-%d")
    out.loc[pd.to_datetime(final_next, errors="coerce").isna(), "next_earnings_date"] = ""

    if verbose:
        hits = int(pd.to_datetime(out["next_earnings_date"], errors="coerce").notna().sum())
        print(f"Step5 earnings lookup: populated {hits}/{len(out)} next_earnings_date rows")
    return out


def _safe_num(v: Any) -> float | None:
    x = pd.to_numeric(v, errors="coerce")
    if pd.isna(x):
        return None
    return float(x)


def _extract_quick_ratio(payload: Dict[str, Any]) -> tuple[float | None, str]:
    if not isinstance(payload, dict):
        return None, ""
    q = payload.get("quarterlyReports", [])
    if not isinstance(q, list) or not q:
        return None, ""

    best = None
    best_dt = pd.NaT
    for rec in q:
        if not isinstance(rec, dict):
            continue
        d = pd.to_datetime(rec.get("fiscalDateEnding"), errors="coerce")
        if best is None:
            best, best_dt = rec, d
            continue
        if pd.isna(best_dt) and not pd.isna(d):
            best, best_dt = rec, d
            continue
        if (not pd.isna(d)) and (pd.isna(best_dt) or d > best_dt):
            best, best_dt = rec, d

    if best is None:
        return None, ""

    assets = _safe_num(best.get("totalCurrentAssets"))
    inv = _safe_num(best.get("inventory"))
    cash = _safe_num(best.get("cashAndCashEquivalentsAtCarryingValue"))
    recv = _safe_num(best.get("currentNetReceivables"))
    liab = _safe_num(best.get("totalCurrentLiabilities"))
    fiscal = pd.to_datetime(best.get("fiscalDateEnding"), errors="coerce")
    fiscal_txt = fiscal.strftime("%Y-%m-%d") if not pd.isna(fiscal) else ""

    if liab is None or liab <= 0:
        return None, fiscal_txt

    # Primary (Finviz/Yahoo-aligned): (Current Assets - Inventory) / Current Liabilities.
    if assets is not None:
        quick_assets = assets - (inv if inv is not None else 0.0)
        if quick_assets < 0:
            quick_assets = assets
        return (quick_assets / liab), fiscal_txt

    # Fallback when totalCurrentAssets is unavailable.
    if cash is None:
        return None, fiscal_txt
    if recv is None:
        return (cash / liab), fiscal_txt
    return ((cash + recv) / liab), fiscal_txt


def _attach_quick_ratio_from_av(
    df: pd.DataFrame,
    *,
    verbose: bool = False,
    only_entry_watch: bool = True,
) -> pd.DataFrame:
    out = df.copy()
    if "quick_ratio" not in out.columns:
        out["quick_ratio"] = np.nan
    if "quick_ratio_fiscal_date" not in out.columns:
        out["quick_ratio_fiscal_date"] = ""
    if out.empty or "ticker" not in out.columns or av_fetch_raw is None:
        return out

    if only_entry_watch:
        entry_s = pd.to_numeric(out.get("entry_signal", 0), errors="coerce").fillna(0).astype(int)
        watch_s = pd.to_numeric(out.get("watch_signal", 0), errors="coerce").fillna(0).astype(int)
        mask = (entry_s == 1) | (watch_s == 1)
    else:
        mask = pd.Series(True, index=out.index)

    if not mask.any():
        return out

    tser = out.loc[mask, "ticker"].astype(str).str.strip().str.upper()
    tickers = sorted(set(t for t in tser.tolist() if t))
    if not tickers:
        return out

    qr_map: Dict[str, float] = {}
    fd_map: Dict[str, str] = {}
    for t in tickers:
        try:
            payload = av_fetch_raw("BALANCE_SHEET", {"symbol": t})
            qr, fd = _extract_quick_ratio(payload if isinstance(payload, dict) else {})
            if qr is not None and np.isfinite(float(qr)):
                qr_map[t] = float(qr)
            if fd:
                fd_map[t] = str(fd)
        except Exception:
            # Keep Step5 deterministic even if vendor call fails/throttles.
            continue

    allow_yahoo_fallback = str(os.getenv("HD_QUICK_RATIO_ALLOW_YAHOO_FALLBACK", "1")).strip().lower() in {"1", "true", "yes", "y", "on"}
    if allow_yahoo_fallback and yf is not None:
        remain = [t for t in tickers if t not in qr_map]
        for t in remain:
            try:
                info = yf.Ticker(t).info or {}
            except Exception:
                continue
            qr = _safe_num(info.get("quickRatio"))
            if qr is None:
                qr = _safe_num(info.get("currentRatio"))
            if qr is not None and np.isfinite(float(qr)):
                qr_map[t] = float(qr)
            fd = pd.to_datetime(info.get("mostRecentQuarter"), errors="coerce")
            if not pd.isna(fd):
                fd_map.setdefault(t, fd.strftime("%Y-%m-%d"))

    if not qr_map and not fd_map:
        if verbose:
            print("Step5 quick_ratio lookup: no usable BALANCE_SHEET rows")
        return out

    t_norm = out["ticker"].astype(str).str.strip().str.upper()
    out.loc[mask, "quick_ratio"] = t_norm[mask].map(qr_map).astype(float)
    out.loc[mask, "quick_ratio_fiscal_date"] = t_norm[mask].map(fd_map).fillna("").astype(str)
    if verbose:
        hit_qr = int(pd.to_numeric(out.loc[mask, "quick_ratio"], errors="coerce").notna().sum())
        print(f"Step5 quick_ratio lookup: populated {hit_qr}/{int(mask.sum())} rows")
    return out


# === Run identifier helpers ===
def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _new_run_id() -> str:
    # Short, filesystem-safe run id
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{ts}_{uuid.uuid4().hex[:8]}"


def load_universe(p: Params) -> pd.DataFrame:
    empty_cols = [
        "ticker",
        "fetch_symbol",
        "lane",
        "latent_ok",
        "compression_score",
        "vol_persist_60d",
        "absorption_count",
        "behavior_bias",
        "atr_pct",
        "anomaly_week_end_date",
        "z_score",
        "percentile",
        "signal_strength",
        "rv_score",
        "rv_long",
        "rv_short",
        "flow_state",
        "direction_bias",
        "part_score",
        "part_slope",
        "relvol20",
        "relvol63",
        "week_rel_vol12",
        "week_z12",
        "wp4",
        "market_cap",
        "adv_usd20_prev",
        "atr20_pct",
    ]
    try:
        if not p.in_csv.exists() or p.in_csv.stat().st_size == 0:
            return pd.DataFrame(columns=empty_cols)
    except Exception:
        pass

    try:
        df = pd.read_csv(p.in_csv)
    except pd.errors.EmptyDataError:
        return pd.DataFrame(columns=empty_cols)

    if df is None or len(df) == 0:
        return pd.DataFrame(columns=empty_cols)

    if "yahoo_symbol" in df.columns:
        df["fetch_symbol"] = df["yahoo_symbol"].astype(str)
    elif "ticker" in df.columns:
        df["fetch_symbol"] = df["ticker"].astype(str)
    else:
        # Keep pipeline resilient when upstream writes placeholder/empty files.
        return pd.DataFrame(columns=empty_cols)
    df["ticker"] = df.get("ticker", df["fetch_symbol"]).astype(str)
    # Preserve Step 3 / Step 2 metadata if present (used for regime routing)
    for c in [
        "lane",
        "latent_ok",
        "compression_score",
        "vol_persist_60d",
        "absorption_count",
        "behavior_bias",
        "atr_pct",
        "anomaly_week_end_date",
        "z_score",
        "percentile",
        "signal_strength",
        "rv_score",
        "rv_long",
        "rv_short",
        "flow_state",
        "direction_bias",
        "part_score",
        "part_slope",
        "relvol20",
        "relvol63",
        "week_rel_vol12",
        "week_z12",
        "wp4",
        "market_cap",
        "adv_usd20_prev",
        "atr20_pct",
    ]:
        if c not in df.columns:
            df[c] = np.nan
    return df


def _normalize_ohlcv_frame(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or len(df) == 0:
        raise ValueError("OHLCV frame is empty")
    d = df.copy()
    if "Date" in d.columns and "date" not in d.columns:
        d = d.rename(columns={"Date": "date"})
    if "Open" in d.columns and "open" not in d.columns:
        d = d.rename(columns={"Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "volume"})
    if "date" not in d.columns and d.index.name in {"Date", "date"}:
        d = d.reset_index().rename(columns={d.index.name: "date"})
    if "date" not in d.columns and isinstance(d.index, pd.DatetimeIndex):
        d = d.reset_index().rename(columns={"index": "date"})
    cols = {c.lower(): c for c in d.columns}
    req = ["date", "open", "high", "low", "close", "volume"]
    if not all(k in cols for k in req):
        raise ValueError(f"OHLCV missing required columns. Columns: {list(d.columns)}")
    d = d.rename(
        columns={
            cols["date"]: "date",
            cols["open"]: "open",
            cols["high"]: "high",
            cols["low"]: "low",
            cols["close"]: "close",
            cols["volume"]: "volume",
        }
    )
    d["date"] = pd.to_datetime(d["date"], errors="coerce")
    if hasattr(d["date"].dt, "tz"):
        try:
            d["date"] = d["date"].dt.tz_convert(None)
        except Exception:
            try:
                d["date"] = d["date"].dt.tz_localize(None)
            except Exception:
                pass
    d = d[["date", "open", "high", "low", "close", "volume"]].copy()
    d = d.dropna(subset=["date", "open", "high", "low", "close", "volume"])
    d = d.sort_values("date").drop_duplicates(subset=["date"], keep="last")
    return d


# Helper: Filter OHLCV to rows with date <= asof_date (YYYY-MM-DD)
def apply_asof(df: pd.DataFrame, asof_date: str) -> pd.DataFrame:
    """Filter OHLCV to rows with date <= asof_date (YYYY-MM-DD)."""
    if not asof_date:
        return df
    try:
        a = pd.to_datetime(asof_date).normalize()
    except Exception:
        raise ValueError(f"Invalid --asof-date '{asof_date}'. Expected YYYY-MM-DD")
    d = df.copy()
    d["date"] = pd.to_datetime(d["date"])
    d = d[d["date"] <= a].copy()
    d = d.sort_values("date")
    return d


# New helpers for anomaly date parsing and business-day counting
def _to_date(x: Any) -> pd.Timestamp | None:
    """Parse a date-like value into a normalized pandas Timestamp, or None."""
    try:
        if x is None or (isinstance(x, float) and np.isnan(x)):
            return None
        s = str(x).strip()
        if not s:
            return None
        return pd.to_datetime(s).normalize()
    except Exception:
        return None


def business_days_between(d0: pd.Timestamp, d1: pd.Timestamp) -> int:
    """Return business-day distance from d0 to d1 (d1 - d0)."""
    try:
        a = np.datetime64(d0.date())
        b = np.datetime64(d1.date())
        return int(np.busday_count(a, b))
    except Exception:
        # Fallback: calendar days
        return int((d1 - d0).days)


def fetch_ohlcv_cached(
    symbol: str,
    lookback_days: int,
    cache_dir: Path,
    source_order: list[str] | None = None,
    retries: int = 3,
    retry_sleep: float = 0.75,
) -> pd.DataFrame:
    """Fetch OHLCV from cache if available and fresh; otherwise download and cache.

    Cache is per-symbol CSV. If cache exists and its max(date) is within 2 days of today,
    we reuse it to stabilize repeated runs (Yahoo transient empty replies).
    """
    # Preferred path: shared cache -> Postgres -> vendor.
    if get_ohlcv_daily is not None:
        try:
            s = str(symbol).strip().upper()
            candidates = [s, s.replace("-", ".")]
            if s.endswith(".US"):
                candidates.append(s[:-3])
            end_d = pd.Timestamp.now(tz="UTC").date()
            start_d = (pd.Timestamp(end_d) - pd.Timedelta(days=max(int(lookback_days), 365))).date()
            for tkr in dict.fromkeys([c for c in candidates if c]):
                got = get_ohlcv_daily(
                    [tkr],
                    start_d,
                    end_d,
                    provider_preference="alphavantage",
                    source_order_override=(source_order if source_order else ["cache", "db", "vendor"]),
                    allow_db_writes=False,
                )
                if got is None or got.empty:
                    continue
                g = got.copy()
                g["ticker"] = g["ticker"].astype(str).str.upper().str.strip()
                g = g[g["ticker"] == tkr].copy()
                if g.empty:
                    continue
                g = _normalize_ohlcv_frame(g)
                if lookback_days and lookback_days > 0:
                    cutoff = g["date"].max() - pd.Timedelta(days=lookback_days)
                    g = g[g["date"] >= cutoff].copy()
                if not g.empty:
                    if cache_dir and str(cache_dir) not in [".", ""]:
                        safe = symbol.replace("/", "_").replace("^", "_")
                        primary = cache_dir / f"yahoo_{safe}_1y_1d.csv"
                        try:
                            g.to_csv(primary, index=False)
                        except Exception:
                            pass
                    return g
        except Exception:
            pass

    cache_path = None
    if cache_dir and str(cache_dir) not in [".", ""]:
        cache_dir.mkdir(parents=True, exist_ok=True)
        safe = symbol.replace("/", "_").replace("^", "_")
        # Prefer the same cache naming convention used across HoneyDew
        primary = cache_dir / f"yahoo_{safe}_1y_1d.csv"
        legacy = cache_dir / f"ohlcv_{safe}.csv"
        cache_path = primary if primary.exists() else legacy
        if cache_path.exists():
            try:
                c = _normalize_ohlcv_frame(pd.read_csv(cache_path))
                if len(c) > 0:
                    maxd = c["date"].max().normalize()
                    today = pd.Timestamp.now(tz="UTC").normalize()
                    # consider fresh if within 2 calendar days
                    if (today - maxd).days <= 2:
                        # apply lookback truncation consistently
                        if lookback_days and lookback_days > 0:
                            cutoff = c["date"].max() - pd.Timedelta(days=lookback_days)
                            c = c[c["date"] >= cutoff].copy()
                        return c
            except Exception:
                pass

    last_err: Exception | None = None
    for i in range(max(1, retries)):
        try:
            df = fetch_ohlcv_yahoo(symbol, lookback_days)
            df = _normalize_ohlcv_frame(df)
            if cache_dir and str(cache_dir) not in [".", ""]:
                safe = symbol.replace("/", "_").replace("^", "_")
                primary = cache_dir / f"yahoo_{safe}_1y_1d.csv"
                # Always write to the preferred name going forward
                try:
                    df.to_csv(primary, index=False)
                except Exception:
                    pass
            return df
        except Exception as e:
            last_err = e
            if i < retries - 1:
                import time
                time.sleep(retry_sleep)

    # If download failed but cache exists, fall back to cache even if stale
    if cache_dir and str(cache_dir) not in [".", ""]:
        safe = symbol.replace("/", "_").replace("^", "_")
        primary = cache_dir / f"yahoo_{safe}_1y_1d.csv"
        legacy = cache_dir / f"ohlcv_{safe}.csv"
        fallback_path = primary if primary.exists() else legacy
        if fallback_path.exists():
            c = _normalize_ohlcv_frame(pd.read_csv(fallback_path))
            if lookback_days and lookback_days > 0:
                cutoff = c["date"].max() - pd.Timedelta(days=lookback_days)
                c = c[c["date"] >= cutoff].copy()
            return c

    raise last_err if last_err is not None else ValueError("Unknown download failure")


def fetch_ohlcv_yahoo(symbol: str, lookback_days: int) -> pd.DataFrame:
    df = yf.download(
        symbol,
        period="2y",
        interval="1d",
        auto_adjust=False,
        progress=False,
        threads=False,
    )
    if df is None or len(df) == 0:
        raise ValueError("No Yahoo rows returned")

    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [c[0] for c in df.columns]

    df = df.reset_index()
    cols = {c.lower(): c for c in df.columns}
    req = ["date", "open", "high", "low", "close", "volume"]
    if not all(k in cols for k in req):
        raise ValueError("Yahoo returned unexpected format")

    df = df.rename(
        columns={
            cols["date"]: "date",
            cols["open"]: "open",
            cols["high"]: "high",
            cols["low"]: "low",
            cols["close"]: "close",
            cols["volume"]: "volume",
        }
    )
    df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values("date").dropna(subset=["open", "high", "low", "close", "volume"])

    if lookback_days and lookback_days > 0:
        cutoff = df["date"].max() - pd.Timedelta(days=lookback_days)
        df = df[df["date"] >= cutoff].copy()

    return df


def anchored_vwap(df: pd.DataFrame) -> float:
    tp = (df["high"] + df["low"] + df["close"]) / 3.0
    pv = (tp * df["volume"]).sum()
    vv = df["volume"].sum()
    if vv <= 0:
        return np.nan
    return float(pv / vv)


def acceptance_ok(closes: np.ndarray, level: float, side: str, k: int) -> bool:
    if len(closes) < k:
        return False
    lastk = closes[-k:]
    if side == "LONG":
        return bool(np.all(lastk > level))
    if side == "SHORT":
        return bool(np.all(lastk < level))
    return False


def compute_entry_features_breakout(df: pd.DataFrame, p: Params, meta: Dict[str, Any]) -> Dict[str, Any]:
    # BREAKOUT regime: require tight range, edge, breakout, vol expansion.
    # We evaluate signals "as-of" the last bar in df.
    # Key backtest fix: define the consolidation range on bars *before* the acceptance window,
    # then check acceptance on the last `accept_closes` bars. This prevents the range from
    # sliding forward and invalidating acceptance.

    k = max(1, int(p.accept_closes))
    need = max(p.cons_bars + k + 2, p.vol_ma + k + 5)
    if len(df) < need:
        return {"ok": False, "reason": f"insufficient_bars({len(df)})"}

    d = df.copy().sort_values("date")

    # Split into:
    # - pre: everything before the acceptance window (used to define consolidation and vol MA)
    # - accept_win: last k bars (used for acceptance)
    pre = d.iloc[:-(k)].copy()
    accept_win = d.iloc[-k:].copy()

    if len(pre) < max(p.cons_bars + 1, p.vol_ma + 1):
        return {"ok": False, "reason": f"insufficient_pre_bars({len(pre)})"}

    # Prefer anchoring the consolidation window to the ATS anomaly week if provided.
    # This reduces temporal mismatch between weekly ATS positioning and daily entry triggers.
    # If anomaly_anchor_pre_bdays / anomaly_anchor_post_bdays are set, we *prefer* an anchored
    # window defined around the anomaly week-end date.
    anomaly_dt = _to_date(meta.get("anomaly_week_end_date"))
    cons = None
    if anomaly_dt is not None:
        try:
            # Work in the PRE portion (everything before acceptance window) to avoid leakage.
            pre2 = pre.copy().reset_index(drop=True)
            pre2["date"] = pd.to_datetime(pre2["date"]).dt.normalize()

            pre_b = max(0, int(getattr(p, "anomaly_anchor_pre_bdays", 0) or 0))
            post_b = max(0, int(getattr(p, "anomaly_anchor_post_bdays", 0) or 0))

            # If post_b is provided, we treat an anomaly as stale for anchoring if the as-of date
            # is beyond anomaly_dt + post_b business days.
            if post_b > 0:
                try:
                    # Use last date available in PRE (not including acceptance window)
                    last_pre_dt = pd.to_datetime(pre2["date"].iloc[-1]).normalize()
                    age_pre = business_days_between(anomaly_dt, last_pre_dt)
                    if age_pre > post_b:
                        cons = None
                except Exception:
                    pass

            if cons is None:
                # Preferred anchored window start date
                start_dt = anomaly_dt
                if pre_b > 0:
                    try:
                        start_dt = pd.bdate_range(end=anomaly_dt, periods=pre_b + 1, freq="B")[0].normalize()
                    except Exception:
                        start_dt = anomaly_dt

                # Prefer using the window [start_dt, anomaly_dt] on PRE bars.
                w = pre2[(pre2["date"] >= start_dt) & (pre2["date"] <= anomaly_dt)].copy()
                if w is not None and len(w) >= max(5, int(p.cons_bars)):
                    cons = pre.iloc[w.index.min() : w.index.max() + 1].copy()
                else:
                    # Fallback: fixed bar window ending at last bar <= anomaly_dt
                    idx = pre2.index[pre2["date"] <= anomaly_dt]
                    if len(idx) > 0:
                        end_i = int(idx.max())
                        start_i = max(0, end_i - int(p.cons_bars) + 1)
                        if end_i - start_i + 1 >= int(p.cons_bars):
                            cons = pre.iloc[start_i : end_i + 1].copy()
        except Exception:
            cons = None

    if cons is None:
        # Default behavior: most recent consolidation window ending right before acceptance window
        cons = pre.iloc[-p.cons_bars:].copy()

    # Define range from consolidation
    range_high = float(cons["high"].max())
    range_low = float(cons["low"].min())

    # Triggers with buffer
    eff_buffer = float(p.buffer_pct)
    # Optional ATR-based widening (atr_pct expected as ATR/price, e.g., 0.06 = 6%)
    try:
        atr_pct = meta.get("atr_pct")
        atr_pct_v = float(atr_pct) if (atr_pct is not None and not pd.isna(atr_pct)) else float("nan")
    except Exception:
        atr_pct_v = float("nan")

    buffer_source = "PCT"
    if p.buffer_atr_mult and p.buffer_atr_mult > 0 and np.isfinite(atr_pct_v) and atr_pct_v > 0:
        if atr_pct_v * float(p.buffer_atr_mult) > float(p.buffer_pct):
            buffer_source = "ATR"
        eff_buffer = max(eff_buffer, atr_pct_v * float(p.buffer_atr_mult))
    # Apply cap to eff_buffer regardless of buffer_source
    eff_buffer = min(eff_buffer, float(p.buffer_cap_pct))

    long_trigger = range_high * (1.0 + eff_buffer)
    short_trigger = range_low * (1.0 - eff_buffer)

    # Use the last bar (as-of) for snapshot outputs
    last_row = d.iloc[-1]
    last_close = float(last_row["close"])
    last_vol = float(last_row["volume"])

    range_pct = float((range_high - range_low) / last_close) if last_close != 0 else np.nan

    # Apply hard max range gate for breakout regime
    if np.isfinite(range_pct) and range_pct > p.breakout_range_max_pct:
        # Return all the usual computed fields, but force SKIP
        vol_ma = float(pre["volume"].iloc[-p.vol_ma:].mean())
        vol_expansion = bool(last_vol >= vol_ma * p.vol_mult) if vol_ma > 0 else False
        anchor_start_idx = cons.index[0]
        anchored_slice = d.loc[anchor_start_idx:].copy()
        avwap = anchored_vwap(anchored_slice)
        vwap_dist_pct = float((last_close - avwap) / avwap) if np.isfinite(avwap) and avwap != 0 else np.nan
        vwap_pinned = False
        if np.isfinite(avwap) and last_close != 0:
            vwap_pinned = bool(abs(last_close - avwap) / last_close < p.vwap_pin_pct)
        vwap_unpinned = not vwap_pinned
        closes_k = accept_win["close"].values
        accept_long = acceptance_ok(closes_k, long_trigger, "LONG", k)
        accept_short = acceptance_ok(closes_k, short_trigger, "SHORT", k)
        broke_up = bool(last_close > long_trigger)
        broke_dn = bool(last_close < short_trigger)
        return {
            "ok": True,
            "last_date": pd.to_datetime(last_row["date"]).date().isoformat(),
            "range_high": range_high,
            "range_low": range_low,
            "range_pct": range_pct,
            "atr_pct": atr_pct_v,
            "eff_buffer": float(eff_buffer),
            "buffer_source": buffer_source,
            "long_trigger": float(long_trigger),
            "short_trigger": float(short_trigger),
            "last_close": last_close,
            "last_volume": last_vol,
            "vol_ma": vol_ma,
            "vol_expansion": int(vol_expansion),
            "avwap_anchor_date": pd.to_datetime(anchored_slice["date"].iloc[0]).date().isoformat(),
            "anchored_vwap": avwap,
            "vwap_dist_pct": vwap_dist_pct,
            "vwap_unpinned": int(vwap_unpinned),
            "accept_long": int(accept_long),
            "accept_short": int(accept_short),
            "broke_up": int(broke_up),
            "broke_dn": int(broke_dn),
            "entry_direction": "SKIP",
            "entry_signal": 0,
            "watch_direction": "SKIP",
            "watch_signal": 0,
            "why": "breakout_range_too_wide",
        }

    # Volume MA computed on PRE bars only (avoid leaking acceptance window)
    vol_ma = float(pre["volume"].iloc[-p.vol_ma:].mean())

    # For confirmation, we require volume expansion on the most recent bar
    vol_expansion = bool(last_vol >= vol_ma * p.vol_mult) if vol_ma > 0 else False

    # Anchored VWAP from the start of the consolidation window through the acceptance window
    anchor_start_idx = cons.index[0]
    anchored_slice = d.loc[anchor_start_idx:].copy()
    avwap = anchored_vwap(anchored_slice)
    vwap_dist_pct = float((last_close - avwap) / avwap) if np.isfinite(avwap) and avwap != 0 else np.nan

    vwap_pinned = False
    if np.isfinite(avwap) and last_close != 0:
        vwap_pinned = bool(abs(last_close - avwap) / last_close < p.vwap_pin_pct)
    vwap_unpinned = not vwap_pinned

    # Acceptance is evaluated on the acceptance window closes relative to the *fixed* triggers
    closes_k = accept_win["close"].values
    accept_long = acceptance_ok(closes_k, long_trigger, "LONG", k)
    accept_short = acceptance_ok(closes_k, short_trigger, "SHORT", k)

    # Break status based on the last close vs triggers
    broke_up = bool(last_close > long_trigger)
    broke_dn = bool(last_close < short_trigger)

    long_ok = accept_long and vol_expansion and vwap_unpinned
    short_ok = accept_short and vol_expansion and vwap_unpinned

    direction = "SKIP"
    if long_ok and not short_ok:
        direction = "LONG"
    elif short_ok and not long_ok:
        direction = "SHORT"
    elif long_ok and short_ok:
        direction = "BOTH"

    # Watchlist logic uses the current (as-of) close relative to the fixed range
    watch_direction = "SKIP"
    watch_signal = 0
    if p.enable_watchlist and direction == "SKIP":
        if vwap_unpinned and np.isfinite(range_pct) and range_pct <= p.range_max_pct:
            near_high = bool(last_close >= range_high * (1.0 - p.edge_pct))
            near_low = bool(last_close <= range_low * (1.0 + p.edge_pct))
            vol_build = bool(last_vol >= vol_ma * p.vol_build_mult) if vol_ma > 0 else False
            if (not broke_up) and (not broke_dn) and vol_build:
                if near_high and not near_low:
                    watch_direction = "WATCH_LONG"
                    watch_signal = 1
                elif near_low and not near_high:
                    watch_direction = "WATCH_SHORT"
                    watch_signal = 1

    reasons: List[str] = []
    if direction == "SKIP":
        if not (broke_up or broke_dn):
            reasons.append("no_break")
        if (broke_up and not accept_long) or (broke_dn and not accept_short):
            reasons.append("no_acceptance")
        if not vol_expansion:
            reasons.append("no_vol_expansion")
        if not vwap_unpinned:
            reasons.append("vwap_pinned")

    if p.enable_watchlist and direction == "SKIP" and watch_signal == 0:
        if not (np.isfinite(range_pct) and range_pct <= p.range_max_pct):
            reasons.append("no_tight_range")
        near_high = bool(last_close >= range_high * (1.0 - p.edge_pct))
        near_low = bool(last_close <= range_low * (1.0 + p.edge_pct))
        if not (near_high or near_low):
            reasons.append("not_near_edge")
        vol_build = bool(last_vol >= vol_ma * p.vol_build_mult) if vol_ma > 0 else False
        if not vol_build:
            reasons.append("no_vol_build")

    return {
        "ok": True,
        "last_date": pd.to_datetime(last_row["date"]).date().isoformat(),
        "range_high": range_high,
        "range_low": range_low,
        "range_pct": range_pct,
        "atr_pct": atr_pct_v,
        "eff_buffer": float(eff_buffer),
        "buffer_source": buffer_source,
        "long_trigger": float(long_trigger),
        "short_trigger": float(short_trigger),
        "last_close": last_close,
        "last_volume": last_vol,
        "vol_ma": vol_ma,
        "vol_expansion": int(vol_expansion),
        "avwap_anchor_date": pd.to_datetime(anchored_slice["date"].iloc[0]).date().isoformat(),
        "anchored_vwap": avwap,
        "vwap_dist_pct": vwap_dist_pct,
        "vwap_unpinned": int(vwap_unpinned),
        "accept_long": int(accept_long),
        "accept_short": int(accept_short),
        "broke_up": int(broke_up),
        "broke_dn": int(broke_dn),
        "entry_direction": direction,
        "entry_signal": int(direction in ["LONG", "SHORT"]),
        "watch_direction": watch_direction,
        "watch_signal": int(watch_signal),
        "why": ";".join(reasons) if reasons else "",
    }


def compute_entry_features_latent(df: pd.DataFrame, p: Params, meta: Dict[str, Any]) -> Dict[str, Any]:
    """LATENT regime: do NOT require tight range / edge / breakout / vol expansion.

    Uses Step 3 metadata (compression_score, vol_persist_60d, absorption_count, behavior_bias) if present.
    Uses Step 5 computed anchored VWAP + vwap_dist_pct + vwap pinning.
    """
    need = max(10, p.vol_ma + 5)
    if len(df) < need:
        return {"ok": False, "reason": f"insufficient_bars({len(df)})"}

    d = df.copy().sort_values("date")
    last_row = d.iloc[-1]
    last_close = float(last_row["close"])
    last_vol = float(last_row["volume"])

    # Prefer anchoring to anomaly_week_end_date if provided, otherwise use recent window.
    # Wire anomaly_anchor_pre_bdays / anomaly_anchor_post_bdays into the anchor window.
    anomaly_dt = _to_date(meta.get("anomaly_week_end_date"))
    cons = None
    if anomaly_dt is not None:
        try:
            d2 = d.copy().reset_index(drop=True)
            d2["date"] = pd.to_datetime(d2["date"]).dt.normalize()

            pre_b = max(0, int(getattr(p, "anomaly_anchor_pre_bdays", 0) or 0))
            post_b = max(0, int(getattr(p, "anomaly_anchor_post_bdays", 0) or 0))

            # If post_b is provided, treat anomaly as stale for anchoring if the as-of date is beyond
            # anomaly_dt + post_b business days.
            if post_b > 0:
                try:
                    last_dt = pd.to_datetime(d2["date"].iloc[-1]).normalize()
                    age = business_days_between(anomaly_dt, last_dt)
                    if age > post_b:
                        cons = None
                except Exception:
                    pass

            if cons is None:
                start_dt = anomaly_dt
                if pre_b > 0:
                    try:
                        start_dt = pd.bdate_range(end=anomaly_dt, periods=pre_b + 1, freq="B")[0].normalize()
                    except Exception:
                        start_dt = anomaly_dt

                w = d2[(d2["date"] >= start_dt) & (d2["date"] <= anomaly_dt)].copy()
                if w is not None and len(w) >= max(5, int(p.cons_bars)):
                    cons = d.iloc[w.index.min() : w.index.max() + 1].copy()
                else:
                    # Fallback: fixed bar window ending at last bar <= anomaly_dt
                    idx = d2.index[d2["date"] <= anomaly_dt]
                    if len(idx) > 0:
                        end_i = int(idx.max())
                        start_i = max(0, end_i - max(5, int(p.cons_bars)) + 1)
                        if end_i - start_i + 1 >= max(5, int(p.cons_bars)):
                            cons = d.iloc[start_i : end_i + 1].copy()
        except Exception:
            cons = None

    if cons is None:
        cons = d.iloc[-max(5, int(p.cons_bars)) :].copy()
    avwap = anchored_vwap(cons)
    vwap_dist_pct = float((last_close - avwap) / avwap) if np.isfinite(avwap) and avwap != 0 else np.nan

    vwap_pinned = False
    if np.isfinite(avwap) and last_close != 0:
        vwap_pinned = bool(abs(last_close - avwap) / last_close < p.vwap_pin_pct)
    vwap_unpinned = not vwap_pinned

    # Metadata thresholds (if missing, treat as failing rather than passing silently)
    comp = meta.get("compression_score")
    vp = meta.get("vol_persist_60d")
    ab = meta.get("absorption_count")
    bias = str(meta.get("behavior_bias") or "").upper() if p.respect_behavior_bias else ""

    reasons: List[str] = []
    if not vwap_unpinned:
        reasons.append("vwap_pinned")

    # Enforce presence of key meta for latent when available; if NaN, treat as missing
    def _num(x: Any) -> float:
        try:
            if pd.isna(x):
                return float("nan")
            return float(x)
        except Exception:
            return float("nan")

    comp_v = _num(comp)
    vp_v = _num(vp)
    ab_v = _num(ab)

    if not np.isfinite(vwap_dist_pct):
        reasons.append("no_vwap")

    if not np.isfinite(comp_v):
        reasons.append("missing_compression")
    elif comp_v < p.latent_compression_min:
        reasons.append("low_compression")

    if not np.isfinite(vp_v):
        reasons.append("missing_vol_persist")
    elif vp_v < p.latent_volpersist_min:
        reasons.append("low_vol_persist")

    if p.latent_absorption_min and p.latent_absorption_min > 0:
        if not np.isfinite(ab_v):
            reasons.append("missing_absorption")
        elif int(ab_v) < int(p.latent_absorption_min):
            reasons.append("low_absorption")

    # Direction selection
    direction = "SKIP"
    minv = float(p.latent_vwap_min)
    if vwap_unpinned and np.isfinite(vwap_dist_pct) and abs(vwap_dist_pct) >= minv:
        if vwap_dist_pct >= minv and (bias in ["", "BULL"]):
            direction = "LONG"
        elif vwap_dist_pct <= -minv and (bias in ["", "BEAR"]):
            direction = "SHORT"
        else:
            # Bias conflict
            reasons.append("bias_conflict")

    # LATENT watchlist: if enable_watchlist, surface high-quality latent setups even if not yet at signal threshold.
    watch_direction = "SKIP"
    watch_signal = 0
    if p.enable_watchlist and direction == "SKIP":
        # Require core latent quality gates (same as signal gates) but allow smaller vwap distance.
        quality_ok = (
            vwap_unpinned
            and np.isfinite(vwap_dist_pct)
            and (np.isfinite(comp_v) and comp_v >= p.latent_compression_min)
            and (np.isfinite(vp_v) and vp_v >= p.latent_volpersist_min)
            and (not (p.latent_absorption_min and p.latent_absorption_min > 0) or (np.isfinite(ab_v) and int(ab_v) >= int(p.latent_absorption_min)))
        )
        if quality_ok:
            if vwap_dist_pct > 0 and (bias in ["", "BULL"]):
                watch_direction = "WATCH_LATENT_LONG"
                watch_signal = 1
            elif vwap_dist_pct < 0 and (bias in ["", "BEAR"]):
                watch_direction = "WATCH_LATENT_SHORT"
                watch_signal = 1
            else:
                reasons.append("bias_conflict")

    # Trigger prices (simple offset)
    bps = max(0, int(p.latent_trigger_bps))
    bump = bps / 10000.0
    eff_buffer = float(bump)
    buffer_source = "BPS"
    long_trigger = last_close * (1.0 + bump)
    short_trigger = last_close * (1.0 - bump)

    ok = (direction in ["LONG", "SHORT"]) and (len(reasons) == 0)

    return {
        "ok": True,
        "entry_regime": "LATENT",
        "last_date": pd.to_datetime(last_row["date"]).date().isoformat(),
        "first_date": pd.to_datetime(d["date"].iloc[0]).date().isoformat(),
        "range_high": float("nan"),
        "range_low": float("nan"),
        "range_pct": float("nan"),
        "atr_pct": float(meta.get("atr_pct")) if (meta.get("atr_pct") is not None and not pd.isna(meta.get("atr_pct"))) else float("nan"),
        "eff_buffer": float(eff_buffer),
        "buffer_source": buffer_source,
        "long_trigger": float(long_trigger),
        "short_trigger": float(short_trigger),
        "last_close": last_close,
        "last_volume": last_vol,
        "vol_ma": float(d["volume"].iloc[-p.vol_ma:].mean()) if len(d) >= p.vol_ma else float("nan"),
        "vol_expansion": int(False),
        "avwap_anchor_date": pd.to_datetime(cons["date"].iloc[0]).date().isoformat(),
        "anchored_vwap": avwap,
        "vwap_dist_pct": vwap_dist_pct,
        "vwap_unpinned": int(vwap_unpinned),
        "accept_long": 1 if direction == "LONG" else 0,
        "accept_short": 1 if direction == "SHORT" else 0,
        "broke_up": 1 if direction == "LONG" else 0,
        "broke_dn": 1 if direction == "SHORT" else 0,
        "entry_direction": direction if ok else "SKIP",
        "entry_signal": int(ok),
        "watch_direction": watch_direction,
        "watch_signal": int(watch_signal),
        "why": ";".join(reasons) if reasons else "",
    }


def compute_entry_features(df: pd.DataFrame, p: Params, meta: Dict[str, Any]) -> Dict[str, Any]:
    lane = str(meta.get("lane") or "").strip().upper()
    latent_ok = meta.get("latent_ok")
    try:
        latent_ok_i = int(latent_ok) if not pd.isna(latent_ok) else 0
    except Exception:
        latent_ok_i = 0

    latent_lanes = {"A_LATENT", "LATENT", "B_LATENT"}

    # Route to LATENT regime whenever Step 3 explicitly marked latent_ok=1.
    # This prevents invalid states like entry_regime=BREAKOUT with lane=B_LATENT (latent_ok=1).
    if latent_ok_i == 1:
        return compute_entry_features_latent(df, p, meta)

    # Otherwise treat as BREAKOUT regime
    out = compute_entry_features_breakout(df, p, meta)
    if out.get("ok") is True:
        out["entry_regime"] = "BREAKOUT"

    # If Step 3 lane suggests latent but latent_ok=0, keep original lane but do not imply LATENT regime.
    # Downstream we will compute a normalized lane for ranking.
    return out


# Helper: Normalize lane to be consistent with entry_regime for ranking/tie-breaks.
def normalize_lane_for_regime(lane: str, entry_regime: str) -> str:
    """Normalize lane to be consistent with entry_regime without destroying the original Step 3 lane.

    Used for ranking/tie-breaks and to avoid confusing combinations like:
      entry_regime=BREAKOUT + lane=B_LATENT

    Rules:
      - LATENT regime -> keep latent lanes; otherwise map to LATENT.
      - BREAKOUT regime -> keep breakout lanes; otherwise map to MID.
    """
    l = (lane or "").strip().upper()
    r = (entry_regime or "").strip().upper()

    latent_lanes = {"A_LATENT", "LATENT", "B_LATENT"}
    breakout_lanes = {"A_EXPANDED", "MID", "B_MID", "B_EXPANDED"}

    if r == "LATENT":
        return l if l in latent_lanes else "LATENT"
    if r == "BREAKOUT":
        return l if l in breakout_lanes else "MID"
    return l


# === New helper functions: Watchlist scoring/ranking ===
def _safe_float(s: pd.Series, default: float = 0.0) -> pd.Series:
    """Convert a series to float safely; NaN/inf -> default."""
    x = pd.to_numeric(s, errors="coerce").astype(float)
    x = x.replace([np.inf, -np.inf], np.nan)
    return x.fillna(default)


def _lane_priority(s: pd.Series) -> pd.Series:
    """Higher is better. Deterministic tie-breaker only."""
    m = {
        # Breakout lanes (higher = better quality / earlier)
        "A_EXPANDED": 5.0,
        "MID": 4.0,
        "B_MID": 3.0,
        "B_EXPANDED": 2.0,
        # Latent lanes
        "A_LATENT": 5.0,
        "LATENT": 4.0,
        "B_LATENT": 3.0,
    }
    return s.astype(str).str.upper().map(m).fillna(0.0)


def compute_watch_scores(df: pd.DataFrame, p: Params) -> pd.DataFrame:
    """Add watch_score (0..100) and watch_rank (1..N) without changing signal logic.

    Score intent:
      - Prioritize actual entry signals, then high-quality watchlist setups.
      - Use only fields already computed by Step 5 (no new data fetches).
    """
    out = df.copy()

    # Guard: empty universe should not crash downstream ranking/scoring
    if out is None or len(out) == 0:
        for c, v in [
            ("watch_score", 0.0),
            ("watch_rank", 0),
            ("action_tier", 0),
            ("action_rank", 0),
            ("rank_bucket", 0),
            ("why", ""),
        ]:
            if c not in out.columns:
                out[c] = v
        return out

    # Ensure required columns exist
    for c in [
        "entry_signal",
        "watch_signal",
        "entry_regime",
        "lane",
        "lane_norm",
        "vol_expansion",
        "vwap_unpinned",
        "accept_long",
        "accept_short",
        "range_pct",
        "atr_pct",
        "compression_score",
        "vol_persist_60d",
        "why",
        "vwap_dist_pct",
        "last_close",
        "long_trigger",
        "short_trigger",
    ]:
        if c not in out.columns:
            out[c] = np.nan

    entry_signal = _safe_float(out["entry_signal"], 0.0).clip(0, 1)
    watch_signal = _safe_float(out["watch_signal"], 0.0).clip(0, 1)

    # Action tier is the primary classification for "trade now" vs "watch" vs "research".
    #   2 = ENTRY (trade now), 1 = WATCH (close / pre-break), 0 = RESEARCH (no signal today but still rankable)
    action_tier = (2 * entry_signal + 1 * watch_signal).astype(int)
    out["action_tier"] = action_tier
    # Backward compatibility with older notebooks/scripts
    out["rank_bucket"] = action_tier

    # Hard demote download failures so they never pollute research ranking.
    # These rows are not usable for manual chart review.
    why0 = out["why"].astype(str).fillna("")
    is_fail = why0.str.contains("download_fail", case=False, regex=False)
    if is_fail.any():
        out.loc[is_fail, "action_tier"] = -1
        out.loc[is_fail, "rank_bucket"] = -1

    # Keep local variable in sync after demotion
    action_tier = out["action_tier"].astype(int)

    # Base points: entries outrank watchlists, which outrank research.
    # We still compute a quality score for *all* rows so the user can manually review the top N charts.
    score = 0.0
    score += 60.0 * entry_signal
    score += 30.0 * watch_signal

    # Core quality features available for all rows
    vwap_unpinned = _safe_float(out["vwap_unpinned"], 0.0).clip(0, 1)
    vol_exp = _safe_float(out["vol_expansion"], 0.0).clip(0, 1)
    acc = (_safe_float(out["accept_long"], 0.0) + _safe_float(out["accept_short"], 0.0)).clip(0, 1)
    vwap_dist_abs = _safe_float(out["vwap_dist_pct"], 0.0).abs()

    # Always-on bonuses (small, additive)
    score += 4.0 * vwap_unpinned
    score += 3.0 * vol_exp
    score += 3.0 * acc

    # VWAP distance: further from anchored VWAP can be more "stretched" (latent) or more directional (breakout).
    # Clip to avoid over-weighting extreme prints.
    score += (10.0 * vwap_dist_abs.clip(0.0, 0.20) / 0.20)

    # Regime-specific structure
    entry_regime = out["entry_regime"].astype(str).str.upper()

    # Breakout structure: tighter ranges score higher when range_pct is available
    range_pct = pd.to_numeric(out["range_pct"], errors="coerce").astype(float)
    tight_bonus = pd.Series(0.0, index=out.index)
    br_mask = entry_regime.eq("BREAKOUT") & range_pct.notna()
    if br_mask.any():
        denom = float(p.breakout_range_max_pct) if float(p.breakout_range_max_pct) > 0 else 0.15
        rel = (range_pct[br_mask] / denom).clip(lower=0.0)
        # 0..12 where 0 = at/above max, 12 = very tight
        tight_bonus.loc[br_mask] = (12.0 * (1.0 - rel)).clip(lower=0.0, upper=12.0)
    score += tight_bonus

    # Breakout proximity: closer to long/short trigger is better for manual review.
    # Must be Series-safe even when columns are missing or all-NaN.
    last_close = pd.to_numeric(out["last_close"], errors="coerce").astype(float)
    long_trig = pd.to_numeric(out["long_trigger"], errors="coerce").astype(float)
    short_trig = pd.to_numeric(out["short_trigger"], errors="coerce").astype(float)

    # Avoid divide-by-zero and keep everything as Series
    denom = last_close.replace(0.0, np.nan)
    dist_long = (long_trig - last_close) / denom
    dist_short = (last_close - short_trig) / denom

    # Defensive: ensure Series (some edge cases can yield scalars)
    if not isinstance(dist_long, pd.Series):
        dist_long = pd.Series(dist_long, index=out.index, dtype=float)
    if not isinstance(dist_short, pd.Series):
        dist_short = pd.Series(dist_short, index=out.index, dtype=float)

    # Keep only positive distances (if already beyond trigger, treat as 0 distance)
    dist_long = dist_long.clip(lower=0.0).fillna(0.0)
    dist_short = dist_short.clip(lower=0.0).fillna(0.0)

    # Min distance to either side
    dist = pd.concat([dist_long, dist_short], axis=1).min(axis=1)
    if not isinstance(dist, pd.Series):
        dist = pd.Series(dist, index=out.index, dtype=float)

    # Within 5% to a trigger gets up to +12 points (linearly), beyond 5% gets 0
    prox_bonus = (12.0 * (1.0 - (dist / 0.05))).clip(0.0, 12.0)
    score += prox_bonus.fillna(0.0) * entry_regime.eq("BREAKOUT").astype(float)

    # Latent quality: reward compression and vol persistence above thresholds
    comp = pd.to_numeric(out["compression_score"], errors="coerce").astype(float)
    vp = pd.to_numeric(out["vol_persist_60d"], errors="coerce").astype(float)
    latent_bonus = pd.Series(0.0, index=out.index)
    lt_mask = entry_regime.eq("LATENT")
    if lt_mask.any():
        comp_gain = ((comp - float(p.latent_compression_min)) / 20.0).clip(lower=0.0, upper=1.0) * 10.0
        vp_gain = ((vp - float(p.latent_volpersist_min)) / 0.25).clip(lower=0.0, upper=1.0) * 10.0
        latent_bonus.loc[lt_mask] = (comp_gain.fillna(0.0) + vp_gain.fillna(0.0)).clip(0.0, 20.0)
    score += latent_bonus

    # Small tier separation so RESEARCH rows don't intermix above WATCH rows when base points tie.
    # This is NOT an on/off bucket: research rows still get meaningful ordering.
    score += (action_tier.astype(float) * 2.0)

    # Penalties for explicit skip reasons (keep lists clean but do not force to zero)
    why = out["why"].astype(str).fillna("")
    penalty = pd.Series(0.0, index=out.index)
    penalty += why.str.contains("download_fail", case=False, regex=False).astype(float) * 50.0
    penalty += why.str.contains("vwap_pinned", case=False, regex=False).astype(float) * 8.0
    penalty += why.str.contains("breakout_range_too_wide", case=False, regex=False).astype(float) * 8.0
    penalty += why.str.contains("no_break", case=False, regex=False).astype(float) * 4.0
    penalty += why.str.contains("no_vol_expansion", case=False, regex=False).astype(float) * 4.0
    penalty += why.str.contains("no_acceptance", case=False, regex=False).astype(float) * 4.0
    penalty += why.str.contains("low_compression", case=False, regex=False).astype(float) * 3.0
    penalty += why.str.contains("low_vol_persist", case=False, regex=False).astype(float) * 3.0
    penalty += why.str.contains("bias_conflict", case=False, regex=False).astype(float) * 3.0

    score = (score - penalty).clip(lower=0.0, upper=100.0)

    out["watch_score"] = score.round(3)

    # Force failures to the bottom with zero score
    if "is_fail" in locals() and is_fail.any():
        out.loc[is_fail, "watch_score"] = 0.0

    # Overall ranking across the full universe (ENTRY first due to base points, then WATCH, then best RESEARCH).
    lane_for_rank = out["lane_norm"] if "lane_norm" in out.columns else out["lane"]
    lane_pri = _lane_priority(lane_for_rank)

    ranked = out.copy()
    ranked = ranked.assign(_lane_pri=lane_pri.values, _vwap_abs=vwap_dist_abs.values)

    ranked = ranked.sort_values(
        by=["action_tier", "watch_score", "_lane_pri", "vol_expansion", "compression_score", "vol_persist_60d", "_vwap_abs"],
        ascending=[False, False, False, False, False, False, False],
        kind="mergesort",
    )

    ranked["watch_rank"] = np.arange(1, len(ranked) + 1)

    # Action-only rank (useful if you want to view just signals/watchlist)
    ranked["action_rank"] = 0
    mask_action = ranked["action_tier"] > 0
    if mask_action.any():
        ranked.loc[mask_action, "action_rank"] = np.arange(1, int(mask_action.sum()) + 1)

    # Map ranks back to original order
    out["watch_rank"] = ranked["watch_rank"].reindex(out.index).astype(int)
    out["action_rank"] = ranked["action_rank"].reindex(out.index).astype(int)

    # Cleanup temp cols
    for c in ["_lane_pri", "_vwap_abs"]:
        if c in out.columns:
            out = out.drop(columns=[c])

    return out


def compute_and_rank_subset(df: pd.DataFrame, p: Params) -> pd.DataFrame:
    """Compute watch_score/watch_rank on a subset and return sorted best-first."""
    if df is None or len(df) == 0:
        return df
    d2 = compute_watch_scores(df, p)
    # Best-first ordering within any subset
    tier_col = "action_tier" if "action_tier" in d2.columns else "rank_bucket"
    d2 = d2.sort_values([tier_col, "watch_score", "watch_rank"], ascending=[False, False, True], kind="mergesort")
    # Re-assign ranks within subset (best-first)
    d2["watch_rank"] = np.arange(1, len(d2) + 1)
    return d2

#
# === Unified signals log helper ===
def append_signals_log(df: pd.DataFrame, log_path: Path) -> Path:
    """Append Step 5 output to a single on-disk log and dedupe.

    - Writes Parquet if possible; otherwise falls back to CSV with the same stem.
    - Returns the actual path written.

    Dedupe key policy:
      signal_key = ticker | signal_date | tier_mode | entry_regime | entry_direction

    Rationale: one row per ticker per day per regime/direction, even across re-runs and scan-days.
    """
    if df is None or len(df) == 0:
        return log_path

    log_path.parent.mkdir(parents=True, exist_ok=True)

    d = df.copy()
    # Ensure required columns
    for c in ["run_ts", "run_id", "ticker", "signal_date", "tier_mode", "entry_regime", "entry_direction"]:
        if c not in d.columns:
            d[c] = ""

    # Normalize ticker/signal_date types before writing
    d["ticker"] = d["ticker"].astype(str).str.strip().str.upper()
    d["signal_date"] = pd.to_datetime(d["signal_date"], errors="coerce").dt.strftime("%Y-%m-%d")
    d["signal_date"] = d["signal_date"].fillna("").astype(str)
    d["tier_mode"] = d["tier_mode"].fillna("").astype(str)
    d["entry_regime"] = d["entry_regime"].fillna("").astype(str)
    d["entry_direction"] = d["entry_direction"].fillna("").astype(str)

    # Build/repair signal_key (must be non-empty for downstream Step 5b)
    key_expr = (
        d["ticker"].astype(str)
        + "|" + d["signal_date"].astype(str)
        + "|" + d["tier_mode"].astype(str)
        + "|" + d["entry_regime"].astype(str)
        + "|" + d["entry_direction"].astype(str)
    )

    if "signal_key" not in d.columns:
        d["signal_key"] = key_expr
    else:
        # Repair empty/NaN/'nan'/'None' keys without overwriting valid ones
        sk = d["signal_key"].astype(str)
        bad = sk.isna() | sk.str.strip().isin(["", "nan", "None", "<NA>"])
        if bad.any():
            d.loc[bad, "signal_key"] = key_expr.loc[bad]

    # Prefer Parquet
    try:
        if log_path.exists():
            try:
                prev = pd.read_parquet(log_path)
            except Exception:
                prev = pd.DataFrame()
        else:
            prev = pd.DataFrame()

        combo = pd.concat([prev, d], ignore_index=True)

        # Ensure combined history has a usable signal_key even if older files were missing/dirty
        for c in ["ticker", "signal_date", "tier_mode", "entry_regime", "entry_direction"]:
            if c not in combo.columns:
                combo[c] = ""

        # Normalize the key components
        combo["ticker"] = combo["ticker"].astype(str).str.strip().str.upper()
        # Prefer signal_date if present; otherwise derive from last_date
        if "signal_date" in combo.columns:
            combo["signal_date"] = pd.to_datetime(combo["signal_date"], errors="coerce").dt.strftime("%Y-%m-%d")
        if ("signal_date" not in combo.columns) or combo["signal_date"].isna().all():
            if "last_date" in combo.columns:
                combo["signal_date"] = pd.to_datetime(combo["last_date"], errors="coerce").dt.strftime("%Y-%m-%d")
            else:
                combo["signal_date"] = ""
        combo["signal_date"] = combo["signal_date"].fillna("").astype(str)
        combo["tier_mode"] = combo.get("tier_mode", "").fillna("").astype(str)
        combo["entry_regime"] = combo.get("entry_regime", "").fillna("").astype(str)
        combo["entry_direction"] = combo.get("entry_direction", "").fillna("").astype(str)

        combo_key_expr = (
            combo["ticker"].astype(str)
            + "|" + combo["signal_date"].astype(str)
            + "|" + combo["tier_mode"].astype(str)
            + "|" + combo["entry_regime"].astype(str)
            + "|" + combo["entry_direction"].astype(str)
        )

        if "signal_key" not in combo.columns:
            combo["signal_key"] = combo_key_expr
        else:
            sk2 = combo["signal_key"].astype(str)
            bad2 = sk2.isna() | sk2.str.strip().isin(["", "nan", "None", "<NA>"])
            if bad2.any():
                combo.loc[bad2, "signal_key"] = combo_key_expr.loc[bad2]

        # Dedupe: keep latest run_ts for each signal_key
        combo["run_ts"] = pd.to_datetime(combo.get("run_ts"), errors="coerce", utc=True)
        combo = combo.sort_values("run_ts", ascending=True, kind="mergesort")
        if "signal_key" in combo.columns:
            combo = combo.drop_duplicates(subset=["signal_key"], keep="last")

        combo.to_parquet(log_path, index=False)
        return log_path
    except Exception:
        pass

    # CSV fallback
    csv_path = log_path.with_suffix(".csv")
    if csv_path.exists():
        try:
            prev = pd.read_csv(csv_path)
        except Exception:
            prev = pd.DataFrame()
    else:
        prev = pd.DataFrame()

    combo = pd.concat([prev, d], ignore_index=True)

    # Ensure combined history has a usable signal_key even if older files were missing/dirty
    for c in ["ticker", "signal_date", "tier_mode", "entry_regime", "entry_direction"]:
        if c not in combo.columns:
            combo[c] = ""

    combo["ticker"] = combo["ticker"].astype(str).str.strip().str.upper()
    if "signal_date" in combo.columns:
        combo["signal_date"] = pd.to_datetime(combo["signal_date"], errors="coerce").dt.strftime("%Y-%m-%d")
    if ("signal_date" not in combo.columns) or combo["signal_date"].isna().all():
        if "last_date" in combo.columns:
            combo["signal_date"] = pd.to_datetime(combo["last_date"], errors="coerce").dt.strftime("%Y-%m-%d")
        else:
            combo["signal_date"] = ""
    combo["signal_date"] = combo["signal_date"].fillna("").astype(str)
    combo["tier_mode"] = combo.get("tier_mode", "").fillna("").astype(str)
    combo["entry_regime"] = combo.get("entry_regime", "").fillna("").astype(str)
    combo["entry_direction"] = combo.get("entry_direction", "").fillna("").astype(str)

    combo_key_expr = (
        combo["ticker"].astype(str)
        + "|" + combo["signal_date"].astype(str)
        + "|" + combo["tier_mode"].astype(str)
        + "|" + combo["entry_regime"].astype(str)
        + "|" + combo["entry_direction"].astype(str)
    )

    if "signal_key" not in combo.columns:
        combo["signal_key"] = combo_key_expr
    else:
        sk2 = combo["signal_key"].astype(str)
        bad2 = sk2.isna() | sk2.str.strip().isin(["", "nan", "None", "<NA>"])
        if bad2.any():
            combo.loc[bad2, "signal_key"] = combo_key_expr.loc[bad2]

    combo["run_ts"] = pd.to_datetime(combo.get("run_ts"), errors="coerce", utc=True)
    combo = combo.sort_values("run_ts", ascending=True, kind="mergesort")
    combo = combo.drop_duplicates(subset=["signal_key"], keep="last")

    # Write back with run_ts as ISO
    if "run_ts" in combo.columns:
        combo["run_ts"] = combo["run_ts"].dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    combo.to_csv(csv_path, index=False)
    return csv_path


def main() -> int:
    p = parse_args()
    p.out_dir.mkdir(parents=True, exist_ok=True)

    run_id = _new_run_id()
    run_ts = _now_utc_iso()

    uni = load_universe(p)
    tickers = uni["ticker"].astype(str).str.strip().str.upper().tolist()
    symbols = uni["fetch_symbol"].tolist()
    meta_cols = [
        "lane",
        "latent_ok",
        "compression_score",
        "vol_persist_60d",
        "absorption_count",
        "behavior_bias",
        "anomaly_week_end_date",
        "atr_pct",
        "z_score",
        "percentile",
        "signal_strength",
        "rv_score",
        "rv_long",
        "rv_short",
        "flow_state",
        "direction_bias",
        "part_score",
        "part_slope",
        "relvol20",
        "relvol63",
        "week_rel_vol12",
        "week_z12",
        "wp4",
        "market_cap",
        "adv_usd20_prev",
        "atr20_pct",
    ]
    uni_by_ticker: Dict[str, Dict[str, Any]] = {}
    if "ticker" in uni.columns:
        tmp_uni = uni.copy()
        tmp_uni["ticker"] = tmp_uni["ticker"].astype(str).str.strip().str.upper()
        tmp_uni = tmp_uni.drop_duplicates(subset=["ticker"], keep="last")
        for _, r in tmp_uni.iterrows():
            rk = str(r.get("ticker", "")).strip().upper()
            if not rk:
                continue
            rowd = {}
            for c in meta_cols:
                rowd[c] = r.get(c, np.nan)
            uni_by_ticker[rk] = rowd

    print(f"Universe: {len(tickers)} tickers")
    if p.asof_date:
        print(f"As-of date: {p.asof_date}")
    if p.scan_days and p.scan_days > 1:
        print(f"Scan-days: {p.scan_days} (emit per-day signals)")

    rows: List[Dict[str, Any]] = []
    signal_rows: List[Dict[str, Any]] = []
    failures = 0

    def _process_one(inp: tuple[str, str]) -> tuple[Dict[str, Any], List[Dict[str, Any]], bool]:
        t, sym = inp
        local_signal_rows: List[Dict[str, Any]] = []
        last_signal_date: pd.Timestamp | None = None
        try:
            df = fetch_ohlcv_cached(sym, p.lookback_days, p.cache_dir, source_order=p.source_order)
            df = apply_asof(df, p.asof_date)
            if df is None or len(df) == 0:
                raise ValueError("No bars after applying --asof-date")

            # Carry Step 3 / Step1 metadata forward (if present).
            tmeta = uni_by_ticker.get(t, {})
            meta = {c: tmeta.get(c, np.nan) for c in meta_cols}

            # Compute anomaly age in business days (as-of last available bar after apply_asof)
            meta["anomaly_age_bdays"] = np.nan
            try:
                anomaly_dt = _to_date(meta.get("anomaly_week_end_date"))
                last_dt = pd.to_datetime(df["date"].iloc[-1]).normalize()
                if anomaly_dt is not None:
                    meta["anomaly_age_bdays"] = float(business_days_between(anomaly_dt, last_dt))
            except Exception:
                pass

            base = {"ticker": t, "yahoo_symbol": sym}
            base.update({k: meta[k] for k in (meta_cols + ["anomaly_age_bdays"])})

            # Snapshot features at the (as-of) last bar (regime routed)
            feat = compute_entry_features(df, p, meta)
            if not feat.get("ok"):
                base.update({"entry_signal": 0, "entry_direction": "SKIP", "why": feat.get("reason", "unknown")})
                # If regime is missing on failures, set to blank for consistency
                if "entry_regime" not in base:
                    base["entry_regime"] = ""
            else:
                base.update(feat)
                # If we have an anomaly date, enforce a decay timer to avoid acting on stale positioning.
                if p.max_anomaly_age_bdays and int(p.max_anomaly_age_bdays) > 0:
                    try:
                        age = meta.get("anomaly_age_bdays")
                        age_v = float(age) if (age is not None and not pd.isna(age)) else float("nan")
                        if np.isfinite(age_v) and age_v > float(p.max_anomaly_age_bdays):
                            # Force skip (both entry + watch) to keep pipeline deterministic.
                            base["entry_direction"] = "SKIP"
                            base["entry_signal"] = 0
                            base["watch_direction"] = "SKIP"
                            base["watch_signal"] = 0
                            w = str(base.get("why") or "")
                            tag = f"anomaly_stale({int(age_v)})"
                            base["why"] = (w + (";" if w else "") + tag)
                    except Exception:
                        pass

            # Add a normalized lane that is consistent with the chosen entry_regime
            base["lane_norm"] = normalize_lane_for_regime(str(base.get("lane") or ""), str(base.get("entry_regime") or ""))

            # If the original lane is inconsistent with entry_regime, annotate why for debugging
            try:
                l0 = str(base.get("lane") or "").strip().upper()
                ln = str(base.get("lane_norm") or "").strip().upper()
                if l0 and ln and l0 != ln:
                    w = str(base.get("why") or "")
                    base["why"] = (w + (";" if w else "") + "lane_normed")
            except Exception:
                pass

            # Optional per-day scan for backtesting: emit signals across last N trading days
            if p.scan_days and p.scan_days > 1:
                n = int(p.scan_days)
                # Use the last n bars as scan endpoints
                scan_endpoints = df.iloc[-n:].copy() if len(df) >= n else df.copy()
                for end_date in scan_endpoints["date"].tolist():
                    dfi = df[df["date"] <= end_date].copy()
                    if p.min_days_between_signals and p.min_days_between_signals > 0:
                        prev = last_signal_date
                        if prev is not None:
                            try:
                                cur = pd.to_datetime(end_date).normalize()
                                if abs((cur - prev).days) < int(p.min_days_between_signals):
                                    continue
                            except Exception:
                                pass
                    fi = compute_entry_features(dfi, p, meta)
                    if not fi.get("ok"):
                        continue
                    if int(fi.get("entry_signal", 0)) == 1:
                        signal_date = pd.to_datetime(fi.get("last_date"), errors="coerce")
                        signal_date = signal_date.strftime("%Y-%m-%d") if not pd.isna(signal_date) else ""
                        r = {"ticker": str(t).strip().upper(), "yahoo_symbol": sym, "signal_date": signal_date}
                        r.update({k: meta[k] for k in (meta_cols + ["anomaly_age_bdays"])})
                        r.update(fi)
                        r["tier_mode"] = ((p.tier_mode or "").strip().upper() or "UNK")
                        r["entry_regime"] = str(r.get("entry_regime") or "")
                        r["entry_direction"] = str(r.get("entry_direction") or "")
                        r["signal_key"] = (
                            str(r.get("ticker") or "")
                            + "|" + str(r.get("signal_date") or "")
                            + "|" + str(r.get("tier_mode") or "")
                            + "|" + str(r.get("entry_regime") or "")
                            + "|" + str(r.get("entry_direction") or "")
                        )
                        local_signal_rows.append(r)
                        try:
                            last_signal_date = pd.to_datetime(end_date).normalize()
                        except Exception:
                            pass
            return base, local_signal_rows, False
        except Exception as e:
            if p.verbose and failures <= 20:
                print(f"FAIL {t} -> {sym}: {type(e).__name__}: {e}")
            return {"ticker": t, "yahoo_symbol": sym, "entry_signal": 0, "entry_direction": "SKIP", "why": "download_fail"}, [], True
        finally:
            _sleep(p.pause_sec)

    work = list(zip(tickers, symbols))
    workers = max(1, int(p.workers))
    if workers == 1:
        iterator = map(_process_one, work)
    else:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            iterator = ex.map(_process_one, work)
            for base_row, sig_rows, failed in iterator:
                rows.append(base_row)
                if sig_rows:
                    signal_rows.extend(sig_rows)
                if failed:
                    failures += 1
        iterator = None

    if iterator is not None:
        for base_row, sig_rows, failed in iterator:
            rows.append(base_row)
            if sig_rows:
                signal_rows.extend(sig_rows)
            if failed:
                failures += 1

    out = pd.DataFrame(rows)
    # Empty-universe safety: ensure expected columns exist for downstream vectorized ops.
    for c, v in [
        ("ticker", ""),
        ("yahoo_symbol", ""),
        ("entry_signal", 0),
        ("entry_direction", "SKIP"),
        ("watch_signal", 0),
        ("watch_direction", "SKIP"),
        ("entry_regime", ""),
        ("tier_mode", ((p.tier_mode or "").strip().upper() or "UNK")),
        ("last_date", ""),
        ("why", ""),
    ]:
        if c not in out.columns:
            out[c] = v

    # Run metadata (same for all rows produced in this execution)
    out["run_id"] = run_id
    out["run_ts"] = run_ts

    # Persist run context for later joins/analysis
    out["tier_mode"] = ((p.tier_mode or "").strip().upper() or "UNK")
    out["asof_date"] = str(p.asof_date or "")

    # Normalize ticker/signal_date for time-series analysis
    out["ticker"] = out["ticker"].astype(str).str.strip().str.upper()
    # Prefer last_date if present; otherwise empty string
    if "last_date" in out.columns:
        out["signal_date"] = pd.to_datetime(out["last_date"], errors="coerce").dt.strftime("%Y-%m-%d")
    else:
        out["signal_date"] = ""

    # Ensure tier_mode/asof_date/signal_date are non-null strings for dedupe
    out["tier_mode"] = out["tier_mode"].fillna("").astype(str)
    out["asof_date"] = out["asof_date"].fillna("").astype(str)
    out["signal_date"] = out["signal_date"].fillna("").astype(str)

    # Populate next earnings date for visibility (no filtering/gating logic).
    out = _attach_next_earnings_date_from_db(out, asof_date=str(p.asof_date or ""), verbose=bool(p.verbose))

    # Build signal_key once for CSV + parquet (do not mutate later)
    for c in ["ticker", "signal_date", "tier_mode", "entry_regime", "entry_direction"]:
        if c not in out.columns:
            out[c] = ""
    out["signal_key"] = (
        out["ticker"].astype(str)
        + "|" + out["signal_date"].astype(str)
        + "|" + out["tier_mode"].astype(str)
        + "|" + out["entry_regime"].astype(str)
        + "|" + out["entry_direction"].astype(str)
    )

    # Add deterministic scoring/ranking (does NOT change signal logic)
    out = compute_watch_scores(out, p)
    # Vendor-side balance-sheet quick ratio visibility (entry/watch rows only).
    out = _attach_quick_ratio_from_av(out, verbose=bool(p.verbose), only_entry_watch=True)

    downloaded_ok = int((~out["why"].astype(str).fillna("").str.contains("download_fail", case=False, regex=False)).sum())

    # Write the full table best-first (ranked). This fixes the "CSV not ranked" issue.
    tier_col = "action_tier" if "action_tier" in out.columns else "rank_bucket"
    out_sorted = out.sort_values(
        [tier_col, "watch_score", "watch_rank"],
        ascending=[False, False, True],
        kind="mergesort",
    )

    out_path_all = p.out_dir / f"step5_entry_{p.in_csv.stem}.csv"
    out_sorted.to_csv(out_path_all, index=False)

    # Append to unified entry log (full universe: ENTRY + WATCH + RESEARCH)
    if p.signals_log and str(p.signals_log) not in [".", ""]:
        log_path = p.signals_log
    else:
        # Default: HoneyDew/data/signals/step5_universe_history.parquet
        project_root = Path(__file__).resolve().parents[1]
        log_path = project_root / "data" / "signals" / "step5_universe_history.parquet"

    actual_log_path = log_path
    try:
        actual_log_path = append_signals_log(out, log_path)
    except Exception as e:
        # Never break signal generation because logging failed
        if p.verbose:
            print(f"Signals log write failed: {type(e).__name__}: {e}")

    sig_path = p.out_dir / f"step5_signals_{p.in_csv.stem}.csv"
    if p.scan_days and p.scan_days > 1:
        signals = pd.DataFrame(signal_rows)
        signals = _attach_next_earnings_date_from_db(signals, asof_date=str(p.asof_date or ""), verbose=False)
        signals = _attach_quick_ratio_from_av(signals, verbose=False, only_entry_watch=False)
        signals = compute_and_rank_subset(signals, p)
        # Do NOT re-sort by ticker/date; keep best-first ordering.
        signals.to_csv(sig_path, index=False)
    else:
        signals = out[out["entry_signal"] == 1].copy()
        signals = compute_and_rank_subset(signals, p)
        signals.to_csv(sig_path, index=False)

    if p.enable_watchlist:
        watch = out[out.get("watch_signal", 0) == 1].copy()
        watch = compute_and_rank_subset(watch, p)
        watch_path = p.out_dir / f"step5_watchlist_{p.in_csv.stem}.csv"
        watch.to_csv(watch_path, index=False)
    else:
        watch = None
        watch_path = None

    print(f"Downloaded OK: {downloaded_ok} tickers")
    print(f"Failures: {failures}")
    print(f"Entry table written: {out_path_all}")
    print(f"Signals log (append): {actual_log_path}")
    print(f"Signals written:     {sig_path}")
    print(f"Signals count: {len(signals)}")
    if p.enable_watchlist:
        print(f"Watchlist written:   {watch_path}")
        print(f"Watchlist count: {len(watch)}")
    else:
        print("Watchlist disabled")

    if len(out) > 0:
        # Show best-first (signals then watchlist) using the same ordering written to disk
        show2 = out_sorted
        topn = min(p.show_top, len(show2))
        if topn > 0:
            cols_base = [
                "ticker", "entry_regime", "lane", "lane_norm", "latent_ok", "compression_score", "vol_persist_60d", "absorption_count", "behavior_bias",
                "entry_direction", "entry_signal", "watch_direction", "watch_signal", "watch_score", "watch_rank", "action_tier", "action_rank", "last_date",
                "next_earnings_date",
                "quick_ratio", "quick_ratio_fiscal_date",
                "range_high", "range_low", "range_pct", "atr_pct", "eff_buffer", "buffer_source", "long_trigger", "short_trigger",
                "last_close", "vol_ma", "last_volume", "vol_expansion",
                "anchored_vwap", "vwap_dist_pct", "vwap_unpinned",
                "accept_long", "accept_short", "why"
            ]
            # Only keep columns present in show2
            cols = [c for c in cols_base if c in show2.columns]
            print("\nTop (spot-check):")
            print(show2[cols].head(topn).to_string(index=False))

    try:
        if "entry_regime" in out.columns:
            print("\nSignals by regime:")
            print(out.loc[out["entry_signal"] == 1, "entry_regime"].value_counts().to_string())
        if "lane" in out.columns:
            print("\nSignals by lane:")
            print(out.loc[out["entry_signal"] == 1, "lane"].value_counts().to_string())
    except Exception:
        pass

    # === Auto-run Step 5b enrichment (default ON) ===
    try:
        if not p.skip_5b:
            step5b_script = Path(__file__).resolve().parent / "step5b_enrich_universe.py"
            if step5b_script.exists():
                subprocess.run(
                    [
                        "/usr/local/bin/python3",
                        str(step5b_script),
                        "--in-parquet",
                        str(actual_log_path),
                        "--out-parquet",
                        str(Path(__file__).resolve().parents[1] / "data" / "signals" / "step5b_enriched_history.parquet"),
                    ],
                    check=True,
                )
                if p.verbose:
                    print("Step 5b enrichment completed.")
            else:
                if p.verbose:
                    print("Step 5b script not found. Skipping enrichment.")
        else:
            if p.verbose:
                print("Step 5b enrichment skipped via --skip-5b.")
    except Exception as e:
        if p.verbose:
            print(f"Step 5b enrichment failed: {type(e).__name__}: {e}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
