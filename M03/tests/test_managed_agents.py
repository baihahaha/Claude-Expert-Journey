"""Offline tests for managed_agents (M03.7): tool definitions, least-privilege toolset, idempotent setup,
the client event loop (allow / ask / deny / echo / budget / dedupe), and cost accounting. No network."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import filing_tools  # noqa: E402
import managed_agents as M  # noqa: E402


# --------------------------------------------------------------------------- fakes

class Obj(NS):
    def to_dict(self):
        return {k: (v.to_dict() if isinstance(v, Obj) else v) for k, v in vars(self).items()}


def ev(type_, id_, **kw):
    kw.setdefault("processed_at", "2026-12-22T00:00:00Z")
    return Obj(type=type_, id=id_, **kw)


class FakeEvents:
    """Plays a scripted stream. `script` maps a sent event type to the events the server emits next."""

    def __init__(self, first, react):
        self.log, self.sent, self.react, self.queue = [], [], react, list(first)

    def list(self, session_id, **_):
        return list(self.log)

    def send(self, session_id, events):
        for e in events:
            self.sent.append(e)
            echo = ev(e["type"], f"echo{len(self.sent)}", **{k: v for k, v in e.items() if k != "type"})
            self.queue.append(echo)
            self.queue.extend(self.react(e))

    def stream(self, session_id):
        fake = self

        class S:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def __iter__(self):
                while fake.queue:
                    e = fake.queue.pop(0)
                    fake.log.append(e)
                    yield e
        return S()


class FakeClient:
    def __init__(self, events):
        self.beta = NS(sessions=NS(events=events))

    def with_options(self, **_):
        return self


def idle(id_, kind, ids=()):
    return ev("session.status_idle", id_, stop_reason=Obj(type=kind, event_ids=list(ids)))


def call_ev(id_, name, inp, perm, policy="always_allow"):
    return ev("agent.custom_tool_use", id_, name=name, input=inp, evaluated_permission=perm,
              evaluation=Obj(type=policy))


def text_ev(id_, text):
    return ev("agent.message", id_, content=[NS(type="text", text=text)])


# --------------------------------------------------------------------------- tests

def test_custom_tools_carry_policies_and_registry_schema():
    tools = M.project_a_tools(write_policy="always_ask")
    by = {t["name"]: t for t in tools}
    assert set(by) == {"list_companies", "get_section", "get_trading_update", M.WRITE_TOOL}
    assert all(t["type"] == "custom" and t["input_schema"]["type"] == "object" for t in tools)
    assert by[M.WRITE_TOOL]["permission_policy"] == {"type": "always_ask"}
    assert by["get_section"]["permission_policy"] == {"type": "always_allow"}


def test_agent_toolset_is_off_by_default_and_web_stays_off():
    ts = M.agent_toolset(("write", "web_search"))
    assert ts["default_config"]["enabled"] is False
    on = {c["name"] for c in ts["configs"] if c["enabled"]}
    assert on == {"write"}
    assert {"web_fetch", "web_search"} <= {c["name"] for c in ts["configs"] if not c["enabled"]}


def test_execute_validates_dates_and_reports_errors():
    reg = M.project_registry()
    text, err = M.execute(reg, "get_section", {"company_id": "BRWF", "section": "liquidity"})
    assert not err and text.startswith("[FY2025 filing, period end 2025-12-31]")
    assert M.execute(reg, "get_section", {"company_id": "BRWF", "section": "nope"})[1]
    assert M.execute(reg, "no_such_tool", {})[1]
    filing_tools.reset_actions()
    M.execute(reg, M.WRITE_TOOL, {"company_id": "BRWF", "new_limit_m": 150, "rationale": "r"})
    assert filing_tools.ACTIONS[-1]["action"] == "credit_limit"


def test_ensure_resources_is_idempotent_and_updates_on_drift(tmp_path):
    made = {"env": 0, "agent": 0, "update": 0}
    stored = {}

    def a_create(**cfg):
        made["agent"] += 1
        stored.update(cfg, id="agent_1", version=1)
        return Obj(**stored)

    def a_update(agent_id, version, **cfg):
        made["update"] += 1
        stored.update(cfg, version=version + 1)
        return Obj(**stored)

    client = NS(beta=NS(
        environments=NS(create=lambda **k: (made.__setitem__("env", made["env"] + 1), Obj(id="env_1"))[1]),
        agents=NS(create=a_create, update=a_update, retrieve=lambda i: Obj(**{**stored, "model": {
            "id": stored["model"]["id"], "effort": {"type": stored["model"]["effort"]}, "speed": "standard"}}))))
    sf = tmp_path / "state.json"
    r1 = M.ensure_resources(client, state_file=sf)
    r2 = M.ensure_resources(client, state_file=sf)
    assert (r1.created, r2.created, made) == (["environment", "agent v1"], [], {"env": 1, "agent": 1, "update": 0})
    r3 = M.ensure_resources(client, M.agent_config(system="changed"), state_file=sf)
    assert r3.agent_version == 2 and made["update"] == 1 and json.loads(sf.read_text())["agent_version"] == 2


def test_run_turn_allow_runs_ask_denies_and_server_deny_never_runs():
    filing_tools.reset_actions()
    first = [ev("session.status_running", "r0")]

    def react(e):
        if e["type"] == "user.message":
            return [call_ev("c1", "get_section", {"company_id": "BRWF", "section": "liquidity"}, "allow"),
                    call_ev("c2", M.WRITE_TOOL, {"company_id": "BRWF", "new_limit_m": 1, "rationale": "x"}, "ask",
                            "always_ask"),
                    call_ev("c3", M.WRITE_TOOL, {"company_id": "BRWF", "new_limit_m": 0, "rationale": "y"}, "deny",
                            "auto"),
                    idle("i1", "requires_action", ["c1", "c2"])]
        if e["type"] == "user.tool_confirmation":
            return [text_ev("m1", "done"), idle("i2", "end_turn")]
        return []

    events = FakeEvents(first, react)
    t = M.run_turn(FakeClient(events), "s1", "q")
    assert t.status == "end_turn" and t.text == "done"
    assert [c.decision for c in t.calls] == ["ran", "denied_by_client", "denied_by_server"]
    assert filing_tools.ACTIONS == []                        # neither write ran
    conf = [e for e in events.sent if e["type"] == "user.tool_confirmation"]
    assert conf == [{"type": "user.tool_confirmation", "tool_use_id": "c2", "result": "deny",
                     "deny_message": M.deny_all(None)[1]}]
    results = [e for e in events.sent if e["type"] == "user.custom_tool_result"]
    assert [r["custom_tool_use_id"] for r in results] == ["c1"]


def test_run_turn_approved_call_runs_after_echo_once():
    filing_tools.reset_actions()

    def react(e):
        if e["type"] == "user.message":
            c = call_ev("c9", M.WRITE_TOOL, {"company_id": "BRWF", "new_limit_m": 40, "rationale": "x"}, "ask",
                        "always_ask")
            return [c, c, idle("i1", "requires_action", ["c9"])]          # duplicate delivery
        if e["type"] == "user.custom_tool_result":
            return [idle("i2", "end_turn")]
        return []

    approve = M.approve_if(lambda name, inp: inp["new_limit_m"] <= 50)
    t = M.run_turn(FakeClient(FakeEvents([], react)), "s1", "q", approve=approve)
    assert t.status == "end_turn" and [c.decision for c in t.calls] == ["approved+ran"]
    assert len(filing_tools.ACTIONS) == 1


def test_run_turn_stops_on_budget_and_follow_without_send():
    events = FakeEvents([], lambda e: [ev("session.usage", "u1"), idle("i1", "budget_reached")]
                        if e["type"] == "user.message" else [])
    t = M.run_turn(FakeClient(events), "s1", "q")
    assert t.status == "budget_reached"
    events.queue += [text_ev("m2", "resumed"), idle("i2", "end_turn")]
    t2 = M.run_turn(FakeClient(events), "s1", None)
    assert t2.status == "end_turn" and t2.text == "resumed" and len(events.sent) == 1


def test_usage_cost_and_custody():
    u = {"input_tokens": 1_000_000, "output_tokens": 0, "cache_read_input_tokens": 1_000_000,
         "cache_creation": {"ephemeral_5m_input_tokens": 1_000_000}, "active_seconds": 3600}
    assert abs(M.usage_cost(u) - (0.10 + 0.01 + 0.125 + 0.08)) < 1e-9
    zdr = {r["deployment"]: r["ZDR"] for r in M.CUSTODY}
    assert [k for k, v in zdr.items() if v != "not eligible"] == ["Self-hosted Claude Managed Agents (whole service)"]


def test_review_config_flags_the_classic_misconfigurations():
    assert M.review_config(M.agent_config(tools=M.project_a_tools() + [M.agent_toolset(("write",))]),
                           {"config": M.ENV_CONFIG}) == []
    bad = {"name": "x", "model": "claude-haiku-5-5", "system": "Use api_key=sk-ant-123 for the feed.",
           "tools": [{"type": "agent_toolset_20260401"}, *M.project_a_tools(write_policy="auto")]}
    found = M.review_config(bad, {"config": {"type": "cloud", "networking": {"type": "unrestricted"}}})
    joined = " | ".join(found)
    for needle in ("on by default", "web_search", "web_fetch", "bash with unrestricted", M.WRITE_TOOL,
                   "credential", "environment: unrestricted"):
        assert needle in joined, needle
