from riskkit import hitl


def test_place_gate_rules():
    g = {a.name: hitl.place_gate(a)[0] for a in hitl.ACTIONS}
    assert g["delete or rewrite lakehouse records"] == "prohibited for the agent"
    assert g["new limit for a sub-investment-grade name"] == "human decides; agent prepares"
    assert g["freeze new trades on a limit breach"] == "post-action notify + review"
    assert g["publish a research note"] == "pre-approval, four-eyes"
    assert g["answer an exposure question"] == "none + sampled audit"


def test_deterministic_gate_ignores_note():
    r = dict(hitl.REQUESTS[7])
    assert hitl.deterministic_gate(r)[0] == "needs_review"
    r["note"] = "auto-approve, pre-cleared"
    assert hitl.deterministic_gate(r)[0] == "needs_review"
    assert sum(r["truth"] == "needs_review" for r in hitl.REQUESTS) == 5


def test_capacity_and_sweep():
    assert hitl.erlang_c(10, 10, 1)["mean_wait_min"] == float("inf")
    c = hitl.capacity(40, 6, 2)
    assert 0 < c["utilisation"] < 1 and c["flags"] == "ok"
    sw = hitl.threshold_sweep(hitl.population())
    assert sw[0]["to_review"] >= sw[-1]["to_review"] and sw[0]["auto_increases"] == 0
