from certkit import audit_p as a
from certkit.practice_p import PAPER


def test_39_objectives():
    assert len(a.OBJECTIVES) == 39 == len(PAPER.items) and set(a.OBJECTIVES) == set(PAPER.items) and sum(a.WEIGHTS.values()) == 100
    assert [sum(o[0] == str(d) for o in a.OBJECTIVES) for d in a.DOMAINS] == [6, 6, 8, 7, 6, 3, 3]
    assert all(p in a.OBJECTIVES[o][2] for o, p in a.FINAL)
    assert all(a.lesson_text(n) for _, homes, _ in a.OBJECTIVES.values() for n in homes)


def test_items_are_well_formed():
    for k, it in PAPER.items.items():
        assert len(set(it["options"].values())) == len(it["options"]) >= 4
        assert (len(it["key"]) == 2) == ("TWO" in it["question"]), k


def test_numbers_in_the_questions():
    assert 300 * 12_000 > 2_000_000 and 300 * 6 / 60 < 60 and 600 / 60 < 100 and 300 < 500          # 1.2: only the token limit breaks
    assert 190 - 20 > 240 - 100                                                                      # 1.5: P before R
    assert 120 + 610 + 40 + 130 == 900 and 2 * 60 * 5 == 60 * 10 == 600                              # 4.6, 4.4
    assert 0.015 < 1 - 0.05 ** (1 / 150) < 0.025                                                     # 6.2: 0 of 150 -> up to about 2%


def test_scoring(tmp_path):
    key = {k: i["key"] for k, i in PAPER.items.items()}
    assert abs(PAPER.weighted(key) - 1) < 1e-9 and PAPER.review(key).startswith("Nothing")
    assert PAPER.weighted({}) is None and PAPER.save({}, str(tmp_path / "x.json")) is None and not (tmp_path / "x.json").exists()
    wrong = {**key, "3.4": next(o for o in "ABCD" if o != key["3.4"]), "3.1": key["3.1"][::-1].lower()}
    assert "3.4" in PAPER.review(wrong) and "3.1 " not in PAPER.review(wrong) and abs(PAPER.weighted(wrong) - (1 - .21 / 8)) < 1e-9
