from certkit import audit_f as a, practice_f as p


def test_30_tasks_and_items():
    assert len(a.TASKS) == 30 == len(p.ITEMS) and set(a.TASKS) == set(p.ITEMS) and sum(a.WEIGHTS.values()) == 100
    assert all((t, k) and k in a.TASKS[t][2] for t, k in a.FINAL)
    assert all((ROOT := a.ROOT).glob(f"{n[:3]}/{n}_*.ipynb") and list(ROOT.glob(f"{n[:3]}/{n}_*.ipynb")) for _, home, _ in a.TASKS.values() for n in home)


def test_items_are_well_formed():
    for t, it in p.ITEMS.items():
        assert len(set(it["options"].values())) == len(it["options"]) >= 4
        assert (len(it["key"]) == 2) == ("TWO" in it["question"]), t
        assert it["question"].rstrip().endswith("?")


def test_scoring():
    key = {t: i["key"] for t, i in p.ITEMS.items()}
    assert abs(p.weighted(key) - 1) < 1e-9 and p.review(key).startswith("Nothing")
    assert p.weighted({}) is None and p.score({})[0]["share right"] == "not finished"
    wrong = {**key, "2.2": next(o for o in "ABCD" if o != key["2.2"]), "3.4": key["3.4"][::-1].lower()}
    assert "2.2" in p.review(wrong) and "3.4" not in p.review(wrong) and p.weighted(wrong) < 1


def test_scan_finds_known_text():
    assert a.scan(r"PostToolUse") and not a.scan(r"zzz_not_there")
