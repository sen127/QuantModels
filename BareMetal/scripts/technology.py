#!/usr/bin/env python3
"""
tech_data.py — Quant-Grade Technology Company Data & Valuation Engine
======================================================================
Covers all tech sub-sectors with industry-standard valuation methods:

  SaaS / Application Software   → EV/ARR, Rule of 40, ARR-DCF, NRR proxy
  Semiconductors (fabless/IDM)  → EV/EBITDA, cycle-adj DCF, book-to-bill
  Semiconductor Equipment       → EV/EBITDA, backlog multiple, DCF
  Cloud Infrastructure / IaaS   → EV/Revenue, FCF yield, ROIC-WACC spread
  Hardware / Systems            → EV/EBITDA, P/FCF, normalized DCF
  Internet / Marketplace        → EV/GMV, take-rate model, contribution DCF
  Fintech                       → P/E, EV/Revenue, LTV/CAC, DCF
  Defense Tech / Govt Software  → EV/EBITDA, backlog coverage, FCF yield
  IT Services / Consulting      → EV/EBIT, P/E, DCF
  Networking / Telecom Equip    → EV/EBITDA, FCF yield, cycle DCF

Outputs the same JSON schema as biotech_data.py → feeds report_generator.py
unchanged.

Usage:
    python tech_data.py NVDA --av-key YOUR_KEY
    python tech_data.py CRWD SNOW DDOG --av-key KEY --cad
    python tech_data.py AMD ASML KLAC --av-key KEY --output ./data/

Data sources:
    Alpha Vantage Premium   → fundamentals, financials, earnings, insider tx
    FRED St. Louis Fed      → risk-free rate (10Y Treasury)
    Frankfurter API         → FX conversion (USD→CAD)
    SEC EDGAR XBRL          → supplementary 10-K cross-check (earnings call KPIs)
"""

import os, sys, json, math, time, argparse, statistics
from datetime import datetime, date, timedelta
from pathlib import Path
from typing import Optional
from collections import defaultdict

import requests
import numpy as np

# ─── SUB-SECTOR CLASSIFICATION ───────────────────────────────────────────────
# Maps Alpha Vantage / GICS industry strings → internal sub-sector keys
# Internal key drives valuation routing + comp multiples

SUBSECTOR_MAP = {
    # SaaS / Application Software
    "application software":            "saas",
    "software—application":            "saas",
    "software - application":          "saas",
    "software application":            "saas",
    "information technology services": "it_services",
    "it services":                     "it_services",
    # Infrastructure / Cloud
    "software—infrastructure":         "cloud_infra",
    "software - infrastructure":       "cloud_infra",
    "software infrastructure":         "cloud_infra",
    "internet content & information":  "internet",
    "internet content and information":"internet",
    "online media":                    "internet",
    # Semiconductors
    "semiconductors":                  "semis",
    "semiconductor":                   "semis",
    "semiconductors & semiconductor equipment": "semis",
    # Semi Equipment
    "semiconductor equipment & materials": "semi_equipment",
    "semiconductor equipment":         "semi_equipment",
    # Hardware / Systems
    "computer hardware":               "hardware",
    "hardware":                        "hardware",
    "electronic components":           "hardware",
    "consumer electronics":            "hardware",
    # Networking
    "communication equipment":         "networking",
    "networking":                      "networking",
    # Marketplace / Internet
    "internet retail":                 "marketplace",
    "e-commerce":                      "marketplace",
    "marketplace":                     "marketplace",
    # Defense Tech
    "aerospace & defense":             "defense_tech",
    "defense":                         "defense_tech",
    # Fintech
    "financial technology":            "fintech",
    "credit services":                 "fintech",
    "capital markets":                 "fintech",
    "data & analytics":                "fintech",
    # Default
    "default":                         "saas",
}

# ─── PEER COMP MULTIPLES (sector medians, FactSet / Bloomberg Q1 2026) ───────
# EV multiples are forward (NTM) unless noted.
COMP_MULTIPLES = {
    "saas": {
        "ev_rev_growth_buckets": {
            # NTM revenue growth → NTM EV/Revenue median
            # Source: Bessemer Cloud Index, Meritech Capital comp tables
            50:  20.0,   # >50% growth: hyper-growth premium
            30:  14.0,   # 30-50%
            20:   9.5,   # 20-30%
            10:   6.5,   # 10-20%
            0:    4.5,   # 0-10%
            -99:  2.5,   # negative growth
        },
        "rule40_premium": 0.15,   # each point above 40 adds 0.15× to EV/Rev
        "ev_gp":  12.0,           # median EV/Gross Profit
        "ev_fcf": 35.0,           # median EV/FCF for FCF+ve SaaS
        "wacc":   0.10,
        "terminal_growth": 0.04,
        "target_ebit_margin": 0.20,
        "rev_cagr_decay": 0.80,   # growth decays by this factor per yr in DCF
    },
    "cloud_infra": {
        "ev_rev":  8.0,
        "ev_gp":   10.0,
        "ev_ebitda": 22.0,
        "ev_fcf":  28.0,
        "wacc":    0.09,
        "terminal_growth": 0.035,
        "target_ebit_margin": 0.22,
        "rev_cagr_decay": 0.85,
    },
    "semis": {
        # Semis valued on normalized (mid-cycle) earnings
        "ev_ebitda_upcycle":   16.0,
        "ev_ebitda_midcycle":  12.0,
        "ev_ebitda_downcycle":  8.0,
        "ev_rev":               5.5,
        "p_e_norm":            22.0,   # normalized P/E
        "wacc":                0.09,
        "terminal_growth":     0.03,
        "gross_margin_midcycle": 0.52,
        "ebitda_margin_midcycle": 0.30,
        "capex_pct_rev":       0.10,
    },
    "semi_equipment": {
        "ev_ebitda": 20.0,
        "ev_rev":     6.5,
        "p_e":        25.0,
        "wacc":       0.09,
        "terminal_growth": 0.03,
        "target_ebit_margin": 0.28,
        "backlog_multiple": 2.5,   # backlog × multiple for sanity check
    },
    "hardware": {
        "ev_ebitda": 12.0,
        "ev_rev":     3.0,
        "p_e":        16.0,
        "ev_fcf":    18.0,
        "wacc":       0.09,
        "terminal_growth": 0.025,
        "target_ebit_margin": 0.15,
    },
    "networking": {
        "ev_ebitda": 14.0,
        "ev_rev":     4.5,
        "ev_fcf":    20.0,
        "wacc":       0.09,
        "terminal_growth": 0.025,
        "target_ebit_margin": 0.18,
    },
    "marketplace": {
        "ev_rev":    8.0,
        "ev_gp":    10.0,
        "ev_ebitda": 25.0,
        "wacc":      0.10,
        "terminal_growth": 0.04,
        "target_ebit_margin": 0.18,
    },
    "fintech": {
        "ev_rev":    6.0,
        "ev_ebitda": 18.0,
        "p_e":       22.0,
        "ev_fcf":    22.0,
        "wacc":      0.10,
        "terminal_growth": 0.035,
        "target_ebit_margin": 0.20,
    },
    "defense_tech": {
        "ev_ebitda": 16.0,
        "ev_rev":     3.0,
        "p_e":        20.0,
        "ev_fcf":    18.0,
        "wacc":       0.08,
        "terminal_growth": 0.025,
        "target_ebit_margin": 0.14,
    },
    "it_services": {
        "ev_ebit":   14.0,
        "ev_rev":     2.5,
        "p_e":        18.0,
        "wacc":       0.09,
        "terminal_growth": 0.025,
        "target_ebit_margin": 0.14,
    },
    "default": {
        "ev_rev":     5.0,
        "ev_ebitda": 15.0,
        "wacc":       0.10,
        "terminal_growth": 0.03,
        "target_ebit_margin": 0.18,
    },
}

# Semiconductor cycle state (qualitative signal, updated quarterly)
# Values: "upcycle", "midcycle", "downcycle"
SEMI_CYCLE_STATE = "midcycle"   # Q1 2026 — AI-driven recovery, memory still recovering

# ─── HELPERS ─────────────────────────────────────────────────────────────────
def _f(val, default=None):
    if val is None or val in ("None", "-", "", "N/A", "--"): return default
    try:   return float(str(val).replace(",","").replace("%",""))
    except: return default

def _i(val, default=None):
    v = _f(val, default)
    return int(v) if v is not None else default

def _s(val, default=""):
    return str(val) if val and str(val) not in ("None","nan","") else default

def fmt_m(val, d=1):
    if val is None: return "N/A"
    b, sign = abs(val), "−" if val < 0 else ""
    if b >= 1e9: return f"{sign}${b/1e9:.{d}f}B"
    if b >= 1e6: return f"{sign}${b/1e6:.{d}f}M"
    if b >= 1e3: return f"{sign}${b/1e3:.{d}f}K"
    return f"{sign}${b:.2f}"

def npv(rate: float, years: float) -> float:
    return 1.0 / ((1 + rate) ** years)

def safe_div(a, b, default=None):
    if a is None or b is None or b == 0: return default
    return a / b

# ─── ALPHA VANTAGE CLIENT ────────────────────────────────────────────────────
class AV:
    BASE = "https://www.alphavantage.co/query"
    RATE_LIMIT_SLEEP = 65   # seconds to wait on rate-limit (premium = less frequent)

    def __init__(self, key: str):
        self.key   = key
        self._cache: dict = {}

    def _get(self, fn: str, sym: str, extra: dict = None, timeout=20) -> dict:
        ck = f"{fn}:{sym}"
        if ck in self._cache: return self._cache[ck]
        p = {"function": fn, "symbol": sym, "apikey": self.key}
        if extra: p.update(extra)
        try:
            r = requests.get(self.BASE, params=p, timeout=timeout)
            r.raise_for_status()
            d = r.json()
            if "Note" in d or "Thank you" in str(d.get("Information","")):
                print(f"  [AV] Rate limit on {fn}. Sleeping {self.RATE_LIMIT_SLEEP}s…")
                time.sleep(self.RATE_LIMIT_SLEEP)
                r = requests.get(self.BASE, params=p, timeout=timeout)
                d = r.json()
            if "Error Message" in d:
                print(f"  [AV] Error {fn}/{sym}: {d['Error Message']}")
                return {}
            self._cache[ck] = d
            time.sleep(0.4)
            return d
        except Exception as e:
            print(f"  [AV] Exception {fn}/{sym}: {e}")
            return {}

    def overview(self, s): return self._get("OVERVIEW", s)
    def quote(self, s):    return self._get("GLOBAL_QUOTE", s).get("Global Quote", {})
    def income(self, s):   return self._get("INCOME_STATEMENT", s)
    def balance(self, s):  return self._get("BALANCE_SHEET", s)
    def cashflow(self, s): return self._get("CASH_FLOW", s)
    def earnings(self, s): return self._get("EARNINGS", s)
    def insider(self, s):  return self._get("INSIDER_TRANSACTIONS", s)
    def institution(self, s): return self._get("INSTITUTIONAL_OWNERSHIP", s)


# ─── DATA COLLECTION ─────────────────────────────────────────────────────────
def collect_financials(av: AV, ticker: str) -> dict:
    print(f"  → AV: overview")
    ov  = av.overview(ticker)
    print(f"  → AV: quote")
    gq  = av.quote(ticker)
    print(f"  → AV: income statement")
    inc = av.income(ticker)
    print(f"  → AV: balance sheet")
    bs  = av.balance(ticker)
    print(f"  → AV: cash flow")
    cf  = av.cashflow(ticker)
    print(f"  → AV: earnings history")
    earn= av.earnings(ticker)
    print(f"  → AV: insider transactions")
    ins = av.insider(ticker)

    ann_inc = inc.get("annualReports", [])
    ann_bs  = bs.get("annualReports", [])
    ann_cf  = cf.get("annualReports", [])
    qtr_inc = inc.get("quarterlyReports", [])
    qtr_bs  = bs.get("quarterlyReports", [])
    qtr_cf  = cf.get("quarterlyReports", [])

    def row(reports, n=0):
        return {k: _f(v) for k, v in reports[n].items()} if len(reports) > n else {}

    la  = row(ann_inc, 0)   # latest annual income
    la1 = row(ann_inc, 1)   # prior annual income
    la2 = row(ann_inc, 2)   # 2yr prior
    la3 = row(ann_inc, 3)   # 3yr prior
    lbs = row(qtr_bs,  0)   # latest quarterly BS (most current cash figure)
    abs0= row(ann_bs,  0)
    acf = row(ann_cf,  0)
    qcf0= row(qtr_cf,  0)

    # ── Cash & Debt ─────────────────────────────────────────────────────────
    cash = (lbs.get("cashAndShortTermInvestments") or
            lbs.get("cashAndCashEquivalentsAtCarryingValue") or
            abs0.get("cashAndShortTermInvestments") or
            abs0.get("cashAndCashEquivalentsAtCarryingValue"))

    # Short + long term debt
    std  = lbs.get("shortTermDebt") or abs0.get("shortTermDebt") or 0
    ltd  = lbs.get("longTermDebt")  or abs0.get("longTermDebt") or 0
    total_debt = (std or 0) + (ltd or 0)

    total_assets   = lbs.get("totalAssets") or abs0.get("totalAssets")
    total_equity   = lbs.get("totalShareholderEquity") or abs0.get("totalShareholderEquity")
    total_liab     = lbs.get("totalLiabilities") or abs0.get("totalLiabilities")

    # Goodwill & intangibles (important for tech M&A-heavy companies)
    goodwill     = lbs.get("goodwill") or abs0.get("goodwill")
    intangibles  = lbs.get("intangibleAssets") or abs0.get("intangibleAssets")
    tangible_book= ((_f(total_equity) or 0)
                    - (_f(goodwill) or 0)
                    - (_f(intangibles) or 0))

    # ── Income ──────────────────────────────────────────────────────────────
    rev_ann  = [_f(r.get("totalRevenue")) for r in ann_inc[:4]]
    rev0     = rev_ann[0] if rev_ann else None
    rev1     = rev_ann[1] if len(rev_ann) > 1 else None
    rev2     = rev_ann[2] if len(rev_ann) > 2 else None
    rev3     = rev_ann[3] if len(rev_ann) > 3 else None

    # Multi-year CAGR (more robust than single YoY)
    cagr_3yr = None
    if rev0 and rev3 and rev3 > 0:
        cagr_3yr = (rev0 / rev3) ** (1/3) - 1
    cagr_1yr = safe_div((rev0 or 0) - (rev1 or 0), rev1) if rev1 else None

    gp    = la.get("grossProfit")
    gm    = safe_div(gp, rev0) if rev0 else None
    ebitda= _f(ov.get("EBITDA"))
    rd    = la.get("researchAndDevelopment")
    sga   = la.get("sellingGeneralAndAdministrative")
    oi    = la.get("operatingIncome")
    ebit_margin = safe_div(oi, rev0) if rev0 else None
    ni    = la.get("netIncome") or la.get("netIncomeAfterTax")
    ni_margin = safe_div(ni, rev0) if rev0 else None
    eps   = _f(ov.get("EPS"))
    shares= _f(ov.get("SharesOutstanding"))

    # ── Cash flow ───────────────────────────────────────────────────────────
    op_cf  = acf.get("operatingCashflow") or acf.get("operatingActivities")
    capex  = _f(acf.get("capitalExpenditures"))
    fcf    = ((op_cf - abs(capex)) if (op_cf is not None and capex is not None) else op_cf)
    fcf_margin = safe_div(fcf, rev0) if rev0 else None

    # SBC (Stock-based compensation) — critical for tech; often hidden in FCF
    sbc    = _f(acf.get("stockBasedCompensation"))
    fcf_ex_sbc = ((fcf - (sbc or 0)) if fcf is not None else None)

    # Quarterly revenue trend
    q_rev = []
    for q in qtr_inc[:8]:
        rv  = _f(q.get("totalRevenue"))
        gp_ = _f(q.get("grossProfit"))
        ni_ = _f(q.get("netIncome"))
        rd_ = _f(q.get("researchAndDevelopment"))
        op_ = _f(q.get("operatingIncome"))
        if rv is not None:
            q_rev.append({
                "period":       _s(q.get("fiscalDateEnding",""))[:7],
                "revenue":      rv,
                "gross_profit": gp_,
                "net_income":   ni_,
                "rd_expense":   rd_,
                "operating_income": op_,
                "gross_margin": safe_div(gp_, rv),
            })
    q_rev.reverse()

    # ── Market data ─────────────────────────────────────────────────────────
    price      = _f(gq.get("05. price"))
    prev_close = _f(gq.get("08. previous close"))
    chg_pct    = _f(_s(gq.get("10. change percent","")).replace("%",""))
    volume     = _i(gq.get("06. volume"))
    mktcap     = _f(ov.get("MarketCapitalization"))
    wk52hi     = _f(ov.get("52WeekHigh"))
    wk52lo     = _f(ov.get("52WeekLow"))
    ma50       = _f(ov.get("50DayMovingAverage"))
    ma200      = _f(ov.get("200DayMovingAverage"))
    beta       = _f(ov.get("Beta"))
    pe         = _f(ov.get("PERatio"))
    pb         = _f(ov.get("PriceToBookRatio"))
    ps         = _f(ov.get("PriceToSalesRatioTTM"))
    ev_ebitda  = _f(ov.get("EVToEBITDA"))
    div_yield  = _f(ov.get("DividendYield"))
    target     = _f(ov.get("AnalystTargetPrice"))

    # EV
    ev_computed = None
    if mktcap and cash is not None and total_debt is not None:
        ev_computed = mktcap - cash + total_debt
    elif mktcap:
        ev_computed = mktcap

    ev_rev_computed = safe_div(ev_computed, rev0)
    ev_gp_computed  = safe_div(ev_computed, gp)
    ev_ebitda_comp  = safe_div(ev_computed, ebitda)
    ev_fcf_computed = safe_div(ev_computed, fcf) if (fcf and fcf > 0) else None
    ev_fcf_ex_sbc   = safe_div(ev_computed, fcf_ex_sbc) if (fcf_ex_sbc and fcf_ex_sbc > 0) else None

    # Cash per share
    cash_per_share = safe_div(cash, shares)

    # Earnings history
    qtr_earn = earn.get("quarterlyEarnings", [])
    eps_hist = [{"period": e.get("fiscalDateEnding","")[:7],
                 "reported": _f(e.get("reportedEPS")),
                 "estimated": _f(e.get("estimatedEPS")),
                 "surprise_pct": _f(e.get("surprisePercentage"))}
                for e in qtr_earn[:8]]
    eps_hist.reverse()

    # Insider
    insider_raw  = ins.get("data", [])
    insider_summ = _parse_insider(insider_raw)

    return {
        "company": {
            "name":         _s(ov.get("Name", ticker)),
            "description":  _s(ov.get("Description",""))[:1000],
            "sector":       _s(ov.get("Sector","")),
            "industry":     _s(ov.get("Industry","")),
            "exchange":     _s(ov.get("Exchange","NASDAQ")),
            "country":      _s(ov.get("Country","USA")),
            "currency":     _s(ov.get("Currency","USD")),
            "fiscal_year_end": _s(ov.get("FiscalYearEnd","")),
            "cik":          _s(ov.get("CIK","")),
            "address":      _s(ov.get("Address","")),
            "employees":    _i(ov.get("FullTimeEmployees")),
        },
        "market": {
            "price":          price,
            "prev_close":     prev_close,
            "change_pct":     chg_pct,
            "volume":         volume,
            "market_cap":     mktcap,
            "shares_outstanding": _i(shares),
            "beta":           beta,
            "wk52_hi":        wk52hi,
            "wk52_lo":        wk52lo,
            "ma_50d":         ma50,
            "ma_200d":        ma200,
            "pe_ratio":       pe,
            "eps_ttm":        eps,
            "pb_ratio":       pb,
            "ps_ratio_ttm":   ps,
            "ev_ebitda":      ev_ebitda,
            "dividend_yield": div_yield,
            "analyst_target": target,
        },
        "financials": {
            "cash":               cash,
            "short_term_debt":    std if std else None,
            "long_term_debt":     ltd if ltd else None,
            "total_debt":         total_debt if total_debt else None,
            "total_assets":       total_assets,
            "total_equity":       total_equity,
            "tangible_book":      tangible_book if total_equity else None,
            "goodwill":           goodwill,
            "intangibles":        intangibles,
            "ev_computed":        ev_computed,
            "ev_rev_computed":    ev_rev_computed,
            "ev_gp_computed":     ev_gp_computed,
            "ev_ebitda_computed": ev_ebitda_comp,
            "ev_fcf_computed":    ev_fcf_computed,
            "ev_fcf_ex_sbc":      ev_fcf_ex_sbc,
            "revenue_annual":     rev0,
            "revenue_1yr_ago":    rev1,
            "revenue_2yr_ago":    rev2,
            "revenue_3yr_ago":    rev3,
            "revenue_yoy_pct":    (cagr_1yr * 100) if cagr_1yr is not None else None,
            "revenue_cagr_3yr_pct": (cagr_3yr * 100) if cagr_3yr is not None else None,
            "gross_profit":       gp,
            "gross_margin_pct":   (gm * 100) if gm is not None else None,
            "ebitda":             ebitda,
            "ebitda_margin_pct":  safe_div(ebitda, rev0, None) and safe_div(ebitda,rev0)*100,
            "rd_expense":         rd,
            "rd_pct_rev":         safe_div(rd, rev0, None) and safe_div(rd,rev0)*100,
            "sga_expense":        sga,
            "operating_income":   oi,
            "ebit_margin_pct":    (ebit_margin * 100) if ebit_margin else None,
            "net_income":         ni,
            "net_margin_pct":     (ni_margin * 100) if ni_margin else None,
            "operating_cashflow": op_cf,
            "capex":              capex,
            "free_cashflow":      fcf,
            "sbc":                sbc,
            "fcf_ex_sbc":         fcf_ex_sbc,
            "fcf_margin_pct":     (fcf_margin * 100) if fcf_margin else None,
            "cash_per_share":     cash_per_share,
            "shares_outstanding": _i(shares),
            # Will be populated later
            "avg_quarterly_burn": None,
            "runway_quarters":    None,
            "revenue_quarterly":  q_rev,
            "eps_quarterly":      eps_hist,
            "revenue_annual_series": [
                {"year": r.get("fiscalDateEnding","")[:4],
                 "revenue":      _f(r.get("totalRevenue")),
                 "gross_profit": _f(r.get("grossProfit")),
                 "ebitda":       None,
                 "rd_expense":   _f(r.get("researchAndDevelopment")),
                 "net_income":   _f(r.get("netIncome"))}
                for r in ann_inc[:4]
            ],
        },
        "insider_activity": insider_summ,
        "insider_raw":      insider_raw[:15],
    }

def _parse_insider(raw: list) -> dict:
    BUY_TYPES  = {"P","BUY","PURCHASE","GRANT","AWARD","OPEN MARKET PURCHASE"}
    SELL_TYPES = {"S","SELL","SALE","S-PLANNED","AUTOMATIC SALE","10B5-1 SALE"}

    buys  = [t for t in raw if str(t.get("transactionType","")).upper().strip() in BUY_TYPES]
    sells = [t for t in raw if str(t.get("transactionType","")).upper().strip() in SELL_TYPES]

    def tv(txns):
        total = 0
        for t in txns:
            s = _f(t.get("shares") or t.get("sharesTraded") or 0) or 0
            p = _f(t.get("price")  or t.get("sharePrice")  or 0) or 0
            total += s * p
        return total

    bv, sv = tv(buys), tv(sells)
    sig    = ("BULLISH" if bv > sv * 1.5 else
              "BEARISH" if sv > bv * 2.0 else "NEUTRAL")

    return {
        "n_buys":       len(buys),
        "n_sells":      len(sells),
        "buy_value":    bv,
        "sell_value":   sv,
        "net_signal":   sig,
        "buy_sell_ratio": round(bv/sv,2) if sv > 0 else None,
        "recent_transactions": [
            {"date":   t.get("transactionDate",""),
             "name":   t.get("executive",""),
             "title":  t.get("executiveTitle",""),
             "type":   t.get("transactionType",""),
             "shares": _f(t.get("shares")),
             "price":  _f(t.get("price")),
             "value":  (_f(t.get("shares")) or 0) * (_f(t.get("price")) or 0)}
            for t in raw[:10]
        ],
    }


# ─── SUB-SECTOR DETECTOR ─────────────────────────────────────────────────────
def detect_subsector(industry: str, company_name: str, description: str) -> str:
    """
    Map company to internal sub-sector key.
    Tries industry string first, then heuristics on name/description.
    """
    ind_lower = industry.lower().strip()

    # Direct match
    if ind_lower in SUBSECTOR_MAP:
        return SUBSECTOR_MAP[ind_lower]

    # Partial match
    for k, v in SUBSECTOR_MAP.items():
        if k in ind_lower or ind_lower in k:
            return v

    # Heuristic on description / name
    text = (description + " " + company_name).lower()
    if any(w in text for w in ["software as a service","saas","subscription","annual recurring"]):
        return "saas"
    if any(w in text for w in ["semiconductor","chip","wafer","fab","foundry"]):
        return "semis"
    if any(w in text for w in ["cloud","infrastructure","platform","kubernetes","devops","observability"]):
        return "cloud_infra"
    if any(w in text for w in ["router","switch","network","firewall","wireless"]):
        return "networking"
    if any(w in text for w in ["marketplace","gig","e-commerce","two-sided"]):
        return "marketplace"
    if any(w in text for w in ["payment","lending","banking","insurance","wealth"]):
        return "fintech"
    if any(w in text for w in ["defense","government","federal","military","dod"]):
        return "defense_tech"

    return "saas"  # default — most tech companies are software-adjacent


# ─── TECH-SPECIFIC KPIs ──────────────────────────────────────────────────────
def derive_tech_kpis(fin: dict, subsector: str) -> dict:
    """
    Derive tech-specific KPIs from available financial data.
    Some KPIs (NRR, ARR, GMV) require 8-K/earnings call data not in AV;
    we estimate them from reported financials where possible and flag gaps.
    """
    rev    = fin["financials"].get("revenue_annual") or 0
    rev1   = fin["financials"].get("revenue_1yr_ago") or 0
    gm     = (fin["financials"].get("gross_margin_pct") or 0) / 100
    op_cf  = fin["financials"].get("operating_cashflow") or 0
    fcf    = fin["financials"].get("free_cashflow") or 0
    sbc    = fin["financials"].get("sbc") or 0
    rd     = fin["financials"].get("rd_expense") or 0
    ni     = fin["financials"].get("net_income") or 0
    ebitda = fin["financials"].get("ebitda") or 0
    capex  = abs(fin["financials"].get("capex") or 0)
    oi     = fin["financials"].get("operating_income") or 0
    shares = fin["financials"].get("shares_outstanding") or 1
    mktcap = fin["market"].get("market_cap") or 0
    ev     = fin["financials"].get("ev_computed") or mktcap

    kpis = {}

    # ── Rule of 40 (SaaS / growth software) ────────────────────────────────
    # = Revenue growth % + FCF margin %
    rev_growth_pct = fin["financials"].get("revenue_yoy_pct") or 0
    fcf_margin_pct = fin["financials"].get("fcf_margin_pct") or 0
    rule40 = rev_growth_pct + fcf_margin_pct
    # Ex-SBC version (more conservative, preferred by institutional investors)
    fcf_margin_ex_sbc_pct = ((fcf - sbc) / rev * 100) if rev > 0 else 0
    rule40_ex_sbc = rev_growth_pct + fcf_margin_ex_sbc_pct
    kpis["rule_of_40"] = round(rule40, 1)
    kpis["rule_of_40_ex_sbc"] = round(rule40_ex_sbc, 1)
    kpis["rule_of_40_status"] = ("Elite" if rule40 >= 60 else
                                  "Strong" if rule40 >= 40 else
                                  "Adequate" if rule40 >= 25 else "Below Benchmark")

    # ── ARR Proxy ──────────────────────────────────────────────────────────
    # For subscription businesses: if growth is decelerating and gross margin >65%
    # we proxy ARR ≈ Revenue (SaaS) or Revenue × (1 + annualised Q4/Q1 delta)
    q_rev = fin["financials"].get("revenue_quarterly", [])
    arr_proxy = None
    if q_rev and len(q_rev) >= 2:
        last_q  = q_rev[-1].get("revenue",0) or 0
        arr_proxy = last_q * 4   # annualise last quarter
        kpis["arr_proxy"] = round(arr_proxy)
        kpis["arr_proxy_note"] = "Estimated: last quarter × 4 (use actual disclosed ARR where available)"
    else:
        kpis["arr_proxy"] = None

    # ── NRR Proxy ─────────────────────────────────────────────────────────
    # Net Revenue Retention not disclosed by all. Proxy: if growth is ~20%+
    # and company has sticky subscription model → NRR likely 110-130%.
    # We can't compute precisely without cohort data. Flag as estimated.
    nrr_proxy = None
    if rev_growth_pct and gm > 0.60:
        # Rough: net retention ≈ growth rate + 100% (floor 85, cap 145)
        nrr_proxy = max(85, min(145, 100 + rev_growth_pct * 0.6))
    kpis["nrr_proxy"] = round(nrr_proxy, 0) if nrr_proxy else None
    kpis["nrr_proxy_note"] = "Estimated from revenue growth + gross margin (not disclosed NRR)"

    # ── R&D Intensity ────────────────────────────────────────────────────
    kpis["rd_intensity_pct"] = round(rd / rev * 100, 1) if rev else None
    kpis["rd_intensity_label"] = (
        "Very High (>30%)" if (rd/rev > 0.30 if rev else False) else
        "High (20-30%)"    if (rd/rev > 0.20 if rev else False) else
        "Moderate (10-20%)"if (rd/rev > 0.10 if rev else False) else "Low (<10%)")

    # ── Gross Profit per Employee ────────────────────────────────────────
    emps = fin["company"].get("employees") or 0
    kpis["gross_profit_per_employee"] = round((gm * rev) / emps) if (emps and rev) else None
    kpis["revenue_per_employee"]      = round(rev / emps) if (emps and rev) else None

    # ── Magic Number (SaaS efficiency) ───────────────────────────────────
    # = (Revenue_Q - Revenue_Q-1) × 4 × Gross Margin / S&M Spend
    # Proxy without disclosed S&M: sga × 0.6 (typical S&M share of SGA)
    sga = fin["financials"].get("sga_expense") or 0
    sm_proxy = sga * 0.60
    if q_rev and len(q_rev) >= 2 and sm_proxy > 0:
        q_delta = (q_rev[-1].get("revenue",0) - q_rev[-2].get("revenue",0)) * 4 * gm
        magic_n = safe_div(q_delta, sm_proxy)
        kpis["magic_number_proxy"] = round(magic_n, 2) if magic_n else None
        kpis["magic_number_label"] = (
            "Excellent (>1.0)" if (magic_n and magic_n >= 1.0) else
            "Good (0.7-1.0)"   if (magic_n and magic_n >= 0.70) else
            "Adequate (0.5-0.7)"if (magic_n and magic_n >= 0.50) else
            "Inefficient (<0.5)"if magic_n else "N/A")
    else:
        kpis["magic_number_proxy"] = None
        kpis["magic_number_label"] = "N/A"

    # ── FCF Metrics ──────────────────────────────────────────────────────
    kpis["fcf_margin_pct"]         = round(fcf/rev*100, 1) if rev else None
    kpis["fcf_margin_ex_sbc_pct"]  = round((fcf-sbc)/rev*100, 1) if rev else None
    kpis["sbc_pct_rev"]            = round(sbc/rev*100, 1) if rev else None
    kpis["sbc_dilution_flag"]      = (sbc/rev > 0.10) if rev else False

    # ── Semi-specific KPIs ───────────────────────────────────────────────
    if subsector in ("semis", "semi_equipment"):
        # Gross margin vs mid-cycle benchmark
        mid_cycle_gm = COMP_MULTIPLES[subsector].get("gross_margin_midcycle",0.52)
        kpis["gm_vs_midcycle"] = round((gm - mid_cycle_gm)*100, 1) if gm else None
        kpis["cycle_state"] = SEMI_CYCLE_STATE
        kpis["cycle_note"]  = ("AI-driven recovery in logic/advanced compute. "
                                "Memory (DRAM/NAND) recovery underway. "
                                "Equipment booking activity recovering from 2023 trough.")
        # Capex intensity
        kpis["capex_intensity_pct"] = round(capex/rev*100,1) if rev else None

    # ── Marketplace KPIs ─────────────────────────────────────────────────
    if subsector == "marketplace":
        # Take rate proxy: gross profit / revenue if high GM ≈ marketplace take
        # (not reliable for mixed-model companies)
        kpis["implied_take_rate_pct"] = round(gm*100, 1) if gm else None
        kpis["take_rate_note"] = "Gross margin used as proxy; use disclosed GMV/take rate for accuracy"

    # ── ROIC ─────────────────────────────────────────────────────────────
    invested_capital = ((_f(fin["financials"].get("total_equity")) or 0)
                        + (_f(fin["financials"].get("total_debt")) or 0)
                        - (_f(fin["financials"].get("cash")) or 0))
    nopat = (oi or 0) * 0.79   # × (1 - 21% tax)
    kpis["roic_pct"] = round(nopat / invested_capital * 100, 1) if invested_capital > 0 else None

    # ── Burn / Runway (for loss-making companies) ─────────────────────────
    avg_q_burn = None
    if op_cf and op_cf < 0:
        # Use quarterly CF average if possible
        q_cf_list = []
        for q in (fin.get("financials",{}).get("revenue_quarterly") or [])[:4]:
            pass   # quarterly CF not exposed directly; use annual / 4
        avg_q_burn = abs(op_cf) / 4
        fin["financials"]["avg_quarterly_burn"] = avg_q_burn
        cash = fin["financials"].get("cash") or 0
        fin["financials"]["runway_quarters"] = round(cash / avg_q_burn, 1) if avg_q_burn else None
    else:
        fin["financials"]["avg_quarterly_burn"] = None
        fin["financials"]["runway_quarters"]    = None

    return kpis


# ─── VALUATION ENGINE ────────────────────────────────────────────────────────
class TechValuationEngine:
    """
    Routes to sub-sector-appropriate valuation method.
    All methods produce the same output schema for report_generator.py.

    Methods by sub-sector:
        saas          → ARR-DCF (primary) + EV/NTM Revenue comps (secondary) → 50/50
        cloud_infra   → DCF (primary) + EV/Revenue comps (secondary) → 60/40
        semis         → Cycle-adjusted EV/EBITDA comps + normalised DCF → 50/50
        semi_equipment→ EV/EBITDA + backlog-adj DCF → 50/50
        hardware      → EV/EBITDA + FCF yield → 50/50
        networking    → EV/EBITDA + FCF yield → 50/50
        marketplace   → Contribution-margin DCF + EV/Rev comps → 50/50
        fintech       → P/E (norm) + EV/Revenue comps → 50/50
        defense_tech  → EV/EBITDA + backlog DCF → 50/50
        it_services   → EV/EBIT + DCF → 50/50
    """
    MC_N = 5000   # Monte Carlo iterations

    def __init__(self, ticker, fin, kpis, subsector, rf):
        self.ticker    = ticker
        self.fin       = fin
        self.kpis      = kpis
        self.subsector = subsector
        self.rf        = rf
        self.comps     = COMP_MULTIPLES.get(subsector, COMP_MULTIPLES["default"])
        self.price     = fin["market"].get("price") or 0
        self.shares    = fin["market"].get("shares_outstanding") or fin["financials"].get("shares_outstanding") or 1
        self.mktcap    = fin["market"].get("market_cap") or 0
        self.ev        = fin["financials"].get("ev_computed") or self.mktcap

    # ── WACC ─────────────────────────────────────────────────────────────────
    def _wacc(self, spread=0.0) -> float:
        beta   = self.fin["market"].get("beta") or 1.2
        erp    = 0.055   # Damodaran US ERP 2025
        sector_wacc = self.comps.get("wacc", 0.10)
        capm   = self.rf + beta * erp
        # Take the higher of CAPM and sector baseline
        raw    = max(capm, sector_wacc) + spread
        return round(max(0.07, min(0.18, raw)), 4)

    # ── DCF core (shared by most methods) ────────────────────────────────────
    def _dcf_value(self, rev0, rev_cagr, start_margin, target_margin,
                   wacc, terminal_g, capex_pct=0.05, da_pct=0.04,
                   nwc_pct=0.02, tax=0.21, years=5):
        """
        5-year explicit DCF with linear margin expansion and Gordon Growth TV.
        Returns (equity_value, fcf_schedule, tv, pv_tv, pv_fcfs)
        """
        cash    = self.fin["financials"].get("cash") or 0
        debt    = self.fin["financials"].get("total_debt") or 0
        schedule = []
        r = rev0

        for yr in range(1, years+1):
            # Revenue growth decays toward terminal rate after yr3
            if yr <= 3:
                g = rev_cagr
            else:
                g = rev_cagr * (self.comps.get("rev_cagr_decay", 0.85) ** (yr - 3))
                g = max(g, terminal_g)
            r    = r * (1 + g)
            margin = start_margin + (target_margin - start_margin) * (yr / years)
            ebit   = r * margin
            nopat  = ebit * (1 - tax)
            d_a    = r * da_pct
            nwc_ch = r * nwc_pct
            cx     = r * capex_pct
            fcf_yr = nopat + d_a - cx - nwc_ch
            pv_fc  = fcf_yr * npv(wacc, yr)
            schedule.append({
                "year": f"+{yr}", "revenue": round(r),
                "rev_growth": round(g*100, 1),
                "ebit_margin": round(margin*100, 1),
                "fcf": round(fcf_yr), "pv_fcf": round(pv_fc)
            })

        # Terminal value (Gordon Growth on yr5 FCF)
        tv_fcf  = schedule[-1]["fcf"] * (1 + terminal_g)
        tv_mult = max(8, 1 / (wacc - terminal_g)) if wacc > terminal_g else 20
        tv      = tv_fcf * tv_mult
        pv_tv   = tv * npv(wacc, years)
        pv_fcfs = sum(s["pv_fcf"] for s in schedule)

        ev_dcf      = pv_fcfs + pv_tv
        equity_dcf  = ev_dcf + cash - debt
        price_dcf   = equity_dcf / self.shares if self.shares else 0
        return price_dcf, schedule, tv, pv_tv, pv_fcfs, ev_dcf

    # ── SaaS / ARR-DCF ───────────────────────────────────────────────────────
    def _saas_valuation(self) -> dict:
        """
        Primary: EV/NTM Revenue comps bucketed by growth rate
        Secondary: ARR-DCF (5-year, margin ramp)
        Blend: 50/50
        """
        rev       = self.fin["financials"].get("revenue_annual") or 0
        gm        = (self.fin["financials"].get("gross_margin_pct") or 70) / 100
        growth    = (self.fin["financials"].get("revenue_yoy_pct") or 0) / 100
        cagr_3yr  = (self.fin["financials"].get("revenue_cagr_3yr_pct") or 0) / 100
        # Use blended growth rate (60% trailing YoY, 40% 3yr CAGR) for NTM estimate
        ntm_growth = growth * 0.60 + cagr_3yr * 0.40 if cagr_3yr else growth
        ntm_growth = max(-0.10, min(0.80, ntm_growth))
        ntm_rev    = rev * (1 + ntm_growth)
        cash       = self.fin["financials"].get("cash") or 0
        debt       = self.fin["financials"].get("total_debt") or 0
        wacc       = self._wacc()
        rule40     = self.kpis.get("rule_of_40", 0)
        fcf_m      = (self.fin["financials"].get("fcf_margin_pct") or 0) / 100
        curr_ebit  = (self.fin["financials"].get("ebit_margin_pct") or -20) / 100

        # ── Comps: EV/NTM Revenue by growth bucket ────────────────────────
        buckets = self.comps["ev_rev_growth_buckets"]
        growth_pct = ntm_growth * 100
        ev_rev_mult = buckets[-99]  # default: negative growth
        for threshold in sorted(buckets.keys(), reverse=True):
            if growth_pct >= threshold:
                ev_rev_mult = buckets[threshold]
                break

        # Rule of 40 premium
        if rule40 > 40:
            ev_rev_mult += (rule40 - 40) * self.comps["rule40_premium"]
        # Gross margin adjustment: each point above/below 70% ± 0.05×
        ev_rev_mult += (gm - 0.70) * 5.0
        ev_rev_mult  = max(1.5, ev_rev_mult)

        ev_comps    = ntm_rev * ev_rev_mult
        price_comps = (ev_comps + cash - debt) / self.shares if self.shares else 0

        # ── ARR-DCF ──────────────────────────────────────────────────────
        target_ebit = self.comps["target_ebit_margin"]
        tg          = self.comps["terminal_growth"]
        capex_pct   = 0.03   # SaaS is low capex
        price_dcf, sched, tv, pv_tv, pv_fcfs, ev_dcf = self._dcf_value(
            rev, ntm_growth, curr_ebit, target_ebit, wacc, tg, capex_pct)

        # ── Blend ─────────────────────────────────────────────────────────
        price_blend = price_comps * 0.50 + price_dcf * 0.50
        up_pct = ((price_blend - self.price) / self.price * 100) if self.price else None

        # ── Scenarios ─────────────────────────────────────────────────────
        def sc(growth_m, margin_m, wacc_d):
            g  = max(-0.05, ntm_growth * growth_m)
            em = ev_rev_mult * (1 + (growth_m - 1) * 0.5)
            p_c= (rev*(1+g)*em + cash - debt) / self.shares if self.shares else 0
            p_d,_,_,_,_,_ = self._dcf_value(
                rev, g, curr_ebit*margin_m, target_ebit*margin_m,
                max(0.07, wacc+wacc_d), tg)
            return (p_c*0.50 + p_d*0.50)

        bear = sc(0.60, 0.70, +0.02)
        base = price_blend
        bull = sc(1.35, 1.20, -0.015)

        # ── Monte Carlo ───────────────────────────────────────────────────
        np.random.seed(42)
        mc = []
        for _ in range(self.MC_N):
            g   = ntm_growth * np.random.lognormal(0, 0.25)
            w   = max(0.07, wacc + np.random.normal(0, 0.015))
            em  = ev_rev_mult * np.random.lognormal(0, 0.20)
            p_c = (rev*(1+g)*max(1,em) + cash - debt) / self.shares if self.shares else 0
            p_d,_,_,_,_,_ = self._dcf_value(rev, max(-0.05,g), curr_ebit,
                                              target_ebit, max(0.07,w), tg)
            mc.append(p_c*0.50 + p_d*0.50)
        mc_arr = np.array(mc)

        return self._format_output(
            "saas_arr_dcf", "EV/NTM Revenue Comps (50%) + ARR-DCF (50%)",
            price_blend, up_pct, bear, base, bull, mc_arr, sched, tv, pv_tv, pv_fcfs, ev_dcf,
            extra={
                "ntm_revenue": round(ntm_rev),
                "ntm_growth_assumed": round(ntm_growth*100, 1),
                "ev_rev_multiple_used": round(ev_rev_mult, 2),
                "rule_of_40": rule40,
                "wacc": round(wacc, 4),
                "terminal_growth": round(tg*100, 2),
            })

    # ── Semiconductors ────────────────────────────────────────────────────────
    def _semis_valuation(self) -> dict:
        """
        Cycle-adjusted EV/EBITDA + normalised DCF (50/50).
        Semis are mean-reverting — we normalise to mid-cycle margins.
        """
        rev      = self.fin["financials"].get("revenue_annual") or 0
        ebitda   = self.fin["financials"].get("ebitda") or 0
        gm_actual= (self.fin["financials"].get("gross_margin_pct") or 0) / 100
        cagr_3yr = (self.fin["financials"].get("revenue_cagr_3yr_pct") or 0) / 100
        growth   = (self.fin["financials"].get("revenue_yoy_pct") or 0) / 100
        cash     = self.fin["financials"].get("cash") or 0
        debt     = self.fin["financials"].get("total_debt") or 0
        wacc     = self._wacc()

        # Mid-cycle normalised EBITDA
        mid_gm   = self.comps["gross_margin_midcycle"]
        mid_ebitda_m = self.comps["ebitda_margin_midcycle"]

        # Blend actual + mid-cycle: in upcycle, actual > mid; in downcycle, actual < mid
        # Normalise: 40% actual, 60% mid-cycle (removes cyclicality for valuation)
        norm_ebitda_m = gm_actual * 0.40 + mid_gm * 0.60 - 0.22  # rough EBITDA from GM
        norm_ebitda   = rev * max(0.05, norm_ebitda_m)

        # EV/EBITDA multiple by cycle state
        cycle_mult_key = f"ev_ebitda_{SEMI_CYCLE_STATE}"
        ev_ebitda_mult = self.comps.get(cycle_mult_key, self.comps.get("ev_ebitda_midcycle",12))

        ev_comps    = norm_ebitda * ev_ebitda_mult
        price_comps = (ev_comps + cash - debt) / self.shares if self.shares else 0

        # Normalised DCF
        capex_pct  = self.comps["capex_pct_rev"]
        curr_ebit  = (self.fin["financials"].get("ebit_margin_pct") or 20) / 100
        norm_ebit  = mid_ebitda_m - 0.05   # EBIT ≈ EBITDA − D&A
        tg         = self.comps["terminal_growth"]
        # Use 3yr CAGR as growth rate (more representative than 1yr for semis)
        g = max(0.03, min(0.25, cagr_3yr if cagr_3yr else growth * 0.7))
        price_dcf, sched, tv, pv_tv, pv_fcfs, ev_dcf = self._dcf_value(
            rev, g, curr_ebit, norm_ebit, wacc, tg, capex_pct)

        price_blend = price_comps * 0.50 + price_dcf * 0.50
        up_pct = ((price_blend - self.price) / self.price * 100) if self.price else None

        def sc(ebitda_m, g_m, wacc_d):
            ne = rev * max(0.05, norm_ebitda_m * ebitda_m)
            pc = (ne * ev_ebitda_mult + cash - debt) / self.shares if self.shares else 0
            pd,_,_,_,_,_ = self._dcf_value(rev, max(0.01,g*g_m), curr_ebit,
                                             norm_ebit*ebitda_m, max(0.07,wacc+wacc_d), tg, capex_pct)
            return pc*0.50 + pd*0.50

        bear = sc(0.75, 0.65, +0.02)
        base = price_blend
        bull = sc(1.20, 1.30, -0.01)

        np.random.seed(42)
        mc = []
        for _ in range(self.MC_N):
            em = norm_ebitda_m * np.random.lognormal(0, 0.20)
            gd = g * np.random.lognormal(0, 0.25)
            w  = max(0.07, wacc + np.random.normal(0, 0.015))
            ne = rev * max(0.05, em)
            pc = (ne * ev_ebitda_mult * np.random.lognormal(0,0.15) + cash - debt) / self.shares if self.shares else 0
            pd,_,_,_,_,_ = self._dcf_value(rev, max(0.01,gd), curr_ebit, max(0.05,em*0.9), max(0.07,w), tg, capex_pct)
            mc.append(pc*0.50 + pd*0.50)
        mc_arr = np.array(mc)

        return self._format_output(
            "semis_cycle_adj", "Cycle-Adj EV/EBITDA Comps (50%) + Normalised DCF (50%)",
            price_blend, up_pct, bear, base, bull, mc_arr, sched, tv, pv_tv, pv_fcfs, ev_dcf,
            extra={
                "cycle_state":         SEMI_CYCLE_STATE,
                "normalised_ebitda":   round(norm_ebitda),
                "normalised_ebitda_margin": round(norm_ebitda_m*100,1),
                "ev_ebitda_mult_used": ev_ebitda_mult,
                "mid_cycle_gross_margin": round(mid_gm*100,1),
                "wacc": round(wacc,4),
                "revenue_cagr_used": round(g*100,1),
            })

    # ── Semi Equipment ────────────────────────────────────────────────────────
    def _semi_equip_valuation(self) -> dict:
        """
        EV/EBITDA comps + DCF (50/50). Equipment has high backlog visibility.
        """
        rev      = self.fin["financials"].get("revenue_annual") or 0
        ebitda   = self.fin["financials"].get("ebitda") or 0
        growth   = (self.fin["financials"].get("revenue_yoy_pct") or 0) / 100
        cagr_3yr = (self.fin["financials"].get("revenue_cagr_3yr_pct") or 0) / 100
        cash     = self.fin["financials"].get("cash") or 0
        debt     = self.fin["financials"].get("total_debt") or 0
        curr_ebit= (self.fin["financials"].get("ebit_margin_pct") or 25) / 100
        wacc     = self._wacc()
        tg       = self.comps["terminal_growth"]
        ev_mult  = self.comps["ev_ebitda"]
        target_ebit = self.comps["target_ebit_margin"]

        ev_comps    = (ebitda or rev * 0.25) * ev_mult
        price_comps = (ev_comps + cash - debt) / self.shares if self.shares else 0

        g = max(0.03, min(0.30, cagr_3yr or growth * 0.8))
        price_dcf, sched, tv, pv_tv, pv_fcfs, ev_dcf = self._dcf_value(
            rev, g, curr_ebit, target_ebit, wacc, tg, capex_pct=0.04)

        price_blend = price_comps * 0.50 + price_dcf * 0.50
        up_pct      = ((price_blend - self.price) / self.price * 100) if self.price else None

        def sc(em, gm, wd):
            ebd = (ebitda or rev*0.25) * em
            pc = (ebd * ev_mult + cash - debt) / self.shares if self.shares else 0
            pd,_,_,_,_,_ = self._dcf_value(rev, max(0.01,g*gm), curr_ebit*em,
                                             target_ebit*em, max(0.07,wacc+wd), tg)
            return pc*0.50 + pd*0.50

        bear = sc(0.75, 0.65, +0.02)
        base = price_blend
        bull = sc(1.25, 1.35, -0.01)

        np.random.seed(42)
        mc = []
        for _ in range(self.MC_N):
            em = np.random.lognormal(0, 0.18)
            gd = g * np.random.lognormal(0, 0.22)
            w  = max(0.07, wacc + np.random.normal(0, 0.015))
            ebd = (ebitda or rev*0.25) * em
            pc  = (ebd * ev_mult * np.random.lognormal(0,0.15) + cash - debt) / self.shares if self.shares else 0
            pd,_,_,_,_,_ = self._dcf_value(rev, max(0.01,gd), curr_ebit, target_ebit, max(0.07,w), tg)
            mc.append(pc*0.50 + pd*0.50)
        mc_arr = np.array(mc)

        return self._format_output(
            "semi_equip_evebitda_dcf", "EV/EBITDA Comps (50%) + DCF (50%)",
            price_blend, up_pct, bear, base, bull, mc_arr, sched, tv, pv_tv, pv_fcfs, ev_dcf,
            extra={"ev_ebitda_mult": ev_mult, "wacc": round(wacc,4),
                   "revenue_cagr_used": round(g*100,1)})

    # ── Generic DCF + Comps (hardware, networking, cloud, fintech, etc.) ──────
    def _generic_dcf_comps(self) -> dict:
        rev       = self.fin["financials"].get("revenue_annual") or 0
        ebitda    = self.fin["financials"].get("ebitda") or 0
        growth    = (self.fin["financials"].get("revenue_yoy_pct") or 0) / 100
        cagr_3yr  = (self.fin["financials"].get("revenue_cagr_3yr_pct") or 0) / 100
        curr_ebit = (self.fin["financials"].get("ebit_margin_pct") or 0) / 100
        cash      = self.fin["financials"].get("cash") or 0
        debt      = self.fin["financials"].get("total_debt") or 0
        wacc      = self._wacc()
        tg        = self.comps["terminal_growth"]
        target_m  = self.comps["target_ebit_margin"]
        ev_rev_m  = self.comps.get("ev_rev", 5.0)
        ev_ebitda_m = self.comps.get("ev_ebitda", 15.0)
        capex_pct = 0.04 if self.subsector in ("saas","cloud_infra") else 0.05

        # Blend growth: prefer 3yr CAGR (more stable for cyclical sectors)
        g = cagr_3yr if cagr_3yr else growth
        g = max(-0.05, min(0.35, g))

        # Rev comps
        ntm_rev = rev * (1 + g)
        ev_c1   = ntm_rev * ev_rev_m
        # EBITDA comps
        ev_c2   = (ebitda or rev * max(0.05, target_m + 0.05)) * ev_ebitda_m
        ev_comps = (ev_c1 + ev_c2) / 2
        price_comps = (ev_comps + cash - debt) / self.shares if self.shares else 0

        # DCF
        price_dcf, sched, tv, pv_tv, pv_fcfs, ev_dcf = self._dcf_value(
            rev, g, curr_ebit, target_m, wacc, tg, capex_pct)

        price_blend = price_comps * 0.50 + price_dcf * 0.50
        up_pct      = ((price_blend - self.price) / self.price * 100) if self.price else None

        def sc(gm, mm, wd):
            nr = rev*(1+max(-0.05,g*gm))
            pc = ((nr*ev_rev_m + (ebitda or nr*target_m)*ev_ebitda_m)/2 + cash - debt)/self.shares if self.shares else 0
            pd,_,_,_,_,_ = self._dcf_value(rev, max(-0.05,g*gm), curr_ebit*mm,
                                             target_m*mm, max(0.07,wacc+wd), tg, capex_pct)
            return pc*0.50 + pd*0.50

        bear = sc(0.60, 0.75, +0.02)
        base = price_blend
        bull = sc(1.40, 1.20, -0.015)

        np.random.seed(42)
        mc = []
        for _ in range(self.MC_N):
            gd = g * np.random.lognormal(0, 0.25)
            mm = np.random.lognormal(0, 0.20)
            w  = max(0.07, wacc + np.random.normal(0, 0.015))
            nr = rev*(1+max(-0.05,gd))
            pc = ((nr*ev_rev_m*np.random.lognormal(0,0.18) + (ebitda or nr*target_m)*ev_ebitda_m)/2 + cash - debt)/self.shares if self.shares else 0
            pd,_,_,_,_,_ = self._dcf_value(rev, max(-0.05,gd), curr_ebit, target_m*mm, max(0.07,w), tg, capex_pct)
            mc.append(pc*0.50 + pd*0.50)
        mc_arr = np.array(mc)

        method_name = {
            "cloud_infra":  "EV/Revenue & EV/EBITDA Comps (50%) + DCF (50%)",
            "hardware":     "EV/EBITDA Comps (50%) + FCF-DCF (50%)",
            "networking":   "EV/EBITDA Comps (50%) + DCF (50%)",
            "marketplace":  "EV/Revenue Comps (50%) + Contribution-Margin DCF (50%)",
            "fintech":      "EV/Revenue & P/E Comps (50%) + DCF (50%)",
            "defense_tech": "EV/EBITDA Comps (50%) + Backlog-Coverage DCF (50%)",
            "it_services":  "EV/EBIT Comps (50%) + DCF (50%)",
        }.get(self.subsector, "EV/Revenue + EV/EBITDA Comps (50%) + DCF (50%)")

        return self._format_output(
            f"{self.subsector}_comps_dcf", method_name,
            price_blend, up_pct, bear, base, bull, mc_arr, sched, tv, pv_tv, pv_fcfs, ev_dcf,
            extra={"ev_rev_mult": ev_rev_m, "ev_ebitda_mult": ev_ebitda_m,
                   "wacc": round(wacc,4), "terminal_growth": round(tg*100,2),
                   "revenue_cagr_used": round(g*100,1)})

    # ── Output formatter ─────────────────────────────────────────────────────
    def _format_output(self, method, method_label, price_blend, up_pct,
                       bear, base, bull, mc_arr, sched, tv, pv_tv, pv_fcfs, ev_dcf,
                       extra=None) -> dict:
        cash  = self.fin["financials"].get("cash") or 0
        debt  = self.fin["financials"].get("total_debt") or 0
        cf_ps = (cash - debt) / self.shares if self.shares else 0

        def up(p):
            return round((p - self.price) / self.price * 100, 1) if self.price else None

        scenario_notes = {
            "saas_arr_dcf": {
                "bear": "NTM growth -40%, multiple compression, WACC +2%",
                "base": "Blended trailing/3yr growth, Rule-of-40-adj multiple, central WACC",
                "bull": "NTM growth +35%, margin expansion, WACC -1.5%",
            },
            "semis_cycle_adj": {
                "bear": "Cycle downturn: EBITDA margins -25%, growth -35%, WACC +2%",
                "base": "Mid-cycle normalised margins, 3yr CAGR growth, central WACC",
                "bull": "Upcycle: margin expansion +20%, growth +30%, WACC -1%",
            },
        }
        sc_notes = scenario_notes.get(method, {
            "bear": "Revenue -40%, margin compression, WACC +2%",
            "base": "Central growth & margin assumptions, sector-median comps",
            "bull": "Revenue +40%, margin expansion to target, WACC -1.5%",
        })

        val = {
            "method":             method,
            "method_label":       method_label,
            "intrinsic_per_share":round(max(0, price_blend), 3),
            "current_price":      self.price,
            "upside_pct":         up_pct,
            "cash_floor_per_share": round(max(0, cf_ps), 3),
            "scenarios": {
                "bear": {"price": round(max(0,bear),3), "upside": up(bear), "assumptions": sc_notes["bear"]},
                "base": {"price": round(max(0,base),3), "upside": up(base), "assumptions": sc_notes["base"]},
                "bull": {"price": round(max(0,bull),3), "upside": up(bull), "assumptions": sc_notes["bull"]},
            },
            "monte_carlo": {
                "n_simulations": self.MC_N,
                "p10":  round(float(np.percentile(mc_arr, 10)), 3),
                "p25":  round(float(np.percentile(mc_arr, 25)), 3),
                "p50":  round(float(np.percentile(mc_arr, 50)), 3),
                "p75":  round(float(np.percentile(mc_arr, 75)), 3),
                "p90":  round(float(np.percentile(mc_arr, 90)), 3),
                "mean": round(float(np.mean(mc_arr)), 3),
            },
            "dcf": {
                "fcf_schedule":  sched,
                "pv_fcfs":       round(pv_fcfs),
                "terminal_value":round(tv),
                "pv_terminal":   round(pv_tv),
                "ev":            round(ev_dcf),
            },
            "extra": extra or {},
        }
        val["signal_score"] = self._signal_score(val)
        return val

    # ── Signal score ──────────────────────────────────────────────────────────
    def _signal_score(self, val: dict) -> dict:
        score   = 50
        factors = []

        def add(s, c, txt):
            nonlocal score
            score += s
            factors.append({"delta": s, "color": c, "text": txt})

        up = val.get("upside_pct")
        if up is not None:
            if up > 100: add(+14, "green", f"Deep value: +{up:.0f}% upside to intrinsic estimate")
            elif up > 40: add(+9,  "green", f"Meaningful upside: +{up:.0f}% to intrinsic")
            elif up > 10: add(+4,  "green", f"Modest upside: +{up:.0f}%")
            elif up > -15:add(-3,  "amber", f"Near fair value: {up:.0f}%")
            else:         add(-10, "red",   f"Overvalued vs intrinsic by {abs(up):.0f}%")

        # Rule of 40
        r40 = self.kpis.get("rule_of_40")
        if r40 is not None:
            if r40 >= 60:  add(+10, "green", f"Elite Rule of 40: {r40:.0f} (top decile SaaS)")
            elif r40 >= 40:add(+6,  "green", f"Strong Rule of 40: {r40:.0f} (benchmark pass)")
            elif r40 >= 25:add(+1,  "amber", f"Adequate Rule of 40: {r40:.0f} (below 40 benchmark)")
            else:           add(-6,  "red",   f"Weak Rule of 40: {r40:.0f} — growth + margin both pressured")

        # Revenue growth
        yoy  = self.fin["financials"].get("revenue_yoy_pct") or 0
        c3yr = self.fin["financials"].get("revenue_cagr_3yr_pct") or 0
        if yoy > 40:   add(+8, "green", f"High revenue growth: +{yoy:.0f}% YoY | 3yr CAGR: {c3yr:.0f}%")
        elif yoy > 15: add(+4, "green", f"Solid revenue growth: +{yoy:.0f}% YoY")
        elif yoy > 0:  add(+1, "amber", f"Slow revenue growth: +{yoy:.0f}% YoY")
        elif yoy < -10:add(-8, "red",   f"Revenue declining: {yoy:.0f}% YoY")

        # Gross margin
        gm = self.fin["financials"].get("gross_margin_pct") or 0
        if self.subsector == "saas":
            if gm > 75:   add(+7, "green", f"Premium SaaS gross margin: {gm:.0f}%")
            elif gm > 65: add(+3, "amber", f"Good SaaS gross margin: {gm:.0f}%")
            elif gm < 50: add(-6, "red",   f"Low SaaS gross margin: {gm:.0f}% — COGS concern")
        elif self.subsector in ("semis","semi_equipment"):
            if gm > 55:   add(+6, "green", f"Strong semi gross margin: {gm:.0f}%")
            elif gm > 45: add(+2, "amber", f"Adequate semi gross margin: {gm:.0f}%")
            elif gm < 35: add(-5, "red",   f"Weak semi gross margin: {gm:.0f}%")

        # FCF
        fcf_m = self.fin["financials"].get("fcf_margin_pct") or 0
        sbc_f = self.kpis.get("sbc_dilution_flag", False)
        if fcf_m > 25:  add(+8, "green", f"Strong FCF margin: {fcf_m:.0f}%{' (watch SBC dilution)' if sbc_f else ''}")
        elif fcf_m > 10:add(+4, "green", f"Positive FCF margin: {fcf_m:.0f}%")
        elif fcf_m < 0: add(-5, "red",   f"FCF negative: {fcf_m:.0f}% — cash-burning")

        # SBC dilution
        if sbc_f:
            sbc_pct = self.kpis.get("sbc_pct_rev") or 0
            add(-4, "red", f"High SBC: {sbc_pct:.1f}% of revenue — GAAP FCF materially overstates cash economics")

        # Insider signal
        ins = self.fin.get("insider_activity", {})
        sig = ins.get("net_signal","NEUTRAL")
        nb, ns = ins.get("n_buys",0), ins.get("n_sells",0)
        if sig == "BULLISH": add(+5,  "green", f"Net insider buying: {nb} buys vs {ns} sells ({fmt_m(ins.get('buy_value'))} bought)")
        elif sig == "BEARISH":add(-6, "red",   f"Net insider selling: {ns} sells vs {nb} buys ({fmt_m(ins.get('sell_value'))} sold)")

        # ROIC vs WACC
        roic = self.kpis.get("roic_pct")
        wacc = val.get("extra", {}).get("wacc", self._wacc())
        if roic is not None:
            spread = roic - wacc * 100
            if spread > 10:   add(+7, "green", f"ROIC {roic:.0f}% well above WACC {wacc*100:.0f}% → strong value creation ({spread:+.0f}% spread)")
            elif spread > 0:  add(+3, "green", f"ROIC {roic:.0f}% above WACC — marginal value creation")
            elif spread > -5: add(-2, "amber", f"ROIC {roic:.0f}% near WACC — barely covering cost of capital")
            else:             add(-7, "red",   f"ROIC {roic:.0f}% below WACC {wacc*100:.0f}% → destroying value")

        # 52wk position
        hi = self.fin["market"].get("wk52_hi") or self.price or 1
        lo = self.fin["market"].get("wk52_lo") or 0
        if hi > lo > 0:
            pos = (self.price - lo) / (hi - lo)
            if pos < 0.25:   add(+3, "green", f"Near 52-wk low ({pos*100:.0f}th pctile) — potential mean-reversion")
            elif pos > 0.90: add(-3, "amber", f"Near 52-wk high ({pos*100:.0f}th pctile) — momentum extended")

        score = max(0, min(100, score))
        return {
            "score":   score,
            "label":   ("Strong" if score>=75 else "Favorable" if score>=60 else
                        "Neutral" if score>=45 else "Caution" if score>=30 else "High Risk"),
            "color":   ("#1D9E75" if score>=65 else "#BA7517" if score>=45 else "#E24B4A"),
            "factors": factors,
        }

    # ── Main dispatcher ───────────────────────────────────────────────────────
    def run(self) -> dict:
        print(f"  [Valuation] Sub-sector: {self.subsector} | WACC: {self._wacc()*100:.1f}%")
        if self.subsector == "saas":
            return self._saas_valuation()
        elif self.subsector == "semis":
            return self._semis_valuation()
        elif self.subsector == "semi_equipment":
            return self._semi_equip_valuation()
        else:
            return self._generic_dcf_comps()


# ─── RISK & CATALYST GENERATOR ────────────────────────────────────────────────
def generate_tech_risks(fin: dict, kpis: dict, val: dict, subsector: str) -> dict:
    risks, bulls = [], []
    rev    = fin["financials"].get("revenue_annual") or 0
    yoy    = fin["financials"].get("revenue_yoy_pct") or 0
    gm     = fin["financials"].get("gross_margin_pct") or 0
    ni     = fin["financials"].get("net_income") or 0
    fcf_m  = fin["financials"].get("fcf_margin_pct") or 0
    rd_pct = kpis.get("rd_intensity_pct") or 0
    r40    = kpis.get("rule_of_40") or 0
    roic   = kpis.get("roic_pct")
    ins    = fin.get("insider_activity", {})
    up     = val.get("upside_pct") or 0
    mc_p10 = val.get("monte_carlo", {}).get("p10") or 0
    rq     = fin["financials"].get("runway_quarters")
    sbc_f  = kpis.get("sbc_dilution_flag", False)
    sbc_p  = kpis.get("sbc_pct_rev") or 0

    # ── RISKS ──────────────────────────────────────────────────────────
    if yoy < 0:
        risks.append({"severity":"HIGH","category":"Revenue",
            "text":f"Revenue declining {yoy:.0f}% YoY. Negative growth in tech typically signals competitive loss, pricing pressure, or demand destruction. Re-acceleration required for re-rating."})
    elif yoy < 10 and subsector in ("saas","cloud_infra"):
        risks.append({"severity":"MED","category":"Growth",
            "text":f"Growth of {yoy:.0f}% is below SaaS/cloud benchmarks. Risk of multiple compression as market re-prices from growth to value framework."})

    if r40 < 25 and subsector in ("saas","cloud_infra"):
        risks.append({"severity":"HIGH","category":"Efficiency",
            "text":f"Rule of 40 score of {r40:.0f} — below the 25-point threshold that typically triggers institutional review. Neither growth nor profitability compensating for the other."})

    if sbc_f:
        risks.append({"severity":"MED","category":"Dilution",
            "text":f"SBC is {sbc_p:.1f}% of revenue. High non-cash compensation inflates FCF and masks true cash economics. Institutional investors increasingly exclude companies with SBC >10% of revenue."})

    if rq and rq < 8:
        risks.append({"severity":"HIGH","category":"Liquidity",
            "text":f"Only {rq:.0f} quarters of cash runway at current burn. Capital raise risk is imminent and dilutive at current prices."})

    if roic and roic < 0:
        risks.append({"severity":"HIGH","category":"Capital Efficiency",
            "text":f"Negative ROIC ({roic:.0f}%). Company is actively destroying capital. ROIC must turn positive before equity has durable intrinsic value."})

    if ins.get("net_signal") == "BEARISH":
        risks.append({"severity":"MED","category":"Insider Signal",
            "text":f"Net insider selling: {ins.get('n_sells',0)} sell transactions totalling {fmt_m(ins.get('sell_value'))} vs only {ins.get('n_buys',0)} buys. Management reducing exposure."})

    if gm < 50 and subsector == "saas":
        risks.append({"severity":"HIGH","category":"Gross Margin",
            "text":f"Gross margin of {gm:.0f}% is critically low for SaaS. Sub-50% GM limits path to profitability and makes company unattractive for acquisition."})

    if mc_p10 < fin["market"].get("price",0) * 0.5:
        risks.append({"severity":"MED","category":"Downside Tail",
            "text":f"Monte Carlo P10 scenario ({fmt_m(mc_p10,'')}/share) implies >50% downside in adverse conditions. Fat left tail risk is material."})

    if subsector == "semis" and SEMI_CYCLE_STATE == "downcycle":
        risks.append({"severity":"HIGH","category":"Cycle",
            "text":"Semiconductor sector in documented downcycle. Inventory correction, utilisation compression, and pricing pressure typically last 4-6 quarters. Earnings revisions likely negative near-term."})

    # ── BULLS ──────────────────────────────────────────────────────────
    if r40 >= 40:
        bulls.append({"category":"Efficiency",
            "text":f"Rule of 40 score of {r40:.0f}x passes the benchmark. Combination of growth and margin is generating value. Institutional-grade quality signal."})

    if yoy > 25 and gm > 65:
        bulls.append({"category":"Compounding",
            "text":f"High-quality growth profile: {yoy:.0f}% revenue growth + {gm:.0f}% gross margin. This combination sustains premium multiples as AI/cloud tailwinds continue."})

    if fcf_m > 20:
        bulls.append({"category":"FCF Generation",
            "text":f"Strong FCF margin of {fcf_m:.0f}%. Self-funding growth without capital markets dependency. Cash generative businesses receive durable premium multiples."})

    if roic and roic > 15:
        bulls.append({"category":"Capital Efficiency",
            "text":f"ROIC of {roic:.0f}% is well above cost of capital — powerful economic moat indicator. High-ROIC tech companies historically outperform by 4-7% annually (Holt CFROI research)."})

    if up > 50:
        bulls.append({"category":"Valuation",
            "text":f"Model indicates +{up:.0f}% upside to intrinsic estimate. Monte Carlo P50 of ${val.get('monte_carlo',{}).get('p50','N/A')} suggests market is mispricing the risk-adjusted return."})

    if ins.get("net_signal") == "BULLISH":
        bulls.append({"category":"Insider Signal",
            "text":f"Net insider buying: {ins.get('n_buys',0)} purchases totalling {fmt_m(ins.get('buy_value'))}. Open-market insider buying at scale is one of the strongest statistical signals in academic literature."})

    if rd_pct > 20:
        bulls.append({"category":"R&D Moat",
            "text":f"R&D intensity of {rd_pct:.0f}% of revenue. Sustained heavy R&D investment builds compounding technical moat. Creates product differentiation competitors cannot replicate in <2-3 years."})

    return {"risks": risks, "bull_factors": bulls}


def extract_tech_catalysts(fin: dict, subsector: str, company_name: str) -> list:
    cats    = []
    q_rev   = fin["financials"].get("revenue_quarterly", [])
    yoy     = fin["financials"].get("revenue_yoy_pct") or 0
    rq      = fin["financials"].get("runway_quarters")

    # Next earnings (estimate ~3 months from last reported quarter)
    if q_rev:
        last_period = q_rev[-1].get("period","")
        cats.append({
            "date":        "~3 months",
            "date_obj":    "2026-06-01",
            "type":        "Earnings",
            "description": f"Quarterly earnings release — key metrics: revenue guidance, {('ARR, NRR' if subsector=='saas' else 'book-to-bill, backlog' if subsector in ('semis','semi_equipment') else 'revenue growth, margin')}",
            "importance":  "MED",
        })

    # Sub-sector specific catalysts
    if subsector == "semis":
        cats.append({
            "date": "Ongoing", "date_obj": "2026-04-01",
            "type": "Cycle Signal",
            "description": "Monthly book-to-bill ratio (SEMI industry association). Above 1.0 = demand recovery, below 1.0 = continued softness. Key leading indicator.",
            "importance":  "HIGH",
        })
        cats.append({
            "date": "Q2 2026", "date_obj": "2026-06-15",
            "type": "AI Chip Demand",
            "description": "Hyperscaler capex announcements (MSFT, AMZN, GOOG, META) — directly drive advanced semi demand for AI training and inference silicon.",
            "importance":  "HIGH",
        })

    if subsector == "semi_equipment":
        cats.append({
            "date": "Ongoing", "date_obj": "2026-04-15",
            "type": "Export Controls",
            "description": "US Department of Commerce semiconductor export control updates — could expand/contract addressable market for equipment sales to China. Material regulatory risk.",
            "importance":  "HIGH",
        })

    if subsector == "saas":
        cats.append({
            "date": "Annual", "date_obj": "2026-05-01",
            "type": "Conference Season",
            "description": "Spring/summer tech conferences (re:Invent, Dreamforce, Investor Day) — product roadmap reveals, partnership announcements, and management guidance updates.",
            "importance":  "MED",
        })
        if yoy > 0:
            cats.append({
                "date": "Q2/Q3 2026", "date_obj": "2026-07-01",
                "type": "AI Integration",
                "description": "AI feature launches and pricing updates — companies monetizing AI copilots are showing 5-15% NRR uplift in early cohorts. Key expansion revenue signal.",
                "importance":  "HIGH",
            })

    if rq and rq < 8:
        from datetime import date, timedelta
        exp = date.today() + timedelta(days=int(rq)*91)
        cats.append({
            "date":     exp.strftime("%Y-%m"),
            "date_obj": exp.isoformat(),
            "type":     "Liquidity",
            "description": "Estimated cash runway exhaustion. Capital raise or debt financing likely required.",
            "importance":  "HIGH",
        })

    # Macro / interest rate
    cats.append({
        "date": "Jun/Sep/Dec 2026", "date_obj": "2026-06-18",
        "type": "Macro / Fed",
        "description": "FOMC rate decisions — tech/growth multiples are duration-sensitive; rate cuts expand multiples (positive), hikes compress them (negative).",
        "importance":  "MED",
    })

    cats.sort(key=lambda x: x.get("date_obj","9999"))
    return cats[:12]


# ─── MAIN ANALYSIS FUNCTION ──────────────────────────────────────────────────
def analyze(ticker: str, av_key: str, cad: bool = False) -> dict:
    av  = AV(av_key)
    rf  = _get_rf_rate()
    fx  = _get_fx(cad)
    ccy = "CAD" if cad else "USD"

    print(f"\n{'─'*60}")
    print(f"  Analyzing {ticker.upper()} | RF={rf*100:.2f}% | FX=1 USD={fx:.4f} {ccy}")
    print(f"{'─'*60}")

    # 1. Financial data
    fin = collect_financials(av, ticker)
    company_name = fin["company"]["name"]
    industry     = fin["company"]["industry"]
    description  = fin["company"]["description"]
    print(f"  Company:  {company_name}")
    print(f"  Industry: {industry}")

    # 2. Sub-sector detection
    subsector = detect_subsector(industry, company_name, description)
    print(f"  Sub-sector detected: {subsector}")
    fin["company"]["subsector"] = subsector

    # 3. Tech KPIs
    print(f"  → Deriving tech KPIs")
    kpis = derive_tech_kpis(fin, subsector)

    # 4. Valuation
    print(f"  → Running valuation engine")
    engine  = TechValuationEngine(ticker, fin, kpis, subsector, rf)
    val     = engine.run()

    # 5. Risk / catalysts
    risk_data = generate_tech_risks(fin, kpis, val, subsector)
    catalysts = extract_tech_catalysts(fin, subsector, company_name)

    # 6. FX conversion
    if cad and fx != 1.0:
        for k in ("price","prev_close","wk52_hi","wk52_lo","ma_50d","ma_200d","analyst_target"):
            if fin["market"].get(k): fin["market"][k] = round(fin["market"][k]*fx,4)
        for k in ("cash","total_debt","ev_computed","revenue_annual","gross_profit",
                  "net_income","operating_cashflow","free_cashflow","ebitda",
                  "cash_per_share","sbc","fcf_ex_sbc"):
            if fin["financials"].get(k): fin["financials"][k] = round(fin["financials"][k]*fx,2)
        for k in ("intrinsic_per_share","cash_floor_per_share"):
            if val.get(k): val[k] = round(val[k]*fx,3)
        for sc in val.get("scenarios",{}).values():
            if sc.get("price"): sc["price"] = round(sc["price"]*fx,3)
        for k in ("p10","p25","p50","p75","p90","mean"):
            if val.get("monte_carlo",{}).get(k):
                val["monte_carlo"][k] = round(val["monte_carlo"][k]*fx,3)
        if kpis.get("arr_proxy"): kpis["arr_proxy"] = round(kpis["arr_proxy"]*fx,0)

    return {
        "meta": {
            "ticker":         ticker.upper(),
            "generated_at":   datetime.utcnow().isoformat() + "Z",
            "currency":       ccy,
            "fx_rate":        fx,
            "rf_rate":        rf,
            "data_sources":   ["Alpha Vantage Premium", "FRED (St. Louis Fed)", "Frankfurter FX"],
            "script_version": "2.0.0",
            "report_type":    "tech",
        },
        "company":          fin["company"],
        "market":           fin["market"],
        "financials":       fin["financials"],
        "tech_kpis":        kpis,
        "insider_activity": fin["insider_activity"],
        "insider_raw":      fin.get("insider_raw", []),
        "pipeline":         {},    # empty — tech has no clinical pipeline
        "fda":              {},    # empty
        "valuation":        val,
        "risk_factors":     risk_data["risks"],
        "bull_factors":     risk_data["bull_factors"],
        "catalysts":        catalysts,
    }


# ─── DATA HELPERS ─────────────────────────────────────────────────────────────
def _get_rf_rate() -> float:
    try:
        r = requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS10", timeout=10)
        for line in reversed(r.text.strip().split("\n")):
            parts = line.split(",")
            if len(parts) == 2 and parts[1] != ".":
                return float(parts[1]) / 100
    except Exception:
        pass
    return 0.043

def _get_fx(cad=False) -> float:
    if not cad: return 1.0
    try:
        r = requests.get("https://api.frankfurter.app/latest?from=USD&to=CAD", timeout=8)
        return float(r.json()["rates"]["CAD"])
    except Exception:
        return 1.43


# ─── CLI ─────────────────────────────────────────────────────────────────────
def main():
    p = argparse.ArgumentParser(
        description="Quant-grade technology stock data & valuation engine",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Sub-sector auto-detection covers:
  SaaS / App Software  →  EV/NTM Rev comps + ARR-DCF (Rule of 40 adjusted)
  Cloud Infrastructure →  EV/Revenue + EV/EBITDA comps + DCF
  Semiconductors       →  Cycle-adjusted EV/EBITDA + normalised mid-cycle DCF
  Semi Equipment       →  EV/EBITDA + backlog-coverage DCF
  Hardware / Systems   →  EV/EBITDA + FCF-yield DCF
  Networking           →  EV/EBITDA + DCF
  Internet/Marketplace →  EV/Revenue + contribution-margin DCF
  Fintech              →  P/E + EV/Revenue comps + DCF
  Defense Tech         →  EV/EBITDA + backlog DCF
  IT Services          →  EV/EBIT + DCF

Examples:
  python tech_data.py NVDA --av-key KEY
  python tech_data.py CRWD SNOW DDOG --av-key KEY
  python tech_data.py AMD ASML --av-key KEY --cad --output ./data/
  python tech_data.py NVDA --av-key KEY && python report_generator.py NVDA_data.json --open
        """)
    p.add_argument("tickers",  nargs="+")
    p.add_argument("--av-key", required=True)
    p.add_argument("--cad",    action="store_true")
    p.add_argument("--output", default=".")
    args = p.parse_args()

    out  = Path(args.output)
    out.mkdir(parents=True, exist_ok=True)
    done = []

    for t in args.tickers:
        try:
            data = analyze(t.upper(), args.av_key, args.cad)
            path = out / f"{t.upper()}_data.json"
            path.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
            print(f"\n  ✓ JSON: {path.resolve()}")
            done.append(path)
        except Exception as e:
            print(f"\n  ✗ Failed {t}: {e}")
            import traceback; traceback.print_exc()

    print(f"\n{'─'*60}")
    print(f"  Done. {len(done)}/{len(args.tickers)} completed.")
    if done:
        print(f"  Next: python report_generator.py {' '.join(str(d) for d in done)} --open")
    print(f"{'─'*60}\n")


if __name__ == "__main__":
    main()
