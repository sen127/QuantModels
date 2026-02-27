#!/usr/bin/env python3
"""
Step 114: Dual-Side Sniper Decision Engine (15m)

Purpose
- Consume Step99 snapshots every 15 minutes.
- Compute both LONG and SHORT signals with side-specific scoring.
- Require 2-window confirmation before entry intent.
- Track active positions and apply day-5 REDD kill, trailing, and time-stop exits.
- Maintain a full decision tape with enrichment columns (no data deletion).

Notes
- This engine is additive and does not modify Step97/98/99 behavior.
- Execution side is configurable while signal generation always stays dual-side.
"""

from __future__ import annotations

import argparse
import copy
import csv
import datetime as dt
import json
import math
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd

from hd_pipeline import (
    STEP114_ACTIONS_REQUIRED,
    STEP114_ACTIVE_REQUIRED,
    STEP114_CANDIDATES_REQUIRED,
    STEP114_INPUT_REQUIRED,
    atomic_write_csv,
    atomic_write_json,
    ensure_columns,
    validate_table,
)


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SNAPSHOT = ROOT / "data" / "gates" / "step99" / "latest_snap.parquet"
DEFAULT_CONFIG = ROOT / "config" / "step114_strategy_v1.json"
DEFAULT_OUTPUT = ROOT / "data" / "live" / "step114"
DEFAULT_SECURITY_MASTER = ROOT.parent / "market_data" / "processed" / "tickers" / "md_security_master_all.parquet"

_SECURITY_MASTER_SECTOR_CACHE: Dict[str, Dict[str, str]] = {}


@dataclass
class StrategyConfig:
    strategy_version: str = "step114.v1"
    run_interval_minutes: int = 15
    rolling_ticker_window_bdays: int = 20
    confirm_windows: int = 2

    signal_mode: str = "BOTH"
    # Operator policy: keep BOTH unless explicitly approved to change.
    execution_mode: str = "BOTH"  # LONG_ONLY, SHORT_ONLY, BOTH

    max_positions: int = 5
    slot_size_usd: float = 10000.0
    max_hold_bdays: int = 20

    long_enter_threshold: float = 0.58
    short_enter_threshold: float = 0.64

    min_clearance_atr: float = 0.70
    clearance_ref_atr: float = 2.0
    max_spread_pct: float = 3.0
    max_channel_width_pct: float = 0.41
    min_gex_component: float = 0.40
    gate_score_floor: float = 0.45
    sniper_timing_enabled: bool = True
    sniper_reversal_wall_atr_max: float = 2.5
    sniper_reversal_trend_z_min: float = 0.05
    sniper_vwap_buffer_pct: float = 0.003

    day5_kill_enabled: bool = True
    day5_kill_bdays: int = 5
    soft_recheck_exit_enabled: bool = True
    soft_recheck_fail_windows: int = 2
    soft_recheck_min_hold_bdays: int = 1

    trailing_dd: float = 0.05
    trailing_min_hold_bdays: int = 2
    stop_exit_enabled: bool = True
    target_exit_enabled: bool = True

    replace_margin: float = 0.04
    replace_min_hold_bdays: int = 1
    allow_side_flip: bool = True

    long_fixed_cost: float = 0.0025
    short_fixed_cost: float = 0.0060
    short_borrow_per_bday: float = 0.00015

    default_target_atr: float = 2.0
    default_stop_atr: float = 1.5
    min_entry_rr: float = 0.75

    gravity_watr_ref: float = 4.0
    archive_keep_days: int = 90
    enrichment_history_file: str = str(ROOT / "data" / "signals" / "step5b_enriched_history.parquet")
    trust_step99_trade_now: bool = False
    macro_guard_mode: str = "B"  # OFF, A, B
    macro_guard_risk_mult_threshold: float = 1.25

    sector_cap_enabled: bool = True
    sector_cap_long_only: bool = True
    sector_cap_max_open_per_sector: int = 2
    sector_cap_max_new_per_sector_per_run: int = 2
    sector_cap_max_new_per_sector_per_day: int = 2
    sector_cap_replace_margin: float = 0.04
    sector_unknown_policy: str = "allow"  # allow, block
    security_master_file: str = str(DEFAULT_SECURITY_MASTER)
    security_master_symbol_col: str = "ticker"
    security_master_sector_col: str = "gsector"


def _clip01(value: float, default: float = 0.5) -> float:
    if value is None or not np.isfinite(value):
        return float(default)
    return float(max(0.0, min(1.0, value)))


def _sigmoid(value: float) -> float:
    if value is None or not np.isfinite(value):
        return 0.5
    x = float(max(-20.0, min(20.0, value)))
    return 1.0 / (1.0 + math.exp(-x))


def _safe_numeric(df: pd.DataFrame, cols: Iterable[str]) -> None:
    for c in cols:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")


def _series_num(df: pd.DataFrame, col: str, default: float = np.nan) -> pd.Series:
    if col in df.columns:
        return pd.to_numeric(df[col], errors="coerce")
    return pd.Series([default] * len(df), index=df.index, dtype=float)


def _series_text(df: pd.DataFrame, col: str, default: str = "") -> pd.Series:
    if col in df.columns:
        return df[col].astype(str)
    return pd.Series([default] * len(df), index=df.index, dtype=object)


def _coalesce_text(df: pd.DataFrame, candidates: List[str], default: str = "") -> pd.Series:
    out = pd.Series([default] * len(df), index=df.index, dtype=object)
    found_any = False
    for c in candidates:
        if c not in df.columns:
            continue
        found_any = True
        s = df[c].astype(str)
        bad = s.str.strip().str.lower().isin({"", "nan", "none", "null", "na", "n/a"})
        s = s.where(~bad, "")
        out = out.where(out.astype(str).str.strip() != "", s)
    if not found_any:
        return pd.Series([default] * len(df), index=df.index, dtype=object)
    return out


def _norm_symbol(value: object) -> str:
    s = str(value or "").upper().strip()
    if s.endswith(".US"):
        s = s[:-3]
    return s


def _norm_sector(value: object) -> str:
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except Exception:
        pass
    s = str(value).strip()
    if not s:
        return ""
    if s.lower() in {"nan", "none", "null", "na", "n/a"}:
        return ""
    try:
        fv = float(s)
        if np.isfinite(fv):
            if abs(fv - round(fv)) < 1e-9:
                return str(int(round(fv)))
            return str(fv)
    except Exception:
        pass
    return s.upper()


def _load_security_master_sector_map(cfg: StrategyConfig) -> Dict[str, str]:
    p = Path(str(cfg.security_master_file)).expanduser()
    key = f"{p}|{cfg.security_master_symbol_col}|{cfg.security_master_sector_col}"
    cached = _SECURITY_MASTER_SECTOR_CACHE.get(key)
    if cached is not None:
        return cached
    if not p.exists():
        _SECURITY_MASTER_SECTOR_CACHE[key] = {}
        return {}

    try:
        sm = pd.read_parquet(p) if p.suffix.lower() == ".parquet" else pd.read_csv(p, low_memory=False)
    except Exception:
        _SECURITY_MASTER_SECTOR_CACHE[key] = {}
        return {}

    preferred_symbol = [str(cfg.security_master_symbol_col), "ticker", "tic", "symbol", "yahoo_symbol", "local_symbol"]
    preferred_sector = [str(cfg.security_master_sector_col), "gsector", "sector", "gics_sector", "sector_name"]
    symbol_col = next((c for c in preferred_symbol if c in sm.columns), None)
    sector_col = next((c for c in preferred_sector if c in sm.columns), None)
    if symbol_col is None or sector_col is None:
        _SECURITY_MASTER_SECTOR_CACHE[key] = {}
        return {}

    base = sm[[symbol_col, sector_col]].copy()
    base["__sym"] = base[symbol_col].map(_norm_symbol)
    base["__sector"] = base[sector_col].map(_norm_sector)
    base = base[(base["__sym"] != "") & (base["__sector"] != "")]
    base = base.drop_duplicates(subset="__sym", keep="first")
    out = dict(zip(base["__sym"], base["__sector"]))
    _SECURITY_MASTER_SECTOR_CACHE[key] = out
    return out


def _attach_sector_metadata(df: pd.DataFrame, cfg: StrategyConfig) -> pd.DataFrame:
    out = df.copy()
    if out.empty:
        if "sector" not in out.columns:
            out["sector"] = ""
        return out

    sector_seed = _coalesce_text(
        out,
        [
            "sector",
            "gsector",
            "step114_candidates__sector",
            "step114_candidates__sector_x",
            "step114_candidates__sector_y",
            "sector_x",
            "sector_y",
        ],
        default="",
    ).map(_norm_sector)
    out["sector"] = sector_seed

    need_fill = out["sector"].eq("")
    if bool(need_fill.any()) and "ticker" in out.columns:
        smap = _load_security_master_sector_map(cfg)
        if smap:
            tnorm = out["ticker"].map(_norm_symbol)
            out.loc[need_fill, "sector"] = tnorm.loc[need_fill].map(lambda s: smap.get(str(s), ""))

    return out


def _derive_allowed_side(df: pd.DataFrame) -> pd.Series:
    allowed = _series_text(df, "allowed_side", default="").str.upper().str.strip()
    entry_dir = _series_text(df, "entry_direction", default="").str.upper().str.strip()
    watch_dir = _series_text(df, "watch_direction", default="").str.upper().str.strip()

    allowed = allowed.where(allowed.isin(["LONG", "SHORT", "BOTH"]), "")
    allowed = allowed.where(allowed != "", entry_dir.where(entry_dir.isin(["LONG", "SHORT", "BOTH"]), ""))

    watch_long = watch_dir.str.contains("LONG", na=False)
    watch_short = watch_dir.str.contains("SHORT", na=False)
    watch_allowed = pd.Series("", index=df.index, dtype=object)
    watch_allowed = watch_allowed.mask(watch_long, "LONG")
    watch_allowed = watch_allowed.mask(watch_short, "SHORT")
    allowed = allowed.where(allowed != "", watch_allowed)
    return allowed


def _append_csv(path: Path, df: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if df.empty:
        return
    if not path.exists():
        df.to_csv(path, mode="w", index=False, header=True)
        return

    # Schema-safe append: if columns drift, rewrite file with a union schema.
    try:
        with path.open("r", encoding="utf-8") as f:
            reader = csv.reader(f)
            old_cols = next(reader)
    except Exception:
        old_cols = []

    new_cols = list(df.columns)
    if old_cols and old_cols == new_cols:
        df.to_csv(path, mode="a", index=False, header=False)
        return

    try:
        old = pd.read_csv(path, engine="python", on_bad_lines="skip")
    except Exception:
        old = pd.DataFrame(columns=old_cols if old_cols else new_cols)

    union_cols = list(old.columns)
    for c in new_cols:
        if c not in union_cols:
            union_cols.append(c)

    old = old.reindex(columns=union_cols)
    new = df.reindex(columns=union_cols)
    merged = pd.concat([old, new], ignore_index=True)
    merged.to_csv(path, index=False)


def _read_csv_if_exists(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    try:
        return pd.read_csv(path)
    except Exception:
        return pd.DataFrame()


def _sector_entry_counts_for_day(entries_path: Path, asof_date: str, long_only: bool) -> Dict[str, int]:
    df = _read_csv_if_exists(entries_path)
    if df.empty or "entry_date" not in df.columns or "sector" not in df.columns:
        return {}
    day = df[df["entry_date"].astype(str) == str(asof_date)].copy()
    if day.empty:
        return {}
    if long_only and "side" in day.columns:
        day = day[day["side"].astype(str).str.upper() == "LONG"].copy()
    if day.empty:
        return {}
    day["__sector"] = day["sector"].map(_norm_sector)
    day = day[day["__sector"] != ""]
    if day.empty:
        return {}
    counts = day.groupby("__sector").size().to_dict()
    return {str(k): int(v) for k, v in counts.items()}


def _parse_snapshot_dt(df: pd.DataFrame, fallback_from_name: str = "") -> Tuple[str, str, pd.Timestamp]:
    asof_date = None
    asof_hhmm = None

    if "asof_date" in df.columns:
        s = df["asof_date"].dropna().astype(str)
        if not s.empty:
            asof_date = s.iloc[0]

    if "asof_hhmm" in df.columns:
        s = df["asof_hhmm"].dropna().astype(str)
        if not s.empty:
            asof_hhmm = s.iloc[0].zfill(4)

    if (asof_date is None or asof_hhmm is None) and fallback_from_name:
        m = re.search(r"(\d{4}-\d{2}-\d{2})_(\d{4})", fallback_from_name)
        if m:
            asof_date = asof_date or m.group(1)
            asof_hhmm = asof_hhmm or m.group(2)

    if asof_date is None:
        asof_date = dt.date.today().isoformat()
    if asof_hhmm is None:
        asof_hhmm = dt.datetime.now().strftime("%H%M")

    try:
        asof_dt = pd.Timestamp(f"{asof_date} {asof_hhmm[:2]}:{asof_hhmm[2:]}:00")
    except Exception:
        asof_dt = pd.Timestamp.utcnow().tz_localize(None)

    if "asof_ts" in df.columns:
        ts = pd.to_datetime(df["asof_ts"], errors="coerce")
        ts = ts.dropna()
        if not ts.empty:
            asof_dt = pd.Timestamp(ts.iloc[0]).tz_localize(None) if ts.iloc[0].tzinfo else pd.Timestamp(ts.iloc[0])

    return str(asof_date), str(asof_hhmm).zfill(4), pd.Timestamp(asof_dt)


def _bday_age(start_date: object, end_date: object) -> int:
    s = pd.to_datetime(start_date, errors="coerce")
    e = pd.to_datetime(end_date, errors="coerce")
    if pd.isna(s) or pd.isna(e):
        return 0
    s_d = s.date()
    e_d = e.date()
    return int(np.busday_count(s_d, e_d))


def _parse_gamma_bias_sign(val: object) -> int:
    s = str(val or "").strip().upper()
    if s in {"UP", "BULL", "POS", "POSITIVE", "LONG"}:
        return 1
    if s in {"DOWN", "BEAR", "NEG", "NEGATIVE", "SHORT"}:
        return -1
    return 0


def _is_true_like(val: object) -> bool:
    if isinstance(val, bool):
        return val
    if val is None:
        return False
    s = str(val).strip().lower()
    return s in {"1", "true", "t", "yes", "y"}


def _load_config(path: Path) -> StrategyConfig:
    cfg = StrategyConfig()
    if path.exists():
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError(f"config must be a JSON object: {path}")
        for k, v in payload.items():
            if hasattr(cfg, k):
                setattr(cfg, k, v)
    return cfg


def _override_config(cfg: StrategyConfig, args: argparse.Namespace) -> StrategyConfig:
    out = copy.deepcopy(cfg)
    if args.execution_mode:
        out.execution_mode = str(args.execution_mode).upper()
    if args.rolling_window is not None:
        out.rolling_ticker_window_bdays = int(args.rolling_window)
    if args.max_hold is not None:
        out.max_hold_bdays = int(args.max_hold)
    if args.confirm_windows is not None:
        out.confirm_windows = int(args.confirm_windows)
    if getattr(args, "macro_guard_mode", ""):
        out.macro_guard_mode = str(args.macro_guard_mode).upper().strip()
    if getattr(args, "sector_cap_max_open_per_sector", None) is not None:
        out.sector_cap_max_open_per_sector = int(args.sector_cap_max_open_per_sector)
    if getattr(args, "sector_cap_max_new_per_sector_per_run", None) is not None:
        out.sector_cap_max_new_per_sector_per_run = int(args.sector_cap_max_new_per_sector_per_run)
    if getattr(args, "sector_cap_max_new_per_sector_per_day", None) is not None:
        out.sector_cap_max_new_per_sector_per_day = int(args.sector_cap_max_new_per_sector_per_day)
    if bool(getattr(args, "disable_sector_cap", False)):
        out.sector_cap_enabled = False
    if bool(getattr(args, "enable_sector_cap", False)):
        out.sector_cap_enabled = True
    if getattr(args, "trust_step99", False):
        out.trust_step99_trade_now = True
    return out


def _read_snapshot(path: Path) -> pd.DataFrame:
    if not path.exists():
        raise FileNotFoundError(f"snapshot not found: {path}")
    if path.suffix.lower() == ".parquet":
        df = pd.read_parquet(path)
    else:
        df = pd.read_csv(path)

    if "ticker" not in df.columns:
        raise ValueError("snapshot is missing ticker column")
    validate_table(df, STEP114_INPUT_REQUIRED, "step114_input_snapshot", min_rows=0)

    df = df.copy()
    df["ticker"] = df["ticker"].astype(str).str.upper().str.strip()

    num_cols = [
        "spot",
        "px_last",
        "net_gex",
        "gross_gex",
        "gamma_strength",
        "flow_z_ticker",
        "flow_z",
        "trend_slope_z",
        "dist_to_call_wall_atr",
        "dist_to_put_wall_atr",
        "median_spread_pct",
        "gate_score",
        "market_cap",
        "W_atr",
        "pressure_eff_z",
        "align_flag",
        "call_wall",
        "put_wall",
    ]
    _safe_numeric(df, num_cols)
    return df


def _filter_rolling_window(df: pd.DataFrame, asof_date: str, rolling_bdays: int) -> pd.DataFrame:
    if "signal_date" not in df.columns:
        out = df.copy()
        out["signal_date"] = asof_date
        out["signal_age_bdays"] = 0
        return out

    out = df.copy()
    out["signal_date"] = pd.to_datetime(out["signal_date"], errors="coerce").dt.date
    asof_d = pd.to_datetime(asof_date).date()
    out["signal_age_bdays"] = out["signal_date"].map(lambda x: _bday_age(x, asof_d))
    out = out[(out["signal_date"].notna()) & (out["signal_age_bdays"] >= 0) & (out["signal_age_bdays"] <= int(rolling_bdays))]
    return out


def _coalesce_columns(df: pd.DataFrame, candidates: List[str]) -> pd.Series:
    found = [c for c in candidates if c in df.columns]
    if not found:
        return pd.Series([np.nan] * len(df), index=df.index, dtype=float)

    out = pd.to_numeric(df[found[0]], errors="coerce")
    for c in found[1:]:
        out = out.where(out.notna(), pd.to_numeric(df[c], errors="coerce"))
    return out


def _ensure_enrichment_columns(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    enrich_cols = [
        "beta",
        "market_cap",
        "short_pct_float",
        "rsi_14",
        "rel_vol_20",
        "sma200",
        "sma200_slope",
        "sentiment_score",
    ]
    for c in enrich_cols:
        if c not in out.columns:
            out[c] = np.nan
    return out


def _enrich_from_step5b(df: pd.DataFrame, cfg: StrategyConfig) -> pd.DataFrame:
    out = _ensure_enrichment_columns(df)
    p = Path(str(cfg.enrichment_history_file))
    if not p.exists():
        out["enrichment_join_hit"] = 0
        return out

    try:
        hist = pd.read_parquet(p)
    except Exception:
        out["enrichment_join_hit"] = 0
        return out

    if "ticker" not in hist.columns:
        out["enrichment_join_hit"] = 0
        return out

    date_col = "signal_date" if "signal_date" in hist.columns else ("asof_date" if "asof_date" in hist.columns else None)
    if date_col is None:
        out["enrichment_join_hit"] = 0
        return out

    h = hist.copy()
    h["ticker"] = h["ticker"].astype(str).str.upper().str.strip()
    h["signal_date"] = pd.to_datetime(h[date_col], errors="coerce").dt.date
    h = h[h["signal_date"].notna()].copy()
    if h.empty:
        out["enrichment_join_hit"] = 0
        return out

    h["beta_enr"] = _coalesce_columns(h, ["beta", "beta_y", "beta_x"])
    h["market_cap_enr"] = _coalesce_columns(h, ["market_cap", "market_cap_y", "market_cap_x"])
    h["short_pct_float_enr"] = _coalesce_columns(h, ["short_pct_float", "short_pct_float_y", "short_pct_float_x"])
    h["rsi_14_enr"] = _coalesce_columns(h, ["rsi_14", "rsi", "rsi14"])
    h["rel_vol_20_enr"] = _coalesce_columns(h, ["rel_vol_20", "rel_vol", "rvol_20", "relative_volume"])
    h["sma200_enr"] = _coalesce_columns(h, ["sma200", "sma_200", "sma200_value"])
    h["sma200_slope_enr"] = _coalesce_columns(h, ["sma200_slope", "sma_200_slope"])
    h["sentiment_score_enr"] = _coalesce_columns(h, ["sentiment_score", "news_sentiment", "sent_score"])

    keep = [
        "ticker",
        "signal_date",
        "beta_enr",
        "market_cap_enr",
        "short_pct_float_enr",
        "rsi_14_enr",
        "rel_vol_20_enr",
        "sma200_enr",
        "sma200_slope_enr",
        "sentiment_score_enr",
    ]
    h = h[keep].sort_values(["ticker", "signal_date"]).drop_duplicates(["ticker", "signal_date"], keep="last")

    out = out.merge(h, on=["ticker", "signal_date"], how="left")
    out["beta"] = pd.to_numeric(out["beta"], errors="coerce").where(
        pd.to_numeric(out["beta"], errors="coerce").notna(),
        pd.to_numeric(out["beta_enr"], errors="coerce"),
    )
    out["market_cap"] = pd.to_numeric(out["market_cap"], errors="coerce").where(
        pd.to_numeric(out["market_cap"], errors="coerce").notna(),
        pd.to_numeric(out["market_cap_enr"], errors="coerce"),
    )
    out["short_pct_float"] = pd.to_numeric(out["short_pct_float"], errors="coerce").where(
        pd.to_numeric(out["short_pct_float"], errors="coerce").notna(),
        pd.to_numeric(out["short_pct_float_enr"], errors="coerce"),
    )
    out["rsi_14"] = pd.to_numeric(out["rsi_14"], errors="coerce").where(
        pd.to_numeric(out["rsi_14"], errors="coerce").notna(),
        pd.to_numeric(out["rsi_14_enr"], errors="coerce"),
    )
    out["rel_vol_20"] = pd.to_numeric(out["rel_vol_20"], errors="coerce").where(
        pd.to_numeric(out["rel_vol_20"], errors="coerce").notna(),
        pd.to_numeric(out["rel_vol_20_enr"], errors="coerce"),
    )
    out["sma200"] = pd.to_numeric(out["sma200"], errors="coerce").where(
        pd.to_numeric(out["sma200"], errors="coerce").notna(),
        pd.to_numeric(out["sma200_enr"], errors="coerce"),
    )
    out["sma200_slope"] = pd.to_numeric(out["sma200_slope"], errors="coerce").where(
        pd.to_numeric(out["sma200_slope"], errors="coerce").notna(),
        pd.to_numeric(out["sma200_slope_enr"], errors="coerce"),
    )
    out["sentiment_score"] = pd.to_numeric(out["sentiment_score"], errors="coerce").where(
        pd.to_numeric(out["sentiment_score"], errors="coerce").notna(),
        pd.to_numeric(out["sentiment_score_enr"], errors="coerce"),
    )
    out["enrichment_join_hit"] = (
        out["beta_enr"].notna()
        | out["market_cap_enr"].notna()
        | out["short_pct_float_enr"].notna()
        | out["rsi_14_enr"].notna()
        | out["rel_vol_20_enr"].notna()
        | out["sma200_enr"].notna()
        | out["sma200_slope_enr"].notna()
        | out["sentiment_score_enr"].notna()
    ).astype(int)
    out = out.drop(
        columns=[
            "beta_enr",
            "market_cap_enr",
            "short_pct_float_enr",
            "rsi_14_enr",
            "rel_vol_20_enr",
            "sma200_enr",
            "sma200_slope_enr",
            "sentiment_score_enr",
        ],
        errors="ignore",
    )
    return out


def _recalc_levels(df: pd.DataFrame, cfg: StrategyConfig) -> pd.DataFrame:
    out = df.copy()
    
    def _nearest(levels: List[float], px: float, direction: int) -> float:
        vals = [float(lv) for lv in levels if lv is not None and np.isfinite(lv) and ((direction > 0 and lv > px) or (direction < 0 and lv < px))]
        return min(vals, key=lambda lv: abs(lv - px)) if vals else np.nan

    def calc_row(row: pd.Series):
        side = str(row.get("side", "")).upper()
        mark = float(pd.to_numeric(row.get("mark_price"), errors="coerce"))
        atr = float(pd.to_numeric(row.get("atr_20d"), errors="coerce"))
        if not np.isfinite(mark) or mark <= 0:
            return row.get("stop_zone"), row.get("target_zone")
        
        # Pull potential walls
        up_levels = [pd.to_numeric(row.get("pocket_up"), errors="coerce"), pd.to_numeric(row.get("call_wall"), errors="coerce")]
        dn_levels = [pd.to_numeric(row.get("pocket_dn"), errors="coerce"), pd.to_numeric(row.get("put_wall"), errors="coerce")]
        
        target = np.nan
        stop = np.nan
        
        if side == "LONG":
            target = _nearest(up_levels, mark, direction=1)
            stop = _nearest(dn_levels, mark, direction=-1)
            if not np.isfinite(target) and np.isfinite(atr): target = mark + (cfg.default_target_atr * atr)
            if not np.isfinite(stop) and np.isfinite(atr): stop = mark - (cfg.default_stop_atr * atr)
        else:
            target = _nearest(dn_levels, mark, direction=-1)
            stop = _nearest(up_levels, mark, direction=1)
            if not np.isfinite(target) and np.isfinite(atr): target = mark - (cfg.default_target_atr * atr)
            if not np.isfinite(stop) and np.isfinite(atr): stop = mark + (cfg.default_stop_atr * atr)
            
        return stop, target

    if not out.empty:
        # We must ignore current stop_zone/target_zone and compute fresh
        res = out.apply(calc_row, axis=1)
        out["stop_zone"] = [r[0] for r in res]
        out["target_zone"] = [r[1] for r in res]
    return out


def _compute_components(base: pd.DataFrame, cfg: StrategyConfig) -> pd.DataFrame:
    df = _enrich_from_step5b(base.copy(), cfg=cfg)

    if df.empty:
        return df

    # Enforce Step5 direction authority early to avoid extra side math on SKIP names.
    allowed = _derive_allowed_side(df)
    df["allowed_side"] = allowed
    df = df[allowed.isin(["LONG", "SHORT", "BOTH"])].copy()
    if df.empty:
        return df

    # Mark prices.
    spot = _series_num(df, "spot")
    px_last = _series_num(df, "px_last")
    mark_price = spot.where(spot.notna() & (spot > 0), px_last)
    df["mark_price"] = mark_price

    # Channel width proxy (W_pct style).
    call_wall = _series_num(df, "call_wall")
    put_wall = _series_num(df, "put_wall")
    valid_ch = call_wall.notna() & put_wall.notna() & mark_price.notna() & (mark_price > 0)
    channel_width_pct = pd.Series(np.nan, index=df.index, dtype=float)
    channel_width_pct.loc[valid_ch] = (call_wall.loc[valid_ch] - put_wall.loc[valid_ch]).abs() / mark_price.loc[valid_ch]
    df["channel_width_pct"] = channel_width_pct

    gamma_strength = _series_num(df, "gamma_strength").fillna(0.5)
    gamma_strength = gamma_strength.clip(lower=0.0, upper=1.0)

    abs_net = _series_num(df, "net_gex").abs()
    abs_gross = _series_num(df, "gross_gex").abs()

    abs_net_rank = abs_net.rank(method="average", pct=True)
    abs_gross_rank = abs_gross.rank(method="average", pct=True)

    market_cap = _series_num(df, "market_cap")
    net_per_mcap = pd.Series(np.nan, index=df.index, dtype=float)
    valid_mc = market_cap.notna() & (market_cap > 0) & abs_net.notna()
    net_per_mcap.loc[valid_mc] = abs_net.loc[valid_mc] / market_cap.loc[valid_mc]
    net_per_mcap_rank = net_per_mcap.rank(method="average", pct=True)

    gex_scale = pd.concat(
        [
            gamma_strength.rename("gs"),
            abs_net_rank.rename("an"),
            abs_gross_rank.rename("ag"),
            net_per_mcap_rank.rename("nm"),
        ],
        axis=1,
    ).mean(axis=1, skipna=True).fillna(0.5)

    bias_sign = _series_text(df, "gamma_bias", default="").map(_parse_gamma_bias_sign)

    directional_long = (0.5 + 0.5 * bias_sign * gamma_strength).clip(lower=0.0, upper=1.0)
    directional_short = (0.5 - 0.5 * bias_sign * gamma_strength).clip(lower=0.0, upper=1.0)

    gex_long = (0.60 * gex_scale + 0.40 * directional_long).clip(lower=0.0, upper=1.0)
    gex_short = (0.60 * gex_scale + 0.40 * directional_short).clip(lower=0.0, upper=1.0)

    flow_raw = _series_num(df, "flow_z_ticker")
    if flow_raw.isna().all():
        flow_raw = _series_num(df, "flow_z")
    flow_raw = flow_raw.fillna(0.0)
    flow_long = flow_raw.map(_sigmoid)
    flow_short = (-flow_raw).map(_sigmoid)

    trend_z = _series_num(df, "trend_slope_z").fillna(0.0)
    trend_state = _series_text(df, "trend_state", default="FLAT").astype(str).str.upper()
    trend_long = trend_z.map(_sigmoid)
    trend_short = (-trend_z).map(_sigmoid)
    trend_long = np.where(trend_state.eq("UP"), np.minimum(1.0, trend_long * 1.10), trend_long)
    trend_long = np.where(trend_state.eq("DOWN"), trend_long * 0.85, trend_long)
    trend_short = np.where(trend_state.eq("DOWN"), np.minimum(1.0, trend_short * 1.10), trend_short)
    trend_short = np.where(trend_state.eq("UP"), trend_short * 0.85, trend_short)
    trend_long = pd.Series(trend_long, index=df.index).clip(lower=0.0, upper=1.0)
    trend_short = pd.Series(trend_short, index=df.index).clip(lower=0.0, upper=1.0)

    up_clear = (_series_num(df, "dist_to_call_wall_atr") / float(cfg.clearance_ref_atr)).clip(lower=0.0, upper=1.0)
    down_clear = (_series_num(df, "dist_to_put_wall_atr") / float(cfg.clearance_ref_atr)).clip(lower=0.0, upper=1.0)
    up_clear = up_clear.fillna(0.0)
    down_clear = down_clear.fillna(0.0)

    if "pressure_eff_z" in df.columns:
        pressure = pd.to_numeric(df["pressure_eff_z"], errors="coerce").fillna(0.0)
        p_long = pressure.map(_sigmoid)
        p_short = (-pressure).map(_sigmoid)
    else:
        p_long = pd.Series(0.5, index=df.index)
        p_short = pd.Series(0.5, index=df.index)

    if "W_atr" in df.columns:
        watr = pd.to_numeric(df["W_atr"], errors="coerce") / float(cfg.gravity_watr_ref)
        w_component = watr.map(lambda x: _clip01(x, default=0.5)).fillna(0.5)
    else:
        w_component = pd.Series(0.5, index=df.index)

    if "align_flag" in df.columns:
        align = pd.to_numeric(df["align_flag"], errors="coerce")
        align_long = np.where(align == 1, 1.0, np.where(align == 0, 0.0, 0.5))
        align_short = np.where(align == 0, 1.0, np.where(align == 1, 0.0, 0.5))
        align_long = pd.Series(align_long, index=df.index)
        align_short = pd.Series(align_short, index=df.index)
    else:
        align_long = pd.Series(0.5, index=df.index)
        align_short = pd.Series(0.5, index=df.index)

    gravity_long = (0.50 * p_long + 0.30 * w_component + 0.20 * align_long).clip(lower=0.0, upper=1.0)
    gravity_short = (0.50 * p_short + 0.30 * w_component + 0.20 * align_short).clip(lower=0.0, upper=1.0)

    need_long = df["allowed_side"].isin(["LONG", "BOTH"])
    need_short = df["allowed_side"].isin(["SHORT", "BOTH"])

    long_df = df[need_long].copy()
    long_df["side"] = "LONG"
    long_df["gex_component"] = gex_long
    long_df["flow_component"] = flow_long
    long_df["trend_component"] = trend_long
    long_df["clearance_component"] = up_clear
    long_df["gravity_component"] = gravity_long
    long_df["enter_threshold"] = float(cfg.long_enter_threshold)
    long_df["side_score"] = (
        0.25 * long_df["gex_component"]
        + 0.18 * long_df["flow_component"]
        + 0.20 * long_df["trend_component"]
        + 0.22 * long_df["clearance_component"]
        + 0.15 * long_df["gravity_component"]
    )

    short_df = df[need_short].copy()
    short_df["side"] = "SHORT"
    short_df["gex_component"] = gex_short
    short_df["flow_component"] = flow_short
    short_df["trend_component"] = trend_short
    short_df["clearance_component"] = down_clear
    short_df["gravity_component"] = gravity_short
    short_df["enter_threshold"] = float(cfg.short_enter_threshold)
    short_df["side_score"] = (
        0.35 * short_df["gex_component"]
        + 0.25 * short_df["flow_component"]
        + 0.10 * short_df["trend_component"]
        + 0.20 * short_df["clearance_component"]
        + 0.10 * short_df["gravity_component"]
    )

    out = pd.concat([long_df, short_df], ignore_index=True)

    # Recalculate stop/target zones based on the current side (LONG/SHORT) before gating
    out = _recalc_levels(out, cfg)

    def gate_row(row: pd.Series) -> Tuple[int, int, str]:
        reasons: List[str] = []
        hard_pass = 1

        side = str(row.get("side", "")).upper()
        if bool(cfg.trust_step99_trade_now):
            gp = pd.to_numeric(row.get("gate_pass"), errors="coerce")
            decision = str(row.get("decision", "")).upper()
            intended = str(row.get("entry_direction") or row.get("intended_direction") or "").upper()
            side_match = intended in {"LONG", "SHORT"} and intended == side
            if side_match and ((np.isfinite(gp) and int(gp) == 1) or decision == "TRADE_NOW"):
                return 1, 1, "step99_trade_now_override"

        if _is_true_like(row.get("is_placeholder", False)):
            hard_pass = 0
            reasons.append("placeholder")

        # Reward/Risk (RR) Hard Gate
        entry = pd.to_numeric(row.get("mark_price"), errors="coerce")
        stop = pd.to_numeric(row.get("stop_zone"), errors="coerce")
        target = pd.to_numeric(row.get("target_zone"), errors="coerce")
        if np.isfinite(entry) and np.isfinite(stop) and np.isfinite(target):
            if side == "LONG":
                risk = entry - stop
                reward = target - entry
            else:
                risk = stop - entry
                reward = entry - target
            
            if risk <= 0:
                rr = 0.0
            else:
                rr = reward / risk
            
            if rr < float(cfg.min_entry_rr):
                hard_pass = 0
                reasons.append(f"low_rr_{rr:.2f}")
        else:
            hard_pass = 0
            reasons.append("missing_rr_levels")

        gamma_core = pd.to_numeric(row.get("gamma_core_valid"), errors="coerce")
        if not np.isfinite(gamma_core) or int(gamma_core) != 1:
            hard_pass = 0
            reasons.append("gamma_core_invalid")

        spread = pd.to_numeric(row.get("median_spread_pct"), errors="coerce")
        if np.isfinite(spread) and spread > float(cfg.max_spread_pct):
            hard_pass = 0
            reasons.append("spread_too_wide")

        if _is_true_like(row.get("pin_risk", False)):
            hard_pass = 0
            reasons.append("pin_risk")

        if _is_true_like(row.get("dist_flag", False)):
            hard_pass = 0
            reasons.append("distribution_flag")

        clearance = pd.to_numeric(row.get("clearance_component"), errors="coerce")
        if not np.isfinite(clearance) or clearance < float(cfg.min_clearance_atr / max(1e-9, cfg.clearance_ref_atr)):
            hard_pass = 0
            reasons.append("insufficient_clearance")

        width = pd.to_numeric(row.get("channel_width_pct"), errors="coerce")
        if np.isfinite(width) and width > float(cfg.max_channel_width_pct):
            hard_pass = 0
            reasons.append("channel_too_wide")

        gex_comp = pd.to_numeric(row.get("gex_component"), errors="coerce")
        if not np.isfinite(gex_comp) or gex_comp < float(cfg.min_gex_component):
            hard_pass = 0
            reasons.append("weak_gex")

        gs = pd.to_numeric(row.get("gate_score"), errors="coerce")
        if np.isfinite(gs) and gs < float(cfg.gate_score_floor):
            hard_pass = 0
            reasons.append("low_step99_gate")

        if bool(cfg.sniper_timing_enabled):
            mark = pd.to_numeric(row.get("mark_price"), errors="coerce")
            vwap = pd.to_numeric(row.get("vwap_last"), errors="coerce")
            trend_z = pd.to_numeric(row.get("trend_slope_z"), errors="coerce")
            d_call = pd.to_numeric(row.get("dist_to_call_wall_atr"), errors="coerce")
            d_put = pd.to_numeric(row.get("dist_to_put_wall_atr"), errors="coerce")

            vwap_ok = True
            if np.isfinite(mark) and np.isfinite(vwap) and vwap > 0:
                if side == "LONG":
                    vwap_ok = bool(mark >= vwap * (1.0 - float(cfg.sniper_vwap_buffer_pct)))
                else:
                    vwap_ok = bool(mark <= vwap * (1.0 + float(cfg.sniper_vwap_buffer_pct)))

            # Guard against flat intraday trend inputs (all zeros from context merge).
            # When trend_z is effectively zero, do not hard-fail sniper timing on trend alone.
            trend_flat = bool(np.isfinite(trend_z) and abs(float(trend_z)) <= 1e-9)
            if side == "LONG":
                near_wall = bool(np.isfinite(d_put) and abs(float(d_put)) <= float(cfg.sniper_reversal_wall_atr_max))
                trend_ok = bool(trend_flat or (np.isfinite(trend_z) and float(trend_z) >= float(cfg.sniper_reversal_trend_z_min)))
            else:
                near_wall = bool(np.isfinite(d_call) and abs(float(d_call)) <= float(cfg.sniper_reversal_wall_atr_max))
                trend_ok = bool(trend_flat or (np.isfinite(trend_z) and float(trend_z) <= -float(cfg.sniper_reversal_trend_z_min)))

            sniper_pass = near_wall and trend_ok and vwap_ok
            if not sniper_pass:
                hard_pass = 0
                reasons.append("sniper_timing_fail")

        threshold_pass = int(pd.to_numeric(row.get("side_score"), errors="coerce") >= pd.to_numeric(row.get("enter_threshold"), errors="coerce"))
        if not threshold_pass:
            reasons.append("below_enter_threshold")

        candidate_pass = int(hard_pass == 1 and threshold_pass == 1)
        reason = "aligned" if candidate_pass == 1 else ";".join(reasons)
        return hard_pass, candidate_pass, reason

    gate_vals = out.apply(gate_row, axis=1)
    out["hard_gate_pass"] = [v[0] for v in gate_vals]
    out["candidate_pass"] = [v[1] for v in gate_vals]
    out["candidate_reason"] = [v[2] for v in gate_vals]

    return out


def _apply_step114_overlays(candidates: pd.DataFrame, cfg: StrategyConfig) -> pd.DataFrame:
    out = _attach_sector_metadata(candidates, cfg=cfg)
    if out.empty:
        return out

    mode = str(cfg.macro_guard_mode or "OFF").upper().strip()
    if mode in {"A", "B"}:
        risk_mult = _coalesce_columns(out, ["risk_mult", "step04__risk_mult"])
        entry_regime = _coalesce_text(out, ["entry_regime", "step05__entry_regime"], default="").str.upper().str.strip()
        side = _series_text(out, "side", default="").str.upper().str.strip()
        risk_bad = risk_mult >= float(cfg.macro_guard_risk_mult_threshold)
        if mode == "A":
            block_mask = side.eq("LONG") & risk_bad & entry_regime.eq("LATENT")
            reason_tag = "macro_guard_a"
        else:
            block_mask = side.eq("LONG") & risk_bad
            reason_tag = "macro_guard_b"

        if bool(block_mask.any()):
            out.loc[block_mask, "hard_gate_pass"] = 0
            out.loc[block_mask, "candidate_pass"] = 0

            def _append_reason(x: object) -> str:
                s = str(x or "").strip()
                if not s:
                    return reason_tag
                if reason_tag in s.split(";"):
                    return s
                return f"{s};{reason_tag}"

            out.loc[block_mask, "candidate_reason"] = out.loc[block_mask, "candidate_reason"].map(_append_reason)

    return out


def _update_pending(
    pending_prev: pd.DataFrame,
    candidates: pd.DataFrame,
    run_ts: pd.Timestamp,
    cfg: StrategyConfig,
) -> Tuple[pd.DataFrame, pd.DataFrame]:
    if pending_prev.empty:
        pending_prev = pd.DataFrame(
            columns=[
                "ticker",
                "side",
                "confirm_count",
                "first_seen_ts",
                "last_seen_ts",
                "last_score",
                "last_reason",
                "signal_date",
            ]
        )

    idx_prev: Dict[Tuple[str, str], Dict[str, object]] = {}
    for _, r in pending_prev.iterrows():
        idx_prev[(str(r.get("ticker")), str(r.get("side")))] = r.to_dict()

    rows: List[Dict[str, object]] = []
    confirm_count_map: Dict[Tuple[str, str], int] = {}

    for _, r in candidates.iterrows():
        key = (str(r["ticker"]), str(r["side"]))
        if int(r.get("candidate_pass", 0)) == 1:
            prev = idx_prev.get(key)
            c_prev = int(prev.get("confirm_count", 0)) if prev else 0
            prev_seen = str(prev.get("last_seen_ts", "")) if prev else ""
            if prev is not None and prev_seen == run_ts.isoformat():
                # Idempotence: do not double-count confirmation on repeated runs of the same snapshot.
                c_new = c_prev
            else:
                c_new = c_prev + 1
            confirm_count_map[key] = c_new
            rows.append(
                {
                    "ticker": key[0],
                    "side": key[1],
                    "confirm_count": int(c_new),
                    "first_seen_ts": prev.get("first_seen_ts", run_ts.isoformat()) if prev else run_ts.isoformat(),
                    "last_seen_ts": run_ts.isoformat(),
                    "last_score": float(pd.to_numeric(r.get("side_score"), errors="coerce")),
                    "last_reason": str(r.get("candidate_reason", "")),
                    "signal_date": str(r.get("signal_date", "")),
                }
            )

    pending_new = pd.DataFrame(rows)

    cands = candidates.copy()
    cands["confirm_count"] = cands.apply(
        lambda x: confirm_count_map.get((str(x["ticker"]), str(x["side"])), 0),
        axis=1,
    )

    def _state(row: pd.Series) -> str:
        if int(row.get("candidate_pass", 0)) != 1:
            return "REJECTED"
        if int(row.get("confirm_count", 0)) >= int(cfg.confirm_windows):
            return "CONFIRMED"
        return "WATCH"

    cands["signal_state"] = cands.apply(_state, axis=1)
    return pending_new, cands


def _allowed_side(side: str, execution_mode: str) -> bool:
    mode = str(execution_mode).upper()
    side = str(side).upper()
    if mode == "BOTH":
        return side in {"LONG", "SHORT"}
    if mode == "LONG_ONLY":
        return side == "LONG"
    if mode == "SHORT_ONLY":
        return side == "SHORT"
    return False


def _calc_redd(entry_px: float, mark_px: float, side: str, age_bdays: int, cfg: StrategyConfig) -> Tuple[float, float]:
    if not np.isfinite(entry_px) or entry_px <= 0 or not np.isfinite(mark_px) or mark_px <= 0:
        return np.nan, np.nan

    s = str(side).upper()
    if s == "SHORT":
        gross = (entry_px / mark_px) - 1.0
        net = gross - float(cfg.short_fixed_cost) - float(cfg.short_borrow_per_bday) * float(max(0, age_bdays))
    else:
        gross = (mark_px / entry_px) - 1.0
        net = gross - float(cfg.long_fixed_cost)
    return float(gross), float(net)


def _load_positions(path: Path) -> pd.DataFrame:
    df = _read_csv_if_exists(path)
    if df.empty:
        return pd.DataFrame(
            columns=[
                "position_id",
                "ticker",
                "side",
                "entry_ts",
                "entry_date",
                "entry_hhmm",
                "entry_price",
                "entry_score",
                "size_usd",
                "sector",
                "peak_redd",
                "last_redd",
                "last_gross",
                "last_price",
                "last_score",
                "age_bdays",
                "signal_date",
                "stop_loss",
                "target_exit",
                "recheck_fail_count",
                "status",
                "entry_run_id",
                "last_update_ts",
            ]
        )

    _safe_numeric(
        df,
        [
            "entry_price",
            "entry_score",
            "size_usd",
            "peak_redd",
            "last_redd",
            "last_gross",
            "last_price",
            "last_score",
            "age_bdays",
            "stop_loss",
            "target_exit",
            "recheck_fail_count",
        ],
    )
    return df


def _close_position_row(
    pos: pd.Series,
    asof_dt: pd.Timestamp,
    asof_date: str,
    asof_hhmm: str,
    reason: str,
) -> Dict[str, object]:
    size_usd = float(pd.to_numeric(pos.get("size_usd"), errors="coerce"))
    redd = float(pd.to_numeric(pos.get("last_redd"), errors="coerce"))
    if not np.isfinite(size_usd):
        size_usd = 0.0
    if not np.isfinite(redd):
        redd = 0.0
    pnl_usd = size_usd * redd
    return {
        "position_id": str(pos.get("position_id")),
        "ticker": str(pos.get("ticker")),
        "side": str(pos.get("side")),
        "entry_ts": str(pos.get("entry_ts")),
        "entry_date": str(pos.get("entry_date")),
        "entry_hhmm": str(pos.get("entry_hhmm")),
        "entry_price": float(pd.to_numeric(pos.get("entry_price"), errors="coerce")),
        "entry_score": float(pd.to_numeric(pos.get("entry_score"), errors="coerce")),
        "size_usd": size_usd,
        "exit_ts": asof_dt.isoformat(),
        "exit_date": asof_date,
        "exit_hhmm": asof_hhmm,
        "exit_price": float(pd.to_numeric(pos.get("last_price"), errors="coerce")),
        "exit_reason": str(reason),
        "age_bdays": int(pd.to_numeric(pos.get("age_bdays"), errors="coerce")),
        "gross_ret": float(pd.to_numeric(pos.get("last_gross"), errors="coerce")),
        "redd": redd,
        "pnl_usd": pnl_usd,
        "peak_redd": float(pd.to_numeric(pos.get("peak_redd"), errors="coerce")),
        "exit_run_ts": asof_dt.isoformat(),
    }


def _update_active_positions(
    active_prev: pd.DataFrame,
    candidates: pd.DataFrame,
    asof_dt: pd.Timestamp,
    asof_date: str,
    asof_hhmm: str,
    cfg: StrategyConfig,
) -> Tuple[pd.DataFrame, pd.DataFrame]:
    if active_prev.empty:
        return active_prev.copy(), pd.DataFrame()

    market = candidates.drop_duplicates(subset=["ticker", "side"], keep="last").copy()
    market["_k"] = market["ticker"].astype(str) + "|" + market["side"].astype(str)
    market_map = {k: r for k, r in market.set_index("_k").iterrows()}

    kept_rows: List[Dict[str, object]] = []
    exits: List[Dict[str, object]] = []

    for _, pos in active_prev.iterrows():
        ticker = str(pos.get("ticker"))
        side = str(pos.get("side"))
        k = f"{ticker}|{side}"

        m = market_map.get(k)
        spot = np.nan
        score_now = float(pd.to_numeric(pos.get("last_score"), errors="coerce"))
        cand_pass = np.nan
        if m is not None:
            spot = pd.to_numeric(m.get("mark_price"), errors="coerce")
            score_now = float(pd.to_numeric(m.get("side_score"), errors="coerce")) if np.isfinite(pd.to_numeric(m.get("side_score"), errors="coerce")) else score_now
            cand_pass = pd.to_numeric(m.get("candidate_pass"), errors="coerce")

        entry_date = pd.to_datetime(pos.get("entry_date"), errors="coerce")
        age = _bday_age(entry_date, pd.to_datetime(asof_date))

        entry_px = float(pd.to_numeric(pos.get("entry_price"), errors="coerce"))
        gross, redd = _calc_redd(entry_px=entry_px, mark_px=float(spot), side=side, age_bdays=age, cfg=cfg)
        peak_redd = float(pd.to_numeric(pos.get("peak_redd"), errors="coerce"))
        if np.isfinite(redd):
            peak_redd = max(peak_redd if np.isfinite(peak_redd) else redd, redd)

        pos_u = pos.to_dict()
        pos_u["age_bdays"] = int(age)
        pos_u["last_update_ts"] = asof_dt.isoformat()
        pos_u["last_score"] = float(score_now) if np.isfinite(score_now) else np.nan
        pos_u["last_price"] = float(spot) if np.isfinite(spot) else np.nan
        pos_u["last_gross"] = float(gross) if np.isfinite(gross) else np.nan
        pos_u["last_redd"] = float(redd) if np.isfinite(redd) else np.nan
        pos_u["peak_redd"] = float(peak_redd) if np.isfinite(peak_redd) else np.nan
        if str(pos_u.get("sector", "")).strip() == "" and m is not None:
            pos_u["sector"] = _norm_sector(m.get("sector"))
        
        # Preserve original stop/target if available, or update from market if needed
        stop_loss = float(pd.to_numeric(pos.get("stop_loss"), errors="coerce"))
        target_exit = float(pd.to_numeric(pos.get("target_exit"), errors="coerce"))
        if m is not None:
            m_stop = pd.to_numeric(m.get("stop_zone"), errors="coerce")
            m_target = pd.to_numeric(m.get("target_zone"), errors="coerce")
            if not np.isfinite(stop_loss) and np.isfinite(m_stop):
                stop_loss = float(m_stop)
            if not np.isfinite(target_exit) and np.isfinite(m_target):
                target_exit = float(m_target)
        if np.isfinite(entry_px):
            if side.upper() == "LONG":
                if np.isfinite(stop_loss) and np.isfinite(target_exit) and stop_loss > entry_px and target_exit < entry_px:
                    stop_loss, target_exit = target_exit, stop_loss
                if np.isfinite(stop_loss) and stop_loss >= entry_px:
                    stop_loss = np.nan
                if np.isfinite(target_exit) and target_exit <= entry_px:
                    target_exit = np.nan
            else:
                if np.isfinite(stop_loss) and np.isfinite(target_exit) and stop_loss < entry_px and target_exit > entry_px:
                    stop_loss, target_exit = target_exit, stop_loss
                if np.isfinite(stop_loss) and stop_loss <= entry_px:
                    stop_loss = np.nan
                if np.isfinite(target_exit) and target_exit >= entry_px:
                    target_exit = np.nan
        pos_u["stop_loss"] = float(stop_loss) if np.isfinite(stop_loss) else np.nan
        pos_u["target_exit"] = float(target_exit) if np.isfinite(target_exit) else np.nan

        fail_count_prev = int(pd.to_numeric(pos.get("recheck_fail_count"), errors="coerce")) if np.isfinite(pd.to_numeric(pos.get("recheck_fail_count"), errors="coerce")) else 0
        if np.isfinite(cand_pass):
            fail_count = 0 if int(cand_pass) == 1 else fail_count_prev + 1
        else:
            fail_count = fail_count_prev
        pos_u["recheck_fail_count"] = int(fail_count)

        exit_reason = None
        if cfg.stop_exit_enabled and np.isfinite(spot) and np.isfinite(stop_loss):
            if side.upper() == "LONG" and float(spot) <= float(stop_loss):
                exit_reason = "stop_loss_hit"
            elif side.upper() == "SHORT" and float(spot) >= float(stop_loss):
                exit_reason = "stop_loss_hit"
        elif cfg.target_exit_enabled and np.isfinite(spot) and np.isfinite(target_exit):
            if side.upper() == "LONG" and float(spot) >= float(target_exit):
                exit_reason = "target_hit"
            elif side.upper() == "SHORT" and float(spot) <= float(target_exit):
                exit_reason = "target_hit"
        elif (
            cfg.soft_recheck_exit_enabled
            and age >= int(cfg.soft_recheck_min_hold_bdays)
            and int(fail_count) >= int(cfg.soft_recheck_fail_windows)
            and np.isfinite(redd)
            and redd < 0
        ):
            exit_reason = "soft_recheck_fail_negative"
        elif cfg.day5_kill_enabled and age >= int(cfg.day5_kill_bdays) and np.isfinite(redd) and redd < 0:
            exit_reason = "kill_day5_redd_negative"
        elif age >= int(cfg.max_hold_bdays):
            exit_reason = "time_stop_20"
        elif (
            age >= int(cfg.trailing_min_hold_bdays)
            and np.isfinite(redd)
            and np.isfinite(peak_redd)
            and redd <= peak_redd - float(cfg.trailing_dd)
        ):
            exit_reason = "peak_reversal"

        if exit_reason is not None:
            exits.append(_close_position_row(pd.Series(pos_u), asof_dt, asof_date, asof_hhmm, exit_reason))
        else:
            kept_rows.append(pos_u)

    return pd.DataFrame(kept_rows), pd.DataFrame(exits)


def _best_replaceable_position(active_df: pd.DataFrame, cfg: StrategyConfig) -> Optional[pd.Series]:
    if active_df.empty:
        return None
    d = active_df.copy()
    d = d[pd.to_numeric(d.get("age_bdays"), errors="coerce").fillna(0).astype(int) >= int(cfg.replace_min_hold_bdays)]
    if d.empty:
        return None
    d["_score"] = pd.to_numeric(d.get("last_score"), errors="coerce").fillna(pd.to_numeric(d.get("entry_score"), errors="coerce")).fillna(0.0)
    d = d.sort_values(["_score", "age_bdays"], ascending=[True, False])
    return d.iloc[0]


def _open_position(
    row: pd.Series,
    asof_dt: pd.Timestamp,
    asof_date: str,
    asof_hhmm: str,
    run_id: str,
    cfg: StrategyConfig,
) -> Dict[str, object]:
    pos_id = f"{row['ticker']}|{row['side']}|{asof_date}|{asof_hhmm}|{run_id[-6:]}"
    entry_px = float(pd.to_numeric(row.get("mark_price"), errors="coerce"))
    return {
        "position_id": pos_id,
        "ticker": str(row["ticker"]),
        "side": str(row["side"]),
        "entry_ts": asof_dt.isoformat(),
        "entry_date": asof_date,
        "entry_hhmm": asof_hhmm,
        "entry_price": entry_px,
        "entry_score": float(pd.to_numeric(row.get("side_score"), errors="coerce")),
        "size_usd": float(cfg.slot_size_usd),
        "sector": _norm_sector(row.get("sector")),
        "peak_redd": 0.0,
        "last_redd": 0.0,
        "last_gross": 0.0,
        "last_price": entry_px,
        "last_score": float(pd.to_numeric(row.get("side_score"), errors="coerce")),
        "age_bdays": 0,
        "signal_date": str(row.get("signal_date", "")),
        "stop_loss": float(pd.to_numeric(row.get("stop_zone"), errors="coerce")),
        "target_exit": float(pd.to_numeric(row.get("target_zone"), errors="coerce")),
        "recheck_fail_count": 0,
        "status": "OPEN",
        "entry_run_id": run_id,
        "last_update_ts": asof_dt.isoformat(),
    }


def _execute_entries(
    active_df: pd.DataFrame,
    candidates: pd.DataFrame,
    asof_dt: pd.Timestamp,
    asof_date: str,
    asof_hhmm: str,
    run_id: str,
    cfg: StrategyConfig,
    sector_entries_today: Optional[Dict[str, int]] = None,
) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    confirmed = candidates[candidates["signal_state"].eq("CONFIRMED")].copy()
    confirmed = confirmed.sort_values("side_score", ascending=False)

    entries: List[Dict[str, object]] = []
    exits_extra: List[Dict[str, object]] = []

    active = active_df.copy()
    if active.empty:
        active = _load_positions(Path("/dev/null"))  # returns empty schema
    if "sector" not in active.columns:
        active["sector"] = ""

    def _active_keys(df: pd.DataFrame) -> set:
        if df.empty:
            return set()
        return set((df["ticker"].astype(str) + "|" + df["side"].astype(str)).tolist())

    def _score_value(row: pd.Series) -> float:
        s = float(pd.to_numeric(row.get("last_score"), errors="coerce"))
        if not np.isfinite(s):
            s = float(pd.to_numeric(row.get("entry_score"), errors="coerce"))
        return s if np.isfinite(s) else 0.0

    def _sector_cap_applies(side_val: str) -> bool:
        if not bool(cfg.sector_cap_enabled):
            return False
        if bool(cfg.sector_cap_long_only):
            return str(side_val).upper() == "LONG"
        return str(side_val).upper() in {"LONG", "SHORT"}

    new_entries_by_sector: Dict[str, int] = {}
    today_sector_counts = sector_entries_today or {}

    for _, cand in confirmed.iterrows():
        side = str(cand.get("side"))
        ticker = str(cand.get("ticker"))
        cand_score = float(pd.to_numeric(cand.get("side_score"), errors="coerce"))
        cand_sector = _norm_sector(cand.get("sector"))
        entry_reason = "confirmed_2x_15m"

        if not _allowed_side(side, cfg.execution_mode):
            continue

        if not np.isfinite(pd.to_numeric(cand.get("mark_price"), errors="coerce")):
            continue

        keys = _active_keys(active)
        if f"{ticker}|{side}" in keys:
            continue

        # Side-flip handling.
        opp_side = "SHORT" if side == "LONG" else "LONG"
        opp = active[(active["ticker"].astype(str) == ticker) & (active["side"].astype(str) == opp_side)].copy()
        if not opp.empty:
            opp_row = opp.iloc[0]
            opp_score = float(pd.to_numeric(opp_row.get("last_score"), errors="coerce"))
            opp_age = int(pd.to_numeric(opp_row.get("age_bdays"), errors="coerce"))
            if cfg.allow_side_flip and opp_age >= int(cfg.replace_min_hold_bdays) and cand_score >= opp_score + float(cfg.replace_margin):
                exits_extra.append(_close_position_row(opp_row, asof_dt, asof_date, asof_hhmm, "side_flip"))
                active = active[~((active["ticker"].astype(str) == ticker) & (active["side"].astype(str) == opp_side))].copy()
            else:
                continue

        if _sector_cap_applies(side):
            if cand_sector == "":
                if str(cfg.sector_unknown_policy or "allow").strip().lower() == "block":
                    continue
            else:
                sector_scope = active[active["side"].astype(str).str.upper() == str(side).upper()].copy()
                sector_scope = sector_scope[sector_scope.get("sector", pd.Series(dtype=object)).map(_norm_sector) == cand_sector].copy()
                if len(sector_scope) >= int(cfg.sector_cap_max_open_per_sector):
                    replaceable = sector_scope[
                        pd.to_numeric(sector_scope.get("age_bdays"), errors="coerce").fillna(0).astype(int)
                        >= int(cfg.replace_min_hold_bdays)
                    ].copy()
                    if replaceable.empty:
                        continue
                    replaceable["_score"] = replaceable.apply(_score_value, axis=1)
                    weakest_sector = replaceable.sort_values(["_score", "age_bdays"], ascending=[True, False]).iloc[0]
                    weakest_score = float(weakest_sector.get("_score", 0.0))
                    if cand_score >= weakest_score + float(cfg.sector_cap_replace_margin):
                        exits_extra.append(_close_position_row(weakest_sector, asof_dt, asof_date, asof_hhmm, "sector_cap_upgrade"))
                        active = active[active["position_id"].astype(str) != str(weakest_sector.get("position_id"))].copy()
                        entry_reason = "sector_cap_upgrade"
                    else:
                        continue

                opened_in_sector = int(new_entries_by_sector.get(cand_sector, 0))
                if opened_in_sector >= int(cfg.sector_cap_max_new_per_sector_per_run):
                    continue
                day_cap = int(cfg.sector_cap_max_new_per_sector_per_day)
                if day_cap > 0:
                    already_today = int(today_sector_counts.get(cand_sector, 0))
                    if (already_today + opened_in_sector) >= day_cap:
                        continue

        if len(active) < int(cfg.max_positions):
            entries.append(
                {
                    "ticker": ticker,
                    "side": side,
                    "sector": cand_sector,
                    "entry_ts": asof_dt.isoformat(),
                    "entry_date": asof_date,
                    "entry_hhmm": asof_hhmm,
                    "entry_price": float(pd.to_numeric(cand.get("mark_price"), errors="coerce")),
                    "entry_score": cand_score,
                    "entry_reason": entry_reason,
                    "run_id": run_id,
                }
            )
            active = pd.concat([active, pd.DataFrame([_open_position(cand, asof_dt, asof_date, asof_hhmm, run_id, cfg)])], ignore_index=True)
            if _sector_cap_applies(side) and cand_sector != "":
                new_entries_by_sector[cand_sector] = int(new_entries_by_sector.get(cand_sector, 0)) + 1
            continue

        weakest = _best_replaceable_position(active, cfg)
        if weakest is None:
            continue

        weakest_score = float(pd.to_numeric(weakest.get("last_score"), errors="coerce"))
        if not np.isfinite(weakest_score):
            weakest_score = float(pd.to_numeric(weakest.get("entry_score"), errors="coerce"))

        if cand_score >= weakest_score + float(cfg.replace_margin):
            exits_extra.append(_close_position_row(weakest, asof_dt, asof_date, asof_hhmm, "replace_upgrade"))
            active = active[active["position_id"].astype(str) != str(weakest.get("position_id"))].copy()
            entries.append(
                {
                    "ticker": ticker,
                    "side": side,
                    "sector": cand_sector,
                    "entry_ts": asof_dt.isoformat(),
                    "entry_date": asof_date,
                    "entry_hhmm": asof_hhmm,
                    "entry_price": float(pd.to_numeric(cand.get("mark_price"), errors="coerce")),
                    "entry_score": cand_score,
                    "entry_reason": entry_reason if entry_reason != "confirmed_2x_15m" else "replace_upgrade",
                    "run_id": run_id,
                }
            )
            active = pd.concat([active, pd.DataFrame([_open_position(cand, asof_dt, asof_date, asof_hhmm, run_id, cfg)])], ignore_index=True)
            if _sector_cap_applies(side) and cand_sector != "":
                new_entries_by_sector[cand_sector] = int(new_entries_by_sector.get(cand_sector, 0)) + 1

    return active, pd.DataFrame(entries), pd.DataFrame(exits_extra)


def _ensure_dirs(root: Path) -> Dict[str, Path]:
    dirs = {
        "root": root,
        "state": root / "state",
        "tape": root / "tape",
        "signals": root / "signals",
        "ledger": root / "ledger",
        "reports": root / "reports",
    }
    for p in dirs.values():
        p.mkdir(parents=True, exist_ok=True)
    return dirs


def run_live_once(snapshot_path: Path, output_root: Path, cfg: StrategyConfig, run_id: str = "") -> Dict[str, object]:
    dirs = _ensure_dirs(output_root)
    if not run_id:
        run_id = f"step114_{dt.datetime.now().strftime('%Y%m%d%H%M%S')}"

    raw = _read_snapshot(snapshot_path)
    asof_date, asof_hhmm, asof_dt = _parse_snapshot_dt(raw, fallback_from_name=snapshot_path.name)

    base = _filter_rolling_window(raw, asof_date=asof_date, rolling_bdays=int(cfg.rolling_ticker_window_bdays))
    cands = _compute_components(base, cfg=cfg)
    cands = _apply_step114_overlays(cands, cfg=cfg)

    pending_path = dirs["state"] / "pending_confirmations.csv"
    pending_prev = _read_csv_if_exists(pending_path)
    pending_new, cands = _update_pending(pending_prev=pending_prev, candidates=cands, run_ts=asof_dt, cfg=cfg)

    active_path = dirs["state"] / "active_positions.csv"
    active_prev = _load_positions(active_path)
    active_mid, exits_base = _update_active_positions(
        active_prev=active_prev,
        candidates=cands,
        asof_dt=asof_dt,
        asof_date=asof_date,
        asof_hhmm=asof_hhmm,
        cfg=cfg,
    )
    sector_entries_today = _sector_entry_counts_for_day(
        dirs["ledger"] / "entries.csv",
        asof_date=asof_date,
        long_only=bool(cfg.sector_cap_long_only),
    )

    active_final, entries_df, exits_extra = _execute_entries(
        active_df=active_mid,
        candidates=cands,
        asof_dt=asof_dt,
        asof_date=asof_date,
        asof_hhmm=asof_hhmm,
        run_id=run_id,
        cfg=cfg,
        sector_entries_today=sector_entries_today,
    )

    exits_df = pd.concat([exits_base, exits_extra], ignore_index=True)

    # Persist state.
    atomic_write_csv(pending_new, pending_path, index=False)
    active_final = ensure_columns(active_final, STEP114_ACTIVE_REQUIRED)
    validate_table(active_final, STEP114_ACTIVE_REQUIRED, "step114_active_positions", min_rows=0)
    atomic_write_csv(active_final, active_path, index=False)

    # Persist ledgers.
    if not entries_df.empty:
        _append_csv(dirs["ledger"] / "entries.csv", entries_df)
    if not exits_df.empty:
        _append_csv(dirs["ledger"] / "exits.csv", exits_df)

    # Candidate tape with full enrichment.
    tape_df = cands.copy()
    tape_df["run_id"] = run_id
    tape_df["strategy_version"] = cfg.strategy_version
    tape_df["execution_mode"] = cfg.execution_mode
    tape_df["rolling_ticker_window_bdays"] = int(cfg.rolling_ticker_window_bdays)
    tape_df["max_hold_bdays"] = int(cfg.max_hold_bdays)
    tape_df["confirm_windows"] = int(cfg.confirm_windows)
    _append_csv(dirs["tape"] / "decision_tape.csv", tape_df)

    # Latest signals/actions snapshots.
    latest_cands = dirs["signals"] / "latest_candidates.csv"
    
    # Filter out candidates that we already own to keep the report clean
    if not active_final.empty:
        active_keys = (active_final["ticker"].astype(str) + "|" + active_final["side"].astype(str)).tolist()
        cands = cands[~((cands["ticker"].astype(str) + "|" + cands["side"].astype(str)).isin(active_keys))].copy()

    cands = ensure_columns(cands, STEP114_CANDIDATES_REQUIRED)
    validate_table(cands, STEP114_CANDIDATES_REQUIRED, "step114_candidates", min_rows=0)
    atomic_write_csv(cands, latest_cands, index=False)

    actions_rows = []
    if not entries_df.empty:
        e = entries_df.copy()
        e["action"] = "ENTER"
        actions_rows.append(e)
    if not exits_df.empty:
        x = exits_df.copy()
        x["action"] = "EXIT"
        actions_rows.append(x)

    if actions_rows:
        actions_df = pd.concat(actions_rows, ignore_index=True)
    else:
        actions_df = pd.DataFrame(columns=["action", "ticker", "side"])
    actions_df = ensure_columns(actions_df, STEP114_ACTIONS_REQUIRED)
    validate_table(actions_df, STEP114_ACTIONS_REQUIRED, "step114_actions", min_rows=0)
    atomic_write_csv(actions_df, dirs["signals"] / "latest_actions.csv", index=False)

    summary = {
        "run_id": run_id,
        "strategy_version": cfg.strategy_version,
        "asof_date": asof_date,
        "asof_hhmm": asof_hhmm,
        "asof_ts": asof_dt.isoformat(),
        "snapshot_path": str(snapshot_path),
        "execution_mode": cfg.execution_mode,
        "candidates_total": int(len(cands)),
        "signals_long": int((cands["side"] == "LONG").sum()),
        "signals_short": int((cands["side"] == "SHORT").sum()),
        "confirmed_total": int((cands["signal_state"] == "CONFIRMED").sum()),
        "confirmed_long": int(((cands["signal_state"] == "CONFIRMED") & (cands["side"] == "LONG")).sum()),
        "confirmed_short": int(((cands["signal_state"] == "CONFIRMED") & (cands["side"] == "SHORT")).sum()),
        "entries": int(len(entries_df)),
        "exits": int(len(exits_df)),
        "active_positions": int(len(active_final)),
        "day5_kill_exits": int((exits_df.get("exit_reason", pd.Series(dtype=str)).astype(str) == "kill_day5_redd_negative").sum()),
        "stop_exits": int((exits_df.get("exit_reason", pd.Series(dtype=str)).astype(str) == "stop_loss_hit").sum()),
        "target_exits": int((exits_df.get("exit_reason", pd.Series(dtype=str)).astype(str) == "target_hit").sum()),
        "soft_recheck_exits": int((exits_df.get("exit_reason", pd.Series(dtype=str)).astype(str) == "soft_recheck_fail_negative").sum()),
    }

    summary_df = pd.DataFrame([summary])
    _append_csv(dirs["ledger"] / "run_summary.csv", summary_df)
    atomic_write_json(summary, dirs["reports"] / "latest_summary.json", indent=2)

    return summary


def _collect_replay_files(glob_expr: str) -> List[Path]:
    files = [Path(p) for p in sorted(Path().glob(glob_expr))]
    if not files:
        return []

    def _key(p: Path) -> Tuple[str, str, str]:
        m = re.search(r"(\d{4}-\d{2}-\d{2})_(\d{4})", p.name)
        if m:
            return (m.group(1), m.group(2), p.name)
        return ("", "", p.name)

    return sorted(files, key=_key)


def _summarize_replay_mode(mode_root: Path, mode: str) -> Dict[str, object]:
    exits = _read_csv_if_exists(mode_root / "ledger" / "exits.csv")
    entries = _read_csv_if_exists(mode_root / "ledger" / "entries.csv")
    runs = _read_csv_if_exists(mode_root / "ledger" / "run_summary.csv")

    if exits.empty:
        return {
            "execution_mode": mode,
            "trades": 0,
            "win_rate": np.nan,
            "mean_redd": np.nan,
            "median_redd": np.nan,
            "mean_hold_bdays": np.nan,
            "total_pnl_usd": 0.0,
            "entries": int(len(entries)),
            "runs": int(len(runs)),
        }

    _safe_numeric(exits, ["redd", "pnl_usd", "age_bdays"])
    return {
        "execution_mode": mode,
        "trades": int(len(exits)),
        "win_rate": float((exits["redd"] > 0).mean()),
        "mean_redd": float(exits["redd"].mean()),
        "median_redd": float(exits["redd"].median()),
        "mean_hold_bdays": float(exits["age_bdays"].mean()),
        "total_pnl_usd": float(exits["pnl_usd"].sum()),
        "entries": int(len(entries)),
        "runs": int(len(runs)),
    }


def run_replay_matrix(args: argparse.Namespace, cfg: StrategyConfig) -> int:
    files = _collect_replay_files(args.replay_glob)
    if not files:
        print(f"[step114] no replay files for glob: {args.replay_glob}")
        return 2

    modes = [m.strip().upper() for m in str(args.replay_modes).split(",") if m.strip()]
    out_rows: List[Dict[str, object]] = []

    replay_root = Path(args.output_root) / "replay"
    replay_root.mkdir(parents=True, exist_ok=True)

    for mode in modes:
        mode_root = replay_root / mode.lower()
        if mode_root.exists():
            # Non-destructive: only clear step114 replay generated files.
            for p in sorted(mode_root.rglob("*.csv")):
                p.unlink(missing_ok=True)
            for p in sorted(mode_root.rglob("*.json")):
                p.unlink(missing_ok=True)

        cfg_mode = copy.deepcopy(cfg)
        cfg_mode.execution_mode = mode

        print(f"[step114] replay mode={mode} files={len(files)}")
        for i, fp in enumerate(files, start=1):
            run_id = f"step114_replay_{mode}_{i:05d}"
            run_live_once(snapshot_path=fp, output_root=mode_root, cfg=cfg_mode, run_id=run_id)

        mode_summary = _summarize_replay_mode(mode_root=mode_root, mode=mode)
        out_rows.append(mode_summary)

    replay_summary = pd.DataFrame(out_rows)
    replay_summary_path = replay_root / "replay_summary.csv"
    atomic_write_csv(replay_summary, replay_summary_path, index=False)
    print(f"[step114] replay summary: {replay_summary_path}")
    return 0


def _build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Step114 dual-side sniper engine")
    p.add_argument("--mode", choices=["live", "replay"], default="live")
    p.add_argument("--snapshot-file", default=str(DEFAULT_SNAPSHOT), help="Step99 snapshot (CSV/parquet)")
    p.add_argument("--config-file", default=str(DEFAULT_CONFIG), help="JSON config path")
    p.add_argument("--output-root", default=str(DEFAULT_OUTPUT), help="Output root for state/tape/ledgers")

    p.add_argument("--execution-mode", default="", choices=["", "LONG_ONLY", "SHORT_ONLY", "BOTH"])
    p.add_argument("--rolling-window", type=int, default=None)
    p.add_argument("--max-hold", type=int, default=None)
    p.add_argument("--confirm-windows", type=int, default=None)
    p.add_argument("--macro-guard-mode", default="", choices=["", "OFF", "A", "B"], help="Step114 macro guard mode override.")
    p.add_argument("--sector-cap-max-open-per-sector", type=int, default=None, help="Override max open positions per sector.")
    p.add_argument("--sector-cap-max-new-per-sector-per-run", type=int, default=None, help="Override max new entries per sector for this run.")
    p.add_argument("--sector-cap-max-new-per-sector-per-day", type=int, default=None, help="Override max new entries per sector for the trade date.")
    p.add_argument("--disable-sector-cap", action="store_true", help="Disable sector-cap overlays for this run.")
    p.add_argument("--enable-sector-cap", action="store_true", help="Enable sector-cap overlays for this run.")
    p.add_argument(
        "--trust-step99",
        action="store_true",
        help="Bypass Step114 hard gates when Step99 marks TRADE_NOW and side matches intended direction (testing only).",
    )

    p.add_argument("--replay-glob", default="HoneyDew/data/gates/step99/*/snap_*.parquet")
    p.add_argument("--replay-modes", default="BOTH")
    return p


def main() -> int:
    args = _build_arg_parser().parse_args()
    cfg = _load_config(Path(args.config_file))
    cfg = _override_config(cfg, args)

    # Persist a run config snapshot for auditability.
    out_root = Path(args.output_root)
    _ensure_dirs(out_root)
    (out_root / "reports" / "config_active.json").write_text(json.dumps(asdict(cfg), indent=2), encoding="utf-8")

    if args.mode == "replay":
        return run_replay_matrix(args=args, cfg=cfg)

    summary = run_live_once(
        snapshot_path=Path(args.snapshot_file),
        output_root=out_root,
        cfg=cfg,
    )

    print("[step114] run complete")
    for k in [
        "run_id",
        "asof_date",
        "asof_hhmm",
        "execution_mode",
        "candidates_total",
        "confirmed_total",
        "entries",
        "exits",
        "active_positions",
        "day5_kill_exits",
        "stop_exits",
        "target_exits",
        "soft_recheck_exits",
    ]:
        print(f"[step114] {k}: {summary.get(k)}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
