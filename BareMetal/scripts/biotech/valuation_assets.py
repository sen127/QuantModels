from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Tuple


DEFAULT_PHASE_POS = {
    "EARLY_PHASE1": 0.052,
    "PHASE1": 0.052,
    "PHASE2": 0.156,
    "PHASE3": 0.586,
    "PHASE4": 0.95,
    "NA": 0.04,
}

DEFAULT_YEARS_TO_APPROVAL = {
    "EARLY_PHASE1": 9.5,
    "PHASE1": 8.5,
    "PHASE2": 5.5,
    "PHASE3": 2.5,
    "PHASE4": 0.5,
    "NA": 10.0,
}

DEFAULT_MARGIN_BY_MODALITY = {
    "partnered_royalty": 0.90,
    "small molecule": 0.42,
    "monoclonal antibody": 0.38,
    "cell therapy": 0.28,
    "gene therapy": 0.30,
    "mrna": 0.35,
    "diagnostics": 0.30,
    "unknown": 0.36,
}

DEFAULT_INDICATION_TAM = {
    "oncology": 2_500_000_000,
    "rare_disease": 300_000_000,
    "immunology": 1_000_000_000,
    "infectious_disease": 1_200_000_000,
    "default": 500_000_000,
}


def npv_factor(wacc: float, years: float) -> float:
    return 1.0 / ((1.0 + float(wacc)) ** float(years))


def _clip(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(value)))


def _norm_phase(value: Any) -> str:
    s = str(value or "NA").strip().upper().replace(" ", "_")
    if s == "EARLY_PHASE_1":
        s = "EARLY_PHASE1"
    if s not in DEFAULT_PHASE_POS:
        return "NA"
    return s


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


def _condition_bucket(conditions: List[str]) -> str:
    text = " ".join(str(x or "").lower() for x in (conditions or []))
    if any(k in text for k in ["oncology", "cancer", "tumor", "carcinoma"]):
        return "oncology"
    if any(k in text for k in ["rare", "orphan", "ultra-rare", "lysosomal"]):
        return "rare_disease"
    if any(k in text for k in ["ibd", "crohn", "ulcerative", "immun", "arthritis"]):
        return "immunology"
    if any(k in text for k in ["virus", "viral", "covid", "hiv", "influenza", "infection"]):
        return "infectious_disease"
    return "default"


def _ta_multiplier(conditions: List[str], config: Dict[str, Any]) -> float:
    mult_cfg = (config.get("valuation", {}) or {}).get("ta_multiplier", {})
    bucket = _condition_bucket(conditions)
    base = _safe_float(mult_cfg.get(bucket), 1.0)
    return _clip(base, 0.75, 1.20)


def _design_multiplier(score: float) -> float:
    s = _safe_float(score, 50.0)
    if s >= 85:
        return 1.20
    if s >= 70:
        return 1.10
    if s < 40:
        return 0.75
    return 1.00


def _execution_multiplier(asset_data: Dict[str, Any]) -> float:
    provided = asset_data.get("company_execution_multiplier")
    if provided is not None:
        return _clip(_safe_float(provided, 1.0), 0.85, 1.10)
    # Default to neutral unless explicitly provided by upstream evidence model.
    return 1.00


def _regulatory_multiplier(asset_data: Dict[str, Any]) -> float:
    designations = [str(x).lower() for x in (asset_data.get("regulatory_designations") or [])]
    m = 1.00
    if any("breakthrough" in d for d in designations):
        m += 0.05
    if any("rmat" in d for d in designations):
        m += 0.04
    if any("fast track" in d for d in designations):
        m += 0.03
    # Orphan should influence economics more than PoS; keep a small bump.
    if any("orphan" in d for d in designations):
        m += 0.01
    return _clip(m, 1.00, 1.12)


def _economics_share(asset_data: Dict[str, Any]) -> Tuple[float, float, float, str]:
    # Explicit fields win.
    explicit = asset_data.get("econ_share")
    if explicit is not None:
        econ = _clip(_safe_float(explicit, 1.0), 0.01, 1.0)
        royalty = _clip(_safe_float(asset_data.get("royalty_rate"), 0.0), 0.0, 1.0)
        profit_share = _clip(_safe_float(asset_data.get("profit_share"), 0.0), 0.0, 1.0)
        scope = str(asset_data.get("territory_scope") or asset_data.get("commercial_rights") or "Global")
        return econ, royalty, profit_share, scope

    rights = str(asset_data.get("commercial_rights") or "").lower()
    if "royalty" in rights:
        return 0.20, 0.20, 0.0, "Royalty"
    if "profit" in rights and "share" in rights:
        return 0.50, 0.0, 0.50, "Profit share"
    if "ex-us" in rights or "ex us" in rights:
        return 0.45, 0.0, 0.0, "Ex-US"
    if "us only" in rights:
        return 0.55, 0.0, 0.0, "US only"
    return 1.0, 0.0, 0.0, "Global"


def _peak_sales(asset_data: Dict[str, Any], config: Dict[str, Any]) -> Tuple[float, str, str]:
    guided = _safe_float(asset_data.get("peak_sales_guidance"), float("nan"))
    if guided == guided and guided > 0:  # not NaN and positive
        return guided, "company_guidance", "High"

    eligible_patients = _safe_float(asset_data.get("eligible_patients"), float("nan"))
    price_per_patient = _safe_float(asset_data.get("price_per_patient"), float("nan"))
    penetration = _safe_float(asset_data.get("peak_penetration"), float("nan"))
    geography_factor = _safe_float(asset_data.get("geography_factor"), 1.0)
    adherence_factor = _safe_float(asset_data.get("adherence_factor"), 1.0)

    if (
        eligible_patients == eligible_patients
        and eligible_patients > 0
        and price_per_patient == price_per_patient
        and price_per_patient > 0
        and penetration == penetration
        and penetration > 0
    ):
        peak = eligible_patients * price_per_patient * penetration * geography_factor * adherence_factor
        return max(0.0, peak), "patient_price_penetration", "Medium"

    val_cfg = config.get("valuation", {}) or {}
    tam_cfg = val_cfg.get("indication_tam", {}) or {}
    tam_map = dict(DEFAULT_INDICATION_TAM)
    tam_map.update({k: _safe_float(v, DEFAULT_INDICATION_TAM.get(k, 0.0)) for k, v in tam_cfg.items()})

    bucket = _condition_bucket(asset_data.get("conditions") or [])
    tam = _safe_float(tam_map.get(bucket), tam_map["default"])

    fallback_share_cfg = val_cfg.get("fallback_penetration", {}) or {}
    fallback_share = _safe_float(fallback_share_cfg.get(bucket), 0.10 if bucket == "oncology" else 0.05)
    peak = tam * fallback_share
    return max(0.0, peak), f"tam_proxy:{bucket}", "Low"


def _margin_for_asset(asset_data: Dict[str, Any], config: Dict[str, Any]) -> Tuple[float, str]:
    modality = str(asset_data.get("modality") or "unknown").strip().lower()
    econ_share, royalty_rate, _, _ = _economics_share(asset_data)
    if royalty_rate > 0 and econ_share <= 0.30:
        return 0.90, "royalty_model"

    val_cfg = config.get("valuation", {}) or {}
    margin_cfg = val_cfg.get("modality_operating_margin", {}) or {}
    margin_map = dict(DEFAULT_MARGIN_BY_MODALITY)
    margin_map.update({k: _safe_float(v, margin_map.get(k, 0.36)) for k, v in margin_cfg.items()})
    return _clip(_safe_float(margin_map.get(modality), margin_map["unknown"]), 0.15, 0.95), f"modality:{modality}"


def _years_to_approval(phase: str, config: Dict[str, Any]) -> float:
    years_cfg = (config.get("valuation", {}) or {}).get("years_to_approval", {})
    years = dict(DEFAULT_YEARS_TO_APPROVAL)
    years.update({k: _safe_float(v, years.get(k, DEFAULT_YEARS_TO_APPROVAL["NA"])) for k, v in years_cfg.items()})
    return _clip(_safe_float(years.get(phase), years["NA"]), 0.25, 15.0)


def _phase_pos(phase: str, config: Dict[str, Any]) -> float:
    pos_cfg = (config.get("valuation", {}) or {}).get("phase_pos_base", {})
    pos = dict(DEFAULT_PHASE_POS)
    pos.update({k: _safe_float(v, pos.get(k, DEFAULT_PHASE_POS["NA"])) for k, v in pos_cfg.items()})
    return _clip(_safe_float(pos.get(phase), pos["NA"]), 0.01, 0.98)


def _ramp_curve(asset_data: Dict[str, Any]) -> List[float]:
    conditions = " ".join(str(x or "").lower() for x in (asset_data.get("conditions") or []))
    if "oncology" in conditions or "cancer" in conditions or "rare" in conditions:
        return [0.20, 0.50, 0.75, 0.90, 1.00, 1.00, 0.95, 0.85, 0.70, 0.50]
    if "primary" in conditions or "cardio" in conditions or "metabolic" in conditions:
        return [0.10, 0.30, 0.50, 0.65, 0.80, 0.90, 1.00, 1.00, 0.90, 0.75]
    return [0.15, 0.40, 0.60, 0.75, 0.90, 1.00, 1.00, 0.90, 0.75, 0.55]


def evaluate_asset(
    asset_data: Dict[str, Any],
    wacc: float,
    config: Dict[str, Any],
    *,
    company_ticker: str = "",
    current_year: int | None = None,
) -> Dict[str, Any]:
    phase = _norm_phase(asset_data.get("highest_phase") or asset_data.get("phase"))
    conditions = list(asset_data.get("conditions") or [])

    pos_base = _phase_pos(phase, config)
    score = _safe_float(asset_data.get("trial_design_score"), 50.0)
    design_mult = _design_multiplier(score)
    ta_mult = _ta_multiplier(conditions, config)
    exec_mult = _execution_multiplier(asset_data)
    reg_mult = _regulatory_multiplier(asset_data)
    pos_adjusted = _clip(pos_base * design_mult * ta_mult * exec_mult * reg_mult, 0.01, 0.98)

    peak_sales, peak_source, peak_conf = _peak_sales(asset_data, config)
    years_to_approval = _years_to_approval(phase, config)

    op_margin, margin_source = _margin_for_asset(asset_data, config)
    econ_share, royalty_rate, profit_share, territory_scope = _economics_share(asset_data)

    cost_burden = _clip(_safe_float((config.get("valuation", {}) or {}).get("commercialization_cost_ratio"), 0.15), 0.0, 0.40)
    ramp = _ramp_curve(asset_data)

    pv_sum = 0.0
    for i, ramp_pct in enumerate(ramp, start=1):
        year_abs = years_to_approval + float(i)
        fcf = peak_sales * float(ramp_pct) * op_margin * (1.0 - cost_burden) * econ_share
        pv_sum += fcf * npv_factor(wacc, year_abs)

    rnpv = pos_adjusted * pv_sum

    confidence = "Low"
    if peak_conf == "Medium" and score >= 65:
        confidence = "Medium"
    if peak_conf == "High" and score >= 70 and phase in {"PHASE3", "PHASE4"}:
        confidence = "High"

    year0 = int(current_year or dt.date.today().year)
    launch_year_est = int(round(year0 + years_to_approval))

    indication = ", ".join(conditions[:2]) if conditions else "Unspecified"

    return {
        "asset_id": str(asset_data.get("asset_id") or str(asset_data.get("asset_name") or "").replace(" ", "_").lower()),
        "company_ticker": str(company_ticker or asset_data.get("company_ticker") or "").upper(),
        "asset_name": str(asset_data.get("asset_name") or "Unknown Asset"),
        "modality": str(asset_data.get("modality") or "unknown"),
        "indication": indication,
        "phase": phase,
        "lead_trial_nct": asset_data.get("lead_trial_nct"),
        "trial_design_score": int(round(score)),
        "regulatory_designations": list(asset_data.get("regulatory_designations") or []),
        "geography": str(asset_data.get("geography") or "Global"),
        "commercial_rights": str(asset_data.get("commercial_rights") or "Unknown"),
        "milestones": list(asset_data.get("milestones") or []),
        "launch_year_est": launch_year_est,
        "peak_sales_est": float(peak_sales),
        "peak_sales_source": peak_source,
        "pos_base": float(pos_base),
        "pos_adjusted": float(pos_adjusted),
        "wacc": float(wacc),
        "rnpv": float(rnpv),
        "confidence_score": confidence,
        "econ_share": float(econ_share),
        "royalty_rate": float(royalty_rate),
        "profit_share": float(profit_share),
        "territory_scope": territory_scope,
        "yrs_to_approval": float(years_to_approval),
        "conditions": conditions,
        "assumptions": {
            "tam_source": peak_source,
            "tam_confidence": peak_conf,
            "margin_source": margin_source,
            "timeline_source": f"phase_map:{phase}",
            "evidence": (
                f"pos={pos_base:.3f}*design({design_mult:.2f})*ta({ta_mult:.2f})*"
                f"exec({exec_mult:.2f})*reg({reg_mult:.2f}); cost_burden={cost_burden:.2f}"
            ),
        },
    }
