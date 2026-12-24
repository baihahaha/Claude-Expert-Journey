"""Offline tests for M04.2: finance_server, mcp_wire, mcp_host. No Claude calls; real stdio / HTTP / in-process MCP."""
import json
import sys
import time
from pathlib import Path

import anyio
import pytest

from integrationkit import finance_server as fs
from integrationkit import lakehouse as lh
from integrationkit import mcp_wire as w
from integrationkit.mcp_host import Host, always

M04 = Path(__file__).resolve().parents[1]
WRITE = {"name": "credit_request_limit_change",
         "arguments": {"company_id": "ALDR", "case_id": "CR-3107", "new_limit_musd": 900, "explanation": "capex"}}
ELICIT = w.meta({"elicitation": {}})


@pytest.fixture(scope="module")
def stdio():
    with w.StdioWire([sys.executable, str(M04 / "finance_server.py")], cwd=str(M04)) as s:
        yield s


@pytest.fixture(scope="module")
def http():
    with w.HttpWire(app=fs.build_server().streamable_http_app()) as h:
        yield h


def test_conformance_stdio(stdio):
    rows = w.run_checks(stdio)
    assert all(r["pass"] for r in rows), [r for r in rows if not r["pass"]]


def test_conformance_http_with_status_codes(http):
    rows = {r["check"]: r for r in w.run_checks(http)}
    assert all(r["pass"] for r in rows.values()), [r for r in rows.values() if not r["pass"]]
    assert rows["unsupported version"]["http"] == 400 and rows["unknown method (ping)"]["http"] == 404
    assert rows["notification"]["http"] == 202 and rows["write without elicitation"]["http"] == 400


def test_http_header_rules(http):
    msg = w.request(http.next_id(), "tools/call", {"name": "filings_get_section",
                                                   "arguments": {"company_id": "BRWF", "section": "revenue"}})
    assert http.send(msg).status == 200
    bad = http.send({**msg, "id": http.next_id()}, headers={"Mcp-Name": "exposures_query"})
    assert bad.status == 400 and bad.reply["error"]["code"] == -32020             # HeaderMismatch
    origin = http.send({**msg, "id": http.next_id()}, headers={"Origin": "https://evil.example"})
    assert origin.status == 403                                                   # DNS-rebinding protection


def test_discover_and_server_info(stdio):
    ex = stdio.call("server/discover")
    res = ex.reply["result"]
    assert res["supportedVersions"] == ["2026-07-28"] and "tools" in res["capabilities"]
    assert res["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == fs.NAME
    names = [t["name"] for t in stdio.call("tools/list").reply["result"]["tools"]]
    assert names == sorted(names)                                                 # deterministic order


def test_mrtr_by_hand(stdio):
    rounds = w.drive_mrtr(stdio, "tools/call", WRITE, w.approve, envelope=ELICIT)
    assert [r.kind for r in rounds] == ["input_required", "complete"]
    assert rounds[0].sent["id"] != rounds[1].sent["id"]                           # a retry is a NEW request
    first = rounds[0].reply["result"]
    assert first["inputRequests"]["confirm"]["method"] == "elicitation/create"
    assert rounds[1].sent["params"]["requestState"] == first["requestState"]      # echoed verbatim
    declined = w.drive_mrtr(stdio, "tools/call", WRITE, w.decline, envelope=ELICIT)
    assert declined[-1].kind == "tool_error"
    assert json.loads(declined[-1].reply["result"]["content"][0]["text"])["error"]["category"] == "permission"


def test_request_state_is_integrity_protected(stdio):
    first = stdio.call("tools/call", WRITE, envelope=ELICIT).reply["result"]
    state = first["requestState"]
    answer = {"confirm": {"action": "accept", "content": {"approve": True}}}
    tampered = state[:-1] + ("0" if state[-1] != "0" else "1")
    for st, args in ((tampered, WRITE["arguments"]), (state, {**WRITE["arguments"], "new_limit_musd": 9000})):
        ex = stdio.call("tools/call", {**WRITE, "arguments": args, "inputResponses": answer, "requestState": st},
                        envelope=ELICIT)
        assert ex.kind == "tool_error"


def test_state_signer_expiry():
    s = fs.StateSigner(b"k", ttl_s=-1)
    assert s.verify(s.sign({"a": 1}), {"a": 1}) == "expired"
    s = fs.StateSigner(b"k")
    assert s.verify(s.sign({"a": 1}), {"a": 2}) == "a does not match the original request"


def test_host_consent_namespacing_and_capability():
    async def go():
        cs = lh.CreditSystem()
        async with Host(None, approver=always(True)) as h:
            await h.connect("finance", fs.build_server(cs))
            names = [t["name"] for t in h.tools()]
            assert all(n.startswith("finance__") for n in names) and len(names) == 5
            r = await h.call("finance__credit_request_limit_change", WRITE["arguments"])
            assert r.outcome == "ok" and h.consents[0]["approved"] and cs.effects == 1
            r = await h.call("finance__filings_get_section", {"company_id": "BWF", "section": "liquidity"})
            assert r.outcome == "tool_error"
        async with Host(None, approver=always(False)) as h:
            await h.connect("finance", fs.build_server(cs))
            r = await h.call("finance__credit_request_limit_change", {**WRITE["arguments"], "case_id": "CR-9"})
            assert r.outcome == "tool_error" and cs.effects == 1
        async with Host(None) as h:
            await h.connect("finance", fs.build_server(cs), elicitation=False)
            r = await h.call("finance__credit_request_limit_change", {**WRITE["arguments"], "case_id": "CR-9"})
            assert r.outcome == "protocol_error" and "-32021" in r.text
    anyio.run(go)


def test_resources_and_prompts(stdio):
    lst = stdio.call("resources/list").reply["result"]["resources"]
    assert lst[0]["uri"] == fs.COMPANIES_URI
    body = stdio.call("resources/read", {"uri": fs.COMPANIES_URI}).reply["result"]["contents"][0]
    assert json.loads(body["text"])[0]["id"] == "ALDR"
    p = stdio.call("prompts/get", {"name": "credit_review", "arguments": {"company_id": "BRWF"}}).reply["result"]
    assert "BRWF" in p["messages"][0]["content"]["text"]
