from dataclasses import replace

from archkit import delegation as dg

S = {s.id: s for s in dg.STEPS}


def test_accountability_beats_everything_else():
    easy = replace(S["T9"], reversibility="reversible", stakes="low", easy_check=True, fixed_rule=True)
    assert dg.assign(easy)[0] == "HUMAN"
    assert dg.assign(S["T2"])[0] == "CODE" and dg.assign(S["T5"])[0] == "CLAUDE"
    assert dg.assign(S["T11"])[0] == "TOGETHER"
    assert "stakes=high -> TOGETHER" in dg.flips(S["T5"])


def test_map_score_counts_over_delegation():
    run = {"model": "m", "prompt": "p", "cost": 0,
           "steps": [{"id": s.id, "who": "CLAUDE" if s.id == "T9" else dg.assign(s)[0]} for s in dg.STEPS]}
    r = dg.map_score(run)
    assert r["agree"] == "13/14" and r["over_delegated"] == ["T9"]


def test_check_draft():
    c = dg.DRAFT_CASES[0]
    good = {"note": "ok", "utilisation_pct": 70.0, "headroom_usd_m": 18.0, "breach": False, "missing_fields": []}
    assert dg.check_draft(c, good) == []
    assert dg.check_draft(c, good | {"breach": True}) == ["breach"]
    missing = {"note": "x", "utilisation_pct": None, "headroom_usd_m": None, "breach": None, "missing_fields": ["limit"]}
    assert dg.check_draft(dg.DRAFT_CASES[3], missing) == []


def test_value_and_break_even():
    v = dg.ValueInputs()
    r = dg.step_value(v)
    assert 0 < r["net"] < r["headline"]
    assert abs(dg.step_value(replace(v, review_min=dg.break_even_review(v)))["net"]) < 50
    lo, hi = dg.wilson(0, 12)
    assert lo == 0 and 0.2 < hi < 0.3


def test_portfolio_respects_limits():
    out = {r["id"] for r in dg.screen() if not r["eligible"]}
    assert out == {"F3", "F4", "F6", "F7"}
    for b in (100, 160, 190, 225):
        best, g = dg.choose_portfolio(b), dg.greedy(b)
        assert best["cost"] <= b and best["net"] >= g["net"]
        assert "F5" not in best["pick"] or "F8" in best["pick"]
