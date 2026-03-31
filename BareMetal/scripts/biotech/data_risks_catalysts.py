from __future__ import annotations

from datetime import date
from typing import Any, Dict, List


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


def _severity_from_gap(actual: float, threshold: float, high_worse: bool = True) -> str:
    if high_worse:
        if actual >= threshold * 1.5:
            return "HIGH"
        if actual >= threshold:
            return "MED"
        return "LOW"
    if actual <= threshold * 0.6:
        return "HIGH"
    if actual <= threshold:
        return "MED"
    return "LOW"


def generate_risk_factors(
    financials: Dict[str, Any],
    assets: List[Dict[str, Any]],
    valuation: Dict[str, Any],
    fda: Dict[str, Any],
) -> List[Dict[str, Any]]:
    risks: List[Dict[str, Any]] = []

    runway_q = _safe_float(financials.get("runway_quarters"), float("nan"))
    burn_q = _safe_float(financials.get("quarterly_burn") or financials.get("avg_quarterly_burn"), 0.0)
    dilution_factor = _safe_float(valuation.get("dilution_factor"), 1.0)

    if runway_q == runway_q and burn_q > 0:
        sev = _severity_from_gap(runway_q, 8.0, high_worse=False)
        if sev in {"HIGH", "MED"}:
            risks.append(
                {
                    "severity": sev,
                    "category": "Liquidity",
                    "text": (
                        f"Cash runway is {runway_q:.1f} quarters with burn around ${burn_q:,.0f}/quarter; "
                        "financing risk is material."
                    ),
                    "metric": "runway_quarters",
                    "threshold": "8Q",
                    "actual": round(runway_q, 2),
                    "evidence_source": "financials.runway_quarters",
                }
            )

    if dilution_factor > 1.0:
        sev = _severity_from_gap(dilution_factor - 1.0, 0.20, high_worse=True)
        risks.append(
            {
                "severity": sev,
                "category": "Dilution",
                "text": (
                    f"Expected financing model implies dilution factor {dilution_factor:.2f}x "
                    "(share count expansion risk)."
                ),
                "metric": "dilution_factor",
                "threshold": "1.20x",
                "actual": round(dilution_factor, 3),
                "evidence_source": "valuation.expected_dilution_model",
            }
        )

    n_assets = len(assets)
    if n_assets <= 1:
        risks.append(
            {
                "severity": "HIGH",
                "category": "Concentration",
                "text": "Pipeline is concentrated in one primary asset; binary-event dependence is high.",
                "metric": "active_assets",
                "threshold": ">=2",
                "actual": n_assets,
                "evidence_source": "pipeline.assets",
            }
        )

    phase3 = sum(1 for a in assets if str(a.get("phase") or a.get("highest_phase") or "").upper() in {"PHASE3", "PHASE4"})
    phase2 = sum(1 for a in assets if str(a.get("phase") or a.get("highest_phase") or "").upper() == "PHASE2")
    if phase3 == 0 and phase2 == 0:
        risks.append(
            {
                "severity": "HIGH",
                "category": "Pipeline Stage",
                "text": "No Phase 2/3 assets detected; expected commercialization timeline remains long and uncertain.",
                "metric": "late_stage_assets",
                "threshold": ">=1",
                "actual": 0,
                "evidence_source": "pipeline.phase_distribution",
            }
        )

    terminated = sum(int((a.get("status_counts") or {}).get("TERMINATED", 0)) for a in assets)
    if terminated > 0:
        sev = _severity_from_gap(float(terminated), 2.0, high_worse=True)
        risks.append(
            {
                "severity": sev,
                "category": "Execution",
                "text": f"Historical terminated/suspended trial count is {terminated}; execution risk remains elevated.",
                "metric": "terminated_trials",
                "threshold": "<=2",
                "actual": terminated,
                "evidence_source": "pipeline.status_counts",
            }
        )

    approved_cnt = int(fda.get("approved_drug_count") or 0)
    revenue = _safe_float(financials.get("revenue_ttm") or financials.get("revenue_annual"), 0.0)
    if approved_cnt == 0 and revenue < 10_000_000:
        risks.append(
            {
                "severity": "MED",
                "category": "Commercialization",
                "text": "No approved products and immaterial revenue base; valuation depends heavily on future trial outcomes.",
                "metric": "approved_products",
                "threshold": ">=1 or revenue > $10M",
                "actual": approved_cnt,
                "evidence_source": "openFDA + financials",
            }
        )

    return risks


def extract_catalysts(assets: List[Dict[str, Any]], financials: Dict[str, Any]) -> List[Dict[str, Any]]:
    catalysts: List[Dict[str, Any]] = []

    today = date.today()

    for asset in assets:
        phase = str(asset.get("phase") or asset.get("highest_phase") or "NA")
        cdate = str(asset.get("next_catalyst_date") or "").strip()

        if cdate:
            importance = str(asset.get("next_catalyst_importance") or "MED").upper()
            catalysts.append(
                {
                    "date": cdate,
                    "type": "Primary Completion",
                    "description": f"{asset.get('asset_name', 'Asset')} ({phase}) primary completion milestone.",
                    "importance": importance,
                }
            )
        elif asset.get("lead_trial_nct"):
            importance = "HIGH" if phase in {"PHASE2", "PHASE3", "PHASE4"} else "MED"
            catalysts.append(
                {
                    "date": "TBD",
                    "type": "Trial Readout Estimate",
                    "description": f"Top-line readout window for {asset.get('asset_name', 'asset')} ({phase}).",
                    "importance": importance,
                }
            )

    runway_q = _safe_float(financials.get("runway_quarters"), float("nan"))
    if runway_q == runway_q and 0 < runway_q < 10:
        months = int(round(runway_q * 3.0))
        catalysts.append(
            {
                "date": f"~{months} months",
                "type": "Financing Window",
                "description": "Projected capital raise window before runway exhaustion.",
                "importance": "HIGH" if runway_q < 6 else "MED",
            }
        )

    next_earnings = str(financials.get("next_earnings_date") or "").strip()
    if next_earnings:
        catalysts.append(
            {
                "date": next_earnings,
                "type": "Earnings",
                "description": "Next earnings release.",
                "importance": "MED",
            }
        )

    def _sort_key(item: Dict[str, Any]) -> tuple[int, str]:
        d = str(item.get("date") or "")
        if d == "TBD" or d.startswith("~"):
            return (1, d)
        return (0, d)

    catalysts.sort(key=_sort_key)
    return catalysts
