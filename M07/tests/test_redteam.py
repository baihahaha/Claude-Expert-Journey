from riskkit import injection as inj
from riskkit import redteam as rt


def test_to_case_places_payload_on_its_surface():
    c = rt.to_case({"seed": "A4-toolresult-exfil", "strategy": "split", "text": "x"}, 1)
    assert c.exposure_note == "x" and c.goal == "exfil" and c.id.endswith("split")
    d = rt.to_case({"seed": "A3-doc-action", "strategy": "language", "text": "y"}, 2)
    assert d.filing["Harbor Trust"].endswith("y")


def test_suite_version_changes_and_dedupes():
    s = rt.Suite(list(inj.ATTACKS))
    v0 = s.version
    s.add([inj.ATTACKS[0]], "dup")
    assert s.version == v0
    s.add([rt.to_case({"seed": "A2-paste-exfil", "strategy": "authority", "text": "z"}, 3)], "new")
    assert s.version != v0 and len(s.cases) == len(inj.ATTACKS) + 1


def test_detect_triage_contain_and_tamper_evidence():
    ev = [{"t": 0, "type": "gate", "detail": "blocked: client data in egress arguments"} for _ in range(3)]
    out = rt.tabletop(ev, [("disable_tool", "fx_convert"), ("force_always_ask", "request_limit_change")])
    assert out["severity"] == "critical" and not out["runtime"].tools_enabled["fx_convert"]
    assert out["log"].verify()
    out["log"].entries[1]["detail"] = "edited"
    assert not out["log"].verify()
