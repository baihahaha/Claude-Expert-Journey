"""Offline tests for agent_sdk (M03.6): tool handlers, hook decisions, isolated defaults, run() collection."""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent_sdk as A  # noqa: E402
import filing_tools  # noqa: E402
from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, ToolUseBlock  # noqa: E402


def call(coro):
    return asyncio.run(coro)


def test_tool_handlers_return_mcp_content():
    out = call(A._section.handler({"company_id": "BRWF", "section": "liquidity"}))
    assert out["content"][0]["text"].startswith("[FY2025 filing, period end 2025-12-31]")
    assert call(A._section.handler({"company_id": "XXXX", "section": "liquidity"}))["is_error"]
    assert json.loads(call(A._update.handler({"company_id": "dnmr"}))["content"][0]["text"])["date"] == "2026-02-20"
    filing_tools.reset_actions()
    call(A._limit.handler({"company_id": "DNMR", "new_limit_m": 10, "rationale": "r"}))
    assert A.ACTIONS == [{"action": "credit_limit", "company_id": "DNMR", "new_limit_m": 10, "rationale": "r"}]


def test_hooks_deny_shape_and_pass_through():
    th = A.threshold_hook("new_limit_m", 50)
    d = call(th({"tool_input": {"new_limit_m": 120}}, "t1", {}))
    assert d["hookSpecificOutput"]["permissionDecision"] == "deny" and "120" in d["hookSpecificOutput"]["permissionDecisionReason"]
    assert call(th({"tool_input": {"new_limit_m": 20}}, "t2", {})) == {}
    sc = A.scope_hook({"BRWF"})
    assert call(sc({"tool_input": {"company_id": "dnmr"}}, "t3", {}))["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert call(sc({"tool_input": {"company_id": "brwf"}}, "t4", {})) == {}


def test_audit_hook_logs_and_never_decides():
    log = []
    h = A.audit_hook(log)
    assert call(h({"hook_event_name": "SubagentStart", "agent_type": "r", "agent_id": "abcdef123"}, None, {})) == {}
    assert log[0]["event"] == "SubagentStart" and log[0]["agent_id"] == "abcdef12"


def test_isolated_defaults():
    o = A.isolated_options()
    assert o.setting_sources == [] and o.tools == [] and o.strict_mcp_config and o.permission_mode == "dontAsk"
    assert o.allowed_tools == A.READ_TOOLS and o.model == "claude-haiku-5-5" and o.max_budget_usd == 0.10
    assert set(o.mcp_servers) == {"filings"}
    h = A.hooks(pre=[A.threshold_hook("x", 1)], lifecycle=A.audit_hook([]))
    assert set(h) == {"PreToolUse", "PostToolUse", "SubagentStart", "SubagentStop", "Stop"}


def test_run_collects_main_and_subagent_calls(monkeypatch):
    async def fake_query(prompt, options):
        yield AssistantMessage([ToolUseBlock("u1", "Agent", {"subagent_type": "r"})], "m")
        yield AssistantMessage([ToolUseBlock("u2", A.mcp_name("get_section"), {"company_id": "BRWF"})], "m",
                               parent_tool_use_id="u1")
        yield AssistantMessage([TextBlock("done")], "m")
        yield ResultMessage("success", 10, 5, False, 3, "sess-1", total_cost_usd=0.001, result="done")
    monkeypatch.setattr(A, "query", fake_query)
    r = call(A.run("q", A.isolated_options()))
    assert r.subtype == "success" and r.session_id == "sess-1" and r.cost == 0.001
    assert [s for s, *_ in r.tools] == ["main", "sub"] and len(r.calls("get_section", "sub")) == 1


def test_run_captures_error_after_result(monkeypatch):
    async def fake_query(prompt, options):
        yield ResultMessage("error_max_budget_usd", 10, 5, True, 2, "s", total_cost_usd=0.0006)
        raise RuntimeError("Reached maximum budget")
    monkeypatch.setattr(A, "query", fake_query)
    r = call(A.run("q", A.isolated_options()))
    assert r.subtype == "error_max_budget_usd" and "maximum budget" in r.error
