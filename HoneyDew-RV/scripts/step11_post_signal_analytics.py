#!/usr/bin/env python3
"""HoneyDew Step 11: Post-signal analytics.

Goal
- Ingest enriched Step 5 ledger (beta, mcap, float, ownership, sector, etc.).
- Compute forward returns, max runup/drawdown (MFE/MAE), and days-to-target.
- Analyze signal stability (Side/Regime/Lane flips) and repeat-signal campaigns.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd


# -----------------------------
# Config and helpers
# -----------------------------

DEFAULT_CAMPAIGN_GAP_BDAYS = 20


def _today_str() -> str:
    return dt.date.today().isoformat()


def _ensure_dir(p: Path) -> None:
    p.mkdir(parents=True, exist_ok=True)


def _to_date_series(s: pd.Series) -> pd.Series:
    x = pd.to_datetime(s, errors="coerce")
    return x.dt.date


def _as_float(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s, errors="coerce")


def _safe_col(df: pd.DataFrame, *names: str) -> Optional[str]:
    cols = set(df.columns)
    for n in names:
        if n in cols:
            return n
    return None


def _infer_tier_from_any(df: pd.DataFrame, signals_path: str) -> pd.Series:
    c = _safe_col(df, "tier", "tier_mode", "universe", "tier_val")
    if c is not None:
        return df[c].astype(str).str.upper()

    stem = Path(signals_path).stem.upper()
    if "_T1" in stem or stem.endswith("T1"):
        return pd.Series(["T1"] * len(df), index=df.index)
    if "_T2" in stem or stem.endswith("T2"):
        return pd.Series(["T2"] * len(df), index=df.index)
    return pd.Series([np.nan] * len(df), index=df.index)


def _infer_model_version(df: pd.DataFrame) -> pd.Series:
    c = _safe_col(df, "model_version", "version")
    if c is not None:
        return df[c].astype(str)
    return pd.Series(["v1"] * len(df), index=df.index)


def _infer_run_id(df: pd.DataFrame) -> pd.Series:
    c = _safe_col(df, "run_id")
    if c is not None:
        return df[c].astype(str)
    return pd.Series([np.nan] * len(df), index=df.index)


def _infer_run_date(df: pd.DataFrame, signals_path: str) -> pd.Series:
    c = _safe_col(df, "run_date", "asof_date", "run_dt")
    if c is not None:
        return _to_date_series(df[c])

    m = re.search(r"(20\d{2}-\d{2}-\d{2})", Path(signals_path).name)
    if m:
        d = dt.date.fromisoformat(m.group(1))
        return pd.Series([d] * len(df), index=df.index)

    return pd.Series([np.nan] * len(df), index=df.index)


# -----------------------------
# OHLCV loading
# -----------------------------

@dataclass
class PriceFrame:
    ticker: str
    df: pd.DataFrame


def _read_ohlcv_from_cache(cache_dir: Path, ticker: str) -> Optional[pd.DataFrame]:
    candidates: List[Path] = []
    t = ticker.upper()
    for suf in [".parquet", ".csv"]:
        candidates.append(cache_dir / f"{t}{suf}")
        candidates.append(cache_dir / f"{t}_daily{suf}")

    for p in candidates:
        if p.exists():
            return _load_ohlcv_file(p)

    try:
        for p in cache_dir.rglob("*"):
            if p.is_file() and p.suffix.lower() in {".csv", ".parquet"}:
                name = p.stem.upper()
                if name == t or name == f"{t}_DAILY":
                    return _load_ohlcv_file(p)
    except Exception:
        return None
    return None


def _load_ohlcv_file(path: Path) -> Optional[pd.DataFrame]:
    try:
        if path.suffix.lower() == ".parquet":
            df = pd.read_parquet(path)
        else:
            df = pd.read_csv(path)
    except Exception:
        return None

    if df is None or df.empty:
        return None

    date_col = _safe_col(df, "date", "Date", "datetime", "timestamp")
    if date_col is None:
        return None

    df = df.copy()
    df[date_col] = pd.to_datetime(df[date_col], errors="coerce").dt.date
    df = df.dropna(subset=[date_col])

    close_col = _safe_col(df, "adj_close", "Adj Close", "close", "Close")
    if close_col is None:
        return None

    rename = {date_col: "date", close_col: "close"}
    for src, dst in [("open", "open"), ("Open", "open"), ("high", "high"), ("High", "high"), ("low", "low"), ("Low", "low"), ("volume", "volume"), ("Volume", "volume")]:
        if src in df.columns:
            rename[src] = dst

    df = df.rename(columns=rename)
    keep = [c for c in ["date", "open", "high", "low", "close", "volume"] if c in df.columns]
    df = df[keep]
    for c in ["open", "high", "low", "close", "volume"]:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")

    df = df.dropna(subset=["close"]).drop_duplicates(subset=["date"]).sort_values("date")
    if df.empty:
        return None

    df = df.set_index("date")
    return df


def load_prices(cache_dir: Path, tickers: Iterable[str], verbose: bool = False) -> Dict[str, PriceFrame]:
    out: Dict[str, PriceFrame] = {}
    for t in sorted(set([str(x).upper() for x in tickers if pd.notna(x)])):
        df = _read_ohlcv_from_cache(cache_dir, t)
        if df is None or df.empty:
            if verbose:
                print(f"[prices] missing: {t}")
            continue
        out[t] = PriceFrame(ticker=t, df=df)
    return out


# -----------------------------
# Fundamentals enrichment
# -----------------------------

FUND_COLS = [
    "fundamentals_asof", "sector", "industry", "market_cap", "float_shares", 
    "beta_1y", "short_float_pct", "inst_ownership_pct", "insider_ownership_pct"
]

def _load_fundamentals_cache(path: Path) -> pd.DataFrame:
    if path.exists():
        try:
            df = pd.read_parquet(path)
            if "ticker" in df.columns:
                df["ticker"] = df["ticker"].astype(str).str.upper()
            return df
        except Exception:
            pass
    return pd.DataFrame(columns=["ticker"] + FUND_COLS)


def _save_fundamentals_cache(path: Path, df: pd.DataFrame) -> None:
    _ensure_dir(path.parent)
    df = df.copy()
    if "ticker" in df.columns:
        df["ticker"] = df["ticker"].astype(str).str.upper()
    df.to_parquet(path, index=False)


def _try_fetch_fundamentals_yfinance(tickers: List[str], asof: dt.date, verbose: bool = False) -> pd.DataFrame:
    try:
        import yfinance as yf
    except Exception:
        return pd.DataFrame(columns=["ticker"] + FUND_COLS)

    rows = []
    for t in tickers:
        try:
            tk = yf.Ticker(t)
            info = {}
            try:
                inf = tk.info
                if isinstance(inf, dict) and inf:
                    info["sector"] = inf.get("sector")
                    info["industry"] = inf.get("industry")
                    info["market_cap"] = inf.get("marketCap")
                    info["float_shares"] = inf.get("floatShares")
                    info["beta_1y"] = inf.get("beta")
                    sf = inf.get("shortPercentOfFloat")
                    if sf is not None: info["short_float_pct"] = float(sf) * 100.0
                    inst = inf.get("heldPercentInstitutions")
                    if inst is not None: info["inst_ownership_pct"] = float(inst) * 100.0
                    ins = inf.get("heldPercentInsiders")
                    if ins is not None: info["insider_ownership_pct"] = float(ins) * 100.0
            except Exception: pass
            row = {"ticker": t, "fundamentals_asof": asof}
            for c in FUND_COLS:
                if c == "fundamentals_asof": continue
                row[c] = info.get(c)
            rows.append(row)
        except Exception: pass
    return pd.DataFrame(rows) if rows else pd.DataFrame(columns=["ticker"] + FUND_COLS)


def enrich_with_fundamentals(outcomes: pd.DataFrame, fundamentals_cache_path: Path, asof: dt.date, refresh_days: int, verbose: bool = False) -> pd.DataFrame:
    cache = _load_fundamentals_cache(fundamentals_cache_path)
    need = sorted(set(outcomes["ticker"].astype(str).str.upper().tolist()))
    stale = []
    
    # Simple cache logic
    cache_map = {r["ticker"]: r for _, r in cache.iterrows()} if not cache.empty else {}
    for t in need:
        r = cache_map.get(t)
        if r is None: stale.append(t)
        else:
            fad = pd.to_datetime(r.get("fundamentals_asof"), errors="coerce").date()
            if fad is None or (asof - fad).days >= refresh_days:
                stale.append(t)

    if stale:
        fetched = _try_fetch_fundamentals_yfinance(stale, asof=asof, verbose=verbose)
        if not fetched.empty:
            cache = cache[~cache["ticker"].isin(stale)] if not cache.empty else cache
            cache = pd.concat([cache, fetched], ignore_index=True)
            _save_fundamentals_cache(fundamentals_cache_path, cache)

    if cache.empty: return outcomes
    return outcomes.merge(cache[["ticker"] + FUND_COLS], how="left", on="ticker", suffixes=("", "_fund"))


# -----------------------------
# Outcome computation
# -----------------------------

@dataclass
class OutcomeConfig:
    horizons: Tuple[int, ...] = (5, 10, 20)
    window_bdays: int = 60
    targets_pct: Tuple[float, ...] = (10.0, 20.0, 30.0)


def _find_signal_index(dates: List[dt.date], signal_date: dt.date) -> Optional[int]:
    if not dates: return None
    if signal_date <= dates[0]: return 0
    if signal_date > dates[-1]: return None
    import bisect
    idx = bisect.bisect_left(dates, signal_date)
    return idx if idx < len(dates) else None


def _compute_days_to_target(close: np.ndarray, start_idx: int, end_idx: int, targets_pct: Tuple[float, ...], direction: str) -> Dict[str, float]:
    out = {}
    entry = close[start_idx]
    if not np.isfinite(entry) or entry <= 0:
        for t in targets_pct:
            out[f"days_to_{int(t)}pct"] = np.nan
            out[f"hit_{int(t)}pct_{end_idx-start_idx}bdays"] = 0
        return out

    for t in targets_pct:
        tgt = entry * (1.0 - t/100.0) if direction == "SHORT" else entry * (1.0 + t/100.0)
        hit = np.nan
        for k in range(start_idx + 1, end_idx + 1):
            if (direction == "SHORT" and close[k] <= tgt) or (direction == "LONG" and close[k] >= tgt):
                hit = float(k - start_idx)
                break
        out[f"days_to_{int(t)}pct"] = hit
        out[f"hit_{int(t)}pct_{end_idx-start_idx}bdays"] = 0 if np.isnan(hit) else 1
    return out


def compute_outcomes(signals: pd.DataFrame, prices: Dict[str, PriceFrame], cfg: OutcomeConfig, verbose: bool = False) -> pd.DataFrame:
    rows = []
    s = signals.copy()
    s["ticker"] = s["ticker"].astype(str).str.upper()
    s["signal_date"] = _to_date_series(s["signal_date"])
    
    # Standardize side
    side_col = _safe_col(signals, "side", "entry_direction", "behavior_bias")
    s["side"] = s[side_col].astype(str).str.upper() if side_col else "LONG"
    s.loc[s["side"].isin(["BEAR", "SHORT"]), "side"] = "SHORT"
    s.loc[~s["side"].isin(["SHORT"]), "side"] = "LONG"

    for _, r in s.iterrows():
        t, sd = r["ticker"], r["signal_date"]
        pf = prices.get(t)
        if pf is None: continue
        
        idx = _find_signal_index(list(pf.df.index), sd)
        if idx is None: continue
        
        last_idx = min(idx + cfg.window_bdays, len(pf.df) - 1)
        close = pf.df["close"].to_numpy()
        entry_px = close[idx]
        sign = -1.0 if r["side"] == "SHORT" else 1.0

        row = {
            "signal_id": f"{t}|{sd}|{r.get('lane_norm')}|{r.get('entry_regime')}",
            "ticker": t, "signal_date": sd, "side": r["side"],
            "lane_norm": r.get("lane_norm"), "entry_regime": r.get("entry_regime"),
            "tier": r.get("tier")
        }

        # Forward returns
        for h in cfg.horizons:
            j = idx + h
            row[f"fwd_{h}d_ret_pct"] = float(sign * (close[j]/entry_px - 1.0)*100.0) if j < len(close) else np.nan

        # Max favorable/adverse
        window = close[idx : last_idx + 1]
        best = np.nanmin(window) if r["side"] == "SHORT" else np.nanmax(window)
        worst = np.nanmax(window) if r["side"] == "SHORT" else np.nanmin(window)
        
        row["max_runup_ret_pct_60d"] = float((entry_px/best - 1.0)*100.0) if r["side"] == "SHORT" else float((best/entry_px - 1.0)*100.0)
        row["max_dd_ret_pct_60d"] = float((entry_px/worst - 1.0)*100.0) if r["side"] == "SHORT" else float((worst/entry_px - 1.0)*100.0)
        
        row.update(_compute_days_to_target(close, idx, last_idx, cfg.targets_pct, r["side"]))
        rows.append(row)

    return pd.DataFrame(rows)


# -----------------------------
# Repeated-signal and Stability features
# -----------------------------

def add_repeat_features(outcomes: pd.DataFrame, campaign_gap_bdays: int) -> pd.DataFrame:
    """Add repeated-signal features.

    - repeat_count_30d: number of signals in prior 30 calendar days (inclusive) per ticker
    - campaign_id: groups signals into campaigns separated by > campaign_gap_bdays (approx)
    """
    if outcomes.empty:
        return outcomes

    df = outcomes.copy()
    df["ticker"] = df["ticker"].astype(str).str.upper()
    df["signal_date"] = _to_date_series(df["signal_date"])
    df = df.sort_values(["ticker", "signal_date"], kind="mergesort").reset_index(drop=True)

    # repeat count: prior 30 calendar days (inclusive)
    def _repeat_count(g: pd.DataFrame) -> pd.Series:
        d = pd.to_datetime(g["signal_date"], errors="coerce")
        out = np.zeros(len(g), dtype=float)
        for i in range(len(g)):
            if pd.isna(d.iloc[i]):
                out[i] = np.nan
                continue
            start = d.iloc[i] - pd.Timedelta(days=30)
            out[i] = float(((d >= start) & (d <= d.iloc[i])).sum())
        return pd.Series(out, index=g.index)

    df["repeat_count_30d"] = df.groupby("ticker", group_keys=False).apply(_repeat_count)

    # campaign logic (approximate bdays by scaling calendar days)
    prev = df.groupby("ticker")["signal_date"].shift(1)
    gap_days = (pd.to_datetime(df["signal_date"]) - pd.to_datetime(prev)).dt.days
    df["gap_days"] = gap_days.astype(float)
    # 1 bday ~ 1.4 calendar days is a rough average including weekends/holidays
    df["new_campaign"] = (df["gap_days"] > (campaign_gap_bdays * 1.4)).fillna(1).astype(int)
    camp_num = df.groupby("ticker")["new_campaign"].cumsum().astype(int)
    df["campaign_id"] = df["ticker"] + "|C" + camp_num.astype(str)
    df["signals_in_campaign"] = df.groupby("campaign_id")["signal_id"].transform("count")

    return df


def add_signal_change_features(outcomes: pd.DataFrame) -> pd.DataFrame:
    """Per-ticker signal stability diagnostics."""
    if outcomes.empty:
        return outcomes

    df = outcomes.copy()
    df["signal_date"] = _to_date_series(df["signal_date"])

    for c in ["side", "entry_regime", "lane_norm"]:
        if c not in df.columns:
            df[c] = np.nan

    df = df.sort_values(["ticker", "signal_date"], kind="mergesort").reset_index(drop=True)

    df["prev_signal_date"] = df.groupby("ticker")["signal_date"].shift(1)
    df["days_since_prev_signal"] = (
        pd.to_datetime(df["signal_date"]) - pd.to_datetime(df["prev_signal_date"])
    ).dt.days.astype(float)

    df["prev_side"] = df.groupby("ticker")["side"].shift(1)
    df["prev_entry_regime"] = df.groupby("ticker")["entry_regime"].shift(1)
    df["prev_lane_norm"] = df.groupby("ticker")["lane_norm"].shift(1)

    def _flip(curr: pd.Series, prev: pd.Series) -> pd.Series:
        ok = curr.notna() & prev.notna()
        return (ok & (curr.astype(str) != prev.astype(str))).astype(int)

    df["side_flip"] = _flip(df["side"], df["prev_side"])
    df["regime_flip"] = _flip(df["entry_regime"], df["prev_entry_regime"])
    df["lane_flip"] = _flip(df["lane_norm"], df["prev_lane_norm"])
    df["any_flip"] = ((df["side_flip"] == 1) | (df["regime_flip"] == 1) | (df["lane_flip"] == 1)).astype(int)

    return df


# -----------------------------
# Aggregations and Excel
# -----------------------------

def summarize_best_worst(outcomes: pd.DataFrame) -> Dict[str, pd.DataFrame]:
    if outcomes.empty: return {}
    df = outcomes.copy()
    df["win10"] = (df["max_runup_ret_pct_60d"] >= 10).astype(int)
    df["win20"] = (df["max_runup_ret_pct_60d"] >= 20).astype(int)

    def rate(g):
        return pd.Series({"n": len(g), "win10": g["win10"].mean(), "win20": g["win20"].mean(), "med_runup": g["max_runup_ret_pct_60d"].median()})

    out = {}
    for col in ["tier", "entry_regime", "lane_norm", "side_flip", "regime_flip", "lane_flip", "any_flip"]:
        if col in df.columns:
            out[f"by_{col}"] = df.groupby(col, dropna=False).apply(rate).reset_index()
    return out


def write_report_xlsx(path: Path, outcomes: pd.DataFrame, tables: Dict[str, pd.DataFrame]) -> None:
    _ensure_dir(path.parent)
    with pd.ExcelWriter(path, engine="xlsxwriter") as xw:
        outcomes.to_excel(xw, sheet_name="all_outcomes", index=False)
        cols = [
            "signal_id", "ticker", "signal_date", "side", "prev_side", "side_flip",
            "regime_flip", "lane_flip", "days_since_prev_signal", "any_flip",
            "max_runup_ret_pct_60d", "max_dd_ret_pct_60d", "days_to_10pct",
            "days_to_20pct", "days_to_30pct",
        ]
        use_cols = [c for c in cols if c in outcomes.columns]
        if use_cols:
            outcomes[use_cols].sort_values(
                "max_runup_ret_pct_60d" if "max_runup_ret_pct_60d" in use_cols else use_cols[0],
                ascending=False,
            ).to_excel(xw, sheet_name="top_signals", index=False)
        else:
            pd.DataFrame().to_excel(xw, sheet_name="top_signals", index=False)
        for name, tdf in tables.items():
            tdf.to_excel(xw, sheet_name=name[:31], index=False)


# -----------------------------
# Main
# -----------------------------

def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser()
    ap.add_argument("--signals-parquet", default="HoneyDew/data/signals/HoneyDew/data/signals/step5b_enriched_history.parquet")
    ap.add_argument("--ohlcv-cache-dir", default="HoneyDew/data/cache/ohlcv")
    ap.add_argument("--fundamentals-cache", default="HoneyDew/data/cache/fundamentals/fundamentals_cache.parquet")
    ap.add_argument("--fundamentals-refresh-days", type=int, default=14)
    ap.add_argument("--skip-fundamentals", action="store_true")
    ap.add_argument("--outcomes-parquet", default="HoneyDew/data/results/signal_outcomes.parquet")
    ap.add_argument("--window-bdays", type=int, default=60)
    ap.add_argument("--campaign-gap-bdays", type=int, default=20)
    ap.add_argument("--write-xlsx", action="store_true")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--report-days", type=int, default=60)
    ap.add_argument("--skip-parquet-write", action="store_true")
    return ap.parse_args()


def main() -> int:
    args = parse_args()
    if not Path(args.signals_parquet).exists():
        return 1

    signals = pd.read_parquet(args.signals_parquet)
    if "ticker" not in signals.columns or "signal_date" not in signals.columns:
        print("[step11] ERROR: signals parquet must include at least: ticker, signal_date")
        return 1
    prices = load_prices(Path(args.ohlcv_cache_dir), signals["ticker"].unique())

    outcomes = compute_outcomes(signals, prices, OutcomeConfig(window_bdays=args.window_bdays))
    if outcomes.empty:
        return 0

    # Enriched workflow
    outcomes = add_repeat_features(outcomes, args.campaign_gap_bdays)
    outcomes = add_signal_change_features(outcomes)

    if not args.skip_fundamentals:
        asof = dt.date.today()
        outcomes = enrich_with_fundamentals(
            outcomes,
            fundamentals_cache_path=Path(args.fundamentals_cache),
            asof=asof,
            refresh_days=int(args.fundamentals_refresh_days),
            verbose=bool(args.verbose),
        )

    if not args.skip_parquet_write:
        outcomes.to_parquet(args.outcomes_parquet, index=False)

    if args.write_xlsx:
        cutoff = dt.date.today() - dt.timedelta(days=args.report_days)
        filtered = outcomes[outcomes["signal_date"] >= cutoff]
        tables = summarize_best_worst(filtered)
        report_path = Path(f"HoneyDew/data/results/reports/step11_report_{_today_str()}.xlsx")
        write_report_xlsx(report_path, filtered, tables)

    print(f"✅ Step 11 Complete. Outcomes: {args.outcomes_parquet}")
    return 0

if __name__ == "__main__":
    sys.exit(main())