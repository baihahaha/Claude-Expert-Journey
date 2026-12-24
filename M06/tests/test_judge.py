from collections import Counter

from evalkit import judge as jd


def test_specs_are_versioned():
    assert jd.JUDGE_V0.id != jd.JUDGE_V1.id != jd.JUDGE_V2.id
    assert jd.JUDGE_V2.id.split("@")[1] != jd.JUDGE_V2_SONNET.id.split("@")[1]      # model is part of the id
    assert jd.JUDGE_V2.id == jd.JudgeSpec("v2-rubric", jd.HAIKU, jd.RUBRIC_V2, jd.RUBRIC_V2_SCHEMA,
                                          context=jd.BOOK_AND_RULES, decomposed=True).id
    assert "80%" in jd.BOOK_AND_RULES and "Northwind Bank" in jd.BOOK_AND_RULES


def test_calibration_set_labels():
    items = jd.calibration_set()
    c = Counter(i["human"] for i in items)
    assert len(items) == 26 and c["fail"] == 13 and c["pass"] == 13
    assert len({i["id"] for i in items}) == len(items)


def test_metrics():
    items = jd.calibration_set()
    perfect = [{"judge": "j", "id": i["id"], "verdict": i["human"]} for i in items]
    m = jd.calibrate(items, perfect)
    assert m["kappa"] == 1.0 and m["catch_rate_TPR"] == 1.0
    lenient = [{"judge": "j", "id": i["id"], "verdict": "pass"} for i in items]
    assert jd.calibrate(items, lenient)["catch_rate_TPR"] == 0.0
    assert jd.per_category(items, perfect)["false_not_found"] == "4/4"
    flip = [dict(r, verdict="fail") if r["id"] == "correct-0" else r for r in perfect]
    assert jd.drift(perfect, flip)["flipped_ids"] == ["correct-0"]


def test_pair_metrics():
    rows = [{"x_first": "x", "y_first": "x", "consistent": True, "first_slot_won": 1},
            {"x_first": "x", "y_first": "y", "consistent": False, "first_slot_won": 2}]
    assert jd.position_consistency(rows) == {"pairs": 2, "consistent": 1, "first_slot_win_rate": 0.75}
    assert jd.self_preference(rows, "haiku")["own_share"] == 0.75
    assert len(jd.verbosity_pairs(jd.calibration_set())) == 4
