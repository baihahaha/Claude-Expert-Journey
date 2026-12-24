import json

from certkit import defense as d, readiness as r
from certkit.audit_p import OBJECTIVES
from certkit.mock import Mock


def test_board():
    assert list(d.BOARD) == list(range(1, 9))
    for n, b in d.BOARD.items():
        assert len(b["points"]) == 3 and b["question"].endswith("?") and 25 <= len(b["good"].split()) <= 130, n
        assert b["good"] not in d.show(n) and not any(v in d.show(n) for v in b["points"].values())
    assert round(.05 ** (1 / 62), 3) == .953 and 6495 - 2732 == 3763 and round(6667 * .01) == 67


def test_quotes_and_votes(monkeypatch):
    from archkit import adr
    text = d.BOARD[1]["good"]
    crit = [{"name": k, "met": True, "quote": q, "hint": ""} for k, q in zip(d.BOARD[1]["points"], ["Yes, today that is possible", "invented words", "The pilot doesn't start ... Security signs it off"])]
    monkeypatch.setattr(adr, "_json_call", lambda *a, **k: ({"criteria": crit, "false_claims": [{"quote": "not in the text", "reason": "x", "really_false": True}, {"quote": "The fix is known", "reason": "fits the facts", "really_false": False}]}, 0.0, "end_turn"))
    res = d.check(None, 1, text)
    assert [q["met"] for q in res["rows"]] == [True, False, True, True] and res["met"] == 3
    assert d.check(None, 1, "Too short.")["met"] == 0


def _mock(folder, no, wrong=(), guess=""):
    m = Mock(no, str(folder))
    m._clock().write_text(str(__import__("time").time() - 70 * 60))
    m.finish("\n".join(f"{n}: {('B' if it['key'] == 'A' else 'A') if it['objective'] in wrong else it['key'] + guess}" for n, it in m.items.items()))


def _defence(folder, met=4):
    (folder / "m0905_my_defence.json").write_text(json.dumps({str(n): {"met": met} for n in range(1, 9)}))


def _rate(v=3, **other):
    import re
    text = re.sub(r":\s+#", f": {v}  #", r.ratings_sheet())
    return {**r.parse_ratings(text), **other}


def test_open_until_everything_is_there(tmp_path):
    assert r.parse_ratings(r.ratings_sheet()) == {} and len(_rate()) == 69
    s = r.scorecard({}, str(tmp_path))
    assert s["decision"].startswith("OPEN: 9 of 9") and not s["reread"]
    _mock(tmp_path, 1)
    _mock(tmp_path, 2)
    assert r.scorecard(_rate(), str(tmp_path))["missing"] == ["Capstone defence"]
    _defence(tmp_path)
    assert r.scorecard(_rate(), str(tmp_path))["decision"].startswith("READY")
    ratings = _rate()
    del ratings["F3.2"]
    assert r.scorecard(ratings, str(tmp_path))["missing"] == ["Own rating, 69 objectives"]


def test_not_yet(tmp_path):
    first = [o for o in OBJECTIVES if o.startswith("3.")]
    _mock(tmp_path, 1, wrong=first)
    _mock(tmp_path, 2, wrong=first)
    _defence(tmp_path, met=2)
    s = r.scorecard({**_rate(), "F3.2": 2}, str(tmp_path))
    assert s["decision"].startswith("NOT YET") and {"Each domain, both mocks", "Own rating, 69 objectives", "Capstone defence"} <= set(s["failed"])
    assert {x["objective"] for x in s["rated too high"]} == {f"P{o}" for o in first}
    assert s["reread"][-1]["objective"] == "F3.2" and len(s["reread"]) == len(first) + 1


def test_guessing_and_time(tmp_path):
    _mock(tmp_path, 1, guess="?")
    s = r.scorecard({}, str(tmp_path))
    assert "Mock 1: right without guessing" in s["failed"] and "Mock 1: right" not in s["failed"]
    f = tmp_path / "m0904_mock1_score.json"
    m = json.loads(f.read_text())
    f.write_text(json.dumps({**m, "minutes": float("nan")}))
    assert "Mock 1: time" in r.scorecard({}, str(tmp_path))["missing"]


def test_model_answer_only_after_own(tmp_path):
    f = str(tmp_path)
    assert "first" in d.possible_answer(2, f)
    assert not d.record(2, "x", {"rows": [], "met": 0, "of": 4}, f)
    assert d.record(2, "x", {"rows": [1], "met": 1, "of": 4}, f) and d.record(2, "y", {"rows": [1], "met": 4, "of": 4}, f)
    saved = json.loads((tmp_path / "m0905_my_defence.json").read_text())["2"]
    assert (saved["met"], saved["first met"], saved["attempts"]) == (4, 1, 2) and d.possible_answer(2, f) == d.BOARD[2]["good"]
