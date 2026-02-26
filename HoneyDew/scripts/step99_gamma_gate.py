#!/usr/bin/env python3
"""HoneyDew Step 99 - Intraday Trade Gate + Decision Matrix.

Fuses:
- Step5B rolling candidates
- Step98 intraday options topology features
- Intraday OHLCV context

Outputs:
- HoneyDew/data/gates/step99/<YYYY-MM-DD>/snap_<HHMM>.parquet
- HoneyDew/data/gates/step99/<YYYY-MM-DD>/ready_<HHMM>.parquet
- HoneyDew/data/gates/step99/<YYYY-MM-DD>/tape_<YYYY-MM-DD>_parts/part_*.parquet (append-only parts)
- HoneyDew/data/gates/step99/<YYYY-MM-DD>/tape_<YYYY-MM-DD>.parquet (latest snapshot view)
- HoneyDew/data/gates/step99/latest_snap.parquet
- HoneyDew/data/gates/step99/latest_ready.parquet
- HoneyDew/data/outputs/step99_latest.csv (optional, when DISABLE_LATEST_VIEWS=0)
- HoneyDew/data/outputs/step99_<YYYY-MM-DD>_<HHMM>.csv (optional, when DISABLE_LATEST_VIEWS=0)
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

try:
    from utilities.data_access.ohlcv_intraday import get_ohlcv_intraday_15m
except Exception:
    get_ohlcv_intraday_15m = None

from hd_pipeline import (
    STEP98_FEATURES_REQUIRED,
    STEP99_SNAPSHOT_REQUIRED,
    atomic_write_csv,
    atomic_write_parquet,
    parquet_columns,
    validate_table,
)


ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"

SIGNALS_DIR = DATA_DIR / "signals"
FEATURES_ROOT = DATA_DIR / "processed" / "options_features" / "alphavantage"
GATES_ROOT = DATA_DIR / "gates" / "step99"
OUTPUTS_DIR = DATA_DIR / "outputs"
INTRADAY_ROOT = ROOT_DIR / "market_data" / "raw" / "ohlcv_intraday"
SCHEMA_VERSION = "step99.v2"
SOURCE_PROVIDER = "alphavantage"
AUTO_FILE_FALLBACK_DAYS = 7

_FEATURE_RE = re.compile(r"^features_(\d{4}-\d{2}-\d{2})_(\d{4})\.(parquet|csv)$")


def _asof_date(value: str) -> str:
    if str(value).lower() == "today":
        return dt.date.today().isoformat()
    return dt.date.fromisoformat(str(value)).isoformat()


def _clip(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    if not np.isfinite(x):
        return 0.0
    return float(max(lo, min(hi, x)))


def _read_df(path: Path) -> pd.DataFrame:
    if path.suffix.lower() == ".parquet":
        return pd.read_parquet(path)
    if path.suffix.lower() == ".csv":
        return pd.read_csv(path)
    raise ValueError(f"unsupported file type: {path}")


def _parse_hhmm(path: Path) -> Optional[str]:
    m = _FEATURE_RE.match(path.name)
    if not m:
        return None
    return str(m.group(2))


def _discover_features(asof_date: str, asof_hhmm: str, explicit: str) -> Path:
    if explicit and str(explicit).lower() != "auto":
        p = Path(explicit)
        if not p.exists():
            raise FileNotFoundError(f"features snapshot not found: {p}")
        return p

    day_dir = FEATURES_ROOT / asof_date
    if not day_dir.exists():
        raise FileNotFoundError(f"features day folder not found: {day_dir}")

    cands: List[Path] = []
    for p in day_dir.iterdir():
        if p.is_file() and _FEATURE_RE.match(p.name):
            cands.append(p)
    if not cands:
        raise FileNotFoundError(f"no feature snapshots found under: {day_dir}")

    if asof_hhmm != "auto":
        exact = [p for p in cands if _parse_hhmm(p) == asof_hhmm]
        if not exact:
            raise FileNotFoundError(f"features HHMM={asof_hhmm} not found under: {day_dir}")
        return sorted(exact)[-1]

    return sorted(cands)[-1]


def _discover_intraday(asof_date: str, interval: str, explicit: str, args=None) -> Optional[Path]:
    if explicit and str(explicit).lower() != "auto":
        p = Path(explicit)
        if not p.exists():
            raise FileNotFoundError(f"intraday file not found: {p}")
        return p

    # Determine provider(s)
    prov = str(explicit).lower() if explicit not in ["", "auto"] else str(getattr(args, "intraday_provider", "auto")).lower()
    provs = ["alphavantage"]
    if prov not in {"", "auto", "alphavantage"}:
        print(f"[step99] intraday-provider={prov} unsupported for 15m; forcing alphavantage")
    for pv in provs:
        day = INTRADAY_ROOT / pv / asof_date
        if not day.exists():
            continue
        cands = [
            day / f"ohlcv_{interval}.parquet",
            day / f"ohlcv_{interval.replace('m', 'min')}.parquet",
            day / "ohlcv_15m.parquet",
            day / "ohlcv_15min.parquet",
        ]
        for p in cands:
            if p.exists():
                return p
    return None


def _asof_end_ts(asof_date: str, hhmm: str) -> pd.Timestamp:
    hhmm_txt = str(hhmm or "").strip().zfill(4)
    try:
        d = dt.date.fromisoformat(asof_date)
    except Exception:
        d = dt.date.today()
    if re.match(r"^\d{4}$", hhmm_txt):
        try:
            h = int(hhmm_txt[:2])
            m = int(hhmm_txt[2:])
            return pd.Timestamp(dt.datetime.combine(d, dt.time(hour=h, minute=m)))
        except Exception:
            pass
    return pd.Timestamp(dt.datetime.combine(d, dt.time(23, 59)))


def _allow_auto_file_fallback(asof_date: str, max_days: int = AUTO_FILE_FALLBACK_DAYS) -> bool:
    try:
        d = dt.date.fromisoformat(asof_date)
    except Exception:
        return False
    delta_days = (dt.date.today() - d).days
    return 0 <= int(delta_days) <= int(max_days)


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None:
        return float(default)
    try:
        return float(str(raw).strip())
    except Exception:
        return float(default)


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return int(default)
    try:
        return int(str(raw).strip())
    except Exception:
        return int(default)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return bool(default)
    return str(raw).strip().lower() in {"1", "true", "yes", "y", "on"}


def _coverage_ok(coverage: float, missing_count: int, min_coverage: float, max_missing: int) -> bool:
    if missing_count <= int(max_missing):
        return True
    return float(coverage) >= float(min_coverage)


def _pick_first(df: pd.DataFrame, names: List[str]) -> Optional[str]:
    for n in names:
        if n in df.columns:
            return n
    return None


def _load_intraday_context_df(df: pd.DataFrame, bars: int, deadzone: float = 0.20) -> pd.DataFrame:
    cols = ["ticker", "px_last", "vwap_last", "trend_state", "trend_slope", "trend_slope_z"]
    if df is None or df.empty or "ticker" not in df.columns:
        return pd.DataFrame(columns=cols)

    ts_col = _pick_first(df, ["ts", "timestamp", "datetime", "date"])
    close_col = _pick_first(df, ["close", "Close"])
    vwap_col = _pick_first(df, ["vwap", "VWAP"])
    if ts_col is None or close_col is None:
        return pd.DataFrame(columns=cols)

    d = df.copy()
    d["ticker"] = d["ticker"].astype(str).str.upper().str.strip()
    d["ts"] = pd.to_datetime(d[ts_col], errors="coerce")
    d["close"] = pd.to_numeric(d[close_col], errors="coerce")
    d["vwap"] = pd.to_numeric(d[vwap_col], errors="coerce") if vwap_col else np.nan
    d = d.dropna(subset=["ticker", "ts", "close"])

    rows: List[Dict[str, object]] = []
    for ticker, g in d.groupby("ticker"):
        g = g.sort_values("ts")
        tail = g.tail(max(3, int(bars)))
        y = tail["close"].to_numpy(dtype=float)
        if len(y) < 3 or not np.isfinite(y).all():
            slope = 0.0
            slope_z = 0.0
            state = "FLAT"
            px_last = float(y[-1]) if len(y) else np.nan
            vwap_last = np.nan
        else:
            px_last = float(y[-1])
            vwap_last = float(pd.to_numeric(tail["vwap"], errors="coerce").iloc[-1]) if "vwap" in tail.columns else np.nan
            if not np.isfinite(vwap_last):
                vwap_last = float(np.nanmean(y))
            # Slope Z calculation (log returns)
            y_log = np.log(np.maximum(y,1e-9))
            x = np.arange(len(y_log),dtype=float)
            slope = float(np.polyfit(x,y_log,1)[0])
            rets = np.diff(y_log)
            denom = float(np.nanstd(rets)) if np.nanstd(rets) > 0 else 1e-9
            slope_z = float(slope / denom)
            dz = float(deadzone)
            if slope_z > dz and px_last >= vwap_last:
                state="UP"
            elif slope_z < -dz and px_last <= vwap_last:
                state="DOWN"
            else:
                state="FLAT"

        if not np.isfinite(vwap_last):
            vwap_last = float(np.nanmean(y)) if len(y) else np.nan

        rows.append(
            {
                "ticker": ticker,
                "px_last": px_last,
                "vwap_last": vwap_last,
                "trend_state": state,
                "trend_slope": slope,
                "trend_slope_z": slope_z,
            }
        )

    return pd.DataFrame(rows)


def _load_intraday_context(path: Optional[Path], bars: int, deadzone: float = 0.20) -> pd.DataFrame:
    cols = ["ticker", "px_last", "vwap_last", "trend_state", "trend_slope", "trend_slope_z"]
    if path is None or not path.exists():
        return pd.DataFrame(columns=cols)
    df = _read_df(path)
    return _load_intraday_context_df(df, bars=bars, deadzone=deadzone)


def _load_intraday_context_db(
    tickers: List[str],
    asof_date: str,
    asof_hhmm: str,
    bars: int,
    deadzone: float = 0.20,
) -> pd.DataFrame:
    cols = ["ticker", "px_last", "vwap_last", "trend_state", "trend_slope", "trend_slope_z"]
    if get_ohlcv_intraday_15m is None:
        return pd.DataFrame(columns=cols)
    req = sorted({str(t).upper().strip() for t in tickers if str(t).strip()})
    if not req:
        return pd.DataFrame(columns=cols)

    start_ts = pd.Timestamp(dt.datetime.combine(dt.date.fromisoformat(asof_date), dt.time(0, 0)))
    end_ts = _asof_end_ts(asof_date, asof_hhmm)
    raw = get_ohlcv_intraday_15m(
        tickers=req,
        start_ts=start_ts,
        end_ts=end_ts,
    )
    return _load_intraday_context_df(raw, bars=bars, deadzone=deadzone)


def _col_num(df: pd.DataFrame, name: str, default: float = 0.0) -> pd.Series:
    if name in df.columns:
        return pd.to_numeric(df[name], errors="coerce").fillna(default)
    return pd.Series([default] * len(df), index=df.index, dtype=float)


def _recent_feature_dates(root: Path, asof_date: str, lookback_days: int) -> List[str]:
    if not root.exists():
        return []
    dates = []
    for d in root.iterdir():
        if not d.is_dir():
            continue
        if re.match(r"^\d{4}-\d{2}-\d{2}$", d.name):
            dates.append(d.name)
    dates = sorted([d for d in dates if d <= asof_date])
    if not dates:
        return []
    return dates[-int(lookback_days):]


def _load_flow_history(
    root: Path, asof_date: str, lookback_days: int, flow_col: str
) -> Dict[str, Tuple[float, float]]:
    stats: Dict[str, Tuple[float, float]] = {}
    for d in _recent_feature_dates(root, asof_date, lookback_days):
        day_dir = root / d
        parts_dir = day_dir / f"tape_{d}_parts"
        sources: List[Path] = []
        if parts_dir.exists():
            sources.extend(sorted(parts_dir.glob("part_*.parquet")))
        else:
            tape = day_dir / f"tape_{d}.parquet"
            if tape.exists():
                sources.append(tape)

        if not sources:
            continue

        for src in sources:
            try:
                df = pd.read_parquet(src, columns=["ticker", flow_col])
            except Exception:
                try:
                    df = pd.read_parquet(src)
                except Exception:
                    continue
            if df.empty or "ticker" not in df.columns or flow_col not in df.columns:
                continue
            df["ticker"] = df["ticker"].astype(str).str.upper().str.strip()
            df[flow_col] = pd.to_numeric(df[flow_col], errors="coerce")
            df = df[df[flow_col].notna()]
            if df.empty:
                continue
            for t, g in df.groupby("ticker"):
                vals = g[flow_col].to_numpy(dtype=float)
                if len(vals) == 0:
                    continue
                if t in stats:
                    prev = stats[t]
                    vals = np.concatenate([np.array([prev[0]]), vals])
                med = float(np.nanmedian(vals))
                mad = float(np.nanmedian(np.abs(vals - med)))
                stats[t] = (med, mad)
    return stats


def _load_step5b(path: Path, asof_date: Optional[str] = None, lookback_bdays: int = 0) -> pd.DataFrame:
    cols = parquet_columns(path)
    read_cols: List[str] = []
    if cols:
        date_col = "signal_date" if "signal_date" in cols else ("asof_date" if "asof_date" in cols else None)
        if date_col is None:
            raise ValueError("Step5B history missing signal_date/asof_date")
        # Keep directional + regime metadata for Step114 alignment downstream
        read_cols = [
            c
            for c in [
                "ticker",
                date_col,
                "entry_signal",
                "watch_signal",
                "action_tier",
                "watch_score",
                "entry_direction",
                "watch_direction",
                "entry_regime",
                "lane",
                "range_pct",
                "vwap_unpinned",
                "vol_expansion",
                "latent_ok",
                "vwap_dist_pct",
                "accept_long",
                "accept_short",
            ]
            if c in cols
        ]
        df = pd.read_parquet(path, columns=read_cols)
    else:
        df = pd.read_parquet(path)
        date_col = "signal_date" if "signal_date" in df.columns else ("asof_date" if "asof_date" in df.columns else None)

    if "ticker" not in df.columns:
        raise ValueError("Step5B history missing ticker column")
    df["ticker"] = df["ticker"].astype(str).str.upper().str.strip()

    if date_col is None:
        raise ValueError("Step5B history missing signal_date/asof_date")

    df["signal_date"] = pd.to_datetime(df[date_col], errors="coerce").dt.date
    df = df[df["signal_date"].notna()]

    if cols and asof_date and int(lookback_bdays or 0) > 0 and date_col in cols and read_cols:
        asof_d = dt.date.fromisoformat(asof_date)
        dates = sorted({d for d in df["signal_date"].tolist() if d and d <= asof_d})
        if dates:
            keep = dates[-int(lookback_bdays):]
            min_keep = min(keep)
            try:
                pushed = pd.read_parquet(
                    path,
                    columns=read_cols,
                    filters=[
                        (date_col, ">=", pd.Timestamp(min_keep)),
                        (date_col, "<=", pd.Timestamp(asof_d)),
                    ],
                )
                pushed["signal_date"] = pd.to_datetime(pushed[date_col], errors="coerce").dt.date
                pushed = pushed[pushed["signal_date"].notna()]
                if not pushed.empty:
                    df = pushed
            except Exception:
                pass

    return df


def _rolling_candidates(
    step5b: pd.DataFrame,
    asof_date: str,
    lookback_bdays: int,
    min_action_tier: int,
    min_watch_score: Optional[float],
    top_n: int,
    no_lookback_trim: bool = False,
    no_topn: bool = False,
) -> pd.DataFrame:
    df = step5b.copy()
    asof_d = dt.date.fromisoformat(asof_date)

    df = df[df["signal_date"] <= asof_d]
    if df.empty:
        return df

    if not bool(no_lookback_trim):
        dates = sorted({d for d in df["signal_date"].tolist() if d is not None})
        keep = set(dates[-int(lookback_bdays):]) if dates else set()
        df = df[df["signal_date"].isin(keep)]

    df = df[(_col_num(df, "entry_signal", 0.0) == 1.0) | (_col_num(df, "watch_signal", 0.0) == 1.0)]
    df = df[_col_num(df, "action_tier", -1.0) >= float(min_action_tier)]

    if min_watch_score is not None and "watch_score" in df.columns:
        df = df[pd.to_numeric(df["watch_score"], errors="coerce") >= float(min_watch_score)]

    if df.empty:
        return df

    if "watch_score" not in df.columns:
        df["watch_score"] = np.nan
    df["watch_score"] = pd.to_numeric(df["watch_score"], errors="coerce")

    df["_signal_ts"] = pd.to_datetime(df["signal_date"], errors="coerce")
    df = df.sort_values(["ticker", "_signal_ts", "watch_score"]).drop_duplicates(["ticker"], keep="last")
    df = df.sort_values(["watch_score", "_signal_ts"], ascending=[False, False])
    if not bool(no_topn):
        df = df.head(int(top_n))
    return df.drop(columns=["_signal_ts"], errors="ignore")


def _backfill_candidates(step5b: pd.DataFrame, asof_date: str) -> pd.DataFrame:
    asof_d = dt.date.fromisoformat(asof_date)
    df = step5b.copy()
    df = df[df["signal_date"] == asof_d]
    if df.empty:
        return df

    df = df[(_col_num(df, "entry_signal", 0.0) == 1.0) | (_col_num(df, "watch_signal", 0.0) == 1.0)]
    if df.empty:
        return df

    if "watch_score" not in df.columns:
        df["watch_score"] = np.nan
    df["watch_score"] = pd.to_numeric(df["watch_score"], errors="coerce")
    df["_signal_ts"] = pd.to_datetime(df["signal_date"], errors="coerce")
    df = df.sort_values(["ticker", "_signal_ts", "watch_score"]).drop_duplicates(["ticker"], keep="last")
    return df.drop(columns=["_signal_ts"], errors="ignore")


def _derive_allowed_side(df: pd.DataFrame) -> pd.Series:
    entry_dir = df.get("entry_direction", "").astype(str).str.upper().str.strip()
    watch_dir = df.get("watch_direction", "").astype(str).str.upper().str.strip()
    entry_sig = _col_num(df, "entry_signal", 0.0).fillna(0.0)
    watch_sig = _col_num(df, "watch_signal", 0.0).fillna(0.0)

    allowed = pd.Series([""] * len(df), index=df.index, dtype=object)
    use_entry = (entry_sig >= 1.0) & entry_dir.isin(["LONG", "SHORT", "BOTH"])
    allowed = allowed.mask(use_entry, entry_dir)

    # Fallback to watch direction when entry direction is SKIP/empty
    watch_long = watch_dir.str.contains("LONG", na=False)
    watch_short = watch_dir.str.contains("SHORT", na=False)
    watch_allowed = np.where(watch_long, "LONG", np.where(watch_short, "SHORT", ""))
    use_watch = (allowed == "") & (watch_sig >= 1.0)
    allowed = allowed.mask(use_watch, watch_allowed)
    return allowed


def _load_universe_file(path: Path, asof_date: str) -> pd.DataFrame:
    if not path.exists():
        raise FileNotFoundError(f"universe file not found: {path}")
    df = _read_df(path)
    if "ticker" not in df.columns:
        raise ValueError("universe file missing ticker column")
    df["ticker"] = df["ticker"].astype(str).str.upper().str.strip()

    if "signal_date" in df.columns:
        df["signal_date"] = pd.to_datetime(df["signal_date"], errors="coerce").dt.date
        df = df[df["signal_date"].notna()]
        asof_d = dt.date.fromisoformat(asof_date)
        df = df[df["signal_date"] == asof_d]
    else:
        df["signal_date"] = dt.date.fromisoformat(asof_date)

    if "entry_direction" not in df.columns and "side" in df.columns:
        side = pd.to_numeric(df["side"], errors="coerce")
        df["entry_direction"] = np.where(side < 0, "SHORT", "LONG")
    if "watch_direction" not in df.columns:
        df["watch_direction"] = df.get("entry_direction", "")
    if "entry_signal" not in df.columns:
        df["entry_signal"] = 1
    if "watch_signal" not in df.columns:
        df["watch_signal"] = 0
    if "action_tier" not in df.columns:
        df["action_tier"] = 2
    if "watch_score" not in df.columns:
        df["watch_score"] = np.nan

    df = df.sort_values(["ticker"]).drop_duplicates(["ticker"], keep="last")
    return df


def _write_coverage_report(
    out: pd.DataFrame,
    asof_date: str,
    hhmm: str,
    day_dir: Path,
) -> Path:
    cov_path = day_dir / f"coverage_{hhmm}.csv"
    summary = {
        "asof_date": asof_date,
        "asof_hhmm": hhmm,
        "n_candidates": int(len(out)),
        "n_in_snap": int(len(out)),
        "n_gamma_core_valid": int(pd.to_numeric(out.get("gamma_core_valid"), errors="coerce").fillna(0).sum()),
        "n_intraday_exists": int(pd.to_numeric(out.get("intraday_exists"), errors="coerce").fillna(0).sum()),
        "n_trade_now": int((out.get("decision", pd.Series(dtype=str)).astype(str) == "TRADE_NOW").sum()),
    }
    rows = [{"metric": k, "value": v} for k, v in summary.items()]

    if "gamma_reason" in out.columns:
        gr = out["gamma_reason"].astype(str).value_counts()
        rows.extend({"metric": f"gamma_reason::{k}", "value": int(v)} for k, v in gr.items())
    if "gate_reason" in out.columns:
        gate = out["gate_reason"].astype(str).value_counts()
        rows.extend({"metric": f"gate_reason::{k}", "value": int(v)} for k, v in gate.items())

    atomic_write_csv(pd.DataFrame(rows), cov_path, index=False)
    return cov_path


def _direction_sign(value: object) -> int:
    s = str(value or "").strip().upper()
    if s.startswith("L") or s in {"UP", "BUY", "BULL"}:
        return 1
    if s.startswith("S") or s in {"DOWN", "SELL", "BEAR"}:
        return -1
    return 0


def _is_valid_regime(value: object) -> bool:
    if value is None:
        return False
    s = str(value).strip().upper()
    return s not in {"", "NAN", "NONE", "MISSING", "NULL"}


def _gamma_score(bias: object) -> int:
    s=str(bias or "").strip().upper()
    if s in {"UP","BULL","POS","POSITIVE","LONG"}:
        return 1
    if s in {"DOWN","BEAR","NEG","NEGATIVE","SHORT"}:
        return -1
    return 0


def _clearance_and_score(row: pd.Series, intended_sign: int) -> tuple[float, float, str]:
    spot = float(pd.to_numeric(row.get("spot"), errors="coerce"))
    if not np.isfinite(spot) or spot <= 0:
        return np.nan, np.nan, "missing_spot"

    pocket_up = float(pd.to_numeric(row.get("pocket_up"), errors="coerce"))
    pocket_dn = float(pd.to_numeric(row.get("pocket_dn"), errors="coerce"))
    call_wall = float(pd.to_numeric(row.get("call_wall"), errors="coerce"))
    put_wall = float(pd.to_numeric(row.get("put_wall"), errors="coerce"))
    atr_20d = float(pd.to_numeric(row.get("atr_20d"), errors="coerce"))

    if intended_sign > 0:
        risk_wall = pocket_up if np.isfinite(pocket_up) else call_wall
        if not np.isfinite(risk_wall):
            return np.nan, np.nan, "missing_up_wall"
        clearance = (risk_wall - spot) / (atr_20d if np.isfinite(atr_20d) and atr_20d > 0 else spot)
    elif intended_sign < 0:
        risk_wall = pocket_dn if np.isfinite(pocket_dn) else put_wall
        if not np.isfinite(risk_wall):
            return np.nan, np.nan, "missing_dn_wall"
        clearance = (spot - risk_wall) / (atr_20d if np.isfinite(atr_20d) and atr_20d > 0 else spot)
    else:
        return np.nan, np.nan, "no_direction"

    return float(clearance), float(clearance), "ok"


def _decision_row(row: pd.Series, args: argparse.Namespace) -> Dict[str, object]:
    reasons: List[str] = []

    has_features = bool(row.get("has_features", False))
    has_intraday = bool(row.get("has_intraday", False))
    if not has_features:
        reasons.append("missing_features")
    if not has_intraday:
        reasons.append("missing_intraday")

    intended_raw = row.get("entry_direction")
    if intended_raw is None or str(intended_raw).strip() == "" or str(intended_raw).lower() == "nan":
        intended_raw = row.get("watch_direction")
    intended_sign = _direction_sign(intended_raw)

    trend_state = str(row.get("trend_state") or "FLAT").upper()
    trend_slope_z = float(pd.to_numeric(row.get("trend_slope_z"), errors="coerce"))
    trend_strength = float(np.tanh(trend_slope_z / float(args.trend_z_scale))) if np.isfinite(trend_slope_z) else 0.0
    if trend_state == "FLAT":
        trend_strength = 0.0
    trend_signal = _clip(trend_strength * float(intended_sign))

    gamma_bias = str(row.get("gamma_bias") or "NEUTRAL").upper()
    gamma_bias_sign = _gamma_score(gamma_bias)
    gamma_strength = float(pd.to_numeric(row.get("gamma_strength"), errors="coerce"))
    if not np.isfinite(gamma_strength):
        gamma_strength = 0.5
    gamma_signal = 0.0
    if gamma_bias_sign != 0 and intended_sign != 0:
        gamma_signal = _clip((0.5 + 0.5 * gamma_strength) * float(gamma_bias_sign) * float(intended_sign))

    flow_z = float(pd.to_numeric(row.get("flow_z_ticker"), errors="coerce"))
    flow_signal = _clip(float(np.tanh(flow_z)) * float(intended_sign)) if np.isfinite(flow_z) else 0.0

    clearance, clearance_signal, clearance_reason = _clearance_and_score(row, intended_sign)
    if clearance_reason != "ok" and intended_sign != 0:
        reasons.append(clearance_reason)
    clearance_signal = _clip(float(np.tanh(clearance_signal)) if np.isfinite(clearance_signal) else 0.0)

    spot = float(pd.to_numeric(row.get("spot"), errors="coerce"))
    atr_20d = float(pd.to_numeric(row.get("atr_20d"), errors="coerce"))
    pocket_up = float(pd.to_numeric(row.get("pocket_up"), errors="coerce"))
    pocket_dn = float(pd.to_numeric(row.get("pocket_dn"), errors="coerce"))
    pocket_strength_atr = float(pd.to_numeric(row.get("pocket_strength_atr"), errors="coerce"))
    pocket_clear = np.nan
    if intended_sign > 0 and np.isfinite(pocket_up) and np.isfinite(spot) and np.isfinite(atr_20d) and atr_20d > 0:
        pocket_clear = (pocket_up - spot) / atr_20d
    elif intended_sign < 0 and np.isfinite(pocket_dn) and np.isfinite(spot) and np.isfinite(atr_20d) and atr_20d > 0:
        pocket_clear = (spot - pocket_dn) / atr_20d
    pocket_signal = _clip(float(np.tanh(pocket_clear))) if np.isfinite(pocket_clear) else 0.0
    if np.isfinite(pocket_strength_atr):
        pocket_signal = pocket_signal * _clip(float(pocket_strength_atr) / float(args.pocket_strength_ref), 0.0, 1.0)

    score_raw = (
        0.30 * float(gamma_signal)
        + 0.25 * float(trend_signal)
        + 0.20 * float(flow_signal)
        + 0.15 * float(pocket_signal)
        + 0.10 * float(clearance_signal)
    )
    score_raw = _clip(score_raw, lo=-1.0, hi=1.0)

    # Hard safety overrides.
    dist_flag = bool(row.get("dist_flag", False))
    pin_risk = bool(row.get("pin_risk", False))
    gamma_regime = str(row.get("gamma_regime") or "FLAT").upper()
    median_spread_pct = pd.to_numeric(row.get("median_spread_pct"), errors="coerce")

    if pin_risk:
        reasons.append("pin_risk")
    if np.isfinite(float(median_spread_pct)) and float(args.max_spread_pct) > 0 and float(median_spread_pct) > float(args.max_spread_pct):
        reasons.append("wide_spread")

    trade_threshold = float(args.trade_threshold)
    if intended_sign > 0 and gamma_regime == "NEG":
        trade_threshold = max(trade_threshold, float(args.long_neg_regime_threshold))

    if gamma_bias_sign != 0 and trend_state in {"UP", "DOWN"}:
        trend_sign = 1 if trend_state == "UP" else -1
        if trend_sign * gamma_bias_sign == -1:
            score_raw = score_raw * float(args.polarity_penalty)
            trade_threshold = min(1.0, trade_threshold + float(args.polarity_threshold_boost))
            reasons.append("polarity_conflict")

    gate_score = (float(score_raw) + 1.0) / 2.0

    decision = "WAIT"

    if intended_sign == 0:
        reasons.append("missing_intended_direction")
        decision = "SKIP"
    else:
        if gate_score >= trade_threshold:
            decision = "TRADE_NOW"
        else:
            decision = "WAIT"

    # Distribution override after direction tests.
    if dist_flag and decision == "TRADE_NOW" and abs(score_raw) < float(args.dist_override_score):
        decision = "WAIT"
        reasons.append("distribution_override")

    if pin_risk and decision == "TRADE_NOW":
        decision = "WAIT"

    if not has_features or not has_intraday:
        if decision == "TRADE_NOW":
            decision = "WAIT"

    gate_pass = 1 if decision == "TRADE_NOW" else 0

    confidence_band = "LOW"
    if gate_score >= 0.75:
        confidence_band = "HIGH"
    elif gate_score >= 0.60:
        confidence_band = "MED"

    return {
        "intended_direction": str(intended_raw or ""),
        "intended_sign": intended_sign,
        "trend_score": float(trend_signal),
        "gamma_score": float(gamma_signal),
        "flow_score": float(flow_signal),
        "pocket_score": float(pocket_signal),
        "clearance_score": float(clearance_signal),
        "clearance": float(clearance) if np.isfinite(clearance) else np.nan,
        "gate_score_raw": float(score_raw),
        "gate_score": float(gate_score),
        "decision": decision,
        "gate_pass": int(gate_pass),
        "gate_reason": ";".join(reasons) if reasons else "aligned",
        "confidence_band": confidence_band,
    }


def _append_reason(df: pd.DataFrame, mask: pd.Series, reason: str) -> None:
    if not bool(mask.any()):
        return

    def _merge_reason(cur: object) -> str:
        s = str(cur or "").strip(";")
        if s in {"", "aligned", "nan", "None"}:
            return reason
        parts = [p for p in s.split(";") if p]
        if reason not in parts:
            parts.append(reason)
        return ";".join(parts)

    df.loc[mask, "gate_reason"] = df.loc[mask, "gate_reason"].map(_merge_reason)


def _entry_target_stop(row: pd.Series, args: argparse.Namespace) -> Dict[str, object]:
    intended_sign = int(row.get("intended_sign", 0))
    spot = float(pd.to_numeric(row.get("spot"), errors="coerce"))
    px_last = float(pd.to_numeric(row.get("px_last"), errors="coerce"))
    atr_20d = float(pd.to_numeric(row.get("atr_20d"), errors="coerce"))
    pocket_up = float(pd.to_numeric(row.get("pocket_up"), errors="coerce"))
    pocket_dn = float(pd.to_numeric(row.get("pocket_dn"), errors="coerce"))
    call_wall = float(pd.to_numeric(row.get("call_wall"), errors="coerce"))
    put_wall = float(pd.to_numeric(row.get("put_wall"), errors="coerce"))

    entry = px_last if np.isfinite(px_last) and px_last > 0 else spot
    target = np.nan
    stop = np.nan

    def _nearest(levels: List[float], px: float, direction: int) -> float:
        vals = []
        for lv in levels:
            if not np.isfinite(lv):
                continue
            if direction > 0 and lv > px:
                vals.append(float(lv))
            elif direction < 0 and lv < px:
                vals.append(float(lv))
        if not vals:
            return np.nan
        return min(vals, key=lambda lv: abs(lv - px))

    if intended_sign > 0:
        target = _nearest([pocket_up, call_wall], entry, direction=1)
        stop = _nearest([pocket_dn, put_wall], entry, direction=-1)
    elif intended_sign < 0:
        target = _nearest([pocket_dn, put_wall], entry, direction=-1)
        stop = _nearest([pocket_up, call_wall], entry, direction=1)

    if not np.isfinite(target) and np.isfinite(entry) and np.isfinite(atr_20d) and atr_20d > 0:
        # Long: entry + offset, Short: entry - offset
        target = entry + (float(args.default_target_atr) * atr_20d * float(intended_sign))
    if not np.isfinite(stop) and np.isfinite(entry) and np.isfinite(atr_20d) and atr_20d > 0:
        # Long: entry - offset, Short: entry + offset
        stop = entry - (float(args.default_stop_atr) * atr_20d * float(intended_sign))

    return {
        "entry_price": float(entry) if np.isfinite(entry) else np.nan,
        "target_zone": float(target) if np.isfinite(target) else np.nan,
        "stop_zone": float(stop) if np.isfinite(stop) else np.nan,
        "holding_horizon": "1d",
    }


def _append_and_persistence(tape_path: Path, snap: pd.DataFrame, window: int) -> pd.DataFrame:
    tape_path.parent.mkdir(parents=True, exist_ok=True)
    cur = snap.copy()
    cur = cur.drop_duplicates(subset=["asof_ts", "ticker"], keep="last")

    # Immutable part files avoid O(n^2) full-tape rewrites.
    asof_date = str(cur.get("asof_date", pd.Series([dt.date.today().isoformat()])).iloc[0]) if len(cur) else dt.date.today().isoformat()
    asof_hhmm = str(cur.get("asof_hhmm", pd.Series([dt.datetime.now().strftime("%H%M")])).iloc[0]).zfill(4) if len(cur) else dt.datetime.now().strftime("%H%M")
    run_id = str(cur.get("run_id", pd.Series([dt.datetime.now().strftime("%Y%m%d%H%M%S")])).iloc[0]) if len(cur) else dt.datetime.now().strftime("%Y%m%d%H%M%S")
    safe_run = re.sub(r"[^A-Za-z0-9_.-]+", "_", run_id)

    parts_dir = tape_path.parent / f"{tape_path.stem}_parts"
    parts_dir.mkdir(parents=True, exist_ok=True)
    part_path = parts_dir / f"part_{asof_date}_{asof_hhmm}_{safe_run}.parquet"
    atomic_write_parquet(cur, part_path, index=False)

    # Backward-compatible latest snapshot view (small overwrite only).
    atomic_write_parquet(cur, tape_path, index=False)

    required_cols = ["asof_ts", "asof_hhmm", "ticker", "decision"]
    frames: List[pd.DataFrame] = []
    for p in sorted(parts_dir.glob("part_*.parquet")):
        try:
            frames.append(pd.read_parquet(p, columns=required_cols))
        except Exception:
            continue

    if not frames:
        tape = cur.copy()
    else:
        tape = pd.concat(frames, ignore_index=True)

    tape = tape.drop_duplicates(subset=["asof_ts", "ticker"], keep="last")
    tape["_asof_dt"] = pd.to_datetime(tape["asof_ts"], errors="coerce")
    tape = tape.sort_values(["ticker", "_asof_dt"])
    tape = tape.drop_duplicates(subset=["ticker", "asof_hhmm"], keep="last")
    tape = tape.drop(columns=["_asof_dt"], errors="ignore")

    # Compute per-ticker streak + flip_rate over trailing window.
    persist_rows: List[Dict[str, object]] = []
    for ticker, g in tape.groupby("ticker"):
        g = g.sort_values("asof_hhmm")
        decisions = g["decision"].astype(str).tolist()
        hhmm_vals = g["asof_hhmm"].astype(str).tolist()

        for idx in range(len(g)):
            start = max(0, idx - int(window) + 1)
            sub = decisions[start : idx + 1]
            if not sub:
                streak = 0
                flip_rate = 1.0
            else:
                last = sub[-1]
                streak = 0
                for d in reversed(sub):
                    if d == last:
                        streak += 1
                    else:
                        break
                if len(sub) <= 1:
                    flip_rate = 0.0
                else:
                    flips = sum(1 for i in range(1, len(sub)) if sub[i] != sub[i - 1])
                    flip_rate = flips / float(len(sub) - 1)

            persist_rows.append(
                {
                    "ticker": ticker,
                    "asof_hhmm": hhmm_vals[idx],
                    "streak": int(streak),
                    "flip_rate": float(flip_rate),
                }
            )

    persist = pd.DataFrame(persist_rows)
    return tape.merge(persist, on=["ticker", "asof_hhmm"], how="left")


def main() -> int:
    ap = argparse.ArgumentParser(description="HoneyDew Step99 intraday gate")
    ap.add_argument("--asof-date", default="today", help="YYYY-MM-DD or today")
    ap.add_argument("--asof-hhmm", default="auto", help="HHMM snapshot id (default: latest Step98)")
    ap.add_argument("--step5b-history", default=str(SIGNALS_DIR / "step5b_enriched_history.parquet"))
    ap.add_argument("--features-file", default="auto", help="Path to Step98 features snapshot")
    ap.add_argument("--intraday-file", default="auto", help="Optional intraday OHLCV path")
    ap.add_argument(
        "--intraday-source",
        choices=["auto", "db", "file"],
        default=str(os.getenv("QM_STEP99_INTRADAY_SOURCE", "db")).strip().lower(),
        help="Intraday context source. db=Postgres only, auto=Postgres then optional filesystem fallback, file=filesystem only.",
    )
    ap.add_argument("--intraday-interval", default="15min")
    ap.add_argument("--trend-bars", type=int, default=8)
    ap.add_argument("--trend-deadzone", type=float, default=0.20)
    ap.add_argument("--trend-z-scale", type=float, default=1.0)
    ap.add_argument("--lookback-bdays", type=int, default=10)
    ap.add_argument("--min-action-tier", type=int, default=2)
    ap.add_argument("--min-watch-score", type=float, default=None)
    ap.add_argument("--top-n", type=int, default=200)
    ap.add_argument("--mode", choices=["live", "backfill"], default="live")
    ap.add_argument("--universe-file", default="", help="Optional explicit universe (ticker, signal_date, side/entry_direction)")
    ap.add_argument("--no-topn", action="store_true", help="Disable top-N truncation")
    ap.add_argument("--no-lookback-trim", action="store_true", help="Disable rolling lookback date trim")
    ap.add_argument("--trade-threshold", type=float, default=0.50)
    ap.add_argument("--long-neg-regime-threshold", type=float, default=0.65)
    ap.add_argument("--dist-override-score", type=float, default=0.75)
    ap.add_argument("--max-spread-pct", type=float, default=3.0)
    ap.add_argument("--flow-lookback-days", type=int, default=20)
    ap.add_argument("--pocket-strength-ref", type=float, default=1.0)
    ap.add_argument("--polarity-penalty", type=float, default=0.65)
    ap.add_argument("--polarity-threshold-boost", type=float, default=0.10)
    ap.add_argument("--default-target-atr", type=float, default=1.0)
    ap.add_argument("--default-stop-atr", type=float, default=0.7)
    ap.add_argument("--fee-floor-ret", type=float, default=0.0, help="Minimum return floor to cover round-trip fees (set 0.002 for 20/10000)")
    ap.add_argument("--min-expected-return", type=float, default=0.0, help="Minimum proxy expected return required for TRADE_NOW")
    ap.add_argument("--min-target-ret", type=float, default=0.0, help="Minimum target excursion as fraction of entry")
    ap.add_argument("--min-target-distance-atr", type=float, default=0.0, help="Minimum target distance normalized by ATR")
    ap.add_argument("--min-pocket-strength-atr", type=float, default=0.0, help="Minimum pocket strength required for TRADE_NOW")
    ap.add_argument("--persistence-window", type=int, default=6)
    ap.add_argument("--min-streak", type=int, default=2)
    ap.add_argument("--max-flip-rate", type=float, default=0.50)
    ap.add_argument("--intraday-provider", default="auto", help="alphavantage or auto")
    ap.add_argument(
        "--intraday-min-coverage",
        type=float,
        default=_env_float("QM_STEP99_INTRADAY_MIN_COVERAGE", 0.98),
        help="Minimum acceptable intraday ticker coverage ratio before strict failure.",
    )
    ap.add_argument(
        "--intraday-max-missing",
        type=int,
        default=_env_int("QM_STEP99_INTRADAY_MAX_MISSING", 1),
        help="Maximum missing tickers tolerated regardless of coverage ratio.",
    )
    ap.add_argument(
        "--intraday-strict",
        action="store_true",
        default=_env_bool("QM_STEP99_INTRADAY_STRICT", False),
        help="Fail run when intraday coverage guard fails.",
    )
    ap.add_argument("--strict", action="store_true", help="Fail if required output columns are missing")
    args = ap.parse_args()

    asof_date = _asof_date(args.asof_date)
    features_path = _discover_features(asof_date, str(args.asof_hhmm), str(args.features_file))
    hhmm = _parse_hhmm(features_path)
    if hhmm is None:
        hhmm = str(args.asof_hhmm)
    hhmm = str(hhmm).zfill(4)
    asof_ts = dt.datetime.now().replace(second=0, microsecond=0).isoformat()

    lookback_hint = max(1, int(args.lookback_bdays))
    step5b = _load_step5b(Path(args.step5b_history), asof_date=asof_date, lookback_bdays=lookback_hint)
    if str(args.universe_file).strip():
        cands = _load_universe_file(Path(str(args.universe_file).strip()), asof_date=asof_date)
    elif str(args.mode) == "backfill":
        cands = _backfill_candidates(step5b=step5b, asof_date=asof_date)
    else:
        cands = _rolling_candidates(
            step5b=step5b,
            asof_date=asof_date,
            lookback_bdays=int(args.lookback_bdays),
            min_action_tier=int(args.min_action_tier),
            min_watch_score=args.min_watch_score,
            top_n=int(args.top_n),
            no_lookback_trim=bool(args.no_lookback_trim),
            no_topn=bool(args.no_topn),
        )
    if cands.empty:
        print("[step99] no candidates after universe filters", file=sys.stderr)
        return 2

    run_id = f"step99_{asof_date}_{hhmm}_{dt.datetime.now().strftime('%Y%m%d%H%M%S')}"
    features = _read_df(features_path)
    if features.empty or "ticker" not in features.columns:
        print(f"[step99] empty or invalid features file: {features_path}", file=sys.stderr)
        return 2
    validate_table(features, STEP98_FEATURES_REQUIRED, "step99_input_features", min_rows=1)
    if "asof_date" in features.columns:
        features["asof_date"] = features["asof_date"].astype(str)
        fdate = features[features["asof_date"] == asof_date]
        if not fdate.empty:
            features = fdate.copy()
    features["ticker"] = features["ticker"].astype(str).str.upper().str.strip()
    merged = cands.merge(features, on="ticker", how="left", suffixes=("", "_f"), indicator="_feat_merge")
    merged["ticker_in_features"] = merged["_feat_merge"].astype(str).eq("both")
    merged = merged.drop(columns=["_feat_merge"], errors="ignore")

    # Enforce strict Step5B alignment: drop any row not backed by a valid Step5B signal
    valid_tickers = set(cands["ticker"].astype(str).str.upper().str.strip())
    merged = merged[merged["ticker"].astype(str).str.upper().str.strip().isin(valid_tickers)].copy()

    # Ensure no ghost rows survive (tickers present in features but not in Step5B candidates)
    if merged.empty:
        print("[step99] no valid aligned tickers after Step5B alignment", file=sys.stderr)
        return 2

    # Enforce signal_date consistency
    if "signal_date" in cands.columns:
        merged["signal_date"] = pd.to_datetime(merged["signal_date"], errors="coerce")
        merged = merged[merged["signal_date"].notna()].copy()

    # Canonicalize merged columns: Step98 fields take precedence over Step5B overlaps.
    prefer_feature_cols = [
        "asof_date",
        "asof_hhmm",
        "asof_ts",
        "spot",
        "px_last",
        "vwap_last",
        "trend_state",
        "trend_slope",
        "trend_slope_z",
        "gamma_bias",
        "gamma_regime",
        "net_gex",
        "gross_gex",
        "call_wall",
        "put_wall",
        "call_wall_strength",
        "put_wall_strength",
        "median_spread_pct",
        "oi_concentration",
        "flow_imbalance",
        "oi_imbalance",
        "fresh_flow",
        "call_oi",
        "put_oi",
        "gamma_core_valid",
        "gamma_reason",
        "schema_version",
        "source_provider",
        "build_id",
    ]
    for c in prefer_feature_cols:
        cf = f"{c}_f"
        if cf in merged.columns:
            if c in merged.columns:
                merged[c] = merged[cf].where(merged[cf].notna(), merged[c])
            else:
                merged[c] = merged[cf]
    merged["features_asof_date"] = merged["asof_date_f"] if "asof_date_f" in merged.columns else np.nan
    merged["features_asof_hhmm"] = merged["asof_hhmm_f"] if "asof_hhmm_f" in merged.columns else np.nan
    merged["features_asof_ts"] = merged["asof_ts_f"] if "asof_ts_f" in merged.columns else np.nan
    merged["features_path"] = str(features_path)
    merged = merged.drop(columns=[c for c in merged.columns if c.endswith("_f")], errors="ignore")

    # Ensure required columns exist before merge/logic
    for col in ["px_last", "vwap_last", "trend_state", "trend_slope", "trend_slope_z"]:
        if col not in merged.columns:
            merged[col] = np.nan if col != "trend_state" else "FLAT"

    # Optional intraday fill if Step98 snapshot was generated without intraday context.
    intraday_path: Optional[Path] = None
    intraday_ctx = pd.DataFrame()
    intraday_source_used = "none"
    intraday_tickers = sorted(
        {
            str(t).upper().strip()
            for t in merged.get("ticker", pd.Series(dtype=object)).dropna().tolist()
            if str(t).strip()
        }
    )

    intraday_source = str(args.intraday_source or "auto").strip().lower()
    allow_auto_file = intraday_source == "auto" and _allow_auto_file_fallback(asof_date)
    if intraday_source in {"db", "auto"}:
        intraday_ctx = _load_intraday_context_db(
            tickers=intraday_tickers,
            asof_date=asof_date,
            asof_hhmm=hhmm,
            bars=int(args.trend_bars),
            deadzone=float(args.trend_deadzone),
        )
        if not intraday_ctx.empty:
            intraday_source_used = "db"

    if intraday_source in {"file", "auto"}:
        allow_file = intraday_source == "file" or allow_auto_file
        need_file = intraday_source == "file"
        if intraday_source == "auto":
            db_found_tickers = {
                str(t).upper().strip()
                for t in intraday_ctx.get("ticker", pd.Series(dtype=object)).dropna().tolist()
                if str(t).strip()
            }
            db_missing = len(set(intraday_tickers) - db_found_tickers)
            db_coverage = (
                float(len(db_found_tickers)) / float(len(intraday_tickers))
                if intraday_tickers
                else 1.0
            )
            need_file = not _coverage_ok(
                db_coverage,
                db_missing,
                float(args.intraday_min_coverage),
                int(args.intraday_max_missing),
            )
        if allow_file and need_file:
            if intraday_source == "file":
                intraday_path = _discover_intraday(
                    asof_date, str(args.intraday_interval), str(args.intraday_file), args=args
                )
            else:
                try:
                    intraday_path = _discover_intraday(
                        asof_date, str(args.intraday_interval), str(args.intraday_file), args=args
                    )
                except Exception:
                    intraday_path = None
            file_intraday = _load_intraday_context(
                intraday_path, bars=int(args.trend_bars), deadzone=float(args.trend_deadzone)
            )
            if not file_intraday.empty:
                if intraday_ctx.empty:
                    intraday_ctx = file_intraday
                    intraday_source_used = "file"
                else:
                    db_tickers = set(
                        intraday_ctx.get("ticker", pd.Series(dtype=object))
                        .astype(str)
                        .str.upper()
                        .str.strip()
                        .tolist()
                    )
                    file_only = file_intraday[
                        ~file_intraday.get("ticker", pd.Series(dtype=object))
                        .astype(str)
                        .str.upper()
                        .str.strip()
                        .isin(db_tickers)
                    ].copy()
                    if not file_only.empty:
                        intraday_ctx = pd.concat([intraday_ctx, file_only], ignore_index=True)
                        intraday_source_used = "db+file"
        elif intraday_source == "auto" and need_file:
            intraday_source_used = "db_only_recent_window"

    requested_intraday = len(intraday_tickers)
    found_intraday_tickers = sorted(
        {
            str(t).upper().strip()
            for t in intraday_ctx.get("ticker", pd.Series(dtype=object)).dropna().tolist()
            if str(t).strip()
        }
    )
    missing_intraday_tickers = sorted(set(intraday_tickers) - set(found_intraday_tickers))
    covered_intraday = max(0, requested_intraday - len(missing_intraday_tickers))
    intraday_coverage = (
        float(covered_intraday) / float(requested_intraday) if requested_intraday > 0 else 1.0
    )
    intraday_guard_pass = _coverage_ok(
        intraday_coverage,
        len(missing_intraday_tickers),
        float(args.intraday_min_coverage),
        int(args.intraday_max_missing),
    )
    if bool(args.intraday_strict) and not intraday_guard_pass:
        sample = ",".join(missing_intraday_tickers[:15])
        if len(missing_intraday_tickers) > 15:
            sample = f"{sample},+{len(missing_intraday_tickers)-15}more"
        raise ValueError(
            "[step99] intraday coverage guard failed "
            f"(requested={requested_intraday}, covered={covered_intraday}, "
            f"missing={len(missing_intraday_tickers)}, ratio={intraday_coverage:.4f}, "
            f"min={float(args.intraday_min_coverage):.4f}, max_missing={int(args.intraday_max_missing)}, "
            f"missing_tickers={sample})"
        )

    if not intraday_ctx.empty:
        merged = merged.merge(intraday_ctx, on="ticker", how="left", suffixes=("", "_intra"))
        for c in ["px_last", "vwap_last", "trend_state", "trend_slope", "trend_slope_z"]:
            c_intra = f"{c}_intra"
            if c_intra in merged.columns:
                if c in merged.columns:
                    merged[c] = merged[c].where(merged[c].notna(), merged[c_intra])
                else:
                    merged[c] = merged[c_intra]
        merged = merged.drop(columns=[c for c in merged.columns if c.endswith("_intra")], errors="ignore")
    merged["intraday_exists"] = merged["trend_state"].notna() & merged["px_last"].notna()
    merged["intraday_reason"] = np.where(merged["intraday_exists"], "ok", "missing_intraday")

    core_cols = ["net_gex", "call_wall_strength", "put_wall_strength", "gamma_regime"]
    core_cols_present = all(c in merged.columns for c in core_cols)
    merged["gamma_core_fields_present"] = int(core_cols_present)
    feature_gamma_reason = merged.get("gamma_reason", pd.Series([""] * len(merged), index=merged.index)).astype(str).str.strip()
    feature_gamma_reason_norm = feature_gamma_reason.str.lower()
    feature_reason_use = ~feature_gamma_reason_norm.isin(["", "nan", "none", "ok"])
    if not core_cols_present:
        merged["gamma_core_nonnull"] = 0
        merged["gamma_core_valid"] = 0
        merged["gamma_reason"] = np.where(
            ~merged["ticker_in_features"],
            "missing_from_step98",
            np.where(feature_reason_use, feature_gamma_reason_norm, "core_columns_missing"),
        )
    else:
        g_net = pd.to_numeric(merged["net_gex"], errors="coerce")
        g_cw = pd.to_numeric(merged["call_wall_strength"], errors="coerce")
        g_pw = pd.to_numeric(merged["put_wall_strength"], errors="coerce")
        g_regime = merged["gamma_regime"].map(_is_valid_regime)
        core_nonnull = g_net.notna() & g_cw.notna() & g_pw.notna() & g_regime
        merged["gamma_core_nonnull"] = core_nonnull.astype(int)
        merged["gamma_core_valid"] = core_nonnull.astype(int)
        merged["gamma_reason"] = np.where(
            ~merged["ticker_in_features"],
            "missing_from_step98",
            np.where(core_nonnull, "ok", np.where(feature_reason_use, feature_gamma_reason_norm, "core_null")),
        )

    merged["has_features"] = merged["ticker_in_features"] & (pd.to_numeric(merged.get("gamma_core_valid"), errors="coerce").fillna(0) == 1)
    merged["has_intraday"] = merged["intraday_exists"]
    merged["allowed_side"] = _derive_allowed_side(merged)

    # Calculate flow_z (cross-sectional) + per-ticker normalized flow_z_ticker
    # Fee-focused upgrade: scale flow by notional and market cap when available.
    flow_col = "fresh_flow" if "fresh_flow" in merged.columns else ("flow_imbalance" if "flow_imbalance" in merged.columns else None)
    if flow_col is None:
        merged["_flow_raw"] = np.nan
    else:
        merged["_flow_raw"] = pd.to_numeric(merged[flow_col], errors="coerce")

    flow_notional = (
        (_col_num(merged, "call_vol", 0.0).fillna(0.0) + _col_num(merged, "put_vol", 0.0).fillna(0.0))
        * _col_num(merged, "spot", 0.0).fillna(0.0)
        * 100.0
    )
    market_cap = _col_num(merged, "market_cap", np.nan)
    valid_mc = market_cap.notna() & (market_cap > 0)
    merged["flow_intensity"] = merged["_flow_raw"]
    merged.loc[valid_mc, "flow_intensity"] = (
        merged.loc[valid_mc, "_flow_raw"] * (flow_notional.loc[valid_mc] / market_cap.loc[valid_mc]) * 1e6
    )

    med = float(np.nanmedian(merged["flow_intensity"])) if len(merged) else 0.0
    mad = float(np.nanmedian(np.abs(merged["flow_intensity"] - med))) if len(merged) else 0.0
    scale = mad * 1.4826 if mad > 0 else 1.0
    merged["flow_z"] = (merged["flow_intensity"] - med) / scale

    # Historical per-ticker normalization remains on the base flow column.
    flow_stats = _load_flow_history(FEATURES_ROOT, asof_date, int(args.flow_lookback_days), flow_col) if flow_col else {}
    if bool(valid_mc.any()):
        # Base history is in raw-flow units; disable ticker-history normalization when cap-scaled flow is active.
        flow_stats = {}
    flow_z_ticker = []
    for _, row in merged.iterrows():
        t = str(row.get("ticker") or "").upper().strip()
        raw = float(pd.to_numeric(row.get("flow_intensity"), errors="coerce"))
        if not np.isfinite(raw):
            flow_z_ticker.append(np.nan)
            continue
        if t in flow_stats:
            med_t, mad_t = flow_stats[t]
            scale_t = (mad_t * 1.4826) if mad_t and mad_t > 0 else 0.0
            if scale_t > 0:
                flow_z_ticker.append((raw - med_t) / scale_t)
            else:
                flow_z_ticker.append((raw - med) / scale if scale > 0 else 0.0)
        else:
            flow_z_ticker.append((raw - med) / scale if scale > 0 else 0.0)
    merged["flow_z_ticker"] = pd.to_numeric(flow_z_ticker, errors="coerce")

    # Per-row matrix decisions.
    decision_rows = [_decision_row(row, args) for _, row in merged.iterrows()]
    decision_df = pd.DataFrame(decision_rows)
    out = pd.concat([merged.reset_index(drop=True), decision_df], axis=1)

    entry_rows = [_entry_target_stop(row, args) for _, row in out.iterrows()]
    entry_df = pd.DataFrame(entry_rows)
    out = pd.concat([out.reset_index(drop=True), entry_df], axis=1)

    # Fee-aware expected return proxy.
    entry = pd.to_numeric(out.get("entry_price"), errors="coerce")
    target = pd.to_numeric(out.get("target_zone"), errors="coerce")
    stop = pd.to_numeric(out.get("stop_zone"), errors="coerce")
    atr_20d = pd.to_numeric(out.get("atr_20d"), errors="coerce")

    valid_entry = entry.notna() & (entry > 0)
    out["expected_excursion_ret"] = np.where(valid_entry, (target - entry).abs() / entry, np.nan)
    out["risk_excursion_ret"] = np.where(valid_entry, (entry - stop).abs() / entry, np.nan)
    out["target_distance_atr"] = np.where(
        atr_20d.notna() & (atr_20d > 0), (target - entry).abs() / atr_20d, np.nan
    )
    out["expected_return_ret"] = (
        pd.to_numeric(out.get("gate_score"), errors="coerce") * out["expected_excursion_ret"]
        - (1.0 - pd.to_numeric(out.get("gate_score"), errors="coerce")) * out["risk_excursion_ret"]
    )

    trade_mask = out["decision"].eq("TRADE_NOW")
    target_ret_fail = pd.Series([False] * len(out), index=out.index)
    target_atr_fail = pd.Series([False] * len(out), index=out.index)
    pocket_strength = pd.to_numeric(out.get("pocket_strength_atr"), errors="coerce")
    pocket_fail = pd.Series([False] * len(out), index=out.index)
    expected_fail = pd.Series([False] * len(out), index=out.index)

    if float(args.min_target_ret) > 0:
        target_ret_fail = trade_mask & (out["expected_excursion_ret"].fillna(-1.0) < float(args.min_target_ret))
    if float(args.min_target_distance_atr) > 0:
        target_atr_fail = trade_mask & (out["target_distance_atr"].fillna(-1.0) < float(args.min_target_distance_atr))
    if float(args.min_pocket_strength_atr) > 0:
        pocket_fail = trade_mask & (pocket_strength.fillna(-1.0) < float(args.min_pocket_strength_atr))

    min_expected = max(float(args.fee_floor_ret), float(args.min_expected_return))
    if min_expected > 0:
        expected_fail = trade_mask & (out["expected_return_ret"].fillna(-1.0) < min_expected)

    for mask, reason in [
        (target_ret_fail, "min_target_ret"),
        (target_atr_fail, "min_target_atr"),
        (pocket_fail, "min_pocket_strength"),
        (expected_fail, "expected_return_floor"),
    ]:
        if bool(mask.any()):
            out.loc[mask, "decision"] = "WAIT"
            out.loc[mask, "gate_pass"] = 0
            _append_reason(out, mask, reason)

    out["asof_date"] = asof_date
    out["asof_hhmm"] = hhmm
    out["asof_ts"] = asof_ts
    out["schema_version"] = SCHEMA_VERSION
    out["source_provider"] = SOURCE_PROVIDER
    out["run_id"] = run_id

    # Tape + persistence metrics.
    day_dir = GATES_ROOT / asof_date
    day_dir.mkdir(parents=True, exist_ok=True)
    tape_path = day_dir / f"tape_{asof_date}.parquet"

    tape_cols = [
        "asof_date",
        "asof_hhmm",
        "asof_ts",
        "ticker",
        "decision",
        "gate_pass",
        "gate_score",
        "gate_score_raw",
        "gate_reason",
        "schema_version",
        "source_provider",
        "run_id",
        "intended_direction",
        "intended_sign",
        "gamma_core_valid",
        "gamma_reason",
        "gamma_core_fields_present",
        "gamma_core_nonnull",
        "has_features",
        "intraday_exists",
        "intraday_reason",
        "features_asof_date",
        "features_asof_hhmm",
        "features_asof_ts",
        "features_path",
        "trend_state",
        "gamma_bias",
        "call_wall_strength",
        "put_wall_strength",
        "pin_risk",
        "dist_flag",
        "entry_price",
        "target_zone",
        "stop_zone",
        "expected_excursion_ret",
        "risk_excursion_ret",
        "target_distance_atr",
        "expected_return_ret",
        "holding_horizon",
        "confidence_band",
    ]
    for c in tape_cols:
        if c not in out.columns:
            out[c] = np.nan

    tape_snap = out[tape_cols].copy()
    tape_all = _append_and_persistence(tape_path=tape_path, snap=tape_snap, window=int(args.persistence_window))

    # Attach persistence for the current hhmm and apply filter.
    if "streak" in tape_all.columns and "flip_rate" in tape_all.columns:
        cur_persist = tape_all[tape_all["asof_hhmm"].astype(str) == str(hhmm)][["ticker", "asof_ts", "streak", "flip_rate"]].copy()
        cur_persist["_asof_dt"] = pd.to_datetime(cur_persist["asof_ts"], errors="coerce")
        cur_persist = cur_persist.sort_values(["ticker", "_asof_dt"]).drop_duplicates(["ticker"], keep="last")
        cur_persist = cur_persist.drop(columns=["asof_ts", "_asof_dt"], errors="ignore")
        out = out.merge(cur_persist, on="ticker", how="left")
    else:
        out["streak"] = 0
        out["flip_rate"] = 1.0

    out["streak"] = pd.to_numeric(out.get("streak"), errors="coerce").fillna(0).astype(int)
    out["flip_rate"] = pd.to_numeric(out.get("flip_rate"), errors="coerce").fillna(1.0)

    persist_fail = (out["decision"].eq("TRADE_NOW")) & (
        (out["streak"] < int(args.min_streak)) | (out["flip_rate"] > float(args.max_flip_rate))
    )
    out.loc[persist_fail, "decision"] = "WAIT"
    out.loc[persist_fail, "gate_pass"] = 0
    out.loc[persist_fail, "gate_reason"] = (
        out.loc[persist_fail, "gate_reason"].astype(str) + ";persistence_filter"
    ).str.strip(";")

    out["next_action"] = np.where(out["gate_pass"] == 1, "TRADE_NOW", "WAIT")

    required_cols = [
        "asof_ts",
        "signal_date",
        "ticker",
        "decision",
        "gate_score",
        "gate_pass",
        "gamma_core_valid",
        "gamma_reason",
        "schema_version",
    ]
    missing_required = [c for c in required_cols if c not in out.columns]
    if bool(args.strict) and missing_required:
        raise ValueError(f"[step99] strict mode: missing required output columns: {missing_required}")
    validate_table(out, STEP99_SNAPSHOT_REQUIRED, "step99_output_snapshot", min_rows=1)

    # Outputs.
    snap_path = day_dir / f"snap_{hhmm}.parquet"
    ready_path = day_dir / f"ready_{hhmm}.parquet"
    latest_snap = GATES_ROOT / "latest_snap.parquet"
    latest_ready = GATES_ROOT / "latest_ready.parquet"

    ready = out[out["gate_pass"] == 1].copy()

    atomic_write_parquet(out, snap_path, index=False)
    atomic_write_parquet(ready, ready_path, index=False)
    atomic_write_parquet(out, latest_snap, index=False)
    atomic_write_parquet(ready, latest_ready, index=False)

    # Latest report views can be disabled to reduce duplicate files.
    # Set DISABLE_LATEST_VIEWS=0 to re-enable.
    if os.environ.get("DISABLE_LATEST_VIEWS", "1") != "1":
        OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
        report_latest = OUTPUTS_DIR / "step99_latest.csv"
        report_daily = OUTPUTS_DIR / f"step99_{asof_date}_{hhmm}.csv"
        atomic_write_csv(out, report_latest, index=False)
        atomic_write_csv(out, report_daily, index=False)
    else:
        report_latest = OUTPUTS_DIR / "step99_latest.csv"
    coverage_path = _write_coverage_report(out=out, asof_date=asof_date, hhmm=hhmm, day_dir=day_dir)

    print(f"[step99] features:   {features_path}")
    print(f"[step99] intraday source: {intraday_source_used}")
    if intraday_path is not None:
        print(f"[step99] intraday file:   {intraday_path}")
    print(
        "[step99] intraday coverage: "
        f"requested={requested_intraday} covered={covered_intraday} "
        f"missing={len(missing_intraday_tickers)} ratio={intraday_coverage:.4f} "
        f"guard_pass={int(intraday_guard_pass)} "
        f"(min={float(args.intraday_min_coverage):.4f}, max_missing={int(args.intraday_max_missing)})"
    )
    if missing_intraday_tickers:
        sample = ",".join(missing_intraday_tickers[:25])
        if len(missing_intraday_tickers) > 25:
            sample = f"{sample},+{len(missing_intraday_tickers)-25}more"
        print(f"[step99] intraday missing tickers: {sample}")
    if intraday_source_used == "none":
        print("[step99] intraday:   NONE (using Step98 context only)")
    print(f"[step99] snapshot:   {snap_path} ({len(out)} rows)")
    print(f"[step99] ready:      {ready_path} ({len(ready)} rows)")
    print(f"[step99] tape:       {tape_path}")
    print(f"[step99] coverage:   {coverage_path}")
    print(f"[step99] latest:     {latest_snap}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
