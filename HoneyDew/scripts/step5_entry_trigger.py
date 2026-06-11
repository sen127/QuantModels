#!/usr/bin/env python3
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import sys
from dataclasses import dataclass
from datetime import datetime, date, timedelta
import uuid
from datetime import timezone
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
import subprocess
import re
import requests

import numpy as np
import pandas as pd
from hd_pipeline import atomic_write_csv, atomic_write_parquet
from step5_signal_config import (
    BOOK_BY_CLASS,
    CATALYST_WATCH,
    CLASS_PRIORITY,
    EXPECTED_RETURN_BOUNDS,
    EXPECTED_RETURN_PRIORS,
    MODEL_EXPECTED_RETURN_FIELDS,
    QUALITY_BANDS,
    QUALITY_THRESHOLDS,
    SIZE_MULT_BY_CLASS,
    TARGET_HOLD_BDAYS,
)

try:
    import yaml  # type: ignore
except Exception:
    yaml = None

try:
    import yfinance as yf
except ImportError as e:
    raise SystemExit("Missing dependency yfinance. Install: /usr/local/bin/python3 -m pip install yfinance") from e

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
try:
    from utilities.env_loader import load_env
except Exception:
    load_env = None
try:
    from utilities.rate_limiter import limiter_from_env
except Exception:
    limiter_from_env = None
try:
    from utilities.alpha_vantage import fetch_daily as av_fetch_daily
except Exception:
    av_fetch_daily = None
try:
    from utilities.tiingo import fetch_daily as tiingo_fetch_daily
except Exception:
    tiingo_fetch_daily = None
try:
    from utilities.data_access.ohlcv_daily import get_ohlcv_daily
except Exception:
    get_ohlcv_daily = None
try:
    from utilities.data_access.ohlcv_snapshot import read_ohlcv_snapshot
except Exception:
    read_ohlcv_snapshot = None
try:
    from utilities.postgres import postgres_available, query_postgres_df_readonly
except Exception:
    postgres_available = None
    query_postgres_df_readonly = None

if load_env is not None:
    load_env()


def _tiingo_rate_limit() -> None:
    pass # utility handles it


def fetch_ohlcv_alphavantage(symbol: str, lookback_days: int) -> pd.DataFrame:
    if av_fetch_daily is None:
        raise RuntimeError("alpha_vantage helper missing")
    df = av_fetch_daily(str(symbol).strip().upper(), outputsize="full")
    df = df.rename(
        columns={
            "open": "Open",
            "high": "High",
            "low": "Low",
            "close": "Close",
            "volume": "Volume",
        }
    )
    df = df.reset_index().rename(columns={"index": "Date"})
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce").dt.normalize()
    df = df.dropna(subset=["Date"]).sort_values("Date")
    if len(df) > int(lookback_days) + 50:
        df = df.tail(int(lookback_days) + 50).copy()
    need = {"Date", "Open", "High", "Low", "Close", "Volume"}
    if not need.issubset(set(df.columns)):
        raise ValueError(f"Alpha Vantage missing fields. Columns: {list(df.columns)}")
    df = df[["Date", "Open", "High", "Low", "Close", "Volume"]].reset_index(drop=True)
    # Normalize to standard lower-case schema used by the pipeline
    df = df.rename(
        columns={"Date": "date", "Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "volume"}
    )
    return df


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
    verbose: bool
    show_top: int
    enable_watchlist: bool
    range_max_pct: float
    breakout_range_max_pct: float  # NEW: hard max for breakout regime
    breakout_range_hard_max_pct: float  # NEW: absolute cap for breakout regime
    edge_pct: float
    vol_build_mult: float
    enable_early_long_pass: bool
    early_long_vwap_max: float
    early_long_min_vol_mult: float
    early_long_min_vwap_dist_atr: float
    latent_vwap_min: float
    latent_compression_min: float
    latent_volpersist_min: float
    latent_absorption_min: int
    latent_trigger_bps: int
    min_days_between_signals: int
    buffer_atr_mult: float
    buffer_cap_pct: float  # NEW: cap for effective breakout buffer
    cache_dir: Path
    cache_only: bool
    signals_log: Path
    step1_csv: Path
    step4_csv: Path
    skip_5b: bool
    max_anomaly_age_bdays: int
    anomaly_anchor_pre_bdays: int
    anomaly_anchor_post_bdays: int
    turning_ret_abs_min: float
    turning_travel_min: float
    turning_state_mode: str
    vwap_trend_mode: str
    direction_model: str
    factor_bias_avwap_min: float
    factor_ret20_min: float
    factor_volpersist_min: float
    factor_range_hard_max_pct: float
    factor_v2_long_drift_min: float
    factor_v2_long_drift_max: float
    factor_v2_long_bias_min: float
    factor_v2_long_bias_max: float
    factor_v2_long_ret20_min: float
    factor_v2_long_ret20_max: float
    factor_v2_short_drift_min: float
    factor_v2_short_drift_max: float
    factor_v2_short_bias_min: float
    factor_v2_short_bias_max: float
    factor_v2_short_ret20_min: float
    factor_v2_short_ret20_max: float
    factor_v2_range_hard_max_pct: float
    factor_v2_atr_hard_max_pct: float
    source: str
    config_yaml: Path
    workers: int
    ohlcv_snapshot_parquet: Optional[Path]
    no_signals_output: bool


def parse_args() -> Params:
    default_workers = max(1, int(os.getenv("QM_WORKERS", "4")))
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
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--show-top", type=int, default=25, help="Print top N signals for spot check.")

    ap.add_argument("--enable-watchlist", action="store_true", help="Also produce pre-break watchlist rows.")
    ap.add_argument("--range-max-pct", type=float, default=0.12, help="Max consolidation range as pct of price for watchlist.")
    ap.add_argument("--breakout-range-max-pct", type=float, default=0.15, help="BREAKOUT regime: hard max consolidation range as pct of price for entry signals.")
    ap.add_argument("--breakout-range-hard-max-pct", type=float, default=0.18, help="BREAKOUT regime: absolute max consolidation range as pct of price. Above this always skip.")
    ap.add_argument("--edge-pct", type=float, default=0.02, help="How close to range edge (pct) for watchlist.")
    ap.add_argument("--vol-build-mult", type=float, default=1.05, help="Mild volume build multiple vs vol MA for watchlist.")
    ap.add_argument("--enable-early-long-pass", action="store_true", help="Enable early LONG pass entries (default OFF).")
    # Backward-compatible alias from previous behavior where early pass was default ON.
    ap.add_argument("--disable-early-long-pass", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--early-long-vwap-max", type=float, default=0.02, help="EARLY_LONG_PASS: max vwap_dist_pct (0..x).")
    ap.add_argument("--early-long-min-vol-mult", type=float, default=1.05, help="EARLY_LONG_PASS: minimum relaxed volume build multiple vs vol MA.")
    ap.add_argument("--early-long-min-vwap-dist-atr", type=float, default=0.2, help="EARLY_LONG_PASS: minimum vwap_dist_atr.")

    ap.add_argument("--latent-vwap-min", type=float, default=0.01, help="LATENT regime: minimum abs(vwap_dist_pct) to allow signal.")
    ap.add_argument("--latent-compression-min", type=float, default=20.0, help="LATENT regime: minimum compression_score from Step 3 (if present).")
    ap.add_argument("--latent-volpersist-min", type=float, default=0.60, help="LATENT regime: minimum vol_persist_60d from Step 3 (if present).")
    ap.add_argument("--latent-absorption-min", type=int, default=0, help="LATENT regime: minimum absorption_count from Step 3 (0 disables).")
    ap.add_argument("--latent-trigger-bps", type=int, default=20, help="LATENT regime: trigger offset in basis points (20 = 0.20%%).")
    ap.add_argument("--buffer-cap-pct", type=float, default=0.02, help="Cap the effective breakout buffer (pct). Helps avoid late entries when ATR widening is large.")
    ap.add_argument("--cache-dir", type=str, default="", help="Optional cache folder for per-ticker OHLCV CSVs to stabilize repeated runs.")
    ap.add_argument("--cache-only", action="store_true", help="Use OHLCV cache only; do not attempt downloads.")
    ap.add_argument("--signals-log", type=str, default="", help="Optional path to a single append-only signals log (Parquet preferred). If unset, defaults to HoneyDew/data/signals/step5_log.parquet.")
    ap.add_argument("--step1-csv", type=str, default="", help="Optional Step1 candidates CSV to join ATS percentile/z-score metadata by ticker.")
    ap.add_argument("--step4-csv", type=str, default="", help="Optional Step4 market regime CSV (single row) to attach market regime context.")
    ap.add_argument(
        "--skip-5b",
        action="store_true",
        help="If set, do not auto-run Step 5b enrichment after Step 5 completes.",
    )
    ap.add_argument("--max-anomaly-age-bdays", type=int, default=-1, help="Diagnostic stale-anomaly threshold in business days (Step5 flag only; Step7 should decide drops). 0 disables. Default -1 = AUTO: T1->25, T2->40.")
    ap.add_argument("--anomaly-anchor-pre-bdays", type=int, default=5, help="Business-day buffer before anomaly_week_end_date when building the anchor window.")
    ap.add_argument("--anomaly-anchor-post-bdays", type=int, default=25, help="Business-day window after anomaly_week_end_date allowed for entries before the anomaly is treated as stale.")
    ap.add_argument(
        "--turning-ret-abs-min",
        type=float,
        default=0.08,
        help="Turning-state threshold on abs(ret_20d).",
    )
    ap.add_argument(
        "--turning-travel-min",
        type=float,
        default=0.35,
        help="Turning-state threshold on travel_60d.",
    )
    ap.add_argument(
        "--turning-state-mode",
        type=str,
        default="and",
        choices=["and", "or"],
        help="How turning_state is activated: and (stricter) or or (legacy).",
    )
    ap.add_argument(
        "--vwap-trend-mode",
        type=str,
        default="trend",
        choices=["trend", "mean_reversion"],
        help="Interpretation of VWAP drift gate. trend=long above VWAP; mean_reversion=long below VWAP.",
    )
    ap.add_argument(
        "--direction-model",
        type=str,
        default="factor_v1",
        choices=["legacy", "factor_v1", "factor_v2", "factor_v2_p0", "factor_v3", "factor_v3_long_v2mid_short", "factor_v4_tight", "hybrid", "hybrid_v2", "long_v1_short_v2"],
        help="Final direction resolver: legacy, factor_v1, factor_v2 (no range veto), factor_v2_p0 (v2 + breakout quality guards), factor_v3 (validated v3 bundle), factor_v3_long_v2mid_short / factor_v4_tight (LONG from v3 + SHORT from v2; legacy lane/oversold guards demoted), hybrid (legacy∩v1), hybrid_v2 (legacy∩v2), long_v1_short_v2 (LONG from v1, SHORT from v2).",
    )
    ap.add_argument("--factor-bias-avwap-min", type=float, default=0.03, help="factor_v1: minimum abs bias AVWAP distance for direction.")
    ap.add_argument("--factor-ret20-min", type=float, default=0.02, help="factor_v1: minimum abs ret_20d for direction.")
    ap.add_argument("--factor-volpersist-min", type=float, default=0.35, help="factor_v1: minimum vol_persist_60d.")
    ap.add_argument("--factor-range-hard-max-pct", type=float, default=0.25, help="factor_v1: hard range cap; above this force SKIP.")
    ap.add_argument("--factor-v2-long-drift-min", type=float, default=0.30, help="factor_v2: LONG minimum vwap_drift_atr.")
    ap.add_argument("--factor-v2-long-drift-max", type=float, default=1.20, help="factor_v2: LONG maximum vwap_drift_atr.")
    ap.add_argument("--factor-v2-long-bias-min", type=float, default=0.10, help="factor_v2: LONG minimum bias_long_avwap_dist_pct.")
    ap.add_argument("--factor-v2-long-bias-max", type=float, default=0.40, help="factor_v2: LONG maximum bias_long_avwap_dist_pct.")
    ap.add_argument("--factor-v2-long-ret20-min", type=float, default=0.01, help="factor_v2: LONG minimum ret_20d.")
    ap.add_argument("--factor-v2-long-ret20-max", type=float, default=0.25, help="factor_v2: LONG maximum ret_20d.")
    ap.add_argument("--factor-v2-short-drift-min", type=float, default=-1.20, help="factor_v2: SHORT minimum vwap_drift_atr.")
    ap.add_argument("--factor-v2-short-drift-max", type=float, default=-0.30, help="factor_v2: SHORT maximum vwap_drift_atr.")
    ap.add_argument("--factor-v2-short-bias-min", type=float, default=-0.40, help="factor_v2: SHORT minimum bias_short_avwap_dist_pct.")
    ap.add_argument("--factor-v2-short-bias-max", type=float, default=-0.10, help="factor_v2: SHORT maximum bias_short_avwap_dist_pct.")
    ap.add_argument("--factor-v2-short-ret20-min", type=float, default=-0.25, help="factor_v2: SHORT minimum ret_20d.")
    ap.add_argument("--factor-v2-short-ret20-max", type=float, default=-0.01, help="factor_v2: SHORT maximum ret_20d.")
    ap.add_argument("--factor-v2-range-hard-max-pct", type=float, default=0.14, help="factor_v2: hard range cap when range_pct is available.")
    ap.add_argument("--factor-v2-atr-hard-max-pct", type=float, default=0.07, help="factor_v2: hard ATR cap when atr_pct is available.")

    ap.add_argument(
        "--source",
        type=str,
        default="alphavantage",
        choices=["alphavantage", "yahoo"],
        help="OHLCV source (alphavantage primary, yahoo fallback).",
    )
    ap.add_argument("--config-yaml", type=str, default="", help="Optional path to config.yaml used to load Tiingo API key. Defaults to HoneyDew/config/config.yaml")
    ap.add_argument("--workers", type=int, default=default_workers, help="Parallel ticker workers.")
    ap.add_argument("--ohlcv-snapshot-parquet", type=str, default="", help="Optional immutable OHLCV snapshot parquet/csv to reuse for this run.")
    ap.add_argument(
        "--no-signals-output",
        action="store_true",
        help="Skip writing step5_signals_*.csv sidecar file (keeps step5_entry output and signals log).",
    )

    a = ap.parse_args()
    enable_early_long_pass = bool(getattr(a, "enable_early_long_pass", False))
    if bool(getattr(a, "disable_early_long_pass", False)):
        enable_early_long_pass = False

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
        verbose=bool(a.verbose),
        show_top=int(a.show_top),
        enable_watchlist=bool(a.enable_watchlist),
        range_max_pct=float(a.range_max_pct),
        breakout_range_max_pct=float(a.breakout_range_max_pct),
        breakout_range_hard_max_pct=float(a.breakout_range_hard_max_pct),
        edge_pct=float(a.edge_pct),
        vol_build_mult=float(a.vol_build_mult),
        enable_early_long_pass=enable_early_long_pass,
        early_long_vwap_max=float(a.early_long_vwap_max),
        early_long_min_vol_mult=float(a.early_long_min_vol_mult),
        early_long_min_vwap_dist_atr=float(a.early_long_min_vwap_dist_atr),
        latent_vwap_min=float(a.latent_vwap_min),
        latent_compression_min=float(a.latent_compression_min),
        latent_volpersist_min=float(a.latent_volpersist_min),
        latent_absorption_min=int(a.latent_absorption_min),
        latent_trigger_bps=int(a.latent_trigger_bps),
        min_days_between_signals=int(a.min_days_between_signals),
        buffer_atr_mult=float(a.buffer_atr_mult),
        buffer_cap_pct=float(a.buffer_cap_pct),
        cache_dir=Path(a.cache_dir) if str(a.cache_dir).strip() else Path(""),
        cache_only=bool(a.cache_only),
        signals_log=Path(a.signals_log) if str(a.signals_log).strip() else Path(""),
        step1_csv=Path(a.step1_csv) if str(a.step1_csv).strip() else Path(""),
        step4_csv=Path(a.step4_csv) if str(a.step4_csv).strip() else Path(""),
        skip_5b=bool(a.skip_5b),
        max_anomaly_age_bdays=int(a.max_anomaly_age_bdays),
        anomaly_anchor_pre_bdays=int(a.anomaly_anchor_pre_bdays),
        anomaly_anchor_post_bdays=int(a.anomaly_anchor_post_bdays),
        turning_ret_abs_min=float(a.turning_ret_abs_min),
        turning_travel_min=float(a.turning_travel_min),
        turning_state_mode=str(a.turning_state_mode).strip().lower(),
        vwap_trend_mode=str(a.vwap_trend_mode).strip().lower(),
        direction_model=str(a.direction_model).strip().lower(),
        factor_bias_avwap_min=float(a.factor_bias_avwap_min),
        factor_ret20_min=float(a.factor_ret20_min),
        factor_volpersist_min=float(a.factor_volpersist_min),
        factor_range_hard_max_pct=float(a.factor_range_hard_max_pct),
        factor_v2_long_drift_min=float(a.factor_v2_long_drift_min),
        factor_v2_long_drift_max=float(a.factor_v2_long_drift_max),
        factor_v2_long_bias_min=float(a.factor_v2_long_bias_min),
        factor_v2_long_bias_max=float(a.factor_v2_long_bias_max),
        factor_v2_long_ret20_min=float(a.factor_v2_long_ret20_min),
        factor_v2_long_ret20_max=float(a.factor_v2_long_ret20_max),
        factor_v2_short_drift_min=float(a.factor_v2_short_drift_min),
        factor_v2_short_drift_max=float(a.factor_v2_short_drift_max),
        factor_v2_short_bias_min=float(a.factor_v2_short_bias_min),
        factor_v2_short_bias_max=float(a.factor_v2_short_bias_max),
        factor_v2_short_ret20_min=float(a.factor_v2_short_ret20_min),
        factor_v2_short_ret20_max=float(a.factor_v2_short_ret20_max),
        factor_v2_range_hard_max_pct=float(a.factor_v2_range_hard_max_pct),
        factor_v2_atr_hard_max_pct=float(a.factor_v2_atr_hard_max_pct),
        source=str(a.source).strip().lower() if hasattr(a, "source") else "yahoo",
        config_yaml=Path(a.config_yaml).expanduser().resolve() if str(getattr(a, "config_yaml", "")).strip() else Path(""),
        workers=max(1, int(getattr(a, "workers", default_workers))),
        ohlcv_snapshot_parquet=Path(a.ohlcv_snapshot_parquet).expanduser().resolve() if str(getattr(a, "ohlcv_snapshot_parquet", "")).strip() else None,
        no_signals_output=bool(getattr(a, "no_signals_output", False)),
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


# === Run identifier helpers ===
def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _new_run_id() -> str:
    # Short, filesystem-safe run id
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{ts}_{uuid.uuid4().hex[:8]}"


def _normalize_text_series(series: pd.Series) -> pd.Series:
    s = series.astype("string").str.strip()
    return s.replace(
        {
            "": pd.NA,
            "nan": pd.NA,
            "NaN": pd.NA,
            "None": pd.NA,
            "NONE": pd.NA,
            "<NA>": pd.NA,
        }
    )


def _query_security_master_classification(tickers: List[str]) -> pd.DataFrame:
    cols = ["ticker", "industry", "sector", "gics_sector"]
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

    q = """
        WITH ranked AS (
            SELECT
                CAST(tic AS text) AS ticker,
                COALESCE(
                    NULLIF(BTRIM(CAST(gsubind AS text)), ''),
                    NULLIF(BTRIM(CAST(gind AS text)), ''),
                    NULLIF(BTRIM(CAST(ggroup AS text)), ''),
                    NULLIF(BTRIM(CAST(gsector AS text)), '')
                ) AS industry,
                NULLIF(BTRIM(CAST(gsector AS text)), '') AS gics_sector,
                ROW_NUMBER() OVER (
                    PARTITION BY CAST(tic AS text)
                    ORDER BY instrument_id DESC NULLS LAST
                ) AS rn
            FROM public.security_master
            WHERE tic IS NOT NULL
              AND CAST(tic AS text) = ANY(%s)
        )
        SELECT ticker, industry, gics_sector
        FROM ranked
        WHERE rn = 1
    """
    try:
        got = query_postgres_df_readonly(q, params=[list(uniq)])
    except Exception:
        return pd.DataFrame(columns=cols)
    if got is None or got.empty:
        return pd.DataFrame(columns=cols)

    out = got.copy()
    out["ticker"] = out["ticker"].astype(str).str.upper().str.strip()
    out["industry"] = _normalize_text_series(out.get("industry", pd.Series(dtype=object)))
    out["gics_sector"] = _normalize_text_series(out.get("gics_sector", pd.Series(dtype=object)))
    # Keep a generic sector alias for downstream compatibility.
    out["sector"] = _normalize_text_series(out["gics_sector"])
    out = out.dropna(subset=["ticker"]).drop_duplicates(subset=["ticker"], keep="first")
    out = out[["ticker", "industry", "sector", "gics_sector"]].copy()
    return out


def _attach_security_master_classification(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    if out.empty or "ticker" not in out.columns:
        return out

    out["ticker"] = _norm_ticker_series(out["ticker"])
    tickers = out["ticker"].dropna().astype(str).str.upper().str.strip().tolist()
    sm = _query_security_master_classification(tickers)
    if sm.empty:
        # Ensure columns exist even if DB lookup is unavailable.
        for c in ["industry", "sector", "gics_sector"]:
            if c not in out.columns:
                out[c] = ""
        return out

    merged = out.merge(sm, on="ticker", how="left", suffixes=("", "_sm"))
    for c in ["industry", "sector", "gics_sector"]:
        left = _normalize_text_series(merged.get(c, pd.Series(index=merged.index, dtype=object)))
        right = _normalize_text_series(merged.get(f"{c}_sm", pd.Series(index=merged.index, dtype=object)))
        merged[c] = right.combine_first(left).fillna("").astype(str)
        merged = merged.drop(columns=[f"{c}_sm"], errors="ignore")
    return merged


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
    cols = ["ticker", "report_date", "source"]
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
            report_date,
            source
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
    out["ticker"] = _norm_ticker_series(out.get("ticker", pd.Series(dtype=object)))
    out["report_date"] = pd.to_datetime(out.get("report_date"), errors="coerce").dt.normalize()
    out["source"] = out.get("source", "").astype(str)
    out = out.dropna(subset=["ticker", "report_date"]).drop_duplicates(subset=["ticker", "report_date"], keep="first")
    out = out.sort_values(["ticker", "report_date"], ascending=[True, True]).reset_index(drop=True)
    return out[["ticker", "report_date", "source"]]


def _attach_earnings_calendar_from_db(df: pd.DataFrame, *, asof_date: str, verbose: bool = False) -> pd.DataFrame:
    out = df.copy()
    for c, default_v in [("next_earnings_date", ""), ("days_to_earnings", np.nan), ("earnings_source", "")]:
        if c not in out.columns:
            out[c] = default_v
    if out.empty or "ticker" not in out.columns or "signal_date" not in out.columns:
        return out

    left = pd.DataFrame(
        {
            "_row_id": out.index,
            "ticker": _norm_ticker_series(out["ticker"]),
            "signal_date": pd.to_datetime(out["signal_date"], errors="coerce").dt.normalize(),
        }
    )
    left = left.dropna(subset=["ticker", "signal_date"]).sort_values(["signal_date", "ticker"], ascending=[True, True])
    if left.empty:
        return out

    min_signal_date = pd.Timestamp(left["signal_date"].min()).date()
    table_name = os.getenv("HD_EARNINGS_TABLE", "av_earnings_calendar_daily")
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
    calc_days = pd.Series(pd.NA, index=out.index, dtype="Int64")
    calc_src = pd.Series("", index=out.index, dtype=object)

    ridx = joined["_row_id"].values
    calc_next.loc[ridx] = joined["report_date"].values
    day_delta = (joined["report_date"] - joined["signal_date"]).dt.days
    calc_days.loc[ridx] = day_delta.astype("Int64").values
    calc_src.loc[ridx] = joined["source"].fillna("").astype(str).values

    cur_next = pd.to_datetime(out.get("next_earnings_date"), errors="coerce")
    cur_days = pd.to_numeric(out.get("days_to_earnings"), errors="coerce").astype("Int64")
    cur_src = out.get("earnings_source", "").astype(str)

    final_next = cur_next.where(cur_next.notna(), calc_next)
    final_days = cur_days.where(cur_days.notna(), calc_days)
    fill_src = cur_src.astype(str).str.strip().eq("") & final_next.notna()
    final_src = cur_src.mask(fill_src, calc_src)

    out["next_earnings_date"] = pd.to_datetime(final_next, errors="coerce").dt.strftime("%Y-%m-%d")
    out.loc[pd.to_datetime(final_next, errors="coerce").isna(), "next_earnings_date"] = ""
    out["days_to_earnings"] = pd.to_numeric(final_days, errors="coerce").astype("Int64")
    out["earnings_source"] = final_src.astype(str)
    out.loc[pd.to_datetime(final_next, errors="coerce").isna(), "earnings_source"] = ""

    if verbose:
        hits = int(pd.to_datetime(out["next_earnings_date"], errors="coerce").notna().sum())
        print(f"Step5 earnings lookup: populated {hits}/{len(out)} rows from public.{_safe_sql_ident(table_name, 'av_earnings_calendar_daily')}")
    return out


def load_universe(p: Params) -> pd.DataFrame:
    cols = [
        "ticker",
        "fetch_symbol",
        "yahoo_symbol",
        "industry",
        "sector",
        "gics_sector",
        "lane",
        "latent_ok",
        "compression_score",
        "vol_persist_60d",
        "absorption_count",
        "behavior_bias",
        "bias_long",
        "bias_short",
        "bias_long_avwap_dist_pct",
        "bias_short_avwap_dist_pct",
        "bias_short_anchor_date",
        "bias_short_anchor_type",
        "atr_pct",
        "anomaly_week_end_date",
        "ret_20d",
        "ret_60d",
        "travel_60d",
        "bias_missing_inputs",
        "latent_score",
        "latent_tier",
        "ret60_good",
        "ret60_strong",
        "volpersist_good",
        "volpersist_strong",
        "step01_history__percentile",
        "step01_history__z_score",
        "step01_history__ats_quiet_ok",
        "step01_history__ats_quiet_strict",
    ]
    try:
        df = pd.read_csv(p.in_csv)
    except pd.errors.EmptyDataError:
        print(f"!!! [WARNING] Input CSV is empty: {p.in_csv}")
        return pd.DataFrame(columns=cols)

    if df.empty:
        return pd.DataFrame(columns=cols)

    if "yahoo_symbol" in df.columns:
        df["fetch_symbol"] = df["yahoo_symbol"].astype(str)
    elif "ticker" in df.columns:
        df["fetch_symbol"] = df["ticker"].astype(str)
    else:
        raise ValueError("Input CSV must contain either yahoo_symbol or ticker column.")
    df["ticker"] = df.get("ticker", df["fetch_symbol"]).astype(str)
    # Preserve Step 3 / Step 2 metadata if present (used for regime routing)
    for c in [
        "industry",
        "sector",
        "gics_sector",
        "lane",
        "latent_ok",
        "compression_score",
        "vol_persist_60d",
        "absorption_count",
        "behavior_bias",
        "bias_long",
        "bias_short",
        "bias_long_avwap_dist_pct",
        "bias_short_avwap_dist_pct",
        "bias_short_anchor_date",
        "bias_short_anchor_type",
        "atr_pct",
        "anomaly_week_end_date",
        "ret_20d",
        "ret_60d",
        "travel_60d",
        "bias_missing_inputs",
        "latent_score",
        "latent_tier",
        "ret60_good",
        "ret60_strong",
        "volpersist_good",
        "volpersist_strong",
        "step01_history__percentile",
        "step01_history__z_score",
        "step01_history__ats_quiet_ok",
        "step01_history__ats_quiet_strict",
    ]:
        if c not in df.columns:
            df[c] = np.nan

    # Keep turning-state inputs explicit: preserve NaN for missing values.
    # Missingness is tracked in bias_missing_inputs and should not be silently converted to 0.0.
    ret_20d_raw = pd.to_numeric(df.get("ret_20d"), errors="coerce")
    travel_60d_raw = pd.to_numeric(df.get("travel_60d"), errors="coerce")
    bias_missing_raw = pd.to_numeric(df.get("bias_missing_inputs"), errors="coerce")
    bias_missing_prior = bias_missing_raw.fillna(0).astype(int) == 1
    missing_ret_travel = ret_20d_raw.isna() | travel_60d_raw.isna()
    df["bias_missing_inputs"] = np.where(missing_ret_travel | bias_missing_prior, 1, 0)
    df["ret_20d"] = ret_20d_raw
    df["travel_60d"] = travel_60d_raw
    return _attach_security_master_classification(df)


def _norm_ticker_series(s: pd.Series) -> pd.Series:
    return s.astype(str).str.strip().str.upper()


def load_step1_metadata(step1_csv: Path) -> pd.DataFrame:
    cols_out = [
        "ticker",
        "step01_history__percentile",
        "step01_history__z_score",
        "step01_history__ats_quiet_ok",
        "step01_history__ats_quiet_strict",
    ]
    if not step1_csv or str(step1_csv) in {"", "."} or (not step1_csv.exists()):
        return pd.DataFrame(columns=cols_out)

    try:
        s1 = pd.read_csv(step1_csv)
    except Exception:
        return pd.DataFrame(columns=cols_out)
    if s1 is None or s1.empty:
        return pd.DataFrame(columns=cols_out)

    tcol = None
    for c in ["ticker", "issueSymbolIdentifier", "step01_history__issueSymbolIdentifier"]:
        if c in s1.columns:
            tcol = c
            break
    if tcol is None:
        return pd.DataFrame(columns=cols_out)

    s1 = s1.copy()
    s1["ticker"] = _norm_ticker_series(s1[tcol])

    # Accept both legacy and prefixed column naming.
    pct_col = "step01_history__percentile" if "step01_history__percentile" in s1.columns else ("percentile" if "percentile" in s1.columns else None)
    z_col = "step01_history__z_score" if "step01_history__z_score" in s1.columns else ("z_score" if "z_score" in s1.columns else None)
    quiet_ok_col = "step01_history__ats_quiet_ok" if "step01_history__ats_quiet_ok" in s1.columns else ("ats_quiet_ok" if "ats_quiet_ok" in s1.columns else None)
    quiet_strict_col = "step01_history__ats_quiet_strict" if "step01_history__ats_quiet_strict" in s1.columns else ("ats_quiet_strict" if "ats_quiet_strict" in s1.columns else None)

    out = pd.DataFrame({"ticker": s1["ticker"]})
    out["step01_history__percentile"] = pd.to_numeric(s1[pct_col], errors="coerce") if pct_col else np.nan
    out["step01_history__z_score"] = pd.to_numeric(s1[z_col], errors="coerce") if z_col else np.nan
    if quiet_ok_col:
        out["step01_history__ats_quiet_ok"] = pd.to_numeric(s1[quiet_ok_col], errors="coerce")
    else:
        out["step01_history__ats_quiet_ok"] = (pd.to_numeric(out["step01_history__percentile"], errors="coerce") < float(QUALITY_THRESHOLDS["ats_pct_quiet_ok"])).astype(int)
    if quiet_strict_col:
        out["step01_history__ats_quiet_strict"] = pd.to_numeric(s1[quiet_strict_col], errors="coerce")
    else:
        out["step01_history__ats_quiet_strict"] = (pd.to_numeric(out["step01_history__percentile"], errors="coerce") < 0.417).astype(int)

    out = out.drop_duplicates(subset=["ticker"], keep="last")
    return out


def load_step4_context(step4_csv: Path) -> Dict[str, Any]:
    out = {
        "market_regime": "",
        "market_regime_score": np.nan,
        "market_risk_mult": np.nan,
        "is_peak_bull": 0,
    }
    if not step4_csv or str(step4_csv) in {"", "."} or (not step4_csv.exists()):
        return out

    try:
        s4 = pd.read_csv(step4_csv)
    except Exception:
        return out
    if s4 is None or s4.empty:
        return out
    row = s4.iloc[0].to_dict()
    regime = str(row.get("regime", "") or "").strip().upper()
    out["market_regime"] = regime
    out["market_regime_score"] = _num_or_nan(row.get("regime_score"))
    out["market_risk_mult"] = _num_or_nan(row.get("risk_mult"))
    is_peak = row.get("is_peak_bull", 0)
    try:
        out["is_peak_bull"] = int(pd.to_numeric(is_peak, errors="coerce")) if not pd.isna(is_peak) else 0
    except Exception:
        out["is_peak_bull"] = 1 if (regime == "BULL" and np.isfinite(_num_or_nan(row.get("regime_score"))) and float(_num_or_nan(row.get("regime_score"))) >= 90.0) else 0
    return out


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


def _default_config_yaml() -> Path:
    # scripts/ -> HoneyDew/ ; config/config.yaml
    return Path(__file__).resolve().parents[1] / "config" / "config.yaml"


def _load_tiingo_api_key(config_path: Path) -> str | None:
    """Load Tiingo API key from HoneyDew config YAML.

    Supported shapes:
      - tiingo: { api_key: "..." }
      - tiingo_api_key: "..."
      - tiingo: { token: "..." }

    Returns None if file missing or key not found.
    """
    try:
        from utilities.tiingo import get_token
        env_key = get_token()
        if env_key:
            return env_key
    except Exception:
        pass

    try:
        if not config_path.exists():
            return None
        text = config_path.read_text(encoding="utf-8")
    except Exception:
        return None

    if yaml is not None:
        try:
            obj = yaml.safe_load(text) or {}
            if isinstance(obj, dict):
                t = obj.get("tiingo")
                if isinstance(t, dict):
                    v = t.get("api_key") or t.get("token")
                    if isinstance(v, str) and v.strip():
                        return v.strip()
                v2 = obj.get("tiingo_api_key")
                if isinstance(v2, str) and v2.strip():
                    return v2.strip()
        except Exception:
            pass

    # Minimal fallback parse (handles top-level or nested tiingo: api_key)
    lines = text.splitlines()
    in_tiingo = False
    tiingo_indent = None
    for line in lines:
        raw = line.rstrip("\n")
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if s.lower().startswith("tiingo_api_key") and ":" in s:
            return s.split(":", 1)[1].strip().strip('"').strip("'")
        if s.lower().startswith("tiingo:") and s.endswith(":"):
            in_tiingo = True
            tiingo_indent = len(raw) - len(raw.lstrip(" "))
            continue
        if in_tiingo:
            indent = len(raw) - len(raw.lstrip(" "))
            if tiingo_indent is not None and indent <= tiingo_indent:
                in_tiingo = False
                tiingo_indent = None
                continue
            if ":" in s:
                key, val = s.split(":", 1)
                key = key.strip().lower()
                if key in {"api_key", "token"}:
                    v = val.strip().strip('"').strip("'")
                    if v:
                        return v
    return None


def _write_cache_meta(cache_dir: Path, ticker: str, source: str) -> None:
    safe = ticker.replace("/", "_").replace("^", "_")
    meta_path = cache_dir / f"ohlcv_{safe}.meta.json"
    payload = {
        "ticker": ticker,
        "source": source,
        "updated_at_utc": pd.Timestamp.now(tz="UTC").isoformat(),
    }
    try:
        meta_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except Exception:
        pass


def _cache_paths(cache_dir: Path, ticker: str) -> tuple[Path, Path]:
    safe = ticker.replace("/", "_").replace("^", "_")
    parquet_path = cache_dir / f"ohlcv_{safe}.parquet"
    csv_path = cache_dir / f"ohlcv_{safe}.csv"
    return parquet_path, csv_path


def _read_cache_file(path: Path) -> pd.DataFrame:
    if path.suffix.lower() in {".parquet", ".pq"}:
        return pd.read_parquet(path)
    return pd.read_csv(path)


def _write_cache_file(df: pd.DataFrame, cache_dir: Path, ticker: str) -> None:
    parquet_path, csv_path = _cache_paths(cache_dir, ticker)
    try:
        df.to_parquet(parquet_path, index=False, compression="zstd")
        return
    except Exception:
        try:
            df.to_csv(csv_path, index=False)
        except Exception:
            pass


def fetch_ohlcv_tiingo(symbol: str, lookback_days: int, api_key: str, session: requests.Session | None = None) -> pd.DataFrame:
    """Fetch daily OHLCV from Tiingo.

    Returns columns: date, open, high, low, close, volume
    """
    if tiingo_fetch_daily is None:
        raise RuntimeError("utilities.tiingo helper missing")

    # Use a generous window so lookback_days slicing is stable.
    pad_days = int(max(200, (lookback_days or 365) + 60))
    end_dt = (pd.Timestamp.now(tz="UTC").normalize() + pd.Timedelta(days=1)).date().isoformat()
    start_dt = (pd.Timestamp.now(tz="UTC").normalize() - pd.Timedelta(days=pad_days)).date().isoformat()

    df = tiingo_fetch_daily(
        symbol,
        start_date=start_dt,
        end_date=end_dt,
        token=api_key
    )
    
    if df.empty:
        raise ValueError("No Tiingo rows returned")

    # utilities.tiingo returns: date, open, high, low, close, volume...
    col_map = {
        "date": "date",
        "open": "open",
        "high": "high",
        "low": "low",
        "close": "close",
        "volume": "volume",
    }
    df = df.rename(columns={k: v for k, v in col_map.items() if k in df.columns})

    req = ["date", "open", "high", "low", "close", "volume"]
    missing = [c for c in req if c not in df.columns]
    if missing:
        raise ValueError(f"Tiingo missing required fields {missing}. Columns: {list(df.columns)}")

    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    if hasattr(df["date"].dt, "tz"):
        try:
            df["date"] = df["date"].dt.tz_convert(None)
        except Exception:
            try:
                df["date"] = df["date"].dt.tz_localize(None)
            except Exception:
                pass
    df = df.dropna(subset=["date"]).sort_values("date")
    df = df.dropna(subset=["open", "high", "low", "close", "volume"])

    if lookback_days and lookback_days > 0:
        cutoff = df["date"].max() - pd.Timedelta(days=lookback_days)
        df = df[df["date"] >= cutoff].copy()

    return df[["date", "open", "high", "low", "close", "volume"]]


def fetch_ohlcv_cached(
    symbol: str,
    lookback_days: int,
    cache_dir: Path,
    source: str = "yahoo",
    tiingo_api_key: str | None = None,
    session: requests.Session | None = None,
    retries: int = 3,
    retry_sleep: float = 0.75,
    cache_only: bool = False,
) -> pd.DataFrame:
    """Fetch OHLCV from cache if available and fresh; otherwise download and cache.

    Cache is per-symbol (parquet preferred). If cache exists and its max(date) is within 2 days of today,
    we reuse it to stabilize repeated runs (Yahoo transient empty replies).
    """
    cache_path = None
    if cache_dir and str(cache_dir) not in [".", ""]:
        cache_dir.mkdir(parents=True, exist_ok=True)
        parquet_path, csv_path = _cache_paths(cache_dir, symbol)
        for cand in [parquet_path, csv_path]:
            if cand.exists():
                cache_path = cand
                try:
                    c = _read_cache_file(cand)
                    if "date" in c.columns:
                        c["date"] = pd.to_datetime(c["date"])
                        if hasattr(c["date"].dt, "tz"):
                            try:
                                c["date"] = c["date"].dt.tz_convert(None)
                            except Exception:
                                try:
                                    c["date"] = c["date"].dt.tz_localize(None)
                                except Exception:
                                    pass
                        c = c.sort_values("date")
                        if len(c) > 0:
                            maxd = c["date"].max().normalize()
                            today = pd.Timestamp.now(tz="UTC").normalize()
                            # consider fresh if within 2 calendar days
                            if (today - maxd).days <= 2:
                                # apply lookback truncation consistently
                                if lookback_days and lookback_days > 0:
                                    cutoff = c["date"].max() - pd.Timedelta(days=lookback_days)
                                    c = c[c["date"] >= cutoff].copy()
                                # Guard against tiny provider caches
                                if source in {"tiingo", "alphavantage"} and len(c) < 30:
                                    raise ValueError("Provider cache too short; forcing refresh")
                                return c
                except Exception:
                    pass
        if cache_only:
            raise ValueError("cache_only_no_cache")

    last_err: Exception | None = None
    for i in range(max(1, retries)):
        try:
            used_source = source
            if source == "alphavantage":
                try:
                    df = fetch_ohlcv_alphavantage(symbol, lookback_days)
                except Exception:
                    # Fallback to Tiingo -> Yahoo
                    if tiingo_api_key:
                        try:
                            used_source = "tiingo"
                            df = fetch_ohlcv_tiingo(symbol, lookback_days, api_key=tiingo_api_key, session=session)
                        except Exception:
                            used_source = "yahoo"
                            df = fetch_ohlcv_yahoo(symbol, lookback_days)
                    else:
                        used_source = "yahoo"
                        df = fetch_ohlcv_yahoo(symbol, lookback_days)
            elif source == "tiingo":
                try:
                    df = fetch_ohlcv_tiingo(symbol, lookback_days, api_key=tiingo_api_key, session=session)
                except Exception:
                    # Fallback to Yahoo
                    used_source = "yahoo"
                    df = fetch_ohlcv_yahoo(symbol, lookback_days)
            else:
                df = fetch_ohlcv_yahoo(symbol, lookback_days)
            # Normalize to standard schema: date/open/high/low/close/volume
            if "Date" in df.columns and "date" not in df.columns:
                df = df.rename(columns={"Date": "date"})
            if "Open" in df.columns and "open" not in df.columns:
                df = df.rename(
                    columns={"Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "volume"}
                )
            # Normalize possible index-based dates
            if "date" not in df.columns and df.index.name in {"Date", "date"}:
                df = df.reset_index().rename(columns={df.index.name: "date"})
            if "date" in df.columns:
                df["date"] = pd.to_datetime(df["date"], errors="coerce")
            req = {"date", "open", "high", "low", "close", "volume"}
            if not req.issubset(set(df.columns)):
                raise ValueError(f"OHLCV missing required columns. Columns: {list(df.columns)}")
            df = df[["date", "open", "high", "low", "close", "volume"]].dropna().sort_values("date")

            if cache_dir and str(cache_dir) not in [".", ""]:
                _write_cache_file(df, cache_dir, symbol)
                _write_cache_meta(cache_dir, symbol, used_source)
            return df
        except Exception as e:
            last_err = e
            if i < retries - 1:
                import time
                time.sleep(retry_sleep)

    # If download failed but cache exists, fall back to cache even if stale
    if cache_dir and str(cache_dir) not in [".", ""]:
        parquet_path, csv_path = _cache_paths(cache_dir, symbol)
        for cand in [parquet_path, csv_path]:
            if not cand.exists():
                continue
            try:
                c = _read_cache_file(cand)
                c["date"] = pd.to_datetime(c["date"])
                if hasattr(c["date"].dt, "tz"):
                    try:
                        c["date"] = c["date"].dt.tz_convert(None)
                    except Exception:
                        try:
                            c["date"] = c["date"].dt.tz_localize(None)
                        except Exception:
                            pass
                c = c.sort_values("date")
                if lookback_days and lookback_days > 0:
                    cutoff = c["date"].max() - pd.Timedelta(days=lookback_days)
                    c = c[c["date"] >= cutoff].copy()
                return c
            except Exception:
                pass

    raise last_err if last_err is not None else ValueError("Unknown download failure")


def fetch_ohlcv_yahoo(symbol: str, lookback_days: int) -> pd.DataFrame:
    """Fallback wrapper that uses get_ohlcv_daily to respect global provider priorities."""
    if get_ohlcv_daily is None:
        raise ValueError("get_ohlcv_daily accessor unavailable")
    
    end_dt = date.today()
    start_dt = end_dt - timedelta(days=max(int(lookback_days), 200) + 60)
    
    # We use 'yahoo' as provider_preference but let get_ohlcv_daily handle the 
    # actual attempt order (which now prioritizes alphavantage).
    df = get_ohlcv_daily(
        [str(symbol).upper().strip()],
        start_date=start_dt,
        end_date=end_dt,
        provider_preference="yahoo"
    )
    
    if df is None or df.empty:
        raise ValueError(f"No OHLCV rows returned for {symbol} via accessor")

    df = df[["date", "open", "high", "low", "close", "volume"]].copy()
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df = df.sort_values("date").dropna(subset=["date", "open", "high", "low", "close", "volume"])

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


def anchored_vwap_series(df: pd.DataFrame) -> pd.Series:
    tp = (df["high"] + df["low"] + df["close"]) / 3.0
    pv = (tp * df["volume"]).cumsum()
    vv = df["volume"].cumsum()
    out = pv / vv
    return out.astype(float)


def acceptance_ok(closes: np.ndarray, level: float, side: str, k: int) -> bool:
    if len(closes) < k:
        return False
    lastk = closes[-k:]
    if side == "LONG":
        return bool(np.all(lastk > level))
    if side == "SHORT":
        return bool(np.all(lastk < level))
    return False



VWAP_ACCEPT_TOL_PCT = 0.03
TREND_CLEAR_DOWNTREND_DD_MAX = -0.35
TREND_CLEAR_DOWNTREND_SLOPE_MAX = -0.0005
TREND_STRONG_DOWNTREND_SLOPE_MAX = -0.0010
TREND_CLEAR_UPTREND_DD_MIN = -0.25
TREND_STRONG_UPTREND_DD_MIN = -0.15
TREND_STRONG_UPTREND_SMA50_DIST_MIN = 0.03
TREND_STRONG_UPTREND_SMA200_DIST_MIN = 0.05
TREND_STRONG_UPTREND_SMA50_VS_200_MIN = 0.03
TREND_STRONG_UPTREND_SLOPE_MIN = 0.0010


def _safe_div(num: Any, den: Any) -> float:
    try:
        a = float(num)
        b = float(den)
        if (not np.isfinite(a)) or (not np.isfinite(b)) or b == 0.0:
            return float("nan")
        out = a / b
        return float(out) if np.isfinite(out) else float("nan")
    except Exception:
        return float("nan")


def compute_trend_guardrail_features(df: pd.DataFrame) -> Dict[str, Any]:
    """Compute trend guardrail metrics and tags using as-of OHLCV only."""
    out: Dict[str, Any] = {
        "sma20_dist": np.nan,
        "sma50_dist": np.nan,
        "sma200_dist": np.nan,
        "sma50_vs_200": np.nan,
        "dd_52w": np.nan,
        "sma200_slope_20d": np.nan,
        "is_clear_downtrend": 0,
        "is_strong_downtrend": 0,
        "is_clear_uptrend": 0,
        "is_strong_uptrend": 0,
    }
    if df is None or len(df) == 0:
        return out

    d = df.copy().sort_values("date")
    close = pd.to_numeric(d.get("close"), errors="coerce")
    high = pd.to_numeric(d.get("high"), errors="coerce")
    if close is None or close.empty:
        return out

    sma20_s = close.rolling(20, min_periods=20).mean()
    sma50_s = close.rolling(50, min_periods=50).mean()
    sma200_s = close.rolling(200, min_periods=200).mean()

    last_close = _num_or_nan(close.iloc[-1])
    sma20 = _num_or_nan(sma20_s.iloc[-1]) if len(sma20_s) else float("nan")
    sma50 = _num_or_nan(sma50_s.iloc[-1]) if len(sma50_s) else float("nan")
    sma200 = _num_or_nan(sma200_s.iloc[-1]) if len(sma200_s) else float("nan")

    # 52-week high from highs, as-of only.
    if high is not None and len(high) > 0:
        high_52w_s = high.rolling(252, min_periods=252).max()
        high_52w = _num_or_nan(high_52w_s.iloc[-1]) if len(high_52w_s) else float("nan")
    else:
        high_52w = float("nan")

    sma200_t = sma200
    sma200_t20 = _num_or_nan(sma200_s.shift(20).iloc[-1]) if len(sma200_s) else float("nan")
    raw_slope_20d = _safe_div(sma200_t, sma200_t20) - 1.0 if np.isfinite(_safe_div(sma200_t, sma200_t20)) else float("nan")
    sma200_slope_20d = _safe_div(raw_slope_20d, 20.0)

    sma20_dist = _safe_div(last_close, sma20) - 1.0 if np.isfinite(_safe_div(last_close, sma20)) else float("nan")
    sma50_dist = _safe_div(last_close, sma50) - 1.0 if np.isfinite(_safe_div(last_close, sma50)) else float("nan")
    sma200_dist = _safe_div(last_close, sma200) - 1.0 if np.isfinite(_safe_div(last_close, sma200)) else float("nan")
    sma50_vs_200 = _safe_div(sma50, sma200) - 1.0 if np.isfinite(_safe_div(sma50, sma200)) else float("nan")
    dd_52w = _safe_div(last_close, high_52w) - 1.0 if np.isfinite(_safe_div(last_close, high_52w)) else float("nan")

    finite_slope = bool(np.isfinite(sma200_slope_20d))

    is_clear_downtrend = bool(
        finite_slope
        and np.isfinite(sma50_dist)
        and np.isfinite(sma200_dist)
        and np.isfinite(sma50_vs_200)
        and np.isfinite(dd_52w)
        and (sma50_dist < 0.0)
        and (sma200_dist < 0.0)
        and (sma50_vs_200 < 0.0)
        and (dd_52w <= float(TREND_CLEAR_DOWNTREND_DD_MAX))
        and (sma200_slope_20d <= float(TREND_CLEAR_DOWNTREND_SLOPE_MAX))
    )
    is_strong_downtrend = bool(
        is_clear_downtrend and (sma200_slope_20d <= float(TREND_STRONG_DOWNTREND_SLOPE_MAX))
    )

    is_clear_uptrend = bool(
        finite_slope
        and np.isfinite(sma50_dist)
        and np.isfinite(sma200_dist)
        and np.isfinite(sma50_vs_200)
        and np.isfinite(dd_52w)
        and (sma50_dist > 0.0)
        and (sma200_dist > 0.0)
        and (sma50_vs_200 > 0.0)
        and (dd_52w >= float(TREND_CLEAR_UPTREND_DD_MIN))
        and (sma200_slope_20d > 0.0)
    )
    is_strong_uptrend = bool(
        finite_slope
        and np.isfinite(sma50_dist)
        and np.isfinite(sma200_dist)
        and np.isfinite(sma50_vs_200)
        and np.isfinite(dd_52w)
        and (sma50_dist > float(TREND_STRONG_UPTREND_SMA50_DIST_MIN))
        and (sma200_dist > float(TREND_STRONG_UPTREND_SMA200_DIST_MIN))
        and (sma50_vs_200 > float(TREND_STRONG_UPTREND_SMA50_VS_200_MIN))
        and (dd_52w >= float(TREND_STRONG_UPTREND_DD_MIN))
        and (sma200_slope_20d > float(TREND_STRONG_UPTREND_SLOPE_MIN))
    )

    out.update(
        {
            "sma20_dist": float(sma20_dist) if np.isfinite(sma20_dist) else np.nan,
            "sma50_dist": float(sma50_dist) if np.isfinite(sma50_dist) else np.nan,
            "sma200_dist": float(sma200_dist) if np.isfinite(sma200_dist) else np.nan,
            "sma50_vs_200": float(sma50_vs_200) if np.isfinite(sma50_vs_200) else np.nan,
            "dd_52w": float(dd_52w) if np.isfinite(dd_52w) else np.nan,
            "sma200_slope_20d": float(sma200_slope_20d) if np.isfinite(sma200_slope_20d) else np.nan,
            "is_clear_downtrend": int(is_clear_downtrend),
            "is_strong_downtrend": int(is_strong_downtrend),
            "is_clear_uptrend": int(is_clear_uptrend),
            "is_strong_uptrend": int(is_strong_uptrend),
        }
    )
    return out


def _normalize_bias_label(val: Any) -> str:
    s = str(val or "").strip().upper()
    return s if s in {"BULL", "BEAR", "NEUTRAL"} else ""


def _bias_context(
    meta: Dict[str, Any],
    vwap_dist_pct: float,
    atr_pct_v: float,
    turning_ret_abs_min: float = 0.08,
    turning_travel_min: float = 0.35,
    turning_state_mode: str = "or",
) -> Dict[str, Any]:
    """Select effective bias and expose audit fields used by Step 5."""
    def _num(x: Any) -> float:
        try:
            if x is None or (isinstance(x, str) and x.strip() == ""):
                return float("nan")
            v = float(x)
            return v if np.isfinite(v) else float("nan")
        except Exception:
            return float("nan")

    ret_20d_v = _num(meta.get("ret_20d"))
    travel_60d_v = _num(meta.get("travel_60d"))
    turning_state_mode = str(turning_state_mode or "or").strip().lower()
    if not np.isfinite(turning_ret_abs_min) or turning_ret_abs_min <= 0:
        turning_ret_abs_min = 0.08
    if not np.isfinite(turning_travel_min) or turning_travel_min <= 0:
        turning_travel_min = 0.35
    ret_pass = np.isfinite(ret_20d_v) and abs(float(ret_20d_v)) >= float(turning_ret_abs_min)
    travel_pass = np.isfinite(travel_60d_v) and float(travel_60d_v) >= float(turning_travel_min)
    if turning_state_mode == "and":
        turning_state = bool(ret_pass and travel_pass)
    else:
        turning_state = bool(ret_pass or travel_pass)

    bias_long = _normalize_bias_label(meta.get("bias_long"))
    behavior_bias = _normalize_bias_label(meta.get("behavior_bias"))
    bias_short = _normalize_bias_label(meta.get("bias_short"))
    if not bias_long:
        bias_long = behavior_bias if behavior_bias else "NEUTRAL"

    if turning_state and bias_short:
        bias_eff = bias_short
        bias_used = "bias_short"
    elif turning_state:
        bias_eff = behavior_bias if behavior_bias else bias_long
        bias_used = "behavior_bias_fallback"
    else:
        if _normalize_bias_label(meta.get("bias_long")):
            bias_eff = bias_long
            bias_used = "bias_long"
        else:
            bias_eff = behavior_bias if behavior_bias else "NEUTRAL"
            bias_used = "behavior_bias_fallback"

    # Missing-marker is computed in load_universe and can also be derived here.
    missing_flag = 0
    try:
        missing_flag = 1 if int(float(meta.get("bias_missing_inputs"))) == 1 else 0
    except Exception:
        missing_flag = int((not np.isfinite(ret_20d_v)) or (not np.isfinite(travel_60d_v)))

    # Safety guard: never allow directional bias when bias inputs are marked missing.
    if missing_flag == 1:
        bias_eff = "NEUTRAL"
        bias_used = "missing_inputs_neutral"

    vwap_dist_atr = float("nan")
    if np.isfinite(vwap_dist_pct) and np.isfinite(atr_pct_v):
        vwap_dist_atr = abs(float(vwap_dist_pct)) / max(float(atr_pct_v), 1e-6)

    return {
        "turning_state": int(turning_state),
        "bias_eff": str(bias_eff),
        "bias_used": str(bias_used),
        "bias_missing_inputs": int(missing_flag),
        "vwap_dist_atr": float(vwap_dist_atr) if np.isfinite(vwap_dist_atr) else np.nan,
    }


# --- Regime kill switch: "deal pop then fade" (event pop + distribution candle)
def deal_pop_fade_flag(
    d: pd.DataFrame,
    vol_ma_window: int = 20,
    vol_spike_mult: float = 6.0,
    gap_up_thr: float = 0.10,
    weak_close_thr: float = 0.50,
) -> bool:
    """Detect a classic event-driven distribution candle ("deal pop then fade").

    Heuristic:
      - Big gap up (open vs prior close)
      - Massive volume spike vs 20D average
      - Weak close within the day's range

    This is a kill-switch filter intended for BREAKOUT signals.
    """
    try:
        if d is None or len(d) < max(3, int(vol_ma_window) + 2):
            return False

        dd = d.sort_values("date").copy()
        last = dd.iloc[-1]
        prev = dd.iloc[-2]

        o = float(last["open"])
        h = float(last["high"])
        l = float(last["low"])
        c = float(last["close"])
        v = float(last["volume"])
        prev_c = float(prev["close"])

        if prev_c <= 0 or v <= 0:
            return False

        # Volume spike vs trailing MA on prior bars (avoid leakage)
        ma_slice = dd.iloc[-(int(vol_ma_window) + 1) : -1]
        vol_ma = float(ma_slice["volume"].mean()) if len(ma_slice) > 0 else float("nan")
        if not np.isfinite(vol_ma) or vol_ma <= 0:
            return False
        vol_spike = v >= (float(vol_spike_mult) * vol_ma)

        # Gap-up
        gap_up = (o - prev_c) / prev_c

        # Weak close in range
        rng = (h - l)
        if rng <= 0:
            return False
        weak_close = (c - l) / rng

        return bool((gap_up > float(gap_up_thr)) and vol_spike and (weak_close < float(weak_close_thr)))
    except Exception:
        return False


def compute_vwap_trend_features(
    anchored_slice: pd.DataFrame,
    atr_pct_v: float,
) -> Tuple[float, float, float, float]:
    window = 5
    if len(anchored_slice) < window:
        return 0.0, float("nan"), float("nan"), float("nan")

    avwap_series = anchored_vwap_series(anchored_slice)
    v = avwap_series.iloc[-window:].values
    x = np.arange(window)
    beta = np.polyfit(x, v, 1)[0]
    last_close = float(anchored_slice["close"].iloc[-1])
    slope_norm = beta / last_close if last_close != 0 else 0.0

    slope_mom_norm = float("nan")
    if len(anchored_slice) >= window * 2:
        v_prev = avwap_series.iloc[-window * 2 : -window].values
        beta_prev = np.polyfit(x, v_prev, 1)[0]
        slope_mom_norm = (beta - beta_prev) / last_close if last_close != 0 else 0.0

    atr_dollars = float(atr_pct_v) * float(last_close) if np.isfinite(atr_pct_v) else float("nan")
    if not np.isfinite(atr_dollars) or atr_dollars <= 0:
        slope_atr = float("nan")
        drift_5 = float("nan")
    else:
        slope_atr = beta / atr_dollars
        drift_5 = ((anchored_slice["close"] - avwap_series) / atr_dollars).rolling(window).mean().iloc[-1]
        drift_5 = float(drift_5) if np.isfinite(drift_5) else float("nan")

    return float(slope_norm), float(slope_atr), float(drift_5), float(slope_mom_norm)


def resolve_vwap_trend_accept(
    vwap_drift_atr: float,
    avwap_slope_norm: float,
    avwap_slope_atr: float,
    trend_mode: str = "trend",
) -> Tuple[bool, bool]:
    """Return (accept_long, accept_short) for VWAP drift/slope gate.

    trend mode:
      - long prefers positive drift, short prefers negative drift.
    mean_reversion mode:
      - long prefers negative drift, short prefers positive drift.
    """
    mode = str(trend_mode or "trend").strip().lower()
    if mode not in {"trend", "mean_reversion"}:
        mode = "trend"

    if np.isfinite(vwap_drift_atr):
        if mode == "mean_reversion":
            drift_ok_long = vwap_drift_atr < 0
            drift_ok_short = vwap_drift_atr > 0
        else:
            drift_ok_long = vwap_drift_atr > 0
            drift_ok_short = vwap_drift_atr < 0
    else:
        drift_ok_long = True
        drift_ok_short = True

    slope_ref = avwap_slope_atr if np.isfinite(avwap_slope_atr) else avwap_slope_norm
    slope_ok_long = np.isfinite(slope_ref) and slope_ref > 0
    slope_ok_short = np.isfinite(slope_ref) and slope_ref < 0
    return bool(drift_ok_long and slope_ok_long), bool(drift_ok_short and slope_ok_short)


def _num_or_nan(x: Any) -> float:
    try:
        if x is None or (isinstance(x, str) and x.strip() == ""):
            return float("nan")
        v = float(x)
        return v if np.isfinite(v) else float("nan")
    except Exception:
        return float("nan")


def _direction_to_set(direction: str) -> set[str]:
    d = str(direction or "").strip().upper()
    if d == "LONG":
        return {"LONG"}
    if d == "SHORT":
        return {"SHORT"}
    if d == "BOTH":
        return {"LONG", "SHORT"}
    return set()


def _set_to_direction(sides: set[str]) -> str:
    if sides == {"LONG"}:
        return "LONG"
    if sides == {"SHORT"}:
        return "SHORT"
    if sides == {"LONG", "SHORT"}:
        return "BOTH"
    return "SKIP"


def resolve_direction_model(
    legacy_direction: str,
    factor_direction: str,
    factor_v2_direction: str,
    factor_v2_p0_direction: str,
    factor_v3_direction: str,
    model: str,
    lane: str = "",
    vwap_dist_pct: float = float("nan"),
    entry_regime: str = "",
    latent_ok: Any = False,
    atr_pct: float = float("nan"),
    bias_long_avwap_dist_pct: float = float("nan"),
    vol_persist_60d: float = float("nan"),
    ret_20d: float = float("nan"),
    vwap_drift_atr: float = float("nan"),
) -> str:
    m = str(model or "legacy").strip().lower()
    if m == "legacy":
        return str(legacy_direction or "SKIP").upper()
    if m == "factor_v1":
        return str(factor_direction or "SKIP").upper()
    if m == "factor_v2":
        return str(factor_v2_direction or "SKIP").upper()
    if m == "factor_v2_p0":
        return str(factor_v2_p0_direction or "SKIP").upper()
    if m == "factor_v3":
        return str(factor_v3_direction or "SKIP").upper()

    if m in {"factor_v3_long_v2mid_short", "factor_v4_tight"}:
        sides: set[str] = set()
        if "LONG" in _direction_to_set(factor_v3_direction):
            sides.add("LONG")
        short_from_v2 = "SHORT" in _direction_to_set(factor_v2_direction)
        if short_from_v2:
            sides.add("SHORT")
        return _set_to_direction(sides)

    # hybrid_v1/hybrid alias: require directional agreement between legacy and factor_v1.
    if m in {"hybrid", "hybrid_v1"}:
        ls = _direction_to_set(legacy_direction)
        fs = _direction_to_set(factor_direction)
        inter = ls.intersection(fs)
        return _set_to_direction(inter)

    # hybrid_v2: require directional agreement between legacy and factor_v2.
    if m == "hybrid_v2":
        ls = _direction_to_set(legacy_direction)
        fs = _direction_to_set(factor_v2_direction)
        inter = ls.intersection(fs)
        return _set_to_direction(inter)

    # long_v1_short_v2: compose sides from different factor models.
    if m == "long_v1_short_v2":
        long_from_v1 = "LONG" in _direction_to_set(factor_direction)
        short_from_v2 = "SHORT" in _direction_to_set(factor_v2_direction)
        sides: set[str] = set()
        if long_from_v1:
            sides.add("LONG")
        if short_from_v2:
            sides.add("SHORT")
        return _set_to_direction(sides)

    return str(legacy_direction or "SKIP").upper()


def compute_factor_direction(meta: Dict[str, Any], feat: Dict[str, Any], p: Params) -> Dict[str, Any]:
    """Factor-based directional model validated on 5d returns.

    Rules:
      LONG: bias_long_avwap_dist_pct > min, ret_20d > min, avwap_slope > 0, vwap_drift > 0, vol_persist >= min
      SHORT: symmetric negative checks with bias_short_avwap_dist_pct.
    Hard vetoes:
      - deal_pop_fade
      - range_pct > factor_range_hard_max_pct (when range_pct exists)
    """
    b_long = _num_or_nan(meta.get("bias_long_avwap_dist_pct"))
    b_short = _num_or_nan(meta.get("bias_short_avwap_dist_pct"))
    ret_20d = _num_or_nan(meta.get("ret_20d"))
    vol_persist = _num_or_nan(meta.get("vol_persist_60d"))

    slope_atr = _num_or_nan(feat.get("avwap_slope_atr"))
    slope_norm = _num_or_nan(feat.get("avwap_slope_norm"))
    slope_ref = slope_atr if np.isfinite(slope_atr) else slope_norm
    drift_atr = _num_or_nan(feat.get("vwap_drift_atr"))
    range_pct = _num_or_nan(feat.get("range_pct"))
    deal_pop_fade = bool(feat.get("deal_pop_fade", False))

    checks_long = {
        "bias_anchor": np.isfinite(b_long) and b_long > float(p.factor_bias_avwap_min),
        "ret20": np.isfinite(ret_20d) and ret_20d > float(p.factor_ret20_min),
        "slope": np.isfinite(slope_ref) and slope_ref > 0,
        "drift": np.isfinite(drift_atr) and drift_atr > 0,
        "volpersist": np.isfinite(vol_persist) and vol_persist >= float(p.factor_volpersist_min),
    }
    checks_short = {
        "bias_anchor": np.isfinite(b_short) and b_short < -float(p.factor_bias_avwap_min),
        "ret20": np.isfinite(ret_20d) and ret_20d < -float(p.factor_ret20_min),
        "slope": np.isfinite(slope_ref) and slope_ref < 0,
        "drift": np.isfinite(drift_atr) and drift_atr < 0,
        "volpersist": np.isfinite(vol_persist) and vol_persist >= float(p.factor_volpersist_min),
    }

    score_long = float(sum(1 for ok in checks_long.values() if ok)) / float(len(checks_long))
    score_short = float(sum(1 for ok in checks_short.values() if ok)) / float(len(checks_short))
    long_pass = bool(all(checks_long.values()))
    short_pass = bool(all(checks_short.values()))

    hard_veto: List[str] = []
    if deal_pop_fade:
        hard_veto.append("factor_deal_pop_fade")
    if np.isfinite(range_pct) and float(range_pct) > float(p.factor_range_hard_max_pct):
        hard_veto.append("factor_range_too_wide")
    if hard_veto:
        long_pass = False
        short_pass = False

    direction = "SKIP"
    if long_pass and not short_pass:
        direction = "LONG"
    elif short_pass and not long_pass:
        direction = "SHORT"
    elif long_pass and short_pass:
        direction = "BOTH"

    reasons: List[str] = []
    reasons.extend(hard_veto)
    if direction == "SKIP" and not hard_veto:
        reasons.append("factor_no_direction")
        for k, ok in checks_long.items():
            if not ok:
                reasons.append(f"factor_long_{k}")
        for k, ok in checks_short.items():
            if not ok:
                reasons.append(f"factor_short_{k}")
    if reasons:
        reasons = list(dict.fromkeys(reasons))

    return {
        "factor_direction": direction,
        "factor_long_pass": int(long_pass),
        "factor_short_pass": int(short_pass),
        "factor_score_long": float(score_long),
        "factor_score_short": float(score_short),
        "factor_why": ";".join(reasons) if reasons else "",
    }


FACTOR_P0_BULL_RISK_MULT = 1.25
FACTOR_P0_BREAKOUT_LONG_MIN_VOL_EXP = 1.5
FACTOR_V3_ATR_HARD_MAX_PCT = 0.085
FACTOR_V4_TIGHT_OVERSOLD_ATR_MAX_PCT = 0.085
FACTOR_V4_TIGHT_OVERSOLD_BIAS_MIN = -0.05
FACTOR_V4_TIGHT_OVERSOLD_BIAS_MAX = 0.10
FACTOR_V4_TIGHT_OVERSOLD_VOLPERSIST_MIN = 0.75
FACTOR_V4_TIGHT_OVERSOLD_RET20_MIN = -0.20
FACTOR_V4_TIGHT_OVERSOLD_RET20_MAX = 0.00
FACTOR_V4_TIGHT_OVERSOLD_DRIFT_MIN = -0.50
FACTOR_V4_TIGHT_OVERSOLD_DRIFT_MAX = 0.20


def _to_direction_from_passes(long_pass: bool, short_pass: bool) -> str:
    if long_pass and not short_pass:
        return "LONG"
    if short_pass and not long_pass:
        return "SHORT"
    if long_pass and short_pass:
        return "BOTH"
    return "SKIP"


def _get_meta_float(meta: Dict[str, Any], keys: List[str]) -> float:
    for k in keys:
        v = _num_or_nan(meta.get(k))
        if np.isfinite(v):
            return float(v)
    return float("nan")


def _factor_v4_tight_oversold_checks(
    *,
    entry_regime: str,
    latent_ok: Any,
    atr_pct: float,
    bias_long_avwap_dist_pct: float,
    vol_persist_60d: float,
    ret_20d: float,
    vwap_drift_atr: float,
) -> Dict[str, bool]:
    if latent_ok is None:
        latent_ok_flag = False
    else:
        try:
            latent_num = float(latent_ok)
            if not np.isfinite(latent_num):
                latent_ok_flag = False
            else:
                latent_ok_flag = bool(int(latent_num))
        except Exception:
            latent_ok_flag = bool(latent_ok)

    return {
        "entry_regime_latent": str(entry_regime or "").strip().upper() == "LATENT",
        "latent_ok": latent_ok_flag,
        "atr_max": np.isfinite(atr_pct) and float(atr_pct) <= float(FACTOR_V4_TIGHT_OVERSOLD_ATR_MAX_PCT),
        "bias_range": np.isfinite(bias_long_avwap_dist_pct) and float(FACTOR_V4_TIGHT_OVERSOLD_BIAS_MIN) <= float(bias_long_avwap_dist_pct) < float(FACTOR_V4_TIGHT_OVERSOLD_BIAS_MAX),
        "volpersist_min": np.isfinite(vol_persist_60d) and float(vol_persist_60d) >= float(FACTOR_V4_TIGHT_OVERSOLD_VOLPERSIST_MIN),
        "ret20_range": np.isfinite(ret_20d) and float(FACTOR_V4_TIGHT_OVERSOLD_RET20_MIN) <= float(ret_20d) <= float(FACTOR_V4_TIGHT_OVERSOLD_RET20_MAX),
        "drift_range": np.isfinite(vwap_drift_atr) and float(FACTOR_V4_TIGHT_OVERSOLD_DRIFT_MIN) <= float(vwap_drift_atr) <= float(FACTOR_V4_TIGHT_OVERSOLD_DRIFT_MAX),
    }


def _compute_factor_v2_like_direction(
    meta: Dict[str, Any],
    feat: Dict[str, Any],
    p: Params,
    *,
    output_prefix: str,
    reason_prefix: str,
    enable_range_hard_veto: bool,
    atr_hard_max_pct: float,
    apply_p0_guards: bool,
) -> Dict[str, Any]:
    """Shared bounded-range directional core for v2/v2_p0/v3 variants."""
    b_long = _num_or_nan(meta.get("bias_long_avwap_dist_pct"))
    b_short = _num_or_nan(meta.get("bias_short_avwap_dist_pct"))
    ret_20d = _num_or_nan(meta.get("ret_20d"))
    atr_pct = _num_or_nan(meta.get("atr_pct"))
    range_pct = _num_or_nan(feat.get("range_pct"))
    drift_atr = _num_or_nan(feat.get("vwap_drift_atr"))
    deal_pop_fade = bool(feat.get("deal_pop_fade", False))
    entry_regime = str(feat.get("entry_regime") or "").strip().upper()
    broke_up = bool(feat.get("broke_up", False))
    vol_expansion_ratio = _num_or_nan(feat.get("vol_expansion_ratio"))

    checks_long = {
        "bias_range": np.isfinite(b_long) and float(p.factor_v2_long_bias_min) <= b_long <= float(p.factor_v2_long_bias_max),
        "ret20_range": np.isfinite(ret_20d) and float(p.factor_v2_long_ret20_min) <= ret_20d <= float(p.factor_v2_long_ret20_max),
        "drift_range": np.isfinite(drift_atr) and float(p.factor_v2_long_drift_min) <= drift_atr <= float(p.factor_v2_long_drift_max),
    }
    checks_short = {
        "bias_range": np.isfinite(b_short) and float(p.factor_v2_short_bias_min) <= b_short <= float(p.factor_v2_short_bias_max),
        "ret20_range": np.isfinite(ret_20d) and float(p.factor_v2_short_ret20_min) <= ret_20d <= float(p.factor_v2_short_ret20_max),
        "drift_range": np.isfinite(drift_atr) and float(p.factor_v2_short_drift_min) <= drift_atr <= float(p.factor_v2_short_drift_max),
    }

    score_long = float(sum(1 for ok in checks_long.values() if ok)) / float(len(checks_long))
    score_short = float(sum(1 for ok in checks_short.values() if ok)) / float(len(checks_short))
    long_pass = bool(all(checks_long.values()))
    short_pass = bool(all(checks_short.values()))

    hard_veto: List[str] = []
    if deal_pop_fade:
        hard_veto.append(f"{reason_prefix}_deal_pop_fade")
    if enable_range_hard_veto and np.isfinite(range_pct) and float(range_pct) > float(p.factor_v2_range_hard_max_pct):
        hard_veto.append(f"{reason_prefix}_range_too_wide")
    if np.isfinite(atr_pct) and float(atr_pct) > float(atr_hard_max_pct):
        hard_veto.append(f"{reason_prefix}_atr_too_high")
    if hard_veto:
        long_pass = False
        short_pass = False

    p0_reasons: List[str] = []
    if apply_p0_guards and not hard_veto and entry_regime == "BREAKOUT":
        if short_pass:
            short_pass = False
            p0_reasons.append(f"{reason_prefix}_p0_breakout_short_disabled")

        risk_mult = _get_meta_float(meta, ["risk_mult", "step04_risk_mult", "step04__risk_mult"])
        regime_score = _get_meta_float(meta, ["regime_score", "step04_regime_score", "step04__regime_score"])
        is_bull_macro = bool(
            (np.isfinite(risk_mult) and float(risk_mult) >= float(FACTOR_P0_BULL_RISK_MULT))
            or (not np.isfinite(risk_mult) and np.isfinite(regime_score) and float(regime_score) > 0.0)
        )
        bull_long_override = (
            bool(broke_up)
            and np.isfinite(vol_expansion_ratio)
            and float(vol_expansion_ratio) > float(FACTOR_P0_BREAKOUT_LONG_MIN_VOL_EXP)
        )
        if long_pass and is_bull_macro and not bull_long_override:
            long_pass = False
            p0_reasons.append(f"{reason_prefix}_p0_breakout_long_bull_suppressed")

    direction = _to_direction_from_passes(long_pass, short_pass)

    reasons: List[str] = []
    reasons.extend(hard_veto)
    reasons.extend(p0_reasons)
    if direction == "SKIP" and not hard_veto and not p0_reasons:
        reasons.append(f"{reason_prefix}_no_direction")
        for k, ok in checks_long.items():
            if not ok:
                reasons.append(f"{reason_prefix}_long_{k}")
        for k, ok in checks_short.items():
            if not ok:
                reasons.append(f"{reason_prefix}_short_{k}")
    if reasons:
        reasons = list(dict.fromkeys(reasons))

    return {
        f"{output_prefix}_direction": direction,
        f"{output_prefix}_long_pass": int(long_pass),
        f"{output_prefix}_short_pass": int(short_pass),
        f"{output_prefix}_score_long": float(score_long),
        f"{output_prefix}_score_short": float(score_short),
        f"{output_prefix}_why": ";".join(reasons) if reasons else "",
    }


def compute_factor_v2_direction(meta: Dict[str, Any], feat: Dict[str, Any], p: Params) -> Dict[str, Any]:
    """Bounded-range directional model (factor_v2, current): no range hard veto."""
    return _compute_factor_v2_like_direction(
        meta,
        feat,
        p,
        output_prefix="factor_v2",
        reason_prefix="factor_v2",
        enable_range_hard_veto=False,
        atr_hard_max_pct=float(p.factor_v2_atr_hard_max_pct),
        apply_p0_guards=False,
    )


def compute_factor_v2_p0_direction(meta: Dict[str, Any], feat: Dict[str, Any], p: Params) -> Dict[str, Any]:
    """factor_v2 + P0 guards (disable BREAKOUT SHORT, suppress BREAKOUT LONG in BULL unless strong vol break)."""
    return _compute_factor_v2_like_direction(
        meta,
        feat,
        p,
        output_prefix="factor_v2_p0",
        reason_prefix="factor_v2_p0",
        enable_range_hard_veto=False,
        atr_hard_max_pct=float(p.factor_v2_atr_hard_max_pct),
        apply_p0_guards=True,
    )


def compute_factor_v3_direction(meta: Dict[str, Any], feat: Dict[str, Any], p: Params) -> Dict[str, Any]:
    """Validated v3 bundle: P0 guards + range hard veto + slightly relaxed ATR ceiling."""
    atr_max_v3 = max(float(p.factor_v2_atr_hard_max_pct), float(FACTOR_V3_ATR_HARD_MAX_PCT))
    return _compute_factor_v2_like_direction(
        meta,
        feat,
        p,
        output_prefix="factor_v3",
        reason_prefix="factor_v3",
        enable_range_hard_veto=True,
        atr_hard_max_pct=atr_max_v3,
        apply_p0_guards=True,
    )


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
    trend_feats = compute_trend_guardrail_features(d)

    range_pct = float((range_high - range_low) / last_close) if last_close != 0 else np.nan

    range_too_wide_hard = bool(
        np.isfinite(range_pct) and float(range_pct) > float(p.breakout_range_hard_max_pct)
    )
    range_too_wide_soft = bool(
        np.isfinite(range_pct)
        and float(range_pct) > float(p.breakout_range_max_pct)
        and not range_too_wide_hard
    )

    # Volume MA computed on PRE bars only (avoid leaking acceptance window)
    vol_ma = float(pre["volume"].iloc[-p.vol_ma:].mean())

    # For confirmation, we require volume expansion on the most recent bar.
    # Keep the ratio for model-side quality guards.
    vol_expansion_ratio = float(last_vol / vol_ma) if vol_ma > 0 else float("nan")
    vol_expansion = bool(vol_expansion_ratio >= float(p.vol_mult)) if np.isfinite(vol_expansion_ratio) else False

    # Anchored VWAP from the start of the consolidation window through the acceptance window
    anchor_start_idx = cons.index[0]
    anchored_slice = d.loc[anchor_start_idx:].copy()
    avwap = anchored_vwap(anchored_slice)
    vwap_dist_pct = float((last_close - avwap) / avwap) if np.isfinite(avwap) and avwap != 0 else np.nan
    bias_ctx = _bias_context(
        meta,
        vwap_dist_pct,
        atr_pct_v,
        turning_ret_abs_min=p.turning_ret_abs_min,
        turning_travel_min=p.turning_travel_min,
        turning_state_mode=p.turning_state_mode,
    )
    bias_eff = str(bias_ctx["bias_eff"]).upper()
    vwap_dist_atr = float(bias_ctx["vwap_dist_atr"]) if np.isfinite(bias_ctx.get("vwap_dist_atr", np.nan)) else np.nan

    vwap_pinned = False
    if np.isfinite(avwap) and last_close != 0:
        vwap_pinned = bool(abs(last_close - avwap) / last_close < p.vwap_pin_pct)
    vwap_unpinned = not vwap_pinned

    (
        avwap_slope_norm,
        avwap_slope_atr,
        vwap_drift_atr,
        avwap_slope_mom_norm,
    ) = compute_vwap_trend_features(anchored_slice, atr_pct_v)

    # Acceptance is evaluated on the acceptance window closes relative to the *fixed* triggers
    closes_k = accept_win["close"].values
    accept_long = acceptance_ok(closes_k, long_trigger, "LONG", k)
    accept_short = acceptance_ok(closes_k, short_trigger, "SHORT", k)
    if np.isfinite(vwap_dist_pct):
        if vwap_dist_pct < -VWAP_ACCEPT_TOL_PCT:
            accept_long = False
        if vwap_dist_pct > VWAP_ACCEPT_TOL_PCT:
            accept_short = False
    if not vwap_unpinned:
        accept_vwap_trend_long = False
        accept_vwap_trend_short = False
    else:
        accept_vwap_trend_long, accept_vwap_trend_short = resolve_vwap_trend_accept(
            vwap_drift_atr=vwap_drift_atr,
            avwap_slope_norm=avwap_slope_norm,
            avwap_slope_atr=avwap_slope_atr,
            trend_mode=p.vwap_trend_mode,
        )

    # Break status based on the last close vs triggers
    broke_up = bool(last_close > long_trigger)
    broke_dn = bool(last_close < short_trigger)
    broke_any = bool(broke_up or broke_dn)

    # Regime kill switch: event pop + distribution candle tends to invalidate breakout follow-through.
    # Use only for BREAKOUT entries (not watchlist).
    deal_pop_fade = deal_pop_fade_flag(d, vol_ma_window=int(p.vol_ma))

    # Range gating:
    # - Hard block above breakout_range_hard_max_pct.
    # - Soft zone (breakout_range_max_pct, breakout_range_hard_max_pct] is allowed only when
    #   volume expansion is present and VWAP is unpinned.
    range_soft_block = bool(range_too_wide_soft and ((not vol_expansion) or (not vwap_unpinned)))
    range_block = bool(range_too_wide_hard or range_soft_block)

    vol_build_relaxed = bool(last_vol >= vol_ma * float(p.early_long_min_vol_mult)) if vol_ma > 0 else False
    early_long_pass = bool(
        p.enable_early_long_pass
        and (not range_block)
        and (not deal_pop_fade)
        and (not broke_any)
        and vwap_unpinned
        and accept_vwap_trend_long
        and (bias_eff in {"BULL", "NEUTRAL"})
        and np.isfinite(vwap_dist_pct)
        and (float(vwap_dist_pct) >= 0.0)
        and (float(vwap_dist_pct) <= float(p.early_long_vwap_max))
        and (vol_expansion or vol_build_relaxed)
        and np.isfinite(range_pct)
        and (float(range_pct) <= float(p.breakout_range_max_pct))
        and np.isfinite(vwap_dist_atr)
        and (float(vwap_dist_atr) >= float(p.early_long_min_vwap_dist_atr))
    )

    candidate_long_base = bool(
        (not range_block)
        and (not deal_pop_fade)
        and accept_long
        and vol_expansion
        and vwap_unpinned
        and accept_vwap_trend_long
    )
    candidate_long = bool(candidate_long_base or early_long_pass)

    short_trend_shape_ok = bool(
        np.isfinite(avwap_slope_atr)
        and np.isfinite(vwap_drift_atr)
        and float(avwap_slope_atr) <= 0.0
        and float(vwap_drift_atr) <= 0.0
    )
    short_break_override = bool(
        broke_dn
        and vol_expansion
        and np.isfinite(range_pct)
        and float(range_pct) <= float(p.range_max_pct)
    )
    short_structure_ok = bool(short_trend_shape_ok or short_break_override)
    candidate_short_base = bool(
        (not range_block)
        and (not deal_pop_fade)
        and accept_short
        and vol_expansion
        and vwap_unpinned
        and accept_vwap_trend_short
        and short_structure_ok
    )

    # Final veto stage: apply bias conflict only after structural candidate logic is complete.
    # Confirmed breaks can bypass this veto on both sides.
    bias_blocks_long = bool(candidate_long and bias_eff == "BEAR" and not broke_up)
    bias_blocks_short = bool(candidate_short_base and bias_eff == "BULL" and not broke_dn)
    long_ok = bool(candidate_long and not bias_blocks_long)
    short_ok = bool(candidate_short_base and not bias_blocks_short)

    direction = "SKIP"
    if long_ok and not short_ok:
        direction = "LONG"
    elif short_ok and not long_ok:
        direction = "SHORT"
    elif long_ok and short_ok:
        direction = "BOTH"
    legacy_direction = direction

    factor_out = compute_factor_direction(
        meta,
        {
            "avwap_slope_atr": avwap_slope_atr,
            "avwap_slope_norm": avwap_slope_norm,
            "vwap_drift_atr": vwap_drift_atr,
            "range_pct": range_pct,
            "deal_pop_fade": deal_pop_fade,
        },
        p,
    )
    factor_v2_out = compute_factor_v2_direction(
        meta,
        {
            "vwap_drift_atr": vwap_drift_atr,
            "range_pct": range_pct,
            "deal_pop_fade": deal_pop_fade,
            "entry_regime": "BREAKOUT",
            "broke_up": broke_up,
            "broke_dn": broke_dn,
            "vol_expansion_ratio": vol_expansion_ratio,
        },
        p,
    )
    factor_v2_p0_out = compute_factor_v2_p0_direction(
        meta,
        {
            "vwap_drift_atr": vwap_drift_atr,
            "range_pct": range_pct,
            "deal_pop_fade": deal_pop_fade,
            "entry_regime": "BREAKOUT",
            "broke_up": broke_up,
            "broke_dn": broke_dn,
            "vol_expansion_ratio": vol_expansion_ratio,
        },
        p,
    )
    factor_v3_out = compute_factor_v3_direction(
        meta,
        {
            "vwap_drift_atr": vwap_drift_atr,
            "range_pct": range_pct,
            "deal_pop_fade": deal_pop_fade,
            "entry_regime": "BREAKOUT",
            "broke_up": broke_up,
            "broke_dn": broke_dn,
            "vol_expansion_ratio": vol_expansion_ratio,
        },
        p,
    )
    factor_direction = str(factor_out["factor_direction"])
    factor_v2_direction = str(factor_v2_out["factor_v2_direction"])
    factor_v2_p0_direction = str(factor_v2_p0_out["factor_v2_p0_direction"])
    factor_v3_direction = str(factor_v3_out["factor_v3_direction"])
    lane_label = str(meta.get("lane", "") or "").strip().upper()
    final_direction = resolve_direction_model(
        legacy_direction,
        factor_direction,
        factor_v2_direction,
        factor_v2_p0_direction,
        factor_v3_direction,
        p.direction_model,
        lane=lane_label,
        vwap_dist_pct=vwap_dist_pct,
        entry_regime="BREAKOUT",
        latent_ok=_num_or_nan(meta.get("latent_ok")),
        atr_pct=atr_pct_v,
        bias_long_avwap_dist_pct=_num_or_nan(meta.get("bias_long_avwap_dist_pct")),
        vol_persist_60d=_num_or_nan(meta.get("vol_persist_60d")),
        ret_20d=_num_or_nan(meta.get("ret_20d")),
        vwap_drift_atr=vwap_drift_atr,
    )
    direction = final_direction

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

    legacy_reasons: List[str] = []
    if legacy_direction == "SKIP":
        if range_block:
            legacy_reasons.append("breakout_range_too_wide")

        if not broke_any:
            legacy_reasons.append("no_break")

        if broke_up and not accept_long:
            legacy_reasons.append("no_acceptance")
        if broke_dn and not accept_short:
            legacy_reasons.append("no_acceptance")

        if not vol_expansion and not (p.enable_early_long_pass and not broke_any and vol_build_relaxed):
            legacy_reasons.append("no_vol_expansion")

        if not vwap_unpinned:
            legacy_reasons.append("vwap_pinned")

        if deal_pop_fade:
            legacy_reasons.append("deal_pop_fade")

        if broke_up and not accept_vwap_trend_long:
            legacy_reasons.append("vwap_trend_fail")
        if broke_dn and not accept_vwap_trend_short:
            legacy_reasons.append("vwap_trend_fail")
        if broke_dn and not short_structure_ok:
            legacy_reasons.append("short_trend_mismatch")

        if bias_blocks_long or bias_blocks_short:
            legacy_reasons.append("bias_conflict_eff")

    if p.enable_watchlist and direction == "SKIP" and watch_signal == 0 and not broke_any:
        if not (np.isfinite(range_pct) and float(range_pct) <= float(p.range_max_pct)):
            legacy_reasons.append("no_tight_range")
        near_high = bool(last_close >= range_high * (1.0 - float(p.edge_pct)))
        near_low = bool(last_close <= range_low * (1.0 + float(p.edge_pct)))
        if not (near_high or near_low):
            legacy_reasons.append("not_near_edge")
        vol_build = bool(last_vol >= vol_ma * float(p.vol_build_mult)) if vol_ma > 0 else False
        if not vol_build:
            legacy_reasons.append("no_vol_build")

    reasons: List[str] = []
    if direction == "SKIP":
        if p.direction_model in {"legacy", "hybrid", "hybrid_v2"} and legacy_direction == "SKIP":
            reasons.extend(legacy_reasons)
        if p.direction_model in {"factor_v1", "hybrid", "long_v1_short_v2"} and factor_direction == "SKIP":
            fwhy = str(factor_out.get("factor_why", "") or "")
            if fwhy:
                reasons.extend([r for r in fwhy.split(";") if r])
        if p.direction_model in {"factor_v2", "hybrid_v2", "long_v1_short_v2"} and factor_v2_direction == "SKIP":
            f2why = str(factor_v2_out.get("factor_v2_why", "") or "")
            if f2why:
                reasons.extend([r for r in f2why.split(";") if r])
        if p.direction_model == "factor_v2_p0" and factor_v2_p0_direction == "SKIP":
            f2p0why = str(factor_v2_p0_out.get("factor_v2_p0_why", "") or "")
            if f2p0why:
                reasons.extend([r for r in f2p0why.split(";") if r])
        if p.direction_model == "factor_v3" and factor_v3_direction == "SKIP":
            f3why = str(factor_v3_out.get("factor_v3_why", "") or "")
            if f3why:
                reasons.extend([r for r in f3why.split(";") if r])
        if p.direction_model == "factor_v3_long_v2mid_short":
            if factor_v3_direction == "SKIP":
                f3why = str(factor_v3_out.get("factor_v3_why", "") or "")
                if f3why:
                    reasons.extend([r for r in f3why.split(";") if r])
            if factor_v2_direction == "SKIP":
                f2why = str(factor_v2_out.get("factor_v2_why", "") or "")
                if f2why:
                    reasons.extend([r for r in f2why.split(";") if r])
        if p.direction_model == "factor_v4_tight":
            if factor_v3_direction == "SKIP":
                f3why = str(factor_v3_out.get("factor_v3_why", "") or "")
                if f3why:
                    reasons.extend([r for r in f3why.split(";") if r])
            if factor_v2_direction == "SKIP":
                f2why = str(factor_v2_out.get("factor_v2_why", "") or "")
                if f2why:
                    reasons.extend([r for r in f2why.split(";") if r])
        if p.direction_model in {"hybrid", "hybrid_v2"}:
            hybrid_factor_direction = factor_direction if p.direction_model == "hybrid" else factor_v2_direction
            if _direction_to_set(legacy_direction).isdisjoint(_direction_to_set(hybrid_factor_direction)):
                reasons.append("hybrid_direction_mismatch")
    if reasons:
        reasons = list(dict.fromkeys(reasons))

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
        "vwap_dist_atr": vwap_dist_atr,
        "vwap_unpinned": int(vwap_unpinned),
        "avwap_slope_norm": float(avwap_slope_norm),
        "avwap_slope_atr": float(avwap_slope_atr) if np.isfinite(avwap_slope_atr) else np.nan,
        "vwap_drift_atr": float(vwap_drift_atr),
        "avwap_slope_mom_norm": float(avwap_slope_mom_norm) if np.isfinite(avwap_slope_mom_norm) else np.nan,
        "turning_state": int(bias_ctx["turning_state"]),
        "bias_eff": str(bias_ctx["bias_eff"]),
        "bias_used": str(bias_ctx["bias_used"]),
        "bias_missing_inputs": int(bias_ctx["bias_missing_inputs"]),
        "accept_vwap_trend_long": int(accept_vwap_trend_long),
        "accept_vwap_trend_short": int(accept_vwap_trend_short),
        "accept_long": int(accept_long),
        "accept_short": int(accept_short),
        "broke_up": int(broke_up),
        "broke_dn": int(broke_dn),
        "early_long_pass": int(early_long_pass),
        "direction_model": str(p.direction_model),
        "legacy_direction": str(legacy_direction),
        "factor_direction": str(factor_direction),
        "factor_v2_direction": str(factor_v2_direction),
        "factor_v2_p0_direction": str(factor_v2_p0_direction),
        "factor_v3_direction": str(factor_v3_direction),
        "final_direction": str(final_direction),
        "factor_long_pass": int(factor_out["factor_long_pass"]),
        "factor_short_pass": int(factor_out["factor_short_pass"]),
        "factor_score_long": float(factor_out["factor_score_long"]),
        "factor_score_short": float(factor_out["factor_score_short"]),
        "factor_why": str(factor_out["factor_why"]),
        "factor_v2_long_pass": int(factor_v2_out["factor_v2_long_pass"]),
        "factor_v2_short_pass": int(factor_v2_out["factor_v2_short_pass"]),
        "factor_v2_score_long": float(factor_v2_out["factor_v2_score_long"]),
        "factor_v2_score_short": float(factor_v2_out["factor_v2_score_short"]),
        "factor_v2_why": str(factor_v2_out["factor_v2_why"]),
        "factor_v2_p0_long_pass": int(factor_v2_p0_out["factor_v2_p0_long_pass"]),
        "factor_v2_p0_short_pass": int(factor_v2_p0_out["factor_v2_p0_short_pass"]),
        "factor_v2_p0_score_long": float(factor_v2_p0_out["factor_v2_p0_score_long"]),
        "factor_v2_p0_score_short": float(factor_v2_p0_out["factor_v2_p0_score_short"]),
        "factor_v2_p0_why": str(factor_v2_p0_out["factor_v2_p0_why"]),
        "factor_v3_long_pass": int(factor_v3_out["factor_v3_long_pass"]),
        "factor_v3_short_pass": int(factor_v3_out["factor_v3_short_pass"]),
        "factor_v3_score_long": float(factor_v3_out["factor_v3_score_long"]),
        "factor_v3_score_short": float(factor_v3_out["factor_v3_score_short"]),
        "factor_v3_why": str(factor_v3_out["factor_v3_why"]),
        "entry_direction": direction,
        "entry_signal": int(direction in ["LONG", "SHORT"]),
        "watch_direction": watch_direction,
        "watch_signal": int(watch_signal),
        "why": ";".join(reasons) if reasons else "",
        **trend_feats,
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
    trend_feats = compute_trend_guardrail_features(d)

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
    atr_pct_v = float(meta.get("atr_pct")) if (meta.get("atr_pct") is not None and not pd.isna(meta.get("atr_pct"))) else float("nan")
    bias_ctx = _bias_context(
        meta,
        vwap_dist_pct,
        atr_pct_v,
        turning_ret_abs_min=p.turning_ret_abs_min,
        turning_travel_min=p.turning_travel_min,
        turning_state_mode=p.turning_state_mode,
    )
    bias = str(bias_ctx["bias_eff"]).upper()

    vwap_pinned = False
    if np.isfinite(avwap) and last_close != 0:
        vwap_pinned = bool(abs(last_close - avwap) / last_close < p.vwap_pin_pct)
    vwap_unpinned = not vwap_pinned

    # Metadata thresholds (if missing, treat as failing rather than passing silently)
    comp = meta.get("compression_score")
    vp = meta.get("vol_persist_60d")
    ab = meta.get("absorption_count")

    (
        avwap_slope_norm,
        avwap_slope_atr,
        vwap_drift_atr,
        avwap_slope_mom_norm,
    ) = compute_vwap_trend_features(
        cons,
        atr_pct_v,
    )

    accept_vwap_trend_long, accept_vwap_trend_short = resolve_vwap_trend_accept(
        vwap_drift_atr=vwap_drift_atr,
        avwap_slope_norm=avwap_slope_norm,
        avwap_slope_atr=avwap_slope_atr,
        trend_mode=p.vwap_trend_mode,
    )

    gating_reasons: List[str] = []
    diag_reasons: List[str] = []
    if not vwap_unpinned:
        gating_reasons.append("vwap_pinned")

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

    # Upstream has emitted 0 for missing compression in some runs; treat that as missing.
    if np.isfinite(comp_v) and float(comp_v) == 0.0:
        comp_v = float("nan")

    # Core requirements for LATENT regime
    has_vwap = np.isfinite(vwap_dist_pct)
    has_comp = np.isfinite(comp_v)
    has_vp = np.isfinite(vp_v)
    has_ab = np.isfinite(ab_v)

    if not has_vwap:
        gating_reasons.append("no_vwap")

    if not has_comp:
        diag_reasons.append("missing_compression")
    elif comp_v < float(p.latent_compression_min):
        diag_reasons.append("low_compression")

    if not has_vp:
        gating_reasons.append("missing_vol_persist")
    elif vp_v < float(p.latent_volpersist_min):
        gating_reasons.append("low_vol_persist")

    need_abs = bool(getattr(p, "latent_absorption_min", 0)) and int(p.latent_absorption_min) > 0
    if need_abs:
        if not has_ab:
            gating_reasons.append("missing_absorption")
        elif int(ab_v) < int(p.latent_absorption_min):
            gating_reasons.append("low_absorption")

    quality_ok = (len(gating_reasons) == 0)
    legacy_reasons: List[str] = gating_reasons + diag_reasons

    # Direction selection
    direction = "SKIP"
    minv = float(p.latent_vwap_min)
    if quality_ok and np.isfinite(vwap_dist_pct) and abs(vwap_dist_pct) >= minv:
        if vwap_dist_pct >= minv and (bias in ["", "BULL", "NEUTRAL"]):
            if not accept_vwap_trend_long:
                legacy_reasons.append("vwap_trend_fail")
            else:
                direction = "LONG"
        elif vwap_dist_pct <= -minv and (bias in ["", "BEAR", "NEUTRAL"]):
            if not accept_vwap_trend_short:
                legacy_reasons.append("vwap_trend_fail")
            else:
                direction = "SHORT"
        else:
            # Bias conflict
            legacy_reasons.append("bias_conflict_eff")
    elif quality_ok and np.isfinite(vwap_dist_pct) and abs(vwap_dist_pct) < minv:
        legacy_reasons.append("no_vwap_displacement")
    legacy_direction = direction

    factor_out = compute_factor_direction(
        meta,
        {
            "avwap_slope_atr": avwap_slope_atr,
            "avwap_slope_norm": avwap_slope_norm,
            "vwap_drift_atr": vwap_drift_atr,
            "range_pct": float("nan"),
            "deal_pop_fade": False,
        },
        p,
    )
    factor_v2_out = compute_factor_v2_direction(
        meta,
        {
            "vwap_drift_atr": vwap_drift_atr,
            "range_pct": float("nan"),
            "deal_pop_fade": False,
            "entry_regime": "LATENT",
            "broke_up": False,
            "broke_dn": False,
            "vol_expansion_ratio": float("nan"),
        },
        p,
    )
    factor_v2_p0_out = compute_factor_v2_p0_direction(
        meta,
        {
            "vwap_drift_atr": vwap_drift_atr,
            "range_pct": float("nan"),
            "deal_pop_fade": False,
            "entry_regime": "LATENT",
            "broke_up": False,
            "broke_dn": False,
            "vol_expansion_ratio": float("nan"),
        },
        p,
    )
    factor_v3_out = compute_factor_v3_direction(
        meta,
        {
            "vwap_drift_atr": vwap_drift_atr,
            "range_pct": float("nan"),
            "deal_pop_fade": False,
            "entry_regime": "LATENT",
            "broke_up": False,
            "broke_dn": False,
            "vol_expansion_ratio": float("nan"),
        },
        p,
    )
    factor_direction = str(factor_out["factor_direction"])
    factor_v2_direction = str(factor_v2_out["factor_v2_direction"])
    factor_v2_p0_direction = str(factor_v2_p0_out["factor_v2_p0_direction"])
    factor_v3_direction = str(factor_v3_out["factor_v3_direction"])
    lane_label = str(meta.get("lane", "") or "").strip().upper()
    final_direction = resolve_direction_model(
        legacy_direction,
        factor_direction,
        factor_v2_direction,
        factor_v2_p0_direction,
        factor_v3_direction,
        p.direction_model,
        lane=lane_label,
        vwap_dist_pct=vwap_dist_pct,
        entry_regime="LATENT",
        latent_ok=meta.get("latent_ok"),
        atr_pct=atr_pct_v,
        bias_long_avwap_dist_pct=_num_or_nan(meta.get("bias_long_avwap_dist_pct")),
        vol_persist_60d=vp_v,
        ret_20d=_num_or_nan(meta.get("ret_20d")),
        vwap_drift_atr=vwap_drift_atr,
    )
    direction = final_direction

    # LATENT watchlist: if enable_watchlist, surface high-quality latent setups even if not yet at signal threshold.
    watch_direction = "SKIP"
    watch_signal = 0
    if p.enable_watchlist and direction == "SKIP":
        # Require core latent quality gates (same as signal gates) but allow smaller vwap distance.
        # Compression is diagnostic-only (demoted from hard gate).
        quality_ok = (
            np.isfinite(vwap_dist_pct)
            and (np.isfinite(vp_v) and vp_v >= p.latent_volpersist_min)
            and (not (p.latent_absorption_min and p.latent_absorption_min > 0) or (np.isfinite(ab_v) and int(ab_v) >= int(p.latent_absorption_min)))
        )
        if quality_ok:
            if vwap_dist_pct > 0 and (bias in ["", "BULL", "NEUTRAL"]):
                if accept_vwap_trend_long:
                    watch_direction = "WATCH_LATENT_LONG"
                    watch_signal = 1
                else:
                    legacy_reasons.append("vwap_trend_fail")
            elif vwap_dist_pct < 0 and (bias in ["", "BEAR", "NEUTRAL"]):
                if accept_vwap_trend_short:
                    watch_direction = "WATCH_LATENT_SHORT"
                    watch_signal = 1
                else:
                    legacy_reasons.append("vwap_trend_fail")
            else:
                legacy_reasons.append("bias_conflict_eff")

    # Trigger prices (simple offset)
    bps = max(0, int(p.latent_trigger_bps))
    bump = bps / 10000.0
    eff_buffer = float(bump)
    buffer_source = "BPS"
    long_trigger = last_close * (1.0 + bump)
    short_trigger = last_close * (1.0 - bump)

    reasons: List[str] = []
    if direction == "SKIP":
        if p.direction_model in {"legacy", "hybrid", "hybrid_v2"} and legacy_direction == "SKIP":
            reasons.extend(legacy_reasons)
        if p.direction_model in {"factor_v1", "hybrid", "long_v1_short_v2"} and factor_direction == "SKIP":
            fwhy = str(factor_out.get("factor_why", "") or "")
            if fwhy:
                reasons.extend([r for r in fwhy.split(";") if r])
        if p.direction_model in {"factor_v2", "hybrid_v2", "long_v1_short_v2"} and factor_v2_direction == "SKIP":
            f2why = str(factor_v2_out.get("factor_v2_why", "") or "")
            if f2why:
                reasons.extend([r for r in f2why.split(";") if r])
        if p.direction_model == "factor_v2_p0" and factor_v2_p0_direction == "SKIP":
            f2p0why = str(factor_v2_p0_out.get("factor_v2_p0_why", "") or "")
            if f2p0why:
                reasons.extend([r for r in f2p0why.split(";") if r])
        if p.direction_model == "factor_v3" and factor_v3_direction == "SKIP":
            f3why = str(factor_v3_out.get("factor_v3_why", "") or "")
            if f3why:
                reasons.extend([r for r in f3why.split(";") if r])
        if p.direction_model == "factor_v3_long_v2mid_short":
            if factor_v3_direction == "SKIP":
                f3why = str(factor_v3_out.get("factor_v3_why", "") or "")
                if f3why:
                    reasons.extend([r for r in f3why.split(";") if r])
            if factor_v2_direction == "SKIP":
                f2why = str(factor_v2_out.get("factor_v2_why", "") or "")
                if f2why:
                    reasons.extend([r for r in f2why.split(";") if r])
        if p.direction_model == "factor_v4_tight":
            if factor_v3_direction == "SKIP":
                f3why = str(factor_v3_out.get("factor_v3_why", "") or "")
                if f3why:
                    reasons.extend([r for r in f3why.split(";") if r])
            if factor_v2_direction == "SKIP":
                f2why = str(factor_v2_out.get("factor_v2_why", "") or "")
                if f2why:
                    reasons.extend([r for r in f2why.split(";") if r])
        if p.direction_model in {"hybrid", "hybrid_v2"}:
            hybrid_factor_direction = factor_direction if p.direction_model == "hybrid" else factor_v2_direction
            if _direction_to_set(legacy_direction).isdisjoint(_direction_to_set(hybrid_factor_direction)):
                reasons.append("hybrid_direction_mismatch")

    if reasons:
        reasons = list(dict.fromkeys(reasons))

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
        "vwap_dist_atr": bias_ctx["vwap_dist_atr"],
        "vwap_unpinned": int(vwap_unpinned),
        "avwap_slope_norm": float(avwap_slope_norm),
        "avwap_slope_atr": float(avwap_slope_atr) if np.isfinite(avwap_slope_atr) else np.nan,
        "vwap_drift_atr": float(vwap_drift_atr),
        "avwap_slope_mom_norm": float(avwap_slope_mom_norm) if np.isfinite(avwap_slope_mom_norm) else np.nan,
        "turning_state": int(bias_ctx["turning_state"]),
        "bias_eff": str(bias_ctx["bias_eff"]),
        "bias_used": str(bias_ctx["bias_used"]),
        "bias_missing_inputs": int(bias_ctx["bias_missing_inputs"]),
        "accept_vwap_trend_long": int(accept_vwap_trend_long),
        "accept_vwap_trend_short": int(accept_vwap_trend_short),
        "accept_long": 1 if final_direction == "LONG" else 0,
        "accept_short": 1 if final_direction == "SHORT" else 0,
        "broke_up": 1 if final_direction == "LONG" else 0,
        "broke_dn": 1 if final_direction == "SHORT" else 0,
        "early_long_pass": 0,
        "direction_model": str(p.direction_model),
        "legacy_direction": str(legacy_direction),
        "factor_direction": str(factor_direction),
        "factor_v2_direction": str(factor_v2_direction),
        "factor_v2_p0_direction": str(factor_v2_p0_direction),
        "factor_v3_direction": str(factor_v3_direction),
        "final_direction": str(final_direction),
        "factor_long_pass": int(factor_out["factor_long_pass"]),
        "factor_short_pass": int(factor_out["factor_short_pass"]),
        "factor_score_long": float(factor_out["factor_score_long"]),
        "factor_score_short": float(factor_out["factor_score_short"]),
        "factor_why": str(factor_out["factor_why"]),
        "factor_v2_long_pass": int(factor_v2_out["factor_v2_long_pass"]),
        "factor_v2_short_pass": int(factor_v2_out["factor_v2_short_pass"]),
        "factor_v2_score_long": float(factor_v2_out["factor_v2_score_long"]),
        "factor_v2_score_short": float(factor_v2_out["factor_v2_score_short"]),
        "factor_v2_why": str(factor_v2_out["factor_v2_why"]),
        "factor_v2_p0_long_pass": int(factor_v2_p0_out["factor_v2_p0_long_pass"]),
        "factor_v2_p0_short_pass": int(factor_v2_p0_out["factor_v2_p0_short_pass"]),
        "factor_v2_p0_score_long": float(factor_v2_p0_out["factor_v2_p0_score_long"]),
        "factor_v2_p0_score_short": float(factor_v2_p0_out["factor_v2_p0_score_short"]),
        "factor_v2_p0_why": str(factor_v2_p0_out["factor_v2_p0_why"]),
        "factor_v3_long_pass": int(factor_v3_out["factor_v3_long_pass"]),
        "factor_v3_short_pass": int(factor_v3_out["factor_v3_short_pass"]),
        "factor_v3_score_long": float(factor_v3_out["factor_v3_score_long"]),
        "factor_v3_score_short": float(factor_v3_out["factor_v3_score_short"]),
        "factor_v3_why": str(factor_v3_out["factor_v3_why"]),
        "entry_direction": str(final_direction),
        "entry_signal": int(final_direction in ["LONG", "SHORT"]),
        "watch_direction": watch_direction,
        "watch_signal": int(watch_signal),
        "why": ";".join(reasons) if reasons else "",
        **trend_feats,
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


def _quality_band_label(score: int) -> str:
    s = int(score)
    for label, lo, hi in QUALITY_BANDS:
        if int(lo) <= s <= int(hi):
            return str(label)
    return "TRASH"


def _class_priority(label: str) -> int:
    return int(CLASS_PRIORITY.get(str(label or "UNCLASSIFIED").upper(), 0))


def _pick_expected_return(row: pd.Series, signal_class: str) -> tuple[float, str]:
    lo, hi = float(EXPECTED_RETURN_BOUNDS[0]), float(EXPECTED_RETURN_BOUNDS[1])
    for c in MODEL_EXPECTED_RETURN_FIELDS:
        if c in row.index:
            v = _num_or_nan(row.get(c))
            if np.isfinite(v) and (lo <= float(v) <= hi):
                return float(v), "model"
    prior = float(EXPECTED_RETURN_PRIORS.get(signal_class, EXPECTED_RETURN_PRIORS.get("UNCLASSIFIED", 0.0)))
    return prior, "prior"


def _compute_quality_score_row(row: pd.Series) -> int:
    score = 0
    ats_pct = _num_or_nan(row.get("step01_history__percentile"))
    vol_persist = _num_or_nan(row.get("vol_persist_60d"))
    ret_60d = _num_or_nan(row.get("ret_60d"))
    ret_20d = _num_or_nan(row.get("ret_20d"))
    latent_score = _num_or_nan(row.get("latent_score"))
    avwap_mom = _num_or_nan(row.get("avwap_slope_mom_norm"))
    atr_pct = _num_or_nan(row.get("atr_pct"))
    watch_score = _num_or_nan(row.get("watch_score"))
    regime = str(row.get("market_regime", "") or "").strip().upper()
    lane = str(row.get("lane", "") or "").strip().upper()

    if np.isfinite(ats_pct) and float(ats_pct) < float(QUALITY_THRESHOLDS["ats_pct_quiet_ok"]):
        score += 1
    if np.isfinite(vol_persist) and float(vol_persist) >= float(QUALITY_THRESHOLDS["vol_persist_good"]):
        score += 1
    if np.isfinite(ret_60d) and float(ret_60d) < float(QUALITY_THRESHOLDS["ret_60d_good"]):
        score += 1
    if np.isfinite(ret_20d) and float(ret_20d) < float(QUALITY_THRESHOLDS["ret_20d_good"]):
        score += 1
    if np.isfinite(latent_score) and float(latent_score) > float(QUALITY_THRESHOLDS["latent_good"]):
        score += 1
    if np.isfinite(avwap_mom) and float(avwap_mom) > float(QUALITY_THRESHOLDS["avwap_slope_mom_good"]):
        score += 1
    if np.isfinite(atr_pct) and float(atr_pct) > float(QUALITY_THRESHOLDS["atr_pct_good"]):
        score += 1
    if regime == "NEUTRAL":
        score += 1
    if lane == "B_LATENT":
        score += 1
    if np.isfinite(watch_score) and float(watch_score) > float(QUALITY_THRESHOLDS["watch_score_good"]):
        score += 1
    return int(score)


def _classify_row(row: pd.Series) -> Dict[str, Any]:
    direction_raw = str(
        row.get(
            "_entry_direction_raw_keep",
            row.get("entry_direction_raw", row.get("entry_direction", "SKIP")),
        )
        or "SKIP"
    ).strip().upper()
    direction = direction_raw
    entry_signal_raw = _num_or_nan(
        row.get(
            "_entry_signal_raw_keep",
            row.get("entry_signal_raw", row.get("entry_signal", 0)),
        )
    )
    entry_signal_raw_i = int(entry_signal_raw) if np.isfinite(entry_signal_raw) else 0
    lane = str(row.get("lane", "") or "").strip().upper()
    regime = str(row.get("market_regime", "") or "").strip().upper()

    vol_persist = _num_or_nan(row.get("vol_persist_60d"))
    ret_60d = _num_or_nan(row.get("ret_60d"))
    latent_score = _num_or_nan(row.get("latent_score"))
    quality_score = int(_num_or_nan(row.get("quality_score")) if np.isfinite(_num_or_nan(row.get("quality_score"))) else 0)
    atr_pct = _num_or_nan(row.get("atr_pct"))
    ats_pct = _num_or_nan(row.get("step01_history__percentile"))
    avwap_mom = _num_or_nan(row.get("avwap_slope_mom_norm"))
    broke_up = _num_or_nan(row.get("broke_up"))

    is_peak_bull = int(_num_or_nan(row.get("market_regime_score")) >= 90.0 and regime == "BULL")
    is_catalyst_watch = int(
        np.isfinite(ret_60d)
        and np.isfinite(atr_pct)
        and np.isfinite(ats_pct)
        and float(ret_60d) > float(CATALYST_WATCH["ret_60d_min"])
        and float(atr_pct) > float(CATALYST_WATCH["atr_pct_min"])
        and float(ats_pct) > float(CATALYST_WATCH["ats_pct_min"])
        and regime == str(CATALYST_WATCH["regime"]).upper()
    )

    signal_class = "UNCLASSIFIED"
    is_skip_converted = 0
    skip_tier = ""
    is_long_elite_sizeup = 0
    coverage_premium_tier = ""
    is_coverage_premium = 0
    conversion_reason = ""

    if direction == "SHORT":
        if regime == "BULL" and lane == "MID" and np.isfinite(latent_score) and np.isfinite(vol_persist) and float(latent_score) < 10.0 and float(vol_persist) < 0.60:
            signal_class = "SHORT_PREMIUM"
        else:
            signal_class = "SHORT_STD"
    elif direction == "SKIP":
        if (
            lane == "B_LATENT"
            and regime == "NEUTRAL"
            and np.isfinite(vol_persist)
            and float(vol_persist) >= float(QUALITY_THRESHOLDS["vol_persist_skip"])
            and int(quality_score) >= 8
        ):
            if np.isfinite(ret_60d) and float(ret_60d) < float(QUALITY_THRESHOLDS["ret_60d_negative"]) and np.isfinite(latent_score) and float(latent_score) > float(QUALITY_THRESHOLDS["latent_sizeup"]):
                signal_class = "SKIP_TIER_A"
                skip_tier = "A"
                is_skip_converted = 1
                conversion_reason = "skip_tier_a"
            elif np.isfinite(ret_60d) and float(ret_60d) < float(QUALITY_THRESHOLDS["ret_60d_negative"]):
                signal_class = "SKIP_TIER_B"
                skip_tier = "B"
                is_skip_converted = 1
                conversion_reason = "skip_tier_b"
            else:
                signal_class = "SKIP_TIER_C"
                skip_tier = "C"
                is_skip_converted = 1
                conversion_reason = "skip_tier_c"
        else:
            signal_class = "SKIP"
    elif direction == "LONG":
        if (
            lane == "B_LATENT"
            and regime == "NEUTRAL"
            and np.isfinite(vol_persist)
            and float(vol_persist) >= float(QUALITY_THRESHOLDS["vol_persist_good"])
        ):
            signal_class = "LONG_ELITE"
            if np.isfinite(latent_score) and float(latent_score) > float(QUALITY_THRESHOLDS["latent_sizeup"]):
                is_long_elite_sizeup = 1
        elif (
            regime == "NEUTRAL"
            and np.isfinite(avwap_mom)
            and float(avwap_mom) > float(QUALITY_THRESHOLDS["avwap_slope_mom_good"])
            and np.isfinite(broke_up)
            and float(broke_up) >= 1.0
        ):
            signal_class = "COVERAGE_PREMIUM_B"
            is_coverage_premium = 1
            coverage_premium_tier = "B"
        elif (
            lane == "B_LATENT"
            and np.isfinite(ats_pct)
            and float(ats_pct) < float(QUALITY_THRESHOLDS["ats_pct_quiet_ok"])
        ):
            signal_class = "COVERAGE_PREMIUM_A"
            is_coverage_premium = 1
            coverage_premium_tier = "A"
        else:
            signal_class = "COVERAGE"
    else:
        signal_class = "UNCLASSIFIED"

    if signal_class in {"SKIP_TIER_A", "SKIP_TIER_B", "SKIP_TIER_C"}:
        # Step5 owns conversion: converted SKIP tiers become executable LONG entries.
        entry_direction_effective = "LONG"
        entry_signal_effective = 1
    else:
        entry_direction_effective = direction_raw
        entry_signal_effective = entry_signal_raw_i

    expected_ret, expected_source = _pick_expected_return(row, "LONG_ELITE_SIZEUP" if (signal_class == "LONG_ELITE" and is_long_elite_sizeup == 1) else signal_class)
    last_close = _num_or_nan(row.get("last_close"))
    atr_for_stop = _num_or_nan(row.get("atr_pct"))
    stop_pct = float(np.clip(1.5 * float(atr_for_stop), 0.02, 0.08)) if np.isfinite(atr_for_stop) else 0.03
    side = "SHORT" if entry_direction_effective == "SHORT" else "LONG"
    if np.isfinite(last_close) and last_close > 0:
        if side == "SHORT":
            stop_px = float(last_close * (1.0 + stop_pct))
            target_px = float(last_close * (1.0 + expected_ret))
        else:
            stop_px = float(last_close * (1.0 - stop_pct))
            target_px = float(last_close * (1.0 + expected_ret))
    else:
        stop_px = np.nan
        target_px = np.nan

    book = str(BOOK_BY_CLASS.get(signal_class, "WATCH"))

    size_key = "LONG_ELITE_SIZEUP" if (signal_class == "LONG_ELITE" and is_long_elite_sizeup == 1) else signal_class
    size_mult = float(SIZE_MULT_BY_CLASS.get(size_key, 0.0))
    target_hold = int(TARGET_HOLD_BDAYS.get(signal_class, 0))
    rr_expected = (abs(float(expected_ret)) / float(stop_pct)) if (np.isfinite(expected_ret) and np.isfinite(stop_pct) and float(stop_pct) > 0) else np.nan
    short_allowed = int(not (entry_direction_effective == "SHORT" and signal_class != "SHORT_PREMIUM"))

    return {
        "signal_class": signal_class,
        "is_skip_converted": int(is_skip_converted),
        "skip_tier": skip_tier,
        "conversion_reason": str(conversion_reason),
        "entry_direction_effective": str(entry_direction_effective),
        "entry_signal_effective": int(entry_signal_effective),
        "entry_direction_raw": str(direction_raw),
        "entry_signal_raw": int(entry_signal_raw_i),
        "is_catalyst_watch": int(is_catalyst_watch),
        "is_peak_bull": int(is_peak_bull),
        "is_long_elite_sizeup": int(is_long_elite_sizeup),
        "is_coverage_premium": int(is_coverage_premium),
        "coverage_premium_tier": str(coverage_premium_tier),
        "target_hold_bdays": int(target_hold),
        "expected_return_used": float(expected_ret),
        "expected_return_source": expected_source,
        "recommended_stop_pct": float(stop_pct),
        "recommended_stop_px": float(stop_px) if np.isfinite(stop_px) else np.nan,
        "recommended_target_px": float(target_px) if np.isfinite(target_px) else np.nan,
        "rr_expected": float(rr_expected) if np.isfinite(rr_expected) else np.nan,
        "book": book,
        "size_mult": float(size_mult),
        "class_priority": _class_priority(signal_class),
        "short_allowed": int(short_allowed),
    }


def enrich_quality_and_classes(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    if out is None or len(out) == 0:
        return out

    # Preserve model raw direction/signal across repeated enrichment passes.
    if "entry_direction_raw" in out.columns:
        out["_entry_direction_raw_keep"] = out["entry_direction_raw"]
    else:
        out["_entry_direction_raw_keep"] = out.get("entry_direction", "SKIP")
    if "entry_signal_raw" in out.columns:
        out["_entry_signal_raw_keep"] = pd.to_numeric(out["entry_signal_raw"], errors="coerce").fillna(0).astype(int)
    else:
        out["_entry_signal_raw_keep"] = pd.to_numeric(out.get("entry_signal", 0), errors="coerce").fillna(0).astype(int)

    # Prevent duplicate columns when enrichment is run more than once on the same frame.
    class_cols = [
        "signal_class",
        "is_skip_converted",
        "skip_tier",
        "conversion_reason",
        "entry_direction_effective",
        "entry_signal_effective",
        "entry_direction_raw",
        "entry_signal_raw",
        "is_catalyst_watch",
        "is_peak_bull",
        "is_long_elite_sizeup",
        "is_coverage_premium",
        "coverage_premium_tier",
        "target_hold_bdays",
        "expected_return_used",
        "expected_return_source",
        "recommended_stop_pct",
        "recommended_stop_px",
        "recommended_target_px",
        "rr_expected",
        "book",
        "size_mult",
        "class_priority",
        "short_allowed",
    ]
    out = out.drop(columns=[c for c in class_cols if c in out.columns], errors="ignore")

    for c in [
        "step01_history__percentile",
        "step01_history__z_score",
        "step01_history__ats_quiet_ok",
        "step01_history__ats_quiet_strict",
        "ret_20d",
        "ret_60d",
        "latent_score",
        "latent_tier",
        "vol_persist_60d",
        "atr_pct",
        "avwap_slope_mom_norm",
        "broke_up",
        "watch_score",
        "market_regime",
        "market_regime_score",
    ]:
        if c not in out.columns:
            out[c] = np.nan

    out["quality_score"] = out.apply(_compute_quality_score_row, axis=1).astype(int)
    out["quality_band"] = out["quality_score"].apply(_quality_band_label)

    cls_rows = out.apply(_classify_row, axis=1, result_type="expand")
    out = pd.concat([out, cls_rows], axis=1)
    # Apply class-driven execution intent while preserving model raw fields for audit.
    if "entry_direction_raw" not in out.columns:
        out["entry_direction_raw"] = out.get("entry_direction", "").astype(str)
    if "entry_signal_raw" not in out.columns:
        out["entry_signal_raw"] = pd.to_numeric(out.get("entry_signal", 0), errors="coerce").fillna(0).astype(int)

    if "entry_direction_effective" in out.columns:
        out["entry_direction"] = out["entry_direction_effective"].astype(str).str.upper().str.strip()
    if "entry_signal_effective" in out.columns:
        out["entry_signal"] = pd.to_numeric(out["entry_signal_effective"], errors="coerce").fillna(out.get("entry_signal", 0)).fillna(0).astype(int)

    if "final_direction" in out.columns:
        if "final_direction_raw" not in out.columns:
            out["final_direction_raw"] = out["final_direction"].astype(str)
        conv_m = pd.to_numeric(out.get("is_skip_converted", 0), errors="coerce").fillna(0).astype(int).eq(1)
        out.loc[conv_m, "final_direction"] = "LONG"
        if "watch_direction" in out.columns:
            out.loc[conv_m, "watch_direction"] = "SKIP"
        if "watch_signal" in out.columns:
            out.loc[conv_m, "watch_signal"] = 0
        if "why" in out.columns:
            why0 = out["why"].astype(str).fillna("")
            add_mask = conv_m & (~why0.str.contains("step5_converted_skip", case=False, regex=False))
            out.loc[add_mask, "why"] = np.where(
                why0.loc[add_mask].str.len() > 0,
                why0.loc[add_mask] + ";step5_converted_skip",
                "step5_converted_skip",
            )

    out = out.drop(columns=["_entry_direction_raw_keep", "_entry_signal_raw_keep"], errors="ignore")
    out["class_priority"] = pd.to_numeric(out["class_priority"], errors="coerce").fillna(0).astype(int)
    return out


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
        "quality_score",
        "class_priority",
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

    # Latent quality: reward vol persistence above threshold.
    # Compression is retained as a diagnostic metric but demoted from scoring influence.
    vp = pd.to_numeric(out["vol_persist_60d"], errors="coerce").astype(float)
    latent_bonus = pd.Series(0.0, index=out.index)
    lt_mask = entry_regime.eq("LATENT")
    if lt_mask.any():
        vp_gain = ((vp - float(p.latent_volpersist_min)) / 0.25).clip(lower=0.0, upper=1.0) * 10.0
        latent_bonus.loc[lt_mask] = vp_gain.fillna(0.0).clip(0.0, 10.0)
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
        by=["action_tier", "class_priority", "quality_score", "watch_score", "_lane_pri", "vol_expansion", "vol_persist_60d", "_vwap_abs"],
        ascending=[False, False, False, False, False, False, False, False],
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
    d2 = df.copy()
    if "watch_score" not in d2.columns or "action_tier" not in d2.columns:
        d2 = compute_watch_scores(d2, p)
    if "quality_score" not in d2.columns or "signal_class" not in d2.columns:
        d2 = enrich_quality_and_classes(d2)
    # Ensure class-driven entry overrides (e.g., converted SKIPs) are reflected in tier/rank.
    d2 = compute_watch_scores(d2, p)
    d2 = enrich_quality_and_classes(d2)
    # Best-first ordering within any subset
    tier_col = "action_tier" if "action_tier" in d2.columns else "rank_bucket"
    for c in ["class_priority", "quality_score", "watch_rank"]:
        if c not in d2.columns:
            d2[c] = 0
    d2 = d2.sort_values([tier_col, "class_priority", "quality_score", "watch_score", "watch_rank"], ascending=[False, False, False, False, True], kind="mergesort")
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

    # Refuse to write rows with missing signal_date
    d = d[d["signal_date"] != ""].copy()
    if d.empty:
        return log_path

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

        atomic_write_parquet(combo, log_path, index=False)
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
    atomic_write_csv(combo, csv_path, index=False)
    return csv_path


def main() -> int:
    p = parse_args()
    p.out_dir.mkdir(parents=True, exist_ok=True)

    run_id = _new_run_id()
    run_ts = _now_utc_iso()

    uni = load_universe(p)
    s1_meta = load_step1_metadata(p.step1_csv)
    if s1_meta is not None and not s1_meta.empty:
        uni["ticker"] = _norm_ticker_series(uni["ticker"])
        uni = uni.merge(s1_meta, on="ticker", how="left", suffixes=("", "_s1"))
        for c in ["step01_history__percentile", "step01_history__z_score", "step01_history__ats_quiet_ok", "step01_history__ats_quiet_strict"]:
            c_s1 = f"{c}_s1"
            if c_s1 in uni.columns:
                uni[c] = pd.to_numeric(uni[c], errors="coerce").where(pd.to_numeric(uni[c], errors="coerce").notna(), pd.to_numeric(uni[c_s1], errors="coerce"))
                uni = uni.drop(columns=[c_s1], errors="ignore")
    step4_ctx = load_step4_context(p.step4_csv)

    tickers = uni["ticker"].tolist()
    symbols = uni["fetch_symbol"].tolist()

    print(f"Universe: {len(tickers)} tickers")
    if p.asof_date:
        print(f"As-of date: {p.asof_date}")
    if p.scan_days and p.scan_days > 1:
        print(f"Scan-days: {p.scan_days} (emit per-day signals)")

    if get_ohlcv_daily is None and not p.ohlcv_snapshot_parquet:
        raise SystemExit("Shared OHLCV accessor unavailable: utilities.data_access.ohlcv_daily.get_ohlcv_daily")

    end_date = pd.to_datetime(p.asof_date).date() if p.asof_date else pd.Timestamp.now(tz="UTC").date()
    start_date = end_date - timedelta(days=max(int(p.lookback_days), 200) + 60)
    source_order_override = ["cache", "db", "vendor"]
    if p.verbose:
        print(
            "OHLCV preload: "
            f"{len(set([str(t).upper().strip() for t in tickers if str(t).strip()]))} tickers, "
            f"window={start_date}..{end_date}, "
            f"source_order={','.join(source_order_override)}"
        )
    uniq_tickers = sorted(set([str(t).upper().strip() for t in tickers if str(t).strip()]))
    if p.ohlcv_snapshot_parquet:
        if read_ohlcv_snapshot is None:
            raise SystemExit("OHLCV snapshot helper unavailable: utilities.data_access.ohlcv_snapshot.read_ohlcv_snapshot")
        ohlcv_all = read_ohlcv_snapshot(p.ohlcv_snapshot_parquet, tickers=uniq_tickers)
        missing = sorted(set(uniq_tickers) - set(ohlcv_all["ticker"].astype(str).str.upper().tolist()))
        if missing:
            if p.verbose:
                print(f"WARN: shared OHLCV snapshot missing {len(missing)} tickers; example={missing[:10]}")
    else:
        ohlcv_all = get_ohlcv_daily(
            uniq_tickers,
            start_date=start_date,
            end_date=end_date,
            provider_preference=p.source,
            source_order_override=source_order_override,
        )
    ohlcv_map: Dict[str, pd.DataFrame] = {}
    if ohlcv_all is not None and not ohlcv_all.empty:
        for t, grp in ohlcv_all.groupby("ticker", sort=False):
            d = grp[["date", "open", "high", "low", "close", "volume"]].copy()
            d["date"] = pd.to_datetime(d["date"], errors="coerce").dt.normalize()
            d = d.dropna(subset=["date"]).sort_values("date").reset_index(drop=True)
            ohlcv_map[str(t).upper()] = d
    if p.verbose:
        loaded = len(ohlcv_map)
        total = len(uniq_tickers)
        print(f"OHLCV preload complete: loaded={loaded}, missing={max(0, total - loaded)}")

    rows: List[Dict[str, Any]] = []
    signal_rows: List[Dict[str, Any]] = []
    failures = 0
    failure_msgs: List[str] = []
    if "ticker" in uni.columns:
        uni_meta_df = uni.drop_duplicates(subset=["ticker"], keep="last")
        uni_meta = uni_meta_df.set_index("ticker", drop=False).to_dict("index")
    else:
        uni_meta = {}

    def _process_ticker(t: str, sym: str) -> tuple[Dict[str, Any], List[Dict[str, Any]], str | None]:
        local_signal_rows: List[Dict[str, Any]] = []
        try:
            df = ohlcv_map.get(str(t).upper())
            if df is None or df.empty:
                raise ValueError("No OHLCV rows loaded")
            df = df.copy()
            df = apply_asof(df, p.asof_date)
            df = df[df["date"] >= pd.Timestamp(start_date)].copy()
            if df is None or len(df) == 0:
                raise ValueError("No bars after applying --asof-date")
            trend_meta = compute_trend_guardrail_features(df)

            # Carry Step 3 metadata forward (if present)
            urow = uni_meta.get(t, {})
            meta = {
                "industry": urow.get("industry", ""),
                "sector": urow.get("sector", ""),
                "gics_sector": urow.get("gics_sector", ""),
                "lane": urow.get("lane", np.nan),
                "latent_ok": urow.get("latent_ok", np.nan),
                "compression_score": urow.get("compression_score", np.nan),
                "vol_persist_60d": urow.get("vol_persist_60d", np.nan),
                "absorption_count": urow.get("absorption_count", np.nan),
                "behavior_bias": urow.get("behavior_bias", np.nan),
                "bias_long": urow.get("bias_long", np.nan),
                "bias_short": urow.get("bias_short", np.nan),
                "bias_long_avwap_dist_pct": urow.get("bias_long_avwap_dist_pct", np.nan),
                "bias_short_avwap_dist_pct": urow.get("bias_short_avwap_dist_pct", np.nan),
                "bias_short_anchor_date": urow.get("bias_short_anchor_date", np.nan),
                "bias_short_anchor_type": urow.get("bias_short_anchor_type", np.nan),
                "anomaly_week_end_date": urow.get("anomaly_week_end_date", np.nan),
                "atr_pct": urow.get("atr_pct", np.nan),
                "ret_20d": urow.get("ret_20d", np.nan),
                "ret_60d": urow.get("ret_60d", np.nan),
                "travel_60d": urow.get("travel_60d", np.nan),
                "bias_missing_inputs": urow.get("bias_missing_inputs", np.nan),
                "latent_score": urow.get("latent_score", np.nan),
                "latent_tier": urow.get("latent_tier", np.nan),
                "ret60_good": urow.get("ret60_good", np.nan),
                "ret60_strong": urow.get("ret60_strong", np.nan),
                "volpersist_good": urow.get("volpersist_good", np.nan),
                "volpersist_strong": urow.get("volpersist_strong", np.nan),
                "step01_history__percentile": urow.get("step01_history__percentile", np.nan),
                "step01_history__z_score": urow.get("step01_history__z_score", np.nan),
                "step01_history__ats_quiet_ok": urow.get("step01_history__ats_quiet_ok", np.nan),
                "step01_history__ats_quiet_strict": urow.get("step01_history__ats_quiet_strict", np.nan),
                "risk_mult": urow.get("risk_mult", urow.get("step04_risk_mult", step4_ctx.get("market_risk_mult", np.nan))),
                "regime_score": urow.get("regime_score", urow.get("step04_regime_score", step4_ctx.get("market_regime_score", np.nan))),
                "market_regime": urow.get("market_regime", step4_ctx.get("market_regime", "")),
                "market_regime_score": urow.get("market_regime_score", step4_ctx.get("market_regime_score", np.nan)),
                "market_risk_mult": urow.get("market_risk_mult", step4_ctx.get("market_risk_mult", np.nan)),
                "is_peak_bull": urow.get("is_peak_bull", step4_ctx.get("is_peak_bull", 0)),
            }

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
            base.update(trend_meta)
            base.update(
                {
                    k: meta[k]
                    for k in [
                        "industry",
                        "sector",
                        "gics_sector",
                        "lane",
                        "latent_ok",
                        "compression_score",
                        "vol_persist_60d",
                        "absorption_count",
                        "behavior_bias",
                        "bias_long",
                        "bias_short",
                        "bias_long_avwap_dist_pct",
                        "bias_short_avwap_dist_pct",
                        "bias_short_anchor_date",
                        "bias_short_anchor_type",
                        "atr_pct",
                        "anomaly_week_end_date",
                        "ret_20d",
                        "ret_60d",
                        "travel_60d",
                        "bias_missing_inputs",
                        "latent_score",
                        "latent_tier",
                        "ret60_good",
                        "ret60_strong",
                        "volpersist_good",
                        "volpersist_strong",
                        "step01_history__percentile",
                        "step01_history__z_score",
                        "step01_history__ats_quiet_ok",
                        "step01_history__ats_quiet_strict",
                        "risk_mult",
                        "regime_score",
                        "market_regime",
                        "market_regime_score",
                        "market_risk_mult",
                        "is_peak_bull",
                        "anomaly_age_bdays",
                    ]
                }
            )
            stale_limit_bdays = int(p.max_anomaly_age_bdays) if (p.max_anomaly_age_bdays and int(p.max_anomaly_age_bdays) > 0) else 0
            age_v = _num_or_nan(meta.get("anomaly_age_bdays"))
            is_anomaly_stale = int(stale_limit_bdays > 0 and np.isfinite(age_v) and float(age_v) > float(stale_limit_bdays))
            base["anomaly_stale_limit_bdays"] = stale_limit_bdays
            base["is_anomaly_stale"] = is_anomaly_stale

            # Snapshot features at the (as-of) last bar (regime routed)
            feat = compute_entry_features(df, p, meta)
            if not feat.get("ok"):
                base.update(
                    {
                        "entry_signal": 0,
                        "entry_direction": "SKIP",
                        "why": feat.get("reason", "unknown"),
                        "direction_model": str(p.direction_model),
                        "legacy_direction": "SKIP",
                        "factor_direction": "SKIP",
                        "factor_v2_direction": "SKIP",
                        "factor_v2_p0_direction": "SKIP",
                        "factor_v3_direction": "SKIP",
                        "final_direction": "SKIP",
                        "factor_long_pass": 0,
                        "factor_short_pass": 0,
                        "factor_score_long": 0.0,
                        "factor_score_short": 0.0,
                        "factor_why": "",
                        "factor_v2_long_pass": 0,
                        "factor_v2_short_pass": 0,
                        "factor_v2_score_long": 0.0,
                        "factor_v2_score_short": 0.0,
                        "factor_v2_why": "",
                        "factor_v2_p0_long_pass": 0,
                        "factor_v2_p0_short_pass": 0,
                        "factor_v2_p0_score_long": 0.0,
                        "factor_v2_p0_score_short": 0.0,
                        "factor_v2_p0_why": "",
                        "factor_v3_long_pass": 0,
                        "factor_v3_short_pass": 0,
                        "factor_v3_score_long": 0.0,
                        "factor_v3_score_short": 0.0,
                        "factor_v3_why": "",
                    }
                )
                # If regime is missing on failures, set to blank for consistency
                if "entry_regime" not in base:
                    base["entry_regime"] = ""
            else:
                base.update(feat)
                if int(base.get("is_anomaly_stale", 0)) == 1:
                    w = str(base.get("why") or "")
                    tag = f"stale_anomaly_flag({int(age_v)})"
                    base["why"] = (w + (";" if w else "") + tag)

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
                prev_signal_date: pd.Timestamp | None = None
                # Use the last n bars as scan endpoints
                scan_endpoints = df.iloc[-n:].copy() if len(df) >= n else df.copy()
                for end_date in scan_endpoints["date"].tolist():
                    dfi = df[df["date"] <= end_date].copy()
                    if p.min_days_between_signals and p.min_days_between_signals > 0 and prev_signal_date is not None:
                        try:
                            cur = pd.to_datetime(end_date).normalize()
                            if abs((cur - prev_signal_date).days) < int(p.min_days_between_signals):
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
                        r.update(
                            {
                                k: meta[k]
                                for k in [
                                    "industry",
                                    "sector",
                                    "gics_sector",
                                    "lane",
                                    "latent_ok",
                                    "compression_score",
                                    "vol_persist_60d",
                                    "absorption_count",
                                    "behavior_bias",
                                    "bias_long",
                                    "bias_short",
                                    "bias_long_avwap_dist_pct",
                                    "bias_short_avwap_dist_pct",
                                    "bias_short_anchor_date",
                                    "bias_short_anchor_type",
                                    "atr_pct",
                                    "anomaly_week_end_date",
                                    "ret_20d",
                                    "ret_60d",
                                    "travel_60d",
                                    "bias_missing_inputs",
                                    "latent_score",
                                    "latent_tier",
                                    "ret60_good",
                                    "ret60_strong",
                                    "volpersist_good",
                                    "volpersist_strong",
                                    "step01_history__percentile",
                                    "step01_history__z_score",
                                    "step01_history__ats_quiet_ok",
                                    "step01_history__ats_quiet_strict",
                                    "risk_mult",
                                    "regime_score",
                                    "market_regime",
                                    "market_regime_score",
                                    "market_risk_mult",
                                    "is_peak_bull",
                                    "anomaly_age_bdays",
                                ]
                            }
                        )
                        stale_limit_bdays = int(p.max_anomaly_age_bdays) if (p.max_anomaly_age_bdays and int(p.max_anomaly_age_bdays) > 0) else 0
                        age_v = _num_or_nan(meta.get("anomaly_age_bdays"))
                        r["anomaly_stale_limit_bdays"] = stale_limit_bdays
                        r["is_anomaly_stale"] = int(stale_limit_bdays > 0 and np.isfinite(age_v) and float(age_v) > float(stale_limit_bdays))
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
                            prev_signal_date = pd.to_datetime(end_date).normalize()
                        except Exception:
                            pass

            return base, local_signal_rows, None
        except Exception as e:
            fail_row = {
                "ticker": t,
                "yahoo_symbol": sym,
                "entry_signal": 0,
                "entry_direction": "SKIP",
                "direction_model": str(p.direction_model),
                "legacy_direction": "SKIP",
                "factor_direction": "SKIP",
                "factor_v2_direction": "SKIP",
                "factor_v2_p0_direction": "SKIP",
                "factor_v3_direction": "SKIP",
                "final_direction": "SKIP",
                "factor_long_pass": 0,
                "factor_short_pass": 0,
                "factor_score_long": 0.0,
                "factor_score_short": 0.0,
                "factor_why": "",
                "factor_v2_long_pass": 0,
                "factor_v2_short_pass": 0,
                "factor_v2_score_long": 0.0,
                "factor_v2_score_short": 0.0,
                "factor_v2_why": "",
                "factor_v2_p0_long_pass": 0,
                "factor_v2_p0_short_pass": 0,
                "factor_v2_p0_score_long": 0.0,
                "factor_v2_p0_score_short": 0.0,
                "factor_v2_p0_why": "",
                "factor_v3_long_pass": 0,
                "factor_v3_short_pass": 0,
                "factor_v3_score_long": 0.0,
                "factor_v3_score_short": 0.0,
                "factor_v3_why": "",
                "why": "download_fail",
            }
            return fail_row, [], f"FAIL {t} ({p.source}) -> {sym}: {type(e).__name__}: {e}"
        finally:
            _sleep(p.pause_sec)

    workers = max(1, int(p.workers))
    if workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = [ex.submit(_process_ticker, t, sym) for t, sym in zip(tickers, symbols)]
            for fut in as_completed(futures):
                base, sigs, err = fut.result()
                rows.append(base)
                if sigs:
                    signal_rows.extend(sigs)
                if err:
                    failures += 1
                    failure_msgs.append(err)
    else:
        for t, sym in zip(tickers, symbols):
            base, sigs, err = _process_ticker(t, sym)
            rows.append(base)
            if sigs:
                signal_rows.extend(sigs)
            if err:
                failures += 1
                failure_msgs.append(err)

    if p.verbose and failure_msgs:
        for msg in failure_msgs[:20]:
            print(msg)

    out = pd.DataFrame(rows)
    if out.empty:
        out = pd.DataFrame(columns=["ticker", "yahoo_symbol", "entry_signal", "entry_direction", "why"])

    # Ensure market regime context columns are present even when failures are returned.
    for c, v in [
        ("industry", ""),
        ("sector", ""),
        ("gics_sector", ""),
        ("market_regime", step4_ctx.get("market_regime", "")),
        ("market_regime_score", step4_ctx.get("market_regime_score", np.nan)),
        ("market_risk_mult", step4_ctx.get("market_risk_mult", np.nan)),
        ("is_peak_bull", step4_ctx.get("is_peak_bull", 0)),
        ("step01_history__percentile", np.nan),
        ("step01_history__z_score", np.nan),
        ("step01_history__ats_quiet_ok", np.nan),
        ("step01_history__ats_quiet_strict", np.nan),
        ("ret_60d", np.nan),
        ("latent_score", np.nan),
        ("latent_tier", np.nan),
        ("ret60_good", np.nan),
        ("ret60_strong", np.nan),
        ("volpersist_good", np.nan),
        ("volpersist_strong", np.nan),
        ("sma20_dist", np.nan),
        ("sma50_dist", np.nan),
        ("sma200_dist", np.nan),
        ("sma50_vs_200", np.nan),
        ("dd_52w", np.nan),
        ("sma200_slope_20d", np.nan),
        ("is_clear_downtrend", 0),
        ("is_strong_downtrend", 0),
        ("is_clear_uptrend", 0),
        ("is_strong_uptrend", 0),
    ]:
        if c not in out.columns:
            out[c] = v
    if "market_regime" in out.columns:
        out["market_regime"] = out["market_regime"].fillna(step4_ctx.get("market_regime", "")).astype(str).str.upper()
    if "market_regime_score" in out.columns:
        out["market_regime_score"] = pd.to_numeric(out["market_regime_score"], errors="coerce").fillna(_num_or_nan(step4_ctx.get("market_regime_score")))
    if "market_risk_mult" in out.columns:
        out["market_risk_mult"] = pd.to_numeric(out["market_risk_mult"], errors="coerce").fillna(_num_or_nan(step4_ctx.get("market_risk_mult")))
    if "is_peak_bull" in out.columns:
        out["is_peak_bull"] = pd.to_numeric(out["is_peak_bull"], errors="coerce").fillna(_num_or_nan(step4_ctx.get("is_peak_bull"))).fillna(0).astype(int)

    # Run metadata (same for all rows produced in this execution)
    out["run_id"] = run_id
    out["run_ts"] = run_ts

    # Persist run context for later joins/analysis
    out["tier_mode"] = ((p.tier_mode or "").strip().upper() or "UNK")
    out["asof_date"] = str(p.asof_date or "")

    # Normalize ticker/signal_date for time-series analysis
    out["ticker"] = out.get("ticker", "").astype(str).str.strip().str.upper()
    # Prefer last_date if present; otherwise empty string
    if "last_date" in out.columns:
        out["signal_date"] = pd.to_datetime(out["last_date"], errors="coerce").dt.strftime("%Y-%m-%d")
    else:
        out["signal_date"] = ""

    # Ensure tier_mode/asof_date/signal_date are non-null strings for dedupe
    out["tier_mode"] = out["tier_mode"].fillna("").astype(str)
    out["asof_date"] = out["asof_date"].fillna("").astype(str)
    out["signal_date"] = out["signal_date"].fillna("").astype(str)

    # Populate earnings proximity fields from canonical DB table (if available).
    # This is consumed by V6 gate and Step7 event/risk policies.
    out = _attach_earnings_calendar_from_db(out, asof_date=str(p.asof_date or ""), verbose=bool(p.verbose))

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

    # Add deterministic scoring/ranking + class enrichment.
    # Two-pass keeps quality score aligned with watch_score while allowing class-driven entry overrides
    # (e.g., converted SKIP tiers) to feed back into final ranking/action_tier.
    out = compute_watch_scores(out, p)
    out = enrich_quality_and_classes(out)
    out = compute_watch_scores(out, p)
    out = enrich_quality_and_classes(out)

    # Rebuild signal_key after class/entry overrides so downstream uses executable direction state.
    out["signal_key"] = (
        out["ticker"].astype(str)
        + "|" + out["signal_date"].astype(str)
        + "|" + out["tier_mode"].astype(str)
        + "|" + out["entry_regime"].astype(str)
        + "|" + out["entry_direction"].astype(str)
    )

    downloaded_ok = int((~out["why"].astype(str).fillna("").str.contains("download_fail", case=False, regex=False)).sum())

    # Write the full table best-first (ranked). This fixes the "CSV not ranked" issue.
    tier_col = "action_tier" if "action_tier" in out.columns else "rank_bucket"
    for c in ["class_priority", "quality_score", "watch_rank"]:
        if c not in out.columns:
            out[c] = 0
    out_sorted = out.sort_values(
        [tier_col, "class_priority", "quality_score", "watch_score", "watch_rank"],
        ascending=[False, False, False, False, True],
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
    if p.no_signals_output:
        if p.scan_days and p.scan_days > 1:
            signals_count = int(len(signal_rows))
        else:
            signals_count = int((out["entry_signal"] == 1).sum())
        signals = pd.DataFrame()
    elif p.scan_days and p.scan_days > 1:
        signals = pd.DataFrame(signal_rows)
        if not signals.empty:
            signals = enrich_quality_and_classes(signals)
        signals = compute_and_rank_subset(signals, p)
        # Do NOT re-sort by ticker/date; keep best-first ordering.
        signals.to_csv(sig_path, index=False)
        signals_count = int(len(signals))
    else:
        signals = out[out["entry_signal"] == 1].copy()
        signals = compute_and_rank_subset(signals, p)
        signals.to_csv(sig_path, index=False)
        signals_count = int(len(signals))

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
    if p.no_signals_output:
        print("Signals sidecar output: skipped (--no-signals-output)")
    else:
        print(f"Signals written:     {sig_path}")
    print(f"Signals count: {signals_count}")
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
                "direction_model", "legacy_direction", "factor_direction", "factor_v2_direction", "factor_v2_p0_direction", "factor_v3_direction", "final_direction",
                "factor_long_pass", "factor_short_pass", "factor_score_long", "factor_score_short",
                "factor_v2_long_pass", "factor_v2_short_pass", "factor_v2_score_long", "factor_v2_score_short",
                "factor_v2_p0_long_pass", "factor_v2_p0_short_pass", "factor_v2_p0_score_long", "factor_v2_p0_score_short",
                "factor_v3_long_pass", "factor_v3_short_pass", "factor_v3_score_long", "factor_v3_score_short",
                "entry_direction", "entry_signal", "watch_direction", "watch_signal", "watch_score", "watch_rank", "action_tier", "action_rank", "last_date",
                "market_regime", "market_regime_score", "is_peak_bull",
                "anomaly_age_bdays", "anomaly_stale_limit_bdays", "is_anomaly_stale",
                "quality_score", "quality_band", "signal_class", "skip_tier", "is_skip_converted", "is_long_elite_sizeup", "is_coverage_premium", "coverage_premium_tier",
                "book", "target_hold_bdays", "expected_return_used", "expected_return_source", "rr_expected", "size_mult", "short_allowed",
                "range_high", "range_low", "range_pct", "atr_pct", "eff_buffer", "buffer_source", "long_trigger", "short_trigger",
                "last_close", "vol_ma", "last_volume", "vol_expansion",
                "anchored_vwap", "vwap_dist_pct", "vwap_dist_atr", "vwap_unpinned",
                "turning_state", "bias_eff", "bias_used", "bias_missing_inputs",
                "avwap_slope_norm", "avwap_slope_atr", "avwap_slope_mom_norm", "vwap_drift_atr", "accept_vwap_trend_long", "accept_vwap_trend_short",
                "accept_long", "accept_short", "early_long_pass", "factor_why", "factor_v2_why", "factor_v2_p0_why", "factor_v3_why", "why"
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
        if "signal_class" in out.columns:
            print("\nSignals by class:")
            print(out["signal_class"].value_counts().to_string())
        if "skip_tier" in out.columns:
            t = out[out.get("is_skip_converted", 0) == 1]["skip_tier"].astype(str)
            if len(t) > 0:
                print("\nConverted SKIP tiers:")
                print(t.value_counts().to_string())
    except Exception:
        pass

    # === Auto-run Step 5b enrichment (default ON) ===
    try:
        if not p.skip_5b:
            step5b_script = Path(__file__).resolve().parent / "step5b_enrich_universe.py"
            if step5b_script.exists():
                subprocess.run(
                    [
                        sys.executable,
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
