"""Offline tests for controls (M03.3): hooks, precedence, approvals (pause/resume, sync), escalation, handoff, snapshot."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import filing_tools  # noqa: E402
from agent_loop import StopReason  # noqa: E402
from controls import (ControlledLoop, Verdict, allow, ask, deny, escalate_on_denials, escalate_on_result,  # noqa: E402
                      require_approval, require_prior, restore, snapshot, threshold, transform)
from filing_tools import build_action_registry  # noqa: E402
from test_agent_loop import Msg, Script, Text, Use, sec  # noqa: E402


def limit(cid="DNMR", amount=120.0):
    return Use("request_credit_limit_change", {"company_id": cid, "new_limit_m": amount, "rationale": "r"})


def make(client, **kw):
    filing_tools.reset_actions()
    return ControlledLoop(client, build_action_registry(), **kw)


THRESH = threshold("request_credit_limit_change", "new_limit_m", ask_above=50, deny_above=250)


def test_threshold_allows_small_denies_huge():
    c = Script([Msg("tool_use", limit(amount=30)), Msg("tool_use", limit(amount=400)), Msg("end_turn", Text("ok"))])
    run = make(c, pre_hooks=[THRESH]).run("q")
    assert run.stop is StopReason.COMPLETED
    assert [a["new_limit_m"] for a in filing_tools.ACTIONS] == [30]            # the 400 never ran
    blocked = c.requests[2]["messages"][-1]["content"][0]
    assert blocked["is_error"] and "hard limit" in blocked["content"]


def test_over_threshold_pauses_and_approve_resumes():
    c = Script([Msg("tool_use", limit(amount=120)), Msg("end_turn", Text("submitted"))])
    loop = make(c, pre_hooks=[THRESH])
    run = loop.run("q")
    assert run.stop is StopReason.AWAITING_APPROVAL and filing_tools.ACTIONS == []
    req = run.pending[0]
    assert req.tool == "request_credit_limit_change" and "approval threshold" in req.reason
    done = loop.resume(run, {req.call_id: allow("approved by J. Doe")})
    assert done.stop is StopReason.COMPLETED and [a["new_limit_m"] for a in filing_tools.ACTIONS] == [120]
    sent = c.requests[1]["messages"][-1]["content"]
    assert sent[0]["type"] == "tool_result" and not sent[0].get("is_error")
    assert any(b.get("type") == "text" and "approve" in b["text"].lower() for b in sent)
    verdicts = [d["verdict"] for d in done.state.extra["decisions"]]
    assert verdicts == ["ask", "allow"] and done.state.extra["decisions"][1]["by"] == "human"
    assert done.transcript.verify() == []


def test_deny_on_resume_blocks_and_model_is_told():
    c = Script([Msg("tool_use", limit(amount=120)), Msg("end_turn", Text("not submitted"))])
    loop = make(c, pre_hooks=[THRESH])
    run = loop.run("q")
    done = loop.resume(run, {run.pending[0].call_id: deny("exposure already at limit")})
    assert filing_tools.ACTIONS == [] and done.stop is StopReason.COMPLETED
    res = c.requests[1]["messages"][-1]["content"][0]
    assert res["is_error"] and "Blocked by the approver" in res["content"] and "exposure" in res["content"]


def test_resume_requires_a_decision_for_every_pending_call():
    loop = make(Script([Msg("tool_use", limit(amount=120))]), pre_hooks=[THRESH])
    run = loop.run("q")
    try:
        loop.resume(run, {})
        raise AssertionError("resumed without a decision")
    except ValueError:
        pass
    assert "pending_batch" in run.state.extra                               # still resumable


def test_synchronous_approver():
    seen = []
    c = Script([Msg("tool_use", limit(amount=120)), Msg("end_turn", Text("ok"))])
    run = make(c, pre_hooks=[THRESH], approver=lambda r: seen.append(r) or allow("ok", by="human:desk")).run("q")
    assert run.stop is StopReason.COMPLETED and len(seen) == 1 and len(filing_tools.ACTIONS) == 1


def test_prerequisite_gate():
    wl = Use("add_to_watchlist", {"company_id": "BRWF", "level": "watch", "rationale": "r"})
    wl2 = Use("add_to_watchlist", {"company_id": "BRWF", "level": "watch", "rationale": "r2"})
    c = Script([Msg("tool_use", wl), Msg("tool_use", sec("brwf", "liquidity")), Msg("tool_use", wl2), Msg("end_turn", Text("done"))])
    run = make(c, pre_hooks=[require_prior("add_to_watchlist", "get_section", section="liquidity")]).run("q")
    statuses = [s for t in run.turns for _, _, s in t.calls]
    assert statuses == ["denied", "ok", "ok"] and len(filing_tools.ACTIONS) == 1
    first = c.requests[1]["messages"][-1]["content"][0]["content"]
    assert "requires a successful get_section" in first


def test_precedence_deny_beats_ask():
    c = Script([Msg("tool_use", limit(amount=400)), Msg("end_turn", Text("x"))])
    run = make(c, pre_hooks=[require_approval("request_credit_limit_change"), THRESH]).run("q")
    assert run.stop is StopReason.COMPLETED and filing_tools.ACTIONS == []


def test_post_hook_normalizes_legacy_result():
    def norm(raw):
        _, cid, rating, outlook, d = raw.split("|")
        return json.dumps({"company_id": cid, "rating": rating, "outlook": {"NEG": "negative"}.get(outlook, outlook),
                           "as_of": f"{d[:4]}-{d[4:6]}-{d[6:]}"})
    c = Script([Msg("tool_use", Use("get_rating", {"company_id": "BRWF"})), Msg("end_turn", Text("BB-"))])
    make(c, post_hooks=[transform("get_rating", norm)]).run("q")
    content = json.loads(c.requests[1]["messages"][-1]["content"][0]["content"])
    assert content == {"company_id": "BRWF", "rating": "BB-", "outlook": "negative", "as_of": "2025-11-30"}


def test_escalation_on_result_builds_handoff_from_trace():
    c = Script([Msg("tool_use", sec("DNMR", "risk_factors")), Msg("end_turn", Text("never reached"))])
    run = make(c, escalation=[escalate_on_result("get_section", r"going concern", "credit committee review")]).run("q")
    assert run.stop is StopReason.ESCALATED and len(c.requests) == 1               # no further model call
    ho = run.handoff
    assert "credit committee" in ho.reason and ho.established and ho.established[0].startswith("get_section")
    assert ho.actions_taken == [] and "Handoff" in ho.to_markdown()
    assert run.transcript.verify() == []


def test_escalate_after_repeated_denials():
    c = Script([Msg("tool_use", limit(amount=400)), Msg("tool_use", limit(amount=300)), Msg("end_turn", Text("x"))])
    run = make(c, pre_hooks=[THRESH], escalation=[escalate_on_denials(2)]).run("q")
    assert run.stop is StopReason.ESCALATED and len(run.handoff.blocked) == 2


def test_snapshot_restore_resume_in_a_new_loop():
    c = Script([Msg("tool_use", limit(amount=120)), Msg("end_turn", Text("submitted"))])
    run = make(c, pre_hooks=[THRESH]).run("q")
    data = snapshot(run)
    json.loads(data)                                                          # plain JSON
    back = restore(data)
    loop2 = ControlledLoop(c, build_action_registry(), pre_hooks=[THRESH])   # e.g. another process, hours later
    done = loop2.resume(back, {back.pending[0].call_id: allow("ok")})
    assert done.stop is StopReason.COMPLETED and len(filing_tools.ACTIONS) == 1
    assert done.transcript.verify() == [] and len(done.turns) == 2
