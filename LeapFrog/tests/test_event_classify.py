from LeapFrog.lib.event_classify import classify_event


def test_piper_analyst_headline_is_other():
    out = classify_event("Piper Sandler upgraded XYZ to Overweight, raises price target")
    assert out["event_type"] == "OTHER"
    assert "non_offering_news" in out["reasons"]


def test_piper_name_does_not_trigger_pipe():
    out = classify_event("CFO PIPER updates ownership filing")
    assert out["event_type"] == "OTHER"
    assert "non_offering_news" in out["reasons"]


def test_private_placement_classifies_pipe():
    out = classify_event("Company announces private placement of common stock")
    assert out["event_type"] == "PIPE_PRIVATE_PLACEMENT"


def test_registered_direct_classifies_registered_direct():
    out = classify_event("Company announces pricing of registered direct offering")
    assert out["event_type"] == "REGISTERED_DIRECT"


def test_public_offering_classifies_follow_on():
    out = classify_event("Company announces pricing of $50M public offering")
    assert out["event_type"] == "FOLLOW_ON_UNDERWRITTEN"
    assert out["offering_usd"] == 50_000_000.0


def test_headline_parenthetical_price_and_amount_parse():
    out = classify_event("Candel Therapeutics announces proposed $100M Public offering ($5.95, 0.00)")
    assert out["event_type"] == "FOLLOW_ON_UNDERWRITTEN"
    assert out["offering_usd"] == 100_000_000.0
    assert out["terms"]["offering_price"] == 5.95
    assert "terms_missing" not in out["reasons"]


def test_beneficial_ownership_is_other():
    out = classify_event("Schedule 13D/A filed reporting beneficial ownership")
    assert out["event_type"] == "OTHER"
    assert "non_offering_news" in out["reasons"]
