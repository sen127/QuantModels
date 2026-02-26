"""Event classification rules.
- Secondary offerings
- ATM
- Registered Direct
- Private Placement
- Debt / Preferred detection
"""

from __future__ import annotations

import re

_PRICE_RE = re.compile(
    r"(?:price to public|offering price|priced at|at)\s*(?:of|is|a)?\s*\$\s*(\d{1,3}(?:,\d{3})*(?:\.\d+)?)(?:\s*per\s+share|\s*each)?",
    re.IGNORECASE,
)
_PAREN_PRICE_RE = re.compile(r"\(\s*\$\s*(\d[\d,]*(?:\.\d+)?)\s*,", re.IGNORECASE)

_SHARES_RE = re.compile(
    r"(\d{1,3}(?:,\d{3})*)\s+(?:shares|common shares|shares of common stock)",
    re.IGNORECASE,
)

_PROCEEDS_RES = [
    re.compile(
        r"(?:maximum\s+)?aggregate offering price\s*(?:of|is|are|approximately)?\s*(?:up to|approximately|up to approximately)?\s*\$\s*(\d{1,3}(?:,\d{3})*(?:\.\d+)?)(?:\s*(million|billion))?",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:gross proceeds|total proceeds|aggregate gross proceeds|aggregate net proceeds|estimated net proceeds|estimated gross proceeds)\s*(?:of|is|are|approximately)?\s*(?:up to|approximately|up to approximately)?\s*\$\s*(\d{1,3}(?:,\d{3})*(?:\.\d+)?)(?:\s*(million|billion))?",
        re.IGNORECASE,
    ),
    re.compile(r'(\d[\d,]*\.?\d*)\s*usd', re.IGNORECASE),
    re.compile(r"\$\s*(\d[\d,]*(?:\.\d+)?)\s*([mb])\b", re.IGNORECASE),
]

_ATM_RE = re.compile(r"\bat[-\s]?the[-\s]?market\b", re.IGNORECASE)
_PIPE_WORD_RE = re.compile(r"\bpipe\b", re.IGNORECASE)
_FORM_CODE_RE = re.compile(r"\b(?:424b\d*|s-1|s-3)\b", re.IGNORECASE)

_NON_OFFERING_PATTERNS = [
    # Analyst action language
    re.compile(r"\bupgraded\b", re.IGNORECASE),
    re.compile(r"\bdowngraded\b", re.IGNORECASE),
    re.compile(r"\binitiated\b", re.IGNORECASE),
    re.compile(r"\breiterated\b", re.IGNORECASE),
    re.compile(r"\bprice target\b", re.IGNORECASE),
    re.compile(r"\bpt to\b", re.IGNORECASE),
    re.compile(r"\boverweight\b", re.IGNORECASE),
    re.compile(r"\bunderweight\b", re.IGNORECASE),
    re.compile(r"\bsector perform\b", re.IGNORECASE),
    re.compile(r"\bmarket perform\b", re.IGNORECASE),
    re.compile(r"\boutperform\b", re.IGNORECASE),
    # Insider / ownership language
    re.compile(r"\bupdates ownership\b", re.IGNORECASE),
    re.compile(r"\bbeneficial ownership\b", re.IGNORECASE),
    re.compile(r"\bform 4\b", re.IGNORECASE),
    re.compile(r"\b13d(?:/a)?\b", re.IGNORECASE),
    re.compile(r"\b13g(?:/a)?\b", re.IGNORECASE),
    re.compile(r"\bacquires?\b", re.IGNORECASE),
    re.compile(r"\bpurchases?\b", re.IGNORECASE),
    re.compile(r"\bsells?\b", re.IGNORECASE),
    re.compile(r"\bdisposes?\b", re.IGNORECASE),
    re.compile(r"\bsurrenders?\b", re.IGNORECASE),
    re.compile(r"\btax-related\b", re.IGNORECASE),
]

_FINANCING_INTENT_PATTERNS = [
    re.compile(r"\bprivate placement\b", re.IGNORECASE),
    re.compile(r"\bregistered direct\b", re.IGNORECASE),
    re.compile(r"\bpublic offering\b", re.IGNORECASE),
    re.compile(r"\bbought deal\b", re.IGNORECASE),
    re.compile(r"\bunderwritten\b", re.IGNORECASE),
    re.compile(r"\bequity distribution agreement\b", re.IGNORECASE),
    re.compile(r"\batm\b", re.IGNORECASE),
    re.compile(r"\bprospectus\b", re.IGNORECASE),
    re.compile(r"\bsecurities purchase agreement\b", re.IGNORECASE),
    re.compile(r"\bsubscription agreement\b", re.IGNORECASE),
]

DEBT_HINTS = [
    "senior notes", "notes due", "medium term notes", "debentures",
    "interest rate", "principal amount", "indenture", "subordinated",
    "coupon", "maturity", "par value", "bond"
]
PREF_HINTS = [
    "depositary shares", "preferred stock", "series a", "series b", "series c"
]

def _to_float(num_str: str) -> float:
    if not num_str: return 0.0
    return float(num_str.replace(",", ""))

def parse_debt_or_pref(text: str) -> tuple[str, bool]:
    """Returns (family, is_debt_like)"""
    lower = text.lower()
    if any(k in lower for k in DEBT_HINTS):
        return "DEBT", True
    if any(k in lower for k in PREF_HINTS):
        return "PREFERRED", True
    return "EQUITY", False

def extract_terms(text: str) -> dict:
    txt = text or ""
    
    price_match = _PRICE_RE.search(txt)
    if not price_match:
        price_match = _PAREN_PRICE_RE.search(txt)
    shares_match = _SHARES_RE.search(txt)
    
    offering_price = _to_float(price_match.group(1)) if price_match else None
    offering_shares = _to_float(shares_match.group(1)) if shares_match else None
    
    gross_proceeds_usd = None
    for _re in _PROCEEDS_RES:
        m = _re.search(txt)
        if m:
            val = _to_float(m.group(1))
            if len(m.groups()) >= 2 and m.group(2):
                scale = m.group(2).lower()
                if scale == "million": val *= 1_000_000
                elif scale == "billion": val *= 1_000_000_000
                elif scale == "m": val *= 1_000_000
                elif scale == "b": val *= 1_000_000_000
            gross_proceeds_usd = val
            break
            
    return {
        "offering_price": offering_price,
        "shares_offered": offering_shares,
        "gross_proceeds_usd": gross_proceeds_usd
    }


def _contains_non_offering_news(text: str) -> bool:
    return any(p.search(text) for p in _NON_OFFERING_PATTERNS)


def _has_financing_intent(text: str) -> bool:
    if _FORM_CODE_RE.search(text):
        return True
    return any(p.search(text) for p in _FINANCING_INTENT_PATTERNS)

def classify_event(headline: str, body: str = "", filing_text: str = "") -> dict:
    combined = (headline + " " + body + " " + filing_text).lower()
    
    family, is_debt = parse_debt_or_pref(combined)
    terms = extract_terms(combined)
    offering_usd = terms["gross_proceeds_usd"]
    if not offering_usd and terms["offering_price"] and terms["shares_offered"]:
        offering_usd = terms["offering_price"] * terms["shares_offered"]
    
    event_type = "OTHER"
    structure = "COMMON_STOCK"
    reasons = []
    flags = {
        "is_primary": True,
        "is_secondary": "secondary" in combined and "primary" not in combined,
        "is_base_shelf": "base shelf" in combined or "shelf registration" in combined,
        "has_atm_language": bool(_ATM_RE.search(combined)) or "atm program" in combined,
        "has_pre_funded": "pre-funded" in combined or "prefunded" in combined,
        "has_warrants": "warrants" in combined,
        "is_debt_like": is_debt,
        "is_preferred_like": family == "PREFERRED"
    }

    if flags["is_secondary"]:
        reasons.append("secondary_only")

    if _contains_non_offering_news(combined):
        reasons.append("non_offering_news")
        if not offering_usd:
            reasons.append("terms_missing")
        return {
            "event_family": family,
            "event_type": "OTHER",
            "structure": structure,
            "confidence": "LOW",
            "reasons": reasons,
            "terms": terms,
            "offering_usd": offering_usd,
            "flags": flags,
        }

    # Deal Type Decision Tree
    has_financing_intent = _has_financing_intent(combined)
    has_pipe_word = bool(_PIPE_WORD_RE.search(combined))

    if (flags["has_atm_language"] or "equity distribution agreement" in combined) and has_financing_intent:
        event_type = "ATM_EQUITY_DISTRIBUTION"
    elif "registered direct" in combined and has_financing_intent:
        event_type = "REGISTERED_DIRECT"
    elif ("private placement" in combined or has_pipe_word) and has_financing_intent:
        event_type = "PIPE_PRIVATE_PLACEMENT"
    elif "bought deal" in combined and has_financing_intent:
        event_type = "FOLLOW_ON_BOUGHT_DEAL"
    elif any(k in combined for k in ["public offering", "underwritten"]) and has_financing_intent:
        event_type = "FOLLOW_ON_UNDERWRITTEN"
    elif any(k in combined for k in ["private placement", "registered direct", "public offering", "underwritten", "bought deal", "atm"]):
        reasons.append("financing_intent_missing")
        
    if flags["has_pre_funded"] or flags["has_warrants"]:
        structure = "MIXED"
    
    # Confidence
    confidence = "LOW"
        
    if event_type != "OTHER" and offering_usd:
        confidence = "HIGH" if terms["offering_price"] else "MED"
    
    if not offering_usd:
        reasons.append("terms_missing")

    return {
        "event_family": family,
        "event_type": event_type,
        "structure": structure,
        "confidence": confidence,
        "reasons": reasons,
        "terms": terms,
        "offering_usd": offering_usd,
        "flags": flags
    }
