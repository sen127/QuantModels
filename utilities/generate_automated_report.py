"""
Unified Global Intelligence Report Generator.
Restored to 100% Fidelity after system crash.
"""

import argparse
import subprocess
import html as _html
import os
import sys
import datetime
import pandas as pd
import glob
import json
import re
import math
from pathlib import Path
import hashlib
try:
    import psycopg2
except Exception:  # pragma: no cover - optional runtime dependency
    psycopg2 = None

# Project Root Setup
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from utilities.env_loader import load_env
from market_data.utilities.apple_mail_client import AppleMailClient
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formatdate, make_msgid
import html

NEWS_LOOKBACK_HOURS = 72
EXITS_LOOKBACK_HOURS = 72
try:
    REPORT_TAPE_MARK_MAX_AGE_HOURS = float(str(os.getenv("REPORT_TAPE_MARK_MAX_AGE_HOURS", "72")).strip() or "72")
except Exception:
    REPORT_TAPE_MARK_MAX_AGE_HOURS = 72.0

# Locked 5D system stats from V6 validation runs (for report context only).
V6_SYSTEM_STATS_5D = {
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

def _strip_urls(text):
    s = str(text or "")
    s = re.sub(r"https?://\S+|www\.\S+", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s

def _num0(value):
    try:
        n = pd.to_numeric(value, errors="coerce")
        return float(n) if pd.notna(n) else 0.0
    except: return 0.0

def _fmt_num(value, digits=2):
    try:
        v = float(value)
        return f"{v:.{digits}f}" if pd.notna(v) else "n/a"
    except: return "n/a"

def _fmt_pct(value, digits=2):
    try:
        v = float(value)
        return f"{v:+.{digits}f}%" if pd.notna(v) else "n/a"
    except: return "n/a"


def _fmt_ratio_pct(value, digits=1, signed=False):
    try:
        v = float(value)
        if not pd.notna(v):
            return "n/a"
        if signed:
            return f"{v * 100:+.{digits}f}%"
        return f"{v * 100:.{digits}f}%"
    except:
        return "n/a"

def _calc_rr(side, entry, stop, target):
    try:
        e = float(entry); s = float(stop); t = float(target)
        risk = abs(e - s)
        reward = abs(e - t)
        if risk <= 0: return 0
        return round(reward / risk, 2)
    except: return 0

def _fmt_rr(val):
    return f"{val:.2f}R" if val and val > 0 else "n/a"


def _fmt_usd(value, digits=2):
    try:
        v = float(value)
        return f"{v:+,.{digits}f}" if pd.notna(v) else "n/a"
    except:
        return "n/a"


def _v6_version_label(raw_version, system_id):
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


def _v6_conversion_label(metrics):
    sid = str(metrics.get("v6_system_id", "")).upper().strip()
    flag = int(_num0(metrics.get("is_short_to_long_converted", 0)))
    if flag == 1 or sid in {"S2_SHORT_TO_LONG", "S2X_SHORT_TO_LONG"}:
        return "SHORT->LONG"
    return "-"


def _core_v6_stats(metrics):
    sid = str(metrics.get("v6_system_id", "")).upper().strip()
    ver = _v6_version_label(metrics.get("v6_version", ""), sid)
    conv = _v6_conversion_label(metrics)
    base = V6_SYSTEM_STATS_5D.get(sid, {})

    def _pick(key, fallback_key):
        raw = metrics.get(key, math.nan)
        val = _num_nan(raw)
        if pd.notna(val):
            return val
        return _num_nan(base.get(fallback_key, math.nan))

    wr = _pick("v6_wr_prior", "wr")
    avg = _pick("v6_avg_5d", "avg")
    max_win = _pick("v6_max_win_5d", "max_win")
    max_loss = _pick("v6_max_loss_5d", "max_loss")
    stop = _pick("v6_stop_loss_pct", "stop")
    return sid or "N/A", ver, conv, wr, avg, max_win, max_loss, stop

def _default_news_sig(kind="NO_COVERAGE"):
    if str(kind or "").upper() == "NO_FEED":
        return "NEWS_FEED_UNAVAILABLE | step4_news_sentiment file missing"
    return f"NO_COVERAGE n/a | 0 articles ({NEWS_LOOKBACK_HOURS}h) | Latest: none"

def _format_news_sig(score, count, headline):
    if count <= 0: return _default_news_sig()
    label = "BULLISH" if score >= 0.15 else "BEARISH" if score <= -0.15 else "MIXED"
    score_txt = f"{float(score):+0.2f}" if pd.notna(score) else "n/a"
    head = _strip_urls(headline) or "none"
    head_short = head if len(head) <= 140 else head[:140] + "…"
    return f"{label} {score_txt} | {int(count)} articles | Latest: {head_short}"

def _fallback_ai_reason(side, metrics, source="HoneyDew"):
    s = str(side or "").upper()
    if source == "LeapFrog":
        strength = metrics.get("strength", 0)
        return f"Event-driven {s.lower()} bias confirmed by structural supply shock analysis (Strength: {strength:.0f})."
    gex = _num0(metrics.get("gex", 0)) or 0.5
    flow = _num0(metrics.get("flow", 0)) or 0.5
    grav = _num0(metrics.get("grav", 0)) or 0.5
    clear = _num0(metrics.get("clear", 0)) or 0.5
    return f"{s.capitalize()} bias is supported by gamma/flow balance (GEX {gex:.2f}, Flow {flow:.2f}) with structure quality from gravity {grav:.2f} and clearance {clear:.2f}."

def _sanitize_ai_reasoning(text, side, metrics, source="HoneyDew"):
    line = _strip_urls(text or "")
    bad_tokens = ["reject", "rejected", "fail", "failed", "timing", "gate", "gating", "watch", "confirmed", "state", "recheck"]
    if (not line) or any(tok in line.lower() for tok in bad_tokens):
        return _fallback_ai_reason(side, metrics, source=source)
    for sep in [". ", "!", "?"]:
        if sep in line: return line.split(sep)[0].strip()
    return line

def _sanitize_executive_summary(text):
    raw = str(text or "").strip()
    if not raw:
        return "Market posture is unavailable due to missing AI summary."

    cleaned = []
    for ln in raw.splitlines():
        s = _strip_urls(ln).strip()
        if not s:
            continue
        lower = s.lower()
        # Strip tool/planning chatter from model wrappers.
        if lower.startswith("i will "):
            continue
        if "search the codebase" in lower or "search the `logs`" in lower:
            continue
        cleaned.append(s)

    if not cleaned:
        return "Market posture is unavailable due to missing AI summary."

    merged = " ".join(cleaned)
    merged = re.sub(r"\s+", " ", merged).strip()
    if not merged:
        return "Market posture is unavailable due to missing AI summary."

    # Keep it concise and presentation-safe.
    max_len = 420
    if len(merged) > max_len:
        merged = merged[:max_len].rstrip() + "..."
    return merged

def is_market_hours():
    now = datetime.datetime.now()
    if now.weekday() >= 5: return False
    curr = now.hour * 100 + now.minute
    return 930 <= curr <= 1600

def call_gemini(prompt):
    backend = str(os.getenv("REPORT_AI_BACKEND", "gemini")).strip().lower()
    if backend in {"off", "none", "disabled"}:
        return "unavailable"
    if backend and backend != "gemini":
        return "unavailable"
    try:
        cmd = ["gemini", "--prompt", prompt, "--raw-output", "--output-format", "text"]
        result = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=8.0)
        return result.stdout.strip()
    except Exception:
        return "unavailable"

def _latest_existing_file(patterns):
    files = []
    for pat in patterns:
        files.extend(glob.glob(pat))
    files = [f for f in files if os.path.isfile(f)]
    if not files:
        return ""
    return max(files, key=lambda f: os.path.getmtime(f))


def _fmt_file_mtime(path):
    try:
        return datetime.datetime.fromtimestamp(os.path.getmtime(path)).isoformat()
    except Exception:
        return "n/a"

def _prefer_explicit_or_latest(explicit_path: str, patterns):
    explicit_path = str(explicit_path or "").strip()
    if explicit_path and os.path.isfile(explicit_path):
        return explicit_path
    return _latest_existing_file(patterns)



def _num_nan(value):
    try:
        n = pd.to_numeric(value, errors="coerce")
        return float(n) if pd.notna(n) else math.nan
    except:
        return math.nan

def _load_step99_spot_map():
    out = {}
    path = os.path.join(PROJECT_ROOT, "HoneyDew/data/gates/step99/latest_snap.parquet")
    if not os.path.exists(path):
        return out
    try:
        s = pd.read_parquet(path)
    except Exception:
        return out
    if "ticker" not in s.columns:
        return out
    s["ticker"] = s["ticker"].astype(str).str.upper().str.strip()
    for _, r in s.iterrows():
        t = str(r.get("ticker", "")).upper().strip()
        if not t:
            continue
        px = _num_nan(r.get("spot", math.nan))
        if not (px > 0):
            px = _num_nan(r.get("px_last", math.nan))
        if px > 0:
            out[t] = float(px)
    return out


def _load_next_earnings_map(tickers, asof_date=None):
    out = {}
    if psycopg2 is None:
        return out
    uniq = sorted({str(t or "").upper().strip() for t in (tickers or []) if str(t or "").strip()})
    if not uniq:
        return out
    if asof_date is None:
        asof_date = datetime.date.today()
    table = str(os.getenv("HD_EARNINGS_TABLE", "av_earnings_calendar_daily")).strip() or "av_earnings_calendar_daily"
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
            cur.execute(sql, (uniq, asof_date))
            rows = cur.fetchall()
    except Exception:
        rows = []
    finally:
        try:
            conn.close()
        except Exception:
            pass

    seen = set()
    for tkr, rd, tod in rows:
        t = str(tkr or "").upper().strip()
        if not t or t in seen:
            continue
        try:
            d = pd.Timestamp(rd).date()
            days = int((d - asof_date).days)
        except Exception:
            continue
        out[t] = {
            "next_earnings_date": str(d),
            "days_to_earnings": days,
            "time_of_day": str(tod or "").strip(),
        }
        seen.add(t)
    return out


def _earnings_note_for_ticker(ticker, earnings_map, max_days=5):
    info = (earnings_map or {}).get(str(ticker or "").upper().strip())
    if not info:
        return ""
    d = _num0(info.get("days_to_earnings", math.nan))
    if not pd.notna(d):
        return ""
    d = int(d)
    if d < 0 or d > int(max_days):
        return ""
    dtxt = "today" if d == 0 else f"in {d}d"
    tlabel = str(info.get("time_of_day", "")).strip()
    if tlabel:
        tlabel = f" ({tlabel})"
    return f"Earnings {dtxt} on {info.get('next_earnings_date', 'n/a')}{tlabel}"


def _read_first_existing(paths):
    for p in paths:
        if not p or not os.path.exists(p):
            continue
        try:
            if p.lower().endswith(".parquet"):
                return pd.read_parquet(p)
            if p.lower().endswith(".csv"):
                return pd.read_csv(p)
        except Exception:
            continue
    return None

def _load_step114_tape_metrics(target_keys):
    out = {}
    last_ts = {}
    if not target_keys:
        return out
    target_keys = {(str(t).upper().strip(), str(s).upper().strip()) for (t, s) in target_keys}
    path = os.path.join(PROJECT_ROOT, "HoneyDew/data/live/step114/tape/decision_tape.csv")
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return out

    wanted = {
        "ticker", "side", "mark_price", "stop_zone", "target_zone",
        "gex_component", "flow_component", "gravity_component", "clearance_component",
        "signal_state", "candidate_reason", "asof_ts", "run_ts"
    }
    try:
        for chunk in pd.read_csv(path, chunksize=50000, low_memory=False):
            cols = [c for c in wanted if c in chunk.columns]
            if "ticker" not in cols or "side" not in cols:
                continue
            d = chunk[cols].copy()
            d["ticker"] = d["ticker"].astype(str).str.upper().str.strip()
            d["side"] = d["side"].astype(str).str.upper().str.strip()
            d = d[d["ticker"].ne("") & d["side"].ne("")]
            if d.empty:
                continue
            d["__key"] = list(zip(d["ticker"], d["side"]))
            d = d[d["__key"].isin(target_keys)]
            if d.empty:
                continue
            if "asof_ts" in d.columns:
                d["__ts"] = pd.to_datetime(d["asof_ts"], errors="coerce", utc=True)
            elif "run_ts" in d.columns:
                d["__ts"] = pd.to_datetime(d["run_ts"], errors="coerce", utc=True)
            else:
                d["__ts"] = pd.NaT
            d = d.sort_values("__ts")
            for _, r in d.iterrows():
                key = (str(r.get("ticker", "")).upper(), str(r.get("side", "")).upper())
                ts = r.get("__ts")
                ts_key = ts.value if pd.notna(ts) else -1
                if key in last_ts and ts_key < last_ts[key]:
                    continue
                last_ts[key] = ts_key
                out[key] = {
                    "gex": _num_nan(r.get("gex_component", math.nan)),
                    "flow": _num_nan(r.get("flow_component", math.nan)),
                    "grav": _num_nan(r.get("gravity_component", math.nan)),
                    "clear": _num_nan(r.get("clearance_component", math.nan)),
                    "price": _num_nan(r.get("mark_price", math.nan)),
                    "stop": _num_nan(r.get("stop_zone", math.nan)),
                    "target": _num_nan(r.get("target_zone", math.nan)),
                    "state": str(r.get("signal_state", "")).upper(),
                    "reason": str(r.get("candidate_reason", "")).strip(),
                    "asof_ts": ts.isoformat() if pd.notna(ts) else "",
                }
    except Exception:
        return out
    return out


def _parse_ts_utc(value):
    try:
        ts = pd.to_datetime(value, errors="coerce", utc=True)
        if pd.isna(ts):
            return pd.NaT
        return ts.tz_localize(None)
    except Exception:
        return pd.NaT


def _ts_age_hours(value, now_utc=None):
    ts = _parse_ts_utc(value)
    if pd.isna(ts):
        return math.nan
    now = now_utc if now_utc is not None else pd.Timestamp.utcnow().tz_localize(None)
    try:
        return float((now - ts).total_seconds() / 3600.0)
    except Exception:
        return math.nan


def _resolve_recheck_reason(recheck, signal_state, reason):
    rc = str(recheck or "").upper().strip()
    st = str(signal_state or "").upper().strip()
    rs = _clean_reason_text(reason, fallback="aligned")
    if rc == "FAIL" and rs.lower() == "aligned":
        if st in {"WATCH", "WATCHLIST"}:
            return "Watchlist (not confirmed)"
        if st and st != "CONFIRMED":
            return f"{st.title()} (not confirmed)"
        return "Not confirmed"
    if rc == "PASS" and rs.lower() in {"nan", "none", "n/a", "na", ""}:
        return "Aligned"
    return rs


def _resolve_market_price(entry_px, spot_px, last_px, tape_px, tape_ts, now_utc=None, last_ts=""):
    if spot_px > 0:
        return float(spot_px), ""
    if last_px > 0:
        age_h = _ts_age_hours(last_ts, now_utc=now_utc)
        if pd.notna(age_h) and age_h > float(REPORT_TAPE_MARK_MAX_AGE_HOURS):
            # stale last mark; try fresher sources below
            pass
        else:
            return float(last_px), ""
    if tape_px > 0:
        age_h = _ts_age_hours(tape_ts, now_utc=now_utc)
        if pd.notna(age_h) and age_h > float(REPORT_TAPE_MARK_MAX_AGE_HOURS):
            if entry_px > 0:
                return float(entry_px), f"PriceFallback stale tape mark ({age_h:.1f}h)"
            return float(tape_px), f"PriceWarning stale tape mark ({age_h:.1f}h)"
        return float(tape_px), ""
    if entry_px > 0:
        return float(entry_px), "PriceFallback no live mark"
    return math.nan, "PriceUnavailable"

def _calc_live_pnl_pct(side, entry, market, fallback_redd):
    e = _num_nan(entry)
    m = _num_nan(market)
    if e > 0 and m > 0:
        if str(side).upper() == "SHORT":
            return (e / m - 1.0) * 100.0
        return (m / e - 1.0) * 100.0
    return _num0(fallback_redd) * 100.0

def _rank_and_cap_active(active_rows, max_active=10):
    rows = list(active_rows or [])
    if not rows:
        return []
    out = []
    for r in rows:
        x = dict(r)
        rr = _calc_rr(x.get("side"), x.get("entry"), x.get("stop"), x.get("target"))
        x["_rr_rank"] = float(rr) if rr and rr > 0 else 0.0
        x["_pnl_rank"] = float(_num0(x.get("pnl", 0.0)))
        out.append(x)
    out = sorted(out, key=lambda z: (z.get("_rr_rank", 0.0), z.get("_pnl_rank", 0.0)), reverse=True)
    try:
        cap = max(1, int(max_active))
    except Exception:
        cap = 10
    out = out[:cap]
    for x in out:
        x.pop("_rr_rank", None)
        x.pop("_pnl_rank", None)
    return out


def _clean_reason_text(value, fallback="aligned"):
    raw = str(value or "").strip()
    if not raw or raw.lower() in {"nan", "none", "n/a", "na"}:
        return fallback
    return raw


def _dedupe_rows(rows, keys):
    out = []
    seen = set()
    for row in rows or []:
        key = []
        for field in keys:
            value = row.get(field, "")
            if isinstance(value, float) and math.isnan(value):
                value = ""
            if field in {"entry", "market", "stop", "target", "score", "pnl"}:
                try:
                    value = round(float(value), 6)
                except Exception:
                    value = ""
            else:
                value = str(value).upper().strip()
            key.append(value)
        key_t = tuple(key)
        if key_t in seen:
            continue
        seen.add(key_t)
        out.append(row)
    return out

def _cap_active_per_source(active_rows, per_source_cap=5):
    rows = list(active_rows or [])
    if not rows:
        return []
    try:
        cap = max(1, int(per_source_cap))
    except Exception:
        cap = 5
    # Apply per-source cap only to HoneyDew engines to prevent one from
    # dominating the shared active section.
    target_sources = {"HoneyDew Sniper", "HoneyDew Core"}
    out = []
    by_source = {}
    for r in rows:
        src = str(r.get("source", "")).strip()
        by_source.setdefault(src, []).append(r)
    for src, grp in by_source.items():
        if src in target_sources:
            out.extend(_rank_and_cap_active(grp, max_active=cap))
        else:
            out.extend(grp)
    return out

def get_report_data():
    data = {
        "regime": "N/A", "regime_score": 50, "regime_narrative": "", 
        "active": [], "candidates": [], "recent_exits": [], 
        "core_long": [], "core_short": [], "audit": [], 
        "news_sig": {}, "news_default": _default_news_sig(), "watchlist": []
    }
    
    # 1. Regime
    regime_file = _latest_existing_file([
        os.path.join(PROJECT_ROOT, "HoneyDew/data/outputs/core/step4_market_regime_*.csv"),
    ])
    if regime_file:
        try:
            df = pd.read_csv(regime_file)
            if not df.empty:
                data.update({"regime": df.iloc[0]['regime'], "regime_score": df.iloc[0]['regime_score'], "regime_narrative": df.iloc[0]['narrative']})
            print(f"REPORT_REGIME_FILE={regime_file} mtime={_fmt_file_mtime(regime_file)} rows={len(df)}")
        except: pass

    # 2. News Sig
    news_file = _latest_existing_file([
        os.path.join(PROJECT_ROOT, "HoneyDew/data/outputs/core/step4_news_sentiment_*.csv"),
        os.path.join(PROJECT_ROOT, "HoneyDew/data/outputs/sniper/*/*/step4_news_sentiment_*.csv"),
    ])
    if news_file:
        try:
            df = pd.read_csv(news_file)
            now_utc = pd.Timestamp.utcnow().tz_localize(None)
            cutoff = now_utc - pd.Timedelta(hours=NEWS_LOOKBACK_HOURS)
            news_tmp = {}
            for _, row in df.iterrows():
                try:
                    sent_raw = row.get("ticker_sentiment", "[]")
                    sent_list = json.loads(sent_raw) if isinstance(sent_raw, str) else (sent_raw or [])
                    ts = pd.to_datetime(row.get("time_published"), errors="coerce", utc=True).tz_localize(None)
                    for s in sent_list:
                        t = str(s.get("ticker", "")).upper()
                        if not t: continue
                        news_tmp.setdefault(t, []).append({"title": row.get("title", ""), "ts": ts, "score": float(s.get("ticker_sentiment_score", 0))})
                except: pass
            for t, items in news_tmp.items():
                in_window = [x for x in items if x["ts"] >= cutoff]
                if in_window:
                    scores = [x["score"] for x in in_window]
                    avg_score = sum(scores) / len(scores)
                    data["news_sig"][t] = _format_news_sig(avg_score, len(in_window), in_window[0]["title"])
            print(f"REPORT_NEWS_FILE={news_file} mtime={_fmt_file_mtime(news_file)} rows={len(df)} tickers={len(data['news_sig'])}")
        except Exception:
            data["news_default"] = _default_news_sig("NO_FEED")
            print("REPORT_NEWS_READ_FAILED; using NEWS_FEED_UNAVAILABLE default")
    else:
        data["news_default"] = _default_news_sig("NO_FEED")
        print("REPORT_NEWS_FILE_MISSING; using NEWS_FEED_UNAVAILABLE default")

    # 3. HoneyDew Metrics Lookup
    metrics_map = {}
    cand_path = os.path.join(PROJECT_ROOT, "HoneyDew/data/live/step114/signals/latest_candidates.csv")
    if os.path.exists(cand_path):
        try:
            df = pd.read_csv(cand_path)
            print(f"REPORT_STEP114_CANDIDATES_FILE={cand_path} mtime={_fmt_file_mtime(cand_path)} rows={len(df)}")
            for _, r in df.iterrows():
                metrics_map[(str(r['ticker']).upper(), str(r['side']).upper())] = {
                    "gex": r.get('gex_component', 0), "flow": r.get('flow_component', 0), 
                    "grav": r.get('gravity_component', 0), "clear": r.get('clearance_component', 0),
                    "price": r.get('mark_price', 0), "stop": r.get('stop_zone', 0), "target": r.get('target_zone', 0),
                    "state": r.get('signal_state', 'N/A'), "reason": r.get('candidate_reason', 'aligned'),
                    "asof_ts": r.get("asof_ts", ""),
                }
        except: pass

    # 4. HoneyDew Active (prefer unified combined active ledger)
    combined_active_path = os.path.join(PROJECT_ROOT, "HoneyDew/data/signals/active_signals_combined.csv")
    combined_loaded = False
    use_combined_active = str(os.getenv("REPORT_USE_COMBINED_ACTIVE", "0")).strip().lower() in {"1", "true", "yes", "on"}
    max_combined_age_min = int(str(os.getenv("REPORT_COMBINED_ACTIVE_MAX_AGE_MIN", "45")).strip() or "45")
    combined_is_fresh = False
    if os.path.exists(combined_active_path):
        try:
            age_min = (datetime.datetime.now().timestamp() - os.path.getmtime(combined_active_path)) / 60.0
            combined_is_fresh = age_min <= float(max_combined_age_min)
            if not combined_is_fresh:
                print(f"REPORT_COMBINED_ACTIVE_STALE age_min={age_min:.1f} max={max_combined_age_min}; falling back to live state files")
        except Exception:
            combined_is_fresh = False
    if use_combined_active and combined_is_fresh and os.path.exists(combined_active_path):
        try:
            adf = pd.read_csv(combined_active_path)
            print(f"REPORT_ACTIVE_SOURCE=combined mtime={_fmt_file_mtime(combined_active_path)} rows={len(adf)}")
            if not adf.empty:
                if "record_type" in adf.columns:
                    adf = adf[adf["record_type"].astype(str).str.lower().eq("active_position")]
                if "status" in adf.columns:
                    adf = adf[adf["status"].astype(str).str.upper().eq("OPEN")]
                step99_spot = _load_step99_spot_map()
                now_utc = pd.Timestamp.utcnow().tz_localize(None)
                step114_rows = adf[adf.get("source_engine", "").astype(str).str.lower().eq("step114")]
                target_keys = set(
                    (
                        str(r.get("ticker", "")).upper().strip(),
                        str(r.get("side", "")).upper().strip(),
                    )
                    for _, r in step114_rows.iterrows()
                    if str(r.get("ticker", "")).strip() and str(r.get("side", "")).strip()
                )
                tape_metrics = _load_step114_tape_metrics(target_keys) if target_keys else {}
                for _, r in adf.iterrows():
                    src = str(r.get("source_engine", "")).strip().lower()
                    if src not in {"step114", "step7_core"}:
                        continue
                    t = str(r.get("ticker", "")).upper().strip()
                    s = str(r.get("side", "")).upper().strip()
                    if not t or not s:
                        continue

                    entry_v = _num0(r.get("entry_price", 0))
                    m = {
                        "gex": 0.0,
                        "flow": 0.0,
                        "grav": 0.0,
                        "clear": 0.0,
                    }
                    if src == "step114":
                        m = dict(metrics_map.get((t, s), {}))
                        tm = tape_metrics.get((t, s), {})
                        for k in ("gex", "flow", "grav", "clear", "price", "stop", "target", "state", "reason", "asof_ts"):
                            if k not in m or pd.isna(pd.to_numeric(m.get(k), errors="coerce")):
                                if k in tm:
                                    m[k] = tm.get(k)
                            elif k in ("gex", "flow", "grav", "clear") and _num0(m.get(k)) == 0.0 and _num0(tm.get(k)) != 0.0:
                                m[k] = tm.get(k)
                        spot_px = _num_nan(step99_spot.get(t, math.nan))
                        tape_px = _num_nan(m.get("price", math.nan))
                        p, px_note = _resolve_market_price(
                            entry_px=entry_v,
                            spot_px=spot_px,
                            last_px=math.nan,
                            tape_px=tape_px,
                            tape_ts=m.get("asof_ts", ""),
                            now_utc=now_utc,
                            last_ts=r.get("last_update_ts", r.get("asof_ts", "")),
                        )
                        # Do not present Step114 rows as live actives when the report
                        # cannot source a fresh market mark and would fall back to
                        # entry price or stale tape context.
                        if px_note:
                            continue
                        stop_v = _num0(r.get("stop_loss", m.get("stop")))
                        target_v = _num0(r.get("target_exit", m.get("target")))
                        state_now = str(m.get("state", "")).upper().strip()
                        recheck = "PASS" if state_now == "CONFIRMED" else "FAIL"
                        reason = _resolve_recheck_reason(recheck, state_now, m.get("reason", "aligned"))
                        source_label = "HoneyDew Sniper"
                    else:
                        spot_px = _num_nan(step99_spot.get(t, math.nan))
                        ledger_px = _num_nan(r.get("market", r.get("last_price", entry_v)))
                        p, px_note = _resolve_market_price(
                            entry_px=entry_v,
                            spot_px=spot_px,
                            last_px=ledger_px,
                            tape_px=math.nan,
                            tape_ts="",
                            now_utc=now_utc,
                            last_ts=r.get("last_update_ts", r.get("asof_ts", "")),
                        )
                        stop_v = _num0(r.get("stop_loss", r.get("stop", 0)))
                        target_v = _num0(r.get("target_exit", r.get("target", 0)))
                        fail_cnt = int(_num0(r.get("recheck_fail_count", 0)))
                        recheck = "PASS" if fail_cnt == 0 else "FAIL"
                        reason = _resolve_recheck_reason(
                            recheck,
                            "",
                            _clean_reason_text(
                                r.get("readiness_fail_reason", ""),
                                fallback=_clean_reason_text(r.get("reason", ""), fallback="aligned"),
                            ),
                        )
                        if px_note:
                            reason = f"{reason}; {px_note}"
                        m["rr_model"] = _calc_rr(s, entry_v, stop_v, target_v)
                        m["signal_class"] = str(r.get("signal_class", "")).upper().strip()
                        m["book"] = str(r.get("book", "")).upper().strip()
                        m["v6_system_id"] = str(r.get("v6_system_id", "")).upper().strip()
                        m["v6_system_scope"] = str(r.get("v6_system_scope", "")).upper().strip()
                        m["v6_version"] = str(r.get("v6_version", "")).strip()
                        m["is_short_to_long_converted"] = int(_num0(r.get("is_short_to_long_converted", 0)))
                        m["v6_wr_prior"] = _num_nan(r.get("v6_wr_prior", math.nan))
                        m["v6_stop_loss_pct"] = _num_nan(r.get("v6_stop_loss_pct", math.nan))
                        m["quality_score"] = _num0(r.get("quality_score", math.nan))
                        m["hold_bdays"] = int(_num0(r.get("target_hold_bdays", 0)))
                        m["planned_exit_date"] = str(r.get("planned_exit_date", "")).strip()
                        m["kelly_fraction"] = _num0(r.get("kelly_fraction", math.nan))
                        m["alloc_risk_budget_dollars"] = _num0(r.get("alloc_risk_budget_dollars", math.nan))
                        m["position_risk_cap_dollars"] = _num0(r.get("position_risk_cap_dollars", math.nan))
                        source_label = "HoneyDew Core"

                    rr = _calc_rr(s, entry_v, stop_v, target_v)
                    if p < 1.0 or (rr > 0 and rr < 0.75):
                        continue
                    data["active"].append({
                        "ticker": t,
                        "side": s,
                        "pnl": _calc_live_pnl_pct(s, entry_v, p, r.get("last_redd", 0)),
                        "age": int(_num0(r.get("age_bdays", 0))),
                        "entry": entry_v,
                        "market": p,
                        "stop": stop_v,
                        "target": target_v,
                        "recheck": recheck,
                        "reason": reason,
                        "metrics": m,
                        "news_sig": data["news_sig"].get(t, data.get("news_default", _default_news_sig())),
                        "source": source_label,
                        "entry_ts": str(r.get("entry_ts", "")).strip(),
                        "exit_ts": "",
                    })
                combined_loaded = True
        except:
            combined_loaded = False

    if not combined_loaded:
        pos_path = os.path.join(PROJECT_ROOT, "HoneyDew/data/live/step114/state/active_positions.csv")
        if os.path.exists(pos_path):
            try:
                df = pd.read_csv(pos_path)
                print(f"REPORT_ACTIVE_SOURCE=step114_state mtime={_fmt_file_mtime(pos_path)} rows={len(df)}")
                target_keys = set(
                    (
                        str(r.get("ticker", "")).upper().strip(),
                        str(r.get("side", "")).upper().strip(),
                    )
                    for _, r in df.iterrows()
                    if str(r.get("ticker", "")).strip() and str(r.get("side", "")).strip()
                )
                tape_metrics = _load_step114_tape_metrics(target_keys)
                step99_spot = _load_step99_spot_map()
                now_utc = pd.Timestamp.utcnow().tz_localize(None)

                for _, r in df.iterrows():
                    t = str(r.get('ticker', '')).upper().strip()
                    s = str(r.get('side', '')).upper().strip()
                    m = dict(metrics_map.get((t, s), {}))
                    tm = tape_metrics.get((t, s), {})
                    for k in ("gex", "flow", "grav", "clear", "price", "stop", "target", "state", "reason", "asof_ts"):
                        if k not in m or pd.isna(pd.to_numeric(m.get(k), errors="coerce")):
                            if k in tm:
                                m[k] = tm.get(k)
                        elif k in ("gex", "flow", "grav", "clear") and _num0(m.get(k)) == 0.0 and _num0(tm.get(k)) != 0.0:
                            m[k] = tm.get(k)

                    spot_px = _num_nan(step99_spot.get(t, math.nan))
                    tape_px = _num_nan(m.get("price", math.nan))
                    last_px = _num_nan(r.get("last_price", math.nan))
                    entry_v = _num0(r.get('entry_price', 0))
                    p, px_note = _resolve_market_price(
                        entry_px=entry_v,
                        spot_px=spot_px,
                        last_px=last_px,
                        tape_px=tape_px,
                        tape_ts=m.get("asof_ts", ""),
                        now_utc=now_utc,
                        last_ts=r.get("last_update_ts", ""),
                    )
                    # Do not present Step114 rows as live actives when the report
                    # cannot source a fresh market mark and would fall back to
                    # entry price or stale tape context.
                    if px_note:
                        continue

                    stop_v = _num0(r.get('stop_loss', m.get('stop')))
                    target_v = _num0(r.get('target_exit', m.get('target')))
                    rr = _calc_rr(s, entry_v, stop_v, target_v)
                    if p < 1.0 or (rr > 0 and rr < 0.75): continue
                    state_now = str(m.get('state', '')).upper().strip()
                    recheck = "PASS" if state_now == "CONFIRMED" else "FAIL"
                    reason = _resolve_recheck_reason(recheck, state_now, m.get('reason', 'aligned'))
                    data["active"].append({
                        "ticker": t, "side": s, "pnl": _calc_live_pnl_pct(s, entry_v, p, r.get('last_redd', 0)), "age": int(_num0(r.get('age_bdays', 0))),
                        "entry": entry_v, "market": p,
                        "stop": stop_v, "target": target_v,
                        "recheck": recheck,
                        "reason": reason, "metrics": m,
                        "news_sig": data["news_sig"].get(t, data.get("news_default", _default_news_sig())), "source": "HoneyDew Sniper"
                    })
            except: pass

    # 5. HoneyDew Candidates
    if os.path.exists(cand_path):
        try:
            df = pd.read_csv(cand_path)
            conf = df[df['signal_state'] == 'CONFIRMED'].sort_values('side_score', ascending=False).head(10)
            for _, r in conf.iterrows():
                t = r['ticker'].upper(); s = r['side'].upper()
                p = float(r['mark_price'])
                rr = _calc_rr(s, p, r.get('stop_zone'), r.get('target_zone'))
                if p < 1.0 or (rr > 0 and rr < 0.75): continue
                data["candidates"].append({
                    "ticker": t, "side": s, "score": r['side_score'], 
                    "entry": p, "market": p, "stop": r.get('stop_zone', 0), "target": r.get('target_zone', 0),
                    "state": "CONFIRMED", "reason": r.get('candidate_reason', 'aligned'),
                    "metrics": {"gex": r.get('gex_component', 0), "flow": r.get('flow_component', 0),
                                "grav": r.get('gravity_component', 0), "clear": r.get('clearance_component', 0)},
                    "news_sig": data["news_sig"].get(t, data.get("news_default", _default_news_sig())), "source": "HoneyDew Sniper"
                })
        except: pass

    # 5b. HoneyDew Core Intraday Active (fallback if combined ledger missing)
    if not combined_loaded:
        core_pos_path = os.path.join(PROJECT_ROOT, "HoneyDew/data/live/step7_core/state/active_positions.csv")
        if os.path.exists(core_pos_path):
            try:
                cdf = pd.read_csv(core_pos_path)
                print(f"REPORT_CORE_ACTIVE_FILE={core_pos_path} mtime={_fmt_file_mtime(core_pos_path)} rows={len(cdf)}")
                step99_spot = _load_step99_spot_map()
                now_utc = pd.Timestamp.utcnow().tz_localize(None)
                for _, r in cdf.iterrows():
                    t = str(r.get("ticker", "")).upper().strip()
                    s = str(r.get("side", "")).upper().strip()
                    entry_v = _num0(r.get("entry_price", 0))
                    spot_px = _num_nan(step99_spot.get(t, math.nan))
                    ledger_px = _num_nan(r.get("last_price", entry_v))
                    market_v, px_note = _resolve_market_price(
                        entry_px=entry_v,
                        spot_px=spot_px,
                        last_px=ledger_px,
                        tape_px=math.nan,
                        tape_ts="",
                        now_utc=now_utc,
                        last_ts=r.get("last_update_ts", ""),
                    )
                    stop_v = _num0(r.get("stop_loss", 0))
                    target_v = _num0(r.get("target_exit", 0))
                    rr = _calc_rr(s, entry_v, stop_v, target_v)
                    if market_v < 1.0 or (rr > 0 and rr < 0.75):
                        continue
                    fail_cnt = int(_num0(r.get("recheck_fail_count", 0)))
                    recheck = "PASS" if fail_cnt == 0 else "FAIL"
                    reason = _resolve_recheck_reason(
                        recheck,
                        "",
                        _clean_reason_text(r.get("readiness_fail_reason", ""), fallback="aligned"),
                    )
                    if px_note:
                        reason = f"{reason}; {px_note}"
                    data["active"].append({
                        "ticker": t,
                        "side": s,
                        "pnl": _calc_live_pnl_pct(s, entry_v, market_v, r.get("last_redd", 0)),
                        "age": int(_num0(r.get("age_bdays", 0))),
                        "entry": entry_v,
                        "market": market_v,
                        "stop": stop_v,
                        "target": target_v,
                        "recheck": recheck,
                        "reason": reason,
                        "metrics": {
                            "gex": 0.0,
                            "flow": 0.0,
                            "grav": 0.0,
                            "clear": 0.0,
                            "rr_model": rr,
                            "signal_class": str(r.get("signal_class", "")).upper().strip(),
                            "book": str(r.get("book", "")).upper().strip(),
                            "v6_system_id": str(r.get("v6_system_id", "")).upper().strip(),
                            "v6_system_scope": str(r.get("v6_system_scope", "")).upper().strip(),
                            "v6_version": str(r.get("v6_version", "")).strip(),
                            "is_short_to_long_converted": int(_num0(r.get("is_short_to_long_converted", 0))),
                            "v6_wr_prior": _num_nan(r.get("v6_wr_prior", math.nan)),
                            "v6_stop_loss_pct": _num_nan(r.get("v6_stop_loss_pct", math.nan)),
                            "quality_score": _num0(r.get("quality_score", math.nan)),
                            "hold_bdays": int(_num0(r.get("target_hold_bdays", 0))),
                            "planned_exit_date": str(r.get("planned_exit_date", "")).strip(),
                            "kelly_fraction": _num0(r.get("kelly_fraction", math.nan)),
                            "alloc_risk_budget_dollars": _num0(r.get("alloc_risk_budget_dollars", math.nan)),
                            "position_risk_cap_dollars": _num0(r.get("position_risk_cap_dollars", math.nan)),
                        },
                        "news_sig": data["news_sig"].get(t, data.get("news_default", _default_news_sig())),
                        "source": "HoneyDew Core",
                        "entry_ts": str(r.get("entry_ts", "")).strip(),
                        "exit_ts": "",
                    })
            except:
                pass

    # 6. Recent Exits
    exit_path = os.path.join(PROJECT_ROOT, "HoneyDew/data/live/step114/ledger/exits.csv")
    if os.path.exists(exit_path):
        try:
            df = pd.read_csv(exit_path)
            if not df.empty and "exit_ts" in df.columns:
                df["exit_ts"] = pd.to_datetime(df["exit_ts"], errors="coerce", utc=True).dt.tz_localize(None)
                cutoff = pd.Timestamp.utcnow().tz_localize(None) - pd.Timedelta(hours=EXITS_LOOKBACK_HOURS)
                df = df[df["exit_ts"] >= cutoff].sort_values("exit_ts", ascending=False)
                for _, r in df.head(10).iterrows():
                    data["recent_exits"].append({
                        "ticker": str(r.get("ticker")).upper(), "side": str(r.get("side")).upper(),
                        "reason": r.get("exit_reason", "unknown"), "redd": _num0(r.get("redd")),
                        "age": int(_num0(r.get("age_bdays"))), "price": _num0(r.get("exit_price")),
                        "pnl_usd": _num_nan(r.get("pnl_usd", math.nan)),
                        "source": "SNIPER",
                        "entry_ts": str(r.get("entry_ts", "")).strip(),
                        "exit_ts": str(r.get("exit_ts", "")).strip(),
                    })
        except: pass

    # 6b. Core recent exits (same section, same lookback)
    core_exit_path = os.path.join(PROJECT_ROOT, "HoneyDew/data/live/step7_core/ledger/exits.csv")
    if os.path.exists(core_exit_path):
        try:
            cex = pd.read_csv(core_exit_path)
            if not cex.empty and "exit_ts" in cex.columns:
                cex["exit_ts"] = pd.to_datetime(cex["exit_ts"], errors="coerce", utc=True).dt.tz_localize(None)
                cutoff = pd.Timestamp.utcnow().tz_localize(None) - pd.Timedelta(hours=EXITS_LOOKBACK_HOURS)
                cex = cex[cex["exit_ts"] >= cutoff].sort_values("exit_ts", ascending=False)
                for _, r in cex.head(10).iterrows():
                    data["recent_exits"].append({
                        "ticker": str(r.get("ticker")).upper(),
                        "side": str(r.get("side")).upper(),
                        "reason": r.get("exit_reason", "unknown"),
                        "redd": _num0(r.get("redd")),
                        "age": int(_num0(r.get("age_bdays"))),
                        "price": _num0(r.get("exit_price")),
                        "pnl_usd": _num_nan(r.get("pnl_usd", math.nan)),
                        "source": "CORE",
                        "entry_ts": str(r.get("entry_ts", "")).strip(),
                        "exit_ts": str(r.get("exit_ts", "")).strip(),
                    })
        except:
            pass

    # 7. LeapFrog Logic (latest Step05 CSV + join Step03 CSV; no parquet)
    leap_explicit = os.path.join(PROJECT_ROOT, "LeapFrog/data/outputs/step04_latest.csv")
    events_explicit = os.path.join(PROJECT_ROOT, "LeapFrog/data/outputs/step03_latest.csv")
    leap_csv_patterns = [
        os.path.join(PROJECT_ROOT, "LeapFrog/data/outputs/step04_*.csv"),
    ]
    events_csv_patterns = [
        os.path.join(PROJECT_ROOT, "LeapFrog/data/outputs/step03_*.csv"),
    ]

    leap_file = _prefer_explicit_or_latest(leap_explicit, leap_csv_patterns)
    leap_df = None
    if leap_file and os.path.exists(leap_file):
        try:
            leap_df = pd.read_csv(leap_file)
        except Exception:
            leap_df = None
    if leap_file:
        try:
            mtime = datetime.datetime.fromtimestamp(os.path.getmtime(leap_file)).isoformat()
            print(f"REPORT_LEAPFROG_SIGNALS_FILE={leap_file} mtime={mtime} rows={0 if leap_df is None else len(leap_df)}")
        except Exception:
            print(f"REPORT_LEAPFROG_SIGNALS_FILE={leap_file}")

    if leap_df is not None and not leap_df.empty:
        try:
            df = leap_df.drop_duplicates(subset=["ticker"], keep="last")

            events_file = _prefer_explicit_or_latest(events_explicit, events_csv_patterns)
            events_df = None
            if events_file and os.path.exists(events_file):
                try:
                    events_df = pd.read_csv(events_file)
                except Exception:
                    events_df = None
            if events_file:
                try:
                    mtime = datetime.datetime.fromtimestamp(os.path.getmtime(events_file)).isoformat()
                    print(f"REPORT_LEAPFROG_EVENTS_FILE={events_file} mtime={mtime} rows={0 if events_df is None else len(events_df)}")
                except Exception:
                    print(f"REPORT_LEAPFROG_EVENTS_FILE={events_file}")

            for _, r in df.iterrows():
                p = float(r.get('entry_level', 0)); stop = float(r.get('stop_level', 0)); target = float(r.get('target1', 0))
                rr = _calc_rr(r.get('side'), p, stop, target)
                if p < 1.0 or (rr > 0 and rr < 0.75):
                    continue

                headline = "n/a"
                ev_id = r.get("event_id")
                if events_df is not None and not events_df.empty and ev_id is not None and "event_id" in events_df.columns:
                    try:
                        ev = events_df.copy()
                        ev["event_id"] = ev["event_id"].astype(str)
                        ev = ev.dropna(subset=["event_id"])
                        ev = ev.drop_duplicates(subset=["event_id"], keep="last")
                        if "headline" in ev.columns:
                            h = ev.loc[ev["event_id"] == str(ev_id), "headline"]
                            if len(h) > 0:
                                headline = h.iloc[0]
                    except Exception:
                        pass

                news_sig = data["news_sig"].get(r.get('ticker'))
                if not news_sig or "NO_COVERAGE" in str(news_sig):
                    clean_head = _strip_urls(headline)
                    head_short = clean_head if len(clean_head) <= 140 else clean_head[:140] + "…"
                    news_sig = f"EVENT_DETECTED | 1 source | Latest: {head_short}"

                obj = {
                    "ticker": str(r.get('ticker', '')).upper().strip(),
                    "side": str(r.get('side', '')).upper().strip(),
                    "pnl": 0.0,
                    "age": 0,
                    "entry": p,
                    "market": p,
                    "stop": stop,
                    "target": target,
                    "recheck": "PASS",
                    "reason": "Event-Driven",
                    "warnings": str(r.get('warnings', '')).upper(),
                    "headline": headline,
                    "metrics": {
                        "strength": r.get('strength_score', 0),
                        "dilution_pct": _num_nan(r.get('dilution_pct', math.nan)),
                    },
                    "news_sig": news_sig,
                    "source": "LeapFrog",
                    "signal_state": str(r.get('signal_state', 'ACTIVE')).upper().strip()
                }

                if obj["signal_state"] == "WATCHLIST":
                    data["watchlist"].append(obj)
                else:
                    data["active"].append(obj)
        except:
            pass

    # Per-source active cap first (prevents one HoneyDew engine from hijacking all slots).
    try:
        per_source_cap = int(str(os.getenv("REPORT_ACTIVE_MAX_PER_SOURCE", "5")).strip() or "5")
    except Exception:
        per_source_cap = 5
    data["active"] = _dedupe_rows(data["active"], keys=["source", "ticker", "side", "entry_ts", "entry", "stop", "target"])
    data["active"] = _cap_active_per_source(data["active"], per_source_cap=per_source_cap)

    # Combined active list cap (default 10) ranked by RR first.
    try:
        active_cap = int(str(os.getenv("REPORT_ACTIVE_MAX", "10")).strip() or "10")
    except Exception:
        active_cap = 10
    data["active"] = _rank_and_cap_active(data["active"], max_active=active_cap)
    data["candidates"] = _dedupe_rows(data["candidates"], keys=["source", "ticker", "side"])
    data["watchlist"] = _dedupe_rows(data["watchlist"], keys=["source", "ticker", "side"])
    data["recent_exits"] = _dedupe_rows(data["recent_exits"], keys=["source", "ticker", "side", "reason"])

    # Optional overlap suppression: avoid showing the same ticker/side
    # in both candidate/active and recent exits in one email cycle.
    suppress_overlap = str(os.getenv("REPORT_SUPPRESS_EXIT_CANDIDATE_OVERLAP", "1")).strip().lower() in {"1", "true", "yes", "on"}
    if suppress_overlap and data["recent_exits"]:
        live_keys = {
            (str(x.get("ticker", "")).upper().strip(), str(x.get("side", "")).upper().strip())
            for x in (data["active"] + data["candidates"])
            if str(x.get("ticker", "")).strip() and str(x.get("side", "")).strip()
        }
        if live_keys:
            data["recent_exits"] = [
                x for x in data["recent_exits"]
                if (str(x.get("ticker", "")).upper().strip(), str(x.get("side", "")).upper().strip()) not in live_keys
            ]

    data["recent_exits"] = sorted(
        data["recent_exits"],
        key=lambda x: str(x.get("exit_ts", "")),
        reverse=True,
    )[:12]

    return data

def main():
    ap = argparse.ArgumentParser(description="Generate and optionally send the automated HoneyDew/LeapFrog report.")
    ap.add_argument("--dry-run", action="store_true", help="Render report but do not send email.")
    args = ap.parse_args()
    load_env()
    raw = get_report_data()
    earnings_map = _load_next_earnings_map(
        [x.get("ticker", "") for x in (raw.get("active", []) + raw.get("candidates", []) + raw.get("watchlist", []))],
        asof_date=datetime.date.today(),
    )
    use_ai = str(os.getenv("REPORT_USE_AI", "0")).strip().lower() in {"1", "true", "yes", "on"}
    market_summary = f"Market posture is {raw['regime']} (Score {raw['regime_score']:.1f}). {raw['regime_narrative']}"

    # Combined AI Analysis
    combined_for_ai = raw["active"] + raw["candidates"] + raw["watchlist"]
    ai_input = []
    for x in combined_for_ai:
        if x.get('source') == 'LeapFrog':
            dil = x['metrics'].get('dilution_pct', math.nan)
            dil_txt = f"{float(dil):.1f}%" if pd.notna(dil) else "n/a"
            ai_input.append(f"{x['ticker']} ({x['side']}): Strength:{x['metrics'].get('strength',0):.0f}, Dilution:{dil_txt}, Event:{x.get('headline', 'n/a')}")
        else:
            ai_input.append(f"{x['ticker']} ({x['side']}): GEX:{x['metrics'].get('gex',0):.2f}, Flow:{x['metrics'].get('flow',0):.2f}, Grav:{x['metrics'].get('grav',0):.2f}, Clear:{x['metrics'].get('clear',0):.2f}")

    reasonings = {}
    exe_summary = market_summary
    if use_ai:
        cache_path = os.path.join(PROJECT_ROOT, "utilities", "cache", "report_cache.json")
        cache = {}
        if os.path.exists(cache_path):
            try:
                with open(cache_path, "r") as f:
                    cache = json.load(f)
            except Exception:
                cache = {}

        cache_key_source = {
            "tickers": sorted([f"{x['ticker']}:{x['side']}" for x in combined_for_ai]),
            "regime": raw.get("regime", ""),
            "regime_score": raw.get("regime_score", 0),
            "ai_input": ai_input,
        }
        cache_key = hashlib.md5(json.dumps(cache_key_source, sort_keys=True).encode()).hexdigest()

        # Try to load cached results
        if cache.get("key") == cache_key:
            reasonings = cache.get("reasonings", {})
            exe_summary = _sanitize_executive_summary(cache.get("exe_summary", market_summary))
        else:
            if ai_input:
                ai_resp = call_gemini("You are a Quant Analyst. Write ONE sentence for each ticker explaining the signal. HoneyDew=Gamma/Flow, LeapFrog=Structural/News. Format: TICKER | Reasoning\n\n" + "\n".join(ai_input))
                for line in ai_resp.split("\n"):
                    if "|" in line:
                        tk, res = line.split("|", 1)
                        reasonings[tk.strip().upper()] = res.strip()

            exe_summary = _sanitize_executive_summary(
                call_gemini(
                    f"Summary: Regime {raw['regime']}, Active {len(raw['active'])}, Watchlist {len(raw['watchlist'])}. "
                    "Return exactly 2 professional sentences only. Do not include planning steps, tool usage, or preambles."
                )
            )

            new_cache = {
                "key": cache_key,
                "reasonings": reasonings,
                "exe_summary": exe_summary,
            }
            try:
                cache_dir = os.path.dirname(cache_path)
                if cache_dir and not os.path.exists(cache_dir):
                    os.makedirs(cache_dir, exist_ok=True)
                with open(cache_path, "w") as f:
                    json.dump(new_cache, f, indent=2)
            except Exception:
                pass
    
    lines = ["Executive Summary:", exe_summary + "\n", "HoneyDew & LeapFrog Active Signals"]
    if not raw["active"]: lines.append("None.")
    for i, x in enumerate(raw["active"], 1):
        rr = _calc_rr(x['side'], x['entry'], x['stop'], x['target'])
        dil = x['metrics'].get('dilution_pct', math.nan)
        dil_txt = f"{float(dil):.1f}%" if pd.notna(dil) else "n/a"
        lines.append(f"{i}. [{x['source']}] {x['ticker']} ({x['side']}): PnL {x['pnl']:+.2f}% ({x['age']}d). Entry:{_fmt_num(x['entry'])}, Market:{_fmt_num(x['market'])}, Stop:{_fmt_num(x['stop'])}, Target:{_fmt_num(x['target'])}, RR:{_fmt_rr(rr)}.")
        earn_note = _earnings_note_for_ticker(x.get("ticker"), earnings_map, max_days=5)
        reason_txt = str(x.get('reason', '')).replace('_', ' ').replace(';', ', ').strip()
        reason_txt = re.sub(r"\s+", " ", reason_txt).replace(" ,", ",")
        if reason_txt:
            reason_txt = reason_txt[0].upper() + reason_txt[1:]
        warn_txt = str(x.get('warnings', '')).strip().upper()
        state_str = f"State:[ACTIVE | Recheck:{x['recheck']} | Reason:{reason_txt}"
        if warn_txt and warn_txt not in {"NAN", "NONE", "N/A", "NA"}:
            state_str += f" | WARN: {warn_txt}"
        lines.append(f"    {state_str}]")
        if x['source'] == 'LeapFrog':
            lines.append(f"    Metrics:[Strength:{x['metrics'].get('strength',0):.0f}, Dilution:{dil_txt}] Event: {x.get('headline', 'n/a')}")
        elif x['source'] == 'HoneyDew Core':
            cls = str(x['metrics'].get('signal_class', '')).strip() or 'N/A'
            book = str(x['metrics'].get('book', '')).strip() or 'N/A'
            q = x['metrics'].get('quality_score', math.nan)
            hold = int(_num0(x['metrics'].get('hold_bdays', 0)))
            pexit = str(x['metrics'].get('planned_exit_date', '')).strip() or "n/a"
            kelly = x['metrics'].get('kelly_fraction', math.nan)
            kelly_pct = f"{float(kelly) * 100:.2f}%" if pd.notna(kelly) else "n/a"
            risk_usd = x['metrics'].get('alloc_risk_budget_dollars', math.nan)
            risk_txt = _fmt_usd(risk_usd)
            sid, ver, conv, wr, avg, maxw, maxl, stop = _core_v6_stats(x['metrics'])
            lines.append(
                f"    System:[{sid} | {ver} | Conv:{conv}] Stats:[WR:{_fmt_ratio_pct(wr, 1)}, Avg:{_fmt_ratio_pct(avg, 1, signed=True)}, "
                f"MaxW:{_fmt_ratio_pct(maxw, 1, signed=True)}, MaxL:{_fmt_ratio_pct(maxl, 1, signed=True)}, Stop:{_fmt_ratio_pct(stop, 1)}]"
            )
            lines.append(
                f"    Metrics:[Class:{cls}, Book:{book}, Q:{_fmt_num(q)}, RR:{_fmt_rr(x['metrics'].get('rr_model', 0))}, "
                f"Hold:{x['age']}/{hold}d, PlannedExit:{pexit}, Kelly:{kelly_pct}, Risk:{risk_txt}, CoreRecheck:{x['recheck']}]"
            )
            if earn_note:
                lines.append(f"    Earnings:[{earn_note}]")
        else:
            lines.append(f"    Metrics:[GEX:{x['metrics'].get('gex',0):.2f}, Flow:{x['metrics'].get('flow',0):.2f}, Grav:{x['metrics'].get('grav',0):.2f}, Clear:{x['metrics'].get('clear',0):.2f}]")
            if earn_note:
                lines.append(f"    Earnings:[{earn_note}]")
        lines.append(f"    NewsSig:[{x['news_sig']}]")
        if use_ai:
            note = _sanitize_ai_reasoning(reasonings.get(x['ticker'], ''), x['side'], x['metrics'], x['source'])
            lines.append(f"    AI Opinion: {note}\n")
        else:
            note = _fallback_ai_reason(x['side'], x['metrics'], source=x['source'])
            lines.append(f"    Model Note: {note}\n")

    lines.append("LeapFrog Watchlist (Pending Confirmation)")
    if not raw["watchlist"]: lines.append("None.\n")
    for i, x in enumerate(raw["watchlist"], 1):
        rr = _calc_rr(x['side'], x['entry'], x['stop'], x['target'])
        lines.append(f"{i}. {x['ticker']} ({x['side']}): Entry:{_fmt_num(x['entry'])}, Market:{_fmt_num(x['market'])}, Stop:{_fmt_num(x['stop'])}, Target:{_fmt_num(x['target'])}, RR:{_fmt_rr(rr)}.")
    if raw["watchlist"]:
        lines.append("")

    lines.append("HoneyDew Sniper Candidates")
    if not raw["candidates"]: lines.append("None.\n")
    for i, x in enumerate(raw["candidates"], 1):
        rr = _calc_rr(x['side'], x['entry'], x['stop'], x['target'])
        lines.append(f"{i}. {x['ticker']} ({x['side']}): Score {_fmt_num(x['score'])}. Entry:{_fmt_num(x['entry'])}, Market:{_fmt_num(x['market'])}, Stop:{_fmt_num(x['stop'])}, Target:{_fmt_num(x['target'])}, RR:{_fmt_rr(rr)}.")
    if raw["candidates"]:
        lines.append("")

    lines.append(f"HoneyDew Sniper Recent Exits ({EXITS_LOOKBACK_HOURS}h)")
    if not raw["recent_exits"]: lines.append("None.\n")
    for i, x in enumerate(raw["recent_exits"], 1):
        src = str(x.get("source", "SNIPER")).upper()
        pnl_txt = _fmt_usd(x.get("pnl_usd", math.nan))
        pnl_display = f"${pnl_txt}" if pnl_txt != "n/a" else "n/a"
        lines.append(f"{i}. [{src}] {x['ticker']} ({x['side']}): Exit {x['reason']}. REDD {x['redd']:+.2%}, PnL {pnl_display}, Age {x['age']}d, ExitPx {x['price']:.2f}.")
    if raw["recent_exits"]: lines.append("")

    final_text = "\n".join(lines)
    print(final_text)
    recipient = os.getenv("REPORT_TO_EMAIL", "bhim.mishra365@gmail.com")
    subject = f"{datetime.date.today().isoformat()} | Global Intelligence Report | Active: {len(raw['active'])} | New: {len(raw['candidates'])}"

    smtp_host = os.getenv("REPORT_SMTP_HOST", "").strip()
    smtp_port = int(os.getenv("REPORT_SMTP_PORT", "587").strip() or "587")
    smtp_user = os.getenv("REPORT_SMTP_USER", "").strip()
    smtp_pass = os.getenv("REPORT_SMTP_PASS", "").strip()
    smtp_from = os.getenv("REPORT_SMTP_FROM", "").strip() or smtp_user
    smtp_ssl = str(os.getenv("REPORT_SMTP_SSL", "")).strip().lower() in {"1", "true", "yes"}

    if not smtp_host or not smtp_user or not smtp_pass or not smtp_from:
        account_name = str(os.getenv("REPORT_APPLE_MAIL_ACCOUNT", "Bocconi")).strip() or "Bocconi"
        result = AppleMailClient(account_name=account_name).send_email(recipient, subject, final_text, sender_account=account_name)
        if not str(result).startswith("SUCCESS"):
            raise RuntimeError(
                "SMTP settings missing and Apple Mail fallback failed. "
                f"Mail account={account_name!r} result={result}"
            )
        return

    # HTML version (simple, iPhone-safe). Plain text is still attached as fallback.
    safe_lines = final_text.splitlines()

    def _render_html_report(lines):
        # Build a readable HTML email with minimal CSS for better client compatibility.
        out = []
        out.append("<html><head><meta charset='utf-8'>")
        out.append("<meta name='viewport' content='width=device-width, initial-scale=1.0'>")
        out.append("</head><body style='margin:0;padding:0;background-color:#fdf9f0;background-image:linear-gradient(135deg, #fdf9f0 0%, #fdf9f0 55%, #f5f6ff 75%, #e3eeff 100%), repeating-linear-gradient(0deg, rgba(140,170,220,0.20) 0px, rgba(140,170,220,0.20) 1px, rgba(253,249,240,0) 1px, rgba(253,249,240,0) 20px), repeating-linear-gradient(90deg, rgba(140,170,220,0.18) 0px, rgba(140,170,220,0.18) 1px, rgba(253,249,240,0) 1px, rgba(253,249,240,0) 20px);-webkit-text-size-adjust:100%;text-size-adjust:100%;'>")
        out.append("<div style='padding:18px;'>")
        out.append("<div style='max-width:800px;margin:0 auto;font-family:Helvetica,Arial,sans-serif;font-size:12px;line-height:1.35;color:#111;-webkit-text-size-adjust:100%;text-size-adjust:100%;'>")

        def esc(s):
            return html.escape(str(s or ""))

        def pretty(s):
            # Make display text cleaner without changing underlying data.
            txt = str(s or "")
            txt = txt.replace("_", " ")
            txt = re.sub(r"\s+", " ", txt).strip()
            # Normalize known all-caps tokens
            rep = {
                "NO_COVERAGE": "No coverage",
                "EVENT_DETECTED": "Event detected",
                "BULLISH": "Bullish",
                "BEARISH": "Bearish",
                "MIXED": "Mixed",
            }
            for k, v in rep.items():
                txt = txt.replace(k, v)
            # Keep common finance acronyms uppercase if present
            for k in ("PnL", "RR", "GEX", "VIX", "ATM", "CFO", "CEO"):
                txt = re.sub(rf"\b{re.escape(k.lower())}\b", k, txt, flags=re.IGNORECASE)
            return txt

        def esc_pretty(s):
            return html.escape(pretty(s))

        def badge(side):
            s = str(side or "").upper().strip()
            if s == "LONG":
                return "<span style='display:inline-block;padding:2px 8px;border-radius:999px;background:#e7f7ed;color:#0b6b2a;font-weight:700;font-size:11px;'>LONG</span>"
            if s == "SHORT":
                return "<span style='display:inline-block;padding:2px 8px;border-radius:999px;background:#fdecec;color:#8a1020;font-weight:700;font-size:11px;'>SHORT</span>"
            return f"<span style='display:inline-block;padding:2px 8px;border-radius:999px;background:#f2f2f2;color:#333;font-weight:700;font-size:11px;'>{esc(s) or 'N/A'}</span>"

        # Render line-by-line, upgrading key sections and signal lines.
        i = 0
        section_open = False
        current_section = ""
        while i < len(lines):
            line = lines[i].rstrip("\n")
            if not line.strip():
                out.append("<div style='height:10px'></div>")
                i += 1
                continue

            stripped = line.strip()
            if stripped in {"Executive Summary:", "HoneyDew & LeapFrog Active Signals", "LeapFrog Watchlist (Pending Confirmation)", "HoneyDew Sniper Recent Exits (72h)", "HoneyDew Sniper Candidates", "HoneyDew Core", "Market Sentiment"}:
                # Close any previous section when starting a new top-level area
                if stripped in {"Executive Summary:", "HoneyDew & LeapFrog Active Signals", "LeapFrog Watchlist (Pending Confirmation)", "HoneyDew Sniper Recent Exits (72h)", "HoneyDew Core", "Market Sentiment"}:
                    if section_open:
                        out.append("</section>")
                        section_open = False

                if stripped == "Executive Summary:":
                    out.append("<section style='background:#ffffff;border:1px solid #e1e7f2;border-radius:14px;padding:14px 16px;margin-bottom:14px;box-shadow:0 1px 6px rgba(16,24,40,0.04);'>")
                    out.append("<h2 style='margin:0 0 8px 0;font-size:13px;letter-spacing:0.2px;font-weight:800;'>Executive Summary</h2>")
                    section_open = True
                    current_section = "executive"
                elif stripped == "HoneyDew & LeapFrog Active Signals":
                    out.append("<section style='background:#ffffff;border:1px solid #e1e7f2;border-radius:14px;padding:14px 16px;margin-bottom:14px;box-shadow:0 1px 6px rgba(16,24,40,0.04);'>")
                    out.append("<h2 style='margin:0 0 8px 0;font-size:13px;letter-spacing:0.2px;font-weight:800;'>Active Signals</h2>")
                    section_open = True
                    current_section = "active"
                elif stripped == "LeapFrog Watchlist (Pending Confirmation)":
                    out.append("<section style='background:#ffffff;border:1px solid #e1e7f2;border-radius:14px;padding:14px 16px;margin-bottom:14px;box-shadow:0 1px 6px rgba(16,24,40,0.04);'>")
                    out.append("<h2 style='margin:0 0 8px 0;font-size:13px;letter-spacing:0.2px;font-weight:800;'>Watchlist (Pending Confirmation)</h2>")
                    out.append("<h3 style='margin:6px 0 4px 0;font-size:12px;font-weight:700;color:#334155;'>LeapFrog</h3>")
                    section_open = True
                    current_section = "watchlist"
                elif stripped == "HoneyDew Sniper Recent Exits (72h)":
                    out.append("<section style='background:#ffffff;border:1px solid #e1e7f2;border-radius:14px;padding:14px 16px;margin-bottom:14px;box-shadow:0 1px 6px rgba(16,24,40,0.04);'>")
                    out.append("<h2 style='margin:0 0 8px 0;font-size:13px;letter-spacing:0.2px;font-weight:800;'>Recent Exits</h2>")
                    section_open = True
                    current_section = "exits"
                elif stripped == "HoneyDew Core":
                    out.append("<section style='background:#ffffff;border:1px solid #e1e7f2;border-radius:14px;padding:14px 16px;margin-bottom:14px;box-shadow:0 1px 6px rgba(16,24,40,0.04);'>")
                    out.append("<h2 style='margin:0 0 8px 0;font-size:13px;letter-spacing:0.2px;font-weight:800;'>Additional Information</h2>")
                    out.append("<h3 style='margin:6px 0 4px 0;font-size:12px;font-weight:700;color:#334155;'>HoneyDew Core</h3>")
                    section_open = True
                    current_section = "additional"
                elif stripped == "HoneyDew Sniper Candidates":
                    # Attach HoneyDew Sniper under the existing Watchlist card when possible.
                    if not section_open:
                        out.append("<section style='background:#ffffff;border:1px solid #e1e7f2;border-radius:14px;padding:14px 16px;margin-bottom:14px;box-shadow:0 1px 6px rgba(16,24,40,0.04);'>")
                        out.append("<h2 style='margin:0 0 8px 0;font-size:13px;letter-spacing:0.2px;font-weight:800;'>Watchlist (Pending Confirmation)</h2>")
                        section_open = True
                    current_section = "watchlist"
                    out.append("<h3 style='margin:10px 0 4px 0;font-size:12px;font-weight:700;color:#334155;'>HoneyDew Sniper</h3>")
                elif stripped == "Market Sentiment":
                    # Market Sentiment is a subsection under Additional information
                    if not section_open:
                        out.append("<section style='background:#ffffff;border:1px solid #e1e7f2;border-radius:14px;padding:14px 16px;margin-bottom:14px;box-shadow:0 1px 6px rgba(16,24,40,0.04);'>")
                        out.append("<h2 style='margin:0 0 8px 0;font-size:13px;letter-spacing:0.2px;font-weight:800;'>Additional Information</h2>")
                        section_open = True
                    current_section = "additional"
                    out.append("<h3 style='margin:10px 0 4px 0;font-size:12px;font-weight:700;color:#334155;'>Market Sentiment</h3>")

                i += 1
                continue

            # Signal headline lines look like: "1. [LeapFrog] TICKER (SIDE): ..."
            m = re.match(r"^\s*\d+\.\s+\[(?P<src>[^\]]+)\]\s+(?P<tkr>[A-Z0-9\.\-]+)\s+\((?P<side>LONG|SHORT)\):\s*(?P<rest>.*)$", line.strip())
            if m:
                src = esc(m.group("src"))
                tkr = esc(m.group("tkr"))
                side = m.group("side")
                rest = esc(m.group("rest"))
                if current_section == "exits":
                    out.append("<div style='padding:8px 0;border-bottom:1px solid #edf2f7;'>")
                    out.append("<div style='display:flex;align-items:center;gap:10px;flex-wrap:wrap;'>")
                    out.append(f"<div style='font-weight:900;font-size:12px;letter-spacing:0.2px;'><b>{tkr}</b></div>")
                    out.append(badge(side))
                    out.append(f"<div style='color:#666;font-size:12px;'>Source: {src}</div>")
                    out.append("</div>")
                    out.append(f"<div style='margin-top:4px;color:#111;font-size:12px;'>{rest}</div>")
                    out.append("</div>")
                    i += 1
                    continue
                out.append("<div style='background:#ffffff;border:1px solid #e6e6e6;border-radius:10px;padding:12px;margin:10px 0;'>")
                out.append(f"<div style='display:flex;align-items:center;gap:10px;flex-wrap:wrap;'>")
                out.append(f"<div style='font-weight:900;font-size:12px;letter-spacing:0.2px;'><b>{tkr}</b></div>")
                out.append(badge(side))
                out.append(f"<div style='color:#666;font-size:12px;'>Source: {src}</div>")
                out.append("</div>")
                # Primary line (PnL/Entry/Stop/Target/RR)
                out.append(f"<div style='margin-top:8px;color:#111;font-size:12px;'>{rest}</div>")

                # Consume indented detail lines that follow this signal in the text report.
                details = []
                j = i + 1
                while j < len(lines):
                    nxt = lines[j]
                    if not nxt.strip():
                        j += 1
                        continue
                    # Stop if next signal or next section header
                    if re.match(r"^\s*\d+\.\s+\[", nxt) or re.match(r"^\s*\d+\.\s+[A-Z0-9\.\-]+\s+\((LONG|SHORT)\):", nxt) or nxt.strip() in {"Executive Summary:", "HoneyDew & LeapFrog Active Signals", "LeapFrog Watchlist (Pending Confirmation)", "HoneyDew Sniper Recent Exits (72h)", "HoneyDew Sniper Candidates", "HoneyDew Core", "Market Sentiment"}:
                        break
                    if nxt.startswith("    "):
                        details.append(nxt.strip())
                        j += 1
                        continue
                    break

                def _kv_row(label, value):
                    v = esc(value)
                    return f"<div style='display:flex;gap:10px;margin-top:6px;align-items:flex-start;'><div style='min-width:64px;color:#666;font-weight:800;font-size:12px;'>{esc(label)}</div><div style='white-space:pre-wrap;color:#111;font-size:12px;'>{v}</div></div>"

                state_v = ""
                metrics_v = ""
                earnings_v = ""
                news_v = ""
                ai_v = ""
                for d in details:
                    if d.startswith("State:["):
                        state_v = pretty(d[len("State:["):-1] if d.endswith("]") else d)
                    elif d.startswith("Metrics:["):
                        metrics_v = pretty(d[len("Metrics:["):-1] if d.endswith("]") else d)
                    elif d.startswith("Earnings:["):
                        earnings_v = pretty(d[len("Earnings:["):-1] if d.endswith("]") else d)
                    elif d.startswith("NewsSig:["):
                        news_v = pretty(d[len("NewsSig:["):-1] if d.endswith("]") else d)
                    elif d.startswith("AI Opinion:"):
                        ai_v = pretty(d[len("AI Opinion:"):].strip())
                    elif d.startswith("Model Note:"):
                        ai_v = pretty(d[len("Model Note:"):].strip())

                # Render rows if present
                if state_v:
                    out.append(_kv_row("State", state_v))
                if metrics_v:
                    out.append(_kv_row("Metrics", metrics_v))
                if earnings_v:
                    out.append(_kv_row("Earnings", earnings_v))
                if news_v:
                    out.append(_kv_row("News", news_v))
                if ai_v:
                    out.append(_kv_row("AI", ai_v))

                # Advance outer index to skip consumed detail lines
                i = j - 1
                out.append("</div>")
                i += 1
                continue

            # Watchlist lines look like: "1. TICKER (SIDE): ..."
            m2 = re.match(r"^\s*\d+\.\s+(?P<tkr>[A-Z0-9\.\-]+)\s+\((?P<side>LONG|SHORT)\):\s*(?P<rest>.*)$", line.strip())
            if m2:
                tkr = esc(m2.group("tkr"))
                side = m2.group("side")
                rest = esc(m2.group("rest"))
                if current_section == "watchlist":
                    out.append("<div style='padding:8px 0;border-bottom:1px solid #edf2f7;'>")
                else:
                    out.append("<div style='background:#ffffff;border:1px dashed #d9d9d9;border-radius:10px;padding:12px;margin:10px 0;'>")
                out.append(f"<div style='display:flex;align-items:center;gap:10px;flex-wrap:wrap;'>")
                out.append(f"<div style='font-weight:900;font-size:12px;letter-spacing:0.2px;'><b>{tkr}</b></div>")
                out.append(badge(side))
                out.append(f"<div style='color:#666;font-size:12px;'>Watchlist</div>")
                out.append("</div>")
                out.append(f"<div style='margin-top:4px;color:#111;font-size:12px;'>{rest}</div>")

                details = []
                j = i + 1
                while j < len(lines):
                    nxt = lines[j]
                    if not nxt.strip():
                        j += 1
                        continue
                    if re.match(r"^\s*\d+\.\s+\[", nxt) or re.match(r"^\s*\d+\.\s+[A-Z0-9\.\-]+\s+\((LONG|SHORT)\):", nxt) or nxt.strip() in {"Executive Summary:", "HoneyDew & LeapFrog Active Signals", "LeapFrog Watchlist (Pending Confirmation)", "HoneyDew Sniper Recent Exits (72h)", "HoneyDew Sniper Candidates", "HoneyDew Core", "Market Sentiment"}:
                        break
                    if nxt.startswith("    "):
                        details.append(nxt.strip())
                        j += 1
                        continue
                    break

                def _kv_row(label, value):
                    v = esc(value)
                    return f"<div style='display:flex;gap:10px;margin-top:6px;align-items:flex-start;'><div style='min-width:64px;color:#666;font-weight:800;font-size:12px;'>{esc(label)}</div><div style='white-space:pre-wrap;color:#111;font-size:12px;'>{v}</div></div>"

                state_v = ""
                metrics_v = ""
                earnings_v = ""
                news_v = ""
                ai_v = ""
                for d in details:
                    if d.startswith("State:["):
                        state_v = pretty(d[len("State:["):-1] if d.endswith("]") else d)
                    elif d.startswith("Metrics:["):
                        metrics_v = pretty(d[len("Metrics:["):-1] if d.endswith("]") else d)
                    elif d.startswith("Earnings:["):
                        earnings_v = pretty(d[len("Earnings:["):-1] if d.endswith("]") else d)
                    elif d.startswith("NewsSig:["):
                        news_v = pretty(d[len("NewsSig:["):-1] if d.endswith("]") else d)
                    elif d.startswith("AI Opinion:"):
                        ai_v = pretty(d[len("AI Opinion:"):].strip())
                    elif d.startswith("Model Note:"):
                        ai_v = pretty(d[len("Model Note:"):].strip())

                if state_v:
                    out.append(_kv_row("State", state_v))
                if metrics_v:
                    out.append(_kv_row("Metrics", metrics_v))
                if earnings_v:
                    out.append(_kv_row("Earnings", earnings_v))
                if news_v:
                    out.append(_kv_row("News", news_v))
                if ai_v:
                    out.append(_kv_row("AI", ai_v))

                i = j - 1
                out.append("</div>")
                i += 1
                continue

            # Default: render as paragraph without monospace for alignment.
            out.append(f"<div style='white-space:pre-wrap;margin:2px 0;'>{esc(line)}</div>")
            i += 1

        if section_open:
            out.append("</section>")
        out.append("</div></div></body></html>")
        return "".join(out)

    html_body = _render_html_report(safe_lines)

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = smtp_from
    msg["To"] = recipient
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=smtp_from.split("@")[1] if "@" in smtp_from else None)

    # Prevent accidental threading as a reply
    for h in ("In-Reply-To", "References"):
        if h in msg:
            del msg[h]

    msg.attach(MIMEText(final_text, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    if args.dry_run:
        print("EMAIL_DRY_RUN=1")
        return

    try:
        if smtp_ssl or smtp_port == 465:
            server = smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=30)
        else:
            server = smtplib.SMTP(smtp_host, smtp_port, timeout=30)
            server.ehlo()
            server.starttls()
        server.login(smtp_user, smtp_pass)
        server.sendmail(smtp_from, [recipient], msg.as_string())
        server.quit()
        print(f"EMAIL_SEND_SUCCESS via SMTP to={recipient}")
    except Exception as e:
        print(f"EMAIL_SEND_FAILED via SMTP to={recipient} error={e}")
        raise RuntimeError("Automated report email delivery failed.")

if __name__ == "__main__":
    main()
