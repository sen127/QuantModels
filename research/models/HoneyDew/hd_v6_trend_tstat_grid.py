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

from utilities.data_access.ohlcv_daily import get_ohlcv_daily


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


def _resolve_direction(df: pd.DataFrame, mode: str) -> tuple[pd.Series, str]:
    final_col = next((c for c in ["step05__final_direction", "final_direction"] if c in df.columns), "")
    legacy_col = next((c for c in ["step05__legacy_direction", "legacy_direction"] if c in df.columns), "")
    final_dir = df[final_col].map(_norm_direction) if final_col else pd.Series("", index=df.index, dtype="object")
    legacy_dir = df[legacy_col].map(_norm_direction) if legacy_col else pd.Series("", index=df.index, dtype="object")

    m = str(mode).strip().lower()
    if m == "legacy_only":
        return legacy_dir, legacy_col
    if m == "mix_legacy_short_wins":
        eff = final_dir.where(final_dir.ne(""), legacy_dir)
        conflict = final_dir.ne("") & legacy_dir.ne("") & final_dir.ne(legacy_dir)
        eff = eff.mask(conflict & legacy_dir.eq("SHORT"), "SHORT")
        return eff, final_col
    return final_dir, final_col


def _rolling_slope_tstat(log_prices: np.ndarray, window: int) -> np.ndarray:
    n = int(len(log_prices))
    out_t = np.full(n, np.nan, dtype="float64")
    if n < window or window < 3:
        return out_t

    y = np.asarray(log_prices, dtype="float64")
    if not np.isfinite(y).all():
        return out_t

    x = np.arange(window, dtype="float64")
    sx = float(x.sum())
    sx2 = float((x * x).sum())
    sxx = float(sx2 - (sx * sx) / float(window))
    den = float(window * sx2 - sx * sx)
    if den <= 0 or sxx <= 0:
        return out_t

    wins = np.lib.stride_tricks.sliding_window_view(y, window_shape=window)
    sy = wins.sum(axis=1)
    sxy = (wins * x).sum(axis=1)
    sy2 = (wins * wins).sum(axis=1)

    b = (float(window) * sxy - sx * sy) / den
    a = (sy - b * sx) / float(window)
    sse = sy2 + float(window) * (a * a) + (b * b) * sx2 + 2.0 * a * b * sx - 2.0 * a * sy - 2.0 * b * sxy
    sse = np.maximum(sse, 0.0)
    dof = float(window - 2)
    with np.errstate(divide="ignore", invalid="ignore"):
        se_b = np.sqrt((sse / dof) / sxx)
        tstat = b / se_b
    out_t[window - 1 :] = np.where(np.isfinite(tstat), tstat, np.nan)
    return out_t


def _compute_tstats_by_window(
    signal_df: pd.DataFrame,
    windows: list[int],
    liq_window: int,
) -> pd.DataFrame:
    px = signal_df[["ticker", "signal_date"]].copy()
    px["ticker"] = px["ticker"].astype(str).str.upper().str.strip()
    px["signal_date"] = pd.to_datetime(px["signal_date"], errors="coerce").dt.normalize()
    px = px[px["ticker"].ne("") & px["signal_date"].notna()].copy()
    px = px.drop_duplicates(["ticker", "signal_date"], keep="last")
    if px.empty:
        cols = ["ticker", "signal_date", f"med_dollar_vol{int(liq_window)}"] + [f"tstat_{w}" for w in windows]
        return pd.DataFrame(columns=cols)

    tickers = sorted(px["ticker"].unique().tolist())
    min_sig = pd.to_datetime(px["signal_date"], errors="coerce").dropna().min()
    max_sig = pd.to_datetime(px["signal_date"], errors="coerce").dropna().max()
    preload = int(max(windows) + 40)
    start_fetch = (min_sig - pd.tseries.offsets.BDay(preload)).date()
    end_fetch = max_sig.date()

    bars = get_ohlcv_daily(
        tickers=tickers,
        start_date=start_fetch,
        end_date=end_fetch,
        provider_preference=None,
        source_order_override=["cache", "db"],
        allow_db_writes=False,
    )
    if bars is None or bars.empty:
        cols = ["ticker", "signal_date", f"med_dollar_vol{int(liq_window)}"] + [f"tstat_{w}" for w in windows]
        return pd.DataFrame(columns=cols)

    bars = bars.copy()
    bars["ticker"] = bars["ticker"].astype(str).str.upper().str.strip()
    bars["date"] = pd.to_datetime(bars["date"], errors="coerce").dt.normalize()
    bars["close"] = pd.to_numeric(bars["close"], errors="coerce")
    bars = bars[bars["ticker"].ne("") & bars["date"].notna() & bars["close"].gt(0.0)].copy()
    bars = bars.sort_values(["ticker", "date"], kind="mergesort")
    bars = bars.drop_duplicates(["ticker", "date"], keep="last")

    parts: list[pd.DataFrame] = []
    for ticker, grp in bars.groupby("ticker", sort=False):
        g = grp.copy()
        logp = np.log(g["close"].to_numpy(dtype="float64"))
        g["dollar_vol"] = g["close"] * pd.to_numeric(g["volume"], errors="coerce")
        g[f"med_dollar_vol{int(liq_window)}"] = g["dollar_vol"].rolling(
            window=int(liq_window),
            min_periods=int(liq_window),
        ).median()
        for w in windows:
            g[f"tstat_{w}"] = _rolling_slope_tstat(logp, int(w))
        keep = ["ticker", "date", f"med_dollar_vol{int(liq_window)}"] + [f"tstat_{w}" for w in windows]
        parts.append(g[keep])

    out = (
        pd.concat(parts, ignore_index=True)
        if parts
        else pd.DataFrame(columns=["ticker", "date", f"med_dollar_vol{int(liq_window)}"] + [f"tstat_{w}" for w in windows])
    )
    out = out.rename(columns={"date": "signal_date"})
    out = out[out["signal_date"].between(min_sig, max_sig, inclusive="both")]
    return out


def _signed_ret(frame: pd.DataFrame, horizon: int) -> pd.Series:
    col = f"{horizon}d_ret"
    raw = pd.to_numeric(frame[col], errors="coerce")
    signed = raw.copy()
    signed[frame["base_direction"].eq("SHORT")] = -raw[frame["base_direction"].eq("SHORT")]
    return signed


def _perf_row(frame: pd.DataFrame, *, horizon: int, side: str, window: int, threshold: float, sign_confirm: bool, slow_window: int | None) -> dict[str, Any]:
    if side == "LONG":
        sub = frame[frame["base_direction"].eq("LONG")]
    elif side == "SHORT":
        sub = frame[frame["base_direction"].eq("SHORT")]
    else:
        sub = frame
    s = _signed_ret(sub, horizon).dropna()
    if s.empty:
        return {
            "window": int(window),
            "threshold": float(threshold),
            "sign_confirm": bool(sign_confirm),
            "slow_window": int(slow_window) if slow_window is not None else None,
            "horizon_days": int(horizon),
            "side": side,
            "n": 0,
            "win_rate_pct": None,
            "avg_ret_pct": None,
            "median_ret_pct": None,
            "worst_5pct_ret": None,
            "max_win_pct": None,
            "max_loss_pct": None,
        }
    return {
        "window": int(window),
        "threshold": float(threshold),
        "sign_confirm": bool(sign_confirm),
        "slow_window": int(slow_window) if slow_window is not None else None,
        "horizon_days": int(horizon),
        "side": side,
        "n": int(len(s)),
        "win_rate_pct": float((s > 0).mean() * 100.0),
        "avg_ret_pct": float(s.mean() * 100.0),
        "median_ret_pct": float(s.median() * 100.0),
        "worst_5pct_ret": float(s.quantile(0.05) * 100.0),
        "max_win_pct": float(s.max() * 100.0),
        "max_loss_pct": float(s.min() * 100.0),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Grid search trend t-stat windows/thresholds for 2-4 day swings.")
    ap.add_argument("--input", required=True, type=str, help="Input hd_parameter_analysis CSV/Parquet.")
    ap.add_argument("--out-dir", type=str, default="", help="Output folder.")
    ap.add_argument(
        "--direction-mode",
        type=str,
        default="final_only",
        choices=["final_only", "legacy_only", "mix_legacy_short_wins"],
        help="Direction source stream.",
    )
    ap.add_argument("--windows", type=str, default="5,8,10,13,20", help="Comma-separated trend windows.")
    ap.add_argument("--thresholds", type=str, default="0.5,1.0,1.5,2.0", help="Comma-separated |t| thresholds.")
    ap.add_argument("--horizons", type=str, default="2,3,4", help="Comma-separated return horizons in days.")
    ap.add_argument("--liq-window", type=int, default=20, help="Rolling window for median dollar volume.")
    ap.add_argument(
        "--liq-thresholds",
        type=str,
        default="10000000,25000000,50000000",
        help="Comma-separated median dollar-volume thresholds (USD).",
    )
    ap.add_argument("--run-sign-confirm", action="store_true", help="Also run fast/slow sign-confirm mode.")
    ap.add_argument("--slow-window", type=int, default=20, help="Slow window used when --run-sign-confirm is on.")
    args = ap.parse_args()

    repo_root = Path(__file__).resolve().parents[3]
    inp = _resolve_path(args.input, repo_root)
    if not inp.exists():
        raise FileNotFoundError(f"Input not found: {inp}")

    if inp.suffix.lower() == ".parquet":
        df = pd.read_parquet(inp).copy()
    else:
        df = pd.read_csv(inp, low_memory=False).copy()

    windows = sorted({int(x.strip()) for x in str(args.windows).split(",") if str(x).strip()})
    thresholds = sorted({float(x.strip()) for x in str(args.thresholds).split(",") if str(x).strip()})
    horizons = sorted({int(x.strip()) for x in str(args.horizons).split(",") if str(x).strip()})
    liq_thresholds = sorted({float(x.strip()) for x in str(args.liq_thresholds).split(",") if str(x).strip()})
    if not windows or not thresholds or not horizons:
        raise ValueError("windows/thresholds/horizons must be non-empty")
    if not liq_thresholds:
        raise ValueError("liq-thresholds must be non-empty")

    if "ticker" not in df.columns and "step05__ticker" in df.columns:
        df["ticker"] = df["step05__ticker"]
    if "signal_date" not in df.columns and "step05__signal_date" in df.columns:
        df["signal_date"] = df["step05__signal_date"]

    base_dir, dir_col = _resolve_direction(df, str(args.direction_mode).strip().lower())
    entry_col = "step05__entry_signal_effective" if "step05__entry_signal_effective" in df.columns else "step05__entry_signal"
    entry = pd.to_numeric(df.get(entry_col, 0), errors="coerce").fillna(0).eq(1)

    work = df.copy()
    work["ticker"] = work["ticker"].astype(str).str.upper().str.strip()
    work["signal_date"] = pd.to_datetime(work["signal_date"], errors="coerce").dt.normalize()
    work["base_direction"] = base_dir
    work = work[entry & work["base_direction"].isin(["LONG", "SHORT"]) & work["ticker"].ne("") & work["signal_date"].notna()].copy()

    t_tbl = _compute_tstats_by_window(
        work,
        windows=windows if (not args.run_sign_confirm) else sorted(set(windows + [int(args.slow_window)])),
        liq_window=int(args.liq_window),
    )
    work = work.merge(t_tbl, on=["ticker", "signal_date"], how="left")
    liq_col = f"med_dollar_vol{int(args.liq_window)}"

    out_dir = _resolve_path(args.out_dir, repo_root) if str(args.out_dir).strip() else (
        inp.parent / "v6" / "trend_tstat" / f"grid_{args.direction_mode}_no_liq_no_rsi"
    )
    out_dir.mkdir(parents=True, exist_ok=True)

    rows: list[dict[str, Any]] = []
    combo_rows: list[dict[str, Any]] = []

    for liq in liq_thresholds:
        liq_mask = pd.to_numeric(work[liq_col], errors="coerce").ge(float(liq))
        for w in windows:
            tcol = f"tstat_{w}"
            for thr in thresholds:
                base_mask = (
                    liq_mask
                    & (
                        (work["base_direction"].eq("LONG") & pd.to_numeric(work[tcol], errors="coerce").ge(float(thr)))
                        | (work["base_direction"].eq("SHORT") & pd.to_numeric(work[tcol], errors="coerce").le(float(-thr)))
                    )
                )
                sel = work[base_mask].copy()
                combo_rows.append(
                    {
                        "liq_threshold": float(liq),
                        "window": int(w),
                        "threshold": float(thr),
                        "sign_confirm": False,
                        "slow_window": None,
                        "allowed_total": int(len(sel)),
                        "allowed_long": int(sel["base_direction"].eq("LONG").sum()),
                        "allowed_short": int(sel["base_direction"].eq("SHORT").sum()),
                    }
                )
                for h in horizons:
                    rows.append(
                        {
                            **_perf_row(sel, horizon=h, side="ALL", window=w, threshold=thr, sign_confirm=False, slow_window=None),
                            "liq_threshold": float(liq),
                        }
                    )
                    rows.append(
                        {
                            **_perf_row(sel, horizon=h, side="LONG", window=w, threshold=thr, sign_confirm=False, slow_window=None),
                            "liq_threshold": float(liq),
                        }
                    )
                    rows.append(
                        {
                            **_perf_row(sel, horizon=h, side="SHORT", window=w, threshold=thr, sign_confirm=False, slow_window=None),
                            "liq_threshold": float(liq),
                        }
                    )

                if bool(args.run_sign_confirm):
                    scol = f"tstat_{int(args.slow_window)}"
                    c_mask = (
                        liq_mask
                        & (
                            (work["base_direction"].eq("LONG") & pd.to_numeric(work[tcol], errors="coerce").ge(float(thr)) & pd.to_numeric(work[scol], errors="coerce").gt(0.0))
                            | (work["base_direction"].eq("SHORT") & pd.to_numeric(work[tcol], errors="coerce").le(float(-thr)) & pd.to_numeric(work[scol], errors="coerce").lt(0.0))
                        )
                    )
                    sel2 = work[c_mask].copy()
                    combo_rows.append(
                        {
                            "liq_threshold": float(liq),
                            "window": int(w),
                            "threshold": float(thr),
                            "sign_confirm": True,
                            "slow_window": int(args.slow_window),
                            "allowed_total": int(len(sel2)),
                            "allowed_long": int(sel2["base_direction"].eq("LONG").sum()),
                            "allowed_short": int(sel2["base_direction"].eq("SHORT").sum()),
                        }
                    )
                    for h in horizons:
                        rows.append(
                            {
                                **_perf_row(
                                    sel2,
                                    horizon=h,
                                    side="ALL",
                                    window=w,
                                    threshold=thr,
                                    sign_confirm=True,
                                    slow_window=int(args.slow_window),
                                ),
                                "liq_threshold": float(liq),
                            }
                        )
                        rows.append(
                            {
                                **_perf_row(
                                    sel2,
                                    horizon=h,
                                    side="LONG",
                                    window=w,
                                    threshold=thr,
                                    sign_confirm=True,
                                    slow_window=int(args.slow_window),
                                ),
                                "liq_threshold": float(liq),
                            }
                        )
                        rows.append(
                            {
                                **_perf_row(
                                    sel2,
                                    horizon=h,
                                    side="SHORT",
                                    window=w,
                                    threshold=thr,
                                    sign_confirm=True,
                                    slow_window=int(args.slow_window),
                                ),
                                "liq_threshold": float(liq),
                            }
                        )

    perf_df = pd.DataFrame(rows)
    combo_df = pd.DataFrame(combo_rows)
    result = perf_df.merge(combo_df, on=["liq_threshold", "window", "threshold", "sign_confirm", "slow_window"], how="left")

    result_path = out_dir / "grid_performance.csv"
    result.to_csv(result_path, index=False)

    # Build a compact leaderboard for quick review.
    leader = (
        result[result["side"].eq("ALL") & result["horizon_days"].eq(4)]
        .sort_values(["win_rate_pct", "n"], ascending=[False, False], kind="mergesort")
        .head(30)
        .copy()
    )
    leader_path = out_dir / "grid_leaderboard_4d_all.csv"
    leader.to_csv(leader_path, index=False)

    meta = {
        "input": str(inp),
        "direction_mode": str(args.direction_mode).strip().lower(),
        "direction_col": dir_col,
        "entry_col": entry_col,
        "rows_input": int(len(df)),
        "rows_candidates": int(len(work)),
        "windows": windows,
        "thresholds": thresholds,
        "horizons": horizons,
        "liq_window": int(args.liq_window),
        "liq_thresholds": liq_thresholds,
        "run_sign_confirm": bool(args.run_sign_confirm),
        "slow_window": int(args.slow_window),
        "output_grid": str(result_path),
        "output_leaderboard_4d_all": str(leader_path),
    }
    meta_path = out_dir / "grid_meta.json"
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")

    print(f"Candidates: {meta['rows_candidates']}")
    print(f"Wrote grid: {result_path}")
    print(f"Wrote leaderboard: {leader_path}")
    print(f"Wrote meta: {meta_path}")


if __name__ == "__main__":
    main()
