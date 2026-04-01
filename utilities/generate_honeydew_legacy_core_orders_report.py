#!/usr/bin/env python3
"""HoneyDew Core Orders Report (nightly).

Sends one HTML+text email summarizing:
- allowed executable orders,
- blocked candidates with reasons,
- class/book and risk context.
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import os
import re
import smtplib
import sys
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formatdate, make_msgid
from pathlib import Path
from typing import Iterable

import pandas as pd
try:
    import psycopg2
except Exception:  # pragma: no cover - optional runtime dependency
    psycopg2 = None

# Project Root Setup
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from utilities.env_loader import load_env

# Locked 5D system-level stats from V6 reconciliation runs (used for report context).
V6_SYSTEM_STATS_5D: dict[str, dict[str, float]] = {
    "S1": {"wr": 1.0000, "avg": 0.064028, "max_win": 0.183607, "max_loss": 0.006410, "stop": 0.05},
    "S2": {"wr": 0.9444, "avg": 0.071875, "max_win": 0.167203, "max_loss": -0.069149, "stop": 0.08},
    "S3": {"wr": 0.9231, "avg": 0.117431, "max_win": 0.391045, "max_loss": -0.013624, "stop": 0.05},
    "S4": {"wr": 0.9167, "avg": 0.038039, "max_win": 0.168750, "max_loss": -0.055901, "stop": 0.07},
    "S5": {"wr": 1.0000, "avg": 0.036849, "max_win": 0.099839, "max_loss": 0.011722, "stop": 0.04},
    "S6": {"wr": 0.9091, "avg": 0.030331, "max_win": 0.099839, "max_loss": -0.014493, "stop": 0.04},
    "S7": {"wr": 0.8889, "avg": 0.076963, "max_win": 0.274074, "max_loss": -0.066795, "stop": 0.08},
    "S8": {"wr": 0.8800, "avg": 0.076776, "max_win": 0.440401, "max_loss": -0.112288, "stop": 0.08},
    "S9": {"wr": 0.9130, "avg": 0.054206, "max_win": 0.183762, "max_loss": -0.108808, "stop": 0.08},
    "S10A": {"wr": 1.0000, "avg": 0.101206, "max_win": 0.274074, "max_loss": 0.046512, "stop": 0.05},
    "S10B": {"wr": 1.0000, "avg": 0.083193, "max_win": 0.256463, "max_loss": 0.021178, "stop": 0.05},
    "S10C": {"wr": 0.9474, "avg": 0.064458, "max_win": 0.154863, "max_loss": -0.036955, "stop": 0.06},
    "S10D": {"wr": 0.9565, "avg": 0.080191, "max_win": 0.256463, "max_loss": -0.016228, "stop": 0.06},
    "S10E": {"wr": 1.0000, "avg": 0.101565, "max_win": 0.219697, "max_loss": 0.021882, "stop": 0.05},
    "S10F": {"wr": 0.9412, "avg": 0.062344, "max_win": 0.191141, "max_loss": -0.063553, "stop": 0.07},
    "S10G": {"wr": 0.9333, "avg": 0.070102, "max_win": 0.191141, "max_loss": -0.121143, "stop": 0.08},
    "S10H": {"wr": 0.9286, "avg": 0.067778, "max_win": 0.188498, "max_loss": -0.013100, "stop": 0.05},
    "S10I": {"wr": 0.9444, "avg": 0.069346, "max_win": 0.159497, "max_loss": -0.112288, "stop": 0.07},
    "S2X_SHORT_TO_LONG": {"wr": 0.8000, "avg": 0.154766, "max_win": 0.271733, "max_loss": -0.067847, "stop": 0.08},
    "S2_SHORT_TO_LONG": {"wr": 0.8000, "avg": 0.154766, "max_win": 0.271733, "max_loss": -0.067847, "stop": 0.08},
    "SHS1": {"wr": 0.9550, "avg": 0.126400, "max_win": 0.495200, "max_loss": -0.029700, "stop": 0.08},
    "SHS2": {"wr": 0.8570, "avg": 0.048000, "max_win": 0.253500, "max_loss": -0.092000, "stop": 0.08},
    "SHS3": {"wr": 0.8330, "avg": 0.080000, "max_win": 0.495200, "max_loss": -0.074000, "stop": 0.09},
    "SHS4": {"wr": 0.8330, "avg": 0.093100, "max_win": 0.495200, "max_loss": -0.103100, "stop": 0.08},
    "SHS5": {"wr": 1.0000, "avg": 0.070200, "max_win": 0.240600, "max_loss": 0.002900, "stop": 0.06},
    "SHS6": {"wr": 0.9170, "avg": 0.057300, "max_win": 0.240600, "max_loss": -0.054300, "stop": 0.07},
    "SHS7": {"wr": 0.8640, "avg": 0.061300, "max_win": 0.242500, "max_loss": -0.041200, "stop": 0.07},
    "SHS8": {"wr": 0.8750, "avg": 0.055100, "max_win": 0.147600, "max_loss": -0.089100, "stop": 0.08},
    "SS2_S1": {"wr": 1.0000, "avg": 0.132000, "max_win": 0.500000, "max_loss": 0.010000, "stop": 0.08},
    "SS2_S2": {"wr": 1.0000, "avg": 0.149000, "max_win": 0.500000, "max_loss": 0.040000, "stop": 0.08},
    "SS2_S3": {"wr": 1.0000, "avg": 0.201000, "max_win": 0.500000, "max_loss": 0.010000, "stop": 0.08},
    "SS2_S4": {"wr": 1.0000, "avg": 0.129000, "max_win": 0.490000, "max_loss": 0.020000, "stop": 0.08},
    "SS2_S5": {"wr": 1.0000, "avg": 0.176000, "max_win": 0.500000, "max_loss": 0.050000, "stop": 0.08},
    "SS2_S6": {"wr": 0.9170, "avg": 0.102000, "max_win": 0.230000, "max_loss": 0.000000, "stop": 0.08},
    "SS2_S7": {"wr": 0.9000, "avg": 0.072000, "max_win": 0.150000, "max_loss": 0.000000, "stop": 0.08},
    "SS2_S8": {"wr": 0.8890, "avg": 0.073000, "max_win": 0.150000, "max_loss": 0.000000, "stop": 0.08},
    "SS2_S9": {"wr": 0.8890, "avg": 0.040000, "max_win": 0.100000, "max_loss": 0.000000, "stop": 0.08},
    "SS2_M1": {"wr": 0.9000, "avg": 0.062000, "max_win": 0.130000, "max_loss": 0.000000, "stop": 0.08},
    "SS2_M2": {"wr": 0.8890, "avg": 0.058000, "max_win": 0.130000, "max_loss": 0.000000, "stop": 0.08},
    "SS2_M3": {"wr": 0.8890, "avg": 0.136000, "max_win": 0.250000, "max_loss": 0.000000, "stop": 0.08},
    "SS2_M4": {"wr": 0.9000, "avg": 0.067000, "max_win": 0.150000, "max_loss": 0.000000, "stop": 0.08},
    "SS2_M5": {"wr": 0.8890, "avg": 0.067000, "max_win": 0.160000, "max_loss": 0.000000, "stop": 0.08},
    "SS2_M6": {"wr": 0.8750, "avg": 0.083000, "max_win": 0.160000, "max_loss": 0.000000, "stop": 0.08},
}


def _fmt_num(v, digits: int = 2) -> str:
    try:
        x = float(v)
        if pd.notna(x):
            return f"{x:.{digits}f}"
    except Exception:
        pass
    return "n/a"


def _fmt_usd(v, digits: int = 2) -> str:
    try:
        x = float(v)
        if pd.notna(x):
            return f"{x:,.{digits}f}"
    except Exception:
        pass
    return "n/a"


def _fmt_pct(v, digits: int = 2) -> str:
    try:
        x = float(v)
        if pd.notna(x):
            return f"{x * 100:.{digits}f}%"
    except Exception:
        pass
    return "n/a"


def _fmt_pct_signed(v, digits: int = 2) -> str:
    try:
        x = float(v)
        if pd.notna(x):
            return f"{x * 100:+.{digits}f}%"
    except Exception:
        pass
    return "n/a"


def _fmt_int(v, default: int = 0) -> int:
    try:
        x = pd.to_numeric(v, errors="coerce")
        if pd.notna(x):
            return int(x)
    except Exception:
        pass
    return int(default)


def _v6_version_label(raw_version: object, system_id: object) -> str:
    rv = str(raw_version or "").strip().lower()
    sid = str(system_id or "").strip().upper()
    if "v6.2" in rv:
        return "v6.2"
    if "v6.1" in rv:
        return "v6.1"
    if sid.startswith("SS2_"):
        return "v6.2"
    if sid.startswith("SHS"):
        return "v6.1"
    if sid in {"S2_SHORT_TO_LONG", "S2X_SHORT_TO_LONG"}:
        return "v6.1"
    v62_ids = {"N1", "N2", "N3", "N4", "B1", "B2", "B3", "P1", "P2", "QS1", "M1", "T1B1", "T1B2", "A1", "A2"}
    if sid in v62_ids:
        return "v6.2"
    if sid.startswith("S10") or sid in {"S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "S9"}:
        return "v6.1"
    return "n/a"


def _conversion_label(row: pd.Series) -> str:
    sid = str(row.get("v6_system_id", "")).strip().upper()
    conv = _fmt_int(row.get("is_short_to_long_converted"), 0)
    if conv == 1 or sid in {"S2_SHORT_TO_LONG", "S2X_SHORT_TO_LONG"}:
        return "SHORT->LONG"
    return "-"


def _resolve_system_stats(row: pd.Series) -> tuple[float, float, float, float, float]:
    sid = str(row.get("v6_system_id", "")).strip()
    base = V6_SYSTEM_STATS_5D.get(sid, {})
    wr = pd.to_numeric(row.get("v6_wr_prior"), errors="coerce")
    avg = pd.to_numeric(row.get("v6_avg_5d"), errors="coerce")
    max_win = pd.to_numeric(row.get("v6_max_win_5d"), errors="coerce")
    max_loss = pd.to_numeric(row.get("v6_max_loss_5d"), errors="coerce")
    stop = pd.to_numeric(row.get("v6_stop_loss_pct"), errors="coerce")
    if not pd.notna(wr):
        wr = pd.to_numeric(base.get("wr"), errors="coerce")
    if not pd.notna(avg):
        avg = pd.to_numeric(base.get("avg"), errors="coerce")
    if not pd.notna(max_win):
        max_win = pd.to_numeric(base.get("max_win"), errors="coerce")
    if not pd.notna(max_loss):
        max_loss = pd.to_numeric(base.get("max_loss"), errors="coerce")
    if not pd.notna(stop):
        stop = pd.to_numeric(base.get("stop"), errors="coerce")
    return float(wr) if pd.notna(wr) else float("nan"), float(avg) if pd.notna(avg) else float("nan"), float(max_win) if pd.notna(max_win) else float("nan"), float(max_loss) if pd.notna(max_loss) else float("nan"), float(stop) if pd.notna(stop) else float("nan")


def _latest(paths: Iterable[Path]) -> Path | None:
    cand = [p for p in paths if p.exists() and p.is_file()]
    if not cand:
        return None
    cand.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return cand[0]


def _latest_for_asof(out_dir: Path, pattern: str, asof_date: str) -> Path | None:
    preferred = _latest(out_dir.glob(pattern.format(asof_date=asof_date)))
    if preferred is not None:
        return preferred
    # Avoid invalid glob patterns like '**' when caller pattern already embeds '*'.
    wildcard = pattern.format(asof_date="")
    return _latest(out_dir.glob(wildcard))


def _load_next_earnings_map(tickers: Iterable[str], *, asof_date: str) -> dict[str, dict[str, str | int]]:
    out: dict[str, dict[str, str | int]] = {}
    if psycopg2 is None:
        return out
    uniq = sorted({str(t or "").upper().strip() for t in tickers if str(t or "").strip()})
    if not uniq:
        return out
    table = str(os.getenv("HD_EARNINGS_TABLE", "av_earnings_calendar_daily")).strip() or "av_earnings_calendar_daily"
    try:
        asof_dt = pd.Timestamp(asof_date).date()
    except Exception:
        asof_dt = dt.date.today()
    try:
        conn = psycopg2.connect(
            host=os.environ["PGHOST"],
            port=int(os.environ.get("PGPORT", "5432")),
            dbname=os.environ["PGDATABASE"],
            user=os.environ["PGUSER"],
            password=os.environ["PGPASSWORD"],
        )
    except Exception:
        return out
    try:
        sql = f"""
            SELECT ticker, report_date, time_of_day
              FROM public.{table}
             WHERE is_active = TRUE
               AND ticker = ANY(%s)
               AND report_date >= %s
             ORDER BY ticker ASC, report_date ASC
        """
        with conn.cursor() as cur:
            cur.execute(sql, (uniq, asof_dt))
            rows = cur.fetchall()
    except Exception:
        rows = []
    finally:
        try:
            conn.close()
        except Exception:
            pass
    seen: set[str] = set()
    for tkr, rd, tod in rows:
        t = str(tkr or "").upper().strip()
        if not t or t in seen:
            continue
        try:
            d = pd.Timestamp(rd).date()
            days = int((d - asof_dt).days)
        except Exception:
            continue
        out[t] = {
            "next_earnings_date": str(d),
            "days_to_earnings": days,
            "time_of_day": str(tod or "").strip(),
        }
        seen.add(t)
    return out


def _earnings_note(ticker: object, earnings_map: dict[str, dict[str, str | int]], *, max_days: int = 5) -> str:
    info = earnings_map.get(str(ticker or "").upper().strip(), {})
    if not info:
        return ""
    try:
        d = int(info.get("days_to_earnings"))  # type: ignore[arg-type]
    except Exception:
        return ""
    if d < 0 or d > int(max_days):
        return ""
    date_txt = str(info.get("next_earnings_date", "n/a"))
    tod_txt = str(info.get("time_of_day", "")).strip()
    when = "today" if d == 0 else f"in {d}d"
    tod_suffix = f" ({tod_txt})" if tod_txt else ""
    return f"{when} on {date_txt}{tod_suffix}"


def _load_regime_summary(out_dir: Path, asof_date: str) -> dict[str, str]:
    regime_path = _latest_for_asof(out_dir, "step4_market_regime_{asof_date}*.csv", asof_date)
    if regime_path is None:
        return {}
    try:
        df = pd.read_csv(regime_path)
    except Exception:
        return {}
    if df.empty:
        return {}
    row = df.iloc[0]
    return {
        "asof": str(row.get("asof", "")).strip() or asof_date,
        "regime": str(row.get("regime", "")).strip() or "N/A",
        "regime_score": _fmt_num(row.get("regime_score"), 1),
        "risk_mult": _fmt_num(row.get("risk_mult"), 2),
        "narrative": str(row.get("narrative", "")).strip(),
        "stale_bdays": str(_fmt_int(row.get("stale_bdays"), 0)),
        "source_file": str(regime_path),
    }


def _load_latest_step7_tables(out_dir: Path, asof_date: str, *, source_mode: str = "orders_only") -> pd.DataFrame:
    tables: list[pd.DataFrame] = []
    source_mode = str(source_mode or "orders_only").strip().lower()

    def _normalize_orders_df(d: pd.DataFrame, tier: str, source_file: Path) -> pd.DataFrame:
        z = d.copy()
        if z.empty:
            z = pd.DataFrame(index=pd.RangeIndex(0))

        def _col(name: str, default: object) -> pd.Series:
            if name in z.columns:
                return z[name]
            return pd.Series([default] * len(z), index=z.index)

        if "side" not in z.columns:
            z["side"] = ""
        side_map = {"BUY": "LONG", "SELL_SHORT": "SHORT", "SELL": "SHORT"}
        z["side"] = z["side"].astype(str).str.upper().map(side_map).fillna(z["side"].astype(str).str.upper())
        z["qty"] = pd.to_numeric(_col("qty", 0), errors="coerce").fillna(0).astype(int)
        shares_src = _col("shares", float("nan")) if ("shares" in z.columns) else pd.Series([float("nan")] * len(z), index=z.index)
        z["shares"] = pd.to_numeric(shares_src, errors="coerce")
        z["shares"] = z["shares"].fillna(z["qty"]).astype(int)
        if "order_type" not in z.columns:
            z["order_type"] = ""
        z["order_type"] = z["order_type"].astype(str).str.upper().str.strip()
        z["order_rank"] = pd.to_numeric(_col("order_rank", float("nan")), errors="coerce")

        z["readiness_pass"] = 1
        z["class_priority"] = 0
        z["quality_score"] = float("nan")
        z["rr_final"] = float("nan")
        z["watch_score"] = pd.to_numeric(_col("watch_score", 0.0), errors="coerce").fillna(0.0)
        z["signal_class"] = _col("signal_class", "")
        z["book"] = _col("book", "")
        z["v6_system_id"] = _col("v6_system_id", "")
        z["v6_system_scope"] = _col("v6_system_scope", "")
        z["v6_system_name"] = _col("v6_system_name", "")
        z["v6_version"] = _col("v6_version", "")
        z["is_short_to_long_converted"] = pd.to_numeric(_col("is_short_to_long_converted", 0), errors="coerce").fillna(0).astype(int)
        z["blocked_reason_code"] = ""
        z["target_hold_bdays"] = pd.to_numeric(_col("target_hold_bdays", float("nan")), errors="coerce")
        z["kelly_fraction"] = pd.to_numeric(_col("kelly_fraction", float("nan")), errors="coerce")
        z["alloc_risk_budget_dollars"] = pd.to_numeric(_col("alloc_risk_budget_dollars", float("nan")), errors="coerce")
        z["source_tier"] = tier
        z["source_file"] = str(source_file)
        return z

    if source_mode == "auto":
        for tier in ("T1", "T2"):
            trade = _latest_for_asof(out_dir, f"step7_trade_sheet*{{asof_date}}_{tier}.csv", asof_date)
            if trade is None:
                continue
            try:
                d = pd.read_csv(trade)
            except Exception:
                continue
            if d.empty:
                continue
            d["source_tier"] = tier
            d["source_file"] = str(trade)
            tables.append(d)

    if (source_mode == "orders_only") or (not tables):
        tables = []
        for tier in ("T1", "T2"):
            orders = _latest_for_asof(out_dir, f"step7_orders*{{asof_date}}_{tier}.csv", asof_date)
            if orders is None:
                continue
            try:
                d = pd.read_csv(orders)
            except Exception:
                continue
            if d.empty:
                continue
            tables.append(_normalize_orders_df(d, tier, orders))

    if not tables:
        return pd.DataFrame()

    df = pd.concat(tables, ignore_index=True)
    for c in [
        "readiness_pass",
        "shares",
        "class_priority",
        "quality_score",
        "rr_final",
        "entry_price",
        "stop_price",
        "tp2",
        "watch_score",
        "target_hold_bdays",
        "kelly_fraction",
        "alloc_risk_budget_dollars",
        "notional",
        "qty",
        "order_rank",
        "v6_stop_loss_pct",
        "v6_wr_prior",
        "v6_avg_5d",
        "v6_max_win_5d",
        "v6_max_loss_5d",
        "is_short_to_long_converted",
    ]:
        df[c] = pd.to_numeric(df.get(c), errors="coerce")

    for col in [
        "ticker",
        "side",
        "signal_class",
        "book",
        "v6_system_id",
        "v6_system_scope",
        "v6_system_name",
        "v6_version",
        "blocked_reason_code",
        "order_type",
    ]:
        if col not in df.columns:
            df[col] = ""

    df["ticker"] = df["ticker"].astype(str).str.upper().str.strip()
    df["side"] = df["side"].astype(str).str.upper().str.strip()
    df["signal_class"] = df["signal_class"].astype(str).str.upper().str.strip()
    df["book"] = df["book"].astype(str).str.upper().str.strip()
    df["v6_system_id"] = df["v6_system_id"].astype(str).str.upper().str.strip()
    df["v6_system_scope"] = df["v6_system_scope"].astype(str).str.upper().str.strip()
    df["v6_system_name"] = df["v6_system_name"].astype(str).str.strip()
    df["v6_version"] = df["v6_version"].astype(str).str.strip()
    df["is_short_to_long_converted"] = pd.to_numeric(df.get("is_short_to_long_converted"), errors="coerce").fillna(0).astype(int)
    df["blocked_reason_code"] = df["blocked_reason_code"].astype(str).str.strip()

    # Keep best candidate when the same ticker/side appears in both T1 and T2.
    if source_mode == "orders_only":
        df = df.sort_values(
            ["readiness_pass", "order_rank", "shares", "watch_score"],
            ascending=[False, True, False, False],
            kind="mergesort",
        )
    else:
        df = df.sort_values(
            ["readiness_pass", "shares", "class_priority", "rr_final", "quality_score", "watch_score"],
            ascending=[False, False, False, False, False, False],
            kind="mergesort",
        )
    df = df.drop_duplicates(subset=["ticker", "side"], keep="first").copy()
    return df


def _render_text(asof_date: str, allowed: pd.DataFrame, slippage_blocked: pd.DataFrame, regime: dict[str, str], earnings_map: dict[str, dict[str, str | int]]) -> str:
    lines = []
    lines.append(f"HoneyDew Core Orders Report ({asof_date})")
    lines.append("")
    if regime:
        lines.append(
            "Market Regime: "
            f"{regime.get('regime', 'N/A')} "
            f"(Score {regime.get('regime_score', 'n/a')}, Risk Mult {regime.get('risk_mult', 'n/a')}, "
            f"AsOf {regime.get('asof', asof_date)}, Stale {regime.get('stale_bdays', '0')}d)"
        )
        narrative = str(regime.get("narrative", "")).strip()
        if narrative:
            lines.append(f"Regime Narrative: {narrative}")
        lines.append("")
    lines.append(f"Allowed orders: {len(allowed)}")
    lines.append(f"Slippage-blocked signals: {len(slippage_blocked)}")
    lines.append("")

    if not allowed.empty:
        lines.append("Allowed Orders:")
        show = allowed.sort_values(
            ["class_priority", "rr_final", "quality_score", "watch_score"],
            ascending=[False, False, False, False],
            kind="mergesort",
        )
        for i, (_, r) in enumerate(show.iterrows(), 1):
            wr, avg, max_win, max_loss, stop = _resolve_system_stats(r)
            ver = _v6_version_label(r.get("v6_version", ""), r.get("v6_system_id", ""))
            conv = _conversion_label(r)
            earn = _earnings_note(r.get("ticker", ""), earnings_map)
            qty = _fmt_int(r.get("qty", r.get("shares")))
            otype = str(r.get("order_type", "")).upper().strip() or "n/a"
            orank = _fmt_int(r.get("order_rank"), 0)
            earn_seg = f" | Earnings={earn}" if earn else ""
            lines.append(
                f"{i}. {r.get('ticker','')} {r.get('side','')} | {r.get('signal_class','')} ({r.get('book','')}) | "
                f"SYS={r.get('v6_system_id','')} Ver={ver} Conv={conv} | "
                f"WR={_fmt_pct(wr, 1)} Avg={_fmt_pct_signed(avg, 1)} MaxW={_fmt_pct_signed(max_win, 1)} MaxL={_fmt_pct_signed(max_loss, 1)} Stop={_fmt_pct(stop, 1)} | "
                f"Q={_fmt_num(r.get('quality_score'))} RR={_fmt_num(r.get('rr_final'))} | "
                f"Order={otype} Rank={orank} Qty={qty} | "
                f"Entry={_fmt_num(r.get('entry_price'))} Stop={_fmt_num(r.get('stop_price'))} TP2={_fmt_num(r.get('tp2'))} | "
                f"Shares={_fmt_int(r.get('shares'))} Hold={_fmt_int(r.get('target_hold_bdays'))}d | "
                f"Kelly={_fmt_pct(r.get('kelly_fraction'))} Risk=${_fmt_usd(r.get('alloc_risk_budget_dollars'))}{earn_seg}"
            )
        lines.append("")
    else:
        lines.append("Allowed Orders: None")
        lines.append("")

    if not slippage_blocked.empty:
        lines.append("Slippage-Cap Blocked Signals (top by class/score):")
        show = slippage_blocked.sort_values(
            ["class_priority", "quality_score", "watch_score"],
            ascending=[False, False, False],
            kind="mergesort",
        ).head(5)
        for i, (_, r) in enumerate(show.iterrows(), 1):
            wr, avg, max_win, max_loss, stop = _resolve_system_stats(r)
            ver = _v6_version_label(r.get("v6_version", ""), r.get("v6_system_id", ""))
            conv = _conversion_label(r)
            earn = _earnings_note(r.get("ticker", ""), earnings_map)
            earn_seg = f" | Earnings={earn}" if earn else ""
            lines.append(
                f"{i}. {r.get('ticker','')} {r.get('side','')} | {r.get('signal_class','')} ({r.get('book','')}) | "
                f"SYS={r.get('v6_system_id','')} Ver={ver} Conv={conv} | "
                f"WR={_fmt_pct(wr, 1)} Avg={_fmt_pct_signed(avg, 1)} MaxW={_fmt_pct_signed(max_win, 1)} MaxL={_fmt_pct_signed(max_loss, 1)} Stop={_fmt_pct(stop, 1)} | "
                f"reason={r.get('blocked_reason_code','')} | Q={_fmt_num(r.get('quality_score'))} RR={_fmt_num(r.get('rr_final'))} "
                f"Shares={_fmt_int(r.get('shares'))}{earn_seg}"
            )
        lines.append("")
        rc = slippage_blocked["blocked_reason_code"].fillna("").astype(str).str.strip()
        rc = rc[rc != ""]
        if len(rc) > 0:
            lines.append("Blocked Reason Breakdown:")
            for k, v in rc.value_counts().items():
                lines.append(f"- {k}: {int(v)}")
    return "\n".join(lines)


def _badge(side: str) -> str:
    s = str(side).upper().strip()
    if s == "LONG":
        return "<span style='display:inline-block;padding:2px 8px;border-radius:999px;background:#e7f7ed;color:#0b6b2a;font-weight:700;font-size:11px;'>LONG</span>"
    if s == "SHORT":
        return "<span style='display:inline-block;padding:2px 8px;border-radius:999px;background:#fdecec;color:#8a1020;font-weight:700;font-size:11px;'>SHORT</span>"
    return f"<span style='display:inline-block;padding:2px 8px;border-radius:999px;background:#f2f2f2;color:#333;font-weight:700;font-size:11px;'>{html.escape(s)}</span>"


def _render_html(asof_date: str, allowed: pd.DataFrame, slippage_blocked: pd.DataFrame, regime: dict[str, str], earnings_map: dict[str, dict[str, str | int]]) -> str:
    out: list[str] = []
    out.append("<html><head><meta charset='utf-8'>")
    out.append("<meta name='viewport' content='width=device-width, initial-scale=1.0'>")
    out.append("</head><body style='margin:0;padding:0;background-color:#fdf9f0;background-image:linear-gradient(135deg, #fdf9f0 0%, #fdf9f0 55%, #f5f6ff 75%, #e3eeff 100%), repeating-linear-gradient(0deg, rgba(140,170,220,0.20) 0px, rgba(140,170,220,0.20) 1px, rgba(253,249,240,0) 1px, rgba(253,249,240,0) 20px), repeating-linear-gradient(90deg, rgba(140,170,220,0.18) 0px, rgba(140,170,220,0.18) 1px, rgba(253,249,240,0) 1px, rgba(253,249,240,0) 20px);'>")
    out.append("<div style='padding:18px;'>")
    out.append("<div style='max-width:900px;margin:0 auto;font-family:Helvetica,Arial,sans-serif;font-size:12px;line-height:1.35;color:#111;'>")

    out.append("<section style='background:#ffffff;border:1px solid #e1e7f2;border-radius:14px;padding:14px 16px;margin-bottom:14px;box-shadow:0 1px 6px rgba(16,24,40,0.04);'>")
    out.append("<h2 style='margin:0 0 8px 0;font-size:13px;letter-spacing:0.2px;font-weight:800;'>HoneyDew Core Orders Report</h2>")
    out.append(f"<div style='color:#334155;'>Date: <b>{html.escape(asof_date)}</b></div>")
    out.append(
        f"<div style='margin-top:6px;color:#334155;'>Allowed Orders: <b>{len(allowed)}</b> | "
        f"Slippage Blocks: <b>{len(slippage_blocked)}</b></div>"
    )
    out.append("</section>")

    if regime:
        out.append("<section style='background:#ffffff;border:1px solid #e1e7f2;border-radius:14px;padding:14px 16px;margin-bottom:14px;box-shadow:0 1px 6px rgba(16,24,40,0.04);'>")
        out.append("<h2 style='margin:0 0 10px 0;font-size:13px;font-weight:800;'>Market Regime</h2>")
        out.append(
            "<div style='color:#334155;'>"
            f"Regime: <b>{html.escape(str(regime.get('regime', 'N/A')))}</b> | "
            f"Score: <b>{html.escape(str(regime.get('regime_score', 'n/a')))}</b> | "
            f"Risk Mult: <b>{html.escape(str(regime.get('risk_mult', 'n/a')))}</b> | "
            f"AsOf: <b>{html.escape(str(regime.get('asof', asof_date)))}</b> | "
            f"Stale: <b>{html.escape(str(regime.get('stale_bdays', '0')))}d</b>"
            "</div>"
        )
        narrative = str(regime.get("narrative", "")).strip()
        if narrative:
            out.append(f"<div style='margin-top:8px;color:#111;'>{html.escape(narrative)}</div>")
        out.append("</section>")

    # Allowed orders
    out.append("<section style='background:#ffffff;border:1px solid #e1e7f2;border-radius:14px;padding:14px 16px;margin-bottom:14px;box-shadow:0 1px 6px rgba(16,24,40,0.04);'>")
    out.append("<h2 style='margin:0 0 10px 0;font-size:13px;font-weight:800;'>Allowed Orders</h2>")
    if allowed.empty:
        out.append("<div>None.</div>")
    else:
        show = allowed.sort_values(
            ["class_priority", "rr_final", "quality_score", "watch_score"],
            ascending=[False, False, False, False],
            kind="mergesort",
        )
        for _, r in show.iterrows():
            wr, avg, max_win, max_loss, stop = _resolve_system_stats(r)
            ver = _v6_version_label(r.get("v6_version", ""), r.get("v6_system_id", ""))
            conv = _conversion_label(r)
            earn = _earnings_note(r.get("ticker", ""), earnings_map)
            qty = _fmt_int(r.get("qty", r.get("shares")))
            otype = str(r.get("order_type", "")).upper().strip() or "n/a"
            orank = _fmt_int(r.get("order_rank"), 0)
            out.append("<div style='background:#ffffff;border:1px solid #e6e6e6;border-radius:10px;padding:10px;margin:8px 0;'>")
            out.append("<div style='display:flex;align-items:center;gap:8px;flex-wrap:wrap;'>")
            out.append(f"<div style='font-weight:900;'><b>{html.escape(str(r.get('ticker','')))}</b></div>")
            out.append(_badge(str(r.get("side", ""))))
            out.append(f"<div style='color:#334155;'>Class: <b>{html.escape(str(r.get('signal_class','')))}</b> | Book: <b>{html.escape(str(r.get('book','')))}</b></div>")
            out.append("</div>")
            out.append(
                "<div style='margin-top:4px;color:#334155;'>"
                f"System: <b>{html.escape(str(r.get('v6_system_id','')))}</b> "
                f"| Ver: <b>{html.escape(ver)}</b> | Conv: <b>{html.escape(conv)}</b> | "
                f"WR: <b>{_fmt_pct(wr, 1)}</b> | Avg: <b>{_fmt_pct_signed(avg, 1)}</b> | "
                f"MaxW: <b>{_fmt_pct_signed(max_win, 1)}</b> | MaxL: <b>{_fmt_pct_signed(max_loss, 1)}</b> | "
                f"Stop: <b>{_fmt_pct(stop, 1)}</b>"
                "</div>"
            )
            out.append(
                "<div style='margin-top:6px;color:#111;'>"
                f"Q={_fmt_num(r.get('quality_score'))}, RR={_fmt_num(r.get('rr_final'))}, "
                f"OrderType={html.escape(otype)}, OrderRank={orank}, Qty={qty}, "
                f"Entry={_fmt_num(r.get('entry_price'))}, Stop={_fmt_num(r.get('stop_price'))}, TP2={_fmt_num(r.get('tp2'))}, "
                f"Shares={_fmt_int(r.get('shares'))}, Hold={_fmt_int(r.get('target_hold_bdays'))}d, "
                f"Kelly={_fmt_pct(r.get('kelly_fraction'))}, Risk=${_fmt_usd(r.get('alloc_risk_budget_dollars'))}"
                "</div>"
            )
            if earn:
                out.append(f"<div style='margin-top:4px;color:#8a1020;'><b>Earnings:</b> {html.escape(earn)}</div>")
            out.append("</div>")
    out.append("</section>")

    # Slippage-cap blocked signals only.
    if not slippage_blocked.empty:
        out.append("<section style='background:#ffffff;border:1px solid #e1e7f2;border-radius:14px;padding:14px 16px;margin-bottom:14px;box-shadow:0 1px 6px rgba(16,24,40,0.04);'>")
        out.append("<h2 style='margin:0 0 10px 0;font-size:13px;font-weight:800;'>Slippage-Cap Blocked Signals</h2>")
        show = slippage_blocked.sort_values(
            ["class_priority", "quality_score", "watch_score"],
            ascending=[False, False, False],
            kind="mergesort",
        ).head(5)
        out.append("<div style='overflow-x:auto;'>")
        out.append("<table style='border-collapse:collapse;width:100%;font-size:12px;'>")
        out.append("<thead><tr>")
        for h in ["Ticker", "Side", "Class", "Book", "System", "Ver", "Conv", "WR", "Avg", "MaxW", "MaxL", "Stop", "Reason", "Q", "RR", "Shares", "Earnings<=5d"]:
            out.append(f"<th style='text-align:left;border-bottom:1px solid #e5e7eb;padding:6px 4px;color:#334155;'>{h}</th>")
        out.append("</tr></thead><tbody>")
        for _, r in show.iterrows():
            wr, avg, max_win, max_loss, stop = _resolve_system_stats(r)
            ver = _v6_version_label(r.get("v6_version", ""), r.get("v6_system_id", ""))
            conv = _conversion_label(r)
            earn = _earnings_note(r.get("ticker", ""), earnings_map)
            out.append("<tr>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{html.escape(str(r.get('ticker','')))}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{html.escape(str(r.get('side','')))}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{html.escape(str(r.get('signal_class','')))}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{html.escape(str(r.get('book','')))}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{html.escape(str(r.get('v6_system_id','')))}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{html.escape(ver)}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{html.escape(conv)}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{_fmt_pct(wr, 1)}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{_fmt_pct_signed(avg, 1)}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{_fmt_pct_signed(max_win, 1)}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{_fmt_pct_signed(max_loss, 1)}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{_fmt_pct(stop, 1)}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{html.escape(str(r.get('blocked_reason_code','')))}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{_fmt_num(r.get('quality_score'))}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{_fmt_num(r.get('rr_final'))}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{_fmt_int(r.get('shares'))}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{html.escape(earn)}</td>")
            out.append("</tr>")
        out.append("</tbody></table></div>")

        rc = slippage_blocked["blocked_reason_code"].fillna("").astype(str).str.strip()
        rc = rc[rc != ""]
        if len(rc) > 0:
            out.append("<div style='margin-top:10px;color:#334155;'><b>Blocked Reason Breakdown</b></div>")
            out.append("<ul style='margin:6px 0 0 18px;padding:0;'>")
            for k, v in rc.value_counts().items():
                out.append(f"<li>{html.escape(str(k))}: <b>{int(v)}</b></li>")
            out.append("</ul>")
        out.append("</section>")

    out.append("</div></div></body></html>")
    return "".join(out)


def send_email(subject: str, text_body: str, html_body: str) -> None:
    smtp_host = os.getenv("REPORT_SMTP_HOST", "").strip()
    smtp_port = int(os.getenv("REPORT_SMTP_PORT", "587").strip() or "587")
    smtp_user = os.getenv("REPORT_SMTP_USER", "").strip()
    smtp_pass = os.getenv("REPORT_SMTP_PASS", "").strip()
    smtp_from = os.getenv("REPORT_SMTP_FROM", "").strip() or smtp_user
    smtp_ssl = str(os.getenv("REPORT_SMTP_SSL", "")).strip().lower() in {"1", "true", "yes"}
    recipient = (
        os.getenv("HONEYDEW_CORE_REPORT_TO_EMAIL", "").strip()
        or os.getenv("REPORT_TO_EMAIL", "").strip()
        or "bhim.mishra365@gmail.com"
    )

    if not smtp_host or not smtp_user or not smtp_pass or not smtp_from:
        raise RuntimeError("SMTP settings missing. Set REPORT_SMTP_HOST/PORT/USER/PASS/FROM.")

    msg = MIMEMultipart("alternative")
    msg["From"] = smtp_from
    msg["To"] = recipient
    msg["Date"] = formatdate(localtime=True)
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid("honeydew-core-report")

    msg.attach(MIMEText(text_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    server = None
    try:
        if smtp_ssl:
            server = smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=20)
        else:
            server = smtplib.SMTP(smtp_host, smtp_port, timeout=20)
            server.ehlo()
            server.starttls()
        server.login(smtp_user, smtp_pass)
        server.sendmail(smtp_from, [recipient], msg.as_string())
    finally:
        if server is not None:
            try:
                server.quit()
            except Exception:
                pass


def main() -> int:
    ap = argparse.ArgumentParser(description="Send HoneyDew core nightly orders+blocked email report.")
    ap.add_argument("--out-dir", default="HoneyDew/data/outputs/core", help="Directory containing step7_trade_sheet/step7_orders CSVs.")
    ap.add_argument("--asof-date", default="", help="Report date (YYYY-MM-DD). Default: today.")
    ap.add_argument("--report-label", default="HoneyDew Core", help="Label used in email subject (e.g., 'HoneyDew Legacy Core').")
    ap.add_argument("--source-mode", default="orders_only", choices=["orders_only", "auto"], help="Data source for report rows: orders_only (default) or auto (trade_sheet preferred).")
    ap.add_argument("--dry-run", action="store_true", help="Render report but do not send email.")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    load_env()

    out_dir = Path(args.out_dir).expanduser().resolve()
    asof_date = str(args.asof_date).strip() or dt.date.today().isoformat()
    report_label = str(args.report_label).strip() or "HoneyDew Core"
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", asof_date):
        asof_date = dt.date.today().isoformat()

    regime = _load_regime_summary(out_dir, asof_date)
    df = _load_latest_step7_tables(out_dir, asof_date, source_mode=str(args.source_mode))
    if df.empty:
        if args.verbose:
            print(f"[core-report] no Step7 trade/order rows found in {out_dir}")
        return 0

    allowed = df[(df["readiness_pass"].fillna(0).astype(int) == 1) & (df["shares"].fillna(0).astype(int) > 0)].copy()
    blocked_all = df[~df.index.isin(allowed.index)].copy()
    slippage_mask = blocked_all["blocked_reason_code"].fillna("").astype(str).str.strip().str.contains("slippage_cap", case=False, na=False)
    slippage_blocked = blocked_all[slippage_mask].copy()
    earnings_map = _load_next_earnings_map(df.get("ticker", pd.Series(dtype="object")).astype(str).tolist(), asof_date=asof_date)

    txt = _render_text(asof_date=asof_date, allowed=allowed, slippage_blocked=slippage_blocked, regime=regime, earnings_map=earnings_map)
    html_body = _render_html(asof_date=asof_date, allowed=allowed, slippage_blocked=slippage_blocked, regime=regime, earnings_map=earnings_map)

    subject = f"{asof_date} | {report_label} Orders | Allowed {len(allowed)} | Slippage Blocked {len(slippage_blocked)}"
    if args.dry_run:
        if args.verbose:
            print(f"[core-report] dry-run subject: {subject}")
            print(txt[:2000])
        return 0

    send_email(subject=subject, text_body=txt, html_body=html_body)
    if args.verbose:
        print(f"[core-report] sent: {subject}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
