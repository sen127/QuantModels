#!/usr/bin/env python3
"""
Backfill Orchestrator
Runs HoneyDew Steps 1-5 for a historical date range to populate signal history.
"""

import argparse
import subprocess
import pandas as pd
import sys
import re
import os
from pathlib import Path
from typing import List, Optional

# Ensure repo root is in path
ROOT_DIR = Path(__file__).resolve().parents[3]
HONEYDEW_SCRIPTS = ROOT_DIR / "HoneyDew/scripts"
ATS_FILE_RE = re.compile(r"^ATS_(T1|T2)_(\d{4}-\d{2}-\d{2})\.(csv|parquet)$")
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
try:
    from utilities.postgres import postgres_available, query_postgres_df
except Exception:
    postgres_available = None
    query_postgres_df = None

def run_step(script_name, args, show_step_output: bool = False):
    cmd = [sys.executable, str(HONEYDEW_SCRIPTS / script_name)] + args
    try:
        if show_step_output:
            subprocess.run(cmd, check=True)
        else:
            subprocess.run(cmd, capture_output=True, text=True, check=True)
        return True
    except subprocess.CalledProcessError as e:
        print(f"Error running {script_name}:")
        if show_step_output:
            print(f"exit_code={e.returncode}")
        else:
            print(e.stderr)
        return False

def record_tape(step: str, csv_path: Path, tape_root: Path, asof_date: str) -> None:
    if not csv_path.exists():
        return
    recorder = ROOT_DIR / "utilities" / "record_step_artifacts.py"
    if not recorder.exists():
        print(f"[backfill] WARN: tape recorder missing: {recorder}")
        return
    cmd = [
        sys.executable,
        str(recorder),
        "--step",
        str(step),
        "--csv",
        str(csv_path),
        "--tape-root",
        str(tape_root),
        "--asof-date",
        str(asof_date),
    ]
    try:
        subprocess.run(cmd, check=True)
    except subprocess.CalledProcessError as e:
        print(f"[backfill] WARN: tape record failed for {step}: exit={e.returncode}")

def _has_tickers(csv_path: str) -> bool:
    """Return True when CSV has a ticker-like column and at least one non-empty row."""
    try:
        d = pd.read_csv(csv_path)
    except Exception:
        return False
    if d.empty:
        return False
    if "ticker" in d.columns:
        return d["ticker"].astype(str).str.strip().replace({"nan": ""}).ne("").any()
    if "issueSymbolIdentifier" in d.columns:
        return d["issueSymbolIdentifier"].astype(str).str.strip().replace({"nan": ""}).ne("").any()
    return False


def _list_ats_weeks(ats_dir: Path, tier_mode: str) -> List[pd.Timestamp]:
    tier = str(tier_mode).upper().strip()
    out: List[pd.Timestamp] = []
    for p in ats_dir.iterdir():
        if not p.is_file():
            continue
        m = ATS_FILE_RE.match(p.name)
        if not m:
            continue
        f_tier, d_str, _ext = m.groups()
        if f_tier.upper() != tier:
            continue
        try:
            out.append(pd.to_datetime(d_str).normalize())
        except Exception:
            continue
    return sorted(set(out))

def _list_ats_weeks_db(tier_mode: str) -> List[pd.Timestamp]:
    if postgres_available is None or query_postgres_df is None:
        raise RuntimeError("Postgres helper unavailable for ATS db source.")
    if not postgres_available():
        raise RuntimeError("Postgres env is not configured (PGHOST/PGDATABASE/PGUSER/PGPASSWORD).")
    tmode = str(tier_mode).upper().strip()
    clauses = []
    params: list[object] = []
    if tmode in {"T1", "T2"}:
        clauses.append("tier = %s")
        params.append(tmode)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    q = f"""
        SELECT DISTINCT week::date AS week
        FROM public.ats_weekly
        {where}
        ORDER BY week
    """
    df = query_postgres_df(q, params=params)
    if df is None or df.empty or "week" not in df.columns:
        return []
    weeks = pd.to_datetime(df["week"], errors="coerce").dropna().dt.normalize().tolist()
    return sorted(set(weeks))

def _resolve_week_for_date(target_date: pd.Timestamp, available_weeks: List[pd.Timestamp]) -> Optional[pd.Timestamp]:
    if not available_weeks:
        return None
    t = pd.to_datetime(target_date).normalize()
    prior = [w for w in available_weeks if w <= t]
    return prior[-1] if prior else None


def _expected_step2_tradable_path(step1_candidates_path: str) -> Path:
    p = Path(step1_candidates_path)
    return p.parent / f"step2_tradable_{p.stem}.csv"


def _expected_step3_ranked_path(step2_tradable_path) -> Path:
    p = Path(step2_tradable_path)
    return p.parent / f"step3_ranked_{p.stem}.csv"

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--start-date", required=True)
    parser.add_argument("--end-date", required=True)
    parser.add_argument("--tier-mode", default="T2", choices=["T1", "T2"])
    parser.add_argument("--source", default="tiingo", choices=["tiingo", "alphavantage", "yahoo"])
    parser.add_argument(
        "--ats-source",
        default="db",
        choices=["db", "file"],
        help="ATS source mode: db=Postgres ats_weekly (default), file=filesystem ATS_*.{csv,parquet}",
    )
    parser.add_argument(
        "--ats-dir",
        default="",
        help="Path to ATS weekly files (finra). Defaults to market_data/raw/ats/finra.",
    )
    parser.add_argument(
        "--max-cache-age-days",
        type=int,
        default=1,
        help="Step2 cache freshness window in days (higher = fewer refresh downloads).",
    )
    parser.add_argument(
        "--cache-fresh-days",
        type=int,
        default=1,
        help="Step3 cache freshness window in days (higher = fewer refresh downloads).",
    )
    parser.add_argument(
        "--refresh-buffer-bdays",
        type=int,
        default=3,
        help="Business-day refresh buffer for stale cache windows in Step2/Step3.",
    )
    parser.add_argument(
        "--market-cache-fresh-bdays",
        type=int,
        default=0,
        help="Step4 market index cache freshness in business days.",
    )
    parser.add_argument(
        "--force-step1",
        action="store_true",
        help="Recompute Step1 for each ATS week even when step1_candidates file already exists.",
    )
    parser.add_argument(
        "--show-step-output",
        action="store_true",
        help="Stream step stdout/stderr live instead of running quietly.",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=12,
        help="Parallel workers for Steps 2/3/5 (default 12).",
    )
    parser.add_argument(
        "--skip-final-5b",
        action="store_true",
        help="Skip the final Step5b enrichment run after the day loop.",
    )
    parser.add_argument(
        "--step5-cache-only",
        action="store_true",
        help="Run Step5 in cache-only mode (no OHLCV download fallback).",
    )
    parser.add_argument(
        "--step5-direction-model",
        default="factor_v1",
        choices=["legacy", "factor_v1", "factor_v2", "factor_v2_p0", "factor_v3", "factor_v3_long_v2mid_short", "hybrid", "hybrid_v2", "long_v1_short_v2"],
        help="Step5 final direction model resolver.",
    )
    parser.add_argument(
        "--step5-factor-bias-avwap-min",
        type=float,
        default=0.03,
        help="Step5 factor_v1: minimum abs bias AVWAP distance for direction.",
    )
    parser.add_argument(
        "--step5-factor-ret20-min",
        type=float,
        default=0.02,
        help="Step5 factor_v1: minimum abs ret_20d for direction.",
    )
    parser.add_argument(
        "--step5-factor-volpersist-min",
        type=float,
        default=0.35,
        help="Step5 factor_v1: minimum vol_persist_60d.",
    )
    parser.add_argument(
        "--step5-factor-range-hard-max-pct",
        type=float,
        default=0.25,
        help="Step5 factor_v1: hard range cap; above this force SKIP.",
    )
    parser.add_argument(
        "--step5-factor-v2-long-drift-min",
        type=float,
        default=0.30,
        help="Step5 factor_v2: LONG minimum vwap_drift_atr.",
    )
    parser.add_argument(
        "--step5-factor-v2-long-drift-max",
        type=float,
        default=1.20,
        help="Step5 factor_v2: LONG maximum vwap_drift_atr.",
    )
    parser.add_argument(
        "--step5-factor-v2-long-bias-min",
        type=float,
        default=0.10,
        help="Step5 factor_v2: LONG minimum bias_long_avwap_dist_pct.",
    )
    parser.add_argument(
        "--step5-factor-v2-long-bias-max",
        type=float,
        default=0.40,
        help="Step5 factor_v2: LONG maximum bias_long_avwap_dist_pct.",
    )
    parser.add_argument(
        "--step5-factor-v2-long-ret20-min",
        type=float,
        default=0.01,
        help="Step5 factor_v2: LONG minimum ret_20d.",
    )
    parser.add_argument(
        "--step5-factor-v2-long-ret20-max",
        type=float,
        default=0.25,
        help="Step5 factor_v2: LONG maximum ret_20d.",
    )
    parser.add_argument(
        "--step5-factor-v2-short-drift-min",
        type=float,
        default=-1.20,
        help="Step5 factor_v2: SHORT minimum vwap_drift_atr.",
    )
    parser.add_argument(
        "--step5-factor-v2-short-drift-max",
        type=float,
        default=-0.30,
        help="Step5 factor_v2: SHORT maximum vwap_drift_atr.",
    )
    parser.add_argument(
        "--step5-factor-v2-short-bias-min",
        type=float,
        default=-0.40,
        help="Step5 factor_v2: SHORT minimum bias_short_avwap_dist_pct.",
    )
    parser.add_argument(
        "--step5-factor-v2-short-bias-max",
        type=float,
        default=-0.10,
        help="Step5 factor_v2: SHORT maximum bias_short_avwap_dist_pct.",
    )
    parser.add_argument(
        "--step5-factor-v2-short-ret20-min",
        type=float,
        default=-0.25,
        help="Step5 factor_v2: SHORT minimum ret_20d.",
    )
    parser.add_argument(
        "--step5-factor-v2-short-ret20-max",
        type=float,
        default=-0.01,
        help="Step5 factor_v2: SHORT maximum ret_20d.",
    )
    parser.add_argument(
        "--step5-factor-v2-range-hard-max-pct",
        type=float,
        default=0.14,
        help="Step5 factor_v2: hard range cap when range_pct is available.",
    )
    parser.add_argument(
        "--step5-factor-v2-atr-hard-max-pct",
        type=float,
        default=0.07,
        help="Step5 factor_v2: hard ATR cap when atr_pct is available.",
    )
    args = parser.parse_args()
    
    start_dt = pd.to_datetime(args.start_date)
    end_dt = pd.to_datetime(args.end_date)
    
    dates = pd.date_range(start_dt, end_dt, freq="B")
    
    print(f"Starting backfill for {len(dates)} days from {start_dt.date()} to {end_dt.date()}...")
    
    success_count = 0
    
    # Common Paths
    ATS_DIR = str(Path(args.ats_dir).expanduser().resolve()) if str(args.ats_dir).strip() else str(ROOT_DIR / "market_data/raw/ats/finra")
    OUT_DIR = str(ROOT_DIR / "HoneyDew/data/outputs")
    OHLCV_DIR = str(ROOT_DIR / "HoneyDew/data/cache/ohlcv")
    CONFIG = str(ROOT_DIR / "HoneyDew/config/config.yaml")
    INDICES_DIR = str(ROOT_DIR / "HoneyDew/data/raw/market_raw")
    TAPE_DIR = Path(ROOT_DIR / "HoneyDew/data/tape")
    tier_mode = str(args.tier_mode).upper()
    source = str(args.source).lower()
    qm_workers = int(args.workers)
    ats_source = str(args.ats_source).strip().lower()

    if ats_source == "db":
        ats_weeks = _list_ats_weeks_db(tier_mode=tier_mode)
    else:
        ats_weeks = _list_ats_weeks(Path(ATS_DIR), tier_mode=tier_mode)
    if not ats_weeks:
        if ats_source == "db":
            print(f"No ATS weeks found in Postgres for tier {tier_mode}.")
        else:
            print(f"No ATS files found for tier {tier_mode} under {ATS_DIR}.")
        sys.exit(1)
    print(
        f"ATS {tier_mode} weeks available: {ats_weeks[0].strftime('%Y-%m-%d')} "
        f"to {ats_weeks[-1].strftime('%Y-%m-%d')} ({len(ats_weeks)} weeks)"
    )

    last_week_used = None
    cached_step1_candidates = None
    step1_runs = 0
    
    for dt in dates:
        d_str = dt.strftime("%Y-%m-%d")
        aligned_week = _resolve_week_for_date(dt, ats_weeks)
        if aligned_week is None:
            print(f"Processing {d_str}... No ATS week <= date; skipped")
            continue
        week_str = aligned_week.strftime("%Y-%m-%d")
        print(f"Processing {d_str} (ATS week {week_str})...", end=" ", flush=True)
        
        # Step 1: ATS Anomaly (run only when week changes)
        if week_str != last_week_used or cached_step1_candidates is None:
            s1_expected = Path(OUT_DIR) / f"step1_candidates_{week_str}_{tier_mode}.csv"
            if s1_expected.exists() and not args.force_step1:
                cached_step1_candidates = str(s1_expected)
                last_week_used = week_str
                print("S1=reuse", end=" ", flush=True)
            else:
                print("S1=run", end=" ", flush=True)
            s1_base = [
                "--out-dir", OUT_DIR,
                "--tier-mode", tier_mode,
                "--latest-week", week_str,
                "--source", ats_source,
            ]
            if ats_source == "file":
                s1_base += ["--ats-dir", ATS_DIR]
            if tier_mode == "T1":
                args_s1 = [
                    *s1_base,
                    "--lookback", "12",
                    "--min-history", "8",
                    "--input-weeks", "26",
                    "--z-threshold", "2.3",
                    "--percentile-threshold", "0.94",
                    "--min-venues", "4",
                    "--min-weekly-shares", "250000",
                    "--std-floor-abs", "1000",
                    "--std-floor-frac", "0.15",
                    "--venue-alpha", "0.35",
                    "--pct-anomaly-min-z", "0.0",
                    "--min-insti-score", "2.5",
                ]
            else:
                args_s1 = [
                    *s1_base,
                    "--exclude-etf",
                    "--exclude-name-keywords", "ETF,ETN,TRUST,FUND,WARRANT,RIGHT,UNIT,DEPOSITARY",
                    "--lookback", "12",
                    "--min-history", "8",
                    "--input-weeks", "26",
                    "--z-threshold", "2.7",
                    "--percentile-threshold", "0.96",
                    "--min-venues", "4",
                    "--min-weekly-shares", "150000",
                    "--std-floor-abs", "2000",
                    "--std-floor-frac", "0.20",
                    "--venue-alpha", "0.35",
                    "--pct-anomaly-min-z", "0.0",
                    "--min-insti-score", "2.0",
                ]
            if not s1_expected.exists() or args.force_step1:
                if not run_step("step1_ats_anomaly.py", args_s1, show_step_output=args.show_step_output):
                    print("Failed at Step 1")
                    continue
                step1_runs += 1
                if not s1_expected.exists():
                    print(f"No Step 1 output: {s1_expected.name}")
                    continue
                cached_step1_candidates = str(s1_expected)
                last_week_used = week_str

        s1_out = str(cached_step1_candidates)
        # Tape: Step 01 candidates + history
        record_tape(f"step01_candidates_{tier_mode}", Path(s1_out), TAPE_DIR, week_str)
        step1_hist = Path(OUT_DIR) / f"step1_weekly_agg_history_{tier_mode}.csv"
        record_tape(f"step01_history_{tier_mode}", step1_hist, TAPE_DIR, week_str)
        if not _has_tickers(s1_out):
            print("No Step 1 candidates (empty week); skipped")
            success_count += 1
            continue
            
        # Step 2: Liquidity
        if tier_mode == "T1":
            min_adv_usd = "3000000"
            min_atr_pct = "0.012"
            max_atr_pct = "0.07"
            min_vol_persist = "0.50"
        else:
            min_adv_usd = "1500000"
            min_atr_pct = "0.015"
            max_atr_pct = "0.085"
            min_vol_persist = "0.55"
        args_s2 = [
            "--in-csv", s1_out,
            "--out-dir", OUT_DIR,
            "--source", source,
            "--asof-date", d_str,
            "--lookback-days", "260",
            "--cache-dir", OHLCV_DIR,
            "--max-cache-age-days", str(args.max_cache_age_days),
            "--refresh-buffer-bdays", str(args.refresh_buffer_bdays),
            "--pause-sec", "0.1",
            "--workers", str(qm_workers),
            "--min-adv-usd", min_adv_usd,
            "--min-atr-pct", min_atr_pct,
            "--max-atr-pct", max_atr_pct,
            "--min-vol-persist", min_vol_persist,
            "--min-capability", "0.25",
        ]
        if not run_step("step2_liquidity_vol.py", args_s2, show_step_output=args.show_step_output):
            print("Failed at Step 2")
            continue
            
        s2_out = _expected_step2_tradable_path(s1_out)
        if not s2_out.exists():
            print(f"No Step 2 output: {s2_out.name}")
            continue
        record_tape(f"step02_{tier_mode}", s2_out, TAPE_DIR, d_str)
        if not _has_tickers(str(s2_out)):
            print("No Step 2 tradable tickers (empty day); skipping Steps 3-5.")
            success_count += 1
            continue

        # Step 3: VWAP
        if tier_mode == "T1":
            min_travel_60d = "0.18"
            min_vol_persist_s3 = "0.40"
        else:
            min_travel_60d = "0.16"
            min_vol_persist_s3 = "0.35"
        args_s3 = [
            "--in-csv", str(s2_out),
            "--out-dir", OUT_DIR,
            "--source", source,
            "--asof-date", d_str,
            "--lookback-days", "260",
            "--cache-dir", OHLCV_DIR,
            "--cache-fresh-days", str(args.cache_fresh_days),
            "--refresh-buffer-bdays", str(args.refresh_buffer_bdays),
            "--rank-mode", "lanes",
            "--min-travel-60d", min_travel_60d,
            "--min-vol-persist", min_vol_persist_s3,
            "--pause-sec", "0.1",
            "--workers", str(qm_workers),
            "--anchor", "latest",
        ]
        if not run_step("step3_vwap_behavior.py", args_s3, show_step_output=args.show_step_output):
            print("Failed at Step 3")
            continue
            
        s3_out = _expected_step3_ranked_path(s2_out)
        if not s3_out.exists():
            print(f"No Step 3 output: {s3_out.name}")
            continue
        record_tape(f"step03_{tier_mode}", s3_out, TAPE_DIR, d_str)
        if not _has_tickers(str(s3_out)):
            print("No Step 3 ranked tickers (empty day); skipping Steps 4-5.")
            success_count += 1
            continue

        # Step 4: Regime (Date specific)
        args_s4 = [
            "--out-dir", OUT_DIR,
            "--cache-dir", INDICES_DIR,
            "--source", source,
            "--asof-date", d_str,
            "--cache-fresh-bdays", "0",
        ]
        if not run_step("step4_market_regime.py", args_s4, show_step_output=args.show_step_output):
            print("Failed at Step 4")
            continue
        # Step 4 output file is not deterministic here; record latest if present
        step4_latest = Path(OUT_DIR).glob("step4_market_regime_*.csv")
        step4_candidates = sorted(step4_latest, key=lambda p: p.stat().st_mtime, reverse=True)
        if step4_candidates:
            record_tape("step04", step4_candidates[0], TAPE_DIR, d_str)

        # Step 5: Trigger
        if tier_mode == "T1":
            vol_mult = "1.20"
            vwap_pin = "0.003"
            latent_comp = "20"
            latent_vp = "0.60"
            latent_bps = "25"
            max_anom_age = "25"
            anom_post = "25"
        else:
            vol_mult = "1.30"
            vwap_pin = "0.0035"
            latent_comp = "24"
            latent_vp = "0.65"
            latent_bps = "30"
            max_anom_age = "20"
            anom_post = "20"
        args_s5 = [
            "--in-csv", str(s3_out),
            "--out-dir", OUT_DIR,
            "--source", source,
            "--asof-date", d_str,
            "--scan-days", "1",
            "--lookback-days", "365",
            "--cons-bars", "10",
            "--buffer-pct", "0.001",
            "--buffer-atr-mult", "0.5",
            "--buffer-cap-pct", "0.02",
            "--breakout-range-max-pct", "0.18",
            "--accept-closes", "2",
            "--vol-ma", "20",
            "--vol-mult", vol_mult,
            "--vwap-pin-pct", vwap_pin,
            "--range-max-pct", "0.12",
            "--edge-pct", "0.02",
            "--vol-build-mult", "1.05",
            "--latent-vwap-min", "0.01",
            "--latent-compression-min", latent_comp,
            "--latent-volpersist-min", latent_vp,
            "--latent-absorption-min", "0",
            "--latent-trigger-bps", latent_bps,
            "--direction-model", str(args.step5_direction_model),
            "--factor-bias-avwap-min", str(args.step5_factor_bias_avwap_min),
            "--factor-ret20-min", str(args.step5_factor_ret20_min),
            "--factor-volpersist-min", str(args.step5_factor_volpersist_min),
            "--factor-range-hard-max-pct", str(args.step5_factor_range_hard_max_pct),
            "--factor-v2-long-drift-min", str(args.step5_factor_v2_long_drift_min),
            "--factor-v2-long-drift-max", str(args.step5_factor_v2_long_drift_max),
            "--factor-v2-long-bias-min", str(args.step5_factor_v2_long_bias_min),
            "--factor-v2-long-bias-max", str(args.step5_factor_v2_long_bias_max),
            "--factor-v2-long-ret20-min", str(args.step5_factor_v2_long_ret20_min),
            "--factor-v2-long-ret20-max", str(args.step5_factor_v2_long_ret20_max),
            "--factor-v2-short-drift-min", str(args.step5_factor_v2_short_drift_min),
            "--factor-v2-short-drift-max", str(args.step5_factor_v2_short_drift_max),
            "--factor-v2-short-bias-min", str(args.step5_factor_v2_short_bias_min),
            "--factor-v2-short-bias-max", str(args.step5_factor_v2_short_bias_max),
            "--factor-v2-short-ret20-min", str(args.step5_factor_v2_short_ret20_min),
            "--factor-v2-short-ret20-max", str(args.step5_factor_v2_short_ret20_max),
            "--factor-v2-range-hard-max-pct", str(args.step5_factor_v2_range_hard_max_pct),
            "--factor-v2-atr-hard-max-pct", str(args.step5_factor_v2_atr_hard_max_pct),
            "--max-anomaly-age-bdays", max_anom_age,
            "--anomaly-anchor-pre-bdays", "5",
            "--anomaly-anchor-post-bdays", anom_post,
            "--cache-dir", OHLCV_DIR,
            "--pause-sec", "0.0",
            "--workers", str(qm_workers),
            "--skip-5b"
        ]
        if args.step5_cache_only:
            args_s5.append("--cache-only")
        if not run_step("step5_entry_trigger.py", args_s5, show_step_output=args.show_step_output):
            print("Failed at Step 5")
            continue
        step5_latest = Path(OUT_DIR).glob("step5_entry_*_T1.csv") if tier_mode == "T1" else Path(OUT_DIR).glob("step5_entry_*_T2.csv")
        step5_candidates = sorted(step5_latest, key=lambda p: p.stat().st_mtime, reverse=True)
        if step5_candidates:
            record_tape(f"step05_{tier_mode}", step5_candidates[0], TAPE_DIR, d_str)
            
        print("OK")
        success_count += 1
        
    print(f"Backfill complete. {success_count}/{len(dates)} days successful. Step1 runs: {step1_runs}")
    
    # Run Step 5b to enrich
    if args.skip_final_5b:
        print("Skipping final Step 5b enrichment (--skip-final-5b).")
    else:
        print("Running Step 5b Enrichment...")
        subprocess.run([sys.executable, str(HONEYDEW_SCRIPTS / "step5b_enrich_universe.py")], check=True)
        print("Done.")

if __name__ == "__main__":
    main()
