"""
Rational Institutional Signal Rules.
Locked Logic for LeapFrog Strategy.
"""

import pandas as pd

def score_event(event_dict: dict, market_data: dict) -> tuple[float, str | None]:
    """
    Rational Institutional Model.
    Status: 60+ = ACTIVE, 40-60 = WATCHLIST.
    """
    score = 0
    
    # 1. Event Type Validation (STRICT WHITELIST)
    etype = event_dict.get("event_type")
    allowed_types = {
        "REGISTERED_DIRECT": 35,
        "FOLLOW_ON_BOUGHT_DEAL": 30,
        "PIPE_PRIVATE_PLACEMENT": 25,
        "FOLLOW_ON_UNDERWRITTEN": 15,
    }
    if etype not in allowed_types:
        return 0, "disallowed_event_type"
    score += allowed_types[etype]
    
    # 2. Structural Factor: Dilution (Rational floor 10%)
    mcap = market_data.get("market_cap", 0) or 0
    offering_usd = event_dict.get("offering_usd")
    
    # Derived Offering Calculation
    if not offering_usd:
        op = event_dict.get("offering_price")
        sh = event_dict.get("shares_offered")
        if op and sh:
            offering_usd = float(op) * float(sh)

    if not offering_usd or not mcap or mcap == 0:
        return 0, "missing_terms"
    
    dilution = float(offering_usd) / float(mcap)
    if dilution < 0.10: 
        return 0, "low_dilution_reject" 
    
    if dilution < 0.15: score += 10
    elif dilution < 0.20: score += 20
    else: score += 30
    
    # 3. Market Cap Gate: Exclude extreme microcaps
    if mcap < 50_000_000:
        return 0, "microcap_reject"
    
    # 4. Liquidity Gate
    adv = market_data.get("adv_usd_20d", 0)
    if adv < 2_000_000: return 0, "illiquid_reject"
    if 10_000_000 <= adv <= 20_000_000:
        score -= 10 # Penalty for dead zone
    
    if adv < 10_000_000: score += 15
    else: score += 10
    
    return score, None

def calculate_structural_target(event_dict: dict, market_data: dict) -> float:
    """
    Target is strictly based on the dilution factor or offering price.
    Formula: Fair Value = Price / (1 + Dilution)
    """
    price = market_data.get("price", 0)
    mcap = market_data.get("market_cap", 0) or 1
    offering_usd = event_dict.get("offering_usd")
    offering_price = event_dict.get("offering_price")
    
    target = None
    
    # Logic 1: Dilution Fair Value
    if offering_usd and mcap:
        dilution = float(offering_usd) / float(mcap)
        target = price / (1 + dilution)
    
    # Logic 2: Offering Price Anchor
    if offering_price and float(offering_price) > 0:
        op = float(offering_price)
        if target:
            target = min(target, op)
        else:
            target = op
            
    return target

def calculate_size_mult(adv: float) -> float:
    if adv < 10_000_000: return 0.5
    if adv > 50_000_000: return 1.5
    return 1.0

def is_squeeze_risk(day0: pd.Series, day1: pd.Series) -> bool:
    price = float(day0["close"])
    d1_close = float(day1["close"])
    if d1_close > (price * 1.05):
        return True
    atr = float(day0.get("atr_20", day0.get("atr_14", 0)))
    if price > 0 and abs(float(day0["close"]) - float(day0["open"])) > 1.5 * atr:
        return True
    return False
