from archkit import deployment as dp

PAGE = """---
title: X
featureMetadata:
  status: stable
  supportedPlatforms:
    Claude API: stable
    Microsoft Foundry (hosted on Anthropic):
      availability: beta
      note: only there
---
body
"""
SNAP = dp.load_snapshot()


def fits(need):
    return [r["surface"] for r in dp.choose_surface(need, SNAP) if r["fits"]]


def test_parse_and_hosting_split():
    snap = {"features": {"X": dp.parse_supported(PAGE)}}
    assert dp.status(snap, "X", "Foundry (hosted on Anthropic)") == "beta"
    assert dp.status(snap, "X", "Foundry (hosted on Azure)") == "-"
    assert dp.parse_supported("no header") == {}


def test_drift():
    new = {"features": {"X": dp.parse_supported(PAGE)}}
    old = {"features": {"X": {"Claude API": {"status": "beta", "note": ""}}}}
    assert "X on Claude API: beta -> stable" in dp.drift(old, new) and dp.drift(new, new) == []


def test_surface_choice():
    n = {x.name[0]: x for x in dp.NEEDS}
    assert fits(n["B"]) == ["Amazon Bedrock"]
    assert fits(n["C"]) == ["Amazon Bedrock", "Google Cloud (Google managed)"]
    assert "Amazon Bedrock" in fits(n["E"]) and fits(n["F"]) == []


def test_runtime_and_tco():
    assert dp.choose_runtime(open_ended=False)[0].startswith("Own loop")
    assert dp.choose_runtime(open_ended=True, zero_retention=True)[0] == "Self-hosted Managed Agents"
    q = dp.break_even_questions()
    assert abs(dp.tco(dp.OWN, q)["total per month"] - dp.tco(dp.MANAGED, q)["total per month"]) <= 2
    assert [r["tier"] for r in dp.capacity_plan((1, 40))][0] == "Start"
