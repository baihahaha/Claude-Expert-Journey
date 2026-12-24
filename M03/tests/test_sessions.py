"""Offline tests for sessions (M03.5): store/fork, resume, recover, checkpoints, manifest + idempotency, envelopes."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import orchestration as o  # noqa: E402
import sessions as S  # noqa: E402
from agent_loop import AgentLoop, StopReason  # noqa: E402
from claudekit.tool_exchange import check_protocol  # noqa: E402
from filing_tools import build_registry  # noqa: E402
from test_agent_loop import Msg, Script, Text, Use, sec  # noqa: E402


def done_run(client):
    return AgentLoop(client, build_registry()).run("FNWK liquidity?")


def test_store_roundtrip_and_fork(tmp_path):
    st = S.SessionStore(tmp_path)
    run = done_run(Script([Msg("tool_use", sec("FNWK")), Msg("end_turn", Text("undrawn"))]))
    sid = st.save(run, label="review")
    back = st.load(sid)
    assert back.transcript.messages == run.transcript.messages and back.stop is StopReason.COMPLETED
    f = st.fork(sid, label="what-if")
    assert st.meta(f)["parent"] == sid and len(st.lineage(f)) == 2
    assert st.load(f).transcript.messages == run.transcript.messages


def test_resume_resends_history_with_new_counters(tmp_path):
    st = S.SessionStore(tmp_path)
    sid = st.save(done_run(Script([Msg("tool_use", sec("FNWK")), Msg("end_turn", Text("undrawn"))])))
    c = Script([Msg("end_turn", Text("still undrawn"))])
    r = S.resume(AgentLoop(c, build_registry()), st.load(sid), "Still undrawn?")
    sent = c.requests[0]["messages"]
    assert len(sent) == 5 and sent[-1] == {"role": "user", "content": "Still undrawn?"}
    assert r.stop is StopReason.COMPLETED and len(r.turns) == 1 and len(r.executed) == 1   # provenance carried


def test_recover_answers_pending_calls_reads_vs_writes(tmp_path):
    st = S.SessionStore(tmp_path)
    c = Script([Msg("tool_use", sec("FNWK"), Use("add_to_watchlist", {"company_id": "FNWK", "level": "watch", "rationale": "r"}))])
    loop = S.CheckpointLoop(c, build_registry(), store=st, sid="s1", crash_on_round=1)
    with pytest.raises(S.SimulatedCrash):
        loop.run("q")
    run = st.load("s1")
    assert len(run.transcript.pending_tool_use_ids) == 2
    S.recover(run, write_tools={"add_to_watchlist"})
    res = run.transcript.messages[-1]["content"]
    assert res[0]["content"] == S.INTERRUPTED and res[1]["content"] == S.UNKNOWN_EFFECT
    assert check_protocol(run.transcript.messages) == []


def test_checkpoint_crash_then_resume_completes(tmp_path):
    st = S.SessionStore(tmp_path)
    with pytest.raises(S.SimulatedCrash):
        S.CheckpointLoop(Script([Msg("tool_use", sec("FNWK"))]), build_registry(), store=st, sid="s",
                         crash_on_round=1).run("q")
    c = Script([Msg("tool_use", sec("FNWK")), Msg("end_turn", Text("undrawn"))])
    r = S.resume(AgentLoop(c, build_registry()), st.load("s"))
    assert r.stop is StopReason.COMPLETED and r.state.extra["repaired"]
    assert c.requests[0]["messages"][-1]["content"][0]["is_error"]          # the interrupted call, answered
    assert check_protocol(r.transcript.messages) == []


def test_manifest_restart_skips_done_and_effects_are_idempotent(tmp_path):
    effects, calls = S.EffectStore(tmp_path / "fx.json"), []

    def work(t, m, crash_at="B"):
        calls.append(t)
        key = m.key(t, "file")
        m.set(t, effect_intent=key)
        effects.apply(key, lambda: f"filed {t}")
        if t == crash_at and m.data["restarts"] == 0:
            raise S.SimulatedCrash("killed")
        return f"ok {t}"

    m = S.Manifest(tmp_path / "m.json", ["A", "B", "C"])
    with pytest.raises(S.SimulatedCrash):
        S.run_manifest(m, work)
    assert [r["state"] for r in m.table()] == ["done", "running", "pending"]
    m2 = S.Manifest(tmp_path / "m.json")                                      # the "restarted process"
    stats = S.run_manifest(m2, work)
    assert stats["skipped"] == ["A"] and stats["ran"] == ["B", "C"] and m2.data["restarts"] == 1
    assert calls == ["A", "B", "B", "C"] and len(S.EffectStore(tmp_path / "fx.json").effects) == 3   # B filed once


def test_manifest_failure_is_recorded_and_run_continues(tmp_path):
    def work(t, m):
        if t == "B":
            raise TimeoutError("subagent timed out")
        return t
    m = S.Manifest(tmp_path / "m.json", ["A", "B", "C"])
    S.run_manifest(m, work)
    assert [r["state"] for r in m.table()] == ["done", "failed", "done"] and m.task("B")["error"]["type"] == "TimeoutError"


def test_outcome_from_subresult_maps_failure_and_coverage():
    b = o.make_brief("EMBR", ["liquidity"])
    c = Script([Msg("tool_use", Use("get_section", {"company_id": "EMBR", "section": "liquidity"})),
                Msg("tool_use", Use("get_section", {"company_id": "EMBR", "section": "liquidity"})),
                Msg("end_turn", Text("could not read"))])
    sub = o.run_subagent(c, b, registry_factory=o.flaky_registry({"EMBR": 9}))
    out = S.outcome_from_subresult(sub)
    assert out.status == "failed" and out.failure_type == "tool_unavailable" and out.retryable
    assert "filing/liquidity" in out.missing and "FAILED" in out.coverage_line()
