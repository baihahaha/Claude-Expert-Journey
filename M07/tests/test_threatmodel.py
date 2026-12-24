from riskkit import threatmodel as tm


def test_trifecta_legs():
    t = {r["agent"]: r for r in tm.trifecta()}
    assert t["desk assistant"]["trifecta"] and "mcp_call" in t["desk assistant"]["egress_via"]
    assert not t["research agent"]["trifecta"] and not t["research agent"]["egress"]


def test_rank_and_controls():
    r = tm.rank(tm.enumerate_threats())
    by = {x["id"]: x for x in r}
    assert by["EXF-desk assistant"]["controls"] == "NONE" and r[0]["residual"] >= by["AGY-finance MCP server"]["residual"]
    assert by["AGY-finance MCP server"]["residual"] < by["AGY-finance MCP server"]["inherent"]
    assert "|" in tm.control_matrix(r)


def test_supply_chain_and_dow_bound():
    s = {x["item"]: x for x in tm.scan_supply_chain()}
    assert s["claudekit"]["pinned"] and not s["lockfile"]["pinned"]
    w = tm.worst_case_cost(prompt_tokens=1000, max_turns=3, max_tokens=100, tool_result_tokens=0, rate_in=1, rate_out=1)
    assert w["input_tokens"] == 1000 + 1100 + 1200 and w["output_tokens"] == 300
    c = tm.compare_reviews(tm.enumerate_threats()[:2], [{"category": "INJ", "target": "desk assistant"}, {"category": "X", "target": "nowhere"}])
    assert ("INJ", "desk assistant") in c["overlap"] and c["llm_unknown_targets"] == ["nowhere"]
