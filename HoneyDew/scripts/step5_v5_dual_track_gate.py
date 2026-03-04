#!/usr/bin/env python3
from __future__ import annotations

import argparse
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple

import numpy as np
import pandas as pd

import sys

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

try:
    from utilities.data_access.ohlcv_daily import get_ohlcv_daily
except Exception:
    get_ohlcv_daily = None


TRACK_LONG = "LONG_MIX_FINAL_LEGACY"
TRACK_SHORT = "SHORT_V4_ONLY"

STATE_COLUMNS = [
    "ticker",
    "track",
    "first_signal_key",
    "first_signal_date",
    "first_signal_direction",
    "first_signal_status",
    "first_eval_date",
    "first_eval_raw_4d_ret",
    "first_eval_signed_4d_ret",
    "cooldown_until_exclusive",
    "block_until_exclusive",
    "last_allowed_signal_key",
    "last_allowed_signal_date",
    "updated_ts",
]


@dataclass
class Params:
    input_path: Path
    output_combined: Path
    output_long: Path
    output_short: Path
    output_blocked: Path
    state_dir: Path
    tape_dir: Path
    reports_dir: Path
    asof_date: pd.Timestamp
    cooldown_days: int
    perf_threshold: float
    block_days: int
    eval_bdays: int
    candidate_mode: str
    reset_state: bool
    verbose: bool


def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _run_id() -> str:
    return f"v5_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{uuid.uuid4().hex[:8]}"


def _norm_ticker(v: Any) -> str:
    return str(v or "").strip().upper()


def _norm_dir(v: Any) -> str:
    s = str(v or "").strip().upper()
    if s in {"LONG", "L", "BUY"}:
        return "LONG"
    if s in {"SHORT", "S", "SELL"}:
        return "SHORT"
    return ""


def _dir_set(v: Any) -> set[str]:
    s = str(v or "").strip().upper()
    if s in {"LONG", "L", "BUY"}:
        return {"LONG"}
    if s in {"SHORT", "S", "SELL"}:
        return {"SHORT"}
    if s == "BOTH":
        return {"LONG", "SHORT"}
    return set()


def _norm_ts(v: Any) -> pd.Timestamp:
    t = pd.to_datetime(v, errors="coerce")
    if pd.isna(t):
        return pd.NaT
    return pd.Timestamp(t).normalize()


def _add_calendar_days(d: pd.Timestamp, n: int) -> pd.Timestamp:
    if pd.isna(d):
        return pd.NaT
    return (pd.Timestamp(d).normalize() + pd.Timedelta(days=int(n))).normalize()


def _add_bdays(d: pd.Timestamp, n: int) -> pd.Timestamp:
    if pd.isna(d):
        return pd.NaT
    dd = np.datetime64(pd.Timestamp(d).date())
    out = np.busday_offset(dd, int(n), roll="forward")
    return pd.Timestamp(out).normalize()


def _signed_ret(raw_ret: float, side: str) -> float:
    if not np.isfinite(raw_ret):
        return np.nan
    return float(raw_ret) if str(side).upper() == "LONG" else float(-raw_ret)


def _get_first_present(df: pd.DataFrame, candidates: Iterable[str], default: Any = "") -> pd.Series:
    out = pd.Series([default] * len(df), index=df.index, dtype="object")
    for c in candidates:
        if c in df.columns:
            src = df[c]
            out = out.mask(out.eq(default), src)
    return out


def _load_input(path: Path) -> pd.DataFrame:
    if not path.exists():
        raise FileNotFoundError(f"Input file not found: {path}")
    if path.suffix.lower() == ".parquet":
        df = pd.read_parquet(path).copy()
    else:
        df = pd.read_csv(path).copy()
    if "ticker" not in df.columns and "step05__ticker" in df.columns:
        df["ticker"] = df["step05__ticker"]
    if "signal_date" not in df.columns and "step05__signal_date" in df.columns:
        df["signal_date"] = df["step05__signal_date"]
    if "signal_key" not in df.columns:
        df["signal_key"] = df.index.astype(str)
    if "ticker" not in df.columns:
        raise ValueError("Input is missing ticker/step05__ticker")
    if "signal_date" not in df.columns:
        raise ValueError("Input is missing signal_date/step05__signal_date")

    df["ticker"] = df["ticker"].map(_norm_ticker)
    df["signal_date"] = pd.to_datetime(df["signal_date"], errors="coerce").dt.normalize()
    for c in ["4d_ret", "5d_ret", "10d_ret"]:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    if "4d_ret" not in df.columns:
        df["4d_ret"] = np.nan
    if "5d_ret" not in df.columns:
        df["5d_ret"] = np.nan
    if "10d_ret" not in df.columns:
        df["10d_ret"] = np.nan

    # Normalized directional inputs
    final_raw = _get_first_present(df, ["step05__final_direction", "final_direction"], default="")
    legacy_raw = _get_first_present(df, ["step05__legacy_direction", "legacy_direction"], default="")
    df["v5_final_direction_norm"] = final_raw.map(_norm_dir)
    df["v5_legacy_direction_norm"] = legacy_raw.map(_norm_dir)
    df["v5_final_direction_set"] = final_raw.map(_dir_set)
    df["v5_legacy_direction_set"] = legacy_raw.map(_dir_set)

    # Candidate signal flag: default keeps parity with existing research runs.
    entry_raw = _get_first_present(
        df,
        ["step05__entry_signal_effective", "entry_signal_effective", "step05__entry_signal", "entry_signal"],
        default=0,
    )
    df["v5_entry_signal_norm"] = pd.to_numeric(entry_raw, errors="coerce").fillna(0).astype(int)

    return df


def _resolve_long_track_direction(final_dir: str, legacy_dir: str) -> str:
    # Current selected rule:
    #   - use final if available else legacy
    #   - if final/legacy conflict and legacy is SHORT, force SHORT
    f = _norm_dir(final_dir)
    l = _norm_dir(legacy_dir)
    if f and l and f != l and l == "SHORT":
        return "SHORT"
    return f or l


def _build_candidates(df: pd.DataFrame, candidate_mode: str) -> pd.DataFrame:
    work = df[(df["ticker"] != "") & df["signal_date"].notna()].copy()
    if work.empty:
        return pd.DataFrame()

    if candidate_mode == "entry":
        work = work[work["v5_entry_signal_norm"].eq(1)].copy()
        if work.empty:
            return pd.DataFrame()

    long_dir = work.apply(
        lambda r: _resolve_long_track_direction(r.get("v5_final_direction_norm"), r.get("v5_legacy_direction_norm")),
        axis=1,
    )
    short_dir = work["v5_final_direction_norm"].map(_norm_dir)

    long = work[long_dir.eq("LONG")].copy()
    long["v5_track"] = TRACK_LONG
    long["v5_direction"] = "LONG"
    long["v5_direction_model"] = "final+legacy_conflict_legacy_short_wins"

    short = work[short_dir.eq("SHORT")].copy()
    short["v5_track"] = TRACK_SHORT
    short["v5_direction"] = "SHORT"
    short["v5_direction_model"] = "final_v4_only"

    out = pd.concat([long, short], ignore_index=True)
    if out.empty:
        return out
    out["signal_key"] = out["signal_key"].astype(str)
    out = out.sort_values(["signal_date", "ticker", "v5_track", "signal_key"], kind="mergesort").reset_index(drop=True)
    return out


def _state_key(ticker: str, track: str) -> Tuple[str, str]:
    return (str(ticker).upper().strip(), str(track).upper().strip())


def _empty_state_row(ticker: str, track: str) -> Dict[str, Any]:
    return {
        "ticker": str(ticker).upper().strip(),
        "track": str(track).upper().strip(),
        "first_signal_key": "",
        "first_signal_date": pd.NaT,
        "first_signal_direction": "",
        "first_signal_status": "",
        "first_eval_date": pd.NaT,
        "first_eval_raw_4d_ret": np.nan,
        "first_eval_signed_4d_ret": np.nan,
        "cooldown_until_exclusive": pd.NaT,
        "block_until_exclusive": pd.NaT,
        "last_allowed_signal_key": "",
        "last_allowed_signal_date": pd.NaT,
        "updated_ts": "",
    }


def _load_state_map(path: Path, reset_state: bool) -> Dict[Tuple[str, str], Dict[str, Any]]:
    if reset_state or (not path.exists()):
        return {}
    try:
        if path.suffix.lower() == ".csv":
            s = pd.read_csv(path)
        else:
            s = pd.read_parquet(path)
    except Exception:
        return {}
    if s is None or s.empty:
        return {}
    for c in [
        "first_signal_date",
        "first_eval_date",
        "cooldown_until_exclusive",
        "block_until_exclusive",
        "last_allowed_signal_date",
    ]:
        if c in s.columns:
            s[c] = pd.to_datetime(s[c], errors="coerce").dt.normalize()
    out: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for _, r in s.iterrows():
        t = _norm_ticker(r.get("ticker"))
        tr = str(r.get("track", "")).upper().strip()
        if not t or not tr:
            continue
        base = _empty_state_row(t, tr)
        for c in STATE_COLUMNS:
            if c in r.index:
                base[c] = r[c]
        out[_state_key(t, tr)] = base
    return out


def _state_to_df(state_map: Dict[Tuple[str, str], Dict[str, Any]]) -> pd.DataFrame:
    if not state_map:
        return pd.DataFrame(columns=STATE_COLUMNS)
    s = pd.DataFrame(list(state_map.values())).copy()
    for c in [
        "first_signal_date",
        "first_eval_date",
        "cooldown_until_exclusive",
        "block_until_exclusive",
        "last_allowed_signal_date",
    ]:
        s[c] = pd.to_datetime(s.get(c), errors="coerce").dt.normalize()
    for c in ["first_eval_raw_4d_ret", "first_eval_signed_4d_ret"]:
        s[c] = pd.to_numeric(s.get(c), errors="coerce")
    s["ticker"] = s["ticker"].astype(str).str.upper().str.strip()
    s["track"] = s["track"].astype(str).str.upper().str.strip()
    s["first_signal_status"] = s["first_signal_status"].astype(str).str.lower().str.strip()
    s["updated_ts"] = s["updated_ts"].astype(str)
    s = s[STATE_COLUMNS].sort_values(["track", "ticker"], kind="mergesort").reset_index(drop=True)
    return s


def _clear_failed_cycle(state_row: Dict[str, Any], now_date: pd.Timestamp) -> None:
    status = str(state_row.get("first_signal_status", "")).lower().strip()
    block_until = _norm_ts(state_row.get("block_until_exclusive"))
    if status != "failed":
        return
    if pd.isna(block_until):
        return
    # exclusive window: allow on/after block_until
    if pd.Timestamp(now_date).normalize() < block_until:
        return
    state_row["first_signal_key"] = ""
    state_row["first_signal_date"] = pd.NaT
    state_row["first_signal_direction"] = ""
    state_row["first_signal_status"] = ""
    state_row["first_eval_date"] = pd.NaT
    state_row["first_eval_raw_4d_ret"] = np.nan
    state_row["first_eval_signed_4d_ret"] = np.nan
    state_row["block_until_exclusive"] = pd.NaT
    state_row["updated_ts"] = _now_utc_iso()


def _build_price_map(tickers: List[str], start_date: pd.Timestamp, end_date: pd.Timestamp) -> Dict[str, pd.DataFrame]:
    if not tickers or get_ohlcv_daily is None:
        return {}
    if pd.isna(start_date) or pd.isna(end_date):
        return {}
    if end_date < start_date:
        return {}

    try:
        raw = get_ohlcv_daily(
            sorted({_norm_ticker(t) for t in tickers if _norm_ticker(t)}),
            start_date=start_date.date(),
            end_date=end_date.date(),
            source_order_override=["db"],
            allow_db_writes=False,
        )
    except Exception:
        return {}
    if raw is None or raw.empty:
        return {}

    d = raw.copy()
    d["ticker"] = d["ticker"].astype(str).str.upper().str.strip()
    d["date"] = pd.to_datetime(d.get("date"), errors="coerce").dt.normalize()
    d["close"] = pd.to_numeric(d.get("close"), errors="coerce")
    d = d.dropna(subset=["ticker", "date", "close"]).sort_values(["ticker", "date"])
    out: Dict[str, pd.DataFrame] = {}
    for t, g in d.groupby("ticker", sort=False):
        out[str(t)] = g[["date", "close"]].reset_index(drop=True)
    return out


def _ret_from_price_map(price_map: Dict[str, pd.DataFrame], ticker: str, signal_date: pd.Timestamp, eval_date: pd.Timestamp) -> float:
    d = price_map.get(_norm_ticker(ticker))
    if d is None or d.empty:
        return np.nan
    if pd.isna(signal_date) or pd.isna(eval_date):
        return np.nan
    dates = d["date"].values
    closes = d["close"].to_numpy(dtype=float)
    sdt = pd.Timestamp(signal_date).to_datetime64()
    edt = pd.Timestamp(eval_date).to_datetime64()
    i0 = int(np.searchsorted(dates, sdt, side="left"))
    i1 = int(np.searchsorted(dates, edt, side="left"))
    if i0 < 0 or i1 < 0 or i0 >= len(d) or i1 >= len(d):
        return np.nan
    c0 = float(closes[i0])
    c1 = float(closes[i1])
    if not np.isfinite(c0) or not np.isfinite(c1) or c0 == 0:
        return np.nan
    return float(c1 / c0 - 1.0)


def _settle_pending_first_evals(
    state_map: Dict[Tuple[str, str], Dict[str, Any]],
    *,
    cutoff_date: pd.Timestamp,
    perf_threshold: float,
    block_days: int,
    price_map: Dict[str, pd.DataFrame],
    eval_rows: List[Dict[str, Any]],
) -> None:
    cdt = pd.Timestamp(cutoff_date).normalize()
    for k, s in state_map.items():
        status = str(s.get("first_signal_status", "")).lower().strip()
        if status != "pending":
            continue
        eval_date = _norm_ts(s.get("first_eval_date"))
        sig_date = _norm_ts(s.get("first_signal_date"))
        if pd.isna(eval_date) or eval_date > cdt:
            continue
        raw = _ret_from_price_map(price_map, s.get("ticker", ""), sig_date, eval_date)
        if not np.isfinite(raw):
            continue
        side = str(s.get("first_signal_direction", "")).upper().strip()
        signed = _signed_ret(float(raw), side)
        passed = np.isfinite(signed) and float(signed) >= float(perf_threshold)
        s["first_eval_raw_4d_ret"] = float(raw)
        s["first_eval_signed_4d_ret"] = float(signed) if np.isfinite(signed) else np.nan
        s["first_signal_status"] = "passed" if passed else "failed"
        if not passed:
            s["block_until_exclusive"] = _add_calendar_days(eval_date, int(block_days))
        s["updated_ts"] = _now_utc_iso()
        eval_rows.append(
            {
                "ticker": s.get("ticker", ""),
                "track": s.get("track", ""),
                "signal_key": s.get("first_signal_key", ""),
                "signal_date": sig_date,
                "eval_date": eval_date,
                "raw_4d_ret": float(raw),
                "signed_4d_ret": float(signed) if np.isfinite(signed) else np.nan,
                "threshold": float(perf_threshold),
                "eval_outcome": "pass" if passed else "fail",
                "block_until_exclusive": s.get("block_until_exclusive", pd.NaT),
                "updated_ts": s.get("updated_ts", ""),
            }
        )


def _append_csv(path: Path, df: pd.DataFrame) -> None:
    if df is None or df.empty:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    write_header = not path.exists() or path.stat().st_size == 0
    df.to_csv(path, mode="a", header=write_header, index=False)


def parse_args() -> Params:
    ap = argparse.ArgumentParser(description="Step5 V5 dual-track gate (LONG mix + SHORT v4-only) with causal first-signal eval state.")
    ap.add_argument("--input", required=True, type=str, help="Step5 input CSV/Parquet (single run file or replay history).")
    ap.add_argument("--output-combined", default="", type=str, help="Allowed combined output CSV path.")
    ap.add_argument("--output-long", default="", type=str, help="Allowed LONG track output CSV path.")
    ap.add_argument("--output-short", default="", type=str, help="Allowed SHORT track output CSV path.")
    ap.add_argument("--output-blocked", default="", type=str, help="Blocked rows output CSV path.")
    ap.add_argument("--state-dir", default="HoneyDew/data/live/v5_gate/state", type=str, help="Persistent state directory.")
    ap.add_argument("--tape-dir", default="HoneyDew/data/live/v5_gate/tape", type=str, help="Decision/eval tape directory.")
    ap.add_argument("--reports-dir", default="HoneyDew/data/live/v5_gate/reports", type=str, help="Summary reports directory.")
    ap.add_argument("--asof-date", default="", type=str, help="As-of date YYYY-MM-DD. Defaults to max signal_date in input.")
    ap.add_argument("--cooldown-days", default=30, type=int, help="Cooldown days per ticker+track.")
    ap.add_argument("--perf-threshold", default=0.07, type=float, help="Signed 4d threshold for first signal.")
    ap.add_argument("--block-days", default=180, type=int, help="Temporary perma-block window after first-signal fail.")
    ap.add_argument("--eval-bdays", default=4, type=int, help="Business-day horizon for first-signal evaluation.")
    ap.add_argument("--candidate-mode", default="direction", choices=["direction", "entry"], help="direction=match existing research candidates, entry=only entry_signal=1 rows.")
    ap.add_argument("--reset-state", action="store_true", help="Ignore existing state and start fresh.")
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args()

    inp = Path(a.input).expanduser().resolve()
    out_base = inp.parent / f"{inp.stem}_v5.csv"
    out_long = inp.parent / f"{inp.stem}_v5_long.csv"
    out_short = inp.parent / f"{inp.stem}_v5_short.csv"
    out_blocked = inp.parent / f"{inp.stem}_v5_blocked.csv"
    out_combined = Path(a.output_combined).expanduser().resolve() if str(a.output_combined).strip() else out_base
    out_long = Path(a.output_long).expanduser().resolve() if str(a.output_long).strip() else out_long
    out_short = Path(a.output_short).expanduser().resolve() if str(a.output_short).strip() else out_short
    out_blocked = Path(a.output_blocked).expanduser().resolve() if str(a.output_blocked).strip() else out_blocked

    return Params(
        input_path=inp,
        output_combined=out_combined,
        output_long=out_long,
        output_short=out_short,
        output_blocked=out_blocked,
        state_dir=Path(a.state_dir).expanduser().resolve(),
        tape_dir=Path(a.tape_dir).expanduser().resolve(),
        reports_dir=Path(a.reports_dir).expanduser().resolve(),
        asof_date=_norm_ts(a.asof_date) if str(a.asof_date).strip() else pd.NaT,
        cooldown_days=max(0, int(a.cooldown_days)),
        perf_threshold=float(a.perf_threshold),
        block_days=max(0, int(a.block_days)),
        eval_bdays=max(1, int(a.eval_bdays)),
        candidate_mode=str(a.candidate_mode).strip().lower(),
        reset_state=bool(a.reset_state),
        verbose=bool(a.verbose),
    )


def main() -> int:
    p = parse_args()
    run_id = _run_id()
    run_ts = _now_utc_iso()

    df = _load_input(p.input_path)
    cands = _build_candidates(df, p.candidate_mode)
    if cands.empty:
        print("No candidates after normalization.")
        return 0

    asof_date = p.asof_date
    if pd.isna(asof_date):
        asof_date = _norm_ts(cands["signal_date"].max())
    if pd.isna(asof_date):
        asof_date = pd.Timestamp.utcnow().normalize()

    state_path = p.state_dir / "v5_dual_track_state.parquet"
    state_map = _load_state_map(state_path, reset_state=p.reset_state)

    # Build one DB daily-close cache for all candidate tickers + any pending tickers.
    pending_tickers = [
        s.get("ticker", "")
        for s in state_map.values()
        if str(s.get("first_signal_status", "")).lower().strip() == "pending"
    ]
    all_tickers = sorted(set(cands["ticker"].astype(str).str.upper().tolist() + [_norm_ticker(t) for t in pending_tickers]))
    min_sig = _norm_ts(cands["signal_date"].min())
    max_sig = _norm_ts(cands["signal_date"].max())
    start_date = min_sig
    if not pd.isna(start_date):
        start_date = _add_calendar_days(start_date, -5)
    end_date = asof_date
    if not pd.isna(max_sig):
        end_date = max(end_date, _add_bdays(max_sig, p.eval_bdays))
    price_map = _build_price_map(all_tickers, start_date=start_date, end_date=end_date)

    allowed_rows: List[Dict[str, Any]] = []
    blocked_rows: List[Dict[str, Any]] = []
    decision_rows: List[Dict[str, Any]] = []
    eval_rows: List[Dict[str, Any]] = []

    cands = cands.sort_values(["signal_date", "ticker", "v5_track", "signal_key"], kind="mergesort").reset_index(drop=True)
    for dt, grp in cands.groupby("signal_date", sort=True):
        cur_date = _norm_ts(dt)
        _settle_pending_first_evals(
            state_map,
            cutoff_date=cur_date,
            perf_threshold=p.perf_threshold,
            block_days=p.block_days,
            price_map=price_map,
            eval_rows=eval_rows,
        )
        for _, r in grp.iterrows():
            ticker = _norm_ticker(r.get("ticker"))
            track = str(r.get("v5_track", "")).upper().strip()
            side = str(r.get("v5_direction", "")).upper().strip()
            skey = str(r.get("signal_key", "")).strip()
            sdate = _norm_ts(r.get("signal_date"))
            if not ticker or not track or not side or pd.isna(sdate):
                continue

            key = _state_key(ticker, track)
            s = state_map.get(key)
            if s is None:
                s = _empty_state_row(ticker, track)
                state_map[key] = s

            _clear_failed_cycle(s, sdate)

            status_before = str(s.get("first_signal_status", "")).lower().strip()
            cooldown_until = _norm_ts(s.get("cooldown_until_exclusive"))
            block_until = _norm_ts(s.get("block_until_exclusive"))
            decision = ""
            block_reason = ""

            if not pd.isna(block_until) and sdate < block_until:
                decision = "blocked"
                block_reason = "block_180d"
            elif not pd.isna(cooldown_until) and sdate < cooldown_until:
                decision = "blocked"
                block_reason = "cooldown"
            else:
                decision = "allowed"
                if not status_before:
                    s["first_signal_key"] = skey
                    s["first_signal_date"] = sdate
                    s["first_signal_direction"] = side
                    s["first_signal_status"] = "pending"
                    s["first_eval_date"] = _add_bdays(sdate, p.eval_bdays)
                    s["first_eval_raw_4d_ret"] = np.nan
                    s["first_eval_signed_4d_ret"] = np.nan
                s["cooldown_until_exclusive"] = _add_calendar_days(sdate, p.cooldown_days)
                s["last_allowed_signal_key"] = skey
                s["last_allowed_signal_date"] = sdate
                s["updated_ts"] = run_ts

            # refresh state values after possible updates
            status_after = str(s.get("first_signal_status", "")).lower().strip()
            row = r.to_dict()
            row.update(
                {
                    "v5_track": track,
                    "v5_direction": side,
                    "v5_decision": decision,
                    "v5_block_reason": block_reason,
                    "v5_candidate_mode": p.candidate_mode,
                    "v5_first_status_before": status_before,
                    "v5_first_status_after": status_after,
                    "v5_first_signal_key": s.get("first_signal_key", ""),
                    "v5_first_signal_date": _norm_ts(s.get("first_signal_date")),
                    "v5_first_eval_date": _norm_ts(s.get("first_eval_date")),
                    "v5_first_eval_signed_4d_ret": pd.to_numeric(s.get("first_eval_signed_4d_ret"), errors="coerce"),
                    "v5_cooldown_until_exclusive": _norm_ts(s.get("cooldown_until_exclusive")),
                    "v5_block_until_exclusive": _norm_ts(s.get("block_until_exclusive")),
                    "run_id": run_id,
                    "run_ts": run_ts,
                }
            )
            if decision == "allowed":
                allowed_rows.append(row)
            else:
                blocked_rows.append(row)
            decision_rows.append(
                {
                    "run_id": run_id,
                    "run_ts": run_ts,
                    "asof_date": asof_date,
                    "ticker": ticker,
                    "signal_key": skey,
                    "signal_date": sdate,
                    "track": track,
                    "direction": side,
                    "candidate_mode": p.candidate_mode,
                    "decision": decision,
                    "block_reason": block_reason,
                    "first_status_before": status_before,
                    "first_status_after": status_after,
                    "first_signal_key": s.get("first_signal_key", ""),
                    "first_signal_date": _norm_ts(s.get("first_signal_date")),
                    "first_eval_date": _norm_ts(s.get("first_eval_date")),
                    "cooldown_until_exclusive": _norm_ts(s.get("cooldown_until_exclusive")),
                    "block_until_exclusive": _norm_ts(s.get("block_until_exclusive")),
                }
            )

    # Final settle through as-of date.
    _settle_pending_first_evals(
        state_map,
        cutoff_date=asof_date,
        perf_threshold=p.perf_threshold,
        block_days=p.block_days,
        price_map=price_map,
        eval_rows=eval_rows,
    )

    allowed_df = pd.DataFrame(allowed_rows)
    blocked_df = pd.DataFrame(blocked_rows)
    decisions_df = pd.DataFrame(decision_rows)
    eval_df = pd.DataFrame(eval_rows)

    if not allowed_df.empty:
        allowed_df = allowed_df.sort_values(["signal_date", "ticker", "v5_track", "signal_key"], kind="mergesort").reset_index(drop=True)
    if not blocked_df.empty:
        blocked_df = blocked_df.sort_values(["signal_date", "ticker", "v5_track", "signal_key"], kind="mergesort").reset_index(drop=True)

    long_df = allowed_df[allowed_df["v5_track"].eq(TRACK_LONG)].copy() if not allowed_df.empty else pd.DataFrame()
    short_df = allowed_df[allowed_df["v5_track"].eq(TRACK_SHORT)].copy() if not allowed_df.empty else pd.DataFrame()

    # Persist outputs
    for outp in [p.output_combined, p.output_long, p.output_short, p.output_blocked]:
        outp.parent.mkdir(parents=True, exist_ok=True)
    allowed_df.to_csv(p.output_combined, index=False)
    long_df.to_csv(p.output_long, index=False)
    short_df.to_csv(p.output_short, index=False)
    blocked_df.to_csv(p.output_blocked, index=False)

    p.state_dir.mkdir(parents=True, exist_ok=True)
    p.tape_dir.mkdir(parents=True, exist_ok=True)
    p.reports_dir.mkdir(parents=True, exist_ok=True)

    state_df = _state_to_df(state_map)
    state_df.to_parquet(state_path, index=False)
    state_df.to_csv(p.state_dir / "v5_dual_track_state.csv", index=False)

    active_cooldown = state_df[
        state_df["cooldown_until_exclusive"].notna() & (state_df["cooldown_until_exclusive"] > asof_date)
    ].copy()
    active_block = state_df[
        state_df["block_until_exclusive"].notna() & (state_df["block_until_exclusive"] > asof_date)
    ].copy()
    pending_eval = state_df[state_df["first_signal_status"].eq("pending")].copy()
    active_cooldown.to_csv(p.state_dir / "v5_cooldown_active.csv", index=False)
    active_block.to_csv(p.state_dir / "v5_block_180d_active.csv", index=False)
    pending_eval.to_csv(p.state_dir / "v5_pending_first_eval.csv", index=False)

    _append_csv(p.tape_dir / "v5_decision_tape.csv", decisions_df)
    _append_csv(p.tape_dir / "v5_eval_tape.csv", eval_df)

    summary = {
        "run_id": run_id,
        "run_ts": run_ts,
        "input": str(p.input_path),
        "asof_date": str(asof_date.date()) if not pd.isna(asof_date) else "",
        "candidate_mode": p.candidate_mode,
        "cooldown_days": int(p.cooldown_days),
        "perf_threshold": float(p.perf_threshold),
        "block_days": int(p.block_days),
        "eval_bdays": int(p.eval_bdays),
        "candidates_total": int(len(cands)),
        "allowed_total": int(len(allowed_df)),
        "allowed_long": int(len(long_df)),
        "allowed_short": int(len(short_df)),
        "blocked_total": int(len(blocked_df)),
        "blocked_cooldown": int((blocked_df.get("v5_block_reason", pd.Series(dtype=str)) == "cooldown").sum()) if not blocked_df.empty else 0,
        "blocked_180d": int((blocked_df.get("v5_block_reason", pd.Series(dtype=str)) == "block_180d").sum()) if not blocked_df.empty else 0,
        "state_rows": int(len(state_df)),
        "state_pending": int(len(pending_eval)),
        "state_cooldown_active": int(len(active_cooldown)),
        "state_block_active": int(len(active_block)),
        "evals_settled_this_run": int(len(eval_df)),
        "outputs": {
            "combined": str(p.output_combined),
            "long": str(p.output_long),
            "short": str(p.output_short),
            "blocked": str(p.output_blocked),
            "state": str(state_path),
        },
    }
    pd.DataFrame([summary]).to_json(p.reports_dir / "latest_summary.json", orient="records", indent=2)
    pd.DataFrame([summary]).to_csv(p.reports_dir / "run_summary.csv", index=False)

    print(f"[v5-gate] run_id={run_id}")
    print(f"[v5-gate] asof_date={summary['asof_date']} candidates={summary['candidates_total']}")
    print(f"[v5-gate] allowed={summary['allowed_total']} long={summary['allowed_long']} short={summary['allowed_short']}")
    print(f"[v5-gate] blocked={summary['blocked_total']} cooldown={summary['blocked_cooldown']} block_180d={summary['blocked_180d']}")
    print(f"[v5-gate] state_rows={summary['state_rows']} pending={summary['state_pending']} cooldown_active={summary['state_cooldown_active']} block_active={summary['state_block_active']}")
    print(f"[v5-gate] outputs: {p.output_combined}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
