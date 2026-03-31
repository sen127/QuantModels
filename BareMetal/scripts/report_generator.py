#!/usr/bin/env python3
"""
report_generator.py — Multi-Industry Professional HTML Report Generator
========================================================================
Consumes the structured JSON from any data collector script and renders
a standalone, self-contained HTML report with zero external dependencies.

Usage:
    python report_generator.py IVVD_data.json
    python report_generator.py IVVD_data.json PALI_data.json --output ./reports/
    python report_generator.py tech_data.json --theme dark

Designed to work with:
    biotech_data.py   → report_type: "biotech"  (rNPV, pipeline, FDA, trials)
    [future]          → report_type: "tech"      (DCF, ARR, Rule of 40)
    [future]          → report_type: "reit"      (NAV, Cap Rate, FFO)
    [future]          → report_type: "bank"      (P/TBV, NIM, CET1)
    [future]          → report_type: "mining"    (P/NAV, resource estimate)

The renderer inspects the JSON keys and auto-selects which sections to show.
New industries = new data collector scripts. This file never changes.
"""

import json, sys, argparse, math, webbrowser
from pathlib import Path
from datetime import datetime

# ─── COLOUR SYSTEM ───────────────────────────────────────────────────────────
# All colours live here. The HTML templates reference these by name.
PALETTE = {
    "bg_page":        "#F5F3EE",
    "bg_card":        "#FFFFFF",
    "bg_secondary":   "#F0EDE6",
    "bg_tertiary":    "#E8E4DC",
    "text_primary":   "#1A1A18",
    "text_secondary": "#5A5955",
    "text_muted":     "#8A8880",
    "border":         "rgba(26,26,24,0.10)",
    "border_strong":  "rgba(26,26,24,0.18)",
    # Semantic
    "green":  "#1D9E75", "green_bg":  "#EAF3DE", "green_text": "#2A6B1A",
    "amber":  "#BA7517", "amber_bg":  "#FAEEDA", "amber_text": "#7A4A08",
    "red":    "#C0392B", "red_bg":    "#FCEBEB", "red_text":   "#8B1A1A",
    "blue":   "#185FA5", "blue_bg":   "#E6F1FB", "blue_text":  "#0C3D6B",
    "purple": "#5B4AB5", "purple_bg": "#EEEDFE", "purple_text":"#2E2470",
    "gray":   "#5F5E5A", "gray_bg":   "#F1EFE8", "gray_text":  "#3A3935",
}

# Phase → badge colour
PHASE_COLORS = {
    "PHASE4":      ("purple", "#EEEDFE", "#2E2470"),
    "PHASE3":      ("green",  "#EAF3DE", "#2A6B1A"),
    "PHASE2":      ("amber",  "#FAEEDA", "#7A4A08"),
    "PHASE1":      ("blue",   "#E6F1FB", "#0C3D6B"),
    "EARLY_PHASE1":("blue",   "#E6F1FB", "#0C3D6B"),
    "NA":          ("gray",   "#F1EFE8", "#3A3935"),
}
STATUS_COLORS = {
    "RECRUITING":            ("green",  "#EAF3DE", "#2A6B1A"),
    "ACTIVE_NOT_RECRUITING": ("blue",   "#E6F1FB", "#0C3D6B"),
    "COMPLETED":             ("gray",   "#F1EFE8", "#3A3935"),
    "NOT_YET_RECRUITING":    ("amber",  "#FAEEDA", "#7A4A08"),
    "TERMINATED":            ("red",    "#FCEBEB", "#8B1A1A"),
    "WITHDRAWN":             ("red",    "#FCEBEB", "#8B1A1A"),
    "SUSPENDED":             ("amber",  "#FAEEDA", "#7A4A08"),
}

# ─── FORMATTERS ──────────────────────────────────────────────────────────────
def fm(val, decimals=1, suffix="auto", currency="$"):
    """Format a monetary value to readable string."""
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return "N/A"
    b = abs(val)
    sign = "−" if val < 0 else ""
    if suffix == "auto":
        if b >= 1e9: return f"{sign}{currency}{b/1e9:.{decimals}f}B"
        if b >= 1e6: return f"{sign}{currency}{b/1e6:.{decimals}f}M"
        if b >= 1e3: return f"{sign}{currency}{b/1e3:.{decimals}f}K"
        return f"{sign}{currency}{b:.2f}"
    div = {"B":1e9,"M":1e6,"K":1e3}.get(suffix,1)
    return f"{sign}{currency}{b/div:.{decimals}f}{suffix}"

def fp(val, decimals=1, sign=True):
    """Format a percentage."""
    if val is None: return "N/A"
    prefix = "+" if (sign and val >= 0) else ""
    return f"{prefix}{val:.{decimals}f}%"

def fx(val, decimals=2, currency="$"):
    """Format exact price."""
    if val is None: return "N/A"
    return f"{currency}{val:.{decimals}f}"

def fn(val, decimals=0):
    """Format a plain number with commas."""
    if val is None: return "N/A"
    return f"{val:,.{decimals}f}"

# ─── HTML PRIMITIVES ─────────────────────────────────────────────────────────
def badge(text, bg, color, border=None):
    border_style = f"border: 0.5px solid {border};" if border else ""
    return (f'<span style="display:inline-block;font-size:11px;font-weight:600;'
            f'padding:2px 9px;border-radius:999px;background:{bg};color:{color};'
            f'white-space:nowrap;{border_style}">{text}</span>')

def phase_badge(phases):
    if not phases:
        return badge("N/A", *PHASE_COLORS["NA"][1:])
    labels = {"PHASE4":"Phase 4","PHASE3":"Phase 3","PHASE2":"Phase 2",
              "PHASE1":"Phase 1","EARLY_PHASE1":"Early Ph 1","NA":"N/A"}
    order  = {"PHASE4":0,"PHASE3":1,"PHASE2":2,"PHASE1":3,"EARLY_PHASE1":4,"NA":5}
    best   = sorted(phases, key=lambda p: order.get(p,9))[0]
    _, bg, color = PHASE_COLORS.get(best, PHASE_COLORS["NA"])
    label  = " / ".join(labels.get(p,p) for p in phases)
    return badge(label, bg, color)

def status_badge(status):
    labels = {"RECRUITING":"Recruiting","ACTIVE_NOT_RECRUITING":"Active",
              "COMPLETED":"Completed","NOT_YET_RECRUITING":"Not yet open",
              "TERMINATED":"Terminated","WITHDRAWN":"Withdrawn","SUSPENDED":"Suspended"}
    _, bg, color = STATUS_COLORS.get(status, ("gray", PALETTE["gray_bg"], PALETTE["gray_text"]))
    return badge(labels.get(status, status.replace("_"," ").title()), bg, color)

def severity_badge(s):
    m = {"HIGH":(PALETTE["red_bg"],PALETTE["red_text"]),
         "MED": (PALETTE["amber_bg"],PALETTE["amber_text"]),
         "LOW": (PALETTE["gray_bg"],PALETTE["gray_text"])}
    bg, col = m.get(s, m["LOW"])
    return badge(s, bg, col)

def metric_card(label, value, sub="", value_color=None, width=""):
    vc = f"color:{value_color};" if value_color else ""
    sub_html = f'<div style="font-size:11px;color:{PALETTE["text_muted"]};margin-top:2px">{sub}</div>' if sub else ""
    w = f"min-width:{width};" if width else ""
    return f"""
    <div style="background:{PALETTE['bg_secondary']};border-radius:8px;padding:12px 14px;{w}">
      <div style="font-size:11px;color:{PALETTE['text_secondary']};margin-bottom:4px">{label}</div>
      <div style="font-size:16px;font-weight:600;{vc}">{value}</div>
      {sub_html}
    </div>"""

def section_card(content, margin_bottom="16px"):
    return f"""
    <div style="background:{PALETTE['bg_card']};border:0.5px solid {PALETTE['border']};
         border-radius:12px;padding:20px 22px;margin-bottom:{margin_bottom};">
      {content}
    </div>"""

def section_title(text):
    return (f'<div style="font-size:11px;font-weight:700;color:{PALETTE["text_muted"]};'
            f'text-transform:uppercase;letter-spacing:0.06em;margin-bottom:14px">{text}</div>')

def divider():
    return f'<hr style="border:none;border-top:0.5px solid {PALETTE["border"]};margin:14px 0">'

def upside_chip(pct, current=None, target=None, currency="$"):
    if pct is None: return ""
    color = PALETTE["green"] if pct >= 0 else PALETTE["red"]
    arrow = "↑" if pct >= 0 else "↓"
    tgt_s = f" → {currency}{target:.2f}" if target else ""
    return (f'<span style="font-size:12px;font-weight:600;color:{color};'
            f'background:{"#EAF3DE" if pct>=0 else "#FCEBEB"};'
            f'padding:2px 8px;border-radius:4px">{arrow} {fp(pct)}{tgt_s}</span>')


# ─── SECTION RENDERERS ────────────────────────────────────────────────────────
def render_header(d: dict) -> str:
    m      = d["market"]
    co     = d["company"]
    meta   = d["meta"]
    ccy    = "$" if meta["currency"] == "USD" else "CA$"
    price  = m.get("price")
    chg    = m.get("change_pct")
    wk_hi  = m.get("wk52_hi")
    wk_lo  = m.get("wk52_lo")
    ma50   = m.get("ma_50d")
    ma200  = m.get("ma_200d")

    chg_color = PALETTE["green"] if (chg or 0) >= 0 else PALETTE["red"]
    chg_str   = f'<span style="font-size:15px;color:{chg_color};font-weight:500">{fp(chg)}</span>' if chg is not None else ""

    price_vs_ma = ""
    if price and ma50 and ma200:
        above50  = price > ma50
        above200 = price > ma200
        price_vs_ma = (
            f'<span style="font-size:11px;color:{PALETTE["text_muted"]}">'
            f'{"↑" if above50 else "↓"} 50D MA {fx(ma50,2,ccy)} &nbsp;·&nbsp; '
            f'{"↑" if above200 else "↓"} 200D MA {fx(ma200,2,ccy)}</span>')

    web = co.get("website","")
    web_link = (f'<a href="{web}" style="color:{PALETTE["blue"]};font-size:12px;'
                f'text-decoration:none">{web.replace("https://","")}</a>') if web else ""

    generated = meta.get("generated_at","")[:16].replace("T"," ") + " UTC"
    exchange   = co.get("exchange","NASDAQ")
    employees  = f"· {fn(co.get('employees'))} employees " if co.get("employees") else ""

    return f"""
    <div style="margin-bottom:24px;padding-bottom:20px;border-bottom:0.5px solid {PALETTE['border']}">
      <div style="display:flex;align-items:flex-start;justify-content:space-between;flex-wrap:wrap;gap:12px">
        <div>
          <div style="display:flex;align-items:center;gap:12px;margin-bottom:6px">
            <span style="font-size:30px;font-weight:700;color:{PALETTE['text_primary']};
                         letter-spacing:-0.5px">{meta['ticker']}</span>
            <span style="font-size:15px;color:{PALETTE['text_secondary']}">{co.get('name','')}</span>
            <span style="font-size:11px;font-weight:600;padding:3px 8px;border-radius:4px;
                         background:{PALETTE['bg_secondary']};color:{PALETTE['text_muted']}">{exchange}</span>
          </div>
          <div style="font-size:12px;color:{PALETTE['text_muted']};line-height:1.8">
            {co.get('industry','')} &nbsp;·&nbsp; {co.get('address','')[:80]} 
            {employees}{web_link}
          </div>
        </div>
        <div style="text-align:right">
          <div style="display:flex;align-items:baseline;gap:10px;justify-content:flex-end">
            <span style="font-size:30px;font-weight:700;color:{PALETTE['text_primary']}">{fx(price,2,ccy)}</span>
            {chg_str}
          </div>
          <div style="font-size:12px;color:{PALETTE['text_muted']};margin-top:2px">
            52-wk: {fx(wk_lo,2,ccy)} – {fx(wk_hi,2,ccy)}
          </div>
          <div style="margin-top:4px">{price_vs_ma}</div>
        </div>
      </div>
      <div style="font-size:11px;color:{PALETTE['text_muted']};margin-top:10px">
        Generated {generated} &nbsp;·&nbsp; Sources: {', '.join(meta.get('data_sources',[]))} 
        &nbsp;·&nbsp; {meta.get('currency','USD')} terms
      </div>
    </div>"""


def render_key_metrics(d: dict) -> str:
    m    = d["market"]
    fin  = d["financials"]
    meta = d["meta"]
    ccy  = "$" if meta["currency"] == "USD" else "CA$"

    mc_color = None
    rev_color = PALETTE["green"] if (fin.get("revenue_yoy_pct") or 0) > 0 else PALETTE["red"]
    ni_color  = PALETTE["green"] if (fin.get("net_income") or -1) > 0 else PALETTE["red"]
    rq        = fin.get("runway_quarters") or 0
    rq_color  = (PALETTE["green"] if rq > 12 else PALETTE["amber"] if rq > 6 else PALETTE["red"]) if rq else None

    yoy_sub = fp(fin.get("revenue_yoy_pct"), sign=True) + " YoY" if fin.get("revenue_yoy_pct") is not None else ""
    rq_sub  = f"~{rq/4:.1f} yrs of burn" if rq else "est. from op. CF"

    cards = [
        metric_card("Market cap",        fm(m.get("market_cap")), ""),
        metric_card("Cash & equiv.",      fm(fin.get("cash")),
                    f"{fx(fin.get('cash_per_share'),2,ccy)}/share" if fin.get("cash_per_share") else "",
                    PALETTE["green"] if (fin.get("cash") or 0) > 0 else None),
        metric_card("Annual revenue",     fm(fin.get("revenue_annual")), yoy_sub, rev_color),
        metric_card("Net income",         fm(fin.get("net_income")), "", ni_color),
        metric_card("Gross margin",       fp(fin.get("gross_margin_pct"), sign=False), "TTM"),
        metric_card("EV / Revenue",       f"{fin.get('ev_rev_computed'):.1f}×" if fin.get("ev_rev_computed") else "N/A"),
        metric_card("Cash runway",        f"{rq:.0f}Q" if rq else "N/A", rq_sub, rq_color),
        metric_card("Quarterly burn",     fm(fin.get("avg_quarterly_burn")), "avg. est. op. CF",
                    PALETTE["red"] if fin.get("avg_quarterly_burn") else None),
    ]

    grid = '<div style="display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:16px">'
    grid += "".join(cards[:4]) + "</div>"
    grid += '<div style="display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:16px">'
    grid += "".join(cards[4:8]) + "</div>"
    return grid


def render_analyst(d: dict) -> str:
    m    = d["market"]
    meta = d["meta"]
    ccy  = "$" if meta["currency"] == "USD" else "CA$"

    target  = m.get("analyst_target")
    price   = m.get("price") or 0
    up_pct  = ((target - price) / price * 100) if (target and price) else None
    beta    = m.get("beta")
    pe      = m.get("pe_ratio")
    pb      = m.get("pb_ratio")
    ps      = m.get("ps_ratio_ttm")
    ev_ebit = m.get("ev_ebitda")

    up_chip = upside_chip(up_pct, price, target, ccy)

    # Reconstruct rec label from AV (no rec_key from AV directly, use upside proxy)
    if up_pct is not None:
        if up_pct > 50:   rec_lbl, rec_col = "Strong Buy",   PALETTE["green"]
        elif up_pct > 20: rec_lbl, rec_col = "Buy",          PALETTE["green"]
        elif up_pct > -5: rec_lbl, rec_col = "Hold",         PALETTE["amber"]
        else:             rec_lbl, rec_col = "Underperform", PALETTE["red"]
    else:
        rec_lbl, rec_col = "N/A", PALETTE["gray"]

    ratios = [
        ("P/E", f"{pe:.1f}×" if pe else "N/A"),
        ("P/B", f"{pb:.2f}×" if pb else "N/A"),
        ("P/S TTM", f"{ps:.2f}×" if ps else "N/A"),
        ("EV/EBITDA", f"{ev_ebit:.1f}×" if ev_ebit else "N/A"),
        ("Beta", f"{beta:.2f}" if beta else "N/A"),
    ]
    ratio_html = "".join(
        f'<div style="text-align:center">'
        f'<div style="font-size:11px;color:{PALETTE["text_muted"]}">{lbl}</div>'
        f'<div style="font-size:15px;font-weight:600">{val}</div></div>'
        for lbl, val in ratios)

    content = f"""
    {section_title("Analyst Consensus & Market Multiples")}
    <div style="display:flex;align-items:center;gap:20px;margin-bottom:14px;flex-wrap:wrap">
      <div style="background:{PALETTE['bg_secondary']};border-radius:8px;padding:12px 18px;text-align:center">
        <div style="font-size:11px;color:{PALETTE['text_muted']};margin-bottom:4px">Consensus</div>
        <div style="font-size:17px;font-weight:700;color:{rec_col}">{rec_lbl}</div>
      </div>
      <div style="background:{PALETTE['bg_secondary']};border-radius:8px;padding:12px 18px;text-align:center">
        <div style="font-size:11px;color:{PALETTE['text_muted']};margin-bottom:4px">Mean target</div>
        <div style="font-size:17px;font-weight:700">{fx(target,2,ccy) if target else 'N/A'}</div>
        <div style="margin-top:4px">{up_chip}</div>
      </div>
      <div style="flex:1;display:flex;gap:20px;justify-content:flex-end;flex-wrap:wrap">
        {ratio_html}
      </div>
    </div>"""
    return section_card(content)


def render_insider(d: dict) -> str:
    ins  = d.get("insider_activity", {})
    raw  = d.get("insider_raw", [])
    if not ins: return ""
    meta = d["meta"]
    ccy  = "$" if meta["currency"] == "USD" else "CA$"

    sig   = ins.get("net_signal","NEUTRAL")
    sig_c = {"BULLISH": PALETTE["green"], "BEARISH": PALETTE["red"],
             "NEUTRAL": PALETTE["amber"]}.get(sig, PALETTE["gray"])

    rows = ""
    for t in raw[:8]:
        typ   = str(t.get("transactionType",""))
        is_buy= typ.upper() in ("P","BUY","PURCHASE","GRANT","AWARD")
        tc    = PALETTE["green"] if is_buy else PALETTE["red"]
        shares= t.get("shares") or t.get("sharesTraded")
        price = t.get("price") or t.get("sharePrice")
        val   = (float(shares or 0) * float(price or 0))
        rows += f"""
        <tr style="border-bottom:0.5px solid {PALETTE['border']}">
          <td style="padding:7px 8px;font-size:12px">{t.get('transactionDate','')[:10]}</td>
          <td style="padding:7px 8px;font-size:12px;font-weight:500">{t.get('executive','')[:25]}</td>
          <td style="padding:7px 8px;font-size:11px;color:{PALETTE['text_muted']}">{t.get('executiveTitle','')[:20]}</td>
          <td style="padding:7px 8px;font-size:12px;color:{tc};font-weight:600">{typ}</td>
          <td style="padding:7px 8px;font-size:12px;text-align:right">{fn(float(shares)) if shares else '—'}</td>
          <td style="padding:7px 8px;font-size:12px;text-align:right">{fx(float(price),2,ccy) if price else '—'}</td>
          <td style="padding:7px 8px;font-size:12px;text-align:right;font-weight:500">{fm(val) if val else '—'}</td>
        </tr>"""

    bsr = ins.get("buy_sell_ratio")
    bsr_str = f"{bsr:.2f}×" if bsr else "—"

    content = f"""
    {section_title("Insider Transaction Activity")}
    <div style="display:flex;align-items:center;gap:16px;margin-bottom:14px;flex-wrap:wrap">
      <div style="background:{PALETTE['bg_secondary']};border-radius:8px;padding:10px 16px;text-align:center">
        <div style="font-size:11px;color:{PALETTE['text_muted']}">Net Signal</div>
        <div style="font-size:16px;font-weight:700;color:{sig_c}">{sig}</div>
      </div>
      {metric_card("Buys (value)", fm(ins.get("buy_value")), f"{ins.get('n_buys',0)} transactions", PALETTE["green"])}
      {metric_card("Sells (value)", fm(ins.get("sell_value")), f"{ins.get('n_sells',0)} transactions", PALETTE["red"])}
      {metric_card("Buy/Sell ratio", bsr_str, "by transaction value")}
    </div>
    <div style="overflow-x:auto">
    <table style="width:100%;border-collapse:collapse;font-size:12px">
      <thead>
        <tr style="background:{PALETTE['bg_secondary']}">
          <th style="padding:8px;text-align:left;font-size:11px;color:{PALETTE['text_muted']};font-weight:600">Date</th>
          <th style="padding:8px;text-align:left;font-size:11px;color:{PALETTE['text_muted']};font-weight:600">Insider</th>
          <th style="padding:8px;text-align:left;font-size:11px;color:{PALETTE['text_muted']};font-weight:600">Title</th>
          <th style="padding:8px;text-align:left;font-size:11px;color:{PALETTE['text_muted']};font-weight:600">Type</th>
          <th style="padding:8px;text-align:right;font-size:11px;color:{PALETTE['text_muted']};font-weight:600">Shares</th>
          <th style="padding:8px;text-align:right;font-size:11px;color:{PALETTE['text_muted']};font-weight:600">Price</th>
          <th style="padding:8px;text-align:right;font-size:11px;color:{PALETTE['text_muted']};font-weight:600">Value</th>
        </tr>
      </thead>
      <tbody>{rows}</tbody>
    </table>
    </div>"""
    return section_card(content)


def render_pipeline(d: dict) -> str:
    """Biotech-specific: clinical trial pipeline."""
    pipeline = d.get("pipeline", {})
    if not pipeline: return ""

    active    = pipeline.get("active_trials", [])
    completed = pipeline.get("completed_trials", [])
    terminated= pipeline.get("terminated_trials", [])
    drugs     = pipeline.get("drugs", [])
    pc        = pipeline.get("phase_counts", {})

    # Phase summary pills
    phase_labels = {"PHASE4":"Phase 4","PHASE3":"Phase 3","PHASE2":"Phase 2",
                    "PHASE1":"Phase 1","EARLY_PHASE1":"Early Ph 1","NA":"N/A"}
    order = {"PHASE4":0,"PHASE3":1,"PHASE2":2,"PHASE1":3,"EARLY_PHASE1":4,"NA":5}
    pills = ""
    for ph in sorted(pc, key=lambda p: order.get(p,9)):
        _, bg, col = PHASE_COLORS.get(ph, PHASE_COLORS["NA"])
        pills += badge(f"{phase_labels.get(ph,ph)}: {pc[ph]}", bg, col) + "&nbsp;"

    # Drug asset summary
    drug_rows = ""
    sorted_drugs = sorted(drugs,
        key=lambda d: order.get(d.get("highest_phase","NA"), 9))
    for drug in sorted_drugs[:12]:
        ph = drug.get("highest_phase","NA")
        _, bg, col = PHASE_COLORS.get(ph, PHASE_COLORS["NA"])
        conds = ", ".join(drug.get("conditions",[])[:2]) or "—"
        act   = drug.get("active_trial_count",0)
        term  = drug.get("terminated_count",0)
        drug_rows += f"""
        <tr style="border-bottom:0.5px solid {PALETTE['border']}">
          <td style="padding:8px;font-size:13px;font-weight:600;color:{PALETTE['text_primary']}">{drug['name'][:40]}</td>
          <td style="padding:8px">{badge(phase_labels.get(ph,ph), bg, col)}</td>
          <td style="padding:8px;font-size:12px;color:{PALETTE['text_secondary']}">{conds[:60]}</td>
          <td style="padding:8px;font-size:12px;text-align:center">{act}</td>
          {"<td style='padding:8px;font-size:12px;text-align:center;color:"+PALETTE['red']+"'>"+str(term)+"</td>" if term else "<td></td>"}
        </tr>"""

    # Active trial rows
    trial_rows = ""
    for t in active[:15]:
        conds = ", ".join(t.get("conditions",[])[:2]) or "—"
        drugs_str = ", ".join(t.get("interventions",[])[:2]) or "—"
        enroll= f"{fn(t.get('enrollment'))} enrolled" if t.get("enrollment") else ""
        compl = t.get("completion","")[:7]
        nct   = t.get("nct_id","")
        trial_rows += f"""
        <div style="display:flex;align-items:flex-start;gap:10px;
                    padding:10px 0;border-bottom:0.5px solid {PALETTE['border']}">
          <div style="flex:1;min-width:0">
            <div style="font-size:13px;font-weight:600;margin-bottom:3px">{drugs_str[:50]}</div>
            <div style="font-size:11px;color:{PALETTE['text_muted']}">{conds[:70]}
              {f' · {enroll}' if enroll else ''}
              {f' · Est. completion: {compl}' if compl else ''}</div>
            <div style="font-size:11px;color:{PALETTE['blue']};margin-top:2px">
              <a href="https://clinicaltrials.gov/study/{nct}" style="color:{PALETTE['blue']};
                 text-decoration:none">{nct}</a></div>
          </div>
          <div style="display:flex;flex-direction:column;gap:4px;align-items:flex-end;flex-shrink:0">
            {phase_badge(t.get("phases",[]))}
            {status_badge(t.get("status",""))}
          </div>
        </div>"""

    stats_html = f"""
    <div style="display:flex;gap:8px;margin-bottom:14px;flex-wrap:wrap">
      {metric_card("Active trials", str(len(active)), "")}
      {metric_card("Completed", str(len(completed)), "")}
      {metric_card("Terminated", str(len(terminated)), "", PALETTE["red"] if terminated else None)}
      {metric_card("Unique assets", str(len(drugs)), "")}
    </div>"""

    content = f"""
    {section_title("Clinical Pipeline")}
    <div style="margin-bottom:12px">{pills}</div>
    {stats_html}
    {"<div style='font-size:12px;font-weight:600;color:"+PALETTE['text_secondary']+";"
     "margin-bottom:8px'>Drug / Asset Summary</div>" if drug_rows else ""}
    {"<div style='overflow-x:auto;margin-bottom:16px'><table style='width:100%;border-collapse:collapse'>"
     "<thead><tr style='background:"+PALETTE['bg_secondary']+"'>"
     "<th style='padding:8px;text-align:left;font-size:11px;color:"+PALETTE['text_muted']+"'>Asset</th>"
     "<th style='padding:8px;font-size:11px;color:"+PALETTE['text_muted']+"'>Highest Phase</th>"
     "<th style='padding:8px;text-align:left;font-size:11px;color:"+PALETTE['text_muted']+"'>Indication(s)</th>"
     "<th style='padding:8px;text-align:center;font-size:11px;color:"+PALETTE['text_muted']+"'>Active Trials</th>"
     "<th style='padding:8px;text-align:center;font-size:11px;color:"+PALETTE['text_muted']+"'>Terminated</th>"
     "</tr></thead><tbody>"+drug_rows+"</tbody></table></div>" if drug_rows else ""}
    <div style="font-size:12px;font-weight:600;color:{PALETTE['text_secondary']};
                margin-bottom:8px">Active Trials Detail</div>
    {trial_rows if trial_rows else '<div style="font-size:12px;color:'+PALETTE["text_muted"]+'">No active interventional trials found.</div>'}"""
    return section_card(content)


def render_valuation(d: dict) -> str:
    val  = d.get("valuation", {})
    meta = d["meta"]
    ccy  = "$" if meta["currency"] == "USD" else "CA$"
    if not val: return ""

    method    = val.get("method","")
    price     = d["market"].get("price") or 0
    intrinsic = val.get("intrinsic_per_share", 0)
    cash_floor= val.get("cash_floor_per_share", 0)
    wacc      = val.get("wacc", 0)
    rf        = val.get("rf_rate", 0)
    signal    = val.get("signal_score", {})
    mc        = val.get("monte_carlo", {})
    scenarios = val.get("scenarios", {})

    # ── Intrinsic value header ────────────────────────────────────────
    up_pct    = val.get("upside_pct")
    up_color  = PALETTE["green"] if (up_pct or 0) >= 0 else PALETTE["red"]
    up_arrow  = "↑" if (up_pct or 0) >= 0 else "↓"

    method_label = val.get("method_label", method)

    val_header = f"""
    <div style="display:flex;align-items:flex-start;gap:20px;margin-bottom:20px;flex-wrap:wrap">
      <div style="flex:1;min-width:200px">
        <div style="font-size:11px;color:{PALETTE['text_muted']};margin-bottom:4px">Intrinsic value estimate</div>
        <div style="font-size:32px;font-weight:700;color:{PALETTE['text_primary']}">{fx(intrinsic,2,ccy)}</div>
        <div style="margin-top:6px">
          <span style="font-size:13px;color:{up_color};font-weight:600">
            {up_arrow} {fp(up_pct)} vs current {fx(price,2,ccy)}</span>
        </div>
        <div style="font-size:11px;color:{PALETTE['text_muted']};margin-top:4px">{method_label}</div>
      </div>
      <div style="display:flex;gap:10px;flex-wrap:wrap">
        {metric_card("Cash floor / share", fx(cash_floor,2,ccy), "Net cash ÷ shares")}
        {metric_card("WACC used", fp(wacc*100,1,False), f"RF={fp(rf*100,2,False)} + β×ERP")}
        {metric_card("MC median (P50)", fx(mc.get('p50'),2,ccy), "5,000 sim Monte Carlo")}
      </div>
    </div>"""

    # ── Scenario cards ────────────────────────────────────────────────
    sc_styles = {
        "bear": (PALETTE["red_bg"],   PALETTE["red_text"],   PALETTE["red"]),
        "base": (PALETTE["blue_bg"],  PALETTE["blue_text"],  PALETTE["blue"]),
        "bull": (PALETTE["green_bg"], PALETTE["green_text"], PALETTE["green"]),
    }
    sc_labels = {"bear":"Bear Case","base":"Base Case","bull":"Bull Case"}

    sc_html = '<div style="display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin-bottom:16px">'
    for key in ("bear","base","bull"):
        sc = scenarios.get(key, {})
        if not sc: continue
        bg, col, border_c = sc_styles[key]
        sp = sc.get("price", 0)
        su = sc.get("upside")
        sa = sc.get("assumptions","")
        up_s = f'<div style="font-size:11px;color:{col};margin-bottom:6px">{fp(su)} from current</div>' if su else ""
        sc_html += f"""
        <div style="background:{bg};border:0.5px solid {border_c};border-radius:10px;padding:14px">
          <div style="font-size:12px;font-weight:700;color:{col};margin-bottom:4px">{sc_labels[key]}</div>
          <div style="font-size:24px;font-weight:700;color:{col};margin-bottom:2px">{fx(sp,2,ccy)}</div>
          {up_s}
          <hr style="border:none;border-top:0.5px solid {border_c};margin:8px 0">
          <div style="font-size:11px;color:{PALETTE['text_secondary']};line-height:1.5">{sa}</div>
        </div>"""
    sc_html += "</div>"

    # ── Monte Carlo distribution bar ──────────────────────────────────
    p10 = mc.get("p10",0)
    p25 = mc.get("p25",0)
    p50 = mc.get("p50",0)
    p75 = mc.get("p75",0)
    p90 = mc.get("p90",0)
    mn  = mc.get("mean",0)
    mc_min = min(p for p in [p10,price*0.3] if p is not None)
    mc_max = max(p for p in [p90,price*3.0] if p is not None)
    mc_range = mc_max - mc_min if mc_max != mc_min else 1

    def pct_pos(v):
        return max(0, min(100, (v - mc_min) / mc_range * 100))

    price_pos = pct_pos(price)
    mc_bar = f"""
    <div style="margin-bottom:16px">
      <div style="font-size:12px;font-weight:600;color:{PALETTE['text_secondary']};
                  margin-bottom:8px">Monte Carlo Distribution ({fn(mc.get('n_simulations',0))} simulations)</div>
      <div style="position:relative;height:40px;background:{PALETTE['bg_secondary']};
                  border-radius:6px;overflow:visible;margin-bottom:8px">
        <!-- IQR band P25–P75 -->
        <div style="position:absolute;top:0;bottom:0;
                    left:{pct_pos(p25):.1f}%;width:{pct_pos(p75)-pct_pos(p25):.1f}%;
                    background:{PALETTE['blue']};opacity:0.25;border-radius:4px"></div>
        <!-- Median line -->
        <div style="position:absolute;top:4px;bottom:4px;width:2px;background:{PALETTE['blue']};
                    left:{pct_pos(p50):.1f}%;border-radius:1px"></div>
        <!-- Current price line -->
        <div style="position:absolute;top:0;bottom:0;width:2px;background:{PALETTE['red']};
                    left:{price_pos:.1f}%;border-radius:1px"></div>
      </div>
      <div style="display:flex;justify-content:space-between;font-size:11px;
                  color:{PALETTE['text_muted']}">
        <span>P10: {fx(p10,2,ccy)}</span>
        <span>P25: {fx(p25,2,ccy)}</span>
        <span style="color:{PALETTE['blue']};font-weight:600">P50: {fx(p50,2,ccy)}</span>
        <span>Mean: {fx(mn,2,ccy)}</span>
        <span>P75: {fx(p75,2,ccy)}</span>
        <span>P90: {fx(p90,2,ccy)}</span>
      </div>
      <div style="font-size:11px;color:{PALETTE['text_muted']};margin-top:4px">
        <span style="color:{PALETTE['red']};font-weight:600">─</span> Current price {fx(price,2,ccy)} &nbsp;
        <span style="color:{PALETTE['blue']};font-weight:600">─</span> P50 intrinsic &nbsp;
        <span style="background:{PALETTE['blue']};opacity:0.4;padding:0 6px">&nbsp;</span> IQR (P25–P75)
      </div>
    </div>"""

    # ── rNPV asset breakdown (if applicable) ─────────────────────────
    asset_rows = ""
    for a in val.get("asset_rnpvs", []):
        pos_pct  = a.get("pos", 0) * 100
        rn_ps    = a.get("rnpv_per_share", 0)
        peak     = a.get("peak_sales_est", 0)
        yrs      = a.get("yrs_to_approval", 0)
        phase    = a.get("phase","")
        ph_badge = phase_badge([phase])
        conds    = ", ".join(a.get("conditions",[])[:2])
        asset_rows += f"""
        <tr style="border-bottom:0.5px solid {PALETTE['border']}">
          <td style="padding:8px;font-size:13px;font-weight:600">{a['asset_name'][:35]}</td>
          <td style="padding:8px">{ph_badge}</td>
          <td style="padding:8px;font-size:11px;color:{PALETTE['text_muted']}">{conds[:40]}</td>
          <td style="padding:8px;font-size:12px;text-align:right;font-weight:500">{pos_pct:.1f}%</td>
          <td style="padding:8px;font-size:12px;text-align:right">{fm(peak)}</td>
          <td style="padding:8px;font-size:12px;text-align:right">{yrs:.1f} yrs</td>
          <td style="padding:8px;font-size:12px;text-align:right">{fm(a.get('rnpv'))}</td>
          <td style="padding:8px;font-size:13px;text-align:right;font-weight:700;
                     color:{PALETTE['blue']}">{fx(rn_ps,3,ccy)}</td>
        </tr>"""

    sotp_table = ""
    if asset_rows and "rnpv" in method:
        net_cash = val.get("net_cash",0)
        pv_burn  = val.get("pv_burn",0)
        dil_f    = val.get("dilution_factor",1)
        total_rnpv = val.get("total_pipeline_rnpv",0)
        sotp_table = f"""
        {divider()}
        <div style="font-size:12px;font-weight:600;color:{PALETTE['text_secondary']};
                    margin-bottom:8px">rNPV Asset Breakdown (BIO/Citeline 2023 PoS Curves)</div>
        <div style="overflow-x:auto;margin-bottom:12px">
        <table style="width:100%;border-collapse:collapse">
          <thead><tr style="background:{PALETTE['bg_secondary']}">
            <th style="padding:8px;text-align:left;font-size:11px;color:{PALETTE['text_muted']}">Asset</th>
            <th style="padding:8px;font-size:11px;color:{PALETTE['text_muted']}">Phase</th>
            <th style="padding:8px;text-align:left;font-size:11px;color:{PALETTE['text_muted']}">Indication</th>
            <th style="padding:8px;text-align:right;font-size:11px;color:{PALETTE['text_muted']}">PoS (TA-adj)</th>
            <th style="padding:8px;text-align:right;font-size:11px;color:{PALETTE['text_muted']}">Peak Sales Est.</th>
            <th style="padding:8px;text-align:right;font-size:11px;color:{PALETTE['text_muted']}">Yrs to Approval</th>
            <th style="padding:8px;text-align:right;font-size:11px;color:{PALETTE['text_muted']}">rNPV</th>
            <th style="padding:8px;text-align:right;font-size:11px;color:{PALETTE['text_muted']}">rNPV/Share</th>
          </tr></thead>
          <tbody>{asset_rows}</tbody>
        </table>
        </div>
        <div style="display:flex;gap:20px;font-size:12px;padding:10px;
                    background:{PALETTE['bg_secondary']};border-radius:6px;flex-wrap:wrap">
          <span>Σ Pipeline rNPV: <strong>{fm(total_rnpv)}</strong></span>
          <span>+ Net Cash: <strong>{fm(net_cash)}</strong></span>
          <span>− PV(Burn): <strong>{fm(pv_burn)}</strong></span>
          <span>× Dilution factor: <strong>{dil_f:.2f}</strong></span>
          <span style="color:{PALETTE['blue']};font-weight:700">= {fx(intrinsic,2,ccy)}/share</span>
        </div>"""

    # ── DCF schedule (if applicable) ─────────────────────────────────
    dcf_table = ""
    dcf = val.get("dcf") or (val.get("dcf_component",{}).get("dcf") if val.get("dcf_component") else None)
    if dcf and "dcf" in method:
        fcf_rows = ""
        for row in dcf.get("fcf_schedule",[]):
            fcf_rows += f"""
            <tr style="border-bottom:0.5px solid {PALETTE['border']}">
              <td style="padding:7px 8px;font-size:12px;font-weight:600">Year {row['year']}</td>
              <td style="padding:7px 8px;font-size:12px;text-align:right">{fm(row['revenue'])}</td>
              <td style="padding:7px 8px;font-size:12px;text-align:right">{fp(row['ebit_margin'],1,False)}</td>
              <td style="padding:7px 8px;font-size:12px;text-align:right">{fm(row['fcf'])}</td>
              <td style="padding:7px 8px;font-size:12px;text-align:right;
                         color:{PALETTE['blue']}">{fm(row['pv_fcf'])}</td>
            </tr>"""
        dcf_table = f"""
        {divider()}
        <div style="font-size:12px;font-weight:600;color:{PALETTE['text_secondary']};
                    margin-bottom:8px">DCF Model — 5-Year Explicit Forecast</div>
        <div style="overflow-x:auto;margin-bottom:10px">
        <table style="width:100%;border-collapse:collapse">
          <thead><tr style="background:{PALETTE['bg_secondary']}">
            <th style="padding:8px;text-align:left;font-size:11px;color:{PALETTE['text_muted']}">Period</th>
            <th style="padding:8px;text-align:right;font-size:11px;color:{PALETTE['text_muted']}">Revenue</th>
            <th style="padding:8px;text-align:right;font-size:11px;color:{PALETTE['text_muted']}">EBIT Margin</th>
            <th style="padding:8px;text-align:right;font-size:11px;color:{PALETTE['text_muted']}">FCF</th>
            <th style="padding:8px;text-align:right;font-size:11px;color:{PALETTE['text_muted']}">PV(FCF)</th>
          </tr></thead>
          <tbody>{fcf_rows}</tbody>
        </table>
        </div>
        <div style="display:flex;gap:20px;font-size:12px;padding:10px;
                    background:{PALETTE['bg_secondary']};border-radius:6px;flex-wrap:wrap">
          <span>Σ PV(FCFs): <strong>{fm(dcf.get('pv_fcfs'))}</strong></span>
          <span>PV(Terminal): <strong>{fm(dcf.get('pv_terminal'))}</strong></span>
          <span>Revenue CAGR: <strong>{fp(val.get('revenue_cagr'),1,False)}</strong></span>
          <span>TV growth: <strong>{fp(val.get('terminal_growth'),2,False)}</strong></span>
          <span>EV: <strong>{fm(dcf.get('ev'))}</strong></span>
        </div>"""

    # ── Signal Score ─────────────────────────────────────────────────
    score     = signal.get("score", 50)
    sc_label  = signal.get("label","")
    sc_color  = signal.get("color", PALETTE["amber"])
    factors   = signal.get("factors", [])

    color_map = {"green": PALETTE["green"], "red": PALETTE["red"], "amber": PALETTE["amber"]}
    factor_html = ""
    for f in factors:
        dot_c = color_map.get(f.get("color"), PALETTE["amber"])
        delta = f.get("delta", 0)
        delta_str = (f'+{delta}' if delta > 0 else str(delta))
        factor_html += f"""
        <div style="display:flex;gap:8px;align-items:flex-start;padding:4px 0;
                    border-bottom:0.5px solid {PALETTE['border']}">
          <div style="width:7px;height:7px;border-radius:50%;background:{dot_c};
                      flex-shrink:0;margin-top:5px"></div>
          <div style="flex:1;font-size:12px;color:{PALETTE['text_secondary']};
                      line-height:1.4">{f.get('text','')}</div>
          <div style="font-size:11px;font-weight:700;color:{dot_c};
                      flex-shrink:0">{delta_str}</div>
        </div>"""

    signal_html = f"""
    {divider()}
    <div style="display:flex;gap:20px;align-items:flex-start">
      <div style="flex-shrink:0;text-align:center">
        <div style="width:68px;height:68px;border-radius:50%;
                    border:3px solid {sc_color};display:flex;align-items:center;
                    justify-content:center;font-size:24px;font-weight:700;
                    color:{sc_color}">{score}</div>
        <div style="font-size:12px;font-weight:600;color:{sc_color};margin-top:6px">{sc_label}</div>
        <div style="font-size:10px;color:{PALETTE['text_muted']}">/ 100</div>
      </div>
      <div style="flex:1">{factor_html}</div>
    </div>"""

    content = f"""
    {section_title("Valuation Analysis")}
    {val_header}
    {sc_html}
    {mc_bar}
    {sotp_table}
    {dcf_table}
    {signal_html}"""
    return section_card(content)


def render_risks(d: dict) -> str:
    risks  = d.get("risk_factors", [])
    bulls  = d.get("bull_factors", [])
    if not risks and not bulls: return ""

    def risk_row(r, is_bull=False):
        if is_bull:
            dot = f'<div style="width:7px;height:7px;border-radius:50%;background:{PALETTE["green"]};flex-shrink:0;margin-top:5px"></div>'
            cat_color = PALETTE["green"]
        else:
            sev = r.get("severity","MED")
            dot_c = {  "HIGH": PALETTE["red"],
                       "MED":  PALETTE["amber"],
                       "LOW":  PALETTE["gray"]}.get(sev, PALETTE["amber"])
            dot = f'<div style="width:7px;height:7px;border-radius:50%;background:{dot_c};flex-shrink:0;margin-top:5px"></div>'
            cat_color = dot_c
        return f"""
        <div style="display:flex;gap:10px;align-items:flex-start;padding:8px 0;
                    border-bottom:0.5px solid {PALETTE['border']}">
          {dot}
          <div style="flex:1">
            <span style="font-size:11px;font-weight:600;color:{cat_color};
                         margin-right:6px">[{r.get('category','')}]</span>
            <span style="font-size:12px;color:{PALETTE['text_secondary']};line-height:1.5">
              {r.get('text','')}</span>
          </div>
          {"" if is_bull else f'<div style="flex-shrink:0">{severity_badge(r.get("severity","MED"))}</div>'}
        </div>"""

    risk_html = "".join(risk_row(r) for r in risks)
    bull_html = "".join(risk_row(r, is_bull=True) for r in bulls)

    content = f"""
    {section_title("Risk & Opportunity Assessment")}
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:20px">
      <div>
        <div style="font-size:12px;font-weight:600;color:{PALETTE['red']};
                    margin-bottom:8px">Risk Factors</div>
        {risk_html if risk_html else f'<div style="font-size:12px;color:{PALETTE["text_muted"]}">No material risks identified.</div>'}
      </div>
      <div>
        <div style="font-size:12px;font-weight:600;color:{PALETTE['green']};
                    margin-bottom:8px">Bull Factors</div>
        {bull_html if bull_html else f'<div style="font-size:12px;color:{PALETTE["text_muted"]}">No bull factors identified.</div>'}
      </div>
    </div>"""
    return section_card(content)


def render_catalysts(d: dict) -> str:
    cats = d.get("catalysts", [])
    if not cats: return ""
    rows = ""
    for c in cats[:12]:
        imp   = c.get("importance","LOW")
        ic    = {"HIGH": PALETTE["red"], "MED": PALETTE["amber"],
                 "LOW":  PALETTE["gray"]}.get(imp, PALETTE["gray"])
        ctype = c.get("type","")
        rows += f"""
        <div style="display:flex;gap:14px;align-items:flex-start;padding:8px 0;
                    border-bottom:0.5px solid {PALETTE['border']}">
          <div style="min-width:70px;font-size:11px;font-weight:600;
                      color:{ic};padding-top:1px">{c.get('date','')}</div>
          <div style="min-width:90px">
            <span style="font-size:11px;background:{PALETTE['bg_secondary']};
                         padding:1px 7px;border-radius:4px;color:{PALETTE['text_secondary']}">{ctype}</span>
          </div>
          <div style="flex:1;font-size:12px;color:{PALETTE['text_secondary']};
                      line-height:1.4">{c.get('description','')}</div>
          <div style="flex-shrink:0">{badge(imp, ic+'22', ic)}</div>
        </div>"""
    content = f"""
    {section_title("Upcoming Catalysts & Timeline")}
    {rows}"""
    return section_card(content)


def render_revenue_chart(d: dict) -> str:
    """Inline SVG bar chart of quarterly/annual revenue."""
    fin = d["financials"]
    meta = d["meta"]
    ccy = "$" if meta["currency"] == "USD" else "CA$"
    qrev = fin.get("revenue_quarterly", [])
    if not qrev: return ""

    vals   = [q["revenue"] for q in qrev if q.get("revenue")]
    if not vals: return ""
    max_v  = max(vals)
    n      = len(qrev)
    bar_w  = max(18, min(55, int(560 / max(n, 1)) - 8))
    svg_w  = 640
    svg_h  = 160
    bar_max_h = 80

    bars = ""
    x = 30
    for i, q in enumerate(qrev):
        v   = q.get("revenue") or 0
        gp  = q.get("gross_profit") or 0
        ni  = q.get("net_income") or 0
        h   = max(4, int(v / max_v * bar_max_h)) if max_v else 4
        gh  = max(2, int(gp / max_v * bar_max_h)) if (gp and max_v) else 0
        bx  = x + 4
        by  = 100 - h
        col = "#185FA5" if i == len(qrev)-1 else "#378ADD"
        gcol= "#1D9E75"
        label_v = (f"{v/1e9:.1f}B" if v >= 1e9 else f"{v/1e6:.0f}M") if v else "0"
        period  = q.get("period","")[-7:]
        bars += f"""
          <rect x="{bx}" y="{by}" width="{bar_w}" height="{h}"
                fill="{col}" rx="2"/>
          {"<rect x='"+str(bx)+"' y='"+str(100-gh)+"' width='"+str(bar_w)+"' height='"+str(gh)+"' fill='"+gcol+"' rx='2' opacity='0.6'/>" if gh else ""}
          <text x="{bx+bar_w//2}" y="{by-4}" text-anchor="middle"
                font-size="9" fill="#5A5955">{label_v}</text>
          <text x="{bx+bar_w//2}" y="115" text-anchor="middle"
                font-size="9" fill="#8A8880">{period}</text>"""
        x += bar_w + 10

    legend = (f'<text x="30" y="145" font-size="10" fill="#378ADD">■</text>'
              f'<text x="42" y="145" font-size="10" fill="#8A8880">Revenue</text>'
              f'<text x="110" y="145" font-size="10" fill="#1D9E75">■</text>'
              f'<text x="122" y="145" font-size="10" fill="#8A8880">Gross Profit</text>')

    content = f"""
    {section_title("Quarterly Revenue Trend ({ccy})")}
    <svg width="100%" viewBox="0 0 {svg_w} {svg_h}" xmlns="http://www.w3.org/2000/svg">
      <line x1="20" y1="20" x2="20" y2="102" stroke="#E8E4DC" stroke-width="0.5"/>
      <line x1="20" y1="100" x2="{svg_w-20}" y2="100" stroke="#E8E4DC" stroke-width="0.5"/>
      {bars}
      {legend}
    </svg>"""
    return section_card(content)


def render_description(d: dict) -> str:
    desc = d["company"].get("description","")
    if not desc or len(desc) < 50: return ""
    content = f"""
    {section_title("Company Overview")}
    <p style="font-size:13px;color:{PALETTE['text_secondary']};line-height:1.7;margin:0">{desc[:1000]}</p>"""
    return section_card(content)


def render_tech_kpis(d: dict) -> str:
    """Tech-specific KPI section — only shown when tech_kpis key exists."""
    kpis = d.get("tech_kpis", {})
    if not kpis: return ""
    subsector = d.get("company", {}).get("subsector", "")
    meta = d["meta"]
    ccy  = "$" if meta["currency"] == "USD" else "CA$"

    def kpi_chip(label, value, note="", color=None):
        if value is None or value == "N/A": return ""
        vc = f"color:{color};" if color else ""
        nt = f'<div style="font-size:10px;color:{PALETTE["text_muted"]};margin-top:1px">{note}</div>' if note else ""
        return f"""
        <div style="background:{PALETTE['bg_secondary']};border-radius:8px;
                    padding:10px 14px;display:inline-block;min-width:110px">
          <div style="font-size:11px;color:{PALETTE['text_muted']};margin-bottom:3px">{label}</div>
          <div style="font-size:15px;font-weight:600;{vc}">{value}</div>
          {nt}
        </div>"""

    # Rule of 40
    r40      = kpis.get("rule_of_40")
    r40_ex   = kpis.get("rule_of_40_ex_sbc")
    r40_stat = kpis.get("rule_of_40_status","")
    r40_color= (PALETTE["green"] if r40 and r40>=40 else
                PALETTE["amber"] if r40 and r40>=25 else PALETTE["red"])

    r40_html = ""
    if r40 is not None:
        bar_w = max(4, min(100, int(r40)))
        bar_color = r40_color
        r40_html = f"""
        <div style="margin-bottom:14px">
          <div style="display:flex;align-items:baseline;gap:10px;margin-bottom:6px">
            <span style="font-size:24px;font-weight:700;color:{bar_color}">{r40:.0f}</span>
            <span style="font-size:13px;color:{PALETTE['text_secondary']}">Rule of 40</span>
            {badge(r40_stat, bar_color+'22', bar_color)}
            <span style="font-size:11px;color:{PALETTE['text_muted']};margin-left:4px">
              Ex-SBC: {r40_ex:.0f}</span>
          </div>
          <div style="background:{PALETTE['bg_tertiary']};border-radius:3px;height:6px;max-width:400px">
            <div style="background:{bar_color};height:6px;border-radius:3px;
                        width:{min(100,bar_w)}%"></div>
          </div>
          <div style="font-size:10px;color:{PALETTE['text_muted']};margin-top:3px">
            = Revenue growth ({kpis.get('rule_of_40',0) - (kpis.get('fcf_margin_pct') or 0):.0f}%)
            + FCF margin ({kpis.get('fcf_margin_pct') or 0:.0f}%) &nbsp;·&nbsp;
            Benchmark: 40+ passes institutional grade</div>
        </div>"""

    # KPI grid
    chips = ""
    chips += kpi_chip("ARR Proxy", f"{ccy}{(kpis.get('arr_proxy') or 0)/1e6:.0f}M" if kpis.get("arr_proxy") else None, "Last Q × 4")
    chips += kpi_chip("NRR Proxy", f"{kpis.get('nrr_proxy'):.0f}%" if kpis.get("nrr_proxy") else None, "Est. from growth+GM",
                      PALETTE["green"] if (kpis.get("nrr_proxy") or 0) > 110 else PALETTE["amber"])
    chips += kpi_chip("FCF Margin", f"{kpis.get('fcf_margin_pct'):.1f}%" if kpis.get("fcf_margin_pct") is not None else None, "GAAP",
                      PALETTE["green"] if (kpis.get("fcf_margin_pct") or 0) > 15 else PALETTE["red"])
    chips += kpi_chip("FCF ex-SBC", f"{kpis.get('fcf_margin_ex_sbc_pct'):.1f}%" if kpis.get("fcf_margin_ex_sbc_pct") is not None else None, "Adj. for SBC",
                      PALETTE["green"] if (kpis.get("fcf_margin_ex_sbc_pct") or 0) > 10 else PALETTE["red"])
    chips += kpi_chip("SBC % Rev", f"{kpis.get('sbc_pct_rev'):.1f}%" if kpis.get("sbc_pct_rev") is not None else None, "Dilution",
                      PALETTE["red"] if (kpis.get("sbc_pct_rev") or 0) > 10 else PALETTE["green"])
    chips += kpi_chip("R&D Intensity", f"{kpis.get('rd_intensity_pct'):.0f}%" if kpis.get("rd_intensity_pct") else None, kpis.get("rd_intensity_label",""))
    chips += kpi_chip("Magic Number", str(kpis.get("magic_number_proxy")) if kpis.get("magic_number_proxy") is not None else None,
                      kpis.get("magic_number_label",""))
    chips += kpi_chip("ROIC", f"{kpis.get('roic_pct'):.0f}%" if kpis.get("roic_pct") is not None else None, "vs WACC",
                      PALETTE["green"] if (kpis.get("roic_pct") or -1) > 10 else PALETTE["red"])
    chips += kpi_chip("Rev / Employee", f"{ccy}{(kpis.get('revenue_per_employee') or 0)/1e3:.0f}K" if kpis.get("revenue_per_employee") else None)
    chips += kpi_chip("GP / Employee",  f"{ccy}{(kpis.get('gross_profit_per_employee') or 0)/1e3:.0f}K" if kpis.get("gross_profit_per_employee") else None)

    # Cycle signal for semis
    cycle_html = ""
    if subsector in ("semis","semi_equipment") and kpis.get("cycle_state"):
        cc = {"upcycle": PALETTE["green"], "midcycle": PALETTE["amber"],
              "downcycle": PALETTE["red"]}.get(kpis["cycle_state"], PALETTE["amber"])
        cycle_html = f"""
        {divider()}
        <div style="font-size:12px;font-weight:600;color:{PALETTE['text_secondary']};margin-bottom:6px">
          Semiconductor Cycle Position</div>
        <div style="display:flex;align-items:center;gap:10px">
          {badge(kpis['cycle_state'].upper(), cc+'22', cc)}
          <span style="font-size:12px;color:{PALETTE['text_secondary']}">{kpis.get('cycle_note','')}</span>
        </div>"""

    content = f"""
    {section_title(f"Technology KPIs — {subsector.replace('_',' ').title()}")}
    {r40_html}
    <div style="display:flex;flex-wrap:wrap;gap:8px;margin-bottom:8px">{chips}</div>
    {cycle_html}"""
    return section_card(content)


def render_fda(d: dict) -> str:
    fda = d.get("fda", {})
    approved = fda.get("approved_drugs", [])
    if not approved: return ""
    rows = "".join(f"""
    <div style="display:flex;gap:10px;align-items:center;padding:6px 0;
                border-bottom:0.5px solid {PALETTE['border']}">
      <div style="flex:1;font-size:13px;font-weight:600">{a.get('brand_name','')} 
        <span style="font-size:11px;font-weight:400;color:{PALETTE['text_muted']}">
          ({a.get('generic_name','')})</span></div>
      <div style="font-size:11px;color:{PALETTE['text_muted']}">{a.get('application','')}</div>
      <div style="font-size:11px;color:{PALETTE['text_muted']}">{a.get('approval_date','')[:10]}</div>
      {badge('FDA Approved', PALETTE['green_bg'], PALETTE['green_text'])}
    </div>""" for a in approved)
    content = f"""
    {section_title("FDA Approved Products")}
    {rows}"""
    return section_card(content)


# ─── MAIN HTML ASSEMBLER ────────────────────────────────────────────────────
BASE_CSS = f"""
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:-apple-system,'Segoe UI',system-ui,sans-serif;
     background:{PALETTE['bg_page']};color:{PALETTE['text_primary']};
     padding:28px 20px;max-width:1100px;margin:0 auto;line-height:1.6}}
a{{color:{PALETTE['blue']};text-decoration:none}}
a:hover{{text-decoration:underline}}
table{{border-collapse:collapse}}
th{{text-align:left;font-weight:600}}
.disclaimer{{font-size:11px;color:{PALETTE['text_muted']};
             background:{PALETTE['bg_secondary']};border-radius:8px;
             padding:12px 16px;margin-top:20px;line-height:1.6}}
.footer{{font-size:11px;color:{PALETTE['text_muted']};text-align:center;
         padding:20px 0 8px;border-top:0.5px solid {PALETTE['border']};
         margin-top:20px}}
@media(max-width:680px){{
  body{{padding:16px 12px}}
  [style*="grid-template-columns:repeat(4"]{{grid-template-columns:1fr 1fr!important}}
  [style*="grid-template-columns:repeat(3"]{{grid-template-columns:1fr!important}}
  [style*="grid-template-columns:1fr 1fr"]{{grid-template-columns:1fr!important}}
}}
</style>"""

def build_html(d: dict) -> str:
    meta   = d.get("meta", {})
    ticker = meta.get("ticker", "")
    rtype  = meta.get("report_type", "generic")
    gen    = meta.get("generated_at","")[:10]

    # Determine which sections to render based on what data exists
    sections = [
        render_header(d),
        render_key_metrics(d),
        render_analyst(d),
    ]
    if d.get("tech_kpis"):
        sections.append(render_tech_kpis(d))
    if d.get("pipeline") and d["pipeline"].get("active_trials"):
        sections.append(render_pipeline(d))
    if d.get("fda") and d["fda"].get("approved_drugs"):
        sections.append(render_fda(d))
    if d.get("financials", {}).get("revenue_quarterly"):
        sections.append(render_revenue_chart(d))
    if d.get("valuation"):
        sections.append(render_valuation(d))
    if d.get("catalysts"):
        sections.append(render_catalysts(d))
    if d.get("risk_factors") or d.get("bull_factors"):
        sections.append(render_risks(d))
    if d.get("insider_activity"):
        sections.append(render_insider(d))
    if d.get("company", {}).get("description"):
        sections.append(render_description(d))

    disclaimer = f"""
    <div class="disclaimer">
      <strong>⚠ Disclaimer:</strong> This report is generated automatically from public data sources
      and is for informational and educational purposes only. It does <strong>not</strong> constitute
      financial advice, an offer to buy or sell securities, or an investment recommendation.
      Valuation models contain assumptions and estimates that may prove materially incorrect.
      Biotech and life-science investing involves substantial risk, including total loss of capital.
      Past pipeline performance does not predict future results. Always conduct independent due
      diligence and consult a qualified financial advisor before making investment decisions.
    </div>"""

    body = "\n".join(s for s in sections if s)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{ticker} — Professional Investment Analysis | {gen}</title>
{BASE_CSS}
</head>
<body>
{body}
{disclaimer}
<div class="footer">
  {ticker} · {meta.get('currency','USD')} · {gen} · 
  Sources: {', '.join(meta.get('data_sources',[]))} · 
  Not financial advice
</div>
</body>
</html>"""


# ─── CLI ────────────────────────────────────────────────────────────────────
def main():
    p = argparse.ArgumentParser(
        description="Multi-industry HTML report generator — consumes JSON from data collector scripts",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python report_generator.py IVVD_data.json
  python report_generator.py IVVD_data.json PALI_data.json --output ./reports/
  python report_generator.py PACB_data.json --open

Note: JSON must be produced by biotech_data.py or a compatible data collector.
      The renderer auto-detects report_type from the JSON meta field.
        """)
    p.add_argument("json_files", nargs="+", help="Path(s) to JSON data file(s)")
    p.add_argument("--output", default=".",  help="Output directory (default: .)")
    p.add_argument("--open",   action="store_true", help="Auto-open in browser after generation")
    args = p.parse_args()

    out_dir = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)
    generated = []

    for jf in args.json_files:
        jpath = Path(jf)
        if not jpath.exists():
            print(f"  ✗ File not found: {jf}")
            continue
        try:
            data = json.loads(jpath.read_text(encoding="utf-8"))
            ticker = data.get("meta", {}).get("ticker", jpath.stem)
            html   = build_html(data)
            out    = out_dir / f"{ticker}_report.html"
            out.write_text(html, encoding="utf-8")
            print(f"  ✓ {ticker} → {out.resolve()}")
            generated.append(out)
            if args.open:
                webbrowser.open(f"file://{out.resolve()}")
        except Exception as e:
            print(f"  ✗ Error processing {jf}: {e}")
            import traceback; traceback.print_exc()

    print(f"\n  Done. {len(generated)} report(s) generated.")


if __name__ == "__main__":
    main()
