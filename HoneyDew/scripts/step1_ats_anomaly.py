"""Step 1: ATS anomaly detection (institutional activity)

Reads weekly FINRA ATS from Postgres (`public.ats_weekly`) by default, with optional filesystem mode.

Expected filenames (you control this by renaming after download):
  ATS_T1_YYYY-MM-DD.parquet
  ATS_T2_YYYY-MM-DD.parquet

Expected columns (FINRA weekly ATS download):
  tierDescription,issueSymbolIdentifier,issueName,marketParticipantName,MPID,
  totalWeeklyShareQuantity,totalWeeklyTradeCount,lastUpdateDate

Outputs (in data/outputs):
- step1_candidates_<LATEST_WEEK>.csv
- step1_weekly_agg_history.csv

Also writes a dated snapshot of the history into data/archive/ats_snapshots:
- step1_weekly_agg_history_<LATEST_WEEK>.parquet

This step produces a list of symbols with exceptional ATS activity.
No direction is inferred here.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from utilities.postgres import postgres_available, query_postgres_df

FILENAME_RE = re.compile(r"^ATS_(T1|T2)_(\d{4}-\d{2}-\d{2})\.(csv|parquet)$", re.IGNORECASE)

REQUIRED_COLS = [
    "tierDescription",
    "issueSymbolIdentifier",
    "issueName",
    "marketParticipantName",
    "MPID",
    "totalWeeklyShareQuantity",
    "totalWeeklyTradeCount",
    "lastUpdateDate",
]


@dataclass
class Params:
    lookback: int
    min_history: int
    z_threshold: float
    pct_threshold: float
    min_venues: int
    min_weekly_shares: float
    latest_week: Optional[str]
    verbose: bool
    std_floor_abs: float
    std_floor_frac: float
    venue_alpha: float
    input_weeks: int
    min_insti_score: float
    pct_anomaly_min_z: float
    quiet_pct_threshold: float
    quiet_pct_strict_threshold: float


def _log(msg: str, verbose: bool) -> None:
    if verbose:
        print(msg)


def _infer_week_and_tier_from_filename(path: Path) -> tuple[str, str]:
    m = FILENAME_RE.match(path.name)
    if not m:
        raise ValueError(
            f"Unexpected filename '{path.name}'. Expected ATS_T1_YYYY-MM-DD.parquet or ATS_T2_YYYY-MM-DD.parquet"
        )
    tier = m.group(1).upper()
    week = m.group(2)
    return week, tier


def load_all_weekly_files(
    ats_dir: Path,
    verbose: bool,
    tier_mode: str = "ALL",
    input_weeks: int = 0,
    latest_week: Optional[str] = None,
) -> pd.DataFrame:
    all_files = sorted([p for p in ats_dir.glob("ATS_*.*") if p.is_file()])
    if not all_files:
        raise FileNotFoundError(f"No ATS_*.parquet files found in {ats_dir}")

    meta: list[tuple[Path, pd.Timestamp, str]] = []
    for p in all_files:
        try:
            week, tier = _infer_week_and_tier_from_filename(p)
            meta.append((p, pd.to_datetime(week), tier))
        except Exception:
            continue

    if not meta:
        raise FileNotFoundError(f"No valid ATS_T1/T2_YYYY-MM-DD files found in {ats_dir}")

    tmode = str(tier_mode).upper()
    if tmode in {"T1", "T2"}:
        meta = [x for x in meta if x[2] == tmode]
        if not meta:
            raise FileNotFoundError(f"No ATS files found for tier_mode={tmode} in {ats_dir}")

    anchor_week: Optional[pd.Timestamp] = None
    if latest_week:
        anchor_week = pd.to_datetime(latest_week, errors="coerce")
        if pd.isna(anchor_week):
            anchor_week = None

    if anchor_week is not None:
        before = len(meta)
        meta = [x for x in meta if x[1] <= anchor_week]
        _log(
            f"Anchored ATS input to latest-week={anchor_week.strftime('%Y-%m-%d')}: kept {len(meta)} files (from {before})",
            verbose,
        )

    if int(input_weeks) > 0:
        # Keep only the most recent N distinct weeks, then include all files from those weeks.
        weeks = sorted({w for _, w, _ in meta})
        keep_weeks = set(weeks[-int(input_weeks):])
        before = len(meta)
        meta = [x for x in meta if x[1] in keep_weeks]
        _log(
            f"Windowed ATS input to last {int(input_weeks)} weeks: kept {len(meta)} files (from {before})",
            verbose,
        )

    files = [p for p, _, _ in sorted(meta, key=lambda x: (x[1], x[2], x[0].name))]

    frames: list[pd.DataFrame] = []
    for p in files:
        week, tier = _infer_week_and_tier_from_filename(p)
        _log(f"Loading {p.name} (week={week}, tier={tier})", verbose)

        # Skip placeholder / empty files (you created empty CSVs with `touch`)
        if p.stat().st_size == 0:
            _log(f"Skipping empty placeholder file: {p.name}", verbose)
            continue

        if p.suffix.lower() in {".parquet", ".pq"}:
            df = pd.read_parquet(p)
        else:
            # FINRA weekly ATS downloads are pipe-delimited in practice.
            # Use a robust read: try pipe first, then fall back to comma.
            try:
                df = pd.read_csv(p, sep="|", low_memory=False)
            except pd.errors.ParserError:
                df = pd.read_csv(p, low_memory=False)

        missing = [c for c in REQUIRED_COLS if c not in df.columns]
        if missing:
            raise ValueError(f"File {p.name} missing required columns: {missing}")

        df = df[REQUIRED_COLS].copy()
        df["week"] = pd.to_datetime(week)
        df["tier_file"] = tier

        df["issueSymbolIdentifier"] = df["issueSymbolIdentifier"].astype(str).str.upper().str.strip()
        df["MPID"] = df["MPID"].astype(str).str.upper().str.strip()
        df["marketParticipantName"] = df["marketParticipantName"].astype(str).str.strip()

        df["totalWeeklyShareQuantity"] = pd.to_numeric(df["totalWeeklyShareQuantity"], errors="coerce").fillna(0.0)
        df["totalWeeklyTradeCount"] = pd.to_numeric(df["totalWeeklyTradeCount"], errors="coerce").fillna(0.0)

        frames.append(df)

    if not frames:
        raise FileNotFoundError(
            f"No non-empty ATS files found in {ats_dir}. Download FINRA files and overwrite the placeholders."
        )

    out = pd.concat(frames, ignore_index=True)
    out = out[out["issueSymbolIdentifier"].str.len() > 0]
    return out


def load_from_postgres(
    *,
    tier_mode: str = "ALL",
    input_weeks: int = 0,
    latest_week: Optional[str] = None,
    verbose: bool = False,
) -> pd.DataFrame:
    if not postgres_available():
        raise RuntimeError("Postgres env is not configured (PGHOST/PGDATABASE/PGUSER/PGPASSWORD).")

    clauses = ["1=1"]
    params: list[object] = []
    tmode = str(tier_mode).upper()
    if tmode in {"T1", "T2"}:
        clauses.append("tier = %s")
        params.append(tmode)

    anchor_week: Optional[pd.Timestamp] = None
    if latest_week:
        anchor_week = pd.to_datetime(latest_week, errors="coerce")
        if pd.isna(anchor_week):
            anchor_week = None
    if anchor_week is not None:
        clauses.append("week <= %s")
        params.append(anchor_week.date())

    base_where = " AND ".join(clauses)
    if int(input_weeks) > 0:
        query = f"""
            WITH recent_weeks AS (
                SELECT DISTINCT week
                FROM public.ats_weekly
                WHERE {base_where}
                ORDER BY week DESC
                LIMIT %s
            )
            SELECT
                week::timestamp AS week,
                tier AS tier_file,
                tierdescription AS "tierDescription",
                issuesymbolidentifier AS "issueSymbolIdentifier",
                issuename AS "issueName",
                marketparticipantname AS "marketParticipantName",
                mpid AS "MPID",
                totalweeklysharequantity AS "totalWeeklyShareQuantity",
                totalweeklytradecount AS "totalWeeklyTradeCount",
                lastupdatedate AS "lastUpdateDate"
            FROM public.ats_weekly
            WHERE {base_where}
              AND week IN (SELECT week FROM recent_weeks)
            ORDER BY week, tier, issuesymbolidentifier, mpid
        """
        query_params = list(params) + [int(input_weeks)] + list(params)
    else:
        query = f"""
            SELECT
                week::timestamp AS week,
                tier AS tier_file,
                tierdescription AS "tierDescription",
                issuesymbolidentifier AS "issueSymbolIdentifier",
                issuename AS "issueName",
                marketparticipantname AS "marketParticipantName",
                mpid AS "MPID",
                totalweeklysharequantity AS "totalWeeklyShareQuantity",
                totalweeklytradecount AS "totalWeeklyTradeCount",
                lastupdatedate AS "lastUpdateDate"
            FROM public.ats_weekly
            WHERE {base_where}
            ORDER BY week, tier, issuesymbolidentifier, mpid
        """
        query_params = params

    out = query_postgres_df(query, params=query_params)

    if out is None or out.empty:
        return pd.DataFrame(columns=REQUIRED_COLS + ["week", "tier_file"])

    out["week"] = pd.to_datetime(out["week"], errors="coerce")
    out["issueSymbolIdentifier"] = out["issueSymbolIdentifier"].astype(str).str.upper().str.strip()
    out["MPID"] = out["MPID"].astype(str).str.upper().str.strip()
    out["totalWeeklyShareQuantity"] = pd.to_numeric(out["totalWeeklyShareQuantity"], errors="coerce").fillna(0.0)
    out["totalWeeklyTradeCount"] = pd.to_numeric(out["totalWeeklyTradeCount"], errors="coerce").fillna(0.0)
    out["lastUpdateDate"] = pd.to_datetime(out["lastUpdateDate"], errors="coerce").dt.date
    out = out[out["issueSymbolIdentifier"].str.len() > 0]
    out = out[out["MPID"].str.len() > 0]

    return out


def weekly_aggregate(df: pd.DataFrame) -> pd.DataFrame:
    tier_history = (
        df.groupby(["week", "tier_file", "issueSymbolIdentifier"], as_index=False)
        .agg(
            ats_weekly_shares=("totalWeeklyShareQuantity", "sum"),
            ats_weekly_trades=("totalWeeklyTradeCount", "sum"),
            venue_count=("MPID", "nunique"),
        )
        .copy()
    )
    tier_history["avg_trade_size"] = np.where(
        tier_history["ats_weekly_trades"] > 0,
        tier_history["ats_weekly_shares"] / tier_history["ats_weekly_trades"],
        np.nan,
    )

    combined = (
        tier_history.groupby(["week", "issueSymbolIdentifier"], as_index=False)
        .agg(
            ats_weekly_shares=("ats_weekly_shares", "sum"),
            ats_weekly_trades=("ats_weekly_trades", "sum"),
            venue_count=("venue_count", "sum"),
        )
        .copy()
    )
    combined["avg_trade_size"] = np.where(
        combined["ats_weekly_trades"] > 0,
        combined["ats_weekly_shares"] / combined["ats_weekly_trades"],
        np.nan,
    )
    return combined


def add_rolling_stats(
    combined: pd.DataFrame,
    lookback: int,
    min_history: int,
    std_floor_abs: float,
    std_floor_frac: float,
) -> pd.DataFrame:
    combined = combined.sort_values(["issueSymbolIdentifier", "week"]).reset_index(drop=True)

    def _per_symbol(g: pd.DataFrame) -> pd.DataFrame:
        g = g.sort_values("week").copy()
        x = g["ats_weekly_shares"].astype(float)
        prior = x.shift(1)

        roll_mean = prior.rolling(window=lookback, min_periods=min_history).mean()
        roll_std_raw = prior.rolling(window=lookback, min_periods=min_history).std(ddof=0)

        # Std floors to avoid z-score blowups on sparse / near-zero weekly series.
        # Floor 1: absolute shares floor
        # Floor 2: proportional floor to the rolling mean
        prop_floor = roll_mean.abs() * float(std_floor_frac)
        roll_std = np.maximum.reduce([
            roll_std_raw.fillna(0.0).to_numpy(dtype=float),
            np.nan_to_num(prop_floor.to_numpy(dtype=float), nan=0.0),
            np.full(len(g), float(std_floor_abs), dtype=float),
        ])
        roll_std = pd.Series(roll_std, index=g.index)

        g["hist_mean"] = roll_mean
        g["hist_std_raw"] = roll_std_raw
        g["hist_std"] = roll_std

        g["z_score"] = (x - roll_mean) / roll_std
        g.loc[roll_std <= 0, "z_score"] = np.nan

        pct = np.full(len(g), np.nan, dtype=float)
        prior_arr = prior.to_numpy(dtype=float)
        cur_arr = x.to_numpy(dtype=float)
        for i in range(len(g)):
            start = max(0, i - lookback)
            window = prior_arr[start:i]
            window = window[~np.isnan(window)]
            if window.size >= min_history:
                pct[i] = float(np.mean(window <= cur_arr[i]))
        g["percentile"] = pct

        return g

    # Use group_keys=True so the symbol becomes a MultiIndex level.
    # This makes it easy to restore `issueSymbolIdentifier` as a column after apply,
    # even when pandas drops grouping columns (include_groups=False).
    gb = combined.groupby("issueSymbolIdentifier", group_keys=True)

    try:
        out = gb.apply(_per_symbol, include_groups=False)
    except TypeError:
        # Older pandas: include_groups not available
        out = gb.apply(_per_symbol)

    # Ensure the symbol column exists (needed by later steps).
    if "issueSymbolIdentifier" not in out.columns:
        if isinstance(out.index, pd.MultiIndex):
            out = out.reset_index(level=0)
            out = out.rename(columns={"issueSymbolIdentifier": "issueSymbolIdentifier"})
        else:
            # Fallback: recover from the original combined frame
            out = out.copy()
            out["issueSymbolIdentifier"] = combined["issueSymbolIdentifier"].values

    return out


def pick_latest_week(stats: pd.DataFrame, override: Optional[str]) -> pd.Timestamp:
    if override:
        return pd.to_datetime(override)
    return stats["week"].max()


def score_and_filter(latest_week: pd.Timestamp, stats: pd.DataFrame, p: Params) -> pd.DataFrame:
    cur = stats[stats["week"] == latest_week].copy()
    cur = cur[cur["hist_mean"].notna()]  # must have history

    cur = cur[cur["venue_count"] >= p.min_venues]
    cur = cur[cur["ats_weekly_shares"] >= p.min_weekly_shares]

    # Keep anomaly flags for diagnostics only (no hard gate here).
    cur["is_z_anomaly"] = cur["z_score"].ge(p.z_threshold)
    cur["is_pct_anomaly"] = cur["percentile"].ge(p.pct_threshold)

    z = cur["z_score"].replace([np.inf, -np.inf], np.nan).fillna(0.0)
    pct = cur["percentile"].fillna(0.0)
    cur["ats_quiet_ok"] = pct.lt(float(p.quiet_pct_threshold))
    cur["ats_quiet_strict"] = pct.lt(float(p.quiet_pct_strict_threshold))
    cur["ats_low_z"] = z.le(0.0)

    # Venue-weighted institutional score.
    # Keeps `signal_strength` for backward compatibility.
    base = (z.clip(lower=0) * 0.7) + (pct * 0.3)
    venue_mult = 1.0 + (float(p.venue_alpha) * np.log1p(cur["venue_count"].fillna(0.0).astype(float)))
    cur["insti_score"] = base * venue_mult
    cur["signal_strength"] = cur["insti_score"]
    # Optional post-score quality floor
    if float(p.min_insti_score) > 0.0:
        cur = cur[cur["insti_score"] >= float(p.min_insti_score)]

    cur = cur.sort_values(["insti_score", "ats_weekly_shares"], ascending=False)
    cur["week"] = cur["week"].dt.strftime("%Y-%m-%d")

    return cur[
        [
            "week",
            "issueSymbolIdentifier",
            "ats_weekly_shares",
            "ats_weekly_trades",
            "avg_trade_size",
            "venue_count",
            "hist_mean",
            "hist_std_raw",
            "hist_std",
            "z_score",
            "percentile",
            "is_z_anomaly",
            "is_pct_anomaly",
            "ats_quiet_ok",
            "ats_quiet_strict",
            "ats_low_z",
            "insti_score",
            "signal_strength",
        ]
    ]


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Step 1: ATS anomaly detection")
    ap.add_argument(
        "--ats-dir",
        type=str,
        default="",
        help="Directory containing ATS_T1/T2_YYYY-MM-DD files (used when --source=file).",
    )
    ap.add_argument("--out-dir", type=str, required=True)
    ap.add_argument(
        "--source",
        type=str,
        default="db",
        choices=["db", "file"],
        help="ATS source mode: db=Postgres ats_weekly (default), file=filesystem parquet files.",
    )
    ap.add_argument(
        "--no-bootstrap-db-from-files",
        action="store_true",
        help="Deprecated (no-op).",
    )

    ap.add_argument("--lookback", type=int, default=12)
    ap.add_argument("--min-history", type=int, default=6)
    ap.add_argument("--z-threshold", type=float, default=2.0, help="Diagnostic flag only: z_score >= threshold marks is_z_anomaly.")
    ap.add_argument(
        "--percentile-threshold",
        type=float,
        default=0.90,
        help="Diagnostic flag only: percentile >= threshold marks is_pct_anomaly.",
    )

    ap.add_argument("--min-venues", type=int, default=3)
    ap.add_argument("--min-weekly-shares", type=float, default=50_000)

    ap.add_argument(
        "--std-floor-abs",
        type=float,
        default=1_000.0,
        help="Absolute floor for rolling std of ATS weekly shares (prevents z-score blowups on sparse series).",
    )
    ap.add_argument(
        "--std-floor-frac",
        type=float,
        default=0.15,
        help="Fraction of rolling mean used as an additional std floor (std >= mean * frac).",
    )
    ap.add_argument(
        "--venue-alpha",
        type=float,
        default=0.35,
        help="Venue multiplier strength for insti_score: (1 + alpha * log1p(venue_count)).",
    )

    ap.add_argument("--latest-week", type=str, default=None)
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--exclude-etf", action="store_true", help="Exclude ETFs/ETNs/funds based on issueName keywords")
    ap.add_argument(
        "--exclude-name-keywords",
        type=str,
        default="ETF,ETN,TRUST,FUND",
        help="Comma-separated keywords to exclude if found in issueName (case-insensitive)",
    )
    ap.add_argument(
        "--tier-mode",
        type=str,
        default="ALL",
        choices=["ALL", "T1", "T2"],
        help="Run on Tier 1 only, Tier 2 only, or ALL (default).",
    )
    ap.add_argument(
        "--input-weeks",
        type=int,
        default=0,
        help="If > 0, load only the latest N ATS weeks from disk before computing stats.",
    )
    ap.add_argument(
        "--min-insti-score",
        type=float,
        default=0.0,
        help="Optional floor on computed insti_score (post-scoring filter).",
    )
    ap.add_argument(
        "--pct-anomaly-min-z",
        type=float,
        default=-999.0,
        help="Deprecated: Step1 no longer hard-gates anomaly rows. Kept for CLI compatibility.",
    )
    ap.add_argument(
        "--quiet-pct-threshold",
        type=float,
        default=0.583,
        help="Quiet ATS primary threshold. Output flag: ats_quiet_ok = percentile < threshold.",
    )
    ap.add_argument(
        "--quiet-pct-strict-threshold",
        type=float,
        default=0.417,
        help="Quiet ATS strict threshold. Output flag: ats_quiet_strict = percentile < threshold.",
    )
    return ap.parse_args()


def main() -> int:
    args = parse_args()
    p = Params(
        lookback=args.lookback,
        min_history=args.min_history,
        z_threshold=args.z_threshold,
        pct_threshold=args.percentile_threshold,
        min_venues=args.min_venues,
        min_weekly_shares=args.min_weekly_shares,
        latest_week=args.latest_week,
        verbose=args.verbose,
        std_floor_abs=args.std_floor_abs,
        std_floor_frac=args.std_floor_frac,
        venue_alpha=args.venue_alpha,
        input_weeks=int(args.input_weeks),
        min_insti_score=float(getattr(args, "min_insti_score", 0.0)),
        pct_anomaly_min_z=float(getattr(args, "pct_anomaly_min_z", -999.0)),
        quiet_pct_threshold=float(getattr(args, "quiet_pct_threshold", 0.583)),
        quiet_pct_strict_threshold=float(getattr(args, "quiet_pct_strict_threshold", 0.417)),
    )

    ats_dir = Path(args.ats_dir).expanduser().resolve() if str(args.ats_dir).strip() else None
    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    source = str(args.source or "db").strip().lower()
    if source == "db":
        raw = load_from_postgres(
            tier_mode=args.tier_mode,
            input_weeks=p.input_weeks,
            latest_week=args.latest_week,
            verbose=p.verbose,
        )
    else:
        if ats_dir is None:
            raise ValueError("--ats-dir is required for file mode")
        raw = load_all_weekly_files(
            ats_dir=ats_dir,
            verbose=p.verbose,
            tier_mode=args.tier_mode,
            input_weeks=p.input_weeks,
            latest_week=args.latest_week,
        )

    if raw is None or raw.empty:
        raise FileNotFoundError(f"No ATS rows available for source={source}.")
    # Optional: run Tier 1 only or Tier 2 only
    tier_mode = args.tier_mode.upper()
    if tier_mode in ["T1", "T2"]:
        before = len(raw)
        raw = raw[raw["tier_file"].astype(str).str.upper().eq(tier_mode)].copy()
        after = len(raw)
        print(f"Tier mode {tier_mode}: kept {after} rows (dropped {before - after})")
        if after == 0:
            raise ValueError(f"No rows left after filtering for tier_mode={tier_mode}. Check your ATS files.")

    # Optional: exclude ETFs / funds early to avoid noise downstream
    if args.exclude_etf:
        kws = [k.strip().upper() for k in args.exclude_name_keywords.split(",") if k.strip()]
        if kws:
            pattern = "|".join(re.escape(k) for k in kws)
            mask = raw["issueName"].astype(str).str.upper().str.contains(pattern, regex=True, na=False)
            before = len(raw)
            raw = raw[~mask].copy()
            after = len(raw)
            print(f"Excluded by issueName keywords: {before - after} rows removed (kept {after})")
    combined = weekly_aggregate(raw)
    stats = add_rolling_stats(
        combined,
        lookback=p.lookback,
        min_history=p.min_history,
        std_floor_abs=p.std_floor_abs,
        std_floor_frac=p.std_floor_frac,
    )

    latest_week = pick_latest_week(stats, p.latest_week)
    latest_str = latest_week.strftime("%Y-%m-%d")

    candidates = score_and_filter(latest_week, stats, p)

    tier_mode = args.tier_mode.upper()

    if tier_mode == "ALL":
        candidates_path = out_dir / f"step1_candidates_{latest_str}.csv"
        history_path = out_dir / "step1_weekly_agg_history.csv"
    else:
        candidates_path = out_dir / f"step1_candidates_{latest_str}_{tier_mode}.csv"
        history_path = out_dir / f"step1_weekly_agg_history_{tier_mode}.csv"

    # Write outputs (archive snapshots are handled by run_all.sh now)
    candidates.to_csv(candidates_path, index=False)

    stats_out = stats.copy()
    stats_out["week"] = stats_out["week"].dt.strftime("%Y-%m-%d")
    stats_out.to_csv(history_path, index=False)

    print(f"Wrote candidates: {candidates_path}")
    print(f"Wrote history:    {history_path}")
    print(f"Candidates count: {len(candidates)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
