from archkit import discovery as dv


def test_rules_catch_every_labelled_unsupportable_clause():
    res = {r["id"]: r for r in dv.check_commitments()}
    labels = {cid: sup for cid, _, sup, _ in dv.DRAFT_SLA}
    assert all(res[c]["rule_flag"] for c, sup in labels.items() if not sup)
    assert not any(res[c]["rule_flag"] for c, sup in labels.items() if sup)


def test_open_items_and_traceability():
    items = dv.open_items()
    assert any(i["status"] == "unanswered" for i in items)
    assert any("instant" in i["status"] for i in items)
    assert all(t["test"] != "MISSING" for t in dv.traceability())


def test_compare_scoring():
    v = {"x": {"S1": True, "S3": True}}
    out = dv.compare(dv.DRAFT_SLA, v)["x"]
    assert out["caught"].startswith("1/") and out["wrongly_flagged"] == ["S3"]
