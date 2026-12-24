"""Offline tests for agent_loop (M03.2): every exit path, budgets, wrap-up, protocol validity."""
import copy
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent_loop import AgentLoop, Budget, StopReason  # noqa: E402
from claudekit.tool_exchange import check_protocol  # noqa: E402
from filing_tools import build_registry  # noqa: E402


class Text:
    def __init__(self, t):
        self.type, self.text = "text", t


class Use:
    _n = 0

    def __init__(self, name, inp):
        Use._n += 1
        self.type, self.id, self.name, self.input = "tool_use", f"toolu_{Use._n:04d}", name, inp


class Msg:
    def __init__(self, stop, *blocks, out=20):
        self.content, self.stop_reason, self.model = list(blocks), stop, "claude-haiku-5-5"
        self.usage = {"input_tokens": 500, "output_tokens": out}


class Script:
    """Fake client: returns scripted messages in order; `fn(i, request)` may build them dynamically."""

    def __init__(self, items):
        self.messages, self.items, self.requests = self, items, []

    def create(self, **kw):
        self.requests.append(copy.deepcopy(kw))
        i = len(self.requests) - 1
        item = self.items(i, kw) if callable(self.items) else self.items[i]
        return item


def loop(client, **kw):
    return AgentLoop(client, build_registry(market_data=True), **kw)


def sec(cid, s="liquidity"):
    return Use("get_section", {"company_id": cid, "section": s})


def test_completes_on_end_turn_and_protocol_is_valid():
    c = Script([Msg("tool_use", Text("Let me check."), Use("list_companies", {"sector": "consumer retail"})),
                Msg("tool_use", sec("BRWF"), sec("DNMR")),
                Msg("end_turn", Text("DNMR is riskiest."))])
    run = loop(c).run("Which retail company is riskiest?")
    assert run.stop is StopReason.COMPLETED and run.text == "DNMR is riskiest." and not run.partial
    assert len(run.turns) == 3 and run.tool_calls == 3
    assert [s for _, _, s in run.turns[2].calls] == ["ok", "ok"]
    assert check_protocol(run.transcript.messages) == [] and run.transcript.verify() == []
    # text before a tool call did NOT end the loop: termination follows stop_reason
    assert run.turns[0].stop_reason == "tool_use"


def test_max_tokens_on_first_call_retries_with_double():
    c = Script([Msg("max_tokens", Text("cut")), Msg("end_turn", Text("full answer"))])
    run = loop(c, max_tokens=100).run("q")
    assert run.stop is StopReason.COMPLETED and c.requests[1]["max_tokens"] == 200
    assert c.requests[1]["messages"][-1]["role"] == "user"          # the cut reply was not sent back


def test_max_tokens_on_continuation_rewinds_and_never_prefills():
    c = Script([Msg("tool_use", sec("BRWF")), Msg("max_tokens", Text("partial...")), Msg("end_turn", Text("done"))])
    run = loop(c, max_tokens=100).run("q")
    assert run.stop is StopReason.COMPLETED
    last_sent = c.requests[2]["messages"][-1]
    assert last_sent["role"] == "user" and last_sent["content"][0]["type"] == "tool_result"
    assert run.transcript.verify() == []


def test_truncated_after_retries():
    c = Script([Msg("max_tokens"), Msg("max_tokens")])
    run = loop(c, budget=Budget(max_token_retries=1)).run("q")
    assert run.stop is StopReason.TRUNCATED and len(c.requests) == 2


def test_turn_limit_wraps_up_with_tools_disabled():
    ids = iter(["ALDR", "BRWF", "CBGE", "DNMR", "EMBR", "FNWK"])
    c = Script(lambda i, kw: Msg("end_turn", Text("PARTIAL: checked some")) if kw.get("tool_choice", {}).get("type") == "none"
               else Msg("tool_use", sec(next(ids))))
    run = loop(c, budget=Budget(max_turns=3)).run("q")
    assert run.stop is StopReason.TURN_LIMIT and run.wrapped_up and run.partial
    assert run.text.startswith("PARTIAL") and c.requests[-1]["tool_choice"] == {"type": "none"}
    last_user = c.requests[-1]["messages"][-1]
    assert all(b["is_error"] for b in last_user["content"] if b["type"] == "tool_result")    # pending calls answered
    assert run.transcript.verify() == []


def test_no_wrap_up_means_no_extra_call():
    c = Script(lambda i, kw: Msg("tool_use", sec(["ALDR", "BRWF", "CBGE", "DNMR"][i])))
    run = loop(c, budget=Budget(max_turns=2), wrap_up=False).run("q")
    assert run.stop is StopReason.TURN_LIMIT and not run.wrapped_up and len(c.requests) == 2


def test_cost_and_token_budgets():
    c = Script(lambda i, kw: Msg("end_turn", Text("x")) if kw.get("tool_choice", {}).get("type") == "none"
               else Msg("tool_use", sec(["ALDR", "BRWF", "CBGE", "DNMR", "EMBR"][i % 5], ["revenue", "outlook"][i // 5])))
    assert loop(c, budget=Budget(max_tokens=1500)).run("q").stop is StopReason.TOKEN_BUDGET
    c2 = Script(c.items)
    assert loop(c2, budget=Budget(max_usd=0.0001)).run("q").stop is StopReason.COST_BUDGET


def test_repeated_identical_call_is_no_progress():
    c = Script(lambda i, kw: Msg("end_turn", Text("PARTIAL: market data down")) if kw.get("tool_choice", {}).get("type") == "none"
               else Msg("tool_use", Use("get_market_data", {"company_id": "DNMR"})))
    run = loop(c, budget=Budget(max_repeats=2, max_consecutive_errors=99)).run("q")
    assert run.stop is StopReason.NO_PROGRESS and "get_market_data" in run.reason
    executed = [s for t in run.turns for _, _, s in t.calls]
    assert executed == ["failed", "failed"]                      # executed exactly max_repeats times


def test_consecutive_errors_is_no_progress():
    bad = iter(["X1", "X2", "X3", "X4", "X5"])
    c = Script(lambda i, kw: Msg("end_turn", Text("PARTIAL")) if kw.get("tool_choice", {}).get("type") == "none"
               else Msg("tool_use", sec(next(bad))))
    run = loop(c, budget=Budget(max_consecutive_errors=3)).run("q")
    assert run.stop is StopReason.NO_PROGRESS and "3 tool errors" in run.reason


def test_refusal_executes_nothing():
    c = Script([Msg("refusal", sec("BRWF"))])
    run = loop(c).run("q")
    assert run.stop is StopReason.REFUSAL and run.tool_calls == 0 and len(c.requests) == 1


def test_pause_turn_resumes_without_user_message_and_is_bounded():
    c = Script([Msg("pause_turn", Text("searching")), Msg("end_turn", Text("found"))])
    run = loop(c).run("q")
    assert run.stop is StopReason.COMPLETED
    assert [m["role"] for m in c.requests[1]["messages"]] == ["user", "assistant"]      # turn sent back, no new user msg
    c2 = Script(lambda i, kw: Msg("pause_turn", Text("still searching")))
    assert loop(c2, budget=Budget(max_pauses=2)).run("q").stop is StopReason.PAUSE_LIMIT


def test_unknown_stop_reason_is_reported_not_guessed():
    run = loop(Script([Msg("model_context_window_exceeded")])).run("q")
    assert run.stop is StopReason.OTHER and "model_context_window_exceeded" in run.reason


def test_ledger_and_hook_see_every_response():
    from ledger import Ledger
    seen = []
    led = Ledger()
    c = Script([Msg("tool_use", sec("BRWF")), Msg("end_turn", Text("ok"))])
    loop(c, ledger=led, on_response=lambda t, m: seen.append(t.stop_reason)).run("q")
    assert seen == ["tool_use", "end_turn"] and len(led.calls) == 2


def test_consecutive_pauses_append_each_paused_turn():
    c = Script([Msg("pause_turn", Text("a")), Msg("pause_turn", Text("b")), Msg("end_turn", Text("done"))])
    run = loop(c).run("q")
    assert run.stop is StopReason.COMPLETED
    assert [m["role"] for m in c.requests[2]["messages"]] == ["user", "assistant", "assistant"]
    assert [m["content"][0]["text"] for m in c.requests[2]["messages"][1:]] == ["a", "b"]


def test_policy_skips_are_not_counted_as_errors():
    from claudekit.tool_exchange import ExchangePolicy
    many = [sec(cid, s) for cid in ["ALDR", "BRWF", "CBGE"] for s in ["revenue", "liquidity", "outlook"]]   # 9 calls
    c = Script([Msg("tool_use", *many), Msg("end_turn", Text("ok"))])
    run = AgentLoop(c, build_registry(), policy=ExchangePolicy(max_calls=2),
                    budget=Budget(max_consecutive_errors=3)).run("q")
    statuses = [s for _, _, s in run.turns[1].calls]
    assert statuses.count("skipped") == 7 and run.stop is StopReason.COMPLETED


def test_token_budget_checks_projected_size_of_real_results():
    big = [Use("get_full_filing", {"company_id": c}) for c in ("ALDR", "CBGE", "EMBR")]
    c = Script(lambda i, kw: Msg("end_turn", Text("PARTIAL: too big")) if kw.get("tool_choice", {}).get("type") == "none"
               else Msg("tool_use", *big))
    run = AgentLoop(c, build_registry(full_filing=True), budget=Budget(max_tokens=20_000)).run("q")
    assert run.stop is StopReason.TOKEN_BUDGET and run.wrapped_up
    sent = c.requests[-1]["messages"][-1]["content"]
    assert all(b["is_error"] and "not sent" in b["content"] for b in sent if b["type"] == "tool_result")
    assert len(json.dumps(sent)) < 5_000                     # the 30K-token results were never sent
    assert run.transcript.verify() == []
