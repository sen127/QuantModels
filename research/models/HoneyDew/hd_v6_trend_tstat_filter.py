#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

import numpy as np
import pandas as pd

# Ensure repo-root imports work when script is executed directly.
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


def _coalesce_direction(
    df: pd.DataFrame,
    *,
    mode: str,
) -> tuple[pd.Series, pd.Series, pd.Series, pd.Series, str]:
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


def _rolling_slope_tstat(log_prices: np.ndarray, window: int) -> tuple[np.ndarray, np.ndarray]:
    n = int(len(log_prices))
    out_t = np.full(n, np.nan, dtype="float64")
    out_b = np.full(n, np.nan, dtype="float64")
    if n < window or window < 3:
        return out_t, out_b

    y = np.asarray(log_prices, dtype="float64")
    if not np.isfinite(y).all():
        return out_t, out_b

    x = np.arange(window, dtype="float64")
    sx = float(x.sum())
    sx2 = float((x * x).sum())
    sxx = float(sx2 - (sx * sx) / float(window))
    den = float(window * sx2 - sx * sx)
    if den <= 0 or sxx <= 0:
        return out_t, out_b

    wins = np.lib.stride_tricks.sliding_window_view(y, window_shape=window)
    sy = wins.sum(axis=1)
    sxy = (wins * x).sum(axis=1)
    sy2 = (wins * wins).sum(axis=1)

    b = (float(window) * sxy - sx * sy) / den
    a = (sy - b * sx) / float(window)

    # SSE via sums to avoid reconstructing full fitted windows.
    sse = sy2 + float(window) * (a * a) + (b * b) * sx2 + 2.0 * a * b * sx - 2.0 * a * sy - 2.0 * b * sxy
    sse = np.maximum(sse, 0.0)
    dof = float(window - 2)
    with np.errstate(divide="ignore", invalid="ignore"):
        se_b = np.sqrt((sse / dof) / sxx)
        tstat = b / se_b

    # Flat windows can create se=0. Keep NaN in those cases.
    tstat = np.where(np.isfinite(tstat), tstat, np.nan)
    b = np.where(np.isfinite(b), b, np.nan)

    out_t[window - 1 :] = tstat
    out_b[window - 1 :] = b
    return out_t, out_b


def _compute_trend_table_from_signal_snapshot(
    df: pd.DataFrame,
    *,
    window: int,
    ticker_col: str,
    date_col: str,
    close_col: str,
) -> pd.DataFrame:
    px = df[[ticker_col, date_col, close_col]].copy()
    px = px.rename(columns={ticker_col: "ticker", date_col: "signal_date", close_col: "close_ref"})
    px["ticker"] = px["ticker"].astype(str).str.upper().str.strip()
    px["signal_date"] = pd.to_datetime(px["signal_date"], errors="coerce").dt.normalize()
    px["close_ref"] = pd.to_numeric(px["close_ref"], errors="coerce")
    px = px[px["ticker"].ne("") & px["signal_date"].notna() & px["close_ref"].notna() & px["close_ref"].gt(0.0)].copy()
    px = px.sort_values(["ticker", "signal_date"], kind="mergesort")
    px = px.drop_duplicates(["ticker", "signal_date"], keep="last")

    parts: list[pd.DataFrame] = []
    for ticker, grp in px.groupby("ticker", sort=False):
        g = grp.copy()
        logp = np.log(g["close_ref"].to_numpy(dtype="float64"))
        tstat, slope = _rolling_slope_tstat(logp, window=int(window))
        g["v6t_trend_tstat"] = tstat
        g["v6t_trend_slope"] = slope
        parts.append(g[["ticker", "signal_date", "v6t_trend_tstat", "v6t_trend_slope"]])

    if not parts:
        return pd.DataFrame(columns=["ticker", "signal_date", "v6t_trend_tstat", "v6t_trend_slope"])
    return pd.concat(parts, ignore_index=True)


def _compute_trend_table_from_ohlcv(
    signal_df: pd.DataFrame,
    *,
    window: int,
    liq_window: int,
    source_order_override: list[str] | None = None,
) -> pd.DataFrame:
    if get_ohlcv_daily is None:
        raise RuntimeError("OHLCV accessor unavailable: utilities.data_access.ohlcv_daily.get_ohlcv_daily")

    px = signal_df[["ticker", "signal_date"]].copy()
    px["ticker"] = px["ticker"].astype(str).str.upper().str.strip()
    px["signal_date"] = pd.to_datetime(px["signal_date"], errors="coerce").dt.normalize()
    px = px[px["ticker"].ne("") & px["signal_date"].notna()].copy()
    px = px.drop_duplicates(["ticker", "signal_date"], keep="last")
    if px.empty:
        return pd.DataFrame(columns=["ticker", "signal_date", "v6t_trend_tstat", "v6t_trend_slope", "v6t_med_dollar_vol20"])

    tickers = sorted(px["ticker"].unique().tolist())
    min_sig = pd.to_datetime(px["signal_date"], errors="coerce").dropna().min()
    max_sig = pd.to_datetime(px["signal_date"], errors="coerce").dropna().max()
    if pd.isna(min_sig) or pd.isna(max_sig):
        return pd.DataFrame(columns=["ticker", "signal_date", "v6t_trend_tstat", "v6t_trend_slope", "v6t_med_dollar_vol20"])

    preload = int(max(window, liq_window) + 40)
    start_fetch = (min_sig - pd.tseries.offsets.BDay(preload)).date()
    end_fetch = max_sig.date()

    bars = get_ohlcv_daily(
        tickers=tickers,
        start_date=start_fetch,
        end_date=end_fetch,
        provider_preference=None,
        source_order_override=source_order_override if source_order_override is not None else ["cache", "db"],
        allow_db_writes=False,
    )
    if bars is None or bars.empty:
        return pd.DataFrame(columns=["ticker", "signal_date", "v6t_trend_tstat", "v6t_trend_slope", "v6t_med_dollar_vol20"])

    bars = bars.copy()
    bars["ticker"] = bars["ticker"].astype(str).str.upper().str.strip()
    bars["date"] = pd.to_datetime(bars["date"], errors="coerce").dt.normalize()
    bars["close"] = pd.to_numeric(bars["close"], errors="coerce")
    bars["volume"] = pd.to_numeric(bars["volume"], errors="coerce")
    bars = bars[bars["ticker"].ne("") & bars["date"].notna() & bars["close"].gt(0.0) & bars["volume"].notna()].copy()
    bars = bars.sort_values(["ticker", "date"], kind="mergesort")
    bars = bars.drop_duplicates(["ticker", "date"], keep="last")

    parts: list[pd.DataFrame] = []
    for ticker, grp in bars.groupby("ticker", sort=False):
        g = grp.copy()
        logp = np.log(g["close"].to_numpy(dtype="float64"))
        tstat, slope = _rolling_slope_tstat(logp, window=int(window))
        g["v6t_trend_tstat"] = tstat
        g["v6t_trend_slope"] = slope
        # Liquidity proxy: rolling median dollar volume over liq_window bars.
        dollar_vol = g["close"] * g["volume"]
        g["v6t_med_dollar_vol20"] = dollar_vol.rolling(window=int(liq_window), min_periods=int(liq_window)).median()
        parts.append(g[["ticker", "date", "v6t_trend_tstat", "v6t_trend_slope", "v6t_med_dollar_vol20"]])

    if not parts:
        return pd.DataFrame(columns=["ticker", "signal_date", "v6t_trend_tstat", "v6t_trend_slope", "v6t_med_dollar_vol20"])

    out = pd.concat(parts, ignore_index=True)
    out = out.rename(columns={"date": "signal_date"})
    out = out[out["signal_date"].between(min_sig, max_sig, inclusive="both")]
    return out


def _trend_category(
    t: pd.Series,
    *,
    strong_up: float,
    up: float,
    down: float,
    strong_down: float,
) -> pd.Series:
    out = pd.Series("MISSING", index=t.index, dtype="object")
    out = out.mask(t.ge(float(strong_up)), "STRONG_UPTREND")
    out = out.mask(t.lt(float(strong_up)) & t.ge(float(up)), "UPTREND_FORMING")
    out = out.mask(t.lt(float(up)) & t.gt(float(down)), "SIDEWAYS")
    out = out.mask(t.le(float(down)) & t.gt(float(strong_down)), "DOWNTREND_FORMING")
    out = out.mask(t.le(float(strong_down)), "STRONG_DOWNTREND")
    return out


def _build_v6t(
    df: pd.DataFrame,
    *,
    direction_mode: str,
    signal_mode: str,
    window: int,
    strong_up: float,
    up: float,
    down: float,
    strong_down: float,
    long_tstat_min: float,
    short_tstat_max: float,
    trend_source: str,
    liq_window: int,
    use_liquidity_gate: bool,
    min_med_dollar_vol: float,
    use_rsi_gate: bool,
    long_rsi_min: float,
    long_rsi_max: float | None,
    short_rsi_max: float,
    short_rsi_high_min: float | None,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict[str, Any]]:
    out = df.copy()
    if "ticker" not in out.columns and "step05__ticker" in out.columns:
        out["ticker"] = out["step05__ticker"]
    if "signal_date" not in out.columns and "step05__signal_date" in out.columns:
        out["signal_date"] = out["step05__signal_date"]
    if "signal_key" not in out.columns:
        out["signal_key"] = out.index.astype(str)
    out["ticker"] = out["ticker"].astype(str).str.upper().str.strip()
    out["signal_date"] = pd.to_datetime(out["signal_date"], errors="coerce").dt.normalize()

    close_col = next((c for c in ["step05__last_close", "last_close", "step02__last_close"] if c in out.columns), "")
    if not close_col:
        raise ValueError("No close price column found. Expected one of: step05__last_close, last_close, step02__last_close")

    trend_src = str(trend_source).strip().lower()
    if trend_src == "ohlcv_daily":
        trend_tbl = _compute_trend_table_from_ohlcv(
            out,
            window=int(window),
            liq_window=int(liq_window),
            source_order_override=["cache", "db"],
        )
    else:
        trend_tbl = _compute_trend_table_from_signal_snapshot(
            out,
            window=int(window),
            ticker_col="ticker",
            date_col="signal_date",
            close_col=close_col,
        )
    out = out.merge(trend_tbl, on=["ticker", "signal_date"], how="left")
    if "v6t_med_dollar_vol20" not in out.columns:
        out["v6t_med_dollar_vol20"] = np.nan

    eff, final_dir, legacy_dir, source, direction_col = _coalesce_direction(out, mode=str(direction_mode).strip().lower())
    out["v6t_final_direction"] = eff
    out["v6t_final_direction_source"] = source
    out["v6t_final_direction_raw"] = final_dir
    out["v6t_legacy_direction_raw"] = legacy_dir

    entry_col = ""
    if "step05__entry_signal_effective" in out.columns:
        entry_col = "step05__entry_signal_effective"
    elif "entry_signal_effective" in out.columns:
        entry_col = "entry_signal_effective"
    elif "step05__entry_signal" in out.columns:
        entry_col = "step05__entry_signal"
    elif "entry_signal" in out.columns:
        entry_col = "entry_signal"

    if entry_col:
        entry_mask = pd.to_numeric(out[entry_col], errors="coerce").fillna(0).eq(1)
    else:
        entry_mask = pd.Series(True, index=out.index)

    out["v6t_trend_window"] = int(window)
    out["v6t_trend_category"] = _trend_category(
        out["v6t_trend_tstat"],
        strong_up=float(strong_up),
        up=float(up),
        down=float(down),
        strong_down=float(strong_down),
    )
    rsi_col = next((c for c in ["rsi_14", "step05__rsi_14", "rsi14", "rsi"] if c in out.columns), "")
    if rsi_col:
        out["v6t_rsi14"] = pd.to_numeric(out[rsi_col], errors="coerce")
    else:
        out["v6t_rsi14"] = np.nan

    m = str(signal_mode).strip().lower()
    if m == "trend_only":
        base_mask = entry_mask
        long_rule = base_mask & out["v6t_trend_tstat"].ge(float(long_tstat_min))
        short_rule = base_mask & out["v6t_trend_tstat"].le(float(short_tstat_max))
    else:
        base_mask = entry_mask & out["v6t_final_direction"].isin(["LONG", "SHORT"])
        long_rule = base_mask & out["v6t_final_direction"].eq("LONG") & out["v6t_trend_tstat"].ge(float(long_tstat_min))
        short_rule = base_mask & out["v6t_final_direction"].eq("SHORT") & out["v6t_trend_tstat"].le(float(short_tstat_max))

    long_rsi_pass = pd.Series(True, index=out.index)
    short_rsi_pass = pd.Series(True, index=out.index)
    if bool(use_rsi_gate):
        long_rsi_pass = out["v6t_rsi14"].ge(float(long_rsi_min))
        if long_rsi_max is not None:
            long_rsi_pass = long_rsi_pass & out["v6t_rsi14"].le(float(long_rsi_max))

        short_rsi_pass = out["v6t_rsi14"].le(float(short_rsi_max))
        if short_rsi_high_min is not None:
            short_rsi_pass = short_rsi_pass | out["v6t_rsi14"].ge(float(short_rsi_high_min))

        long_rule = long_rule & long_rsi_pass
        short_rule = short_rule & short_rsi_pass
    if bool(use_liquidity_gate):
        long_rule = long_rule & out["v6t_med_dollar_vol20"].ge(float(min_med_dollar_vol))
        short_rule = short_rule & out["v6t_med_dollar_vol20"].ge(float(min_med_dollar_vol))

    signal_mask = long_rule | short_rule
    out["v6t_signal"] = signal_mask
    out["v6t_direction"] = ""
    out.loc[long_rule, "v6t_direction"] = "LONG"
    out.loc[short_rule, "v6t_direction"] = "SHORT"
    out["v6t_rule_name"] = "TREND_TSTAT_LOGREG"
    out["v6t_block_reason"] = ""

    blocked = base_mask & (~signal_mask)
    out.loc[blocked & out["v6t_trend_tstat"].isna(), "v6t_block_reason"] = "trend_missing"
    if m == "stream_gated":
        out.loc[blocked & out["v6t_final_direction"].eq("LONG") & out["v6t_trend_tstat"].lt(float(long_tstat_min)), "v6t_block_reason"] = (
            out["v6t_block_reason"].mask(out["v6t_block_reason"].eq(""), "long_trend_below_min")
        )
        out.loc[blocked & out["v6t_final_direction"].eq("SHORT") & out["v6t_trend_tstat"].gt(float(short_tstat_max)), "v6t_block_reason"] = (
            out["v6t_block_reason"].mask(out["v6t_block_reason"].eq(""), "short_trend_above_max")
        )
    if bool(use_rsi_gate):
        out.loc[
            blocked & out["v6t_final_direction"].eq("LONG") & (~long_rsi_pass),
            "v6t_block_reason",
        ] = out["v6t_block_reason"].mask(out["v6t_block_reason"].eq(""), "long_rsi_out_of_band")
        out.loc[
            blocked & out["v6t_final_direction"].eq("SHORT") & (~short_rsi_pass),
            "v6t_block_reason",
        ] = out["v6t_block_reason"].mask(out["v6t_block_reason"].eq(""), "short_rsi_not_extreme")
    if bool(use_liquidity_gate):
        out.loc[blocked & out["v6t_med_dollar_vol20"].lt(float(min_med_dollar_vol)), "v6t_block_reason"] = (
            out["v6t_block_reason"].mask(out["v6t_block_reason"].eq(""), "low_liquidity")
        )
    out.loc[blocked & out["v6t_block_reason"].eq(""), "v6t_block_reason"] = "trend_sideways"

    candidates = out[base_mask].copy().sort_values(["signal_date", "ticker", "signal_key"], kind="mergesort")
    allowed = candidates[candidates["v6t_signal"]].copy()
    rejected = candidates[~candidates["v6t_signal"]].copy()

    def _perf_payload(frame: pd.DataFrame) -> dict[str, Any]:
        payload: dict[str, Any] = {"rows": int(len(frame))}
        if frame.empty:
            return payload
        for h in [4, 5, 10]:
            col = f"{h}d_ret"
            if col not in frame.columns:
                payload[f"n_{h}d"] = 0
                payload[f"win_{h}d_pct"] = None
                payload[f"avg_{h}d_pct"] = None
                continue
            raw = pd.to_numeric(frame[col], errors="coerce")
            signed = np.where(frame["v6t_direction"].eq("SHORT"), -raw, raw)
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
        "allowed_long": int(allowed["v6t_direction"].eq("LONG").sum()),
        "allowed_short": int(allowed["v6t_direction"].eq("SHORT").sum()),
        "direction_mode": str(direction_mode).strip().lower(),
        "signal_mode": m,
        "direction_col": direction_col,
        "entry_col": entry_col,
        "close_col": close_col,
        "rsi_col": rsi_col,
        "trend_source": trend_src,
        "trend_window": int(window),
        "liq_window": int(liq_window),
        "use_liquidity_gate": bool(use_liquidity_gate),
        "min_med_dollar_vol": float(min_med_dollar_vol),
        "strong_up": float(strong_up),
        "up": float(up),
        "down": float(down),
        "strong_down": float(strong_down),
        "long_tstat_min": float(long_tstat_min),
        "short_tstat_max": float(short_tstat_max),
        "use_rsi_gate": bool(use_rsi_gate),
        "long_rsi_min": float(long_rsi_min),
        "long_rsi_max": float(long_rsi_max) if long_rsi_max is not None else None,
        "short_rsi_max": float(short_rsi_max),
        "short_rsi_high_min": float(short_rsi_high_min) if short_rsi_high_min is not None else None,
        "trend_category_counts_candidates": (
            candidates["v6t_trend_category"].value_counts(dropna=False).to_dict() if not candidates.empty else {}
        ),
        "trend_category_counts_allowed": (
            allowed["v6t_trend_category"].value_counts(dropna=False).to_dict() if not allowed.empty else {}
        ),
        "performance_all_allowed": _perf_payload(allowed),
        "performance_long_allowed": _perf_payload(allowed[allowed["v6t_direction"].eq("LONG")].copy()),
        "performance_short_allowed": _perf_payload(allowed[allowed["v6t_direction"].eq("SHORT")].copy()),
    }
    return out, allowed, rejected, summary


def main() -> None:
    parser = argparse.ArgumentParser(description="V6 trend filter with regression slope t-stat on log price.")
    parser.add_argument("--input", required=True, type=str, help="Input hd_parameter_analysis CSV/Parquet.")
    parser.add_argument("--output-annotated", type=str, default="", help="Output CSV for full input rows + V6 trend columns.")
    parser.add_argument("--output-signals", type=str, default="", help="Output CSV for allowed V6 trend signals.")
    parser.add_argument("--output-blocked", type=str, default="", help="Output CSV for blocked V6 trend candidates.")
    parser.add_argument("--output-summary", type=str, default="", help="Output JSON summary path.")
    parser.add_argument(
        "--direction-mode",
        type=str,
        default="final_only",
        choices=["mix_legacy_short_wins", "final_only", "legacy_only"],
        help="Direction stream mode for stream_gated signals.",
    )
    parser.add_argument(
        "--signal-mode",
        type=str,
        default="stream_gated",
        choices=["stream_gated", "trend_only"],
        help="stream_gated: trend must agree with selected direction stream; trend_only: trend t-stat decides side.",
    )
    parser.add_argument("--trend-window", type=int, default=20, help="Rolling window length for log-price regression.")
    parser.add_argument(
        "--trend-source",
        type=str,
        default="ohlcv_daily",
        choices=["ohlcv_daily", "signal_close"],
        help="Source for trend calculation: ohlcv_daily (recommended) or signal_close (snapshot fallback).",
    )
    parser.add_argument("--liq-window", type=int, default=20, help="Rolling window for median dollar volume.")
    parser.add_argument("--no-liquidity-gate", action="store_true", help="Disable median-dollar-volume filter.")
    parser.add_argument("--min-med-dollar-vol", type=float, default=10_000_000.0, help="Minimum rolling median dollar volume.")
    parser.add_argument("--strong-up", type=float, default=2.0, help="Category threshold for strong uptrend.")
    parser.add_argument("--up", type=float, default=1.0, help="Category threshold for uptrend forming.")
    parser.add_argument("--down", type=float, default=-1.0, help="Category threshold for downtrend forming upper bound.")
    parser.add_argument("--strong-down", type=float, default=-2.0, help="Category threshold for strong downtrend.")
    parser.add_argument("--long-tstat-min", type=float, default=1.5, help="LONG pass threshold on trend t-stat.")
    parser.add_argument("--short-tstat-max", type=float, default=-1.5, help="SHORT pass threshold on trend t-stat.")
    parser.add_argument("--use-rsi-gate", action="store_true", help="Also enforce RSI gate on top of trend t-stat.")
    parser.add_argument("--long-rsi-min", type=float, default=55.0, help="When RSI gate is on, LONG requires RSI >= this.")
    parser.add_argument("--long-rsi-max", type=float, default=None, help="Optional LONG upper bound: LONG requires RSI <= this.")
    parser.add_argument("--short-rsi-max", type=float, default=30.0, help="When RSI gate is on, SHORT lower-extreme bound: SHORT requires RSI <= this.")
    parser.add_argument("--short-rsi-high-min", type=float, default=None, help="Optional SHORT upper-extreme bound: SHORT also allowed when RSI >= this.")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[3]
    input_path = _resolve_path(args.input, repo_root)
    if not input_path.exists():
        raise FileNotFoundError(f"Input not found: {input_path}")

    if input_path.suffix.lower() == ".parquet":
        inp = pd.read_parquet(input_path).copy()
    else:
        inp = pd.read_csv(input_path, low_memory=False).copy()

    annotated, allowed, blocked, summary = _build_v6t(
        inp,
        direction_mode=str(args.direction_mode).strip().lower(),
        signal_mode=str(args.signal_mode).strip().lower(),
        window=int(args.trend_window),
        strong_up=float(args.strong_up),
        up=float(args.up),
        down=float(args.down),
        strong_down=float(args.strong_down),
        long_tstat_min=float(args.long_tstat_min),
        short_tstat_max=float(args.short_tstat_max),
        trend_source=str(args.trend_source).strip().lower(),
        liq_window=int(args.liq_window),
        use_liquidity_gate=not bool(args.no_liquidity_gate),
        min_med_dollar_vol=float(args.min_med_dollar_vol),
        use_rsi_gate=bool(args.use_rsi_gate),
        long_rsi_min=float(args.long_rsi_min),
        long_rsi_max=(float(args.long_rsi_max) if args.long_rsi_max is not None else None),
        short_rsi_max=float(args.short_rsi_max),
        short_rsi_high_min=(float(args.short_rsi_high_min) if args.short_rsi_high_min is not None else None),
    )

    default_annotated = input_path.parent / f"{input_path.stem}_v6t_annotated.csv"
    default_signals = input_path.parent / f"{input_path.stem}_v6t_signals.csv"
    default_blocked = input_path.parent / f"{input_path.stem}_v6t_blocked.csv"
    default_summary = input_path.parent / f"{input_path.stem}_v6t_summary.json"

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
    print(f"Signal mode: {summary['signal_mode']}")
    print(f"Candidates (direction + entry): {summary['candidate_rows']}")
    print(f"Allowed V6T rows: {summary['allowed_rows']} (LONG={summary['allowed_long']}, SHORT={summary['allowed_short']})")
    print(f"Blocked V6T rows: {summary['blocked_rows']}")
    print(f"Direction source: {summary['direction_col']}")
    print(f"Entry source: {summary['entry_col']}")
    print(f"Price source: {summary['close_col']}")
    print(f"Trend source: {summary.get('trend_source','')}")
    print(f"Liquidity gate: {summary.get('use_liquidity_gate', False)} (med_dollar_vol{summary.get('liq_window')} >= {summary.get('min_med_dollar_vol')})")
    print(f"RSI source: {summary.get('rsi_col','')}")
    if summary.get("use_rsi_gate", False):
        print(
            "RSI gate: True "
            f"(LONG in [{summary.get('long_rsi_min')}, {summary.get('long_rsi_max')}], "
            f"SHORT <= {summary.get('short_rsi_max')} or >= {summary.get('short_rsi_high_min')})"
        )
    else:
        print("RSI gate: False")
    print(f"Wrote annotated: {out_annotated}")
    print(f"Wrote signals: {out_signals}")
    print(f"Wrote blocked: {out_blocked}")
    print(f"Wrote summary: {out_summary}")


if __name__ == "__main__":
    main()
