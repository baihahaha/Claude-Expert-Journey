from riskkit import compliance as cp


def test_eligibility_flags_non_zdr_features_and_covered_models():
    gaps = cp.eligibility(["Messages API", "Batch processing", "Structured outputs"], "zdr",
                          models=["claude-opus-5-6", "claude-sonnet-5-6"])
    items = {g["item"]: g for g in gaps}
    assert "Batch processing" in items and "Messages API" not in items
    assert items["Structured outputs"]["zdr"] == "qualified"
    assert "claude-opus-5-6" in items and "claude-sonnet-5-6" not in items


def test_pseudonymizer_roundtrip_and_luhn():
    p = cp.Pseudonymizer(names=["Dana Whitfield"])
    text = "Dana Whitfield (dana@harbortrust.example) card 4111 1111 1111 1111, ref 1234 5678 9012 3456."
    masked, counts = p.mask(text)
    assert "Dana" not in masked and "dana@" not in masked and "4111" not in masked
    assert "1234 5678 9012 3456" in masked          # fails Luhn: not a card number
    assert p.unmask(masked) == text and counts["PERSON"] == 1


def test_surface_choice_and_obligations():
    rows = {r["surface"]: r for r in cp.choose_surface(processor="Anthropic", need_managed_agents=True)}
    assert rows["Claude API (api.anthropic.com)"]["fits"] and not rows["Amazon Bedrock"]["fits"]
    assert any(o["status"].startswith("gap") for o in cp.obligation_map())
