#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

import numpy as np
import pandas as pd

_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

try:
    from utilities.data_access.ohlcv_daily import get_ohlcv_daily
except Exception:
    get_ohlcv_daily = None


def _resolve_path(path_like: str, repo_root: Path) -> Path:
    p = Path(str(path_like)).expanduser()
    if not p.is_absolute():
        p = (repo_root / p).resolve()
    return p


def _norm_direction(value: object) -> str:
    s = str(value or "").strip().upper()
    if s in {"LONG", "L", "BUY"}:
        return "LONG"
    if s in {"SHORT", "S", "SELL"}:
        return "SHORT"
    return ""


def _coalesce_direction(df: pd.DataFrame, *, mode: str) -> tuple[pd.Series, pd.Series, pd.Series, pd.Series, str]:
    final_col = next((c for c in ["step05__final_direction", "final_direction"] if c in df.columns), "")
    legacy_col = next((c for c in ["step05__legacy_direction", "legacy_direction"] if c in df.columns), "")

    final_dir = df[final_col].map(_norm_direction) if final_col else pd.Series("", index=df.index, dtype="object")
    legacy_dir = df[legacy_col].map(_norm_direction) if legacy_col else pd.Series("", index=df.index, dtype="object")

    eff = pd.Series("", index=df.index, dtype="object")
    source = pd.Series("none", index=df.index, dtype="object")

    m = str(mode).strip().lower()
    if m == "legacy_only":
        eff = legacy_dir.copy()
        source = source.mask(legacy_dir.ne(""), "legacy")
        return eff, final_dir, legacy_dir, source, legacy_col

    if m == "final_only":
        eff = final_dir.copy()
        source = source.mask(final_dir.ne(""), "current_final")
        return eff, final_dir, legacy_dir, source, final_col

    # mix_legacy_short_wins
    eff = final_dir.where(final_dir.ne(""), legacy_dir)
    conflict = final_dir.ne("") & legacy_dir.ne("") & final_dir.ne(legacy_dir)
    prefer_legacy_short = conflict & legacy_dir.eq("SHORT")
    eff = eff.mask(prefer_legacy_short, "SHORT")

    source = source.mask(final_dir.ne("") & legacy_dir.eq(""), "current_final")
    source = source.mask(final_dir.eq("") & legacy_dir.ne(""), "legacy")
    source = source.mask(final_dir.ne("") & legacy_dir.ne("") & final_dir.eq(legacy_dir), "both_same")
    source = source.mask(conflict, "both_conflict_prefer_final")
    source = source.mask(prefer_legacy_short, "both_conflict_prefer_legacy_short")
    return eff, final_dir, legacy_dir, source, final_col


def _rolling_slope(series: pd.Series, window: int) -> pd.Series:
    y = pd.to_numeric(series, errors="coerce").astype(float).to_numpy()
    out = np.full(len(y), np.nan, dtype="float64")
    w = int(window)
    if w < 2 or len(y) < w:
        return pd.Series(out, index=series.index)

    x = np.arange(w, dtype="float64")
    xm = float(x.mean())
    denom = float(((x - xm) ** 2).sum())
    if denom <= 0:
        return pd.Series(out, index=series.index)

    wins = np.lib.stride_tricks.sliding_window_view(y, window_shape=w)
    valid = np.isfinite(wins).all(axis=1)
    slopes = np.full(len(wins), np.nan, dtype="float64")
    if valid.any():
        wins_v = wins[valid]
        ym_v = wins_v.mean(axis=1)
        num_v = ((wins_v - ym_v[:, None]) * (x - xm)).sum(axis=1)
        slopes[valid] = num_v / denom
    out[w - 1 :] = slopes
    return pd.Series(out, index=series.index)


def _wilder_atr(g: pd.DataFrame, period: int = 14) -> pd.Series:
    prev_close = g["close"].shift(1)
    tr = pd.concat(
        [
            (g["high"] - g["low"]).abs(),
            (g["high"] - prev_close).abs(),
            (g["low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1.0 / float(period), adjust=False, min_periods=int(period)).mean()


def _compute_rsi_wilder(close: pd.Series, period: int = 14) -> pd.Series:
    c = pd.to_numeric(close, errors="coerce").astype(float)
    n = max(1, int(period))
    out = pd.Series(np.nan, index=c.index, dtype="float64")
    if len(c) <= n:
        return out

    delta = c.diff().to_numpy(dtype=float)
    gains = np.where(delta > 0.0, delta, 0.0)
    losses = np.where(delta < 0.0, -delta, 0.0)

    seed_g = gains[1 : n + 1]
    seed_l = losses[1 : n + 1]
    if seed_g.size < n or seed_l.size < n:
        return out

    avg_gain = float(np.nanmean(seed_g))
    avg_loss = float(np.nanmean(seed_l))
    if not np.isfinite(avg_gain) or not np.isfinite(avg_loss):
        return out

    if avg_loss == 0.0 and avg_gain == 0.0:
        out.iloc[n] = 50.0
    elif avg_loss == 0.0:
        out.iloc[n] = 100.0
    elif avg_gain == 0.0:
        out.iloc[n] = 0.0
    else:
        rs = avg_gain / avg_loss
        out.iloc[n] = 100.0 - (100.0 / (1.0 + rs))

    for i in range(n + 1, len(c)):
        g = float(gains[i])
        l = float(losses[i])
        if not np.isfinite(g) or not np.isfinite(l):
            continue
        avg_gain = ((avg_gain * (n - 1)) + g) / n
        avg_loss = ((avg_loss * (n - 1)) + l) / n
        if avg_loss == 0.0 and avg_gain == 0.0:
            out.iloc[i] = 50.0
        elif avg_loss == 0.0:
            out.iloc[i] = 100.0
        elif avg_gain == 0.0:
            out.iloc[i] = 0.0
        else:
            rs = avg_gain / avg_loss
            out.iloc[i] = 100.0 - (100.0 / (1.0 + rs))

    return out


def _compute_ema_derivative_features_from_ohlcv(
    signal_df: pd.DataFrame,
    *,
    ema_span: int,
    slope_window: int,
    atr_period: int,
    rsi_slope_window: int,
) -> pd.DataFrame:
    if get_ohlcv_daily is None:
        raise RuntimeError("OHLCV accessor unavailable: utilities.data_access.ohlcv_daily.get_ohlcv_daily")

    px = signal_df[["ticker", "signal_date"]].copy()
    px["ticker"] = px["ticker"].astype(str).str.upper().str.strip()
    px["signal_date"] = pd.to_datetime(px["signal_date"], errors="coerce").dt.normalize()
    px = px[px["ticker"].ne("") & px["signal_date"].notna()].copy()
    px = px.drop_duplicates(["ticker", "signal_date"], keep="last")
    if px.empty:
        return pd.DataFrame(
            columns=[
                "ticker",
                "signal_date",
                "v6e_S",
                "v6e_A",
                "v6e_rsi14",
                "v6e_rsi_slope",
                "v6e_rsi_accel",
                "v6e_atr14",
                "v6e_vol_norm",
                "t_ret",
                "t_minus_1_ret",
                "t_minus_2_ret",
                "t_minus_3_ret",
                "t_minus_4_ret",
                "t_minus_5_ret",
            ]
        )

    tickers = sorted(px["ticker"].unique().tolist())
    min_sig = pd.to_datetime(px["signal_date"], errors="coerce").dropna().min()
    max_sig = pd.to_datetime(px["signal_date"], errors="coerce").dropna().max()
    if pd.isna(min_sig) or pd.isna(max_sig):
        return pd.DataFrame(
            columns=[
                "ticker",
                "signal_date",
                "v6e_S",
                "v6e_A",
                "v6e_rsi14",
                "v6e_rsi_slope",
                "v6e_rsi_accel",
                "v6e_atr14",
                "v6e_vol_norm",
                "t_ret",
                "t_minus_1_ret",
                "t_minus_2_ret",
                "t_minus_3_ret",
                "t_minus_4_ret",
                "t_minus_5_ret",
            ]
        )

    preload = int(max(ema_span, slope_window, atr_period) + 80)
    start_fetch = (min_sig - pd.tseries.offsets.BDay(preload)).date()
    end_fetch = max_sig.date()

    bars = get_ohlcv_daily(
        tickers=tickers,
        start_date=start_fetch,
        end_date=end_fetch,
        provider_preference=None,
        source_order_override=["cache", "db", "vendor"],
        allow_db_writes=False,
    )
    if bars is None or bars.empty:
        return pd.DataFrame(
            columns=[
                "ticker",
                "signal_date",
                "v6e_S",
                "v6e_A",
                "v6e_rsi14",
                "v6e_rsi_slope",
                "v6e_rsi_accel",
                "v6e_atr14",
                "v6e_vol_norm",
                "t_ret",
                "t_minus_1_ret",
                "t_minus_2_ret",
                "t_minus_3_ret",
                "t_minus_4_ret",
                "t_minus_5_ret",
            ]
        )

    bars = bars.copy()
    bars["ticker"] = bars["ticker"].astype(str).str.upper().str.strip()
    bars["date"] = pd.to_datetime(bars["date"], errors="coerce").dt.normalize()
    for c in ["high", "low", "close"]:
        bars[c] = pd.to_numeric(bars[c], errors="coerce")
    bars = bars[bars["ticker"].ne("") & bars["date"].notna() & bars["close"].gt(0.0)].copy()
    bars = bars.dropna(subset=["high", "low", "close"]).sort_values(["ticker", "date"], kind="mergesort")
    bars = bars.drop_duplicates(["ticker", "date"], keep="last")

    parts: list[pd.DataFrame] = []
    for ticker, grp in bars.groupby("ticker", sort=False):
        g = grp.copy().sort_values("date", kind="mergesort")
        log_close = np.log(g["close"])
        ema = log_close.ewm(span=int(ema_span), adjust=False, min_periods=int(ema_span)).mean()
        slope = _rolling_slope(ema, window=int(slope_window))
        accel = slope.diff()

        atr = _wilder_atr(g, period=int(atr_period))
        vol_norm = atr / g["close"]

        with np.errstate(divide="ignore", invalid="ignore"):
            s_norm = slope / vol_norm
            a_norm = accel / vol_norm

        rsi14 = _compute_rsi_wilder(g["close"], period=14)
        rsi_slope = _rolling_slope(rsi14, window=int(rsi_slope_window))
        rsi_accel = rsi_slope.diff()

        g["v6e_S"] = pd.to_numeric(s_norm, errors="coerce")
        g["v6e_A"] = pd.to_numeric(a_norm, errors="coerce")
        g["v6e_atr14"] = pd.to_numeric(atr, errors="coerce")
        g["v6e_vol_norm"] = pd.to_numeric(vol_norm, errors="coerce")
        g["v6e_rsi14"] = pd.to_numeric(rsi14, errors="coerce")
        g["v6e_rsi_slope"] = pd.to_numeric(rsi_slope, errors="coerce")
        g["v6e_rsi_accel"] = pd.to_numeric(rsi_accel, errors="coerce")
        # Match legacy research convention used by v6 validators:
        # t_ret is close-to-close return on signal day; t_minus_k_ret are lagged
        # close-to-close returns from prior trading sessions.
        daily_ret = pd.to_numeric(g["close"], errors="coerce").pct_change()
        g["t_ret"] = pd.to_numeric(daily_ret, errors="coerce")
        g["t_minus_1_ret"] = pd.to_numeric(daily_ret.shift(1), errors="coerce")
        g["t_minus_2_ret"] = pd.to_numeric(daily_ret.shift(2), errors="coerce")
        g["t_minus_3_ret"] = pd.to_numeric(daily_ret.shift(3), errors="coerce")
        g["t_minus_4_ret"] = pd.to_numeric(daily_ret.shift(4), errors="coerce")
        g["t_minus_5_ret"] = pd.to_numeric(daily_ret.shift(5), errors="coerce")
        parts.append(
            g[
                [
                    "ticker",
                    "date",
                    "v6e_S",
                    "v6e_A",
                    "v6e_rsi14",
                    "v6e_rsi_slope",
                    "v6e_rsi_accel",
                    "v6e_atr14",
                    "v6e_vol_norm",
                    "t_ret",
                    "t_minus_1_ret",
                    "t_minus_2_ret",
                    "t_minus_3_ret",
                    "t_minus_4_ret",
                    "t_minus_5_ret",
                ]
            ]
        )

    if not parts:
        return pd.DataFrame(
            columns=[
                "ticker",
                "signal_date",
                "v6e_S",
                "v6e_A",
                "v6e_rsi14",
                "v6e_rsi_slope",
                "v6e_rsi_accel",
                "v6e_atr14",
                "v6e_vol_norm",
                "t_ret",
                "t_minus_1_ret",
                "t_minus_2_ret",
                "t_minus_3_ret",
                "t_minus_4_ret",
                "t_minus_5_ret",
            ]
        )

    out = pd.concat(parts, ignore_index=True).rename(columns={"date": "signal_date"})
    out = out[out["signal_date"].between(min_sig, max_sig, inclusive="both")]
    return out


def _build_v6e(
    df: pd.DataFrame,
    *,
    direction_mode: str,
    ema_span: int,
    slope_window: int,
    atr_period: int,
    rsi_slope_window: int,
    theta_s: float,
    long_a_min: float,
    short_a_max: float,
    use_rsi_gate: bool,
    long_rsi_min: float,
    long_rsi_max: float | None,
    short_rsi_max: float,
    use_rsi_deriv_gate: bool,
    long_rsi_slope_min: float,
    long_rsi_accel_min: float,
    short_rsi_slope_max: float,
    short_rsi_accel_max: float,
    require_entry_signal: bool,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict[str, Any]]:
    lag_ret_cols = [
        "t_ret",
        "t_minus_1_ret",
        "t_minus_2_ret",
        "t_minus_3_ret",
        "t_minus_4_ret",
        "t_minus_5_ret",
    ]
    out = df.copy()
    if "ticker" not in out.columns and "step05__ticker" in out.columns:
        out["ticker"] = out["step05__ticker"]
    if "signal_date" not in out.columns and "step05__signal_date" in out.columns:
        out["signal_date"] = out["step05__signal_date"]
    if "signal_key" not in out.columns:
        out["signal_key"] = out.index.astype(str)
    out["ticker"] = out["ticker"].astype(str).str.upper().str.strip()
    out["signal_date"] = pd.to_datetime(out["signal_date"], errors="coerce").dt.normalize()

    feat = _compute_ema_derivative_features_from_ohlcv(
        out,
        ema_span=int(ema_span),
        slope_window=int(slope_window),
        atr_period=int(atr_period),
        rsi_slope_window=int(rsi_slope_window),
    )
    # Preserve lag-return columns from input when already present.
    # This avoids merge suffix collisions and keeps upstream-calculated values.
    feat_merge = feat.copy()
    for c in lag_ret_cols:
        if c in out.columns and c in feat_merge.columns:
            feat_merge = feat_merge.drop(columns=[c])
    out = out.merge(feat_merge, on=["ticker", "signal_date"], how="left")

    eff, final_dir, legacy_dir, source, direction_col = _coalesce_direction(out, mode=str(direction_mode).strip().lower())
    out["v6e_final_direction"] = eff
    out["v6e_final_direction_source"] = source
    out["v6e_final_direction_raw"] = final_dir
    out["v6e_legacy_direction_raw"] = legacy_dir

    entry_col = ""
    if "step05__entry_signal_effective" in out.columns:
        entry_col = "step05__entry_signal_effective"
    elif "entry_signal_effective" in out.columns:
        entry_col = "entry_signal_effective"

    if bool(require_entry_signal) and entry_col:
        entry_mask = pd.to_numeric(out[entry_col], errors="coerce").fillna(0).eq(1)
    else:
        entry_mask = pd.Series(True, index=out.index)

    base_mask = entry_mask & out["v6e_final_direction"].isin(["LONG", "SHORT"])
    long_rule = base_mask & out["v6e_final_direction"].eq("LONG") & out["v6e_S"].gt(float(theta_s)) & out["v6e_A"].ge(float(long_a_min))
    short_rule = base_mask & out["v6e_final_direction"].eq("SHORT") & out["v6e_S"].lt(-float(theta_s)) & out["v6e_A"].le(float(short_a_max))

    if bool(use_rsi_gate):
        long_rsi_pass = out["v6e_rsi14"].ge(float(long_rsi_min))
        if long_rsi_max is not None:
            long_rsi_pass = long_rsi_pass & out["v6e_rsi14"].le(float(long_rsi_max))
        short_rsi_pass = out["v6e_rsi14"].le(float(short_rsi_max))
        long_rule = long_rule & long_rsi_pass
        short_rule = short_rule & short_rsi_pass

    if bool(use_rsi_deriv_gate):
        long_rsi_deriv_pass = out["v6e_rsi_slope"].ge(float(long_rsi_slope_min)) & out["v6e_rsi_accel"].ge(float(long_rsi_accel_min))
        short_rsi_deriv_pass = out["v6e_rsi_slope"].le(float(short_rsi_slope_max)) & out["v6e_rsi_accel"].le(float(short_rsi_accel_max))
        long_rule = long_rule & long_rsi_deriv_pass
        short_rule = short_rule & short_rsi_deriv_pass

    signal_mask = long_rule | short_rule
    out["v6e_signal"] = signal_mask
    out["v6e_direction"] = ""
    out.loc[long_rule, "v6e_direction"] = "LONG"
    out.loc[short_rule, "v6e_direction"] = "SHORT"
    out["v6e_rule_name"] = "EMA_SLOPE_ACCEL_ATR"

    out["v6e_block_reason"] = ""
    blocked = base_mask & (~signal_mask)
    out.loc[blocked & out[["v6e_S", "v6e_A"]].isna().any(axis=1), "v6e_block_reason"] = "feature_missing"
    out.loc[blocked & out["v6e_final_direction"].eq("LONG") & out["v6e_S"].le(float(theta_s)), "v6e_block_reason"] = (
        out["v6e_block_reason"].mask(out["v6e_block_reason"].eq(""), "long_S_below_threshold")
    )
    out.loc[blocked & out["v6e_final_direction"].eq("SHORT") & out["v6e_S"].ge(-float(theta_s)), "v6e_block_reason"] = (
        out["v6e_block_reason"].mask(out["v6e_block_reason"].eq(""), "short_S_above_threshold")
    )
    out.loc[blocked & out["v6e_final_direction"].eq("LONG") & out["v6e_A"].lt(float(long_a_min)), "v6e_block_reason"] = (
        out["v6e_block_reason"].mask(out["v6e_block_reason"].eq(""), "long_A_below_threshold")
    )
    out.loc[blocked & out["v6e_final_direction"].eq("SHORT") & out["v6e_A"].gt(float(short_a_max)), "v6e_block_reason"] = (
        out["v6e_block_reason"].mask(out["v6e_block_reason"].eq(""), "short_A_above_threshold")
    )
    if bool(use_rsi_gate):
        out.loc[blocked & out["v6e_final_direction"].eq("LONG") & out["v6e_rsi14"].lt(float(long_rsi_min)), "v6e_block_reason"] = (
            out["v6e_block_reason"].mask(out["v6e_block_reason"].eq(""), "long_rsi_below_min")
        )
        if long_rsi_max is not None:
            out.loc[blocked & out["v6e_final_direction"].eq("LONG") & out["v6e_rsi14"].gt(float(long_rsi_max)), "v6e_block_reason"] = (
                out["v6e_block_reason"].mask(out["v6e_block_reason"].eq(""), "long_rsi_above_max")
            )
        out.loc[blocked & out["v6e_final_direction"].eq("SHORT") & out["v6e_rsi14"].gt(float(short_rsi_max)), "v6e_block_reason"] = (
            out["v6e_block_reason"].mask(out["v6e_block_reason"].eq(""), "short_rsi_above_max")
        )
    if bool(use_rsi_deriv_gate):
        out.loc[blocked & out["v6e_final_direction"].eq("LONG") & out["v6e_rsi_slope"].lt(float(long_rsi_slope_min)), "v6e_block_reason"] = (
            out["v6e_block_reason"].mask(out["v6e_block_reason"].eq(""), "long_rsi_slope_below_min")
        )
        out.loc[blocked & out["v6e_final_direction"].eq("LONG") & out["v6e_rsi_accel"].lt(float(long_rsi_accel_min)), "v6e_block_reason"] = (
            out["v6e_block_reason"].mask(out["v6e_block_reason"].eq(""), "long_rsi_accel_below_min")
        )
        out.loc[blocked & out["v6e_final_direction"].eq("SHORT") & out["v6e_rsi_slope"].gt(float(short_rsi_slope_max)), "v6e_block_reason"] = (
            out["v6e_block_reason"].mask(out["v6e_block_reason"].eq(""), "short_rsi_slope_above_max")
        )
        out.loc[blocked & out["v6e_final_direction"].eq("SHORT") & out["v6e_rsi_accel"].gt(float(short_rsi_accel_max)), "v6e_block_reason"] = (
            out["v6e_block_reason"].mask(out["v6e_block_reason"].eq(""), "short_rsi_accel_above_max")
        )
    out.loc[blocked & out["v6e_block_reason"].eq(""), "v6e_block_reason"] = "blocked_other"

    candidates = out[base_mask].copy().sort_values(["signal_date", "ticker", "signal_key"], kind="mergesort")
    allowed = candidates[candidates["v6e_signal"]].copy()
    rejected = candidates[~candidates["v6e_signal"]].copy()

    def _perf_payload(frame: pd.DataFrame) -> dict[str, Any]:
        payload: dict[str, Any] = {"rows": int(len(frame))}
        if frame.empty:
            return payload
        for h in [1, 2, 3, 4, 5, 10]:
            col = f"{h}d_ret"
            if col not in frame.columns:
                payload[f"n_{h}d"] = 0
                payload[f"win_{h}d_pct"] = None
                payload[f"avg_{h}d_pct"] = None
                continue
            raw = pd.to_numeric(frame[col], errors="coerce")
            signed = np.where(frame["v6e_direction"].eq("SHORT"), -raw, raw)
            signed = pd.Series(signed, index=frame.index).dropna()
            payload[f"n_{h}d"] = int(len(signed))
            payload[f"win_{h}d_pct"] = float((signed > 0).mean() * 100.0) if len(signed) else None
            payload[f"avg_{h}d_pct"] = float(signed.mean() * 100.0) if len(signed) else None
            payload[f"max_win_{h}d_pct"] = float(signed.max() * 100.0) if len(signed) else None
            payload[f"max_loss_{h}d_pct"] = float(signed.min() * 100.0) if len(signed) else None
        return payload

    summary = {
        "input_rows": int(len(df)),
        "candidate_rows": int(len(candidates)),
        "allowed_rows": int(len(allowed)),
        "blocked_rows": int(len(rejected)),
        "allowed_long": int(allowed["v6e_direction"].eq("LONG").sum()),
        "allowed_short": int(allowed["v6e_direction"].eq("SHORT").sum()),
        "direction_mode": str(direction_mode).strip().lower(),
        "direction_col": direction_col,
        "entry_col": entry_col,
        "require_entry_signal": bool(require_entry_signal),
        "ema_span": int(ema_span),
        "slope_window": int(slope_window),
        "atr_period": int(atr_period),
        "rsi_slope_window": int(rsi_slope_window),
        "theta_s": float(theta_s),
        "long_a_min": float(long_a_min),
        "short_a_max": float(short_a_max),
        "use_rsi_gate": bool(use_rsi_gate),
        "long_rsi_min": float(long_rsi_min),
        "long_rsi_max": float(long_rsi_max) if long_rsi_max is not None else None,
        "short_rsi_max": float(short_rsi_max),
        "use_rsi_deriv_gate": bool(use_rsi_deriv_gate),
        "long_rsi_slope_min": float(long_rsi_slope_min),
        "long_rsi_accel_min": float(long_rsi_accel_min),
        "short_rsi_slope_max": float(short_rsi_slope_max),
        "short_rsi_accel_max": float(short_rsi_accel_max),
        "performance_all_allowed": _perf_payload(allowed),
        "performance_long_allowed": _perf_payload(allowed[allowed["v6e_direction"].eq("LONG")].copy()),
        "performance_short_allowed": _perf_payload(allowed[allowed["v6e_direction"].eq("SHORT")].copy()),
    }
    return out, allowed, rejected, summary


def main() -> None:
    parser = argparse.ArgumentParser(description="V6 EMA slope+acceleration filter with ATR-normalized derivatives.")
    parser.add_argument("--input", required=True, type=str, help="Input hd_parameter_analysis CSV/Parquet.")
    parser.add_argument("--output-annotated", type=str, default="", help="Output CSV for full input rows + V6 EMA columns.")
    parser.add_argument("--output-signals", type=str, default="", help="Output CSV for allowed V6 EMA signals.")
    parser.add_argument("--output-blocked", type=str, default="", help="Output CSV for blocked V6 EMA candidates.")
    parser.add_argument("--output-summary", type=str, default="", help="Output JSON summary path.")
    parser.add_argument(
        "--direction-mode",
        type=str,
        default="final_only",
        choices=["mix_legacy_short_wins", "final_only", "legacy_only"],
        help="Direction stream mode.",
    )
    parser.add_argument("--ema-span", type=int, default=10, help="EMA span on log(close).")
    parser.add_argument("--slope-window", type=int, default=5, help="OLS window for slope of EMA series.")
    parser.add_argument("--atr-period", type=int, default=14, help="ATR period for normalization.")
    parser.add_argument("--rsi-slope-window", type=int, default=3, help="OLS window for RSI slope/acceleration.")
    parser.add_argument("--theta-s", type=float, default=0.25, help="Slope threshold on normalized S.")
    parser.add_argument("--long-a-min", type=float, default=0.0, help="LONG requires A >= this.")
    parser.add_argument("--short-a-max", type=float, default=0.0, help="SHORT requires A <= this.")
    parser.add_argument("--no-rsi-gate", action="store_true", help="Disable RSI gating.")
    parser.add_argument("--long-rsi-min", type=float, default=45.0, help="LONG RSI minimum.")
    parser.add_argument("--long-rsi-max", type=float, default=80.0, help="LONG RSI maximum (set empty to disable).")
    parser.add_argument("--short-rsi-max", type=float, default=30.0, help="SHORT RSI maximum.")
    parser.add_argument("--use-rsi-deriv-gate", action="store_true", help="Enable RSI slope+acceleration gating.")
    parser.add_argument("--long-rsi-slope-min", type=float, default=0.0, help="LONG requires RSI slope >= this.")
    parser.add_argument("--long-rsi-accel-min", type=float, default=0.0, help="LONG requires RSI accel >= this.")
    parser.add_argument("--short-rsi-slope-max", type=float, default=0.0, help="SHORT requires RSI slope <= this.")
    parser.add_argument("--short-rsi-accel-max", type=float, default=0.0, help="SHORT requires RSI accel <= this.")
    parser.add_argument("--no-entry-gate", action="store_true", help="Do not require step05 entry signal effective=1.")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[3]
    input_path = _resolve_path(args.input, repo_root)
    if not input_path.exists():
        raise FileNotFoundError(f"Input not found: {input_path}")

    if input_path.suffix.lower() == ".parquet":
        inp = pd.read_parquet(input_path).copy()
    else:
        inp = pd.read_csv(input_path, low_memory=False).copy()

    long_rsi_max = None
    if args.long_rsi_max is not None and str(args.long_rsi_max).strip() != "":
        long_rsi_max = float(args.long_rsi_max)

    annotated, allowed, blocked, summary = _build_v6e(
        inp,
        direction_mode=str(args.direction_mode).strip().lower(),
        ema_span=int(args.ema_span),
        slope_window=int(args.slope_window),
        atr_period=int(args.atr_period),
        rsi_slope_window=int(args.rsi_slope_window),
        theta_s=float(args.theta_s),
        long_a_min=float(args.long_a_min),
        short_a_max=float(args.short_a_max),
        use_rsi_gate=not bool(args.no_rsi_gate),
        long_rsi_min=float(args.long_rsi_min),
        long_rsi_max=long_rsi_max,
        short_rsi_max=float(args.short_rsi_max),
        use_rsi_deriv_gate=bool(args.use_rsi_deriv_gate),
        long_rsi_slope_min=float(args.long_rsi_slope_min),
        long_rsi_accel_min=float(args.long_rsi_accel_min),
        short_rsi_slope_max=float(args.short_rsi_slope_max),
        short_rsi_accel_max=float(args.short_rsi_accel_max),
        require_entry_signal=not bool(args.no_entry_gate),
    )

    stem = input_path.stem
    default_annotated = input_path.parent / f"{stem}_v6e_annotated.csv"
    default_signals = input_path.parent / f"{stem}_v6e_signals.csv"
    default_blocked = input_path.parent / f"{stem}_v6e_blocked.csv"
    default_summary = input_path.parent / f"{stem}_v6e_summary.json"

    out_annotated = _resolve_path(args.output_annotated, repo_root) if str(args.output_annotated).strip() else default_annotated
    out_signals = _resolve_path(args.output_signals, repo_root) if str(args.output_signals).strip() else default_signals
    out_blocked = _resolve_path(args.output_blocked, repo_root) if str(args.output_blocked).strip() else default_blocked
    out_summary = _resolve_path(args.output_summary, repo_root) if str(args.output_summary).strip() else default_summary

    out_annotated.parent.mkdir(parents=True, exist_ok=True)
    out_signals.parent.mkdir(parents=True, exist_ok=True)
    out_blocked.parent.mkdir(parents=True, exist_ok=True)
    out_summary.parent.mkdir(parents=True, exist_ok=True)

    annotated.to_csv(out_annotated, index=False)
    allowed.to_csv(out_signals, index=False)
    blocked.to_csv(out_blocked, index=False)
    out_summary.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print(f"Input rows: {summary['input_rows']}")
    print(f"Direction mode: {summary['direction_mode']}")
    print(f"Candidates: {summary['candidate_rows']}")
    print(f"Allowed V6E rows: {summary['allowed_rows']} (LONG={summary['allowed_long']}, SHORT={summary['allowed_short']})")
    print(f"Blocked V6E rows: {summary['blocked_rows']}")
    print(f"EMA span: {summary['ema_span']} | slope_window: {summary['slope_window']} | atr_period: {summary['atr_period']}")
    print(f"S threshold: {summary['theta_s']} | long A min: {summary['long_a_min']} | short A max: {summary['short_a_max']}")
    print(f"RSI gate: {summary['use_rsi_gate']} (LONG {summary['long_rsi_min']}..{summary['long_rsi_max']}, SHORT <= {summary['short_rsi_max']})")
    print(
        "RSI derivative gate: "
        f"{summary['use_rsi_deriv_gate']} "
        f"(w={summary['rsi_slope_window']}; LONG slope>= {summary['long_rsi_slope_min']}, accel>= {summary['long_rsi_accel_min']}; "
        f"SHORT slope<= {summary['short_rsi_slope_max']}, accel<= {summary['short_rsi_accel_max']})"
    )
    print(f"Wrote annotated: {out_annotated}")
    print(f"Wrote signals: {out_signals}")
    print(f"Wrote blocked: {out_blocked}")
    print(f"Wrote summary: {out_summary}")


if __name__ == "__main__":
    main()
