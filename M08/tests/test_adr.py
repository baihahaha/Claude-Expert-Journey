import json
from dataclasses import replace
from datetime import date

from archkit import adr


def test_bounds_and_claims():
    assert abs(adr.lower_bound(12, 12) - 0.05 ** (1 / 12)) < 1e-6
    assert abs(adr.upper_bound(0, 16) - (1 - 0.05 ** (1 / 16))) < 1e-6
    assert adr.sample_size(0.95) == 59 and adr.sample_size(0.95, 1) == 93
    assert [adr.claim("x", *a)["verdict"] for a in ((96, 96, .95), (12, 12, .95), (50, 100, .95))] == ["shown", "open", "missed"]


def test_lint_catches_words_not_reasoning():
    hits = set(adr.lint())
    assert hits <= set(adr.PLANTED) and {"S10", "S13"}.isdisjoint(hits)
    s = adr.score_review(["S6", "S2"], ["C4", "C2"])
    assert s["flaws found"] == 1 and s["flagged but fine"] == ["S2"] and s["found missing constraint"] and s["other constraints reported"] == ["C2"]


def test_adr_checks():
    ev = adr.evidence_summary(json.loads(adr.EVIDENCE.read_text()))
    a = adr.corrected_adr(ev)
    assert adr.check_adr(a) == [] and "ADR-003" in adr.render(a)
    bad = replace(a, constraints={k: v for k, v in a.constraints.items() if k != "C4"}, conditions=(), review=(),
                  risks=(replace(a.risks[0], owner="", risk="The system is always right."),))
    gaps = " | ".join(adr.check_adr(bad))
    for part in ("C4", "no owner", "no condition", "no review trigger", "claims too much"):
        assert part in gaps


def test_due():
    f = dict(today=date(2026, 12, 23), retires=date(2027, 10, 7), docs_drift=[], questions_per_day=4000, share_within_6s=1.0,
             wrong_numbers_week=0, review_by=date(2027, 6, 30))
    assert adr.due(f) == []
    assert len(adr.due({**f, "today": date(2027, 7, 1), "wrong_numbers_week": 2})) == 3
