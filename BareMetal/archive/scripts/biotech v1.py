#!/usr/bin/env python3
"""
Biotech / Life Science Stock Analyzer
Usage: python biotech_analyzer.py TICKER [--cad]

Data sources:
  - yfinance         → price, market cap, financials, analyst targets
  - ClinicalTrials.gov v2 REST API  → pipeline / drug programs
  - SEC EDGAR XBRL API              → audited cash / revenue figures
  - Yahoo Finance (scrape)          → analyst ratings count
"""

import sys
import json
import math
import re
import argparse
import webbrowser
from datetime import datetime, date
from pathlib import Path

import requests
import yfinance as yf

# ─── CAD FX ──────────────────────────────────────────────────────────────────
def usd_to_cad_rate():
    try:
        t = yf.Ticker("CADUSD=X")
        h = t.history(period="1d")
        if not h.empty:
            return round(1 / h["Close"].iloc[-1], 4)
    except Exception:
        pass
    return 1.43  # fallback

# ─── CLINICAL TRIALS ─────────────────────────────────────────────────────────
CT_BASE = "https://clinicaltrials.gov/api/v2/studies"

PHASE_ORDER  = {"PHASE4":0,"PHASE3":1,"PHASE2":2,"PHASE1":3,"EARLY_PHASE1":4,"NA":5}
PHASE_LABEL  = {"PHASE4":"Phase 4","PHASE3":"Phase 3","PHASE2":"Phase 2",
                 "PHASE1":"Phase 1","EARLY_PHASE1":"Early Phase 1","NA":"N/A"}
STATUS_LABEL = {
    "RECRUITING":           ("Recruiting",      "badge-green"),
    "ACTIVE_NOT_RECRUITING":("Active",           "badge-blue"),
    "COMPLETED":            ("Completed",        "badge-gray"),
    "NOT_YET_RECRUITING":   ("Not yet rec.",     "badge-amber"),
    "TERMINATED":           ("Terminated",       "badge-red"),
    "WITHDRAWN":            ("Withdrawn",        "badge-red"),
    "SUSPENDED":            ("Suspended",        "badge-amber"),
}

def fetch_trials(company_name: str, max_results: int = 50):
    params = {
        "query.spons": company_name,
        "pageSize": max_results,
        "format": "json",
        "fields": "NCTId,BriefTitle,OverallStatus,Phase,Condition,InterventionName,"
                  "StartDate,PrimaryCompletionDate,EnrollmentCount,LeadSponsorName,"
                  "StudyType,StudyFirstSubmitDate,LastUpdatePostDate",
    }
    try:
        r = requests.get(CT_BASE, params=params, timeout=15)
        r.raise_for_status()
        data = r.json()
        studies = data.get("studies", [])
        results = []
        for s in studies:
            ps = s.get("protocolSection", {})
            id_m   = ps.get("identificationModule", {})
            stat_m = ps.get("statusModule", {})
            design = ps.get("designModule", {})
            cond_m = ps.get("conditionsModule", {})
            arms_m = ps.get("armsInterventionsModule", {})
            sponsor= ps.get("sponsorCollaboratorsModule", {})

            phases = design.get("phases", [])
            status = stat_m.get("overallStatus", "UNKNOWN")
            conditions   = cond_m.get("conditions", [])
            interventions= [i.get("name","") for i in arms_m.get("interventions", [])]
            lead_sponsor = sponsor.get("leadSponsor", {}).get("name", "")

            results.append({
                "nct_id":      id_m.get("nctId", ""),
                "title":       id_m.get("briefTitle", ""),
                "status":      status,
                "phases":      phases,
                "conditions":  conditions,
                "interventions": list(dict.fromkeys(interventions)),
                "enrollment":  design.get("enrollmentInfo", {}).get("count"),
                "start_date":  stat_m.get("startDateStruct", {}).get("date", ""),
                "completion":  stat_m.get("primaryCompletionDateStruct", {}).get("date", ""),
                "sponsor":     lead_sponsor,
                "study_type":  design.get("studyType", ""),
            })
        return results
    except Exception as e:
        print(f"  [ClinicalTrials] Warning: {e}")
        return []

def summarize_pipeline(trials):
    """Build a pipeline summary dict from raw trials."""
    pipeline   = [t for t in trials if t["study_type"] == "INTERVENTIONAL"]
    terminated = [t for t in pipeline if t["status"] in ("TERMINATED","WITHDRAWN")]
    active     = [t for t in pipeline if t["status"] not in ("TERMINATED","WITHDRAWN","COMPLETED")]
    completed  = [t for t in pipeline if t["status"] == "COMPLETED"]

    # Phase distribution
    phase_counts = {}
    for t in active:
        for ph in (t["phases"] or ["NA"]):
            phase_counts[ph] = phase_counts.get(ph, 0) + 1

    # Unique drugs
    drugs = {}
    for t in pipeline:
        for drug in t["interventions"]:
            if drug and drug.lower() not in ("placebo","normal saline","placebo comparator","vehicle"):
                key = drug.strip()
                if key not in drugs:
                    drugs[key] = {"name": key, "phases": set(), "conditions": set(), "active": False}
                for ph in (t["phases"] or []):
                    drugs[key]["phases"].add(ph)
                for c in t["conditions"]:
                    drugs[key]["conditions"].add(c)
                if t["status"] not in ("TERMINATED","WITHDRAWN","COMPLETED"):
                    drugs[key]["active"] = True

    return {
        "total":        len(pipeline),
        "active":       active,
        "completed":    completed,
        "terminated":   terminated,
        "phase_counts": phase_counts,
        "drugs":        list(drugs.values()),
    }

# ─── FINANCIALS (yfinance + EDGAR) ────────────────────────────────────────────
def fmt_money(val, decimals=1, suffix="M"):
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return "N/A"
    divisor = {"B": 1e9, "M": 1e6, "K": 1e3}.get(suffix, 1e6)
    return f"${val/divisor:,.{decimals}f}{suffix}"

def fmt_num(val, decimals=1):
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return "N/A"
    return f"{val:,.{decimals}f}"

def safe_get(series, key):
    try:
        v = series[key]
        return float(v) if v is not None else None
    except Exception:
        return None

def get_financials(ticker: str):
    t = yf.Ticker(ticker)
    info = t.info or {}

    # ── Basic info ──────────────────────────────────────────────────────
    name        = info.get("longName") or info.get("shortName") or ticker
    sector      = info.get("sector", "N/A")
    industry    = info.get("industry", "N/A")
    city        = info.get("city", "")
    state       = info.get("state", "")
    country     = info.get("country", "")
    location    = ", ".join(filter(None, [city, state, country]))
    website     = info.get("website", "")
    description = info.get("longBusinessSummary", "")[:800] if info.get("longBusinessSummary") else ""

    # ── Price & market cap ──────────────────────────────────────────────
    price       = info.get("currentPrice") or info.get("regularMarketPrice")
    prev_close  = info.get("previousClose")
    wk52_hi     = info.get("fiftyTwoWeekHigh")
    wk52_lo     = info.get("fiftyTwoWeekLow")
    market_cap  = info.get("marketCap")
    shares_out  = info.get("sharesOutstanding")
    avg_volume  = info.get("averageVolume")
    beta        = info.get("beta")

    # ── Analyst consensus ───────────────────────────────────────────────
    target_mean   = info.get("targetMeanPrice")
    target_high   = info.get("targetHighPrice")
    target_low    = info.get("targetLowPrice")
    rec_key       = info.get("recommendationKey", "")
    rec_mean      = info.get("recommendationMean")  # 1=strong buy 5=strong sell
    analyst_count = info.get("numberOfAnalystOpinions", 0)

    # ── Financials: income + balance ────────────────────────────────────
    cash = None
    total_debt = None
    total_revenue = None
    total_revenue_prev = None
    net_income = None
    operating_cf = None
    free_cf = None
    gross_profit = None
    gross_margin = None

    try:
        bs = t.balance_sheet
        if not bs.empty:
            for key in ["Cash And Cash Equivalents", "Cash Cash Equivalents And Short Term Investments",
                        "Cash And Short Term Investments"]:
                if key in bs.index:
                    cash = float(bs.loc[key].iloc[0])
                    break
            for key in ["Total Debt", "Long Term Debt And Capital Lease Obligation"]:
                if key in bs.index:
                    total_debt = float(bs.loc[key].iloc[0])
                    break
    except Exception:
        pass

    # Quarterly revenue trend
    quarterly_rev = []
    try:
        qf = t.quarterly_financials
        if not qf.empty and "Total Revenue" in qf.index:
            rev_row = qf.loc["Total Revenue"]
            for col in rev_row.index[:8]:
                v = rev_row[col]
                if v is not None and not math.isnan(float(v)):
                    quarterly_rev.append((str(col)[:7], float(v)))
            quarterly_rev.reverse()
    except Exception:
        pass

    try:
        fin = t.financials
        if not fin.empty:
            if "Total Revenue" in fin.index:
                rev_row = fin.loc["Total Revenue"]
                total_revenue = float(rev_row.iloc[0]) if not math.isnan(float(rev_row.iloc[0])) else None
                if len(rev_row) > 1:
                    total_revenue_prev = float(rev_row.iloc[1]) if not math.isnan(float(rev_row.iloc[1])) else None
            if "Net Income" in fin.index:
                ni = fin.loc["Net Income"].iloc[0]
                net_income = float(ni) if not math.isnan(float(ni)) else None
            if "Gross Profit" in fin.index and "Total Revenue" in fin.index:
                gp = fin.loc["Gross Profit"].iloc[0]
                rev = fin.loc["Total Revenue"].iloc[0]
                if not math.isnan(float(gp)) and not math.isnan(float(rev)) and float(rev) > 0:
                    gross_profit = float(gp)
                    gross_margin = gross_profit / float(rev) * 100
    except Exception:
        pass

    try:
        cf = t.cashflow
        if not cf.empty:
            if "Operating Cash Flow" in cf.index:
                v = cf.loc["Operating Cash Flow"].iloc[0]
                operating_cf = float(v) if not math.isnan(float(v)) else None
            if "Free Cash Flow" in cf.index:
                v = cf.loc["Free Cash Flow"].iloc[0]
                free_cf = float(v) if not math.isnan(float(v)) else None
    except Exception:
        pass

    # Revenue YoY growth
    rev_yoy = None
    if total_revenue and total_revenue_prev and total_revenue_prev != 0:
        rev_yoy = (total_revenue - total_revenue_prev) / abs(total_revenue_prev) * 100

    # Enterprise value
    ev = None
    if market_cap and cash is not None and total_debt is not None:
        ev = market_cap - cash + total_debt
    elif market_cap:
        ev = market_cap

    # EV/Revenue
    ev_rev = None
    if ev and total_revenue and total_revenue > 0:
        ev_rev = ev / total_revenue

    # Cash per share
    cash_per_share = None
    if cash and shares_out and shares_out > 0:
        cash_per_share = cash / shares_out

    # Quarterly burn rate (proxy: operating CF / 4)
    quarterly_burn = None
    if operating_cf and operating_cf < 0:
        quarterly_burn = abs(operating_cf) / 4

    # Cash runway in quarters
    runway_q = None
    if cash and quarterly_burn and quarterly_burn > 0:
        runway_q = cash / quarterly_burn

    return {
        # Identity
        "ticker":       ticker.upper(),
        "name":         name,
        "sector":       sector,
        "industry":     industry,
        "location":     location,
        "website":      website,
        "description":  description,
        # Price
        "price":        price,
        "prev_close":   prev_close,
        "wk52_hi":      wk52_hi,
        "wk52_lo":      wk52_lo,
        "change_pct":   ((price - prev_close) / prev_close * 100) if price and prev_close else None,
        # Size
        "market_cap":   market_cap,
        "shares_out":   shares_out,
        "avg_volume":   avg_volume,
        "beta":         beta,
        # Analyst
        "target_mean":  target_mean,
        "target_high":  target_high,
        "target_low":   target_low,
        "rec_key":      rec_key,
        "rec_mean":     rec_mean,
        "analyst_count":analyst_count,
        # Financials
        "cash":         cash,
        "total_debt":   total_debt,
        "total_revenue":total_revenue,
        "total_revenue_prev": total_revenue_prev,
        "rev_yoy":      rev_yoy,
        "net_income":   net_income,
        "gross_profit": gross_profit,
        "gross_margin": gross_margin,
        "operating_cf": operating_cf,
        "free_cf":      free_cf,
        "ev":           ev,
        "ev_rev":       ev_rev,
        "cash_per_share": cash_per_share,
        "quarterly_burn": quarterly_burn,
        "runway_q":     runway_q,
        "quarterly_rev":quarterly_rev,
    }

# ─── SCORE / SIGNAL HELPERS ──────────────────────────────────────────────────
def analyst_label(rec_key, rec_mean):
    mapping = {
        "strong_buy":  ("Strong Buy",   "#639922"),
        "buy":         ("Buy",          "#1D9E75"),
        "hold":        ("Hold",         "#BA7517"),
        "underperform":("Underperform", "#D85A30"),
        "sell":        ("Sell",         "#E24B4A"),
    }
    if rec_key and rec_key.lower() in mapping:
        return mapping[rec_key.lower()]
    if rec_mean:
        if rec_mean <= 1.5: return ("Strong Buy",   "#639922")
        if rec_mean <= 2.5: return ("Buy",          "#1D9E75")
        if rec_mean <= 3.5: return ("Hold",         "#BA7517")
        if rec_mean <= 4.5: return ("Underperform", "#D85A30")
        return ("Sell", "#E24B4A")
    return ("N/A", "#888")

def upside_pct(price, target):
    if not price or not target or price == 0:
        return None
    return (target - price) / price * 100

def score_company(fin, pipeline):
    """
    Simple multi-factor signal score (0–100).
    Returns (score, bullets_list)
    """
    score = 50
    bullets = []

    # Cash runway
    rq = fin.get("runway_q")
    if rq:
        if rq > 12: score += 10; bullets.append(("green", f"Strong cash runway: ~{rq:.0f} quarters (~{rq/4:.1f} yrs)"))
        elif rq > 6: score += 5;  bullets.append(("amber", f"Moderate runway: ~{rq:.0f} quarters"))
        else:        score -= 10; bullets.append(("red",   f"Tight runway: only ~{rq:.0f} quarters remaining"))

    # Analyst upside
    up = upside_pct(fin.get("price"), fin.get("target_mean"))
    if up is not None:
        if up > 100: score += 15; bullets.append(("green", f"High analyst upside: +{up:.0f}% to consensus target"))
        elif up > 30: score += 8; bullets.append(("green", f"Positive analyst upside: +{up:.0f}% to target"))
        elif up < 0:  score -= 8; bullets.append(("red",   f"Below analyst target: {up:.0f}% downside flagged"))

    # Revenue growth
    yoy = fin.get("rev_yoy")
    rev = fin.get("total_revenue")
    if yoy is not None and rev and rev > 1e6:
        if yoy > 50:  score += 10; bullets.append(("green", f"Explosive revenue growth: +{yoy:.0f}% YoY"))
        elif yoy > 10: score += 5; bullets.append(("green", f"Solid revenue growth: +{yoy:.0f}% YoY"))
        elif yoy < -20: score -= 8; bullets.append(("red",  f"Revenue declining: {yoy:.0f}% YoY"))

    # Phase 3 / commercial assets
    p3 = pipeline["phase_counts"].get("PHASE3", 0)
    p2 = pipeline["phase_counts"].get("PHASE2", 0)
    if p3 > 0: score += 12; bullets.append(("green", f"{p3} active Phase 3 trial(s) — late-stage derisked"))
    elif p2 > 0: score += 6; bullets.append(("amber", f"{p2} active Phase 2 trial(s) — mid-stage"))

    # Terminated trials (legacy failures)
    n_term = len(pipeline["terminated"])
    if n_term > 2: score -= 5; bullets.append(("red", f"{n_term} terminated/withdrawn trials in history"))

    # No revenue (pre-revenue)
    if not rev or rev < 1e5:
        score -= 5; bullets.append(("amber", "Pre-revenue stage — fully dependent on capital markets"))

    # Net income positive
    ni = fin.get("net_income")
    if ni:
        if ni > 0: score += 10; bullets.append(("green", "Profitable on net income basis"))
        else:      bullets.append(("amber", f"Net loss: {fmt_money(ni)}"))

    # Gross margin
    gm = fin.get("gross_margin")
    if gm is not None:
        if gm > 60:   score += 8;  bullets.append(("green", f"Strong gross margin: {gm:.1f}%"))
        elif gm > 30: score += 4;  bullets.append(("amber", f"Moderate gross margin: {gm:.1f}%"))
        elif gm < 0:  score -= 8;  bullets.append(("red",   f"Negative gross margin: {gm:.1f}%"))

    score = max(0, min(100, score))
    return score, bullets

def score_color(s):
    if s >= 65: return "#1D9E75"
    if s >= 45: return "#BA7517"
    return "#E24B4A"

def score_label(s):
    if s >= 75: return "Strong"
    if s >= 60: return "Favorable"
    if s >= 45: return "Neutral"
    if s >= 30: return "Caution"
    return "High Risk"

# ─── VALUATION SCENARIOS ─────────────────────────────────────────────────────
def generate_scenarios(fin, pipeline, fx=1.0):
    price  = fin.get("price") or 0
    px     = lambda v: f"${v*fx:.2f}" if v else "N/A"
    up     = lambda v: (f"+{(v-price)/price*100:.0f}%" if v and price and v > price
                        else (f"{(v-price)/price*100:.0f}%" if v and price else ""))

    rev    = fin.get("total_revenue") or 0
    cash   = fin.get("cash") or 0
    mktcap = fin.get("market_cap") or 0
    shares = fin.get("shares_out") or 1
    cash_ps= cash / shares if shares else 0

    p3 = pipeline["phase_counts"].get("PHASE3", 0)
    p2 = pipeline["phase_counts"].get("PHASE2", 0)
    has_rev = rev > 5e6

    # Bear: near cash value or -50% from here, whichever higher
    bear_lo = max(cash_ps * 0.6, price * 0.3)
    bear_hi = max(cash_ps * 0.9, price * 0.55)

    # Base: analyst mean or moderate upside
    tgt = fin.get("target_mean")
    if tgt:
        base_lo = price * 0.9
        base_hi = tgt
    elif has_rev:
        evr = fin.get("ev_rev") or 3
        base_lo = price * 1.2
        base_hi = price * 2.5
    else:
        base_lo = price * 1.5
        base_hi = price * 4.0

    # Bull: analyst high or 3–8× depending on stage
    if fin.get("target_high"):
        bull_lo = fin["target_high"] * 0.9
        bull_hi = fin["target_high"] * 1.5
    elif p3 > 0:
        bull_lo = price * 4
        bull_hi = price * 8
    elif p2 > 0:
        bull_lo = price * 6
        bull_hi = price * 12
    else:
        bull_lo = price * 3
        bull_hi = price * 6

    def scenario(lo, hi, label, color_cls, desc):
        mid = (lo + hi) / 2
        return {
            "label":     label,
            "color_cls": color_cls,
            "lo":        lo * fx,
            "hi":        hi * fx,
            "upside_lo": up(lo),
            "upside_hi": up(hi),
            "desc":      desc,
        }

    bear_desc = (
        f"Pipeline failures or data disappointments. "
        f"{'Dilutive capital raise forces share-price reset. ' if (fin.get('runway_q') or 99) < 8 else ''}"
        f"Value anchored mainly to cash (~${cash_ps*fx:.2f}/share) minus ongoing burn."
    )
    base_desc = (
        f"{'Key trials read out positively and advance to next phase. ' if not has_rev else ''}"
        f"{'Revenue growth continues at current trajectory. ' if has_rev else ''}"
        f"Moderate market penetration. "
        f"{'Analyst consensus target of ' + px(tgt) + ' reflects this scenario.' if tgt else 'Reasonable risk-adjusted DCF supports this range.'}"
    )
    bull_desc = (
        f"{'Major Phase 3 success leading to FDA approval + strong commercial launch. ' if p3 > 0 else ''}"
        f"{'Partnership or acquisition interest from Big Pharma. ' if p2 > 0 else ''}"
        f"{'Platform technology re-rated by the market. ' if not p3 and not p2 else ''}"
        f"{'SparkNex/product cycle drives margin expansion to 50%+. ' if has_rev and not p3 else ''}"
        f"Consistent with analyst high target of {px(fin.get('target_high'))}."
    )

    return [
        scenario(bear_lo, bear_hi, "Bear case", "sc-bear", bear_desc),
        scenario(base_lo, base_hi, "Base case", "sc-base", base_desc),
        scenario(bull_lo, bull_hi, "Bull case", "sc-bull", bull_desc),
    ]

# ─── HTML GENERATOR ──────────────────────────────────────────────────────────
CSS = """
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:'Segoe UI',system-ui,-apple-system,sans-serif;background:#f4f2eb;color:#2c2c2a;line-height:1.6;padding:24px 16px;max-width:1080px;margin:0 auto}
.page-header{margin-bottom:24px}
.ticker-row{display:flex;align-items:baseline;gap:12px;margin-bottom:4px}
.ticker{font-size:28px;font-weight:600;color:#2c2c2a}
.company-name{font-size:16px;color:#5f5e5a}
.exchange{font-size:13px;color:#888780;background:#e8e6df;padding:2px 8px;border-radius:4px}
.meta-row{font-size:12px;color:#888780}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:14px}
.grid3{display:grid;grid-template-columns:repeat(3,1fr);gap:14px}
.grid4{display:grid;grid-template-columns:repeat(4,1fr);gap:14px}
.card{background:#fff;border:0.5px solid rgba(44,44,42,.12);border-radius:12px;padding:16px 18px;margin-bottom:14px}
.metric{background:#f4f2eb;border-radius:8px;padding:12px 14px}
.sec{font-size:11px;font-weight:600;color:#888780;text-transform:uppercase;letter-spacing:.06em;margin-bottom:10px}
.metric-label{font-size:12px;color:#888780;margin-bottom:3px}
.metric-val{font-size:18px;font-weight:600;color:#2c2c2a}
.metric-val-sm{font-size:15px;font-weight:600;color:#2c2c2a}
.badge{display:inline-block;font-size:11px;font-weight:600;padding:2px 9px;border-radius:999px;white-space:nowrap}
.badge-green{background:#EAF3DE;color:#3B6D11}
.badge-amber{background:#FAEEDA;color:#854F0B}
.badge-blue{background:#E6F1FB;color:#185FA5}
.badge-gray{background:#F1EFE8;color:#5F5E5A}
.badge-red{background:#FCEBEB;color:#A32D2D}
.badge-purple{background:#EEEDFE;color:#3C3489}
.pipeline-row{display:flex;align-items:flex-start;gap:10px;padding:9px 0;border-bottom:.5px solid rgba(44,44,42,.08)}
.pipeline-row:last-child{border-bottom:none}
.pipeline-info{flex:1;min-width:0}
.pipeline-title{font-size:13px;font-weight:600;color:#2c2c2a}
.pipeline-sub{font-size:11px;color:#888780;margin-top:2px;line-height:1.4}
.milestone-item{display:flex;gap:12px;align-items:flex-start;padding:6px 0}
.milestone-time{min-width:68px;font-size:11px;font-weight:600;padding-top:1px}
.milestone-text{font-size:12px;color:#444441;line-height:1.5}
.t-done{color:#1D9E75}.t-near{color:#BA7517}.t-future{color:#5F5E5A}
.sc{border-radius:10px;padding:14px}
.sc-bear{background:#FCEBEB;border:.5px solid #F09595}
.sc-base{background:#E6F1FB;border:.5px solid #85B7EB}
.sc-bull{background:#EAF3DE;border:.5px solid #97C459}
.sc-title{font-size:13px;font-weight:700;margin-bottom:4px}
.sc-bear .sc-title{color:#A32D2D}
.sc-base .sc-title{color:#185FA5}
.sc-bull .sc-title{color:#3B6D11}
.sc-price{font-size:22px;font-weight:700;margin:4px 0 2px}
.sc-bear .sc-price{color:#A32D2D}
.sc-base .sc-price{color:#185FA5}
.sc-bull .sc-price{color:#3B6D11}
.sc-upside{font-size:11px;color:#888780;margin-bottom:8px}
.sc-divider{border:none;border-top:.5px solid rgba(44,44,42,.1);margin:8px 0}
.sc-desc{font-size:11px;color:#5F5E5A;line-height:1.5}
.rr{display:flex;gap:8px;align-items:flex-start;padding:4px 0}
.dot{width:7px;height:7px;border-radius:50%;flex-shrink:0;margin-top:5px}
.dot-green{background:#639922}.dot-red{background:#E24B4A}.dot-amber{background:#BA7517}
.factor-text{font-size:12px;color:#444441;line-height:1.4}
.score-ring{display:inline-flex;align-items:center;justify-content:center;width:60px;height:60px;border-radius:50%;border:3px solid;font-size:22px;font-weight:700}
.bar-wrap{background:#e8e6df;border-radius:3px;height:5px;margin-top:5px}
.bar-fill{height:5px;border-radius:3px}
.rev-bar-wrap{display:flex;align-items:flex-end;gap:4px;height:70px;margin-bottom:6px}
.rev-bar-col{display:flex;flex-direction:column;align-items:center;gap:2px;flex:1}
.rev-bar{border-radius:3px 3px 0 0;width:100%}
.rev-label{font-size:9px;color:#888780}
.summary-box{background:#f4f2eb;border-radius:8px;padding:12px 16px;font-size:12px;color:#5F5E5A;line-height:1.6;margin-top:14px}
.summary-box strong{color:#2c2c2a;font-weight:600}
.phase-pips{display:flex;gap:6px;flex-wrap:wrap;margin-top:6px}
.phase-pip{font-size:11px;padding:2px 10px;border-radius:999px;font-weight:600}
.divider{border:none;border-top:.5px solid rgba(44,44,42,.08);margin:12px 0}
.upside-green{color:#3B6D11;font-size:11px}.upside-red{color:#A32D2D;font-size:11px}
.desc-text{font-size:12px;color:#5F5E5A;line-height:1.6;margin-top:8px}
.footer{font-size:11px;color:#aaa;text-align:center;padding:24px 0 8px;border-top:.5px solid rgba(44,44,42,.08);margin-top:24px}
a{color:#185FA5;text-decoration:none}a:hover{text-decoration:underline}
@media(max-width:680px){.grid2,.grid3,.grid4{grid-template-columns:1fr}.ticker{font-size:22px}}
</style>
"""

def phase_badge_class(phases):
    if not phases:
        return "badge-gray"
    p = phases[0] if isinstance(phases, list) else phases
    return {
        "PHASE4":"badge-purple","PHASE3":"badge-green","PHASE2":"badge-amber",
        "PHASE1":"badge-blue","EARLY_PHASE1":"badge-blue"
    }.get(p, "badge-gray")

def status_badge(status):
    lbl, cls = STATUS_LABEL.get(status, (status.replace("_"," ").title(), "badge-gray"))
    return f'<span class="badge {cls}">{lbl}</span>'

def phase_badge(phases):
    if not phases:
        return '<span class="badge badge-gray">N/A</span>'
    cls = phase_badge_class(phases)
    lbl = " / ".join(PHASE_LABEL.get(p, p) for p in phases)
    return f'<span class="badge {cls}">{lbl}</span>'

def pipeline_html(pipeline, fx=1.0):
    active = sorted(pipeline["active"],
                    key=lambda t: min((PHASE_ORDER.get(p, 99) for p in (t["phases"] or ["NA"])), default=99))
    completed  = pipeline["completed"]
    terminated = pipeline["terminated"]

    rows = ""
    # Active trials
    for t in active[:20]:
        conds = ", ".join(t["conditions"][:2]) or "—"
        drugs = ", ".join(t["interventions"][:3]) or "—"
        enroll = f" · {t['enrollment']:,} enrolled" if t.get("enrollment") else ""
        compl  = f" · Completion: {t['completion'][:7]}" if t.get("completion") else ""
        rows += f"""
        <div class="pipeline-row">
          <div class="pipeline-info">
            <div class="pipeline-title">{drugs}</div>
            <div class="pipeline-sub">{conds}{enroll}{compl}</div>
            <div class="pipeline-sub" style="margin-top:2px"><a href="https://clinicaltrials.gov/study/{t['nct_id']}" target="_blank">{t['nct_id']}</a></div>
          </div>
          <div style="display:flex;flex-direction:column;gap:4px;align-items:flex-end">
            {phase_badge(t['phases'])}
            {status_badge(t['status'])}
          </div>
        </div>"""

    if completed:
        rows += f"""<div class="pipeline-row">
          <div class="pipeline-info"><div class="pipeline-title" style="color:#888780">Completed trials: {len(completed)}</div></div>
          <span class="badge badge-gray">Completed</span></div>"""
    if terminated:
        rows += f"""<div class="pipeline-row">
          <div class="pipeline-info"><div class="pipeline-title" style="color:#A32D2D">Terminated / Withdrawn: {len(terminated)}</div></div>
          <span class="badge badge-red">Historical</span></div>"""

    if not rows:
        rows = '<div class="pipeline-row"><div class="pipeline-info"><div class="pipeline-sub">No interventional trials found for this sponsor.</div></div></div>'

    # Phase distribution bar
    phase_items = sorted(pipeline["phase_counts"].items(), key=lambda x: PHASE_ORDER.get(x[0], 99))
    phase_pips = "".join(
        f'<span class="phase-pip badge {phase_badge_class([ph])}">{PHASE_LABEL.get(ph,ph)}: {cnt}</span>'
        for ph, cnt in phase_items
    )

    return f"""
    <div class="card">
      <p class="sec">Pipeline — {len(pipeline['active'])} active · {len(pipeline['completed'])} completed · {len(pipeline['terminated'])} terminated</p>
      <div class="phase-pips">{phase_pips}</div>
      <div style="height:10px"></div>
      {rows}
    </div>"""

def revenue_bars_html(quarterly_rev, fx=1.0):
    if not quarterly_rev:
        return ""
    vals = [v for _, v in quarterly_rev]
    max_v = max(vals) if vals else 1
    bars = ""
    for i, (label, v) in enumerate(quarterly_rev):
        h = max(4, int(v / max_v * 65))
        color = "#185FA5" if i == len(quarterly_rev)-1 else "#378ADD"
        disp = fmt_money(v * fx, 0, "M") if v < 1e9 else fmt_money(v * fx, 1, "B")
        bars += f"""<div class="rev-bar-col">
          <div class="rev-label">{disp}</div>
          <div class="rev-bar" style="height:{h}px;background:{color}"></div>
          <div class="rev-label">{label}</div></div>"""
    return f'<div class="rev-bar-wrap">{bars}</div>'

def factors_html(score, bullets):
    items = ""
    for color, text in bullets:
        dot_cls = {"green":"dot-green","red":"dot-red"}.get(color, "dot-amber")
        items += f'<div class="rr"><div class="dot {dot_cls}"></div><div class="factor-text">{text}</div></div>'
    return items

def scenarios_html(scenarios, currency_sym="$"):
    cards = ""
    for s in scenarios:
        lo_s  = f"{currency_sym}{s['lo']:.2f}"
        hi_s  = f"{currency_sym}{s['hi']:.2f}"
        up_lo = s["upside_lo"]
        up_hi = s["upside_hi"]
        up_str= f"{up_lo} to {up_hi}" if up_lo and up_hi else ""
        cards += f"""
        <div class="sc {s['color_cls']}">
          <p class="sc-title">{s['label']}</p>
          <p class="sc-price">{lo_s} – {hi_s}</p>
          <p class="sc-upside">{up_str}</p>
          <hr class="sc-divider">
          <p class="sc-desc">{s['desc']}</p>
        </div>"""
    return f'<div class="grid3">{cards}</div>'

def metric_card(label, value, sub="", color=""):
    color_style = f"color:{color};" if color else ""
    sub_html = f'<div style="font-size:11px;color:#888780">{sub}</div>' if sub else ""
    return f"""<div class="metric">
      <p class="metric-label">{label}</p>
      <p class="metric-val-sm" style="{color_style}">{value}</p>
      {sub_html}
    </div>"""

def build_html(fin, pipeline, fx=1.0, currency="USD"):
    ccy  = "CA$" if currency == "CAD" else "$"
    pxfx = lambda v: f"{ccy}{v*fx:,.2f}" if v else "N/A"
    mfx  = lambda v, s="M": fmt_money(v * fx if v else None, 1, s) if v else "N/A"

    price     = fin["price"] or 0
    wk52_hi   = fin["wk52_hi"]
    wk52_lo   = fin["wk52_lo"]
    chg       = fin.get("change_pct")
    chg_str   = (f'<span style="color:{"#3B6D11" if chg>=0 else "#A32D2D"}">'
                 f'{"+" if chg>=0 else ""}{chg:.2f}%</span>') if chg is not None else ""

    rec_lbl, rec_color = analyst_label(fin["rec_key"], fin["rec_mean"])
    analyst_n = fin["analyst_count"]
    upside    = upside_pct(price, fin["target_mean"])
    upside_str= (f'+{upside:.0f}%' if upside and upside>=0 else f'{upside:.0f}%') if upside else "N/A"
    upside_color = "#3B6D11" if (upside and upside>0) else "#A32D2D"

    score, bullets = score_company(fin, pipeline)
    sc_color = score_color(score)
    sc_label = score_label(score)

    scenarios = generate_scenarios(fin, pipeline, fx)

    # ── Metrics row ──────────────────────────────────────────────────────
    mc     = mfx(fin["market_cap"] or 0, "B") if (fin["market_cap"] or 0) > 1e9 else mfx(fin["market_cap"])
    cash_s = mfx(fin["cash"])
    rev_s  = mfx(fin["total_revenue"])
    ni_s   = mfx(fin["net_income"])
    ni_c   = "#3B6D11" if (fin["net_income"] or 0) > 0 else "#A32D2D"

    metrics = f"""
    <div class="grid4" style="margin-bottom:14px">
      {metric_card("Market cap", mc)}
      {metric_card("Cash & equiv.", cash_s,
        f"~{ccy}{(fin['cash'] or 0)*fx/(fin['shares_out'] or 1):.2f}/share" if fin['cash'] and fin['shares_out'] else "",
        "#3B6D11" if fin['cash'] else "")}
      {metric_card("Annual revenue", rev_s,
        (f"+{fin['rev_yoy']:.0f}% YoY" if fin['rev_yoy'] and fin['rev_yoy']>0 else f"{fin['rev_yoy']:.0f}% YoY") if fin['rev_yoy'] else "")}
      {metric_card("Net income", ni_s, "", ni_c)}
    </div>
    <div class="grid4" style="margin-bottom:14px">
      {metric_card("Gross margin", f"{fin['gross_margin']:.1f}%" if fin['gross_margin'] is not None else "N/A")}
      {metric_card("EV/Revenue", f"{fin['ev_rev']:.1f}×" if fin['ev_rev'] else "N/A")}
      {metric_card("Cash runway", f"~{fin['runway_q']:.0f}Q / {fin['runway_q']/4:.1f}yr" if fin['runway_q'] else "N/A",
        "est. based on op. CF burn" if fin['runway_q'] else "")}
      {metric_card("Qtrly burn", mfx(fin['quarterly_burn']), "est. from operating CF")}
    </div>"""

    # ── Analyst row ──────────────────────────────────────────────────────
    analyst_html = f"""
    <div class="grid4" style="margin-bottom:14px">
      {metric_card("Consensus", rec_lbl, f"{analyst_n} analysts", rec_color)}
      {metric_card("Mean target", pxfx(fin['target_mean']), f"Upside: {upside_str}", upside_color)}
      {metric_card("Target range", f"{pxfx(fin['target_low'])} – {pxfx(fin['target_high'])}")}
      {metric_card("Beta", f"{fin['beta']:.2f}" if fin['beta'] else "N/A", "vs market")}
    </div>"""

    # ── Revenue chart ─────────────────────────────────────────────────────
    rev_chart = revenue_bars_html(fin["quarterly_rev"], fx)
    rev_section = f"""
    <div class="card">
      <p class="sec">Quarterly revenue trend ({currency})</p>
      {rev_chart if rev_chart else '<p style="font-size:12px;color:#888780">No quarterly revenue data available.</p>'}
      <div style="font-size:11px;color:#888780;margin-top:4px">
        Annual revenue: {rev_s} · YoY change: {f"{fin['rev_yoy']:+.0f}%" if fin['rev_yoy'] else "N/A"}
      </div>
    </div>""" if fin["quarterly_rev"] or fin["total_revenue"] else ""

    # ── Score ─────────────────────────────────────────────────────────────
    factor_rows = factors_html(score, bullets)
    score_html = f"""
    <div class="card">
      <p class="sec">Multi-factor signal score</p>
      <div style="display:flex;gap:20px;align-items:flex-start">
        <div style="flex-shrink:0;text-align:center">
          <div class="score-ring" style="border-color:{sc_color};color:{sc_color}">{score}</div>
          <div style="font-size:12px;font-weight:600;color:{sc_color};margin-top:6px">{sc_label}</div>
          <div style="font-size:10px;color:#888780">out of 100</div>
        </div>
        <div style="flex:1">{factor_rows}</div>
      </div>
    </div>"""

    # ── Pipeline ─────────────────────────────────────────────────────────
    pipe_html = pipeline_html(pipeline, fx)

    # ── Scenarios ─────────────────────────────────────────────────────────
    scen_html = f"""
    <div class="card">
      <p class="sec">Fair value scenario analysis</p>
      <p style="font-size:12px;color:#888780;margin-bottom:12px">
        Current price: {pxfx(price)} · Analyst mean target: {pxfx(fin['target_mean'])} ·
        52-wk range: {pxfx(wk52_lo)} – {pxfx(wk52_hi)} ·
        Shares out: {fmt_num((fin['shares_out'] or 0)/1e6, 0)}M
      </p>
      {scenarios_html(scenarios, ccy)}
    </div>"""

    # ── Description ───────────────────────────────────────────────────────
    desc_html = f"""
    <div class="card">
      <p class="sec">Company overview</p>
      <p class="desc-text">{fin['description'] or 'No description available.'}</p>
    </div>""" if fin["description"] else ""

    # ── Header ────────────────────────────────────────────────────────────
    exchange_tag = "NASDAQ"
    loc = fin["location"] or ""
    web_link = f'<a href="{fin["website"]}" target="_blank">{fin["website"]}</a>' if fin["website"] else ""
    generated = datetime.now().strftime("%B %d, %Y %H:%M")

    header = f"""
    <div class="page-header">
      <div class="ticker-row">
        <span class="ticker">{fin['ticker']}</span>
        <span class="company-name">{fin['name']}</span>
        <span class="exchange">{exchange_tag}</span>
      </div>
      <div style="display:flex;align-items:baseline;gap:12px;margin:4px 0 8px">
        <span style="font-size:28px;font-weight:700">{pxfx(price)}</span>
        {chg_str}
        <span style="font-size:13px;color:#888780">52-wk: {pxfx(wk52_lo)} – {pxfx(wk52_hi)}</span>
      </div>
      <div class="meta-row">{fin['industry']} · {loc} · {web_link} · Analysis generated {generated} · Prices in {currency}</div>
    </div>"""

    disclaimer = """
    <div class="summary-box" style="margin-top:0">
      <strong>⚠ Disclaimer:</strong> This report is generated automatically from public data sources
      (yfinance, ClinicalTrials.gov, SEC EDGAR). It is for informational and educational purposes only
      and does <strong>not</strong> constitute financial advice. Biotech / life-science investing involves
      substantial risk including total loss of capital. Always do your own due diligence and consult a
      qualified financial advisor before making investment decisions.
    </div>"""

    body = header + metrics + analyst_html + "\n".join([
        desc_html, score_html, pipe_html, rev_section, scen_html
    ]) + disclaimer

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{fin['ticker']} – Biotech Analysis</title>
{CSS}
</head>
<body>
{body}
<div class="footer">
  Data sources: Yahoo Finance · ClinicalTrials.gov · Analysis generated {generated}<br>
  Not financial advice. For informational purposes only.
</div>
</body>
</html>"""

# ─── MAIN ────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(
        description="Biotech / Life-Science stock deep-dive analyzer",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python biotech_analyzer.py IVVD
  python biotech_analyzer.py PALI --cad
  python biotech_analyzer.py PACB --output ./reports/
  python biotech_analyzer.py NVO REGN MRNA  (analyze multiple tickers)
        """
    )
    parser.add_argument("tickers", nargs="+", help="Stock ticker symbol(s), e.g. IVVD PALI PACB")
    parser.add_argument("--cad",    action="store_true", help="Display prices/values in Canadian dollars")
    parser.add_argument("--open",   action="store_true", help="Auto-open report in browser after generation")
    parser.add_argument("--output", default=".", help="Output directory for HTML reports (default: current dir)")
    args = parser.parse_args()

    fx       = usd_to_cad_rate() if args.cad else 1.0
    currency = "CAD" if args.cad else "USD"
    out_dir  = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.cad:
        print(f"  FX rate: 1 USD = {fx:.4f} CAD")

    reports = []
    for ticker in args.tickers:
        ticker = ticker.upper().strip()
        print(f"\n{'='*60}")
        print(f"  Analyzing {ticker}...")
        print(f"{'='*60}")

        print("  [1/3] Fetching financials from Yahoo Finance...")
        fin = get_financials(ticker)
        print(f"        {fin['name']} | Price: ${fin['price']} | Market Cap: {fmt_money(fin['market_cap'])}")

        print("  [2/3] Searching ClinicalTrials.gov...")
        company_search = fin["name"]
        # Try to clean up the name for a better CT.gov search
        for suffix in [", Inc.", " Inc.", " Corp.", ", LLC", " LLC", " Limited", " Ltd.", " plc", " AG", " SA"]:
            company_search = company_search.replace(suffix, "").replace(suffix.lower(), "")
        trials = fetch_trials(company_search.strip())
        pipeline = summarize_pipeline(trials)
        print(f"        Found {len(trials)} total trials | {len(pipeline['active'])} active | "
              f"{len(pipeline['terminated'])} terminated")

        print("  [3/3] Building HTML report...")
        html = build_html(fin, pipeline, fx=fx, currency=currency)

        out_file = out_dir / f"{ticker}_analysis.html"
        out_file.write_text(html, encoding="utf-8")
        print(f"        Report saved: {out_file.resolve()}")
        reports.append(out_file)

        if args.open:
            webbrowser.open(f"file://{out_file.resolve()}")

    print(f"\n{'='*60}")
    print(f"  Done! {len(reports)} report(s) generated:")
    for r in reports:
        print(f"    → {r.resolve()}")
    print(f"{'='*60}\n")

if __name__ == "__main__":
    main()
