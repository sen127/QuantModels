import argparse
from datetime import datetime, timedelta
import os
from pathlib import Path
import sys
from typing import Any

import pandas as pd

# Make repo-local imports work when script is run directly.
REPO_ROOT = Path(__file__).resolve().parents[3]
RESEARCH_HONEYDEW_DIR = REPO_ROOT / "research" / "models" / "HoneyDew"
LATEST_BACKFILL_RUN_PTR = RESEARCH_HONEYDEW_DIR / "latest_run.txt"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from utilities.data_access.ohlcv_daily import get_ohlcv_daily

def get_default_parameters():
    """
    Returns a dictionary of all default parameters for the HoneyDew pipeline.
    These values are sourced from the default arguments in the pipeline's scripts.
    """
    params = {
        # Step 1: ATS Anomaly
        's1_z_threshold': 2.0,
        's1_pct_threshold': 0.90,
        's1_pct_anomaly_min_z': -999.0,
        's1_lookback_weeks': 12,
        's1_min_history_weeks': 6,
        's1_min_venues': 3,
        's1_min_weekly_shares': 50000.0,
        's1_input_weeks': 0,
        's1_tier_mode': 'ALL',
        's1_exclude_etf': False,
        's1_exclude_name_keywords': 'ETF,ETN,TRUST,FUND',
        's1_std_floor_abs': 1000.0,
        's1_std_floor_frac': 0.15,
        's1_venue_alpha': 0.35,
        's1_min_insti_score': 0.0,
        # Step 2: Liquidity & Volatility
        's2_min_adv_usd': 1000000.0,
        's2_latent_adv_mult': 0.5,
        's2_vol_persist_window': 60,
        's2_vol_persist_mult': 0.6,
        's2_min_vol_persist': 0.40,
        's2_min_atr_pct': 0.01,
        's2_max_atr_pct': 0.08,
        's2_max_range_eff': 0.25,
        's2_min_capability': 0.25,
        's2_adv_window': 20,
        's2_atr_window': 14,
        's2_capability_window': 60,
        # Step 3: VWAP Behavior
        's3_compression_window': 10,
        's3_absorption_window': 20,
        's3_vwap_anchor_method': 'latest',
        's3_rank_mode': 'lanes',
        's3_lane_a_ret60_min': 0.35,
        's3_lane_b_ret60_max': 0.25,
        's3_lane_b_ret60_min': -0.25,
        's3_lane_mid_max_ret60': 0.60,
        's3_travel_window': 60,
        's3_min_travel_60d': 0.15,
        # Step 4: Market Regime
        's4_spy_symbol': 'SPY',
        's4_sma_fast': 20,
        's4_sma_slow': 50,
        's4_vix_symbol': '^VIX',
        's4_vix_sma': 20,
        's4_vix_low': 16.0,
        's4_vix_high': 22.0,
        's4_iwm_symbol': 'IWM',
        's4_tlt_symbol': 'TLT',
        's4_hyg_symbol': 'HYG',
        's4_ratio_sma': 50,
        's4_score_bull_thresh': 70.0,
        's4_score_neutral_thresh': 50.0,
        's4_score_caution_thresh': 35.0,
        # Step 5: Entry Trigger
        's5_cons_bars': 10,
        's5_accept_closes': 2,
        's5_buffer_pct': 0.001,
        's5_buffer_atr_mult': 0.0,
        's5_buffer_cap_pct': 0.02,
        's5_vol_mult': 1.25,
        's5_vol_ma': 20,
        's5_breakout_range_max_pct': 0.15,
        's5_latent_vwap_min': 0.01,
        's5_latent_compression_min': 20.0,
        's5_latent_volpersist_min': 0.60,
        's5_latent_absorption_min': 0,
        's5_latent_trigger_bps': 20,
        's5_vwap_pin_pct': 0.003,
        's5_min_days_between_signals': 0,
        's5_max_anomaly_age_bdays': -1,  # Auto-set based on tier
        's5_anomaly_anchor_pre_bdays': 5,
        's5_anomaly_anchor_post_bdays': 25,
        's5_enable_watchlist': False,
        's5_watchlist_range_max_pct': 0.12,
        's5_watchlist_edge_pct': 0.02,
        's5_watchlist_vol_build_mult': 1.05,
        # Step 98: Options Scan
        's98_trend_bars': 8,
        's98_trend_deadzone': 0.20,
        's98_pin_pct': 0.01,
        's98_pocket_quantile': 0.20,
        # Step 99: Gamma Gate
        's99_trade_threshold': 0.50,
        's99_long_neg_regime_threshold': 0.65,
        's99_polarity_penalty': 0.65,
        's99_dist_override_score': 0.75,
        's99_max_spread_pct': 3.0,
        's99_min_target_ret': 0.0,
        's99_min_target_distance_atr': 0.0,
        's99_min_pocket_strength_atr': 0.0,
        's99_min_expected_return': 0.0,
        's99_persistence_window': 6,
        's99_min_streak': 2,
        's99_max_flip_rate': 0.50,
        's99_fee_floor_ret': 0.0,
        # Step 114: Sniper Engine
        's114_confirm_windows': 2,
        's114_signal_mode': 'BOTH',
        's114_execution_mode': 'LONG_ONLY',
        's114_max_positions': 5,
        's114_slot_size_usd': 10000.0,
        's114_max_hold_bdays': 20,
        's114_long_enter_threshold': 0.58,
        's114_short_enter_threshold': 0.64,
        's114_min_clearance_atr': 0.70,
        's114_clearance_ref_atr': 2.0,
        's114_max_channel_width_pct': 0.41,
        's114_min_gex_component': 0.40,
        's114_gate_score_floor': 0.45,
        's114_sniper_timing_enabled': True,
        's114_sniper_reversal_wall_atr_max': 2.5,
        's114_sniper_reversal_trend_z_min': 0.05,
        's114_sniper_vwap_buffer_pct': 0.003,
        's114_day5_kill_enabled': True,
        's114_day5_kill_bdays': 5,
        's114_soft_recheck_exit_enabled': True,
        's114_soft_recheck_fail_windows': 2,
        's114_soft_recheck_min_hold_bdays': 1,
        's114_trailing_dd': 0.05,
        's114_trailing_min_hold_bdays': 2,
        's114_stop_exit_enabled': True,
        's114_target_exit_enabled': True,
        's114_replace_margin': 0.04,
        's114_replace_min_hold_bdays': 1,
        's114_allow_side_flip': True,
        's114_long_fixed_cost': 0.0025,
        's114_short_fixed_cost': 0.0060,
        's114_short_borrow_per_bday': 0.00015,
        's114_default_target_atr': 2.0,
        's114_default_stop_atr': 1.5,
        's114_min_entry_rr': 0.75,
        's114_gravity_watr_ref': 4.0,
        's114_trust_step99_trade_now': False,
    }
    return params

_DATE_CANDIDATES = ["signal_date", "asof_date", "_record_asof_date", "last_date", "date", "week"]
_ALLOWED_TAPE_STEMS = {
    "step01",
    "step01_history",
    "step02",
    "step03",
    "step04",
    "step98",
    "step99",
    "step114_actions",
    "step114_candidates",
    "step114_run_summary",
}


def _resolve_path(candidate: str, repo_root: Path) -> Path:
    p = Path(candidate).expanduser()
    if not p.is_absolute():
        p = (repo_root / p).resolve()
    return p


def _discover_latest_run_root() -> Path | None:
    # First preference: explicit pointer written by run_backfill.py.
    if LATEST_BACKFILL_RUN_PTR.exists():
        try:
            pointed = Path(LATEST_BACKFILL_RUN_PTR.read_text(encoding="utf-8").strip()).expanduser()
            if pointed.exists() and (pointed / "signals" / "step5_universe_history.parquet").exists():
                return pointed.resolve()
        except Exception:
            pass
    if not RESEARCH_HONEYDEW_DIR.exists():
        return None
    # Fallback: newest run folder with backfill signals present.
    candidates = []
    for child in RESEARCH_HONEYDEW_DIR.iterdir():
        if not child.is_dir():
            continue
        if (child / "signals" / "step5_universe_history.parquet").exists():
            candidates.append(child)
    if not candidates:
        return None
    return max(candidates, key=lambda p: p.stat().st_mtime).resolve()


def _normalize_dt_col(series: pd.Series) -> pd.Series:
    out = pd.to_datetime(series, errors="coerce")
    try:
        out = out.dt.tz_localize(None)
    except Exception:
        pass
    return out.dt.normalize()


def _build_signal_key(row: pd.Series) -> str:
    ticker = str(row.get("ticker", "UNKNOWN")).strip().upper()
    dt = pd.to_datetime(row.get("signal_date"), errors="coerce")
    signal_date_str = dt.strftime("%Y-%m-%d") if not pd.isna(dt) else ""
    tier_mode = row.get("tier_mode", "")
    entry_regime = row.get("entry_regime", "")
    entry_direction = row.get("entry_direction", "")
    return f"{ticker}|{signal_date_str}|{tier_mode}|{entry_regime}|{entry_direction}"


def _prepare_history_df(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    # Step01 tapes use issueSymbolIdentifier; normalize to ticker for join consistency.
    if "ticker" not in out.columns and "issueSymbolIdentifier" in out.columns:
        out["ticker"] = out["issueSymbolIdentifier"]
    if "ticker" in out.columns:
        out["ticker"] = out["ticker"].astype(str).str.upper().str.strip()
    for c in _DATE_CANDIDATES:
        if c in out.columns:
            out["__asof_date"] = _normalize_dt_col(out[c])
            return out
    out["__asof_date"] = pd.NaT
    return out


def _dedupe_signals(signals_df: pd.DataFrame) -> pd.DataFrame:
    """Keep one row per signal_key, preferring latest run metadata when available."""
    s = signals_df.copy()
    order_cols: list[str] = []
    for c in ["run_ts", "asof_date", "_record_asof_date", "signal_date"]:
        if c in s.columns:
            s[c] = pd.to_datetime(s[c], errors="coerce")
            order_cols.append(c)
    if "signal_key" not in s.columns:
        return s
    if order_cols:
        return s.sort_values(order_cols).drop_duplicates(subset=["signal_key"], keep="last")
    return s.drop_duplicates(subset=["signal_key"], keep="last")


def _load_base_signals(step05_path: Path) -> pd.DataFrame:
    if not step05_path.exists():
        raise FileNotFoundError(f"Base signals parquet not found: {step05_path}")
    s = pd.read_parquet(step05_path).copy()
    required = {"ticker", "signal_date", "signal_key"}
    missing = sorted(required - set(s.columns))
    if missing:
        raise ValueError(f"Base signals parquet missing required columns: {missing}")
    s["ticker"] = s["ticker"].astype(str).str.upper().str.strip()
    s["signal_date"] = _normalize_dt_col(s["signal_date"])
    s = s.dropna(subset=["ticker", "signal_date"])

    key_raw = s["signal_key"].copy()
    key_txt = key_raw.fillna("").astype(str).str.strip()
    empty_key = key_txt.eq("") | key_txt.str.lower().isin({"nan", "none"})
    if empty_key.any():
        print(f"Info: dropped {int(empty_key.sum())} base signal rows with empty signal_key.")
        s = s.loc[~empty_key].copy()
        key_txt = s["signal_key"].fillna("").astype(str).str.strip()

    # Keep signal_key exactly as provided by Step5 parquet (no synthetic key generation).
    s["signal_key"] = key_txt
    s = _dedupe_signals(s)
    return s


def _load_histories(tape_dir: Path) -> list[tuple[str, pd.DataFrame]]:
    histories: list[tuple[str, pd.DataFrame]] = []
    if not tape_dir.exists():
        return histories
    for p in sorted(tape_dir.glob("step*.parquet")):
        if p.stem not in _ALLOWED_TAPE_STEMS:
            continue
        try:
            raw = pd.read_parquet(p)
        except Exception as exc:
            print(f"Warning: failed to read {p}: {exc}")
            continue
        histories.append((p.name, _prepare_history_df(raw)))
    return histories


def _latest_by_ticker(hist: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    work = hist.dropna(subset=["ticker"]).copy()
    if work.empty:
        return pd.DataFrame(columns=["ticker"] + cols)
    if work["__asof_date"].notna().any():
        work = work.sort_values(["ticker", "__asof_date"])
    latest = work.groupby("ticker", as_index=False).tail(1)
    return latest[["ticker"] + cols]


def _latest_global(hist: pd.DataFrame, cols: list[str]) -> dict[str, Any]:
    work = hist.copy()
    if work.empty:
        return {}
    if work["__asof_date"].notna().any():
        work = work.sort_values("__asof_date")
    row = work.iloc[-1]
    return {c: row.get(c, pd.NA) for c in cols}


def _join_step_history(base: pd.DataFrame, step_name: str, hist: pd.DataFrame) -> pd.DataFrame:
    """Vectorized join by ticker + nearest prior asof_date (with latest fallback)."""
    if "ticker" in hist.columns:
        cols = [c for c in hist.columns if c not in {"__asof_date", "ticker"}]
    else:
        cols = [c for c in hist.columns if c != "__asof_date"]

    if not cols:
        return pd.DataFrame({"signal_key": base["signal_key"]})

    out_cols = {c: f"{step_name}__{c}" for c in cols}
    tmp_cols = {c: f"__v__{c}" for c in cols}
    tmp_names = [tmp_cols[c] for c in cols]

    if "ticker" in hist.columns:
        left = base[["signal_key", "ticker", "signal_date"]].sort_values(["signal_date", "ticker", "signal_key"]).copy()
        right = hist.dropna(subset=["ticker"]).copy()
        right = right.sort_values(["__asof_date", "ticker"])

        right_asof = right.dropna(subset=["__asof_date"]).copy()
        if not right_asof.empty:
            joined = pd.merge_asof(
                left,
                right_asof[["ticker", "__asof_date"] + cols].rename(columns=tmp_cols),
                left_on="signal_date",
                right_on="__asof_date",
                by="ticker",
                direction="backward",
                allow_exact_matches=True,
            )
        else:
            joined = left.copy()
            for c in tmp_names:
                joined[c] = pd.NA

        latest = _latest_by_ticker(hist, cols=cols)
        if not latest.empty:
            latest = latest.rename(columns=tmp_cols)
            joined = joined.merge(latest, on="ticker", how="left", suffixes=("", "__latest"))
            for c in tmp_names:
                lc = f"{c}__latest"
                if lc not in joined.columns:
                    continue
                joined[c] = joined[c].where(joined[c].notna(), joined[lc])
                joined = joined.drop(columns=[lc], errors="ignore")
    else:
        left = base[["signal_key", "signal_date"]].sort_values(["signal_date", "signal_key"]).copy()
        right = hist.sort_values("__asof_date")

        right_asof = right.dropna(subset=["__asof_date"]).copy()
        if not right_asof.empty:
            joined = pd.merge_asof(
                left,
                right_asof[["__asof_date"] + cols].rename(columns=tmp_cols),
                left_on="signal_date",
                right_on="__asof_date",
                direction="backward",
                allow_exact_matches=True,
            )
        else:
            joined = left.copy()
            for c in tmp_names:
                joined[c] = pd.NA

        latest_global = _latest_global(hist, cols=cols)
        if latest_global:
            for c in cols:
                tc = tmp_cols[c]
                joined[tc] = joined[tc].fillna(latest_global.get(c, pd.NA))

    step_payload = joined[["signal_key"] + tmp_names].rename(columns={tmp_cols[c]: out_cols[c] for c in cols})
    return step_payload


def _merge_histories(base: pd.DataFrame, histories: list[tuple[str, pd.DataFrame]]) -> tuple[pd.DataFrame, list[str]]:
    merged = base[["signal_key"]].copy()
    history_cols: list[str] = []
    for name, hist in histories:
        step_name = Path(name).stem
        payload = _join_step_history(base=base, step_name=step_name, hist=hist)
        step_cols = [c for c in payload.columns if c != "signal_key"]
        history_cols.extend(step_cols)
        merged = merged.merge(payload, on="signal_key", how="left")
        print(f"Joined {step_name}: {len(step_cols)} columns")
    return merged, history_cols


def _build_step05_features_from_base(base_signals: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    """Build step05__* features directly from base Step5 history rows."""
    cols = [c for c in base_signals.columns if c != "signal_key"]
    rename = {c: f"step05__{c}" for c in cols}
    payload = base_signals[["signal_key"] + cols].rename(columns=rename)
    return payload, list(rename.values())


def _get_forward_returns(signals: pd.DataFrame) -> pd.DataFrame:
    return_horizons = {
        "1d_ret": 1,
        "2d_ret": 2,
        "3d_ret": 3,
        "4d_ret": 4,
        "5d_ret": 5,
        "10d_ret": 10,
    }
    ret_cols = ["signal_key"] + list(return_horizons.keys())
    out = signals[["signal_key", "ticker", "signal_date"]].copy()
    for col in return_horizons:
        out[col] = pd.NA
    if out.empty:
        return out[ret_cols]

    tickers = sorted(set(out["ticker"].dropna().astype(str).str.upper().str.strip()))
    min_date = pd.to_datetime(out["signal_date"], errors="coerce").min()
    max_date = pd.to_datetime(out["signal_date"], errors="coerce").max()
    if pd.isna(min_date) or pd.isna(max_date) or not tickers:
        return out[ret_cols]

    start_date = (min_date - pd.Timedelta(days=10)).date()
    end_date = (max_date + pd.Timedelta(days=60)).date()

    bars = get_ohlcv_daily(
        tickers=tickers,
        start_date=start_date,
        end_date=end_date,
        source_order_override=["db"],  # Force Postgres-only fetch as requested.
        allow_db_writes=False,
    )
    if bars.empty:
        print("Warning: no OHLCV returned from Postgres; return columns will be blank.")
        return out[ret_cols]

    bars["ticker"] = bars["ticker"].astype(str).str.upper().str.strip()
    bars["date"] = _normalize_dt_col(bars["date"])
    bars["close"] = pd.to_numeric(bars["close"], errors="coerce")
    bars = bars.dropna(subset=["date", "close"]).sort_values(["ticker", "date"])

    by_ticker: dict[str, pd.DataFrame] = {t: g.reset_index(drop=True) for t, g in bars.groupby("ticker")}

    def compute_ret(ticker: str, signal_date: Any, horizon: int) -> Any:
        b = by_ticker.get(str(ticker).upper())
        if b is None or b.empty:
            return pd.NA
        sdt = pd.to_datetime(signal_date, errors="coerce")
        if pd.isna(sdt):
            return pd.NA
        dates = b["date"].values
        idx = dates.searchsorted(pd.Timestamp(sdt).to_datetime64(), side="left")
        if idx >= len(b):
            return pd.NA
        target_idx = idx + horizon
        if target_idx >= len(b):
            return pd.NA
        entry_px = float(b.iloc[idx]["close"])
        exit_px = float(b.iloc[target_idx]["close"])
        if entry_px == 0.0:
            return pd.NA
        return (exit_px / entry_px) - 1.0

    for col, horizon in return_horizons.items():
        out[col] = out.apply(lambda r: compute_ret(r["ticker"], r["signal_date"], horizon), axis=1)
    return out[ret_cols]


def main():
    parser = argparse.ArgumentParser(description="Populate HoneyDew parameter analysis CSV from signal and step histories.")
    parser.add_argument("days", type=int, nargs="?", help="Number of past calendar days of signals to populate.")
    parser.add_argument("--workers", type=int, default=8, help="Worker hint for OHLCV accessor (default: 8).")
    parser.add_argument(
        "--show-defaults",
        action="store_true",
        help="Include default strategy parameter columns (s1_* ... s114_*). Default is off.",
    )
    parser.add_argument(
        "--base-signals-parquet",
        type=str,
        default="",
        help=(
            "Base Step5 signal history parquet. "
            "Default auto-detects latest research run; falls back to HoneyDew/data/signals/step5_universe_history.parquet."
        ),
    )
    parser.add_argument(
        "--run-root",
        type=str,
        default="",
        help=(
            "Optional backfill run folder (research/models/HoneyDew/<timestamp>). "
            "When provided, defaults for base signals, tape dir, and output CSV come from this folder."
        ),
    )
    parser.add_argument(
        "--tape-dir",
        type=str,
        default="",
        help="Optional tape directory override. Default uses run-root/tape when available.",
    )
    parser.add_argument(
        "--output-csv",
        type=str,
        default="",
        help="Optional output CSV override. Default uses run-root/hd_parameter_analysis.csv when available.",
    )
    args = parser.parse_args()
    days = args.days
    if days is None:
        try:
            days = int(input("How many past calendar days should be populated? ").strip())
        except (ValueError, EOFError):
            print("Error: invalid input for days.")
            return
    if days <= 0:
        print("Error: days must be a positive integer.")
        return
    os.environ["QM_MAX_WORKERS"] = str(max(1, int(args.workers)))

    repo_root = REPO_ROOT
    selected_run_root: Path | None = None
    if str(args.run_root).strip():
        selected_run_root = _resolve_path(args.run_root, repo_root)
    else:
        selected_run_root = _discover_latest_run_root()

    if selected_run_root is not None:
        print(f"Using research run folder: {selected_run_root}")

    if str(args.base_signals_parquet).strip():
        base_signals_path = _resolve_path(args.base_signals_parquet, repo_root)
    elif selected_run_root is not None:
        base_signals_path = selected_run_root / "signals" / "step5_universe_history.parquet"
    else:
        base_signals_path = repo_root / "HoneyDew/data/signals/step5_universe_history.parquet"

    if str(args.tape_dir).strip():
        tape_dir = _resolve_path(args.tape_dir, repo_root)
    elif selected_run_root is not None and (selected_run_root / "tape").exists():
        tape_dir = selected_run_root / "tape"
    else:
        tape_dir = repo_root / "HoneyDew/data/tape"

    if str(args.output_csv).strip():
        output_csv_path = _resolve_path(args.output_csv, repo_root)
    elif selected_run_root is not None:
        output_csv_path = selected_run_root / "hd_parameter_analysis.csv"
    else:
        output_csv_path = repo_root / "research/models/HoneyDew/hd_parameter_analysis.csv"
    output_csv_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        signals_df = _load_base_signals(base_signals_path)
    except Exception as exc:
        print(f"Error loading base signals: {exc}")
        return

    print(f"Loaded base signals from {base_signals_path}: {len(signals_df)} unique signal_key rows")
    all_default_params = get_default_parameters()
    default_param_cols = list(all_default_params.keys())

    cutoff_date = pd.Timestamp(datetime.now() - timedelta(days=int(days))).normalize()
    recent = signals_df[signals_df["signal_date"] >= cutoff_date].copy()

    if recent.empty:
        print(f"No signals found in the last {days} days.")
        header_cols = list(pd.read_csv(output_csv_path, nrows=0).columns) if output_csv_path.exists() else []
        if not args.show_defaults:
            header_cols = [c for c in header_cols if c not in default_param_cols]
        schema_ret_cols = ["1d_ret", "2d_ret", "3d_ret", "4d_ret", "5d_ret", "10d_ret"]
        for c in schema_ret_cols:
            if c not in header_cols:
                header_cols.append(c)
        pd.DataFrame(columns=header_cols).to_csv(output_csv_path, index=False)
        print(f"Wrote empty CSV with header to {output_csv_path}")
        return

    default_params = all_default_params if args.show_defaults else {}
    step05_features_df, step05_out_cols = _build_step05_features_from_base(recent)
    print(f"Built step05 features from base signals: {len(step05_out_cols)} columns")
    histories = _load_histories(tape_dir)
    print(f"Loaded {len(histories)} HoneyDew step history parquets from {tape_dir}")
    step_features_df, history_out_cols = _merge_histories(
        base=recent[["signal_key", "ticker", "signal_date"]].copy(),
        histories=histories,
    )
    all_step_out_cols = step05_out_cols + history_out_cols

    forward_rets = _get_forward_returns(recent)
    output_df = recent[["signal_key", "ticker", "signal_date"]].reset_index(drop=True).copy()
    if default_params:
        defaults_df = pd.DataFrame([default_params] * len(recent))
        output_df = pd.concat([output_df, defaults_df.reset_index(drop=True)], axis=1)
    output_df = output_df.merge(step05_features_df, on="signal_key", how="left")
    output_df = output_df.merge(step_features_df, on="signal_key", how="left")
    output_df = output_df.merge(forward_rets, on="signal_key", how="left")
    output_df = output_df.sort_values(["signal_key", "ticker"]).reset_index(drop=True)

    if output_csv_path.exists():
        schema_cols = list(pd.read_csv(output_csv_path, nrows=0).columns)
    else:
        schema_cols = list(output_df.columns)
    if not args.show_defaults:
        schema_cols = [c for c in schema_cols if c not in default_param_cols]
    schema_cols = [c for c in schema_cols if c not in {"20d_ret", "30d_ret"}]
    schema_ret_cols = ["1d_ret", "2d_ret", "3d_ret", "4d_ret", "5d_ret", "10d_ret"]
    for c in schema_ret_cols:
        if c not in schema_cols:
            schema_cols.append(c)
    for c in all_step_out_cols:
        if c not in schema_cols:
            schema_cols.append(c)
    for c in output_df.columns:
        if c not in schema_cols:
            schema_cols.append(c)
    output_df = output_df.reindex(columns=schema_cols)

    output_df.to_csv(output_csv_path, index=False)
    print(f"Successfully populated {len(output_df)} rows into {output_csv_path}")

if __name__ == "__main__":
    main()
