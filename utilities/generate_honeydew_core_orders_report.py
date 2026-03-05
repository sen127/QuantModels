#!/usr/bin/env python3
"""HoneyDew Core Orders Report (nightly).

Sends one HTML+text email summarizing:
- allowed executable orders,
- top blocked (hard-block) signals from V5 gate,
- top cooldown signals from V5 gate.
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

# Project Root Setup
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from utilities.env_loader import load_env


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


def _latest(paths: Iterable[Path]) -> Path | None:
    cand = [p for p in paths if p.exists() and p.is_file()]
    if not cand:
        return None
    cand.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return cand[0]


def _load_latest_step7_tables(out_dir: Path) -> pd.DataFrame:
    tables: list[pd.DataFrame] = []
    for tier in ("T1", "T2"):
        trade = _latest(out_dir.glob(f"step7_trade_sheet_*_{tier}.csv"))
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
    ]:
        df[c] = pd.to_numeric(df.get(c), errors="coerce")

    df["ticker"] = df.get("ticker", "").astype(str).str.upper().str.strip()
    df["side"] = df.get("side", "").astype(str).str.upper().str.strip()
    df["signal_class"] = df.get("signal_class", "").astype(str).str.upper().str.strip()
    df["book"] = df.get("book", "").astype(str).str.upper().str.strip()
    df["blocked_reason_code"] = df.get("blocked_reason_code", "").astype(str).str.strip()

    # Keep best candidate when the same ticker/side appears in both T1 and T2.
    df = df.sort_values(
        ["readiness_pass", "shares", "class_priority", "rr_final", "quality_score", "watch_score"],
        ascending=[False, False, False, False, False, False],
        kind="mergesort",
    )
    df = df.drop_duplicates(subset=["ticker", "side"], keep="first").copy()
    return df


def _load_latest_v5_blocked_tables(out_dir: Path) -> pd.DataFrame:
    tables: list[pd.DataFrame] = []
    for tier in ("T1", "T2"):
        blocked = _latest(out_dir.glob(f"step5_entry_*_{tier}_v5_blocked.csv"))
        if blocked is None:
            continue
        try:
            d = pd.read_csv(blocked)
        except Exception:
            continue
        if d.empty:
            continue
        d["source_tier"] = tier
        d["source_file"] = str(blocked)
        tables.append(d)

    if not tables:
        return pd.DataFrame()

    df = pd.concat(tables, ignore_index=True)
    for c in ["class_priority", "quality_score", "watch_score", "rr_final", "rr_expected", "shares"]:
        df[c] = pd.to_numeric(df.get(c), errors="coerce")
    df["ticker"] = df.get("ticker", "").astype(str).str.upper().str.strip()
    df["side"] = (
        df.get("v5_direction", df.get("side", df.get("entry_direction", "")))
        .astype(str)
        .str.upper()
        .str.strip()
    )
    df["signal_class"] = df.get("signal_class", "").astype(str).str.upper().str.strip()
    df["book"] = df.get("book", "").astype(str).str.upper().str.strip()
    df["track"] = df.get("v5_track", "").astype(str).str.upper().str.strip()
    df["block_reason"] = (
        df.get("v5_block_reason", df.get("blocked_reason_code", ""))
        .astype(str)
        .str.strip()
    )
    return df


def _pick_top(df: pd.DataFrame, n: int = 5) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=getattr(df, "columns", []))
    out = df.copy()
    out = out.sort_values(
        ["class_priority", "quality_score", "watch_score", "rr_final", "rr_expected"],
        ascending=[False, False, False, False, False],
        kind="mergesort",
    )
    return out.head(int(max(0, n))).copy()


def _split_v5_blocked(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    if df is None or df.empty:
        return pd.DataFrame(), pd.DataFrame()
    out = df.copy()
    rs = out["block_reason"].fillna("").astype(str).str.lower().str.strip()
    cooldown = out[rs.str.contains("cooldown", regex=False)].copy()
    blocked = out[~rs.str.contains("cooldown", regex=False)].copy()
    return blocked, cooldown


def _render_text(asof_date: str, allowed: pd.DataFrame, blocked: pd.DataFrame, cooldown: pd.DataFrame) -> str:
    lines = []
    lines.append(f"HoneyDew Core Orders Report ({asof_date})")
    lines.append("")
    lines.append(f"Allowed orders: {len(allowed)}")
    lines.append(f"Blocked (hard): {len(blocked)}")
    lines.append(f"Cooldown: {len(cooldown)}")
    lines.append("")

    if not allowed.empty:
        lines.append("Allowed Orders:")
        show = allowed.sort_values(
            ["class_priority", "rr_final", "quality_score", "watch_score"],
            ascending=[False, False, False, False],
            kind="mergesort",
        )
        for i, (_, r) in enumerate(show.iterrows(), 1):
            lines.append(
                f"{i}. {r.get('ticker','')} {r.get('side','')} | {r.get('signal_class','')} ({r.get('book','')}) | "
                f"Q={_fmt_num(r.get('quality_score'))} RR={_fmt_num(r.get('rr_final'))} | "
                f"Entry={_fmt_num(r.get('entry_price'))} Stop={_fmt_num(r.get('stop_price'))} TP2={_fmt_num(r.get('tp2'))} | "
                f"Shares={int(r.get('shares') or 0)} Hold={int(r.get('target_hold_bdays') or 0)}d | "
                f"Kelly={_fmt_pct(r.get('kelly_fraction'))} Risk=${_fmt_usd(r.get('alloc_risk_budget_dollars'))}"
            )
        lines.append("")
    else:
        lines.append("Allowed Orders: None")
        lines.append("")

    top_blocked = _pick_top(blocked, n=5)
    top_cooldown = _pick_top(cooldown, n=5)

    if not top_blocked.empty:
        lines.append("Top 5 Blocked (hard-block):")
        for i, (_, r) in enumerate(top_blocked.iterrows(), 1):
            lines.append(
                f"{i}. {r.get('ticker','')} {r.get('side','')} | {r.get('signal_class','')} ({r.get('book','')}) | "
                f"reason={r.get('block_reason','')} track={r.get('track','')} | "
                f"Q={_fmt_num(r.get('quality_score'))} RR={_fmt_num(r.get('rr_final'))} W={_fmt_num(r.get('watch_score'))}"
            )
        lines.append("")
    else:
        lines.append("Top 5 Blocked (hard-block): None")
        lines.append("")

    if not top_cooldown.empty:
        lines.append("Top 5 Cooldown:")
        for i, (_, r) in enumerate(top_cooldown.iterrows(), 1):
            lines.append(
                f"{i}. {r.get('ticker','')} {r.get('side','')} | {r.get('signal_class','')} ({r.get('book','')}) | "
                f"reason={r.get('block_reason','')} track={r.get('track','')} | "
                f"Q={_fmt_num(r.get('quality_score'))} RR={_fmt_num(r.get('rr_final'))} W={_fmt_num(r.get('watch_score'))}"
            )
        lines.append("")
    else:
        lines.append("Top 5 Cooldown: None")
        lines.append("")

    if not blocked.empty:
        rc = blocked["block_reason"].fillna("").astype(str).str.strip()
        rc = rc[rc != ""]
        if len(rc) > 0:
            lines.append("Blocked Reason Breakdown:")
            for k, v in rc.value_counts().items():
                lines.append(f"- {k}: {int(v)}")
    if not cooldown.empty:
        rc = cooldown["block_reason"].fillna("").astype(str).str.strip()
        rc = rc[rc != ""]
        if len(rc) > 0:
            lines.append("Cooldown Reason Breakdown:")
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


def _render_html(asof_date: str, allowed: pd.DataFrame, blocked: pd.DataFrame, cooldown: pd.DataFrame) -> str:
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
        f"Blocked (hard): <b>{len(blocked)}</b> | Cooldown: <b>{len(cooldown)}</b></div>"
    )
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
            out.append("<div style='background:#ffffff;border:1px solid #e6e6e6;border-radius:10px;padding:10px;margin:8px 0;'>")
            out.append("<div style='display:flex;align-items:center;gap:8px;flex-wrap:wrap;'>")
            out.append(f"<div style='font-weight:900;'><b>{html.escape(str(r.get('ticker','')))}</b></div>")
            out.append(_badge(str(r.get("side", ""))))
            out.append(f"<div style='color:#334155;'>Class: <b>{html.escape(str(r.get('signal_class','')))}</b> | Book: <b>{html.escape(str(r.get('book','')))}</b></div>")
            out.append("</div>")
            out.append(
                "<div style='margin-top:6px;color:#111;'>"
                f"Q={_fmt_num(r.get('quality_score'))}, RR={_fmt_num(r.get('rr_final'))}, "
                f"Entry={_fmt_num(r.get('entry_price'))}, Stop={_fmt_num(r.get('stop_price'))}, TP2={_fmt_num(r.get('tp2'))}, "
                f"Shares={int(r.get('shares') or 0)}, Hold={int(r.get('target_hold_bdays') or 0)}d, "
                f"Kelly={_fmt_pct(r.get('kelly_fraction'))}, Risk=${_fmt_usd(r.get('alloc_risk_budget_dollars'))}"
                "</div>"
            )
            out.append("</div>")
    out.append("</section>")

    # Top 5 blocked signals
    top_blocked = _pick_top(blocked, n=5)
    out.append("<section style='background:#ffffff;border:1px solid #e1e7f2;border-radius:14px;padding:14px 16px;margin-bottom:14px;box-shadow:0 1px 6px rgba(16,24,40,0.04);'>")
    out.append("<h2 style='margin:0 0 10px 0;font-size:13px;font-weight:800;'>Top 5 Blocked (Hard)</h2>")
    if top_blocked.empty:
        out.append("<div>None.</div>")
    else:
        out.append("<div style='overflow-x:auto;'>")
        out.append("<table style='border-collapse:collapse;width:100%;font-size:12px;'>")
        out.append("<thead><tr>")
        for h in ["Ticker", "Side", "Class", "Book", "Track", "Reason", "Q", "RR", "Watch"]:
            out.append(f"<th style='text-align:left;border-bottom:1px solid #e5e7eb;padding:6px 4px;color:#334155;'>{h}</th>")
        out.append("</tr></thead><tbody>")
        for _, r in top_blocked.iterrows():
            out.append("<tr>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{html.escape(str(r.get('ticker','')))}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{html.escape(str(r.get('side','')))}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{html.escape(str(r.get('signal_class','')))}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{html.escape(str(r.get('book','')))}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{html.escape(str(r.get('track','')))}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{html.escape(str(r.get('block_reason','')))}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{_fmt_num(r.get('quality_score'))}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{_fmt_num(r.get('rr_final'))}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{_fmt_num(r.get('watch_score'))}</td>")
            out.append("</tr>")
        out.append("</tbody></table></div>")
    out.append("</section>")

    # Top 5 cooldown signals
    top_cooldown = _pick_top(cooldown, n=5)
    out.append("<section style='background:#ffffff;border:1px solid #e1e7f2;border-radius:14px;padding:14px 16px;margin-bottom:14px;box-shadow:0 1px 6px rgba(16,24,40,0.04);'>")
    out.append("<h2 style='margin:0 0 10px 0;font-size:13px;font-weight:800;'>Top 5 Cooldown</h2>")
    if top_cooldown.empty:
        out.append("<div>None.</div>")
    else:
        out.append("<div style='overflow-x:auto;'>")
        out.append("<table style='border-collapse:collapse;width:100%;font-size:12px;'>")
        out.append("<thead><tr>")
        for h in ["Ticker", "Side", "Class", "Book", "Track", "Reason", "Q", "RR", "Watch"]:
            out.append(f"<th style='text-align:left;border-bottom:1px solid #e5e7eb;padding:6px 4px;color:#334155;'>{h}</th>")
        out.append("</tr></thead><tbody>")
        for _, r in top_cooldown.iterrows():
            out.append("<tr>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{html.escape(str(r.get('ticker','')))}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{html.escape(str(r.get('side','')))}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{html.escape(str(r.get('signal_class','')))}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{html.escape(str(r.get('book','')))}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{html.escape(str(r.get('track','')))}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{html.escape(str(r.get('block_reason','')))}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{_fmt_num(r.get('quality_score'))}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{_fmt_num(r.get('rr_final'))}</td>")
            out.append(f"<td style='padding:6px 4px;border-bottom:1px solid #f1f5f9;'>{_fmt_num(r.get('watch_score'))}</td>")
            out.append("</tr>")
        out.append("</tbody></table></div>")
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
    ap.add_argument("--dry-run", action="store_true", help="Render report but do not send email.")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    load_env()

    out_dir = Path(args.out_dir).expanduser().resolve()
    asof_date = str(args.asof_date).strip() or dt.date.today().isoformat()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", asof_date):
        asof_date = dt.date.today().isoformat()

    trade_df = _load_latest_step7_tables(out_dir)
    v5_blocked_df = _load_latest_v5_blocked_tables(out_dir)
    if trade_df.empty and v5_blocked_df.empty:
        if args.verbose:
            print(f"[core-report] no Step7/V5 files found in {out_dir}")
        return 0

    allowed = pd.DataFrame()
    if not trade_df.empty:
        allowed = trade_df[(trade_df["shares"].fillna(0).astype(int) > 0)].copy()

    if not v5_blocked_df.empty:
        blocked, cooldown = _split_v5_blocked(v5_blocked_df)
    else:
        blocked = pd.DataFrame()
        cooldown = pd.DataFrame()

    txt = _render_text(asof_date=asof_date, allowed=allowed, blocked=blocked, cooldown=cooldown)
    html_body = _render_html(asof_date=asof_date, allowed=allowed, blocked=blocked, cooldown=cooldown)

    subject = (
        f"{asof_date} | HoneyDew Core Orders | Allowed {len(allowed)} | "
        f"Blocked {len(blocked)} | Cooldown {len(cooldown)}"
    )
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
