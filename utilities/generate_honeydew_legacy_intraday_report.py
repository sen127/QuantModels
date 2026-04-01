#!/usr/bin/env python3
"""Send Legacy Step7c intraday email report.

Reads Legacy Step7c live state files and sends a concise intraday email:
- Active positions
- Watchlist candidates
- Recent exits
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formatdate, make_msgid
from pathlib import Path
from typing import Dict, List

import pandas as pd


def _safe_read_csv(path: Path) -> pd.DataFrame:
    if not path.exists() or path.stat().st_size == 0:
        return pd.DataFrame()
    try:
        return pd.read_csv(path)
    except Exception:
        return pd.DataFrame()


def _fmt_float(x, digits: int = 2, default: str = "n/a") -> str:
    try:
        v = float(pd.to_numeric(x, errors="coerce"))
        if pd.isna(v):
            return default
        return f"{v:.{digits}f}"
    except Exception:
        return default


def _fmt_int(x, default: str = "0") -> str:
    try:
        v = int(pd.to_numeric(x, errors="coerce"))
        return str(v)
    except Exception:
        return default


def _side_badge(side: str) -> str:
    s = str(side).upper().strip()
    if s == "LONG":
        return '<span style="font-weight:700;color:#0B7A3E;">LONG</span>'
    if s == "SHORT":
        return '<span style="font-weight:700;color:#B42318;">SHORT</span>'
    return html.escape(s or "n/a")


def _table_html(title: str, headers: List[str], rows: List[List[str]]) -> str:
    if not rows:
        return (
            f"<h3 style='margin:14px 0 6px 0;'>{html.escape(title)}</h3>"
            "<div style='color:#667085;'>No rows</div>"
        )
    head = "".join(
        [
            f"<th style='text-align:left;padding:8px;border-bottom:1px solid #EAECF0;background:#F9FAFB;'>{html.escape(h)}</th>"
            for h in headers
        ]
    )
    body_rows = []
    for r in rows:
        tds = "".join([f"<td style='padding:8px;border-bottom:1px solid #EAECF0;'>{c}</td>" for c in r])
        body_rows.append(f"<tr>{tds}</tr>")
    body = "".join(body_rows)
    return (
        f"<h3 style='margin:14px 0 6px 0;'>{html.escape(title)}</h3>"
        "<table style='border-collapse:collapse;width:100%;font-size:13px;'>"
        f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"
    )


def _build_report(live_dir: Path, asof_ts: dt.datetime) -> Dict[str, str]:
    state_dir = live_dir / "state"
    active = _safe_read_csv(state_dir / "active_positions.csv")
    watch = _safe_read_csv(state_dir / "watchlist_candidates.csv")
    exits = _safe_read_csv(state_dir / "recent_exits.csv")

    if not active.empty and "update_ts" in active.columns:
        active["update_ts"] = pd.to_datetime(active["update_ts"], errors="coerce")
        active = active.sort_values(["order_rank", "ticker"], ascending=[True, True], kind="mergesort")

    if not watch.empty:
        if "asof_ts" in watch.columns:
            watch["asof_ts"] = pd.to_datetime(watch["asof_ts"], errors="coerce")
        watch = watch.sort_values(["source_tier", "order_rank", "ticker"], ascending=[True, True, True], kind="mergesort")

    if not exits.empty and "exit_ts" in exits.columns:
        exits["exit_ts"] = pd.to_datetime(exits["exit_ts"], errors="coerce")
        cutoff = pd.Timestamp(asof_ts) - pd.Timedelta(days=2)
        exits = exits[exits["exit_ts"] >= cutoff].copy()
        exits = exits.sort_values(["exit_ts", "ticker"], ascending=[False, True], kind="mergesort")

    active_rows: List[List[str]] = []
    for _, r in active.head(20).iterrows():
        active_rows.append(
            [
                f"<b>{html.escape(str(r.get('ticker', '')))}</b>",
                _side_badge(str(r.get("side", ""))),
                html.escape(str(r.get("source_tier", ""))),
                _fmt_int(r.get("qty"), "n/a"),
                _fmt_float(r.get("entry_price")),
                _fmt_float(r.get("last_price")),
                _fmt_float(r.get("last_score"), 3),
                html.escape(str(r.get("last_state", "n/a"))),
                html.escape(str(r.get("last_action", "n/a"))),
            ]
        )

    watch_rows: List[List[str]] = []
    for _, r in watch.head(20).iterrows():
        watch_rows.append(
            [
                f"<b>{html.escape(str(r.get('ticker', '')))}</b>",
                _side_badge(str(r.get("side", ""))),
                html.escape(str(r.get("source_tier", ""))),
                _fmt_int(r.get("qty"), "n/a"),
                _fmt_float(r.get("entry_price")),
                _fmt_float(r.get("stop_price")),
                _fmt_float(r.get("score_composite"), 3),
                html.escape(str(r.get("state_label", "n/a"))),
                html.escape(str(r.get("action", "n/a"))),
            ]
        )

    exit_rows: List[List[str]] = []
    for _, r in exits.head(15).iterrows():
        ts = r.get("exit_ts")
        ts_txt = ""
        if pd.notna(ts):
            try:
                ts_txt = pd.Timestamp(ts).strftime("%Y-%m-%d %H:%M")
            except Exception:
                ts_txt = str(ts)
        exit_rows.append(
            [
                ts_txt,
                f"<b>{html.escape(str(r.get('ticker', '')))}</b>",
                _side_badge(str(r.get("side", ""))),
                _fmt_float(r.get("entry_price")),
                _fmt_float(r.get("exit_price")),
                _fmt_float(100.0 * float(pd.to_numeric(r.get("pnl_pct"), errors="coerce")), 2, "n/a"),
                html.escape(str(r.get("exit_reason", "n/a"))),
            ]
        )

    counts = {
        "active": int(len(active)),
        "watch": int(len(watch)),
        "exits_2d": int(len(exits)),
    }
    stamp = asof_ts.strftime("%Y-%m-%d %H:%M")
    subject = (
        f"{asof_ts.strftime('%Y-%m-%d')} | HoneyDew Legacy Step7c Intraday | "
        f"Active {counts['active']} | Watch {counts['watch']} | Exits2D {counts['exits_2d']}"
    )

    html_parts = [
        "<div style='font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Arial,sans-serif;color:#101828;'>",
        f"<h2 style='margin:0 0 6px 0;'>HoneyDew Legacy Step7c Intraday</h2>",
        f"<div style='color:#667085;margin-bottom:12px;'>As of {html.escape(stamp)}</div>",
        _table_html(
            "Active Positions",
            ["Ticker", "Side", "Tier", "Qty", "Entry", "Market", "Score", "State", "Action"],
            active_rows,
        ),
        _table_html(
            "Watchlist Candidates",
            ["Ticker", "Side", "Tier", "Qty", "Entry", "Stop", "Score", "State", "Action"],
            watch_rows,
        ),
        _table_html(
            "Recent Exits (2D)",
            ["Exit TS", "Ticker", "Side", "Entry", "Exit", "PnL %", "Reason"],
            exit_rows,
        ),
        "</div>",
    ]

    text_lines = [
        "HoneyDew Legacy Step7c Intraday",
        f"As of: {stamp}",
        f"Active: {counts['active']}",
        f"Watch: {counts['watch']}",
        f"Recent Exits (2D): {counts['exits_2d']}",
    ]
    return {"subject": subject, "html": "\n".join(html_parts), "text": "\n".join(text_lines)}


def _load_latest_summary(live_dir: Path) -> Dict[str, object]:
    reports_dir = live_dir / "reports"
    if not reports_dir.exists():
        return {}
    files = sorted(reports_dir.glob("step7c_intraday_summary_*.json"), key=lambda p: p.stat().st_mtime)
    if not files:
        return {}
    latest = files[-1]
    try:
        with latest.open("r", encoding="utf-8") as fh:
            d = json.load(fh)
        if isinstance(d, dict):
            d["_path"] = str(latest)
            return d
    except Exception:
        pass
    return {}


def _send_email(subject: str, text_body: str, html_body: str) -> None:
    smtp_host = os.getenv("REPORT_SMTP_HOST", "").strip()
    smtp_port = int((os.getenv("REPORT_SMTP_PORT", "587") or "587").strip())
    smtp_user = os.getenv("REPORT_SMTP_USER", "").strip()
    smtp_pass = os.getenv("REPORT_SMTP_PASS", "").strip()
    smtp_from = os.getenv("REPORT_SMTP_FROM", "").strip() or smtp_user
    smtp_ssl = str(os.getenv("REPORT_SMTP_SSL", "")).strip().lower() in {"1", "true", "yes"}
    recipient = os.getenv("REPORT_TO_EMAIL", "").strip() or "bhim.mishra365@gmail.com"

    if not smtp_host or not smtp_user or not smtp_pass or not smtp_from:
        raise RuntimeError("SMTP settings missing. Set REPORT_SMTP_HOST/PORT/USER/PASS/FROM.")

    msg = MIMEMultipart("alternative")
    msg["From"] = smtp_from
    msg["To"] = recipient
    msg["Date"] = formatdate(localtime=True)
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid("honeydew-legacy-step7c")
    msg.attach(MIMEText(text_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    server = None
    try:
        if smtp_ssl:
            server = smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=20)
        else:
            server = smtplib.SMTP(smtp_host, smtp_port, timeout=20)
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
    ap = argparse.ArgumentParser(description="Send HoneyDew Legacy Step7c intraday email report.")
    ap.add_argument("--live-dir", default="HoneyDew-Legacy/data/live/step7c", help="Legacy step7c live directory.")
    ap.add_argument("--dry-run", action="store_true", help="Build report but do not send email.")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    live_dir = Path(args.live_dir).expanduser().resolve()
    now = dt.datetime.now()

    latest_summary = _load_latest_summary(live_dir)
    try:
        universe_count = int(latest_summary.get("universe_count", 0))
        stale_mark_rows = int(latest_summary.get("stale_mark_rows", 0))
        fetch_err_5m = int(latest_summary.get("fetch_error_count_5m", 0))
        fetch_err_15m = int(latest_summary.get("fetch_error_count_15m", 0))
    except Exception:
        universe_count, stale_mark_rows, fetch_err_5m, fetch_err_15m = 0, 0, 0, 0

    report = _build_report(live_dir=live_dir, asof_ts=now)
    is_stale = bool(universe_count > 0 and stale_mark_rows > 0)
    is_full_stale = bool(universe_count > 0 and stale_mark_rows >= universe_count)
    if is_stale:
        stale_tag = "FULL_STALE" if is_full_stale else "PARTIAL_STALE"
        stale_line = (
            f"{stale_tag}: stale_marks={stale_mark_rows}/{universe_count} | "
            f"fetch_errors_5m={fetch_err_5m} | fetch_errors_15m={fetch_err_15m}"
        )
        report["subject"] = f"[{stale_tag}] {report['subject']}"
        report["text"] = f"{stale_line}\n\n{report['text']}"
        report["html"] = (
            "<div style='font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Arial,sans-serif;'>"
            "<div style='border:1px solid #F04438;background:#FEF3F2;color:#7A271A;padding:10px 12px;"
            "border-radius:8px;margin:0 0 12px 0;font-size:13px;'>"
            f"<b>{html.escape(stale_tag)}</b> | stale marks: <b>{stale_mark_rows}/{universe_count}</b> | "
            f"fetch errors 5m: <b>{fetch_err_5m}</b> | fetch errors 15m: <b>{fetch_err_15m}</b>"
            "</div>"
            f"{report['html']}</div>"
        )
        if args.verbose:
            sp = latest_summary.get("_path", "")
            print(f"[legacy-step7c-report] stale warning included: {stale_line} summary={sp}")

    if args.dry_run:
        if args.verbose:
            print(report["subject"])
            print(report["text"])
        return 0

    _send_email(subject=report["subject"], text_body=report["text"], html_body=report["html"])
    if args.verbose:
        print(f"[legacy-step7c-report] sent: {report['subject']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
