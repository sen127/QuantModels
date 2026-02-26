"""Step 1: ATS anomaly detection (institutional activity)

Reads weekly FINRA ATS downloads (Tier 1 + Tier 2) from data/ats_raw.

Expected filenames (you control this by renaming after download):
  ATS_T1_YYYY-MM-DD.csv
  ATS_T2_YYYY-MM-DD.csv

Expected columns (FINRA weekly ATS download):
  tierDescription,issueSymbolIdentifier,issueName,marketParticipantName,MPID,
  totalWeeklyShareQuantity,totalWeeklyTradeCount,lastUpdateDate

Outputs (in data/outputs):
- step1_candidates_<LATEST_WEEK>.csv
- step1_weekly_agg_history.csv

Also writes a dated snapshot of the history into data/archive:
- step1_weekly_agg_history_<LATEST_WEEK>.csv

This step produces a list of symbols with exceptional ATS activity.
No direction is inferred here.
"""

from __future__ import annotations

import argparse
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

FILENAME_RE = re.compile(r"^ATS_(T1|T2)_(\d{4}-\d{2}-\d{2})\.csv$", re.IGNORECASE)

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


def _log(msg: str, verbose: bool) -> None:
    if verbose:
        print(msg)


def _infer_week_and_tier_from_filename(path: Path) -> tuple[str, str]:
    m = FILENAME_RE.match(path.name)
    if not m:
        raise ValueError(
            f"Unexpected filename '{path.name}'. Expected ATS_T1_YYYY-MM-DD.csv or ATS_T2_YYYY-MM-DD.csv"
        )
    tier = m.group(1).upper()
    week = m.group(2)
    return week, tier


def load_all_weekly_files(ats_dir: Path, verbose: bool) -> pd.DataFrame:
    files = sorted([p for p in ats_dir.glob("ATS_*.csv") if p.is_file()])
    if not files:
        raise FileNotFoundError(f"No ATS_*.csv files found in {ats_dir}")

    frames: list[pd.DataFrame] = []
    for p in files:
        week, tier = _infer_week_and_tier_from_filename(p)
        _log(f"Loading {p.name} (week={week}, tier={tier})", verbose)

        # Skip placeholder / empty files (you created empty CSVs with `touch`)
        if p.stat().st_size == 0:
            _log(f"Skipping empty placeholder file: {p.name}", verbose)
            continue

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
            f"No non-empty ATS CSVs found in {ats_dir}. Download FINRA files and overwrite the placeholders."
        )

    out = pd.concat(frames, ignore_index=True)
    out = out[out["issueSymbolIdentifier"].str.len() > 0]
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


def add_rolling_stats(combined: pd.DataFrame, lookback: int, min_history: int) -> pd.DataFrame:
    combined = combined.sort_values(["issueSymbolIdentifier", "week"]).reset_index(drop=True)

    def _per_symbol(g: pd.DataFrame) -> pd.DataFrame:
        g = g.sort_values("week").copy()
        x = g["ats_weekly_shares"].astype(float)
        prior = x.shift(1)

        roll_mean = prior.rolling(window=lookback, min_periods=min_history).mean()
        roll_std = prior.rolling(window=lookback, min_periods=min_history).std(ddof=0)

        g["hist_mean"] = roll_mean
        g["hist_std"] = roll_std

        g["z_score"] = (x - roll_mean) / roll_std
        g.loc[roll_std == 0, "z_score"] = np.nan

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

    cur["is_z_anomaly"] = cur["z_score"].ge(p.z_threshold)
    cur["is_pct_anomaly"] = cur["percentile"].ge(p.pct_threshold)
    cur = cur[cur["is_z_anomaly"] | cur["is_pct_anomaly"]]

    z = cur["z_score"].replace([np.inf, -np.inf], np.nan).fillna(0.0)
    pct = cur["percentile"].fillna(0.0)
    cur["signal_strength"] = (z.clip(lower=0) * 0.7) + (pct * 0.3)

    cur = cur.sort_values(["signal_strength", "ats_weekly_shares"], ascending=False)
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
            "hist_std",
            "z_score",
            "percentile",
            "is_z_anomaly",
            "is_pct_anomaly",
            "signal_strength",
        ]
    ]


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Step 1: ATS anomaly detection")
    ap.add_argument("--ats-dir", type=str, required=True)
    ap.add_argument("--out-dir", type=str, required=True)

    ap.add_argument("--lookback", type=int, default=12)
    ap.add_argument("--min-history", type=int, default=6)
    ap.add_argument("--z-threshold", type=float, default=2.0)
    ap.add_argument("--percentile-threshold", type=float, default=0.90)

    ap.add_argument("--min-venues", type=int, default=3)
    ap.add_argument("--min-weekly-shares", type=float, default=50_000)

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
    )

    ats_dir = Path(args.ats_dir).expanduser().resolve()
    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    raw = load_all_weekly_files(ats_dir, p.verbose)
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
            mask = raw["issueName"].astype(str).str.upper().apply(
                lambda s: any(k in s for k in kws)
            )
            before = len(raw)
            raw = raw[~mask].copy()
            after = len(raw)
            print(f"Excluded by issueName keywords: {before - after} rows removed (kept {after})")
    combined = weekly_aggregate(raw)
    stats = add_rolling_stats(combined, lookback=p.lookback, min_history=p.min_history)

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

    # Also write a dated snapshot for reproducibility.
    archive_dir = out_dir.parent / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    if tier_mode == "ALL":
        history_snapshot_path = archive_dir / f"step1_weekly_agg_history_{latest_str}.csv"
    else:
        history_snapshot_path = archive_dir / f"step1_weekly_agg_history_{latest_str}_{tier_mode}.csv"

    candidates.to_csv(candidates_path, index=False)

    stats_out = stats.copy()
    stats_out["week"] = stats_out["week"].dt.strftime("%Y-%m-%d")
    stats_out.to_csv(history_path, index=False)
    stats_out.to_csv(history_snapshot_path, index=False)

    print(f"Wrote candidates: {candidates_path}")
    print(f"Wrote history:    {history_path}")
    print(f"Wrote snapshot:   {history_snapshot_path}")
    print(f"Candidates count: {len(candidates)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())