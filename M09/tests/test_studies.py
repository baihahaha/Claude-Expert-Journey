from certkit import studies as s


def test_items_and_facts():
    assert len(s.PAPER.items) == 21 == len(s._D) == len(s._LESSONS) and set(s._D.values()) == set(range(1, 8))
    for k, it in s.PAPER.items.items():
        assert len(set(it["options"].values())) == 4 and len(it["key"]) == 1
        assert all(1 <= int(n) <= 8 for n in __import__("re").findall(r"fact (\d)", it["why"]))


def test_scoring():
    key = {k: i["key"] for k, i in s.PAPER.items.items()}
    assert abs(s.PAPER.weighted(key) - 1) < 1e-9 and all(r["right"] == 7 for r in s.score(key))
    assert sum(r["right"] for r in s.by_exam_domain(key)) == 21 and "exam weight" not in s.score(key)[0]


class _C:                                                      # fake client: claims everything is met, with an invented quote
    def __init__(self, quote): self.q = quote


def test_feedback_needs_real_quotes(monkeypatch):
    import archkit.adr as adr
    text = "We recommend Bedrock in the EU because Amazon is the only approved processor for medical data. " * 3
    def fake(client, *a, **k):
        return {"criteria": [{"name": n, "met": True, "quote": client.q, "hint": ""} for n in s.CRITERIA],
                "broken_promises": [{"quote": "a sentence that is not in the text", "reason": "x"}]}, 0.0, "end_turn"
    monkeypatch.setattr(adr, "_json_call", fake)
    assert s.feedback(_C("Amazon is the only approved processor"), 1, text)["met"] == 6
    assert s.feedback(_C("this was never written"), 1, text)["met"] == 1      # invented quotes don't count, for or against
    assert s.feedback(_C("x"), 1, "too short")["rows"] == []
