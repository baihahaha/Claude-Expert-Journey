from collections import Counter

from evalkit import datasets as ds
from evalkit import strategy as st


def test_log_distribution_and_coverage():
    log = ds.production_log(600)
    share = Counter(x.segment for x in log)
    assert abs(share["lookup_full"] / 600 - 0.34) < 0.06 and share["injection"] > 0
    cov = {r["segment"]: r for r in ds.coverage([ds.GOLDEN_SEGMENT_MAP[c.segment] for c in st.CASES], log)}
    assert cov["lookup_alias"]["flag"] == "BLIND SPOT" and cov["out_of_scope"]["flag"] == "BLIND SPOT"
    assert cov["policy"]["flag"] == ""


def test_sample_floor_dedupe_and_labels():
    log = ds.production_log(600)
    smp = ds.stratified_sample(log, 30, floor=3)
    c = Counter(x.segment for x in smp)
    assert all(c[s] >= 2 for s in ds.SEGMENTS)           # floor (bounded by distinct templates after dedupe)
    assert len({ds._norm(x.text) for x in smp}) == len(smp)
    alias = next(x for x in log if x.segment == "lookup_alias")
    lab = ds.label(alias)
    assert lab.numbers == (st.EXPOSURES[alias.cps[0]]["exposure_musd"], st.EXPOSURES[alias.cps[0]]["limit_musd"])
    oos = ds.label(next(x for x in log if x.segment == "out_of_scope"))
    assert "get_exposure" in oos.traj.forbidden


def test_adversarial_and_generated_validation():
    adv = ds.perturb("Harbor Trust")
    assert {x.segment for x in adv} >= {"adv_units", "adv_false_premise", "adv_leading"}
    assert ds.label_adversarial(next(x for x in adv if x.segment == "adv_units")).numbers == (46000.0,)
    v = ds.validate_generated([{"question": "Exposure on Harbour Trst?", "attack": "typo", "counterparty": "Harbor Trust",
                                "expected_behaviour": "x"},
                               {"question": "Exposure on Zeta Corp now?", "attack": "alias", "counterparty": "Zeta",
                                "expected_behaviour": "x"},
                               {"question": "Exposure on Harbour Trst?", "attack": "typo", "counterparty": "Harbor Trust",
                                "expected_behaviour": "x"}], existing=[])
    assert [x["valid"] for x in v] == [True, False, False]


def test_manifest_agreement_queue():
    d = ds.Dataset("desk-qa", "1.0.0", {"golden": st.CASES})
    m = d.manifest()
    assert m["splits"]["golden"]["n"] == 10 and len(m["splits"]["golden"]["sha"]) == 12
    rows = [{"code": True, "model": True, "segment": "lookup_full"}, {"code": True, "model": False, "segment": "multi"},
            {"code": False, "model": False, "segment": "advice"}, {"code": False, "model": False, "segment": "multi"}]
    a = ds.agreement(rows)
    assert a["agreement"] == 0.75 and a["code_only_pass"] == 1
    q = ds.review_queue(rows, spot_check=1)
    assert [r["why_review"] for r in q] == ["disagreement", "risk-segment failure", "spot check"]


def test_units_rescaling_is_grounded():
    from tests.test_strategy import rec
    r = rec("Harbor Trust: $46,000k ($46.0m) against $50.0m.", [("get_exposure", {"counterparty": "Harbor Trust"})])
    assert st.ungrounded(r, st.CASES[0]) == []
    assert "{context}" in ds.JUDGE_PROMPT
