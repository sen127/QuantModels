

#!/usr/bin/env python3
"""Step 6: Risk + invalidation logic (backtesting-oriented).

Reads Step 5 signals (optionally multi-day scan output), replays forward bars from local
OHLCV cache, and produces per-signal trade outcomes + position sizing.

Design goals (v1):
- Cache-only: never downloads.
- Deterministic, explainable invalidation + exits.
- Works with multi-row-per-ticker signals (scan-days output).

Invalidation / exit rules (checked in this order):
1) Range break failure (fade back into prior range after breakout)
2) VWAP acceptance against position (2 consecutive closes on wrong side of anchored_vwap)
3) Hard stop by percent (optional fallback)
4) Time stop (max-hold-days)

Profit-taking (optional):
- If take-profit-R is set, exit when MFE reaches that R multiple.

Outputs:
- step06_trades_<input_basename>_<asof>_<tag>.csv

Notes:
- This is a backtesting helper, not live order logic.
- Prices use daily bars. Entry is next trading day open by default.

"""

from __future__ import annotations

import argparse
import math
import os
import shutil
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

import pandas as pd


# ---------------------------
# Helpers
# ---------------------------

def _read_ohlcv_cache(cache_dir: str, ticker: str) -> pd.DataFrame:
    """Load cached daily OHLCV for ticker.

    Supported cache naming:
    - yahoo_<TICKER>_*_1d.parquet / .csv (preferred)
    - ohlcv_<TICKER>.parquet / .csv (legacy)

    We pick the best available match.
    """
    t_up = ticker.upper()
    candidates = []

    if os.path.isdir(cache_dir):
        for fn in os.listdir(cache_dir):
            fn_l = fn.lower()
            # preferred: yahoo_<TICKER>_*_1d.(parquet|csv)
            if fn.startswith(f"yahoo_{t_up}_") and (fn_l.endswith("_1d.csv") or fn_l.endswith("_1d.parquet")):
                candidates.append(os.path.join(cache_dir, fn))

    # legacy: ohlcv_<TICKER>.(parquet|csv)
    legacy_parquet = os.path.join(cache_dir, f"ohlcv_{t_up}.parquet")
    legacy_csv = os.path.join(cache_dir, f"ohlcv_{t_up}.csv")

    path = None
    if candidates:
        # Prefer 1y if present
        one_y_name_csv = f"yahoo_{ticker.lower()}_1y_1d.csv"
        one_y_name_parquet = f"yahoo_{ticker.lower()}_1y_1d.parquet"
        one_y = [p for p in candidates if os.path.basename(p).lower() in {one_y_name_csv, one_y_name_parquet}]
        path = one_y[0] if one_y else sorted(candidates)[0]
    elif os.path.isfile(legacy_parquet):
        path = legacy_parquet
    elif os.path.isfile(legacy_csv):
        path = legacy_csv

    if path is None:
        raise FileNotFoundError(f"No OHLCV cache found for {ticker} under {cache_dir}")

    if str(path).lower().endswith(".parquet"):
        df = pd.read_parquet(path)
    else:
        df = pd.read_csv(path)
    if "date" not in df.columns:
        raise ValueError(f"Cache file missing 'date' column: {path}")

    df["date"] = pd.to_datetime(df["date"]).dt.normalize()
    df = df.sort_values("date").reset_index(drop=True)

    # Normalize expected columns
    for col in ["open", "high", "low", "close", "volume"]:
        if col not in df.columns:
            raise ValueError(f"Cache file missing '{col}' column: {path}")

    return df


def _next_trading_day(df: pd.DataFrame, d: pd.Timestamp) -> Optional[pd.Timestamp]:
    idx = df.index[df["date"] == d]
    if len(idx) == 0:
        # if signal date not present (holiday), pick first date after
        after = df[df["date"] > d]
        return None if after.empty else after.iloc[0]["date"]
    i = int(idx[0])
    if i + 1 >= len(df):
        return None
    return df.iloc[i + 1]["date"]


def _safe_float(x, default: float = float("nan")) -> float:
    try:
        if pd.isna(x):
            return default
        return float(x)
    except Exception:
        return default


# ---------------------------
# Core trade evaluation
# ---------------------------

@dataclass
class TradeOutcome:
    ticker: str
    yahoo_symbol: str
    signal_date: pd.Timestamp
    entry_date: Optional[pd.Timestamp]
    exit_date: Optional[pd.Timestamp]
    entry_direction: str
    entry_regime: str
    entry_price: float
    exit_price: float
    exit_reason: str
    risk_per_share: float
    shares: int
    dollar_risk: float
    r_multiple: float
    mfe_r: float
    mae_r: float
    bars_held: int


def _evaluate_trade(
    *,
    ohlcv: pd.DataFrame,
    row: pd.Series,
    max_hold_days: int,
    vwap_accept_bars: int,
    range_fail_days: int,
    range_fail_buffer_atr: float,
    risk_floor_atr_mult: float,
    hard_stop_pct: float,
    take_profit_r: float,
    account_size: float,
    risk_pct: float,
    atr_stop_mult: float,
    vwap_buffer_atr: float,
    dead_bars: int,
    dead_vol_mult: float,
    trail_start_r: float,
    trail_lock_r: float,
) -> TradeOutcome:
    ticker = str(row.get("ticker", "")).strip()
    yahoo_symbol = str(row.get("yahoo_symbol", ticker)).strip()

    signal_date = pd.to_datetime(row.get("signal_date", row.get("last_date"))).normalize()
    direction = str(row.get("entry_direction", "SKIP")).strip().upper()
    regime = str(row.get("entry_regime", "")).strip().upper()

    # If the signal itself is not an entry, still return an outcome row with no trade
    if int(_safe_float(row.get("entry_signal", 0), 0)) != 1 or direction not in {"LONG", "SHORT"}:
        return TradeOutcome(
            ticker=ticker,
            yahoo_symbol=yahoo_symbol,
            signal_date=signal_date,
            entry_date=None,
            exit_date=None,
            entry_direction=direction,
            entry_regime=regime,
            entry_price=float("nan"),
            exit_price=float("nan"),
            exit_reason="no_trade",
            risk_per_share=float("nan"),
            shares=0,
            dollar_risk=0.0,
            r_multiple=float("nan"),
            mfe_r=float("nan"),
            mae_r=float("nan"),
            bars_held=0,
        )

    # Entry is next trading day open by default (to avoid lookahead)
    entry_date = _next_trading_day(ohlcv, signal_date)
    if entry_date is None:
        return TradeOutcome(
            ticker=ticker,
            yahoo_symbol=yahoo_symbol,
            signal_date=signal_date,
            entry_date=None,
            exit_date=None,
            entry_direction=direction,
            entry_regime=regime,
            entry_price=float("nan"),
            exit_price=float("nan"),
            exit_reason="no_next_bar",
            risk_per_share=float("nan"),
            shares=0,
            dollar_risk=0.0,
            r_multiple=float("nan"),
            mfe_r=float("nan"),
            mae_r=float("nan"),
            bars_held=0,
        )

    entry_bar = ohlcv[ohlcv["date"] == entry_date]
    if entry_bar.empty:
        raise RuntimeError("Unexpected: entry_bar empty after resolving entry_date")
    entry_open = float(entry_bar.iloc[0]["open"])
    entry_price = entry_open

    # Core fields from step5
    range_high = _safe_float(row.get("range_high"))
    range_low = _safe_float(row.get("range_low"))
    anchored_vwap = _safe_float(row.get("anchored_vwap"))
    atr_pct = _safe_float(row.get("atr_pct"))  # from step3, may exist in ranked input

    # Approx ATR in dollars (fallback: percent * entry)
    atr_d = abs(atr_pct) * entry_price if not math.isnan(atr_pct) else 0.02 * entry_price
    if atr_d <= 0:
        atr_d = 0.02 * entry_price

    # Define invalidation anchor (from Step5) and an ATR stop.
    # We will trade with the tighter stop (closer to entry), to reduce time-stops and tail losses.
    buf = range_fail_buffer_atr * atr_d

    if direction == "LONG":
        # Choose the tighter stop (closer to entry). For LONG, tighter stop is higher.
        if not math.isnan(range_low):
            anchor_stop = range_low - buf
        elif not math.isnan(anchored_vwap):
            anchor_stop = anchored_vwap - buf
        else:
            anchor_stop = entry_price * (1.0 - hard_stop_pct) if hard_stop_pct > 0 else entry_price - (atr_stop_mult * atr_d)

        atr_stop = entry_price - (atr_stop_mult * atr_d)
        stop_price = max(anchor_stop, atr_stop)
        risk_per_share = max(1e-6, entry_price - stop_price)
    else:  # SHORT
        if not math.isnan(range_high):
            anchor_stop = range_high + buf
        elif not math.isnan(anchored_vwap):
            anchor_stop = anchored_vwap + buf
        else:
            anchor_stop = entry_price * (1.0 + hard_stop_pct) if hard_stop_pct > 0 else entry_price + (atr_stop_mult * atr_d)

        atr_stop = entry_price + (atr_stop_mult * atr_d)
        # Choose the tighter stop (closer to entry). For SHORT, tighter stop is lower.
        stop_price = min(anchor_stop, atr_stop)
        risk_per_share = max(1e-6, stop_price - entry_price)

    # Risk floor to avoid near-zero risk_per_share exploding R-multiples.
    # IMPORTANT: if we floor risk_per_share, we must also move stop_price accordingly so
    # sizing math and exit triggers are consistent.
    risk_floor = max(1e-6, atr_d * float(risk_floor_atr_mult))
    risk_per_share = max(risk_per_share, risk_floor)

    if direction == "LONG":
        stop_price = entry_price - risk_per_share
    else:
        stop_price = entry_price + risk_per_share

    # Position sizing
    dollar_risk_target = account_size * risk_pct
    shares = int(max(0, math.floor(dollar_risk_target / risk_per_share)))
    dollar_risk = shares * risk_per_share

    # Trailing / dead-trade helpers
    best_mfe_r = -1e9
    best_mae_r = 1e9
    trailing_active = False

    # Forward window
    end_date = entry_date + pd.Timedelta(days=max_hold_days + 10)  # calendar buffer
    fwd = ohlcv[(ohlcv["date"] >= entry_date) & (ohlcv["date"] <= end_date)].copy()
    if fwd.empty:
        return TradeOutcome(
            ticker=ticker,
            yahoo_symbol=yahoo_symbol,
            signal_date=signal_date,
            entry_date=entry_date,
            exit_date=None,
            entry_direction=direction,
            entry_regime=regime,
            entry_price=entry_price,
            exit_price=float("nan"),
            exit_reason="no_forward_bars",
            risk_per_share=risk_per_share,
            shares=shares,
            dollar_risk=dollar_risk,
            r_multiple=float("nan"),
            mfe_r=float("nan"),
            mae_r=float("nan"),
            bars_held=0,
        )

    # Compute R evolution
    def r_of(price: float) -> float:
        if direction == "LONG":
            return (price - entry_price) / risk_per_share
        return (entry_price - price) / risk_per_share

    mfe_r = -1e9
    mae_r = 1e9

    # VWAP acceptance counter
    vwap_bad_streak = 0

    exit_date: Optional[pd.Timestamp] = None
    exit_price: float = float("nan")
    exit_reason: str = ""

    bars_seen = 0

    # Pre-calc for range-fail logic
    broke_up = int(_safe_float(row.get("broke_up", 0), 0)) == 1
    broke_dn = int(_safe_float(row.get("broke_dn", 0), 0)) == 1

    for _, bar in fwd.iterrows():
        d = bar["date"]
        o = float(bar["open"])
        h = float(bar["high"])
        l = float(bar["low"])
        c = float(bar["close"])

        # Skip the entry bar for some checks? No, include it for stop/TP realism.
        bars_seen += 1

        # Update excursion stats
        if direction == "LONG":
            mfe_r = max(mfe_r, r_of(h))
            mae_r = min(mae_r, r_of(l))
        else:
            mfe_r = max(mfe_r, r_of(l))
            mae_r = min(mae_r, r_of(h))

        best_mfe_r = max(best_mfe_r, mfe_r)
        best_mae_r = min(best_mae_r, mae_r)

        # 0) Stop loss (intra-bar). Use stop_price so sizing and exits are consistent.
        if exit_date is None:
            if direction == "LONG":
                if l <= stop_price:
                    exit_date = d
                    exit_price = stop_price
                    exit_reason = "stop_loss"
                    break
            else:
                if h >= stop_price:
                    exit_date = d
                    exit_price = stop_price
                    exit_reason = "stop_loss"
                    break

        # 0b) Trailing stop (activates after a real move)
        if exit_date is None and trail_start_r > 0 and best_mfe_r >= trail_start_r:
            trailing_active = True

        if exit_date is None and trailing_active and trail_lock_r >= 0:
            if direction == "LONG":
                trail_stop = entry_price + max(0.0, (best_mfe_r - trail_lock_r)) * risk_per_share
                if l <= trail_stop:
                    exit_date = d
                    exit_price = trail_stop
                    exit_reason = f"trailing_stop_lock_{trail_lock_r:.2f}R"
                    break
            else:
                trail_stop = entry_price - max(0.0, (best_mfe_r - trail_lock_r)) * risk_per_share
                if h >= trail_stop:
                    exit_date = d
                    exit_price = trail_stop
                    exit_reason = f"trailing_stop_lock_{trail_lock_r:.2f}R"
                    break

        # 0) Take profit
        if take_profit_r > 0 and mfe_r >= take_profit_r and exit_date is None:
            # Exit at close of the first bar that achieves TP (conservative)
            exit_date = d
            exit_price = c
            exit_reason = f"take_profit_{take_profit_r:.2f}R"
            break

        # 1) Range break failure
        # If breakout was flagged, invalidate when price closes back inside range within N days.
        if exit_date is None and regime == "BREAKOUT" and range_fail_days > 0 and (broke_up or broke_dn) and not (math.isnan(range_high) or math.isnan(range_low)):
            bars_from_entry = bars_seen
            if bars_from_entry <= range_fail_days:
                if direction == "LONG" and broke_up:
                    # failure = close back below range_high
                    if c < range_high:
                        exit_date = d
                        exit_price = c
                        exit_reason = "range_break_fail"
                        break
                if direction == "SHORT" and broke_dn:
                    # failure = close back above range_low
                    if c > range_low:
                        exit_date = d
                        exit_price = c
                        exit_reason = "range_break_fail"
                        break

        # 2) VWAP acceptance against position: consecutive closes on wrong side (with ATR buffer)
        if exit_date is None and not math.isnan(anchored_vwap) and vwap_accept_bars > 0:
            vwap_buf = float(vwap_buffer_atr) * atr_d
            if direction == "LONG":
                if c < (anchored_vwap - vwap_buf):
                    vwap_bad_streak += 1
                else:
                    vwap_bad_streak = 0
            else:
                if c > (anchored_vwap + vwap_buf):
                    vwap_bad_streak += 1
                else:
                    vwap_bad_streak = 0

            if vwap_bad_streak >= vwap_accept_bars:
                exit_date = d
                exit_price = c
                exit_reason = f"vwap_accept_{vwap_accept_bars}"
                break

        # 3) Dead-trade exit: no progress + weak volume
        if exit_date is None and dead_bars > 0 and bars_seen >= dead_bars:
            # "No progress" means we have not achieved at least +0.25R MFE.
            if best_mfe_r < 0.25:
                vol_ma_row = _safe_float(row.get("vol_ma"))
                vol_ok = True
                if not math.isnan(vol_ma_row) and vol_ma_row > 0:
                    vol_ok = float(bar.get("volume", 0.0)) < (dead_vol_mult * vol_ma_row)
                if vol_ok:
                    exit_date = d
                    exit_price = c
                    exit_reason = f"dead_bars_{dead_bars}"
                    break

        # 4) Time stop
        if exit_date is None and bars_seen >= max_hold_days:
            exit_date = d
            exit_price = c
            exit_reason = f"time_stop_{max_hold_days}"
            break

    if exit_date is None:
        # If we never exited (shouldn't), exit on last available close
        last = fwd.iloc[-1]
        exit_date = last["date"]
        exit_price = float(last["close"])
        exit_reason = "end_of_data"

    r_mult = r_of(exit_price)

    return TradeOutcome(
        ticker=ticker,
        yahoo_symbol=yahoo_symbol,
        signal_date=signal_date,
        entry_date=entry_date,
        exit_date=exit_date,
        entry_direction=direction,
        entry_regime=regime,
        entry_price=entry_price,
        exit_price=exit_price,
        exit_reason=exit_reason,
        risk_per_share=risk_per_share,
        shares=shares,
        dollar_risk=dollar_risk,
        r_multiple=r_mult,
        mfe_r=best_mfe_r,
        mae_r=best_mae_r,
        bars_held=bars_seen,
    )


# ---------------------------
# CLI
# ---------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Step 6 risk + invalidation backtest")
    p.add_argument("--in-csv", required=True, help="Step5 signals CSV (can be multi-day scan output)")
    p.add_argument("--out-dir", required=True, help="Output directory")
    p.add_argument("--cache-dir", required=True, help="OHLCV cache directory (supports yahoo_*_1d.parquet/.csv and legacy ohlcv_<TICKER>.parquet/.csv)")
    p.add_argument("--tag", default="T1", help="Run tag appended to output")

    p.add_argument("--account-size", type=float, default=100000.0, help="Account size in dollars")
    p.add_argument("--risk-pct", type=float, default=0.005, help="Risk per trade as fraction (0.005=0.5%)")

    p.add_argument("--max-hold-days", type=int, default=20, help="Time stop in trading days (approx)")
    p.add_argument("--atr-stop-mult", type=float, default=1.5, help="Primary stop-loss distance in ATR dollars")
    p.add_argument("--vwap-buffer-atr", type=float, default=0.10, help="VWAP acceptance buffer in ATR dollars")
    p.add_argument("--dead-bars", type=int, default=5, help="Exit if trade makes no progress after N bars")
    p.add_argument("--dead-vol-mult", type=float, default=0.7, help="Dead-trade volume filter: volume < vol_ma * mult")
    p.add_argument("--trail-start-r", type=float, default=2.0, help="Activate trailing stop once MFE reaches this R")
    p.add_argument("--trail-lock-r", type=float, default=1.0, help="Once trailing is active, allow up to this many R of giveback from peak (stop at MFE - giveback)")
    p.add_argument("--vwap-accept-bars", type=int, default=2, help="Consecutive closes against AVWAP to invalidate")
    p.add_argument("--range-fail-days", type=int, default=3, help="Days after entry to treat range break failure as invalidation")
    p.add_argument("--range-fail-buffer-atr", type=float, default=0.25, help="Buffer beyond range boundary in ATR dollars")
    p.add_argument(
        "--risk-floor-atr-mult",
        type=float,
        default=0.5,
        help="Minimum risk_per_share as (ATR dollars * mult) to prevent near-zero R blowups",
    )

    p.add_argument("--hard-stop-pct", type=float, default=0.0, help="Fallback hard stop percent (0 disables)")
    p.add_argument("--take-profit-r", type=float, default=0.0, help="Optional take profit in R (0 disables)")

    # Execution filters (do not change signal generation, only what we backtest/execute), including optional lane filtering
    p.add_argument("--allow-long", type=int, default=1, help="1=allow LONG entries, 0=disallow")
    p.add_argument("--allow-short", type=int, default=1, help="1=allow SHORT entries, 0=disallow")
    p.add_argument("--allow-latent", type=int, default=1, help="1=allow LATENT regime, 0=disallow")
    p.add_argument("--allow-breakout", type=int, default=1, help="1=allow BREAKOUT regime, 0=disallow")

    p.add_argument(
        "--allowed-lanes",
        default="",
        help=(
            "Comma-separated list of Step5 lane values to include (e.g. B_LATENT,MID,B_MID,A_EXPANDED). "
            "Empty means include all lanes. This filters only which signals are executed/backtested."
        ),
    )

    p.add_argument("--verbose", action="store_true")
    return p


def main() -> int:
    args = build_arg_parser().parse_args()

    in_csv = args.in_csv
    out_dir = args.out_dir
    os.makedirs(out_dir, exist_ok=True)

    df = pd.read_csv(in_csv)

    # Normalize date columns
    if "signal_date" not in df.columns:
        if "last_date" in df.columns:
            df["signal_date"] = df["last_date"]
        else:
            raise ValueError("Input must contain signal_date or last_date")

    df["signal_date"] = pd.to_datetime(df["signal_date"]).dt.normalize()

    # If user passed step5_entry_* (1 row per ticker), allow it
    if "entry_signal" not in df.columns:
        raise ValueError("Input must contain entry_signal column")

    # Optional lane filter (execution/backtest only)
    allowed_lanes = set()
    if isinstance(args.allowed_lanes, str) and args.allowed_lanes.strip():
        allowed_lanes = {s.strip().upper() for s in args.allowed_lanes.split(",") if s.strip()}

    # Helper: determine if a row is allowed by execution flags
    def _row_allowed(r: pd.Series) -> bool:
        # Only applies to real entry rows
        if int(_safe_float(r.get("entry_signal", 0), 0)) != 1:
            return True

        direction = str(r.get("entry_direction", "")).strip().upper()
        regime = str(r.get("entry_regime", "")).strip().upper()
        lane = str(r.get("lane", "")).strip().upper()
        if allowed_lanes and lane not in allowed_lanes:
            return False

        if direction == "LONG" and int(args.allow_long) != 1:
            return False
        if direction == "SHORT" and int(args.allow_short) != 1:
            return False

        if regime == "LATENT" and int(args.allow_latent) != 1:
            return False
        if regime == "BREAKOUT" and int(args.allow_breakout) != 1:
            return False

        return True

    # Evaluate
    outcomes = []
    cache: Dict[str, pd.DataFrame] = {}

    for _, row in df.iterrows():
        ticker = str(row.get("ticker", "")).strip()
        if ticker == "":
            continue

        if not _row_allowed(row):
            # Force a no-trade outcome for disallowed signals
            row = row.copy()
            row["entry_signal"] = 0
            row["entry_direction"] = str(row.get("entry_direction", "")).strip().upper() or "SKIP"

        if ticker not in cache:
            cache[ticker] = _read_ohlcv_cache(args.cache_dir, ticker)

        out = _evaluate_trade(
            ohlcv=cache[ticker],
            row=row,
            max_hold_days=args.max_hold_days,
            vwap_accept_bars=args.vwap_accept_bars,
            range_fail_days=args.range_fail_days,
            range_fail_buffer_atr=args.range_fail_buffer_atr,
            risk_floor_atr_mult=args.risk_floor_atr_mult,
            hard_stop_pct=args.hard_stop_pct,
            take_profit_r=args.take_profit_r,
            account_size=args.account_size,
            risk_pct=args.risk_pct,
            atr_stop_mult=args.atr_stop_mult,
            vwap_buffer_atr=args.vwap_buffer_atr,
            dead_bars=args.dead_bars,
            dead_vol_mult=args.dead_vol_mult,
            trail_start_r=args.trail_start_r,
            trail_lock_r=args.trail_lock_r,
        )
        outcomes.append(out)

    out_df = pd.DataFrame([o.__dict__ for o in outcomes])

    # Summary stats on actual trades only
    traded = out_df[out_df["exit_reason"].ne("no_trade") & out_df["entry_date"].notna()].copy()

    if args.verbose:
        print(f"Rows in input: {len(df)}")
        print(f"Trades evaluated: {len(traded)}")
        if len(traded) > 0:
            print("\nExit reason counts:")
            print(traded["exit_reason"].value_counts().to_string())
            print("\nR multiple summary:")
            print(traded["r_multiple"].describe(percentiles=[0.1, 0.25, 0.5, 0.75, 0.9]).to_string())
            print("\nWin rate (R>0):", float((traded["r_multiple"] > 0).mean()))

    base = os.path.splitext(os.path.basename(in_csv))[0]
    # Try to pull an as-of date from filename, else use max signal_date
    asof = None
    try:
        asof = str(pd.to_datetime(df["signal_date"].max()).date())
    except Exception:
        asof = "NA"

    out_path = os.path.join(out_dir, f"step06_trades_{base}_{asof}_{args.tag}.csv")
    out_df.to_csv(out_path, index=False)
    # Backward compatibility for existing consumers that still read step6_*.
    legacy_out_path = os.path.join(out_dir, f"step6_trades_{base}_{asof}_{args.tag}.csv")
    if legacy_out_path != out_path:
        try:
            shutil.copyfile(out_path, legacy_out_path)
        except Exception:
            pass

    print(f"Trades written: {out_path}")
    if len(traded) > 0:
        print(f"Trades evaluated: {len(traded)}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
