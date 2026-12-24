from collections import Counter

from certkit.audit_p import OBJECTIVES, WEIGHTS
from certkit.mock import SIZE, Mock, wilson
from certkit.mock_items import SETS


def test_blueprint():
    assert len(SETS) == SIZE == 70 and {s[0] for s in SETS} == set(OBJECTIVES)
    per = Counter(int(s[0][0]) for s in SETS)
    assert all(abs(per[d] - SIZE * w / 100) < 1 for d, w in WEIGHTS.items()), per


def test_each_option_list_has_two_different_answers():
    for obj, opts, a, b in SETS:
        assert len(set(opts)) == len(opts) in (4, 5), obj
        assert a[1] != b[1] and a[0] != b[0], (obj, opts[0])
        for text, right, why in (a, b):
            assert text.rstrip().endswith("?") and why and (("TWO" in text) == isinstance(right, tuple)), text


def test_numbers():
    assert 400 * 9 / 60 > 50 and 400 * 8000 < 4e6 and 400 * 2 / 60 < 40 and 120 * 24 / 60 > 40 and 120 * 30000 < 4e6 and 120 * 20 / 60 < 50
    assert 45 * 3000 == 135_000 and 3 * 2.5 + 1.5 == 9


def test_two_mocks(tmp_path):
    a, b = Mock(1, str(tmp_path)), Mock(2, str(tmp_path))
    for n in a.items:
        same = next(it for it in b.items.values() if it["set"] == a.items[n]["set"])
        assert same["question"] != a.items[n]["question"]
    good = "\n".join(f"{n}: {it['key'].lower()}{'?' if n == 3 else ''}" for n, it in a.items.items())
    assert "Already" not in a.start() and "Already" in a.start()
    r = a.finish(good)
    assert r["right"] == 70 and r["guessed and right"] == 1 and r["saved"] and not a.finish(good)["saved"]
    assert a.review(good).startswith("3. ") and "appear when" in a.review("1: A")
    assert Mock.parse(Mock.sheet()) == ({}, set()) and Mock.parse("1: a, d\n2: B?\n3:\n4: C") == ({1: "AD", 2: "B", 4: "C"}, {2})
    lo, hi = wilson(56, 70)
    assert 0.68 < lo < 0.70 and 0.87 < hi < 0.89
