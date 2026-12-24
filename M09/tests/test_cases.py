from certkit.cases import BANK


def test_cases_are_well_formed():
    assert len(BANK.cases) == 15 and {c["domain"] for c in BANK.cases.values()} == set(range(1, 8))
    for k, c in BANK.cases.items():
        assert len(c["options"]) == 4 == len(set(c["options"].values())), k
        assert all(1 <= n <= len(c["lines"]) for e in c["evidence"] for n in e), k
        assert ("two lines" in c["ask"]) == (len(c["evidence"][0]) == 2), k


def test_numbers_in_the_artifacts():
    assert 110 + 54 + 15 == 179 and 118 + 56 + 11 == 185 and 120 + 60 + 20 == 200                    # H
    assert abs(1.3 + .2 + 1.4 + .1 + 7.6 + 2.7 + .1 - 13.4) < 1e-9 and 13.4 - 5 * 1.4 < 8            # J
    expect = {"A": "Claude fills in", "B": "Asia", "C": "15 ", "E": "svc_assistant", "G": "v19", "H": "covenants", "I": "88%", "K": "ref=18.40",
              "L": "approves limit", "M": "C3: is met", "N": "project lead", "O": "gh pr *"}
    assert all(t in BANK.cases[k]["lines"][min(BANK.cases[k]["evidence"][0]) - 1] for k, t in expect.items())


def test_scoring_and_review():
    good = {k: (" ".join(map(str, sorted(c["evidence"][0], reverse=True))), c["key"].lower()) for k, c in BANK.cases.items()}
    assert BANK.score(good)["both right"] == 15 and BANK.review(good).startswith("Nothing")
    bad = {**good, "A": ("1", good["A"][1]), "D": ("3", good["D"][1])}
    assert BANK.score(bad)["right measure, wrong line"] == ["A", "D"] and "CASE D" in BANK.review(bad) and "CASE B" not in BANK.review(bad)
    assert BANK.score({"A": ("", "")})["cases answered"] == "0 of 15"
