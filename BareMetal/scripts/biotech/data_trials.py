from __future__ import annotations

import datetime as dt
import re
from collections import Counter
from typing import Any, Dict, Iterable, List

import pandas as pd


_PHASE_ORDER = {
    "PHASE4": 0,
    "PHASE3": 1,
    "PHASE2": 2,
    "PHASE1": 3,
    "EARLY_PHASE1": 4,
    "NA": 5,
}

_INACTIVE_STATUSES = {"TERMINATED", "WITHDRAWN", "COMPLETED", "SUSPENDED"}
_PLACEBO_TOKENS = {
    "placebo",
    "vehicle",
    "normal saline",
    "saline",
    "control",
}


def _safe_int(v: Any) -> int:
    try:
        if v is None:
            return 0
        return int(float(str(v).strip()))
    except Exception:
        return 0


def _norm_text(s: Any) -> str:
    txt = str(s or "").strip()
    txt = re.sub(r"\s+", " ", txt)
    return txt


def _canonical_asset_name(name: str) -> str:
    t = _norm_text(name).lower()
    t = re.sub(r"\b\d+(\.\d+)?\s*(mg|g|mcg|ml)\b", "", t)
    t = re.sub(r"[^a-z0-9\-\s]", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"\b(injection|tablet|capsule|oral|iv|sc|subcutaneous|intravenous)\b", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def _slug_asset(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", _canonical_asset_name(name)).strip("_")
    return slug or "unknown_asset"


def _normalize_phase_list(phases: Any) -> List[str]:
    if phases is None:
        return ["NA"]
    if isinstance(phases, str):
        phases = [phases]
    out: List[str] = []
    for p in phases:
        s = _norm_text(p).upper().replace(" ", "_")
        if not s:
            continue
        s = s.replace("PHASE_", "PHASE")
        if s == "EARLY_PHASE_1":
            s = "EARLY_PHASE1"
        if s == "N_A":
            s = "NA"
        out.append(s)
    return out or ["NA"]


def _extract_design_fields(design_module: Dict[str, Any]) -> Dict[str, Any]:
    di = design_module.get("designInfo", {}) if isinstance(design_module, dict) else {}
    masking_info = di.get("maskingInfo", {}) if isinstance(di, dict) else {}
    enrollment_info = design_module.get("enrollmentInfo", {}) if isinstance(design_module, dict) else {}

    allocation = _norm_text(di.get("allocation") or design_module.get("DesignAllocation"))
    intervention_model = _norm_text(di.get("interventionModel") or design_module.get("InterventionModel"))
    masking = _norm_text(masking_info.get("masking") or design_module.get("DesignMasking"))
    enrollment = _safe_int(enrollment_info.get("count") if isinstance(enrollment_info, dict) else design_module.get("enrollment"))

    return {
        "allocation": allocation.upper(),
        "intervention_model": intervention_model.upper(),
        "masking": masking.upper(),
        "enrollment": enrollment,
    }


def _trial_design_score(trial: Dict[str, Any]) -> tuple[int, List[str]]:
    score = 50
    factors: List[str] = []

    design = trial.get("design_fields", {})
    allocation = str(design.get("allocation") or "")
    masking = str(design.get("masking") or "")
    enrollment = _safe_int(design.get("enrollment"))
    status = str(trial.get("status") or "").upper()

    title = str(trial.get("title") or "").lower()
    outcomes_txt = " ".join(trial.get("primary_outcomes", [])).lower()
    interventions = [str(x).lower() for x in trial.get("interventions", [])]

    if "RANDOM" in allocation:
        score += 15
        factors.append("randomized:+15")

    if "DOUBLE" in masking or "TRIPLE" in masking or "QUADRUPLE" in masking:
        score += 10
        factors.append("blinded:+10")

    if enrollment > 500:
        score += 15
        factors.append("enrollment>500:+15")
    elif enrollment > 200:
        score += 10
        factors.append("enrollment>200:+10")

    if any(tok in outcomes_txt for tok in ["overall survival", "progression free survival", "mortality", "hospitalization"]):
        score += 15
        factors.append("hard_endpoint:+15")
    elif any(tok in outcomes_txt for tok in ["biomarker", "surrogate", "response rate", "orr"]):
        score -= 10
        factors.append("surrogate_endpoint:-10")

    has_placebo = any(tok in " ".join(interventions) for tok in _PLACEBO_TOKENS)
    has_active_control = any(tok in title for tok in ["active comparator", "standard of care", "soc"])
    if has_active_control:
        score += 15
        factors.append("active_control:+15")
    elif has_placebo and ("oncology" in title or "cancer" in title):
        score -= 10
        factors.append("placebo_oncology:-10")

    if "single" in str(design.get("intervention_model") or "").lower() and ("oncology" in title or "cancer" in title):
        score += 5
        factors.append("single_arm_oncology:+5")

    if status in {"TERMINATED", "SUSPENDED"}:
        score -= 10
        factors.append("terminated_or_suspended:-10")

    if any(tok in title for tok in ["mutation", "biomarker", "positive", "expressing"]):
        score += 5
        factors.append("biomarker_selected:+5")

    score = max(0, min(100, score))
    return score, factors


def _infer_modality(asset_aliases: Iterable[str]) -> str:
    text = " ".join(str(x).lower() for x in asset_aliases)
    if any(k in text for k in ["car-t", "cell", "t cell"]):
        return "cell therapy"
    if any(k in text for k in ["gene", "aav", "crispr"]):
        return "gene therapy"
    if any(k in text for k in ["mrna"]):
        return "mrna"
    if any(k in text for k in ["antibody", "mab", "adc"]):
        return "monoclonal antibody"
    if any(k in text for k in ["small molecule", "inhibitor"]):
        return "small molecule"
    return "unknown"


def _company_aliases(company_name: str, ticker: str = "") -> List[str]:
    raw = _norm_text(company_name)
    aliases = {raw}
    stripped = re.sub(r"\b(inc|inc\.|corp|corporation|ltd|limited|plc|llc|holdings?)\b", "", raw, flags=re.IGNORECASE)
    stripped = _norm_text(stripped)
    if stripped:
        aliases.add(stripped)
    if ticker:
        aliases.add(str(ticker).strip().upper())
    return [a for a in aliases if a]


def _parse_trial(study: Dict[str, Any]) -> Dict[str, Any]:
    ps = study.get("protocolSection", {}) if isinstance(study, dict) else {}
    id_m = ps.get("identificationModule", {})
    status_m = ps.get("statusModule", {})
    design_m = ps.get("designModule", {})
    cond_m = ps.get("conditionsModule", {})
    arms_m = ps.get("armsInterventionsModule", {})
    outcomes_m = ps.get("outcomesModule", {})
    sponsor_m = ps.get("sponsorCollaboratorsModule", {})

    interventions = []
    for iv in arms_m.get("interventions", []) if isinstance(arms_m, dict) else []:
        nm = _norm_text(iv.get("name") if isinstance(iv, dict) else "")
        if not nm:
            continue
        low = nm.lower()
        if low in _PLACEBO_TOKENS:
            continue
        interventions.append(nm)

    phases = _normalize_phase_list(design_m.get("phases", []))
    conds = [_norm_text(c) for c in (cond_m.get("conditions", []) if isinstance(cond_m, dict) else []) if _norm_text(c)]

    primary_outcomes = []
    for po in outcomes_m.get("primaryOutcomes", []) if isinstance(outcomes_m, dict) else []:
        if not isinstance(po, dict):
            continue
        m = _norm_text(po.get("measure"))
        if m:
            primary_outcomes.append(m)

    primary_completion = ""
    pcs = status_m.get("primaryCompletionDateStruct", {}) if isinstance(status_m, dict) else {}
    if isinstance(pcs, dict):
        primary_completion = _norm_text(pcs.get("date"))

    enrollment = _safe_int((design_m.get("enrollmentInfo") or {}).get("count") if isinstance(design_m, dict) else None)

    design_fields = _extract_design_fields(design_m if isinstance(design_m, dict) else {})

    lead_sponsor = ""
    if isinstance(sponsor_m, dict):
        lead_sponsor = _norm_text((sponsor_m.get("leadSponsor") or {}).get("name"))

    return {
        "nct_id": _norm_text(id_m.get("nctId")),
        "title": _norm_text(id_m.get("briefTitle") or id_m.get("officialTitle")),
        "status": _norm_text(status_m.get("overallStatus")).upper() or "UNKNOWN",
        "phases": phases,
        "conditions": conds,
        "interventions": list(dict.fromkeys(interventions)),
        "lead_sponsor": lead_sponsor,
        "primary_completion_date": primary_completion,
        "primary_outcomes": primary_outcomes,
        "enrollment": enrollment,
        "design_fields": design_fields,
    }


def _gather_studies(
    ct_client: Any,
    aliases: List[str],
    max_pages: int,
) -> Dict[str, Dict[str, Any]]:
    parsed_by_nct: Dict[str, Dict[str, Any]] = {}

    # Pass 1: sponsor-based collection.
    for alias in aliases:
        for study in ct_client.search(sponsor=alias, page_size=100, max_pages=max_pages):
            parsed = _parse_trial(study)
            nct = parsed.get("nct_id") or ""
            if nct:
                parsed_by_nct.setdefault(nct, parsed)

    # Pass 2: asset-centric expansion from observed intervention aliases.
    intervention_candidates: List[str] = []
    seen_intervention: set[str] = set()
    for trial in parsed_by_nct.values():
        for iv in trial.get("interventions", []):
            canonical = _canonical_asset_name(iv)
            if not canonical or len(canonical) < 3:
                continue
            if canonical in seen_intervention:
                continue
            seen_intervention.add(canonical)
            intervention_candidates.append(iv)

    for iv in intervention_candidates[:12]:
        for study in ct_client.search(intervention=iv, page_size=100, max_pages=max(1, max_pages // 2)):
            parsed = _parse_trial(study)
            nct = parsed.get("nct_id") or ""
            if not nct:
                continue
            if nct in parsed_by_nct:
                continue
            sponsor_txt = str(parsed.get("lead_sponsor") or "").lower()
            if any(alias.lower() in sponsor_txt for alias in aliases):
                parsed_by_nct[nct] = parsed

    return parsed_by_nct


def _pipeline_summary(trials: List[Dict[str, Any]], assets: List[Dict[str, Any]]) -> Dict[str, Any]:
    active = [t for t in trials if str(t.get("status") or "") not in _INACTIVE_STATUSES]
    completed = [t for t in trials if str(t.get("status") or "") == "COMPLETED"]
    terminated = [t for t in trials if str(t.get("status") or "") in {"TERMINATED", "WITHDRAWN", "SUSPENDED"}]

    phase_counts: Dict[str, int] = {}
    for t in active:
        for ph in t.get("phases", []) or ["NA"]:
            phase_counts[ph] = int(phase_counts.get(ph, 0)) + 1

    drugs = []
    for a in assets:
        drugs.append(
            {
                "name": a.get("asset_name"),
                "highest_phase": a.get("highest_phase", "NA"),
                "conditions": list(a.get("conditions") or []),
                "active_trial_count": int(a.get("active_trial_count") or 0),
                "terminated_count": int((a.get("status_counts") or {}).get("TERMINATED", 0)),
            }
        )

    return {
        "active_trials": active,
        "completed_trials": completed,
        "terminated_trials": terminated,
        "drugs": drugs,
        "phase_counts": phase_counts,
    }


def collect_trials(
    ct_client: Any,
    company_name: str,
    ticker: str = "",
    *,
    max_pages: int = 4,
) -> Dict[str, Any]:
    aliases = _company_aliases(company_name, ticker=ticker)
    parsed_by_nct = _gather_studies(ct_client, aliases, max_pages=max_pages)

    studies = list(parsed_by_nct.values())

    assets: Dict[str, Dict[str, Any]] = {}
    for tr in studies:
        interventions = tr.get("interventions", [])
        if not interventions:
            continue
        for iv in interventions:
            canonical = _canonical_asset_name(iv)
            if not canonical:
                continue
            aid = _slug_asset(iv)
            rec = assets.setdefault(
                aid,
                {
                    "asset_id": aid,
                    "asset_name": iv,
                    "asset_aliases": set(),
                    "phases": set(),
                    "conditions": set(),
                    "trials": [],
                    "status_counter": Counter(),
                },
            )
            rec["asset_aliases"].add(iv)
            rec["trials"].append(tr)
            rec["status_counter"][tr.get("status", "UNKNOWN")] += 1
            for p in tr.get("phases", []) or ["NA"]:
                rec["phases"].add(str(p).upper())
            for c in tr.get("conditions", []):
                if c:
                    rec["conditions"].add(c)

    today = dt.date.today()
    out_assets: List[Dict[str, Any]] = []

    for rec in assets.values():
        phases = sorted(rec["phases"], key=lambda x: _PHASE_ORDER.get(x, 9)) or ["NA"]
        highest_phase = phases[0]

        best_trial = None
        best_rank = (-1, -1)
        best_factors: List[str] = []

        next_catalyst_date = ""
        next_catalyst_importance = "LOW"
        nearest_future = None

        active_count = 0
        for tr in rec["trials"]:
            score, factors = _trial_design_score(tr)
            phase_rank = 100 - _PHASE_ORDER.get((tr.get("phases") or ["NA"])[0], 9)
            rank = (phase_rank, score)
            if best_trial is None or rank > best_rank:
                best_trial = tr
                best_rank = rank
                best_factors = factors

            if tr.get("status") not in _INACTIVE_STATUSES:
                active_count += 1

            d = pd.to_datetime(tr.get("primary_completion_date"), errors="coerce")
            if pd.isna(d):
                continue
            dd = d.date()
            if dd >= today and (nearest_future is None or dd < nearest_future):
                nearest_future = dd

        if nearest_future is not None:
            next_catalyst_date = nearest_future.isoformat()
            if highest_phase in {"PHASE3", "PHASE4"}:
                next_catalyst_importance = "HIGH"
            elif highest_phase == "PHASE2":
                next_catalyst_importance = "MED"
            else:
                next_catalyst_importance = "LOW"

        aliases_sorted = sorted(rec["asset_aliases"], key=lambda x: (len(str(x)), str(x)))
        display_name = aliases_sorted[0] if aliases_sorted else rec.get("asset_name", rec["asset_id"])

        out_assets.append(
            {
                "asset_id": rec["asset_id"],
                "asset_name": display_name,
                "asset_aliases": aliases_sorted,
                "modality": _infer_modality(aliases_sorted),
                "highest_phase": highest_phase,
                "phase": highest_phase,
                "conditions": sorted(rec["conditions"]),
                "lead_trial_nct": (best_trial or {}).get("nct_id"),
                "trial_design_score": int(best_rank[1]) if best_trial is not None else 0,
                "trial_design_factors": best_factors,
                "active_trial_count": int(active_count),
                "status_counts": dict(rec["status_counter"]),
                "next_catalyst_date": next_catalyst_date,
                "next_catalyst_importance": next_catalyst_importance,
                "geography": "Global",
                "commercial_rights": "Unknown",
                "regulatory_designations": [],
            }
        )

    out_assets.sort(
        key=lambda x: (
            _PHASE_ORDER.get(x.get("highest_phase", "NA"), 9),
            -int(x.get("trial_design_score") or 0),
            x.get("asset_name", ""),
        )
    )

    pipeline = _pipeline_summary(studies, out_assets)

    return {
        "assets": out_assets,
        "pipeline": pipeline,
        "raw_study_count": len(studies),
        "query_aliases": aliases,
    }
