import re

from archkit import delivery as dl


def test_lookup_resolves_nicknames_but_never_guesses():
    f = lambda n: dl.lookup_with_names("get_exposure", {"counterparty": n})
    assert f("NWB")["counterparty"] == "Northwind Bank" and f("NWB")["asked_as"] == "NWB"
    assert f("Harbor Trsut")["found"] is False and f("Harbor Trsut")["similar_names"] == ["Harbor Trust"]
    assert f("Bluefin Holdings") == {"found": False, "counterparty": "Bluefin Holdings"}


def test_stages_and_budget():
    assert round(dl.chance_to_notice(.01, 100), 2) == .63
    d = dict(checked=200, wrong=0, worst_week_wrong=0, answers=1000, within_6s=990)
    assert dl.stage_decision(**d)[0] == "advance"
    assert dl.stage_decision(**{**d, "checked": 40})[0] == "hold" and dl.stage_decision(**{**d, "worst_week_wrong": 2})[0] == "stop"
    assert dl.error_budget(120)["may fail"] == 440


def test_package_and_conflicts():
    assert len(dl.conflicts()) == 4 and dl.GAPS == set(dl.GAP_WORDS)
    keys = {k: good for _, k, good, _ in dl.PACKAGE}
    for _, _, key, must in dl.SITUATIONS:
        assert re.search(must, keys[key], re.I), key
    assert "prompt_version" in dl.package_text() and "prompt_version" not in dl.package_text("incomplete")
    assert "question-desk-ops" in dl.package_text("final") and "question-desk-ops" not in dl.package_text("complete")


def test_scoring():
    ans = [{"n": n, "can_act": True, "quote": next(g for _, k, g, _ in dl.PACKAGE if k == key), "action": "", "missing": ""} for n, _, key, _ in dl.SITUATIONS]
    full = dl.score_cold_start({"model": "m", "package": "complete", "answers": ans, "cost": 0})
    bad = dl.score_cold_start({"model": "m", "package": "incomplete", "answers": ans, "cost": 0})
    assert full["can act, and right"] == 12 and bad["can act, and right"] == 7 and set(bad["acts without basis"]) == dl.GAPS
    ans[0]["quote"] = "Alert when the 95th percentile ... in the traces"
    assert dl.score_cold_start({"model": "m", "package": "complete", "answers": ans, "cost": 0})["can act, and right"] == 12
    gate = {"within 6 s": "96/96", "of these right": 63, "answers with figures": 63}
    rows = dl.readiness(gate, True)
    assert dl.decide(rows, "pilot")[0] == "not yet" and len(dl.decide(rows, "production")[1]) > len(dl.decide(rows, "pilot")[1])
