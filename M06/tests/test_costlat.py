from evalkit import costlat as cl


def test_combined_tool_carries_policy():
    r = cl.combined_tool("get_exposure", {"counterparty": "Coastal Energy"})
    assert "CP-7.3" in r["applicable_policy"] and "CP-4.1" in r["rating_policy"] and r["utilisation_pct"] == 103.3
    assert "No escalation" in cl.combined_tool("get_exposure", {"counterparty": "Meridian Capital"})["applicable_policy"]


def _row(cost, s, ok, reads=0):
    t = {"s": s, "in_uncached": 100, "cache_write": 0, "cache_read": reads, "out": 50, "thinking": 0, "cost": cost, "batch_cost": cost / 2}
    return {"turns": [t], "latency_s": s, "pass": ok, "cost": cost, "batch_cost": cost / 2}


def test_profile_and_split():
    p = cl.profile([_row(0.001, 2, 1, 900), _row(0.001, 4, 0, 900)])
    assert p["pass_rate"] == 0.5 and p["cache_hit"] == 0.9 and p["p95_s"] == 4
    sp = cl.cost_split([_row(0.001, 2, 1)], "claude-haiku-5-5")
    assert abs(sum(sp.values()) - 1) < 0.01 and sp["output (incl. thinking)"] > sp["input uncached"]


def test_choose_and_pareto():
    t = [{"config": "a", "pass_rate": 0.9, "cost_per_q": 0.001, "p95_s": 5},
         {"config": "b", "pass_rate": 0.95, "cost_per_q": 0.01, "p95_s": 9},
         {"config": "c", "pass_rate": 0.85, "cost_per_q": 0.002, "p95_s": 6}]
    assert cl.pareto(t) == ["a", "b"]
    assert cl.choose(t, quality_min=0.9, p95_max=10, cost_max=0.02)["choice"] == "a"
    r = cl.choose(t, quality_min=0.95, p95_max=6, cost_max=0.02)
    assert r["choice"] is None and r["binding"] == "quality" and r["blocked_only_by"]["p95_s"] == 1
