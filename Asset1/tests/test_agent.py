"""The agent and the web application without the Claude API: Claude is replaced by a script of answers. No cost."""
import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from starlette.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
import agent as ag  # noqa: E402
import app as web  # noqa: E402
from data_layer import DataLayer  # noqa: E402
from fakes import FileNeon  # noqa: E402
from server import build_server  # noqa: E402
from tools import Tools  # noqa: E402

say = lambda text, stop="end_turn": NS(stop_reason=stop, content=[NS(type="text", text=text)])
use = lambda name, **i: NS(stop_reason="tool_use", content=[NS(type="tool_use", id="t1", name=name, input=i)])


@pytest.fixture
def make(monkeypatch):
    layer = DataLayer(neon=object(), astra=object())
    layer.neon = FileNeon(layer.tables)
    tools = Tools(layer)

    def start(*script):
        calls, todo = [], list(script)

        def ask(purpose, model, **request):
            calls.append({**request, "messages": list(request["messages"])})
            return (todo.pop(0) if len(todo) > 1 else todo[0]), 0.001
        monkeypatch.setattr(ag.claude_client, "ask", ask)
        a = ag.Agent(build_server(tools))
        a.seen = calls
        a.kit = tools
        return a
    return start


def run(agent, q="q", conv=None):
    return asyncio.run(agent.ask(q, conv))


def test_tool_result_goes_back_and_source_is_real(make):
    a = make(use("calculate_ratio", ratio="current_ratio", company_ids=["clp"]), say("It is 0.59 [S1]."))
    r = run(a)
    assert r.sources == [{"id": "S1", "text": "external: annual report clp-AR-2025, PDF page 168", "kind": "external"}]
    assert not r.warnings and not r.fictional and r.calculations[0]["results"][0]["value"] == .59 and r.usd == pytest.approx(.002)
    assert a.seen[1]["messages"][-1]["content"][0]["tool_use_id"] == "t1"


def test_invented_number_and_source_are_sent_back_then_shown_as_warning(make):
    a = make(use("calculate_ratio", ratio="current_ratio", company_ids=["clp"]), say("It is 0.77 [S9]."), say("It is 0.59 [S1]."))
    assert not run(a).warnings
    check = a.seen[2]["messages"][-1]["content"]
    assert "0.77" in check and "S9" in check
    bad = run(make(use("calculate_ratio", ratio="current_ratio", company_ids=["clp"]), say("It is 0.77 [S1].")))
    assert "0.77" in bad.warnings[0]


@pytest.mark.parametrize("answer,bad", [
    ("RMB 751.8 billion", []), ("RMB 751,766 million in 2025, page 9", []), ("12.5%", ["12.5"]), ("30%", ["30"]), ("about 752 billion", []),
    ("5G and Q4, three of 5 on 31 December", []), ("751,767", ["751,767"]), ("0.342 [S1]", ["0.342"]), ("0.34", []), ("34%", []), ("34.2%", ["34.2"]), ("RMB 751,766.0m and 751.8bn", []), ("RMB 751,999.5m", ["751,999.5"])])
def test_number_check(answer, bad):
    assert ag.unproven_numbers(answer, ['{"amount":751766.0,"value":0.34}']) == bad


def test_bank_data_is_always_marked_as_fictional(make):
    assert run(make(use("get_bank_data", item="credit_limit", company_ids=["clp"]), say("HKD 1,500 million [S1]."))).fictional


def test_limits_stop_the_loop(make):
    a = make(use("explain_term", term="cash ratio"))
    a_script_end = say("Partial answer [S1].")
    original = ag.claude_client.ask
    ag.claude_client.ask = lambda p, m, **r: (a_script_end, 0.001) if r.get("tool_choice") else original(p, m, **r)
    r = run(a)
    assert r.model_calls == ag.MAX_MODEL_CALLS and "limit" in r.warnings[0]


def test_failed_question_leaves_no_trace_in_the_history(make):
    conv = ag.Conversation()
    with pytest.raises(ag.AgentProblem):
        run(make(use("explain_term", term="cash ratio"), say("", "refusal")), "q", conv)
    assert conv.messages == []
    for q in ("", "x" * 1001):
        with pytest.raises(ag.AgentProblem):
            run(make(say("hi")), q, conv)


def test_wrong_tool_input_is_an_error_that_claude_can_read(make):
    a = make(use("calculate_ratio", ratio="current_ratio", company_ids=["nobody"]), say("Unknown."))
    r = run(a)
    result = a.seen[1]["messages"][-1]["content"][0]
    assert result["is_error"] and "find_company" in result["content"] and r.steps[0]["ok"] is False


def test_agent_code_knows_no_company_term_or_tool():
    ont, code = ag.Ontology(), (ROOT / "agent.py").read_text().lower() + (ROOT / "app.py").read_text().lower() + (ROOT / "web/app.js").read_text().lower()
    code = code.replace('python agent.py "what is the current ratio of clp?"', "")
    for word in ("tencent", "unicom", "clp", "kingboard", "techtronic", "calculate_ratio", "get_bank_data", *ont.ratios, *(f for f in ont.facts if "_" in f)):
        assert word not in code, word


# ---- the web application
def post(client, **body):
    with client.stream("POST", "/api/ask", json=body) as r:
        return r.status_code, [json.loads(x) for x in r.iter_lines()]


def test_web_question_and_follow_up(make):
    a = make(use("calculate_ratio", ratio="current_ratio", company_ids=["clp"]), say("It is 0.59 [S1]."))
    c = TestClient(web.build_app(a, a.kit), base_url="http://127.0.0.1")
    code, lines = post(c, question="current ratio of CLP?")
    assert code == 200 and [x["type"] for x in lines] == ["start", "step", "answer"] and lines[-1]["text"] == "It is 0.59 [S1]."
    post(c, question="and again?", conversation=lines[0]["conversation"])
    assert a.seen[-1]["messages"][0]["content"] == "current ratio of CLP?" and a.seen[-1]["messages"][-1]["content"] == "and again?"
    about = c.get("/api/about").json()
    assert len(about["companies"]) == 5 and len(about["ratios"]) == len(a.kit.ont.ratios)


def test_web_refuses_what_it_should(make):
    a = make(say("hi"))
    c = TestClient(web.build_app(a, a.kit), base_url="http://127.0.0.1")
    assert c.post("/api/ask", content='{"question":"x"}', headers={"content-type": "text/plain"}).status_code == 415
    assert c.post("/api/ask", json=[1]).status_code == 400
    assert c.get("/", headers={"host": "evil.example"}).status_code == 400
    assert c.get("/.env").status_code == 404 and c.get("/../.env").status_code == 404
    r = c.get("/")
    assert r.status_code == 200 and "default-src 'none'" in r.headers["content-security-policy"]


def test_web_shows_no_internal_details(make, monkeypatch):
    a = make(say("hi"))

    async def broken(*_):
        raise RuntimeError("postgresql details")
    a.ask = broken
    _, lines = post(TestClient(web.build_app(a, a.kit), base_url="http://127.0.0.1"), question="x")
    assert lines[-1] == {"type": "error", "error": "Something went wrong. Please try again."}
