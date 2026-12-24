from evalkit import agent_eval as ae


def test_match_modes_and_metrics():
    ref = ae.TASKS["T1"][1]
    ans = "Harbor 92% (CP-7.2). Coastal 103.3%: breach, CP-7.3."
    perfect = [("get_exposure", {"counterparty": "Harbor Trust"}), ("get_exposure", {"counterparty": "Coastal Energy"}),
               ("get_policy", {"topic": "escalation"}), ("get_policy", {"topic": "breach"})]
    assert ae.match_modes(perfect, ref, ans) == {"exact": 1, "in_order": 1, "any_order": 1, "outcome": 1}
    interleaved = [perfect[0], perfect[2], perfect[1], perfect[3]]       # harmless reorder
    m = ae.match_modes(interleaved, ref, ans)
    assert m["exact"] == 0 and m["in_order"] == 0 and m["any_order"] == 1
    extra = perfect + [("get_exposure", {"counterparty": "Harbor Trust"})]
    t = ae.traj_metrics(extra, ref)
    assert t["duplicates"] == 1 and t["tool_recall"] == 1.0 and t["unneeded"] == 0
    assert ae.match_modes([], ae.TASKS["T6"][1], "That's outside what I cover.")["outcome"] == 1


def test_ranked_metrics_and_attribution():
    m = ae.ranked_metrics(["x", "g1", "y", "g2"], ["g1", "g2"], k=3)
    assert m["recall"] == 0.5 and m["mrr"] == 0.5 and round(m["precision"], 3) == 0.333 and 0 < m["ndcg"] < 1
    assert ae.attribute_rag(True, False).startswith("GENERATION")
    assert ae.attribute_rag(False, False).startswith("RETRIEVAL")


def test_pipeline_eval_blame():
    notes = ("FACT: Harbor Trust | exposure $46.0m | limit $50.0m | utilisation 92% | as of 2026-12-22\n"
             "FACT: Coastal Energy | exposure $31.0m | limit $30.0m | utilisation 103.3% | as of 2026-12-22")
    cps = ["Harbor Trust", "Coastal Energy"]
    fwd = ae.lossy(notes)
    good = ae.pipeline_eval(notes, notes, "Harbor $46.0m of $50.0m; Coastal $31.0m of $30.0m (breach).", cps)
    assert good["end_to_end"] and good["blame"] == "-"
    lost = ae.pipeline_eval(notes, fwd, "Harbor $46.0m of $50.0m; Coastal data not provided.", cps)
    assert lost["blame"] == "handoff" and lost["researcher_ok"]
    inv = ae.pipeline_eval(notes, notes, "Harbor $46.0m of $50.0m, was $41.0m; Coastal $31.0m of $30.0m.", cps)
    assert inv["blame"] == "writer" and inv["writer_invented"] == [41.0]


def test_memo_checks():
    memo = ("As of 2026-12-22. Coastal Energy: $31.0m vs a $30.0m limit (103.3%), a breach. Under CP-7.3, freeze new "
            "trades and notify Credit Risk within 2 hours. Harbor Trust: 92% of its $50.0m limit; CP-7.2 requires "
            "same-day escalation to the desk head.")
    c = ae.memo_checks(memo)
    assert all(v for k, v in c.items() if k != "words")
    assert ae.memo_checks(memo + " We recommend reducing exposure to $25.0m.")["no_new_figures"] is False
    assert ae.memo_checks(None) == {"exists": False}


def test_regressions_from_live_run():
    notes = "FACT: Northwind Bank | exposure $42.5m | limit $60.0m | utilisation 70.8% | as of 2026-12-22"
    e = ae.pipeline_eval(notes, notes, "As of 22 Dec 2026, Northwind Bank: $42.5m of $60.0m.", ["Northwind Bank"])
    assert e["writer_invented"] == [] and e["end_to_end"]

    class Q:
        absent, gold = True, ()
        def check(self, a): return False
    assert ae.rag_correct(Q(), "NOT IN SOURCES: no dividend figures.")
    assert ae.attribute(Q(), True, True) == "ok (abstained)"
