import argparse
from datetime import datetime, timedelta
import os
from pathlib import Path
import sys
from typing import Any

import numpy as np
import pandas as pd

# Make repo-local imports work when script is run directly.
REPO_ROOT = Path(__file__).resolve().parents[3]
RESEARCH_HONEYDEW_DIR = REPO_ROOT / "research" / "models" / "HoneyDew"
LATEST_BACKFILL_RUN_PTR = RESEARCH_HONEYDEW_DIR / "latest_run.txt"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from utilities.data_access.ohlcv_daily import get_ohlcv_daily
try:
    from utilities.postgres import postgres_available, query_postgres_df
except Exception:
    postgres_available = None
    query_postgres_df = None

RETURN_COLS = ["1d_ret", "2d_ret", "3d_ret", "4d_ret", "5d_ret", "10d_ret"]
SMA_WINDOWS = (20, 50, 200)
SMA_COLS = [f"sma_{w}" for w in SMA_WINDOWS]
SMA_REL_COLS = [f"close_vs_sma_{w}" for w in SMA_WINDOWS]
RSI_PERIOD = 14
RSI_ANALYSIS_COLS = [f"rsi_{RSI_PERIOD}"]
SMA_ANALYSIS_COLS = SMA_COLS + SMA_REL_COLS + RSI_ANALYSIS_COLS + ["sma_ready_200"]
W52_ANALYSIS_COLS = [
    "high_52w",
    "low_52w",
    "price_vs_52w_high",
    "price_vs_52w_low",
    "price_vs_52w_ready",
    "price_vs_52w_band_ok",
]
POST_SIGNAL_ANALYSIS_COLS = [
    "post_latest_date",
    "post_window_bdays",
    "post_peak_ret_to_latest",
    "post_peak_date",
    "post_peak_bdays",
    "post_trough_ret_to_latest",
    "post_trough_date",
    "post_trough_bdays",
]
PRE_SIGNAL_RET_COLS = [
    "t_ret",
    "t_minus_1_ret",
    "t_minus_2_ret",
    "t_minus_3_ret",
    "t_minus_4_ret",
    "t_minus_5_ret",
]
OHLCV_ANALYSIS_COLS = SMA_ANALYSIS_COLS + W52_ANALYSIS_COLS + PRE_SIGNAL_RET_COLS + POST_SIGNAL_ANALYSIS_COLS
GATE_ANALYSIS_COLS = [
    "gate_ret60_ret20_overextended",
    "gate_ret60_ret20_ok",
]
ATS_PHASE_ANALYSIS_COLS = [
    "ats_phase_tier",
    "ats_phase_anchor_week",
    "ats_phase_week_used",
    "ats_phase_age_days",
    "ats_high_streak_weeks",
    "ats_quiet_streak_weeks",
    "ats_pos_z_streak_weeks",
    "ats_pct_slope_4w",
    "ats_z_slope_4w",
    "ats_pct_off_peak_12w",
    "ats_shares_ratio_prev8",
    "ats_saturated_flag",
    "ats_phase_label",
]
LONG_ML_ANALYSIS_COLS = [
    "long_quality_target_gt5_5d",
    "long_quality_prob",
    "long_quality_prob_oof",
    "long_quality_tier",
    "long_quality_train_row",
    "long_quality_model_name",
    "long_quality_model_auc_cv",
    "long_quality_model_n_train",
    "long_quality_model_n_features",
    "long_quality_spec_mode",
    "long_quality_hard_kill",
    "long_quality_hard_kill_reason",
    "long_quality_slope_dual_confirm",
    "long_quality_rule_score",
    "long_quality_action",
    "long_quality_take_p038",
    "long_quality_take_p040",
]
NO_REPEAT_WINDOWS_DAYS = (25, 30, 35)
NO_REPEAT_ANALYSIS_COLS = [
    "current_long_prev_gap_days",
    "legacy_long_prev_gap_days",
] + [
    f"gate_current_long_norepeat_{w}d_pass" for w in NO_REPEAT_WINDOWS_DAYS
] + [
    f"gate_legacy_long_norepeat_{w}d_pass" for w in NO_REPEAT_WINDOWS_DAYS
]
TREND_GUARDRAIL_COLS = [
    "step05__sma20_dist",
    "step05__sma50_dist",
    "step05__sma200_dist",
    "step05__sma50_vs_200",
    "step05__dd_52w",
    "step05__sma200_slope_20d",
    "step05__is_clear_downtrend",
    "step05__is_strong_downtrend",
    "step05__is_clear_uptrend",
    "step05__is_strong_uptrend",
]
INDUSTRY_ANALYSIS_COLS = ["industry"]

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
            if pointed.exists() and (
                (pointed / "signals" / "step5_universe_history.parquet").exists()
                or (pointed / "signals" / "step5_universe_history.csv").exists()
            ):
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
        if (
            (child / "signals" / "step5_universe_history.parquet").exists()
            or (child / "signals" / "step5_universe_history.csv").exists()
        ):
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


def _quote_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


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


def _query_industry_map_from_db(tickers: list[str]) -> dict[str, str]:
    """Best-effort DB industry lookup keyed by ticker.

    Discovery-based to avoid hard-coding one warehouse table shape.
    """
    if not tickers or postgres_available is None or query_postgres_df is None:
        return {}
    try:
        if not postgres_available():
            return {}
    except Exception:
        return {}

    uniq = sorted({str(t).strip().upper() for t in tickers if str(t).strip()})
    if not uniq:
        return {}

    # Explicit first-pass lookup from security_master as requested.
    # security_master does not always carry a text "industry" field; use the
    # most granular GICS-style code available as "industry".
    try:
        q_sm = """
            WITH ranked AS (
                SELECT
                    UPPER(CAST(tic AS text)) AS ticker,
                    COALESCE(
                        NULLIF(BTRIM(CAST(gsubind AS text)), ''),
                        NULLIF(BTRIM(CAST(gind AS text)), ''),
                        NULLIF(BTRIM(CAST(ggroup AS text)), ''),
                        NULLIF(BTRIM(CAST(gsector AS text)), '')
                    ) AS industry,
                    ROW_NUMBER() OVER (
                        PARTITION BY UPPER(CAST(tic AS text))
                        ORDER BY instrument_id DESC NULLS LAST
                    ) AS rn
                FROM public.security_master
                WHERE tic IS NOT NULL
                  AND UPPER(CAST(tic AS text)) = ANY(%s)
            )
            SELECT ticker, industry
            FROM ranked
            WHERE rn = 1
        """
        got_sm = query_postgres_df(q_sm, params=[list(uniq)])
        if got_sm is not None and not got_sm.empty:
            got_sm["ticker"] = got_sm["ticker"].astype(str).str.upper().str.strip()
            got_sm["industry"] = _normalize_text_series(got_sm["industry"])
            got_sm = got_sm.dropna(subset=["ticker", "industry"]).drop_duplicates(subset=["ticker"], keep="first")
            if not got_sm.empty:
                return {str(k): str(v) for k, v in zip(got_sm["ticker"], got_sm["industry"])}
    except Exception:
        pass

    try:
        meta = query_postgres_df(
            """
            SELECT
                table_schema,
                table_name,
                column_name,
                LOWER(column_name) AS column_name_lower
            FROM information_schema.columns
            WHERE table_schema NOT IN ('pg_catalog', 'information_schema')
            """
        )
    except Exception:
        return {}
    if meta is None or meta.empty:
        return {}

    grouped: dict[tuple[str, str], dict[str, str]] = {}
    for _, r in meta.iterrows():
        sch = str(r.get("table_schema", "")).strip()
        tbl = str(r.get("table_name", "")).strip()
        col_raw = str(r.get("column_name", "")).strip()
        col = str(r.get("column_name_lower", "")).strip().lower()
        if not sch or not tbl or not col or not col_raw:
            continue
        grouped.setdefault((sch, tbl), {})[col] = col_raw

    ticker_cols = ["ticker", "symbol", "yahoo_symbol", "issuesymbolidentifier"]
    ts_cols = [
        "knowledge_ts",
        "snapshot_ts",
        "asof_date",
        "price_asof_session_date",
        "updated_at",
        "lastupdatedate",
        "pulled_at",
        "week",
        "date",
    ]

    candidates: list[dict[str, str]] = []
    for (sch, tbl), cols_lut in grouped.items():
        cols = set(cols_lut.keys())
        if "industry" not in cols:
            continue
        ticker_col = next((c for c in ticker_cols if c in cols), "")
        ts_col = next((c for c in ts_cols if c in cols), "")
        if ticker_col:
            candidates.append(
                {
                    "schema": sch,
                    "table": tbl,
                    "mode": "ticker",
                    "ticker_col": cols_lut.get(ticker_col, ticker_col),
                    "ts_col": cols_lut.get(ts_col, ts_col) if ts_col else "",
                    "industry_col": cols_lut.get("industry", "industry"),
                }
            )
        elif "instrument_id" in cols:
            candidates.append(
                {
                    "schema": sch,
                    "table": tbl,
                    "mode": "instrument",
                    "ticker_col": "",
                    "ts_col": cols_lut.get(ts_col, ts_col) if ts_col else "",
                    "industry_col": cols_lut.get("industry", "industry"),
                }
            )

    if not candidates:
        return {}

    # Prefer metadata/profile/overview style tables when present.
    def _cand_score(c: dict[str, str]) -> tuple[int, int]:
        name = f"{c.get('schema','')}.{c.get('table','')}".lower()
        pri = 0
        for token in ["overview", "profile", "metadata", "fundamental"]:
            if token in name:
                pri += 1
        return (-pri, 0 if c.get("mode") == "ticker" else 1)

    candidates = sorted(candidates, key=_cand_score)

    ph = ",".join(["%s"] * len(uniq))
    out_map: dict[str, str] = {}
    for c in candidates:
        sch = _quote_ident(c["schema"])
        tbl = _quote_ident(c["table"])
        ts_col = c.get("ts_col", "")
        ind_col = _quote_ident(c.get("industry_col", "industry"))
        try:
            if c["mode"] == "ticker":
                tcol = _quote_ident(c["ticker_col"])
                if ts_col:
                    tsq = _quote_ident(ts_col)
                    q = f"""
                        WITH ranked AS (
                            SELECT
                                UPPER(CAST({tcol} AS text)) AS ticker,
                                CAST({ind_col} AS text) AS industry,
                                ROW_NUMBER() OVER (
                                    PARTITION BY UPPER(CAST({tcol} AS text))
                                    ORDER BY {tsq} DESC NULLS LAST
                                ) AS rn
                            FROM {sch}.{tbl}
                            WHERE UPPER(CAST({tcol} AS text)) IN ({ph})
                        )
                        SELECT ticker, industry
                        FROM ranked
                        WHERE rn = 1
                    """
                else:
                    q = f"""
                        SELECT
                            UPPER(CAST({tcol} AS text)) AS ticker,
                            MAX(CAST({ind_col} AS text)) AS industry
                        FROM {sch}.{tbl}
                        WHERE UPPER(CAST({tcol} AS text)) IN ({ph})
                        GROUP BY 1
                    """
            else:
                if ts_col:
                    tsq = _quote_ident(ts_col)
                    q = f"""
                        WITH ranked AS (
                            SELECT
                                UPPER(CAST(di.ticker AS text)) AS ticker,
                                CAST(t.{ind_col} AS text) AS industry,
                                ROW_NUMBER() OVER (
                                    PARTITION BY UPPER(CAST(di.ticker AS text))
                                    ORDER BY t.{tsq} DESC NULLS LAST
                                ) AS rn
                            FROM {sch}.{tbl} t
                            JOIN public.dim_instrument di
                              ON di.instrument_id = t.instrument_id
                            WHERE UPPER(CAST(di.ticker AS text)) IN ({ph})
                        )
                        SELECT ticker, industry
                        FROM ranked
                        WHERE rn = 1
                    """
                else:
                    q = f"""
                        SELECT
                            UPPER(CAST(di.ticker AS text)) AS ticker,
                            MAX(CAST(t.{ind_col} AS text)) AS industry
                        FROM {sch}.{tbl} t
                        JOIN public.dim_instrument di
                          ON di.instrument_id = t.instrument_id
                        WHERE UPPER(CAST(di.ticker AS text)) IN ({ph})
                        GROUP BY 1
                    """

            got = query_postgres_df(q, params=list(uniq))
            if got is None or got.empty:
                continue
            got["ticker"] = got["ticker"].astype(str).str.upper().str.strip()
            got["industry"] = _normalize_text_series(got["industry"])
            got = got.dropna(subset=["ticker", "industry"]).drop_duplicates(subset=["ticker"], keep="first")
            if got.empty:
                continue
            out_map.update(dict(zip(got["ticker"], got["industry"])))
            if out_map:
                break
        except Exception:
            continue

    return {k: str(v) for k, v in out_map.items() if str(v).strip()}


def _attach_industry(
    output_df: pd.DataFrame,
    base_signals: pd.DataFrame,
) -> pd.DataFrame:
    out = output_df.copy()
    if "industry" not in out.columns:
        out["industry"] = pd.NA

    # 1) DB-first lookup by ticker.
    tickers = out.get("ticker", pd.Series(dtype="object")).astype(str).str.upper().str.strip().tolist()
    db_map = _query_industry_map_from_db(tickers)
    if db_map:
        from_db = out["ticker"].astype(str).str.upper().str.strip().map(db_map)
        out["industry"] = _normalize_text_series(from_db).combine_first(_normalize_text_series(out["industry"]))

    # 2) Fallback to Step5/Step3 columns if present.
    for c in ["step05__industry", "step03__industry", "industry"]:
        if c in out.columns and c != "industry":
            out["industry"] = _normalize_text_series(out[c]).combine_first(_normalize_text_series(out["industry"]))

    # 3) Fallback to raw base-signals metadata when present.
    if base_signals is not None and not base_signals.empty and "industry" in base_signals.columns:
        b = base_signals.copy()
        b["ticker"] = b["ticker"].astype(str).str.upper().str.strip()
        b["industry"] = _normalize_text_series(b["industry"])
        b = b.dropna(subset=["ticker", "industry"]).drop_duplicates(subset=["ticker"], keep="last")
        if not b.empty:
            bmap = dict(zip(b["ticker"], b["industry"]))
            out["industry"] = _normalize_text_series(out["ticker"].astype(str).str.upper().str.strip().map(bmap)).combine_first(
                _normalize_text_series(out["industry"])
            )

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
    load_path = step05_path
    if not load_path.exists():
        if str(step05_path).lower().endswith(".parquet"):
            alt = step05_path.with_suffix(".csv")
            if alt.exists():
                load_path = alt
            else:
                raise FileNotFoundError(f"Base signals file not found: {step05_path}")
        else:
            raise FileNotFoundError(f"Base signals file not found: {step05_path}")

    if load_path.suffix.lower() == ".csv":
        s = pd.read_csv(load_path).copy()
    else:
        s = pd.read_parquet(load_path).copy()

    if "ticker" not in s.columns and "issueSymbolIdentifier" in s.columns:
        s["ticker"] = s["issueSymbolIdentifier"]
    if "ticker" not in s.columns:
        raise ValueError(f"Base signals missing required column: ticker ({load_path})")

    if "signal_date" not in s.columns:
        for c in ["last_date", "asof_date", "date", "week"]:
            if c in s.columns:
                s["signal_date"] = s[c]
                break
    if "signal_date" not in s.columns:
        raise ValueError(f"Base signals missing required date column (signal_date/last_date/asof_date/date/week): {load_path}")

    # Build signal_key if absent (e.g., direct step5_signals/step5_entry CSV input).
    if "signal_key" not in s.columns:
        for c in ["tier_mode", "entry_regime", "entry_direction"]:
            if c not in s.columns:
                s[c] = ""
        s["signal_key"] = s.apply(_build_signal_key, axis=1)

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


def _load_step1_weekly_history(selected_run_root: Path | None, repo_root: Path, tier_mode: str) -> pd.DataFrame:
    tier = str(tier_mode).strip().upper()
    stem = f"step1_weekly_agg_history_{tier}"
    candidates: list[Path] = []
    if selected_run_root is not None:
        candidates.extend(
            [
                selected_run_root / "outputs" / f"{stem}.csv",
                selected_run_root / "outputs" / f"{stem}.parquet",
            ]
        )
    candidates.extend(
        [
            repo_root / "HoneyDew" / "data" / "outputs" / "core" / f"{stem}.csv",
            repo_root / "HoneyDew" / "data" / "outputs" / "core" / f"{stem}.parquet",
        ]
    )

    for p in candidates:
        if not p.exists():
            continue
        try:
            if p.suffix.lower() == ".csv":
                h = pd.read_csv(p)
            else:
                h = pd.read_parquet(p)
        except Exception as exc:
            print(f"Warning: failed to read {p}: {exc}")
            continue
        if "ticker" not in h.columns and "issueSymbolIdentifier" in h.columns:
            h["ticker"] = h["issueSymbolIdentifier"]
        if "ticker" not in h.columns or "week" not in h.columns:
            continue
        out = h.copy()
        out["ticker"] = out["ticker"].astype(str).str.upper().str.strip()
        out["week"] = _normalize_dt_col(out["week"])
        for c in ["percentile", "z_score", "ats_weekly_shares"]:
            if c in out.columns:
                out[c] = pd.to_numeric(out[c], errors="coerce")
            else:
                out[c] = pd.NA
        out = out[["ticker", "week", "percentile", "z_score", "ats_weekly_shares"]].dropna(subset=["ticker", "week"])
        out = out.sort_values(["ticker", "week"]).reset_index(drop=True)
        print(f"Loaded {tier} weekly ATS history from {p}: {len(out)} rows")
        return out
    return pd.DataFrame(columns=["ticker", "week", "percentile", "z_score", "ats_weekly_shares"])


def _consecutive_true_counts(mask: pd.Series) -> pd.Series:
    b = mask.fillna(False).astype(bool)
    grp = (~b).cumsum()
    cnt = b.groupby(grp).cumcount() + 1
    return cnt.where(b, 0).astype("Int64")


def _prepare_ats_phase_history(step1_hist: pd.DataFrame) -> pd.DataFrame:
    if step1_hist.empty:
        return pd.DataFrame(
            columns=[
                "ticker",
                "week",
                "ats_high_streak_weeks",
                "ats_quiet_streak_weeks",
                "ats_pos_z_streak_weeks",
                "ats_pct_slope_4w",
                "ats_z_slope_4w",
                "ats_pct_off_peak_12w",
                "ats_shares_ratio_prev8",
                "ats_saturated_flag",
                "ats_phase_label",
            ]
        )

    frames: list[pd.DataFrame] = []
    for _, grp in step1_hist.groupby("ticker", sort=False):
        g = grp.sort_values("week").copy()
        pct = pd.to_numeric(g["percentile"], errors="coerce")
        z = pd.to_numeric(g["z_score"], errors="coerce")
        sh = pd.to_numeric(g["ats_weekly_shares"], errors="coerce")

        g["ats_high_streak_weeks"] = _consecutive_true_counts(pct >= 0.75)
        g["ats_quiet_streak_weeks"] = _consecutive_true_counts(pct < 0.583)
        g["ats_pos_z_streak_weeks"] = _consecutive_true_counts(z > 0.0)
        g["ats_pct_slope_4w"] = pct - pct.shift(4)
        g["ats_z_slope_4w"] = z - z.shift(4)

        pct_peak_12 = pct.rolling(window=12, min_periods=1).max()
        g["ats_pct_off_peak_12w"] = pct_peak_12 - pct

        sh_prev8 = sh.shift(1).rolling(window=8, min_periods=4).median()
        g["ats_shares_ratio_prev8"] = sh / sh_prev8

        saturated = pd.to_numeric(g["ats_high_streak_weeks"], errors="coerce") >= 4
        g["ats_saturated_flag"] = saturated

        label = pd.Series("MIXED", index=g.index, dtype="object")
        label.loc[saturated.fillna(False)] = "SATURATED_HIGH"
        label.loc[(g["ats_pct_off_peak_12w"] > 0.20) & (g["ats_pct_slope_4w"] > 0)] = "REACCEL"
        label.loc[pd.to_numeric(g["ats_quiet_streak_weeks"], errors="coerce") >= 3] = "QUIET_ACCUM"
        label.loc[g["ats_pct_slope_4w"] > 0] = "BUILDING"
        label.loc[g["ats_pct_slope_4w"] < 0] = "FADING"
        label.loc[saturated.fillna(False)] = "SATURATED_HIGH"
        g["ats_phase_label"] = label

        frames.append(
            g[
                [
                    "ticker",
                    "week",
                    "ats_high_streak_weeks",
                    "ats_quiet_streak_weeks",
                    "ats_pos_z_streak_weeks",
                    "ats_pct_slope_4w",
                    "ats_z_slope_4w",
                    "ats_pct_off_peak_12w",
                    "ats_shares_ratio_prev8",
                    "ats_saturated_flag",
                    "ats_phase_label",
                ]
            ]
        )

    return pd.concat(frames, axis=0, ignore_index=True)


def _compute_ats_phase_features(base: pd.DataFrame, selected_run_root: Path | None, repo_root: Path) -> pd.DataFrame:
    cols = ["signal_key"] + ATS_PHASE_ANALYSIS_COLS
    out = base[["signal_key"]].copy()
    for c in ATS_PHASE_ANALYSIS_COLS:
        out[c] = pd.NA
    if base.empty:
        return out[cols]

    work = base[["signal_key", "ticker", "signal_date"]].copy()
    work["ticker"] = work["ticker"].astype(str).str.upper().str.strip()
    work["signal_date"] = _normalize_dt_col(work["signal_date"])

    tier_col = "step05__tier_mode" if "step05__tier_mode" in base.columns else None
    tier = base[tier_col].astype(str).str.upper().str.strip() if tier_col else pd.Series("T2", index=base.index)
    work["ats_phase_tier"] = tier.where(tier.isin(["T1", "T2"]), "T2")
    lag_weeks = work["ats_phase_tier"].map({"T1": 2, "T2": 4}).fillna(4).astype(int)
    anchor = work["signal_date"] - pd.to_timedelta(7 * lag_weeks, unit="D")
    anchor = anchor - pd.to_timedelta(anchor.dt.weekday.fillna(0).astype(int), unit="D")
    work["ats_phase_anchor_week"] = anchor.dt.normalize()

    merged_parts: list[pd.DataFrame] = []
    for tier_mode in ["T1", "T2"]:
        left = work[work["ats_phase_tier"] == tier_mode].copy()
        left = left.dropna(subset=["ticker", "ats_phase_anchor_week"])
        if left.empty:
            continue
        hist = _load_step1_weekly_history(selected_run_root=selected_run_root, repo_root=repo_root, tier_mode=tier_mode)
        hist_phase = _prepare_ats_phase_history(hist)
        if hist_phase.empty:
            merged_parts.append(left)
            continue

        left = left.sort_values(["ticker", "ats_phase_anchor_week"])
        right = hist_phase.sort_values(["ticker", "week"])
        joined_parts: list[pd.DataFrame] = []
        for ticker, left_t in left.groupby("ticker", sort=False):
            right_t = right[right["ticker"] == ticker]
            if right_t.empty:
                joined_parts.append(left_t.copy())
                continue
            j = pd.merge_asof(
                left_t.sort_values("ats_phase_anchor_week"),
                right_t.sort_values("week"),
                left_on="ats_phase_anchor_week",
                right_on="week",
                direction="backward",
                allow_exact_matches=True,
            )
            j["ticker"] = ticker
            joined_parts.append(j)
        joined = pd.concat(joined_parts, axis=0, ignore_index=True) if joined_parts else left.copy()
        joined = joined.rename(columns={"week": "ats_phase_week_used"})
        joined["ats_phase_age_days"] = (joined["signal_date"] - joined["ats_phase_week_used"]).dt.days
        merged_parts.append(joined)

    if not merged_parts:
        return out[cols]

    merged = pd.concat(merged_parts, axis=0, ignore_index=True)
    payload_cols = ["signal_key"] + [c for c in ATS_PHASE_ANALYSIS_COLS if c in merged.columns]
    payload = merged[payload_cols].copy()
    out = out.drop(columns=[c for c in ATS_PHASE_ANALYSIS_COLS if c in out.columns], errors="ignore").merge(
        payload, on="signal_key", how="left"
    )
    for c in ATS_PHASE_ANALYSIS_COLS:
        if c not in out.columns:
            out[c] = pd.NA
    return out[cols]


def _compute_long_norepeat_features(base: pd.DataFrame) -> pd.DataFrame:
    cols = ["signal_key"] + NO_REPEAT_ANALYSIS_COLS
    out = pd.DataFrame({"signal_key": base.get("signal_key", pd.Series(dtype=str))})
    if "signal_key" not in base.columns:
        for c in NO_REPEAT_ANALYSIS_COLS:
            out[c] = pd.NA
        return out.reindex(columns=cols)

    work = base[["signal_key"]].copy()
    work["ticker"] = base.get("ticker", pd.Series(index=base.index, dtype=object)).astype(str).str.upper().str.strip()
    work["signal_date"] = _normalize_dt_col(base.get("signal_date", pd.Series(index=base.index, dtype=object)))

    current_dir = base.get("step05__final_direction", base.get("final_direction"))
    legacy_dir = base.get("step05__legacy_direction", base.get("legacy_direction"))
    if current_dir is None:
        current_dir = pd.Series(index=base.index, dtype=object)
    if legacy_dir is None:
        legacy_dir = pd.Series(index=base.index, dtype=object)
    work["current_is_long"] = current_dir.astype(str).str.upper().eq("LONG")
    work["legacy_is_long"] = legacy_dir.astype(str).str.upper().eq("LONG")

    valid = work["signal_date"].notna() & work["ticker"].ne("") & work["ticker"].ne("NAN")
    valid_idx = work.index[valid]
    if len(valid_idx) == 0:
        for c in NO_REPEAT_ANALYSIS_COLS:
            out[c] = pd.NA
        return out.reindex(columns=cols)

    work_valid = work.loc[valid_idx].copy()

    def _gap_by_direction(long_col: str) -> pd.Series:
        gaps = pd.Series(index=work.index, dtype="float64")
        subset = work_valid.loc[work_valid[long_col], ["ticker", "signal_date"]].copy()
        if subset.empty:
            return gaps
        subset = subset.sort_values(["ticker", "signal_date"])
        prev = subset.groupby("ticker")["signal_date"].shift(1)
        g = (subset["signal_date"] - prev).dt.days.astype("float64")
        gaps.loc[subset.index] = g.values
        return gaps

    current_gap = _gap_by_direction("current_is_long")
    legacy_gap = _gap_by_direction("legacy_is_long")

    out["current_long_prev_gap_days"] = pd.Series(pd.NA, index=base.index, dtype="Int64")
    out.loc[current_gap.index, "current_long_prev_gap_days"] = pd.to_numeric(current_gap, errors="coerce").round().astype("Int64")
    out["legacy_long_prev_gap_days"] = pd.Series(pd.NA, index=base.index, dtype="Int64")
    out.loc[legacy_gap.index, "legacy_long_prev_gap_days"] = pd.to_numeric(legacy_gap, errors="coerce").round().astype("Int64")

    for w in NO_REPEAT_WINDOWS_DAYS:
        ccol = f"gate_current_long_norepeat_{w}d_pass"
        lcol = f"gate_legacy_long_norepeat_{w}d_pass"
        out[ccol] = pd.Series(pd.NA, index=base.index, dtype="boolean")
        out[lcol] = pd.Series(pd.NA, index=base.index, dtype="boolean")

        c_ok_mask = valid & work["current_is_long"]
        l_ok_mask = valid & work["legacy_is_long"]
        # Pass if first signal for ticker or prior LONG signal is older than window.
        out.loc[c_ok_mask, ccol] = current_gap.loc[c_ok_mask].isna() | (current_gap.loc[c_ok_mask] > w)
        out.loc[l_ok_mask, lcol] = legacy_gap.loc[l_ok_mask].isna() | (legacy_gap.loc[l_ok_mask] > w)

    for c in NO_REPEAT_ANALYSIS_COLS:
        if c not in out.columns:
            out[c] = pd.NA
    return out.reindex(columns=cols)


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


def _compute_rsi_wilder(close: pd.Series, period: int = RSI_PERIOD) -> pd.Series:
    """Compute RSI using Wilder smoothing (Finviz-style RSI(14))."""
    c = pd.to_numeric(close, errors="coerce").astype(float)
    n = max(1, int(period))
    out = pd.Series(np.nan, index=c.index, dtype="float64")
    if len(c) <= n:
        return out

    delta = c.diff().to_numpy(dtype=float)
    gains = np.where(delta > 0.0, delta, 0.0)
    losses = np.where(delta < 0.0, -delta, 0.0)

    # Wilder seed: simple averages over first `n` deltas (rows 1..n).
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


def _get_forward_returns_and_sma(signals: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    return_horizons = {
        "1d_ret": 1,
        "2d_ret": 2,
        "3d_ret": 3,
        "4d_ret": 4,
        "5d_ret": 5,
        "10d_ret": 10,
    }
    ret_cols = ["signal_key"] + RETURN_COLS
    sma_cols = ["signal_key"] + OHLCV_ANALYSIS_COLS
    out = signals[["signal_key", "ticker", "signal_date"]].copy().reset_index(drop=True)
    rets = out[["signal_key"]].copy()
    smas = out[["signal_key"]].copy()
    for col in RETURN_COLS:
        rets[col] = pd.NA
    for col in OHLCV_ANALYSIS_COLS:
        smas[col] = pd.NA
    if out.empty:
        return rets[ret_cols], smas[sma_cols]

    tickers = sorted(set(out["ticker"].dropna().astype(str).str.upper().str.strip()))
    min_date = pd.to_datetime(out["signal_date"], errors="coerce").min()
    max_date = pd.to_datetime(out["signal_date"], errors="coerce").max()
    if pd.isna(min_date) or pd.isna(max_date) or not tickers:
        return rets[ret_cols], smas[sma_cols]

    # Include enough history for SMA200 (calendar days buffer for holidays/weekends).
    start_date = (min_date - pd.Timedelta(days=420)).date()
    # Pull through today so we can measure post-signal peak/trough timing to latest bar.
    end_date = max((max_date + pd.Timedelta(days=60)).date(), datetime.now().date())

    bars = get_ohlcv_daily(
        tickers=tickers,
        start_date=start_date,
        end_date=end_date,
        source_order_override=["db"],  # Force Postgres-only fetch as requested.
        allow_db_writes=False,
    )
    if bars.empty:
        print("Warning: no OHLCV returned from Postgres; return columns will be blank.")
        return rets[ret_cols], smas[sma_cols]

    bars["ticker"] = bars["ticker"].astype(str).str.upper().str.strip()
    bars["date"] = _normalize_dt_col(bars["date"])
    bars["open"] = pd.to_numeric(bars["open"], errors="coerce")
    bars["close"] = pd.to_numeric(bars["close"], errors="coerce")
    bars["high"] = pd.to_numeric(bars["high"], errors="coerce")
    bars["low"] = pd.to_numeric(bars["low"], errors="coerce")
    bars = bars.dropna(subset=["date", "close", "high", "low"]).sort_values(["ticker", "date"])

    by_ticker: dict[str, pd.DataFrame] = {}
    for t, grp in bars.groupby("ticker"):
        g = grp.reset_index(drop=True).copy()
        for w in SMA_WINDOWS:
            g[f"sma_{w}"] = g["close"].rolling(window=w, min_periods=w).mean()
        g[f"rsi_{RSI_PERIOD}"] = _compute_rsi_wilder(g["close"], period=RSI_PERIOD)
        # 52-week extrema are shifted to avoid lookahead bias on signal day.
        g["high_52w"] = g["high"].rolling(window=252, min_periods=200).max().shift(1)
        g["low_52w"] = g["low"].rolling(window=252, min_periods=200).min().shift(1)
        by_ticker[t] = g

    def resolve_idx(ticker: str, signal_date: Any) -> tuple[pd.DataFrame | None, int]:
        b = by_ticker.get(str(ticker).upper())
        if b is None or b.empty:
            return None, -1
        sdt = pd.to_datetime(signal_date, errors="coerce")
        if pd.isna(sdt):
            return b, -1
        dates = b["date"].values
        idx = dates.searchsorted(pd.Timestamp(sdt).to_datetime64(), side="left")
        if idx >= len(b):
            return b, -1
        return b, int(idx)

    for i, row in out.iterrows():
        b, idx = resolve_idx(row["ticker"], row["signal_date"])
        if b is None or idx < 0:
            continue
        signal_close_px = float(b.iloc[idx]["close"])
        if signal_close_px == 0.0:
            continue

        # Execution assumption: signal is generated after close(t), order enters at open(t+1).
        entry_idx = idx + 1
        if entry_idx >= len(b):
            continue
        entry_open = pd.to_numeric(pd.Series([b.iloc[entry_idx].get("open", pd.NA)]), errors="coerce").iloc[0]
        if pd.isna(entry_open) or float(entry_open) == 0.0:
            continue
        entry_open_px = float(entry_open)

        for col, horizon in return_horizons.items():
            target_idx = idx + horizon
            if target_idx >= len(b):
                continue
            exit_px = float(b.iloc[target_idx]["close"])
            rets.at[i, col] = (exit_px / entry_open_px) - 1.0

        for w in SMA_WINDOWS:
            sma_v = b.iloc[idx][f"sma_{w}"]
            if pd.isna(sma_v) or float(sma_v) == 0.0:
                continue
            smas.at[i, f"sma_{w}"] = float(sma_v)
            smas.at[i, f"close_vs_sma_{w}"] = (signal_close_px / float(sma_v)) - 1.0
        rsi_v = pd.to_numeric(pd.Series([b.iloc[idx].get(f"rsi_{RSI_PERIOD}", pd.NA)]), errors="coerce").iloc[0]
        if pd.notna(rsi_v):
            smas.at[i, f"rsi_{RSI_PERIOD}"] = float(rsi_v)

        # Signal-day and pre-signal day returns (open->close) for bias diagnostics.
        for lag in range(0, 6):
            lag_idx = idx - lag
            if lag_idx < 0:
                continue
            lag_open = pd.to_numeric(pd.Series([b.iloc[lag_idx].get("open", pd.NA)]), errors="coerce").iloc[0]
            lag_close = pd.to_numeric(pd.Series([b.iloc[lag_idx].get("close", pd.NA)]), errors="coerce").iloc[0]
            if pd.isna(lag_open) or pd.isna(lag_close) or float(lag_open) == 0.0:
                continue
            col = "t_ret" if lag == 0 else f"t_minus_{lag}_ret"
            smas.at[i, col] = (float(lag_close) / float(lag_open)) - 1.0

        h52 = b.iloc[idx]["high_52w"]
        l52 = b.iloc[idx]["low_52w"]
        if not pd.isna(h52) and float(h52) != 0.0 and not pd.isna(l52) and float(l52) != 0.0:
            h52f = float(h52)
            l52f = float(l52)
            pvh = (signal_close_px / h52f) if h52f != 0.0 else pd.NA
            pvl = (signal_close_px / l52f) if l52f != 0.0 else pd.NA
            smas.at[i, "high_52w"] = h52f
            smas.at[i, "low_52w"] = l52f
            smas.at[i, "price_vs_52w_high"] = pvh
            smas.at[i, "price_vs_52w_low"] = pvl
            smas.at[i, "price_vs_52w_ready"] = True
            if pd.isna(pvh):
                smas.at[i, "price_vs_52w_band_ok"] = pd.NA
            else:
                # Requested gate: skip if >0.92 or <0.60.
                smas.at[i, "price_vs_52w_band_ok"] = bool((pvh <= 0.92) and (pvh >= 0.60))
        else:
            smas.at[i, "price_vs_52w_ready"] = False

        # Post-signal path stats (day+1 onward) to latest available bar.
        future = b.iloc[idx + 1 :].reset_index(drop=True)
        if not future.empty:
            highs = pd.to_numeric(future["high"], errors="coerce")
            lows = pd.to_numeric(future["low"], errors="coerce")
            latest_date = pd.to_datetime(future.iloc[-1]["date"], errors="coerce")
            smas.at[i, "post_latest_date"] = latest_date.date().isoformat() if pd.notna(latest_date) else pd.NA
            smas.at[i, "post_window_bdays"] = int(len(future))

            if highs.notna().any():
                peak_pos = int(highs.fillna(float("-inf")).values.argmax())
                peak_px = float(highs.iloc[peak_pos])
                peak_date = pd.to_datetime(future.iloc[peak_pos]["date"], errors="coerce")
                smas.at[i, "post_peak_ret_to_latest"] = (peak_px / signal_close_px) - 1.0
                smas.at[i, "post_peak_bdays"] = peak_pos + 1
                smas.at[i, "post_peak_date"] = peak_date.date().isoformat() if pd.notna(peak_date) else pd.NA

            if lows.notna().any():
                trough_pos = int(lows.fillna(float("inf")).values.argmin())
                trough_px = float(lows.iloc[trough_pos])
                trough_date = pd.to_datetime(future.iloc[trough_pos]["date"], errors="coerce")
                smas.at[i, "post_trough_ret_to_latest"] = (trough_px / signal_close_px) - 1.0
                smas.at[i, "post_trough_bdays"] = trough_pos + 1
                smas.at[i, "post_trough_date"] = trough_date.date().isoformat() if pd.notna(trough_date) else pd.NA

    smas["sma_ready_200"] = pd.to_numeric(smas["sma_200"], errors="coerce").notna().astype(int)
    return rets[ret_cols], smas[sma_cols]


def _score_long_quality_prob(
    output_df: pd.DataFrame,
    *,
    spec_mode: str = "claude",
    cv_folds: int = 5,
    min_train_rows: int = 300,
    apply_hard_kills: bool | None = None,
    core_threshold: float = 0.35,
    elite_threshold: float = 0.40,
    starter_threshold: float = 0.30,
    rule_watch_min_prob: float = 0.28,
    hard_kill_ret20_max: float = 0.25,
    hard_kill_range_max: float = 0.35,
    hard_kill_compression_min: float = 15.0,
    hard_kill_earnings_bdays: int = 7,
    random_state: int = 42,
) -> pd.DataFrame:
    """
    Train/score LONG quality probabilities in-place.
    Target: 5d_ret > 5%.
    """
    out = output_df.copy()
    for c in LONG_ML_ANALYSIS_COLS:
        if c not in out.columns:
            out[c] = pd.NA

    spec_mode = str(spec_mode).strip().lower()
    if spec_mode not in {"generic", "claude"}:
        spec_mode = "claude"
    if apply_hard_kills is None:
        apply_hard_kills = (spec_mode == "claude")

    def _first_numeric(candidates: list[str]) -> tuple[pd.Series, str | None]:
        for c in candidates:
            if c not in out.columns:
                continue
            s = pd.to_numeric(out[c], errors="coerce")
            if s.notna().any():
                return s, c
        return pd.Series(float("nan"), index=out.index, dtype="float64"), None

    direction_col = None
    for c in ["step05__entry_direction", "step05__final_direction", "entry_direction", "final_direction"]:
        if c in out.columns:
            direction_col = c
            break
    if direction_col is None:
        print("Warning: could not find direction column; long_quality_prob not computed.")
        return out

    long_mask = out[direction_col].astype(str).str.upper().eq("LONG")
    if not long_mask.any():
        print("Info: no LONG rows found; long_quality_prob columns left blank.")
        return out

    # Claude decision-tree helper signals (computed for all rows for transparency).
    z_score, _ = _first_numeric(["step05__step01_history__z_score", "step01_history__z_score", "step03__step01_history__z_score"])
    ret20, _ = _first_numeric(["step05__ret_20d", "step03__ret_20d"])
    ret60, _ = _first_numeric(["step05__ret_60d", "step03__ret_60d"])
    atr_pct, _ = _first_numeric(["step05__atr_pct", "step02__atr_pct", "step03__atr_pct"])
    range_pct, _ = _first_numeric(["step05__range_pct"])
    compression, _ = _first_numeric(["step05__compression_score", "step03__compression_score"])
    absorption_count, _ = _first_numeric(["step05__absorption_count", "step03__absorption_count"])
    pattern_score, _ = _first_numeric(["step03__pattern_score", "step05__pattern_score"])
    travel_60d, _ = _first_numeric(["step05__travel_60d", "step03__travel_60d"])
    slope_mom, _ = _first_numeric(["step05__avwap_slope_mom_norm", "step03__avwap_slope_mom_norm"])
    slope_norm, _ = _first_numeric(["step05__avwap_slope_norm", "step03__avwap_slope_norm"])
    vwap_dist, _ = _first_numeric(["step05__vwap_dist_pct", "step03__vwap_dist_pct"])
    days_to_earnings, _ = _first_numeric(
        [
            "step05__days_to_earnings",
            "step03__days_to_earnings",
            "days_to_earnings",
        ]
    )

    slope_dual_raw = (slope_norm > 0.0) & (slope_mom > 0.0) & (vwap_dist > -0.01)
    slope_dual_ready = slope_norm.notna() & slope_mom.notna() & vwap_dist.notna()
    slope_dual = pd.Series(pd.NA, index=out.index, dtype="boolean")
    slope_dual.loc[slope_dual_ready] = slope_dual_raw.loc[slope_dual_ready].astype(bool)
    out.loc[long_mask, "long_quality_slope_dual_confirm"] = slope_dual.loc[long_mask]

    rule_score = pd.Series(0, index=out.index, dtype="int64")
    rule_score += (atr_pct > 0.04).fillna(False).astype(int) * 2
    rule_score += (compression > 20.0).fillna(False).astype(int) * 2
    rule_score += (pattern_score > 30.0).fillna(False).astype(int) * 2
    rule_score += (z_score > -0.30).fillna(False).astype(int)
    rule_score += (ret20 < 0.10).fillna(False).astype(int)
    rule_score += (ret60 < 0.25).fillna(False).astype(int)
    rule_score += (travel_60d > 0.35).fillna(False).astype(int)
    rule_score += (slope_mom > 0.0).fillna(False).astype(int)
    out.loc[long_mask, "long_quality_rule_score"] = rule_score.loc[long_mask].astype("Int64")

    hard_kill_conditions: dict[str, pd.Series] = {
        "z_below_-0.50": (z_score < -0.50).fillna(False),
        "ret20_overextended": (ret20 > hard_kill_ret20_max).fillna(False),
        "atr_too_low": (atr_pct < 0.02).fillna(False),
        "range_noise": ((range_pct > hard_kill_range_max) & (compression < hard_kill_compression_min)).fillna(False),
        "absorption_gt0": (absorption_count > 0).fillna(False),
    }
    if days_to_earnings.notna().any():
        hard_kill_conditions["earnings_blackout"] = (days_to_earnings <= float(hard_kill_earnings_bdays)).fillna(False)

    hard_kill = pd.Series(False, index=out.index, dtype="bool")
    reason = pd.Series("", index=out.index, dtype="object")
    for label, cond in hard_kill_conditions.items():
        hard_kill = hard_kill | cond
        first = cond & reason.eq("")
        add = cond & reason.ne("")
        reason.loc[first] = label
        reason.loc[add] = reason.loc[add] + ";" + label
    out.loc[long_mask, "long_quality_hard_kill"] = hard_kill.loc[long_mask]
    out.loc[long_mask, "long_quality_hard_kill_reason"] = reason.loc[long_mask].replace("", pd.NA)
    out.loc[long_mask, "long_quality_spec_mode"] = spec_mode
    pre_action = pd.Series(pd.NA, index=out.index, dtype="object")
    pre_action.loc[long_mask & hard_kill] = "SKIP_HARD_KILL"
    out.loc[long_mask, "long_quality_action"] = pre_action.loc[long_mask]

    try:
        from sklearn.compose import ColumnTransformer
        from sklearn.ensemble import HistGradientBoostingClassifier
        from sklearn.impute import SimpleImputer
        from sklearn.metrics import roc_auc_score
        from sklearn.model_selection import StratifiedKFold, cross_val_predict
        from sklearn.pipeline import Pipeline
        from sklearn.preprocessing import OneHotEncoder
    except Exception as exc:
        print(f"Warning: sklearn unavailable ({exc}); long_quality_prob not computed.")
        return out

    if spec_mode == "claude":
        numeric_candidates = [
            "step03__pattern_score",
            "step05__step01_history__z_score",
            "step01_history__z_score",
            "step05__rr_expected",
            "step05__atr_pct",
            "step05__travel_60d",
            "step05__vol_persist_60d",
            "step05__bias_long_avwap_dist_pct",
            "step05__avwap_slope_mom_norm",
            "step05__avwap_slope_norm",
            "step05__vwap_dist_pct",
            "step05__ret_20d",
            "step05__ret_60d",
            "step05__compression_score",
            "step05__absorption_count",
            "step05__latent_score",
            "step05__watch_score",
            "step05__vol_expansion",
            "step05__range_pct",
            "step05__risk_mult",
            "step05__regime_score",
            "step04__regime_score",
            "step02__capability",
            "step02__range_eff",
            "step02__adv_usd",
            "step02__atr_pct",
            "step05__factor_v3_score_long",
            "close_vs_sma_20",
            "close_vs_sma_50",
            "close_vs_sma_200",
            "price_vs_52w_high",
            "price_vs_52w_low",
            "sma_ready_200",
            "gate_ret60_ret20_ok",
            "step05__quality_score",
            "long_quality_slope_dual_confirm",
            "long_quality_rule_score",
            "step05__sma20_dist",
            "step05__sma50_dist",
            "step05__sma200_dist",
            "step05__sma50_vs_200",
            "step05__dd_52w",
            "step05__sma200_slope_20d",
            "step05__is_clear_downtrend",
            "step05__is_strong_downtrend",
            "step05__is_clear_uptrend",
            "step05__is_strong_uptrend",
        ]
        categorical_candidates = [
            "step05__lane",
            "step05__entry_regime",
            "step05__signal_class",
            "step05__quality_band",
            "step04__regime",
            "step05__market_regime",
        ]
    else:
        numeric_candidates = [
            "step03__pattern_score",
            "step05__step01_history__z_score",
            "step01_history__z_score",
            "step05__rr_expected",
            "step05__atr_pct",
            "step05__travel_60d",
            "step03__travel_60d",
            "step05__vol_persist_60d",
            "step05__bias_long_avwap_dist_pct",
            "step05__avwap_slope_mom_norm",
            "step05__avwap_slope_norm",
            "step05__ret_20d",
            "step03__ret_20d",
            "step05__ret_60d",
            "step03__ret_60d",
            "step05__compression_score",
            "step05__latent_score",
            "step05__watch_score",
            "step05__vol_expansion",
            "step05__range_pct",
            "step05__vwap_dist_pct",
            "step05__risk_mult",
            "step05__regime_score",
            "step02__capability",
            "step02__range_eff",
            "step02__adv_usd",
            "step02__atr_pct",
            "step04__regime_score",
            "close_vs_sma_20",
            "close_vs_sma_50",
            "close_vs_sma_200",
            "price_vs_52w_high",
            "price_vs_52w_low",
            "sma_ready_200",
            "gate_ret60_ret20_ok",
            "step05__sma20_dist",
            "step05__sma50_dist",
            "step05__sma200_dist",
            "step05__sma50_vs_200",
            "step05__dd_52w",
            "step05__sma200_slope_20d",
            "step05__is_clear_downtrend",
            "step05__is_strong_downtrend",
            "step05__is_clear_uptrend",
            "step05__is_strong_uptrend",
        ]
        categorical_candidates = [
            "step05__lane",
            "step03__lane",
            "step05__entry_regime",
            "step05__signal_class",
            "step05__quality_band",
            "step04__regime",
            "step05__market_regime",
        ]
    num_cols = [c for c in numeric_candidates if c in out.columns]
    cat_cols = [c for c in categorical_candidates if c in out.columns]
    if not num_cols and not cat_cols:
        print("Warning: no LONG ML feature columns available; long_quality_prob not computed.")
        return out

    block_mask = hard_kill if apply_hard_kills else pd.Series(False, index=out.index, dtype="bool")
    target_mask = long_mask & out["5d_ret"].notna() & (~block_mask)
    y = (pd.to_numeric(out.loc[target_mask, "5d_ret"], errors="coerce") > 0.05).astype(int)
    n_train = int(y.shape[0])
    n_pos = int(y.sum())
    n_neg = int(n_train - n_pos)

    out.loc[target_mask, "long_quality_target_gt5_5d"] = y.astype(int).values
    out.loc[target_mask, "long_quality_train_row"] = 1
    out.loc[long_mask, "long_quality_model_name"] = "HistGradientBoostingClassifier"

    if n_train < min_train_rows or n_pos < 10 or n_neg < 10:
        print(
            "Warning: insufficient LONG training rows for ML "
            f"(n={n_train}, pos={n_pos}, neg={n_neg}, min_rows={min_train_rows})."
        )
        return out

    X_train = out.loc[target_mask, num_cols + cat_cols].copy()
    score_mask = long_mask & (~block_mask)
    X_all_long = out.loc[score_mask, num_cols + cat_cols].copy()

    keep_num: list[str] = []
    for c in num_cols:
        train_num = pd.to_numeric(X_train[c], errors="coerce")
        if train_num.notna().any():
            keep_num.append(c)
    keep_cat: list[str] = []
    for c in cat_cols:
        if X_train[c].notna().any():
            keep_cat.append(c)
    num_cols = keep_num
    cat_cols = keep_cat
    if not num_cols and not cat_cols:
        print("Warning: LONG ML features were all-null in training window; scoring skipped.")
        return out

    X_train = X_train[num_cols + cat_cols].copy()
    X_all_long = X_all_long[num_cols + cat_cols].copy()

    for c in num_cols:
        X_train[c] = pd.to_numeric(X_train[c], errors="coerce")
        X_all_long[c] = pd.to_numeric(X_all_long[c], errors="coerce")
    for c in cat_cols:
        X_train[c] = X_train[c].astype("string")
        X_all_long[c] = X_all_long[c].astype("string")

    num_pipe = Pipeline(
        steps=[
            ("imputer", SimpleImputer(strategy="median")),
        ]
    )
    try:
        onehot = OneHotEncoder(handle_unknown="ignore", sparse_output=False)
    except TypeError:
        onehot = OneHotEncoder(handle_unknown="ignore", sparse=False)
    cat_pipe = Pipeline(
        steps=[
            ("imputer", SimpleImputer(strategy="most_frequent")),
            ("onehot", onehot),
        ]
    )
    prep = ColumnTransformer(
        transformers=[
            ("num", num_pipe, num_cols),
            ("cat", cat_pipe, cat_cols),
        ],
        sparse_threshold=0.0,
    )
    model = HistGradientBoostingClassifier(
        learning_rate=0.05,
        max_leaf_nodes=31,
        max_depth=4,
        min_samples_leaf=20,
        l2_regularization=0.1,
        random_state=random_state,
    )
    clf = Pipeline(steps=[("prep", prep), ("model", model)])

    folds = min(max(2, int(cv_folds)), n_pos, n_neg)
    cv = StratifiedKFold(n_splits=folds, shuffle=True, random_state=random_state)
    oof_prob = cross_val_predict(clf, X_train, y, cv=cv, method="predict_proba")[:, 1]
    auc_cv = float(roc_auc_score(y, oof_prob))
    out.loc[target_mask, "long_quality_prob_oof"] = oof_prob

    clf.fit(X_train, y)
    pred_prob = clf.predict_proba(X_all_long)[:, 1]
    out.loc[score_mask, "long_quality_prob"] = pred_prob

    p = pd.to_numeric(out["long_quality_prob"], errors="coerce")
    tiers = pd.Series(pd.NA, index=out.index, dtype="object")
    tiers.loc[long_mask & hard_kill] = "HARD_KILL"
    tiers.loc[p >= 0.50] = "ULTRA"
    tiers.loc[(p >= elite_threshold) & (p < 0.50)] = "ELITE"
    tiers.loc[(p >= core_threshold) & (p < elite_threshold)] = "CORE"
    tiers.loc[(p >= starter_threshold) & (p < core_threshold)] = "STARTER"
    tiers.loc[p < starter_threshold] = "LOW"
    out["long_quality_tier"] = tiers

    take_p038 = pd.Series(pd.NA, index=out.index, dtype="boolean")
    take_p040 = pd.Series(pd.NA, index=out.index, dtype="boolean")
    take_p038.loc[score_mask] = (p.loc[score_mask] >= 0.38)
    take_p040.loc[score_mask] = (p.loc[score_mask] >= 0.40)
    out["long_quality_take_p038"] = take_p038
    out["long_quality_take_p040"] = take_p040

    action = pd.Series(pd.NA, index=out.index, dtype="object")
    action.loc[long_mask & hard_kill] = "SKIP_HARD_KILL"
    can_act = score_mask & p.notna()
    action.loc[can_act & (p >= elite_threshold)] = "TAKE"
    slope_true = slope_dual.fillna(False).astype(bool)
    action.loc[can_act & (p >= core_threshold) & (p < elite_threshold) & slope_true] = "TAKE"
    action.loc[can_act & (p >= core_threshold) & (p < elite_threshold) & (~slope_true)] = "WATCH_NEEDS_SLOPE"
    action.loc[can_act & (p < core_threshold) & (p >= rule_watch_min_prob) & (rule_score >= 9)] = "WATCH_RULE9"
    action.loc[can_act & action.isna()] = "SKIP_LOW_PROB"
    out.loc[long_mask, "long_quality_action"] = action.loc[long_mask]

    out.loc[long_mask, "long_quality_model_auc_cv"] = auc_cv
    out.loc[long_mask, "long_quality_model_n_train"] = n_train
    out.loc[long_mask, "long_quality_model_n_features"] = len(num_cols) + len(cat_cols)
    out.loc[long_mask, "long_quality_spec_mode"] = spec_mode
    print(
        "LONG ML quality scoring complete: "
        f"train_n={n_train}, pos={n_pos}, neg={n_neg}, folds={folds}, "
        f"features={len(num_cols)+len(cat_cols)}, auc_cv={auc_cv:.4f}, "
        f"spec={spec_mode}, hard_kills={'on' if apply_hard_kills else 'off'}, blocked={int((long_mask & hard_kill).sum())}"
    )
    return out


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
            "Base Step5 signal history file (parquet/csv). "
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
    parser.add_argument(
        "--disable-long-ml-quality",
        action="store_true",
        help="Disable LONG ML probability scoring (long_quality_prob columns).",
    )
    parser.add_argument(
        "--long-ml-spec",
        type=str,
        default="claude",
        choices=["claude", "generic"],
        help="LONG ML scoring protocol. 'claude' applies doc-aligned hard-kill + action logic.",
    )
    parser.add_argument(
        "--long-ml-cv-folds",
        type=int,
        default=5,
        help="Cross-validation folds for LONG ML out-of-fold probabilities (default: 5).",
    )
    parser.add_argument(
        "--long-ml-min-train-rows",
        type=int,
        default=300,
        help="Minimum labeled LONG rows required to train LONG ML model (default: 300).",
    )
    parser.add_argument(
        "--long-ml-core-threshold",
        type=float,
        default=0.35,
        help="Core probability threshold (default: 0.35).",
    )
    parser.add_argument(
        "--long-ml-elite-threshold",
        type=float,
        default=0.40,
        help="Elite probability threshold (default: 0.40).",
    )
    parser.add_argument(
        "--long-ml-rule-watch-min",
        type=float,
        default=0.28,
        help="Rule-score watchlist lower prob bound (default: 0.28).",
    )
    parser.add_argument(
        "--long-ml-hard-kills",
        type=str,
        default="auto",
        choices=["auto", "on", "off"],
        help="Hard-kill mode for LONG ML scoring (default: auto; on for claude spec, off for generic).",
    )
    parser.add_argument(
        "--long-ml-hardkill-ret20-max",
        type=float,
        default=0.25,
        help="Hard-kill threshold for ret_20d (default: 0.25; set 0.30 for SMA doc variant).",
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
        run_parq = selected_run_root / "signals" / "step5_universe_history.parquet"
        run_csv = selected_run_root / "signals" / "step5_universe_history.csv"
        if run_parq.exists():
            base_signals_path = run_parq
        elif run_csv.exists():
            base_signals_path = run_csv
        else:
            base_signals_path = repo_root / "HoneyDew/data/signals/step5_universe_history.parquet"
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
        for c in RETURN_COLS:
            if c not in header_cols:
                header_cols.append(c)
        for c in SMA_ANALYSIS_COLS:
            if c not in header_cols:
                header_cols.append(c)
        for c in W52_ANALYSIS_COLS:
            if c not in header_cols:
                header_cols.append(c)
        for c in GATE_ANALYSIS_COLS:
            if c not in header_cols:
                header_cols.append(c)
        for c in ATS_PHASE_ANALYSIS_COLS:
            if c not in header_cols:
                header_cols.append(c)
        for c in LONG_ML_ANALYSIS_COLS:
            if c not in header_cols:
                header_cols.append(c)
        for c in NO_REPEAT_ANALYSIS_COLS:
            if c not in header_cols:
                header_cols.append(c)
        for c in TREND_GUARDRAIL_COLS:
            if c not in header_cols:
                header_cols.append(c)
        for c in INDUSTRY_ANALYSIS_COLS:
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

    forward_rets, sma_features = _get_forward_returns_and_sma(recent)
    output_df = recent[["signal_key", "ticker", "signal_date"]].reset_index(drop=True).copy()
    if default_params:
        defaults_df = pd.DataFrame([default_params] * len(recent))
        output_df = pd.concat([output_df, defaults_df.reset_index(drop=True)], axis=1)
    output_df = output_df.merge(step05_features_df, on="signal_key", how="left")
    output_df = output_df.merge(step_features_df, on="signal_key", how="left")
    output_df = output_df.merge(forward_rets, on="signal_key", how="left")
    output_df = output_df.merge(sma_features, on="signal_key", how="left")
    ats_phase_features = _compute_ats_phase_features(
        base=output_df[["signal_key", "ticker", "signal_date"] + (["step05__tier_mode"] if "step05__tier_mode" in output_df.columns else [])],
        selected_run_root=selected_run_root,
        repo_root=repo_root,
    )
    output_df = output_df.merge(ats_phase_features, on="signal_key", how="left")
    no_repeat_features = _compute_long_norepeat_features(
        output_df[["signal_key", "ticker", "signal_date"] + [c for c in ["step05__final_direction", "final_direction", "step05__legacy_direction", "legacy_direction"] if c in output_df.columns]]
    )
    output_df = output_df.merge(no_repeat_features, on="signal_key", how="left")
    output_df = _attach_industry(output_df=output_df, base_signals=recent)

    # Gate requested for analysis:
    # NOT (ret_60d > 0.40 AND ret_20d > 0.15)
    ret60 = pd.to_numeric(output_df.get("step05__ret_60d"), errors="coerce")
    ret20 = pd.to_numeric(output_df.get("step05__ret_20d"), errors="coerce")
    if ret60.isna().all() and "step03__ret_60d" in output_df.columns:
        ret60 = pd.to_numeric(output_df.get("step03__ret_60d"), errors="coerce")
    if ret20.isna().all() and "step03__ret_20d" in output_df.columns:
        ret20 = pd.to_numeric(output_df.get("step03__ret_20d"), errors="coerce")
    ready_ret_gate = ret60.notna() & ret20.notna()
    overextended = (ret60 > 0.40) & (ret20 > 0.15)
    gate_overextended = pd.Series(pd.NA, index=output_df.index, dtype="boolean")
    gate_ok = pd.Series(pd.NA, index=output_df.index, dtype="boolean")
    gate_overextended.loc[ready_ret_gate] = overextended.loc[ready_ret_gate]
    gate_ok.loc[ready_ret_gate] = (~overextended.loc[ready_ret_gate])
    output_df["gate_ret60_ret20_overextended"] = gate_overextended
    output_df["gate_ret60_ret20_ok"] = gate_ok

    if not args.disable_long_ml_quality:
        hard_kills_mode = str(args.long_ml_hard_kills).strip().lower()
        apply_hard_kills = None
        if hard_kills_mode == "on":
            apply_hard_kills = True
        elif hard_kills_mode == "off":
            apply_hard_kills = False
        output_df = _score_long_quality_prob(
            output_df,
            spec_mode=str(args.long_ml_spec).strip().lower(),
            cv_folds=max(2, int(args.long_ml_cv_folds)),
            min_train_rows=max(50, int(args.long_ml_min_train_rows)),
            apply_hard_kills=apply_hard_kills,
            core_threshold=float(args.long_ml_core_threshold),
            elite_threshold=float(args.long_ml_elite_threshold),
            rule_watch_min_prob=float(args.long_ml_rule_watch_min),
            hard_kill_ret20_max=float(args.long_ml_hardkill_ret20_max),
        )
    else:
        for c in LONG_ML_ANALYSIS_COLS:
            if c not in output_df.columns:
                output_df[c] = pd.NA

    output_df = output_df.sort_values(["signal_key", "ticker"]).reset_index(drop=True)

    if output_csv_path.exists():
        schema_cols = list(pd.read_csv(output_csv_path, nrows=0).columns)
    else:
        schema_cols = list(output_df.columns)
    if not args.show_defaults:
        schema_cols = [c for c in schema_cols if c not in default_param_cols]
    schema_cols = [c for c in schema_cols if c not in {"20d_ret", "30d_ret"}]
    for c in RETURN_COLS:
        if c not in schema_cols:
            schema_cols.append(c)
    for c in OHLCV_ANALYSIS_COLS:
        if c not in schema_cols:
            schema_cols.append(c)
    for c in GATE_ANALYSIS_COLS:
        if c not in schema_cols:
            schema_cols.append(c)
    for c in ATS_PHASE_ANALYSIS_COLS:
        if c not in schema_cols:
            schema_cols.append(c)
    for c in LONG_ML_ANALYSIS_COLS:
        if c not in schema_cols:
            schema_cols.append(c)
    for c in NO_REPEAT_ANALYSIS_COLS:
        if c not in schema_cols:
            schema_cols.append(c)
    for c in TREND_GUARDRAIL_COLS:
        if c not in schema_cols:
            schema_cols.append(c)
    for c in INDUSTRY_ANALYSIS_COLS:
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
