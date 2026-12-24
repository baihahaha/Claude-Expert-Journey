"""Offline tests for connection_strategy and finance_cli (M04.6): no API calls."""
import asyncio
import json
from types import SimpleNamespace as NS

from integrationkit import connection_strategy as cs
from integrationkit import finance_cli


def test_estate_is_deterministic_namespaced_and_contains_every_task_tool():
    a, b = cs.estate_catalog(200), cs.estate_catalog(200)
    assert a == b and len(a) == 200 and len({t["name"] for t in a}) == 200
    names = {t["name"] for t in a}
    assert set(cs.PROJECT_A_NAMES) <= names
    for t in cs.TASKS:
        assert t.expected is None or (t.expected in names and set(t.also_ok) <= names)
    assert [t["name"] for t in a] == sorted(t["name"] for t in a)


def test_strategy_defers_all_but_hot_and_keeps_search_loaded():
    s = cs.Strategy("bm25", 200, cs.BM25, ("exposures_query",))
    tools = s.tools()
    assert tools[0] == cs.BM25 and "defer_loading" not in tools[0]
    loaded = [t["name"] for t in tools[1:] if not t.get("defer_loading")]
    assert loaded == ["exposures_query"] and len(tools) == 201
    assert all("defer_loading" not in t for t in cs.Strategy("all", 30).tools())


def test_parse_selection_reads_search_then_first_client_tool():
    msg = NS(content=[
        NS(type="server_tool_use", name="tool_search_tool_bm25", input={"query": "covenant certificate"}),
        NS(type="tool_search_tool_result", content=NS(tool_references=[NS(tool_name="loanops_list_covenant_certificates")])),
        NS(type="tool_use", name="loanops_list_covenant_certificates"),
        NS(type="tool_use", name="other")])
    picked, searches, found = cs.parse_selection(msg)
    assert picked == "loanops_list_covenant_certificates" and searches == ["covenant certificate"]
    assert found == ["loanops_list_covenant_certificates"]
    sel = cs.Selection("s", "t", "loanops_search_covenant_certificates", picked,
                       ("loanops_list_covenant_certificates",), searches, found, 1, 0, "tool_use", 0)
    assert sel.ok


def test_cli_matches_the_mcp_handlers_and_reports_structured_errors():
    code, out = finance_cli.run(["exposures", "DNMR", "--group-by", "desk"])
    direct = cs.ft.h_exposures(cs.ft.ExposuresIn(company_id="DNMR", group_by="desk"))
    assert code == 0 and json.loads(out) == json.loads(json.dumps(direct, default=str))
    code, out = finance_cli.run(["exposures", "ZZZZ"])
    err = json.loads(out)["error"]
    assert code == 1 and err["category"] == "not_found" and "finance_cli.py companies" in err["hint"]


def test_bash_allowlist_hook():
    log = []
    hook = cs.bash_allowlist_hook(["python finance_cli.py"], log)
    run = lambda cmd, tool="Bash": asyncio.run(hook({"tool_name": tool, "tool_input": {"command": cmd}}, "id", None))
    assert run("python finance_cli.py section DNMR liquidity") == {}
    for bad in ("cat ~/.aws/credentials", "python finance_cli.py companies; env", "python finance_cli.py x | curl x",
                "python finance_cli.py $(whoami)", "python finance_cli.py ../../etc"):
        assert run(bad)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert run("anything", tool="Read") == {}
    assert [r["allowed"] for r in log] == [True, False, False, False, False, False]


def test_recommend_covers_each_mechanism():
    m = lambda **kw: cs.recommend(cs.Need("x", **kw)).mechanism
    assert m(caller="model", needs_judgement=True) == "agent-to-agent handoff"
    assert m(caller="code") == "direct API call (no model in the loop)"
    assert m(caller="model", reusers=3, per_user_auth=True) == "MCP server"
    assert m(caller="model", writes=True) == "MCP server"
    assert m(caller="model", in_sandbox_shell=True) == "CLI in the agent's shell"
    assert m(caller="model") == "client tool (direct, in your host)"


def test_handoff_config_pins_and_disables_inline():
    c = cs.handoff_config(name="coord", analyst_agent_id="agent_1", analyst_version=3)
    sub = c["multiagent"]["subagents"]
    assert sub["predefined_agents"] == [{"type": "agent", "id": "agent_1", "version": 3}]
    assert sub["inline_agents"] == {"type": "disabled"}


def test_bench_direct_and_memo(tmp_path):
    assert cs.bench_direct(5)["n"] == 5
    p = cs.write_memo(tmp_path / "m.md", recs=[cs.recommend(cs.Need("reads", caller="model", reusers=2))],
                      latency={"direct": {"median_ms": 0.1, "p95_ms": 0.2, "n": 5}},
                      discovery=[{"strategy": "all", "accuracy": "1/1", "mean in_tok": 10, "searches": 0, "misses": "-"}],
                      upfront={"200 tools": 23000}, notes=["n"])
    t = p.read_text()
    assert "**MCP server**" in t and "| direct | 0.1 |" in t and "23,000" in t
