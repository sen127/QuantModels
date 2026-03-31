from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np

from .schemas import ValuationAssumption, ValuationOutput
from .valuation_assets import npv_factor


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return float(default)
        txt = str(value).strip()
        if txt == "" or txt.lower() in {"none", "nan", "null", "na", "n/a"}:
            return float(default)
        return float(txt)
    except Exception:
        return float(default)


def _clip(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(value)))


def load_config() -> Dict[str, Any]:
    config_path = Path(__file__).resolve().parents[1] / "config_biotech.json"
    with open(config_path, "r", encoding="utf-8") as f:
        return json.load(f)


def determine_class(financials: Dict[str, Any], assets: List[Dict[str, Any]], approved_drug_count: int = 0) -> str:
    revenue = _safe_float(financials.get("revenue_ttm") or financials.get("revenue_annual"), 0.0)
    phases = {str(a.get("phase") or a.get("highest_phase") or "NA").upper() for a in assets}

    has_phase3 = bool(phases.intersection({"PHASE3", "PHASE4"}))
    has_phase2 = "PHASE2" in phases
    has_pipeline = len(assets) > 0
    has_approved = approved_drug_count > 0 or "PHASE4" in phases

    if revenue > 100_000_000 and not has_phase2 and not has_phase3:
        return "Class D"
    if revenue > 20_000_000 and (has_pipeline or has_approved):
        return "Class E"
    if has_phase3:
        return "Class C"
    if has_phase2:
        return "Class B"
    return "Class A"


def determine_wacc(
    company_class: str,
    market_beta: float,
    financials: Dict[str, Any],
    config: Dict[str, Any],
) -> Tuple[float, float, float]:
    fin_cfg = config.get("financial", {}) or {}
    wacc_cfg = config.get("wacc", {}) or {}
    filt_cfg = config.get("filters", {}) or {}

    rf_rate = _safe_float(fin_cfg.get("rf_rate"), 0.042)
    erp = _safe_float(fin_cfg.get("erp"), 0.055)

    beta_cap = _safe_float(filt_cfg.get("max_beta_for_wacc"), 2.2)
    beta = _safe_float(market_beta, 1.4)
    beta_used = _clip(beta, 0.8, beta_cap)

    ebit_ttm = _safe_float(financials.get("ebit_ttm"), float("nan"))
    profitable = bool(ebit_ttm == ebit_ttm and ebit_ttm > 0)

    base_capm = rf_rate + beta_used * erp

    if company_class == "Class D":
        if profitable:
            bmin = _safe_float(wacc_cfg.get("profitable_min"), 0.085)
            bmax = _safe_float(wacc_cfg.get("profitable_max"), 0.13)
            premium = 0.01
        else:
            bmin = _safe_float(wacc_cfg.get("commercial_min"), 0.095)
            bmax = _safe_float(wacc_cfg.get("commercial_max"), 0.145)
            premium = 0.025
    elif company_class in {"Class C", "Class E"}:
        bmin = _safe_float(wacc_cfg.get("phase3_min"), 0.11)
        bmax = _safe_float(wacc_cfg.get("phase3_max"), 0.135)
        premium = 0.02
    elif company_class == "Class B":
        bmin = _safe_float(wacc_cfg.get("phase2_min"), 0.12)
        bmax = _safe_float(wacc_cfg.get("phase2_max"), 0.15)
        premium = 0.03
    else:
        bmin = _safe_float(wacc_cfg.get("phase1_min"), 0.14)
        bmax = _safe_float(wacc_cfg.get("phase1_max"), 0.18)
        premium = 0.045

    runway_quarters = _safe_float(financials.get("runway_quarters"), float("nan"))
    if runway_quarters == runway_quarters and runway_quarters < 6:
        premium += 0.01

    raw_wacc = base_capm + premium
    wacc = _clip(raw_wacc, bmin, bmax)
    return wacc, rf_rate, beta_used


def _estimate_dilution(financials: Dict[str, Any], market_price: float, config: Dict[str, Any]) -> Dict[str, float]:
    dcfg = config.get("dilution", {}) or {}

    cash = _safe_float(financials.get("cash"), 0.0)
    burn_q = _safe_float(financials.get("quarterly_burn") or financials.get("avg_quarterly_burn"), 0.0)
    shares = max(_safe_float(financials.get("shares_outstanding"), 0.0), 0.0)
    runway_q = _safe_float(financials.get("runway_quarters"), float("nan"))

    target_months = _safe_float(dcfg.get("target_runway_months"), 18.0)
    target_quarters = target_months / 3.0

    if burn_q <= 0 or shares <= 0:
        return {
            "raise_amount": 0.0,
            "offer_price": max(market_price, 0.0),
            "expected_new_shares": 0.0,
            "diluted_shares": shares,
            "dilution_factor": 1.0,
            "financing_discount": 0.0,
        }

    if not (runway_q == runway_q) and burn_q > 0:
        runway_q = cash / burn_q if burn_q > 0 else float("nan")

    if runway_q == runway_q and runway_q >= max(target_quarters, 10.0):
        return {
            "raise_amount": 0.0,
            "offer_price": max(market_price, 0.0),
            "expected_new_shares": 0.0,
            "diluted_shares": shares,
            "dilution_factor": 1.0,
            "financing_discount": 0.0,
        }

    discount = _safe_float(
        dcfg.get("financing_discount_weak") if (runway_q == runway_q and runway_q < 6.0) else dcfg.get("financing_discount_healthy"),
        0.20 if (runway_q == runway_q and runway_q < 6.0) else 0.10,
    )
    discount = _clip(discount, 0.05, 0.35)

    target_buffer_cash = max(0.0, burn_q * target_quarters)
    raise_amount = max(4.0 * burn_q, target_buffer_cash - cash)

    px = max(_safe_float(market_price, 0.0), 0.0)
    offer_price = max(0.25, px * (1.0 - discount)) if px > 0 else 1.0
    expected_new_shares = raise_amount / offer_price if offer_price > 0 else 0.0

    diluted_shares = shares + expected_new_shares
    dilution_factor = diluted_shares / shares if shares > 0 else 1.0

    return {
        "raise_amount": float(raise_amount),
        "offer_price": float(offer_price),
        "expected_new_shares": float(expected_new_shares),
        "diluted_shares": float(diluted_shares),
        "dilution_factor": float(dilution_factor),
        "financing_discount": float(discount),
    }


def _pv_burn_to_inflection(financials: Dict[str, Any], wacc: float) -> float:
    burn_q = _safe_float(financials.get("quarterly_burn") or financials.get("avg_quarterly_burn"), 0.0)
    if burn_q <= 0:
        return 0.0

    runway_q = _safe_float(financials.get("runway_quarters"), float("nan"))
    years = 3.0
    if runway_q == runway_q and runway_q > 0:
        years = _clip(runway_q / 4.0, 1.5, 6.0)

    whole_years = max(1, int(math.floor(years)))
    pv = 0.0
    burn_annual = burn_q * 4.0
    for yr in range(1, whole_years + 1):
        pv += burn_annual * npv_factor(wacc, float(yr))
    rem = years - float(whole_years)
    if rem > 0:
        pv += (burn_annual * rem) * npv_factor(wacc, years)
    return float(pv)


def _compute_dcf_component(
    financials: Dict[str, Any],
    wacc: float,
    config: Dict[str, Any],
) -> Dict[str, Any]:
    revenue = _safe_float(financials.get("revenue_ttm") or financials.get("revenue_annual"), 0.0)
    if revenue <= 0:
        return {}

    fin_cfg = config.get("financial", {}) or {}
    tax_rate = _clip(_safe_float(fin_cfg.get("tax_rate"), 0.21), 0.0, 0.40)
    terminal_growth = _clip(_safe_float(fin_cfg.get("terminal_growth_mature"), 0.03), 0.01, 0.05)

    # Conservative growth/margin ramp suitable for generic commercial biotech/tools.
    growth = [0.12, 0.10, 0.08, 0.06, 0.05]
    target_ebit_margin = _clip(_safe_float((config.get("valuation", {}) or {}).get("dcf_target_ebit_margin"), 0.22), 0.08, 0.45)
    start_ebit_margin = _clip(_safe_float(financials.get("ebit_ttm"), 0.0) / revenue if revenue > 0 else 0.0, -0.20, 0.40)

    capex_ratio = _clip(_safe_float((config.get("valuation", {}) or {}).get("dcf_capex_ratio"), 0.05), 0.01, 0.12)
    nwc_ratio = _clip(_safe_float((config.get("valuation", {}) or {}).get("dcf_nwc_ratio"), 0.02), 0.0, 0.08)

    fcf_schedule: List[Dict[str, Any]] = []
    rev = revenue
    pv_fcfs = 0.0

    for year, g in enumerate(growth, start=1):
        rev = rev * (1.0 + g)
        t = float(year) / float(len(growth))
        ebit_margin = start_ebit_margin + (target_ebit_margin - start_ebit_margin) * t
        ebit = rev * ebit_margin
        nopat = ebit * (1.0 - tax_rate)
        capex = rev * capex_ratio
        delta_nwc = rev * nwc_ratio
        fcf = nopat - capex - delta_nwc
        pv_fcf = fcf * npv_factor(wacc, float(year))
        pv_fcfs += pv_fcf
        fcf_schedule.append(
            {
                "year": year,
                "revenue": float(rev),
                "ebit_margin": float(ebit_margin * 100.0),
                "fcf": float(fcf),
                "pv_fcf": float(pv_fcf),
            }
        )

    terminal_fcf = fcf_schedule[-1]["fcf"] * (1.0 + terminal_growth)
    denom = max(0.01, (wacc - terminal_growth))
    terminal_value = terminal_fcf / denom
    pv_terminal = terminal_value * npv_factor(wacc, float(len(growth)))

    ev = pv_fcfs + pv_terminal
    return {
        "fcf_schedule": fcf_schedule,
        "pv_fcfs": float(pv_fcfs),
        "pv_terminal": float(pv_terminal),
        "ev": float(ev),
        "terminal_growth": float(terminal_growth),
    }


def _build_scenarios(base_price: float, market_price: float, company_class: str) -> Dict[str, Dict[str, Any]]:
    # Wider dispersion for early-stage biotech.
    if company_class == "Class A":
        bear_mult, bull_mult = 0.55, 1.85
    elif company_class == "Class B":
        bear_mult, bull_mult = 0.65, 1.65
    elif company_class == "Class C":
        bear_mult, bull_mult = 0.72, 1.50
    else:
        bear_mult, bull_mult = 0.80, 1.30

    bear = max(0.01, base_price * bear_mult)
    bull = max(0.01, base_price * bull_mult)

    def _upside(px: float) -> float | None:
        if market_price <= 0:
            return None
        return (px - market_price) / market_price * 100.0

    return {
        "bear": {
            "price": float(bear),
            "upside": _upside(bear),
            "assumptions": "Delay/financing headwind scenario.",
        },
        "base": {
            "price": float(base_price),
            "upside": _upside(base_price),
            "assumptions": "Risk-adjusted base case assumptions.",
        },
        "bull": {
            "price": float(bull),
            "upside": _upside(bull),
            "assumptions": "Execution upside and stronger uptake scenario.",
        },
    }


def _monte_carlo(base_price: float, company_class: str, n: int) -> Dict[str, Any]:
    if n <= 0 or base_price <= 0:
        return {"mean": base_price, "p10": base_price, "p25": base_price, "p50": base_price, "p75": base_price, "p90": base_price, "n_simulations": 0}

    sigma = {
        "Class A": 0.70,
        "Class B": 0.55,
        "Class C": 0.45,
        "Class D": 0.30,
        "Class E": 0.40,
    }.get(company_class, 0.45)

    rng = np.random.default_rng(42)
    draws = rng.lognormal(mean=math.log(max(base_price, 0.01)), sigma=sigma, size=int(n))

    return {
        "mean": float(np.mean(draws)),
        "p10": float(np.percentile(draws, 10)),
        "p25": float(np.percentile(draws, 25)),
        "p50": float(np.percentile(draws, 50)),
        "p75": float(np.percentile(draws, 75)),
        "p90": float(np.percentile(draws, 90)),
        "n_simulations": int(n),
    }


def _dashboard_signal_score(financials: Dict[str, Any], evaluated_assets: List[Dict[str, Any]]) -> Dict[str, Any]:
    # Explicitly non-valuation metric.
    score = 50
    factors: List[Dict[str, Any]] = []

    runway = _safe_float(financials.get("runway_quarters"), float("nan"))
    if runway == runway:
        if runway < 4:
            score -= 15
            factors.append({"color": "red", "delta": -15, "text": f"Runway {runway:.1f}Q < 4Q."})
        elif runway < 8:
            score -= 8
            factors.append({"color": "amber", "delta": -8, "text": f"Runway {runway:.1f}Q < 8Q."})
        else:
            score += 6
            factors.append({"color": "green", "delta": 6, "text": f"Runway {runway:.1f}Q."})

    if len(evaluated_assets) <= 1:
        score -= 10
        factors.append({"color": "red", "delta": -10, "text": "Single-asset concentration."})
    elif len(evaluated_assets) >= 3:
        score += 5
        factors.append({"color": "green", "delta": 5, "text": "Multiple assets reduce concentration."})

    avg_design = np.mean([_safe_float(a.get("trial_design_score"), 50.0) for a in evaluated_assets]) if evaluated_assets else 50.0
    if avg_design >= 70:
        score += 6
        factors.append({"color": "green", "delta": 6, "text": f"Average trial design score {avg_design:.0f}."})
    elif avg_design < 45:
        score -= 6
        factors.append({"color": "amber", "delta": -6, "text": f"Average trial design score {avg_design:.0f}."})

    score = int(_clip(score, 0, 100))
    if score >= 70:
        label, color = "Favorable", "#1D9E75"
    elif score >= 50:
        label, color = "Balanced", "#BA7517"
    else:
        label, color = "Caution", "#C0392B"

    return {
        "score": score,
        "label": label,
        "color": color,
        "factors": factors,
        "note": "dashboard_signal_score only; not used in valuation.",
    }


def evaluate_company(
    ticker: str,
    financials: Dict[str, Any],
    evaluated_assets: List[Dict[str, Any]],
    fda_data: Dict[str, Any],
    *,
    market: Dict[str, Any] | None = None,
    config: Dict[str, Any] | None = None,
) -> ValuationOutput:
    cfg = config or load_config()
    market = market or {}

    company_class = determine_class(financials, evaluated_assets, approved_drug_count=int(fda_data.get("approved_drug_count") or 0))

    market_price = _safe_float(market.get("price") or financials.get("price"), 0.0)
    market_beta = _safe_float(market.get("beta"), 1.4)

    wacc, rf_rate, beta_used = determine_wacc(company_class, market_beta, financials, cfg)

    cash = _safe_float(financials.get("cash"), 0.0)
    debt = _safe_float(financials.get("total_debt"), 0.0)
    shares = max(_safe_float(financials.get("shares_outstanding"), 0.0), 1.0)

    net_cash = cash - debt
    cash_floor_per_share = net_cash / shares if shares > 0 else 0.0

    total_pipeline_rnpv = float(sum(_safe_float(a.get("rnpv"), 0.0) for a in evaluated_assets))
    pv_burn = _pv_burn_to_inflection(financials, wacc)

    dilution = _estimate_dilution(financials, market_price, cfg)

    base_equity_pre_raise = net_cash + total_pipeline_rnpv - pv_burn
    # Explicit financing assumption: new cash raised offsets dilution; add raise amount to equity.
    base_equity_post_raise = base_equity_pre_raise + _safe_float(dilution.get("raise_amount"), 0.0)

    diluted_shares = max(_safe_float(dilution.get("diluted_shares"), shares), 1.0)
    base_price_rnpv = base_equity_post_raise / diluted_shares

    dcf_block = _compute_dcf_component(financials, wacc, cfg)
    dcf_equity = 0.0
    dcf_price = 0.0
    if dcf_block:
        dcf_equity = _safe_float(dcf_block.get("ev"), 0.0) - debt + cash
        dcf_price = dcf_equity / diluted_shares if diluted_shares > 0 else 0.0

    method = "SoTP rNPV"
    method_label = "Pipeline SoTP rNPV"
    intrinsic_per_share = base_price_rnpv
    equity_value = base_equity_post_raise

    val_cfg = cfg.get("valuation", {}) or {}
    blend_rnpv = _safe_float(val_cfg.get("phase3_blend_rnpv_weight"), 0.70)
    blend_dcf = _safe_float(val_cfg.get("phase3_blend_dcf_weight"), 0.30)

    if company_class == "Class D" and dcf_price > 0:
        method = "DCF + Comps"
        method_label = "Commercial DCF/Comps"
        intrinsic_per_share = dcf_price
        equity_value = dcf_equity
    elif company_class == "Class E" and dcf_price > 0:
        method = "Blended rNPV + DCF"
        method_label = "Hybrid blend (pipeline + commercial)"
        intrinsic_per_share = blend_rnpv * base_price_rnpv + blend_dcf * dcf_price
        equity_value = intrinsic_per_share * diluted_shares
    elif company_class == "Class C" and _safe_float(financials.get("revenue_ttm"), 0.0) > 20_000_000 and dcf_price > 0:
        method = "Blended rNPV + DCF"
        method_label = "Late-stage blend (pipeline + early commercial)"
        intrinsic_per_share = blend_rnpv * base_price_rnpv + blend_dcf * dcf_price
        equity_value = intrinsic_per_share * diluted_shares

    upside_pct = None
    if market_price > 0:
        upside_pct = (intrinsic_per_share - market_price) / market_price * 100.0

    scenarios = _build_scenarios(intrinsic_per_share, market_price, company_class)

    mc_n = int(max(1000, _safe_float(val_cfg.get("monte_carlo_n"), 5000)))
    monte = _monte_carlo(intrinsic_per_share, company_class, mc_n)

    asset_rows: List[Dict[str, Any]] = []
    for asset in evaluated_assets:
        asset_rows.append(
            {
                "asset_name": asset.get("asset_name"),
                "phase": asset.get("phase") or asset.get("highest_phase"),
                "conditions": list(asset.get("conditions") or []),
                "pos": _safe_float(asset.get("pos_adjusted"), 0.0),
                "peak_sales_est": _safe_float(asset.get("peak_sales_est"), 0.0),
                "yrs_to_approval": _safe_float(asset.get("yrs_to_approval"), 0.0),
                "rnpv": _safe_float(asset.get("rnpv"), 0.0),
                "rnpv_per_share": _safe_float(asset.get("rnpv"), 0.0) / diluted_shares if diluted_shares > 0 else 0.0,
            }
        )

    assumptions = [
        ValuationAssumption(
            parameter="company_class",
            value=company_class,
            source="stage_matrix",
            confidence="Medium",
            evidence="Class A-E routing using revenue and pipeline stage.",
        ),
        ValuationAssumption(
            parameter="wacc",
            value=wacc,
            source="capm_stage_bounds",
            confidence="Medium",
            evidence=f"rf={rf_rate:.4f}, beta={beta_used:.2f}, class={company_class}",
        ),
        ValuationAssumption(
            parameter="dilution_factor",
            value=_safe_float(dilution.get("dilution_factor"), 1.0),
            source="expected_dilution_model",
            confidence="Medium",
            evidence=(
                f"raise={_safe_float(dilution.get('raise_amount'), 0.0):.0f}, "
                f"new_shares={_safe_float(dilution.get('expected_new_shares'), 0.0):.0f}"
            ),
        ),
        ValuationAssumption(
            parameter="pv_burn",
            value=pv_burn,
            source="corporate_burn_model",
            confidence="Low",
            evidence="PV of expected operating burn to inflection.",
        ),
    ]

    signal_score = _dashboard_signal_score(financials, evaluated_assets)

    return ValuationOutput(
        method=method,
        method_label=method_label,
        company_class=company_class,
        intrinsic_per_share=float(intrinsic_per_share),
        equity_value=float(equity_value),
        cash_floor_per_share=float(cash_floor_per_share),
        upside_pct=upside_pct,
        wacc=float(wacc),
        rf_rate=float(rf_rate),
        beta_used=float(beta_used),
        scenarios=scenarios,
        monte_carlo=monte,
        assumptions=assumptions,
        net_cash=float(net_cash),
        pv_burn=float(pv_burn),
        dilution_factor=float(_safe_float(dilution.get("dilution_factor"), 1.0)),
        total_pipeline_rnpv=float(total_pipeline_rnpv),
        asset_rnpvs=asset_rows,
        dcf=dcf_block,
        signal_score=signal_score,
    )
