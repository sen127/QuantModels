#!/usr/bin/env python3
"""scripts/01_build_universe.py

Two-stage universe build.

FAST mode (before bars exist):
  - Uses master_symbols.csv only.
  - Outputs a candidate list for Script 02 to download bars.

FULL mode (after bars exist):
  - Uses shared DB daily OHLCV accessor for price history.
  - Enforces min_price, min_history_days, and min_dollar_volume (median over last 20 trading days).
  - Ranks by median_dollar_volume_20d desc and takes top_n.
  - All parameters can be overridden by CLI arguments, which take precedence over config.yaml.

Run:
  python3 scripts/01_build_universe.py --fast
  python3 scripts/01_build_universe.py --full
"""

from __future__ import annotations

import argparse
import datetime as dt

import re

import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import duckdb
import pandas as pd
import yaml

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from utilities.config import SERVING_DB_PATH
from utilities.data_access.ohlcv_daily import get_ohlcv_daily


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Build WoodPecker universe (fast or full).")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--fast", action="store_true", help="Build candidate list from master_symbols only (no bars required).")
    g.add_argument("--full", action="store_true", help="Build final ranked universe (requires bars).")

    # Optional CLI overrides (take precedence over config.yaml when provided)
    p.add_argument("--min-price", type=float, default=None, help="Override universe.min_price")
    p.add_argument("--min-history-days", type=int, default=None, help="Override universe.min_history_days")
    p.add_argument(
        "--min-median-dollar-volume-20d",
        type=float,
        default=None,
        help="Override universe.min_median_dollar_volume_20d (tradability filter)",
    )
    p.add_argument("--top-n", type=int, default=None, help="Override universe.top_n")

    return p.parse_args()


def _read_config(config_path: Path) -> Dict:
    with config_path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _read_ticker_list(path: Path) -> List[str]:
    if not path.exists():
        return []
    tickers: List[str] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            tickers.append(stripped.upper())
    return tickers


def _read_master_symbols(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path)
    if "ticker" not in df.columns or "exchange" not in df.columns:
        raise ValueError("master_symbols.csv must contain ticker and exchange columns")
    df["ticker"] = df["ticker"].astype(str).str.upper().str.strip()
    df["exchange"] = df["exchange"].astype(str).str.upper().str.strip()
    # Normalize common share-class punctuation variants
    # e.g., BRK.B or BRK/B -> BRK-B
    df["ticker"] = (
        df["ticker"]
        .str.replace(".", "-", regex=False)
        .str.replace("/", "-", regex=False)
    )
    if "asset_type" not in df.columns:
        df["asset_type"] = "COMMON_STOCK"
    else:
        df["asset_type"] = df["asset_type"].fillna("COMMON_STOCK").astype(str).str.upper().str.strip()
    if "is_active" not in df.columns:
        df["is_active"] = True
    else:
        df["is_active"] = df["is_active"].fillna(True)
    return df


def _read_master_from_db() -> pd.DataFrame:
    con = duckdb.connect(SERVING_DB_PATH, read_only=True)
    try:
        df = con.execute(
            """
            WITH ranked AS (
                SELECT
                    UPPER(ticker) AS ticker,
                    UPPER(COALESCE(exchange, '')) AS exchange,
                    UPPER(COALESCE(asset_class, 'EQUITY')) AS asset_type,
                    COALESCE(is_active, TRUE) AS is_active,
                    ROW_NUMBER() OVER (
                        PARTITION BY UPPER(ticker)
                        ORDER BY valid_to DESC NULLS LAST, valid_from DESC NULLS LAST, instrument_id DESC
                    ) AS rn
                FROM dim_instrument
                WHERE ticker IS NOT NULL
            )
            SELECT ticker, exchange, asset_type, is_active
            FROM ranked
            WHERE rn = 1
              AND ticker <> ''
            """
        ).fetchdf()
    finally:
        con.close()

    if df is None or df.empty:
        return pd.DataFrame(columns=["ticker", "exchange", "asset_type", "is_active"])
    out = df.copy()
    out["ticker"] = out["ticker"].astype(str).str.upper().str.strip()
    out["exchange"] = out["exchange"].astype(str).str.upper().str.strip()
    out["asset_type"] = out["asset_type"].astype(str).str.upper().str.strip()
    out["is_active"] = out["is_active"].fillna(True)
    return out



# ---------------------------------------------------------------------------
# Config-driven ticker filtering helpers
# ---------------------------------------------------------------------------

def _normalize_ticker(ticker: str) -> str:
    t = (ticker or "").strip().upper()
    # Align with master_symbols normalization (.,/ -> -)
    t = t.replace(".", "-").replace("/", "-")
    return t


def _ticker_passes_filters(ticker: str, ticker_filters: Dict) -> bool:
    """Return True if ticker should be kept.

    This is *not* an alpha filter. It is a symbol hygiene filter to remove
    units/warrants/rights/preferreds/OTC-ish placeholders that vendors often
    include in master lists.

    Config keys (all optional) under universe.ticker_filters:
      - allow_plain_regex: e.g. "^[A-Z]{1,5}$" (default)
      - allow_hyphen: list of tickers allowed to contain '-' (default: BRK-B, BF-B)
      - allow_list: explicit tickers to always keep
      - forbid_suffixes: list of single-char suffixes to reject for common patterns (default: U,W,R)
      - forbid_dot_suffixes: list of multi-part suffixes to reject when present (default: .W,.WS,.U,.UN,.RT,.P,.PR)
      - forbid_contains: list of substrings that if present reject (default: ['+'])
      - max_len: maximum ticker length (default: 6)
      - min_len: minimum ticker length (default: 1)
      - keep_funds_ending_x: bool (default: True)
      - keep_class_shares_with_hyphen: bool (default: True)
    """
    t = _normalize_ticker(ticker)
    if not t:
        return False

    allow_list = {str(x).upper() for x in (ticker_filters.get("allow_list") or [])}
    if t in allow_list:
        return True

    min_len = int(ticker_filters.get("min_len", 1))
    max_len = int(ticker_filters.get("max_len", 6))
    if len(t) < min_len or len(t) > max_len:
        return False

    # Remove pure numeric identifiers (CUSIP-like placeholders)
    if t.isdigit():
        return False

    # Handle mutual funds / some vendor symbols that end in X
    keep_funds_x = bool(ticker_filters.get("keep_funds_ending_x", True))
    if (not keep_funds_x) and t.endswith("X") and re.fullmatch(r"^[A-Z]{4,6}X$", t):
        return False

    # Reject known dotted suffix instruments BEFORE dot normalization would have removed them
    # (We already normalize '.', but some sources may still provide them to this function.)
    forbid_dot_suffixes = ticker_filters.get(
        "forbid_dot_suffixes",
        [".W", ".WS", ".U", ".UN", ".RT", ".P", ".PR"],
    )
    for suf in forbid_dot_suffixes:
        if t.endswith(_normalize_ticker(suf)) or t.endswith(suf.replace(".", "-")):
            return False

    # Reject + tickers (often rights/warrants variants)
    forbid_contains = ticker_filters.get("forbid_contains", ["+"])
    for s in forbid_contains or []:
        if s and s in t:
            return False

    # Reject common single-letter suffix patterns for units/warrants/rights.
    forbid_suffixes = {str(x).upper() for x in (ticker_filters.get("forbid_suffixes") or ["U", "W", "R"])}
    m = re.fullmatch(r"^([A-Z]{1,5})([A-Z])$", t)
    if m:
        suf = m.group(2)
        if suf in forbid_suffixes:
            return False

    # Hyphen handling: by default allow only known class-share tickers.
    keep_class_hyphen = bool(ticker_filters.get("keep_class_shares_with_hyphen", True))
    allow_hyphen = {str(x).upper() for x in (ticker_filters.get("allow_hyphen") or ["BRK-B", "BF-B"])}
    if "-" in t:
        if (not keep_class_hyphen) or (t not in allow_hyphen):
            return False

    # Primary whitelist regex for plain tickers
    allow_plain_regex = str(ticker_filters.get("allow_plain_regex", r"^[A-Z]{1,5}$"))
    if re.fullmatch(allow_plain_regex, t):
        return True

    # If it didn't match plain regex, keep only if explicitly allowed
    return t in allow_hyphen


def _apply_symbol_hygiene(df: pd.DataFrame, ticker_filters: Dict) -> pd.DataFrame:
    if df.empty:
        return df
    out = df.copy()
    out["ticker"] = out["ticker"].astype(str).map(_normalize_ticker)
    mask = out["ticker"].map(lambda x: _ticker_passes_filters(x, ticker_filters))
    return out.loc[mask].copy()


def _is_junk_ticker(ticker: str) -> bool:
    return not _ticker_passes_filters(ticker, {})



def _load_bars_metrics_from_df(
    bars: pd.DataFrame,
) -> Tuple[Optional[float], Optional[float], Optional[float], Optional[pd.Timestamp], Optional[int], Optional[str]]:
    """Compute last_close, median dollar-volume (20d), avg volume (20d), last_date, n_rows from bars."""
    if bars is None or bars.empty:
        return None, None, None, None, None, "missing_rows"
    required_cols = {"date", "close", "volume"}
    if not required_cols.issubset(bars.columns):
        return None, None, None, None, None, "missing_required_columns"

    d = bars.copy()
    d["date"] = pd.to_datetime(d["date"], errors="coerce")
    d["close"] = pd.to_numeric(d["close"], errors="coerce")
    d["volume"] = pd.to_numeric(d["volume"], errors="coerce")
    d = d.dropna(subset=["date", "close", "volume"])
    d = d[d["close"] > 0]
    d = d[d["volume"] >= 0]
    d = d.sort_values("date").drop_duplicates(subset=["date"], keep="last")

    n_rows = int(len(d))
    if n_rows < 20:
        return None, None, None, None, n_rows, "insufficient_rows"

    last_20 = d.tail(20)
    dollar_volume = last_20["close"] * last_20["volume"]
    median_dv = float(dollar_volume.median())
    avg_vol = float(last_20["volume"].mean())
    last_close = float(last_20["close"].iloc[-1])
    last_date = pd.Timestamp(last_20["date"].iloc[-1])
    return last_close, median_dv, avg_vol, last_date, n_rows, None


def _fetch_ohlcv_daily_db(tickers: List[str], min_history_days: int) -> pd.DataFrame:
    req = [str(t).upper().strip() for t in tickers if str(t).strip()]
    if not req:
        return pd.DataFrame(columns=["ticker", "date", "close", "volume"])
    end_date = dt.date.today()
    lookback_days = max(int(min_history_days) + 60, 180)
    start_date = end_date - dt.timedelta(days=lookback_days * 2)
    raw = get_ohlcv_daily(
        req,
        start_date=start_date,
        end_date=end_date,
        source_order_override=["db"],
    )
    if raw is None or raw.empty:
        return pd.DataFrame(columns=["ticker", "date", "close", "volume"])
    out = raw.copy()
    out["ticker"] = out["ticker"].astype(str).str.upper().str.strip()
    out["date"] = pd.to_datetime(out["date"], errors="coerce")
    out["close"] = pd.to_numeric(out["close"], errors="coerce")
    out["volume"] = pd.to_numeric(out["volume"], errors="coerce")
    out = out.dropna(subset=["ticker", "date", "close", "volume"])
    return out[["ticker", "date", "close", "volume"]]



def _build_full_universe(
    master: pd.DataFrame,
    min_price: float,
    min_dollar_volume: float,
    min_history_days: int,
    allowed_exchanges: Optional[List[str]] = None,
    exclude_asset_types: Optional[List[str]] = None,
    ticker_filters: Optional[Dict] = None,
) -> Tuple[pd.DataFrame, List[Dict[str, str]]]:
    log_rows: List[Dict[str, str]] = []

    allowed_exchanges_set = {ex.upper() for ex in (allowed_exchanges or [])}
    exclude_asset_types_set = {a.upper() for a in (exclude_asset_types or [])}

    base_candidates = master[
        (master["exchange"].isin(allowed_exchanges_set))
        & (~master["asset_type"].isin(exclude_asset_types_set))
        & (master["is_active"].astype(bool))
    ].copy()
    base_candidates = _apply_symbol_hygiene(base_candidates, ticker_filters or {})

    results: List[Dict[str, object]] = []
    bars_all = _fetch_ohlcv_daily_db(base_candidates["ticker"].astype(str).tolist(), min_history_days)

    for _, row in base_candidates.iterrows():
        ticker = str(row["ticker"]).upper().strip()
        bars = bars_all[bars_all["ticker"].eq(ticker)]
        if bars.empty:
            log_rows.append({"ticker": ticker, "status": "skipped", "reason": "missing_ohlcv_db"})
            continue
        last_close, median_dv, avg_vol, last_date, n_rows, error = _load_bars_metrics_from_df(bars)
        if error:
            log_rows.append({"ticker": ticker, "status": "skipped", "reason": error})
            continue

        if n_rows is None or int(n_rows) < int(min_history_days):
            log_rows.append({"ticker": ticker, "status": "skipped", "reason": "insufficient_history"})
            continue

        if last_close is None or median_dv is None:
            log_rows.append({"ticker": ticker, "status": "skipped", "reason": "missing_metrics"})
            continue

        if last_close < min_price:
            log_rows.append({"ticker": ticker, "status": "skipped", "reason": "price_below_min"})
            continue

        if median_dv < min_dollar_volume:
            log_rows.append({"ticker": ticker, "status": "skipped", "reason": "dollar_volume_below_min"})
            continue

        results.append(
            {
                "ticker": ticker,
                "exchange": row["exchange"],
                "asset_type": row["asset_type"],
                "last_close": float(last_close),
                "median_dollar_volume_20d": float(median_dv),
                "avg_volume_20d": float(avg_vol) if avg_vol is not None else 0.0,
                "last_bar_date": last_date,
                "is_manual_included": False,
                "is_manual_excluded": False,
                "notes": "",
            }
        )
        log_rows.append({"ticker": ticker, "status": "included", "reason": "base_pass"})

    # Ensure stable schema even if empty
    cols = [
        "ticker",
        "exchange",
        "asset_type",
        "last_close",
        "median_dollar_volume_20d",
        "avg_volume_20d",
        "last_bar_date",
        "is_manual_included",
        "is_manual_excluded",
        "notes",
    ]
    universe = pd.DataFrame(results)
    for c in cols:
        if c not in universe.columns:
            universe[c] = pd.Series(dtype=object)
    universe = universe[cols]

    return universe, log_rows

def _build_fast_candidates(
    master: pd.DataFrame,
    allowed_exchanges: Optional[List[str]] = None,
    exclude_asset_types: Optional[List[str]] = None,
    ticker_filters: Optional[Dict] = None,
) -> pd.DataFrame:
    allowed_exchanges_set = {ex.upper() for ex in (allowed_exchanges or [])}
    exclude_asset_types_set = {a.upper() for a in (exclude_asset_types or [])}

    base = master[
        (master["exchange"].isin(allowed_exchanges_set))
        & (~master["asset_type"].isin(exclude_asset_types_set))
        & (master["is_active"].astype(bool))
    ].copy()

    # Symbol hygiene (units/warrants/rights/etc.) driven by config
    base = _apply_symbol_hygiene(base, ticker_filters or {})

    base = base[["ticker", "exchange", "asset_type"]].copy()
    base["is_manual_included"] = False
    base["is_manual_excluded"] = False
    base["notes"] = ""
    base = base.sort_values("ticker").reset_index(drop=True)
    return base


def _apply_manual_excludes(
    universe: pd.DataFrame,
    manual_excludes: List[str],
    log_rows: List[Dict[str, str]],
) -> Tuple[pd.DataFrame, int]:
    if not manual_excludes:
        return universe, 0

    excludes_set = set(manual_excludes)
    removed = 0
    if not universe.empty:
        mask = universe["ticker"].isin(excludes_set)
        removed = int(mask.sum())
        if removed > 0:
            universe.loc[mask, "is_manual_excluded"] = True
            universe.loc[mask, "notes"] = universe.loc[mask, "notes"].astype(str).str.cat(
                ["manual_exclude" for _ in range(removed)], sep=";", na_rep=""
            )
            for ticker in universe.loc[mask, "ticker"].tolist():
                log_rows.append({"ticker": ticker, "status": "removed", "reason": "manual_exclude"})
            universe = universe.loc[~mask].copy()
    return universe, removed



def _apply_manual_includes(
    universe: pd.DataFrame,
    master: pd.DataFrame,
    manual_includes: List[str],
    *,
    mode: str,
    min_history_days: int = 0,
) -> Tuple[pd.DataFrame, List[Dict[str, str]], int]:
    """Apply manual includes.

    In FAST mode: adds tickers from master that pass basic exchange sanity.
    In FULL mode: requires bars parquet and enforces a light safety floor (price>=2, medianDV>=10M) for manual includes.
    Also enforces min_history_days in FULL mode.
    """
    status_rows: List[Dict[str, str]] = []
    if not manual_includes:
        return universe, status_rows, 0

    master_map = master.set_index("ticker", drop=False)
    existing = set(universe["ticker"].tolist()) if not universe.empty and "ticker" in universe.columns else set()

    added = 0
    for ticker in manual_includes:
        if ticker not in master_map.index:
            status_rows.append({"ticker": ticker, "status": "rejected", "reason": "not_in_master"})
            continue

        row = master_map.loc[ticker]
        exchange = str(row["exchange"]).upper()
        if exchange in {"OTC", "PINK"}:
            status_rows.append({"ticker": ticker, "status": "rejected", "reason": "otc_or_pink"})
            continue

        # Prevent forcing in obvious non-common-stock instruments
        if _is_junk_ticker(ticker) and ticker not in {"BRK-B", "BF-B"}:
            status_rows.append({"ticker": ticker, "status": "rejected", "reason": "junk_symbol"})
            continue

        if ticker in existing:
            status_rows.append({"ticker": ticker, "status": "already_in_universe", "reason": "already_present"})
            continue

        if mode == "fast":
            universe = pd.concat(
                [
                    universe,
                    pd.DataFrame(
                        [
                            {
                                "ticker": ticker,
                                "exchange": exchange,
                                "asset_type": str(row.get("asset_type", "COMMON_STOCK")).upper(),
                                "is_manual_included": True,
                                "is_manual_excluded": False,
                                "notes": "manual_include",
                            }
                        ]
                    ),
                ],
                ignore_index=True,
            )
            added += 1
            status_rows.append({"ticker": ticker, "status": "included", "reason": "manual_include_fast"})
            continue

        # FULL mode
        bars = _fetch_ohlcv_daily_db([ticker], min_history_days)
        bars = bars[bars["ticker"].eq(ticker)]
        last_close, median_dv, avg_vol, last_date, n_rows, error = _load_bars_metrics_from_df(bars)
        if error:
            status_rows.append({"ticker": ticker, "status": "needs_data", "reason": error})
            continue

        if min_history_days and (n_rows is None or int(n_rows) < int(min_history_days)):
            status_rows.append({"ticker": ticker, "status": "needs_data", "reason": "insufficient_history"})
            continue

        if last_close is None or median_dv is None:
            status_rows.append({"ticker": ticker, "status": "needs_data", "reason": "missing_metrics"})
            continue

        # light safety floor for forced includes
        if float(last_close) < 2.0:
            status_rows.append({"ticker": ticker, "status": "rejected", "reason": "price_below_2"})
            continue
        if float(median_dv) < 10_000_000:
            status_rows.append({"ticker": ticker, "status": "rejected", "reason": "median_dv_below_10m"})
            continue

        universe = pd.concat(
            [
                universe,
                pd.DataFrame(
                    [
                        {
                            "ticker": ticker,
                            "exchange": exchange,
                            "asset_type": str(row.get("asset_type", "COMMON_STOCK")).upper(),
                            "last_close": float(last_close),
                            "median_dollar_volume_20d": float(median_dv),
                            "avg_volume_20d": float(avg_vol) if avg_vol is not None else 0.0,
                            "last_bar_date": last_date,
                            "is_manual_included": True,
                            "is_manual_excluded": False,
                            "notes": "manual_include",
                        }
                    ]
                ),
            ],
            ignore_index=True,
        )
        added += 1
        status_rows.append({"ticker": ticker, "status": "included", "reason": "manual_include_full"})

    if not universe.empty and "ticker" in universe.columns:
        universe = universe.sort_values("ticker").reset_index(drop=True)

    return universe, status_rows, added



def main() -> int:
    root = Path(__file__).resolve().parents[1]
    args = _parse_args()
    config_path = root / "config" / "config.yaml"
    manual_include_path = root / "config" / "manual_include.txt"
    manual_exclude_path = root / "config" / "manual_exclude.txt"

    if not config_path.exists():
        print(f"Missing config file: {config_path}")
        return 1
    config = _read_config(config_path)
    universe_cfg = config.get("universe", {}) if isinstance(config, dict) else {}
    ticker_filters = universe_cfg.get("ticker_filters", {})
    api_keys_cfg = config.get("api_keys", {}) if isinstance(config, dict) else {}
    _ = str(api_keys_cfg.get("tiingo", ""))  # do not require here

    # Defaults (safe-ish for tradability). CLI overrides take precedence over config.
    min_price = float(args.min_price) if args.min_price is not None else float(universe_cfg.get("min_price", 2.5))

    # Keep backward compatibility: accept either min_dollar_volume or min_median_dollar_volume_20d in config.
    cfg_median_dv = universe_cfg.get("min_median_dollar_volume_20d", universe_cfg.get("min_dollar_volume", 20_000_000))
    min_dollar_volume = float(args.min_median_dollar_volume_20d) if args.min_median_dollar_volume_20d is not None else float(cfg_median_dv)

    min_history_days = int(args.min_history_days) if args.min_history_days is not None else int(universe_cfg.get("min_history_days", 0))

    allowed_exchanges = universe_cfg.get("allowed_exchanges", ["NASDAQ", "NYSE", "AMEX"])
    exclude_asset_types = universe_cfg.get("exclude_asset_types", ["ETF", "ADR"])

    # top_n used only in FULL mode ranking
    top_n = int(args.top_n) if args.top_n is not None else int(universe_cfg.get("top_n", 700))

    master = _read_master_from_db()
    if master.empty:
        print("No instrument rows found in dim_instrument; cannot build universe.")
        return 1
    manual_includes = _read_ticker_list(manual_include_path)
    manual_excludes = _read_ticker_list(manual_exclude_path)

    processed_dir = root / "data" / "processed" / "universe"
    outputs_dir = root / "data" / "outputs"
    processed_dir.mkdir(parents=True, exist_ok=True)
    outputs_dir.mkdir(parents=True, exist_ok=True)

    if args.fast:
        # FAST MODE
        base_candidates = _build_fast_candidates(
            master=master,
            allowed_exchanges=allowed_exchanges,
            exclude_asset_types=exclude_asset_types,
            ticker_filters=ticker_filters,
        )
        base_candidates_count = int(base_candidates.shape[0])
        base_passed_count = base_candidates_count
        universe, manual_include_status, manual_added_count = _apply_manual_includes(
            universe=base_candidates,
            master=master,
            manual_includes=manual_includes,
            mode="fast",
            min_history_days=min_history_days,
        )
        universe, manual_removed_count = _apply_manual_excludes(
            universe=universe,
            manual_excludes=manual_excludes,
            log_rows=[],
        )
        # Output
        universe_candidates_parquet = processed_dir / "universe_candidates.parquet"
        universe_candidates_csv = outputs_dir / "universe_candidates.csv"
        build_log_path = outputs_dir / "universe_build_log.csv"
        manual_include_status_path = outputs_dir / "manual_include_status.csv"
        universe.to_parquet(universe_candidates_parquet, index=False)
        universe.to_csv(universe_candidates_csv, index=False)
        # build_log in FAST is empty
        pd.DataFrame([]).to_csv(build_log_path, index=False)
        manual_include_df = pd.DataFrame(manual_include_status)
        if not manual_include_df.empty:
            manual_include_df = manual_include_df.sort_values(["status", "ticker"]).reset_index(drop=True)
        manual_include_df.to_csv(manual_include_status_path, index=False)
        final_size = int(universe.shape[0])
        print("Universe FAST build summary")
        print(f"  Base candidates count: {base_candidates_count}")
        print(f"  Manual include added count: {manual_added_count}")
        print(f"  Manual exclude removed count: {manual_removed_count}")
        print(f"  Final universe size: {final_size}")
        return 0

    elif args.full:
        # FULL MODE
        universe, build_log = _build_full_universe(
            master=master,
            min_price=min_price,
            min_dollar_volume=min_dollar_volume,
            min_history_days=min_history_days,
            allowed_exchanges=allowed_exchanges,
            exclude_asset_types=exclude_asset_types,
            ticker_filters=ticker_filters,
        )
        base_candidates_count = int(
            master[
                (master["exchange"].isin({ex.upper() for ex in allowed_exchanges}))
                & (~master["asset_type"].isin({a.upper() for a in exclude_asset_types}))
                & (master["is_active"].astype(bool))
            ].shape[0]
        )
        base_passed_count = int(universe.shape[0])
        universe, manual_include_status, manual_added_count = _apply_manual_includes(
            universe=universe,
            master=master,
            manual_includes=manual_includes,
            mode="full",
            min_history_days=min_history_days,
        )
        universe, manual_removed_count = _apply_manual_excludes(
            universe=universe,
            manual_excludes=manual_excludes,
            log_rows=build_log,
        )
        # Rank by median_dollar_volume_20d desc, take top_n, sort by ticker
        if not universe.empty:
            universe = universe.sort_values("median_dollar_volume_20d", ascending=False).head(top_n)
            universe = universe.sort_values("ticker").reset_index(drop=True)
        else:
            universe = universe.reset_index(drop=True)
        universe_parquet_path = processed_dir / "universe.parquet"
        universe_csv_path = outputs_dir / "universe.csv"
        build_log_path = outputs_dir / "universe_build_log.csv"
        manual_include_status_path = outputs_dir / "manual_include_status.csv"
        universe.to_parquet(universe_parquet_path, index=False)
        universe.to_csv(universe_csv_path, index=False)
        build_log_df = pd.DataFrame(build_log)
        build_log_df = build_log_df.sort_values(["status", "ticker"]).reset_index(drop=True)
        build_log_df.to_csv(build_log_path, index=False)
        manual_include_df = pd.DataFrame(manual_include_status)
        if not manual_include_df.empty:
            manual_include_df = manual_include_df.sort_values(["status", "ticker"]).reset_index(drop=True)
        manual_include_df.to_csv(manual_include_status_path, index=False)
        final_size = int(universe.shape[0])
        print("Universe FULL build summary")
        print(f"  Base candidates count: {base_candidates_count}")
        print(f"  Base passed count: {base_passed_count}")
        print(f"  Manual include added count: {manual_added_count}")
        print(f"  Manual exclude removed count: {manual_removed_count}")
        print(f"  Final universe size: {final_size}")
        return 0

    else:
        print("Must specify --fast or --full")
        return 1


if __name__ == "__main__":
    sys.exit(main())
