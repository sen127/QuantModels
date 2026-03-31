from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List


def _norm_text(v: Any) -> str:
    return str(v or "").strip()


def _company_aliases(company_name: str) -> list[str]:
    raw = _norm_text(company_name)
    aliases = {raw}
    stripped = re.sub(r"\b(inc|inc\.|corp|corporation|ltd|limited|plc|llc)\b", "", raw, flags=re.IGNORECASE)
    stripped = _norm_text(stripped)
    if stripped:
        aliases.add(stripped)
    return [a for a in aliases if a]


def _parse_drugsfda_record(rec: dict[str, Any], *, source_query: str) -> list[dict[str, Any]]:
    openfda = rec.get("openfda", {}) if isinstance(rec.get("openfda"), dict) else {}
    brand_names = openfda.get("brand_name", []) if isinstance(openfda.get("brand_name"), list) else []
    generic_names = openfda.get("generic_name", []) if isinstance(openfda.get("generic_name"), list) else []
    manufacturers = openfda.get("manufacturer_name", []) if isinstance(openfda.get("manufacturer_name"), list) else []

    app_no = _norm_text(rec.get("application_number"))
    submissions = rec.get("submissions", []) if isinstance(rec.get("submissions"), list) else []

    evidence: list[dict[str, Any]] = []
    for sub in submissions:
        if not isinstance(sub, dict):
            continue
        status = _norm_text(sub.get("submission_status")).upper()
        status_date = _norm_text(sub.get("submission_status_date"))
        sub_type = _norm_text(sub.get("submission_type")).upper()

        approval_type = "other"
        if status == "AP":
            approval_type = "approved"
        elif status == "TA":
            approval_type = "tentative"

        evidence.append(
            {
                "application_number": app_no,
                "brand_name": brand_names[0] if brand_names else "",
                "generic_name": generic_names[0] if generic_names else "",
                "sponsor": manufacturers[0] if manufacturers else "",
                "submission_status": status,
                "submission_type": sub_type,
                "approval_date": status_date,
                "approval_type": approval_type,
                "source_query": source_query,
            }
        )

    if not evidence:
        evidence.append(
            {
                "application_number": app_no,
                "brand_name": brand_names[0] if brand_names else "",
                "generic_name": generic_names[0] if generic_names else "",
                "sponsor": manufacturers[0] if manufacturers else "",
                "submission_status": "",
                "submission_type": "",
                "approval_date": "",
                "approval_type": "other",
                "source_query": source_query,
            }
        )

    return evidence


def collect_regulatory(
    fda_client: Any,
    company_name: str,
    asset_aliases: Iterable[str] | None = None,
    *,
    max_asset_alias_queries: int = 8,
) -> Dict[str, Any]:
    manufacturer_aliases = _company_aliases(company_name)
    aliases = [str(a).strip() for a in (asset_aliases or []) if str(a).strip()]

    all_results: list[dict[str, Any]] = []
    seen_result_fingerprints: set[str] = set()

    # 1) Manufacturer-centric search
    for alias in manufacturer_aliases:
        hits = fda_client.search_by_manufacturer(alias, limit=100)
        for rec in hits:
            fp = f"m|{alias}|{str(rec.get('application_number') or '')}|{str(rec.get('sponsor_name') or '')}"
            if fp in seen_result_fingerprints:
                continue
            seen_result_fingerprints.add(fp)
            all_results.append({"record": rec, "query": f"manufacturer:{alias}"})

    # 2) Asset alias product search (supporting evidence)
    for alias in aliases[: max(0, int(max_asset_alias_queries))]:
        if len(alias) < 3:
            continue
        hits = fda_client.search_by_product_name(alias, limit=100)
        for rec in hits:
            fp = f"p|{alias}|{str(rec.get('application_number') or '')}|{str(rec.get('sponsor_name') or '')}"
            if fp in seen_result_fingerprints:
                continue
            seen_result_fingerprints.add(fp)
            all_results.append({"record": rec, "query": f"product:{alias}"})

    approval_evidence: list[dict[str, Any]] = []
    for item in all_results:
        rec = item.get("record", {}) if isinstance(item, dict) else {}
        src = str(item.get("query") or "") if isinstance(item, dict) else ""
        if not isinstance(rec, dict):
            continue
        approval_evidence.extend(_parse_drugsfda_record(rec, source_query=src))

    dedup: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for ev in approval_evidence:
        key = (
            str(ev.get("application_number") or ""),
            str(ev.get("brand_name") or ""),
            str(ev.get("generic_name") or ""),
            str(ev.get("approval_date") or ""),
        )
        old = dedup.get(key)
        if old is None:
            dedup[key] = ev
            continue
        # keep stronger approval category where possible
        rank = {"approved": 3, "tentative": 2, "other": 1}
        if rank.get(str(ev.get("approval_type") or "other"), 1) > rank.get(str(old.get("approval_type") or "other"), 1):
            dedup[key] = ev

    evidence = list(dedup.values())
    approved_drugs = [
        {
            "brand_name": ev.get("brand_name", ""),
            "generic_name": ev.get("generic_name", ""),
            "application": ev.get("application_number", ""),
            "approval_date": ev.get("approval_date", ""),
            "source_query": ev.get("source_query", ""),
        }
        for ev in evidence
        if str(ev.get("approval_type") or "") == "approved"
    ]

    return {
        "approved_drugs": approved_drugs,
        "approval_evidence": evidence,
        "approved_drug_count": len(approved_drugs),
        "designations": [],
    }
