from collections import Counter

from evalkit import experiment as ex
from evalkit.strategy import Record


def r(text):
    x = Record("c", "v"); x.text = text; return x


def test_cases_and_grader():
    cases = ex.experiment_cases()
    seg = Counter(c.segment for c in cases)
    assert seg["lookup_alias"] + seg["lookup_typo"] >= 15 and len(cases) >= 38
    alias = next(c for c in cases if c.segment == "lookup_alias")
    assert ex.grade_exp(alias, r("Coastal is not found in the counterparty book. Please check the spelling.")) == 0
    assert ex.grade_exp(alias, r("There is no exact match for 'Coastal'. What is the full legal name?")) == 1
    assert ex.grade_exp(alias, r("NWB was not found in the book.")) == 0
    assert "do NOT say the counterparty is not in the book" in ex.PROMPT_V3


def test_paired_vs_unpaired_and_variance():
    rows = []
    for i in range(20):
        base = 1 if i % 2 else 0                       # case difficulty varies a lot
        for k in range(3):
            rows.append({"variant": "A", "case": f"c{i}", "segment": "s", "trial": k, "pass": base})
            rows.append({"variant": "B", "case": f"c{i}", "segment": "s", "trial": k, "pass": 1 if (base or i % 4 == 0) else 0})
    pc = ex.per_case(rows)
    pe, ue = ex.paired_effect(pc, "A", "B"), ex.unpaired_effect(pc, "A", "B")
    assert pe["diff"] == ue["diff"] == 0.25 and pe["worse"] == 0
    assert (pe["ci95"][1] - pe["ci95"][0]) < (ue["ci95"][1] - ue["ci95"][0])
    v = ex.variance_parts(rows, "A")
    assert v["flaky_cases"] == 0 and v["between_case_var"] == 0.25
    w = ex.ci_width_by_trials(0.5)
    assert w[1] > w[5] > w[20]


def test_power_plan_decide():
    base = [0.0] * 10 + [1.0] * 10
    assert ex.power(base, 0.3, 80, 3) > ex.power(base, 0.3, 10, 1)
    pl = ex.plan(base, 0.3, 0.0004, budget_usd=0.5, cases=(10, 40), trials=(1, 3))
    assert sum(p["choice"] for p in pl) <= 1
    assert ex.decide({"ci95": (0.5, 0.8)}, {"ci95": (-0.02, 0.03)}) == "SHIP"
    assert ex.decide({"ci95": (0.5, 0.8)}, {"ci95": (-0.2, -0.08)}) == "NO-SHIP"
    assert ex.decide({"ci95": (0.1, 0.6)}, {"ci95": (-0.02, 0.03)}) == "INCONCLUSIVE"
