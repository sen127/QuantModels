#!/usr/bin/env python3
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, List

import numpy as np
import pandas as pd

try:
    import yfinance as yf
except ImportError as e:
    raise SystemExit("Missing dependency yfinance. Install: /usr/local/bin/python3 -m pip install yfinance") from e


@dataclass
class Params:
    in_csv: Path
    out_dir: Path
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


def parse_args() -> Params:
    ap = argparse.ArgumentParser(description="Step 5: Direction confirmation trigger (entry)")

    ap.add_argument("--in-csv", type=str, required=True, help="Step 3 ranked CSV (or Step 2 tradable CSV).")
    ap.add_argument("--out-dir", type=str, required=True, help="Output folder for Step 5 files.")
    ap.add_argument("--asof-date", type=str, default="", help="If set (YYYY-MM-DD), only use OHLCV up to and including this date (for backtests).")
    ap.add_argument("--scan-days", type=int, default=1, help="If >1, scan the last N trading days (ending at asof-date or latest) and emit signals per day.")

    ap.add_argument("--lookback-days", type=int, default=365, help="Yahoo lookback window in days.")
    ap.add_argument("--cons-bars", type=int, default=10, help="Consolidation window bars (recent).")
    ap.add_argument("--buffer-pct", type=float, default=0.001, help="Break buffer (0.001 = 0.1%).")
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
    ap.add_argument("--edge-pct", type=float, default=0.02, help="How close to range edge (pct) for watchlist.")
    ap.add_argument("--vol-build-mult", type=float, default=1.05, help="Mild volume build multiple vs vol MA for watchlist.")

    ap.add_argument("--latent-vwap-min", type=float, default=0.01, help="LATENT regime: minimum abs(vwap_dist_pct) to allow signal.")
    ap.add_argument("--latent-compression-min", type=float, default=20.0, help="LATENT regime: minimum compression_score from Step 3 (if present).")
    ap.add_argument("--latent-volpersist-min", type=float, default=0.60, help="LATENT regime: minimum vol_persist_60d from Step 3 (if present).")
    ap.add_argument("--latent-absorption-min", type=int, default=0, help="LATENT regime: minimum absorption_count from Step 3 (0 disables).")
    ap.add_argument("--latent-trigger-bps", type=int, default=20, help="LATENT regime: trigger offset in basis points (20 = 0.20%).")
    ap.add_argument("--buffer-cap-pct", type=float, default=0.02, help="Cap the effective breakout buffer (pct). Helps avoid late entries when ATR widening is large.")
    ap.add_argument("--cache-dir", type=str, default="", help="Optional cache folder for per-ticker OHLCV CSVs to stabilize repeated runs.")

    a = ap.parse_args()
    return Params(
        in_csv=Path(a.in_csv),
        out_dir=Path(a.out_dir),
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
    )


def _sleep(sec: float) -> None:
    if sec and sec > 0:
        import time
        time.sleep(sec)


def load_universe(p: Params) -> pd.DataFrame:
    df = pd.read_csv(p.in_csv)
    if "yahoo_symbol" in df.columns:
        df["fetch_symbol"] = df["yahoo_symbol"].astype(str)
    elif "ticker" in df.columns:
        df["fetch_symbol"] = df["ticker"].astype(str)
    else:
        raise ValueError("Input CSV must contain either yahoo_symbol or ticker column.")
    df["ticker"] = df.get("ticker", df["fetch_symbol"]).astype(str)
    # Preserve Step 3 / Step 2 metadata if present (used for regime routing)
    for c in ["lane", "latent_ok", "compression_score", "vol_persist_60d", "absorption_count", "behavior_bias", "atr_pct"]:
        if c not in df.columns:
            df[c] = np.nan
    return df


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


def fetch_ohlcv_cached(symbol: str, lookback_days: int, cache_dir: Path, retries: int = 3, retry_sleep: float = 0.75) -> pd.DataFrame:
    """Fetch OHLCV from cache if available and fresh; otherwise download and cache.

    Cache is per-symbol CSV. If cache exists and its max(date) is within 2 days of today,
    we reuse it to stabilize repeated runs (Yahoo transient empty replies).
    """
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
                c = pd.read_csv(cache_path)
                if "date" in c.columns:
                    c["date"] = pd.to_datetime(c["date"])
                    c = c.sort_values("date")
                    if len(c) > 0:
                        maxd = c["date"].max().normalize()
                        today = pd.Timestamp.utcnow().normalize()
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
            c = pd.read_csv(fallback_path)
            c["date"] = pd.to_datetime(c["date"])
            c = c.sort_values("date")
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

    # Consolidation window ends right before acceptance window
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

    # Use recent window for anchored VWAP (same window as breakout consolidation + acceptance baseline)
    # For latent we anchor to the last `cons_bars` window to keep it comparable.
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
    bias = str(meta.get("behavior_bias") or "").upper()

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
    ]:
        if c not in out.columns:
            out[c] = np.nan

    entry_signal = _safe_float(out["entry_signal"], 0.0).clip(0, 1)
    watch_signal = _safe_float(out["watch_signal"], 0.0).clip(0, 1)

    # Base points: signals first, then watchlist
    score = 0.0
    score += 60.0 * entry_signal
    score += 30.0 * watch_signal

    # Quality bonuses (small, non-invasive)
    vwap_unpinned = _safe_float(out["vwap_unpinned"], 0.0).clip(0, 1)
    vol_exp = _safe_float(out["vol_expansion"], 0.0).clip(0, 1)
    acc = (_safe_float(out["accept_long"], 0.0) + _safe_float(out["accept_short"], 0.0)).clip(0, 1)

    score += 5.0 * vwap_unpinned
    score += 5.0 * vol_exp
    score += 5.0 * acc

    # Breakout structure: tighter ranges score higher (only if range_pct is finite)
    entry_regime = out["entry_regime"].astype(str).str.upper()
    range_pct = _safe_float(out["range_pct"], np.nan)
    # If range_pct is NaN, give 0 bonus
    tight_bonus = pd.Series(0.0, index=out.index)
    br_mask = entry_regime.eq("BREAKOUT") & range_pct.notna()
    if br_mask.any():
        denom = float(p.breakout_range_max_pct) if float(p.breakout_range_max_pct) > 0 else 0.15
        rel = (range_pct[br_mask] / denom).clip(lower=0.0)
        # 0..10 where 0 = at/above max, 10 = very tight
        tight_bonus.loc[br_mask] = (10.0 * (1.0 - rel)).clip(lower=0.0, upper=10.0)
    score += tight_bonus

    # Latent quality: reward compression and vol persistence above thresholds
    comp = _safe_float(out["compression_score"], np.nan)
    vp = _safe_float(out["vol_persist_60d"], np.nan)
    latent_bonus = pd.Series(0.0, index=out.index)
    lt_mask = entry_regime.eq("LATENT")
    if lt_mask.any():
        # Compression: +0..10 for 0..(threshold+20) above threshold
        comp_gain = ((comp - float(p.latent_compression_min)) / 20.0).clip(lower=0.0, upper=1.0) * 10.0
        # Vol persistence: +0..10 for 0..0.25 above threshold
        vp_gain = ((vp - float(p.latent_volpersist_min)) / 0.25).clip(lower=0.0, upper=1.0) * 10.0
        latent_bonus.loc[lt_mask] = (comp_gain.fillna(0.0) + vp_gain.fillna(0.0)).clip(0.0, 20.0)
    score += latent_bonus

    # Mild penalty for explicit skip reasons (keeps ranked lists cleaner)
    why = out["why"].astype(str).fillna("")
    penalty = pd.Series(0.0, index=out.index)
    penalty += why.str.contains("download_fail", case=False, regex=False).astype(float) * 50.0
    penalty += why.str.contains("vwap_pinned", case=False, regex=False).astype(float) * 10.0
    penalty += why.str.contains("breakout_range_too_wide", case=False, regex=False).astype(float) * 10.0
    penalty += why.str.contains("low_compression", case=False, regex=False).astype(float) * 5.0
    penalty += why.str.contains("bias_conflict", case=False, regex=False).astype(float) * 5.0

    score = (score - penalty).clip(lower=0.0, upper=100.0)

    out["watch_score"] = score.round(3)

    # Rank for this run: sort by signal strength then score; tie-breaker by lane priority then vwap distance magnitude
    lane_for_rank = out["lane_norm"] if "lane_norm" in out.columns else out["lane"]
    lane_pri = _lane_priority(lane_for_rank)
    vwap_dist_abs = _safe_float(out["vwap_dist_pct"], 0.0).abs()

    sort_cols = ["entry_signal", "watch_signal", "watch_score"]
    sort_asc = [False, False, False]

    ranked = out.sort_values(
        by=sort_cols,
        ascending=sort_asc,
        kind="mergesort",
    )
    # Apply deterministic tie-breakers after primary sort
    ranked = ranked.assign(_lane_pri=lane_pri.loc[ranked.index].values, _vwap_abs=vwap_dist_abs.loc[ranked.index].values)
    ranked = ranked.sort_values(
        by=["entry_signal", "watch_signal", "watch_score", "_lane_pri", "vol_expansion", "compression_score", "vol_persist_60d", "_vwap_abs"],
        ascending=[False, False, False, False, False, False, False, False],
        kind="mergesort",
    )

    ranked["watch_rank"] = np.arange(1, len(ranked) + 1)

    # Map rank back to original order
    out["watch_rank"] = ranked["watch_rank"].reindex(out.index).astype(int)

    # Cleanup temp cols if present
    for c in ["_lane_pri", "_vwap_abs"]:
        if c in out.columns:
            out = out.drop(columns=[c])

    return out


def compute_and_rank_subset(df: pd.DataFrame, p: Params) -> pd.DataFrame:
    """Compute watch_score/watch_rank on a subset and return sorted best-first."""
    if df is None or len(df) == 0:
        return df
    d2 = compute_watch_scores(df, p)
    d2 = d2.sort_values(["entry_signal", "watch_signal", "watch_score", "watch_rank"], ascending=[False, False, False, True], kind="mergesort")
    # Re-assign ranks within subset (best-first)
    d2["watch_rank"] = np.arange(1, len(d2) + 1)
    return d2


def main() -> int:
    p = parse_args()
    p.out_dir.mkdir(parents=True, exist_ok=True)

    uni = load_universe(p)
    tickers = uni["ticker"].tolist()
    symbols = uni["fetch_symbol"].tolist()

    print(f"Universe: {len(tickers)} tickers")
    if p.asof_date:
        print(f"As-of date: {p.asof_date}")
    if p.scan_days and p.scan_days > 1:
        print(f"Scan-days: {p.scan_days} (emit per-day signals)")

    rows: List[Dict[str, Any]] = []
    signal_rows: List[Dict[str, Any]] = []
    failures = 0
    last_signal_date: Dict[str, pd.Timestamp] = {}

    for t, sym in zip(tickers, symbols):
        try:
            df = fetch_ohlcv_cached(sym, p.lookback_days, p.cache_dir)
            df = apply_asof(df, p.asof_date)
            if df is None or len(df) == 0:
                raise ValueError("No bars after applying --asof-date")

            # Carry Step 3 metadata forward (if present)
            urow = uni.loc[uni["ticker"] == t].iloc[0] if "ticker" in uni.columns else None
            meta = {
                "lane": (urow.get("lane") if urow is not None else np.nan),
                "latent_ok": (urow.get("latent_ok") if urow is not None else np.nan),
                "compression_score": (urow.get("compression_score") if urow is not None else np.nan),
                "vol_persist_60d": (urow.get("vol_persist_60d") if urow is not None else np.nan),
                "absorption_count": (urow.get("absorption_count") if urow is not None else np.nan),
                "behavior_bias": (urow.get("behavior_bias") if urow is not None else np.nan),
            }
            meta["atr_pct"] = (urow.get("atr_pct") if urow is not None else np.nan)

            base = {"ticker": t, "yahoo_symbol": sym}
            base.update({k: meta[k] for k in ["lane", "latent_ok", "compression_score", "vol_persist_60d", "absorption_count", "behavior_bias", "atr_pct"]})

            # Snapshot features at the (as-of) last bar (regime routed)
            feat = compute_entry_features(df, p, meta)
            if not feat.get("ok"):
                base.update({"entry_signal": 0, "entry_direction": "SKIP", "why": feat.get("reason", "unknown")})
                # If regime is missing on failures, set to blank for consistency
                if "entry_regime" not in base:
                    base["entry_regime"] = ""
            else:
                base.update(feat)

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

            rows.append(base)

            # Optional per-day scan for backtesting: emit signals across last N trading days
            if p.scan_days and p.scan_days > 1:
                n = int(p.scan_days)
                # Use the last n bars as scan endpoints
                scan_endpoints = df.iloc[-n:].copy() if len(df) >= n else df.copy()
                for end_date in scan_endpoints["date"].tolist():
                    dfi = df[df["date"] <= end_date].copy()
                    if p.min_days_between_signals and p.min_days_between_signals > 0:
                        key = f"{t}"
                        prev = last_signal_date.get(key)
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
                        r = {"ticker": t, "yahoo_symbol": sym, "signal_date": fi.get("last_date")}
                        r.update({k: meta[k] for k in ["lane", "latent_ok", "compression_score", "vol_persist_60d", "absorption_count", "behavior_bias", "atr_pct"]})
                        r.update(fi)
                        signal_rows.append(r)
                        try:
                            last_signal_date[f"{t}"] = pd.to_datetime(end_date).normalize()
                        except Exception:
                            pass
        except Exception as e:
            failures += 1
            if p.verbose and failures <= 20:
                print(f"FAIL {t} -> {sym}: {type(e).__name__}: {e}")
            rows.append({"ticker": t, "yahoo_symbol": sym, "entry_signal": 0, "entry_direction": "SKIP", "why": "download_fail"})
        _sleep(p.pause_sec)

    out = pd.DataFrame(rows)
    # Add deterministic scoring/ranking (does NOT change signal logic)
    out = compute_watch_scores(out, p)

    downloaded_ok = int((out["why"] != "download_fail").sum())

    # Write the full table best-first (ranked). This fixes the "CSV not ranked" issue.
    out_sorted = out.sort_values(
        ["entry_signal", "watch_signal", "watch_score", "watch_rank"],
        ascending=[False, False, False, True],
        kind="mergesort",
    )

    out_path_all = p.out_dir / f"step5_entry_{p.in_csv.stem}.csv"
    out_sorted.to_csv(out_path_all, index=False)

    sig_path = p.out_dir / f"step5_signals_{p.in_csv.stem}.csv"
    if p.scan_days and p.scan_days > 1:
        signals = pd.DataFrame(signal_rows)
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
                "entry_direction", "entry_signal", "watch_direction", "watch_signal", "watch_score", "watch_rank", "last_date",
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

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
