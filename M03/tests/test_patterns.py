"""Offline tests for agentkit M03.1: ledger, filings, patterns, select_pattern."""
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import filings  # noqa: E402
from ledger import Ledger, SpendCapExceeded  # noqa: E402
from patterns import (LLM, Step, UseCase, chain, evaluate_optimize, orchestrate, parallel, route,  # noqa: E402
                      select_pattern, vote)


class _Blk:
    def __init__(self, t):
        self.type, self.text = "text", t


class _Msg:
    def __init__(self, t, model="claude-haiku-5-5", stop="end_turn", out=10):
        self.content, self.model, self.stop_reason = [_Blk(t)], model, stop
        self.usage = {"input_tokens": 1000, "output_tokens": out}


class FakeClient:
    def __init__(self, reply):
        self.messages, self.reply, self.requests = self, reply, []

    def create(self, **kw):
        self.requests.append(kw)
        return self.reply(kw) if callable(self.reply) else self.reply


# ---- ledger -------------------------------------------------------------------------------
def test_ledger_records_and_caps():
    led = Ledger(cap_usd=1.0)
    c = FakeClient(_Msg("hi"))
    led.call(c, pattern="p", label="x", model="claude-haiku-5-5", max_tokens=5, messages=[])
    assert len(led.calls) == 1 and led.calls[0].cost > 0 and led.by_pattern()["p"]["calls"] == 1
    big = Ledger(cap_usd=0.00001)
    with pytest.raises(SpendCapExceeded):
        big.call(c, pattern="p", model="claude-haiku-5-5", max_tokens=5, messages=[])


def test_ledger_span_measures_wall():
    led = Ledger()
    with led.span("w"):
        time.sleep(0.02)
    assert led.wall["w"] >= 0.02


# ---- LLM wrapper ----------------------------------------------------------------------------
def test_llm_json_sets_format_and_parses():
    c = FakeClient(_Msg('{"a": 1}'))
    llm = LLM(c, Ledger())
    assert llm.json("q", {"type": "object"}, pattern="p") == {"a": 1}
    oc = c.requests[0]["output_config"]
    assert oc["effort"] == "low" and oc["format"]["type"] == "json_schema"


def test_llm_json_rejects_truncation():
    llm = LLM(FakeClient(_Msg('{"a"', stop="max_tokens")), Ledger())
    with pytest.raises(ValueError):
        llm.json("q", {"type": "object"}, pattern="p")


# ---- filings ---------------------------------------------------------------------------------
def test_filings_data_and_gate():
    assert {c["id"] for c in filings.list_companies("Consumer Retail")} == {"BRWF", "DNMR", "FNWK"}
    assert "4,820" in filings.get_section("aldr", "REVENUE")
    with pytest.raises(KeyError):
        filings.get_section("ALDR", "dividends")
    assert filings.segment_check(4820, {"a": 3010, "b": 1210, "c": 600}) == []
    assert filings.segment_check(7400, {"g": 4100, "n": 2900})            # planted defect
    assert filings.search("Alder liquidity borrowings")[0][:2] == ("ALDR", "liquidity")


# ---- patterns --------------------------------------------------------------------------------
def test_chain_gate_stops_before_next_step():
    seen = []
    steps = [Step("extract", lambda v: v + 1, gate=lambda v: ["too big"] if v > 1 else []),
             Step("write", lambda v: seen.append(v) or v)]
    ok = chain(steps, 0)
    assert ok.ok and ok.output == 1 and seen == [1]
    bad = chain(steps, 5)
    assert not bad.ok and bad.stopped_at == "extract" and bad.issues == ["too big"] and seen == [1]


def test_route_and_fallback():
    h = {"a": lambda x: "A" + x}
    assert route("1", lambda x: "a", h).output == "A1"
    r = route("1", lambda x: "zzz", h, fallback=lambda x: "F")
    assert r.fallback_used and r.output == "F"
    with pytest.raises(KeyError):
        route("1", lambda x: "zzz", h)


def test_parallel_reports_errors_and_runs_concurrently():
    def slow(v):
        time.sleep(0.2)
        return v

    def boom():
        raise RuntimeError("x")
    r = parallel({"a": lambda: slow(1), "b": lambda: slow(2), "c": boom})
    assert r.results == {"a": 1, "b": 2} and "c" in r.errors and r.wall_s < 0.39


def test_vote_majority_and_agreement():
    seq = iter(["yes", "no", "yes"])
    v = vote(lambda: next(seq), n=3, max_workers=1)
    assert v.winner == "yes" and abs(v.agreement - 2 / 3) < 1e-9


def test_orchestrate_caps_and_passes_failures():
    def work(t):
        if t == "bad":
            raise ValueError("no data")
        return t.upper()
    run = orchestrate(lambda: ["a", "bad", "c", "d"], work, lambda tasks, res, err: (sorted(res), sorted(err)), max_tasks=3)
    assert run.truncated and run.plan == ["a", "bad", "c"]
    assert run.output == (["a", "c"], ["bad"])


def test_evaluate_optimize_stops_on_pass_or_cap():
    drafts = iter([1, 2, 3, 4])
    seen = []
    r = evaluate_optimize(lambda prev, fb: seen.append((prev, fb)) or next(drafts), lambda d: (d >= 2, f"need >=2, got {d}"))
    assert seen == [(None, None), (1, "need >=2, got 1")]
    assert r.passed and r.rounds == 2 and r.draft == 2
    r2 = evaluate_optimize(lambda prev, fb: 0, lambda d: (False, "never"), max_rounds=3)
    assert not r2.passed and r2.rounds == 3 and len(r2.history) == 3


# ---- selection -------------------------------------------------------------------------------
def test_select_pattern_rules():
    one = select_pattern(UseCase("lookup", multi_step=False, path_predictable=True))
    assert one.family == "augmented_llm"
    rt = select_pattern(UseCase("desk", multi_step=True, path_predictable=True, input_categories=4))
    assert rt.pattern == "routing" and "control flow" in rt.boundary["code"]
    vt = select_pattern(UseCase("gc", multi_step=True, path_predictable=True, needs_consensus=True))
    assert "voting" in vt.pattern
    ow = select_pattern(UseCase("sector", multi_step=True, path_predictable=False, independent_subtasks=True,
                                subtasks_known_in_advance=False, governance="high"))
    assert ow.pattern == "orchestrator-workers" and ow.family == "workflow"
    ag = select_pattern(UseCase("investigate", multi_step=True, path_predictable=False, governance="high",
                                irreversible_actions=True, reuse_across_teams=True))
    assert ag.family == "agentic" and "human" in ag.boundary
    assert {"Skills-based packaging", "human approval gate on irreversible actions"} <= set(ag.overlays)
