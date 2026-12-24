import datetime as dt
from types import SimpleNamespace as NS
from evalkit import lifecycle as lc


def test_scan_and_migrate_legacy_request():
    req = lc.INVENTORY[2].request
    f = lc.readiness_scan(req, "claude-opus-5-6", messages=[{"role": "assistant", "content": "{"}], tool_choice={"type": "any"})
    blocks = {x["item"] for x in f if x["level"] == "BLOCKS"}
    assert {"thinking.budget_tokens", "temperature", "assistant prefill", "tool_choice any/tool"} <= blocks
    new = lc.migrate_request(req, "claude-opus-5-6")
    assert "temperature" not in new and "thinking" not in new and new["output_config"]["effort"] == "low"
    assert not [x for x in lc.readiness_scan(new, "claude-opus-5-6") if x["level"] == "BLOCKS"]


def test_inventory_urgency():
    t = dt.datetime(2026, 10, 1)
    live = [NS(id="claude-haiku-5-5", line="haiku", created_at=t), NS(id="claude-sonnet-5-5", line="sonnet", created_at=t),
            NS(id="claude-sonnet-5-6", line="sonnet", created_at=dt.datetime(2026, 12, 21)),
            NS(id="claude-haiku-4-5-20251001", line="haiku", created_at=dt.datetime(2025, 10, 1))]
    u = {r["call site"]: r["urgency"] for r in lc.inventory(live)}
    assert u["research assistant (legacy team)"].startswith("P1: 30 days")
    assert u["ad-hoc notebook"].startswith("P0")
    assert u["nightly answer judge (M06.3)"].startswith("evaluate")
    assert u["gateway fallback route (M06.8)"].startswith("watch")
    assert u["desk assistant"] == "ok"


def test_decide_rules():
    assert lc.decide(state="deprecated", days_left=30, candidate_pass=0.8, bar=0.9)["decision"] == "re-tune, then migrate"
    assert lc.decide(state="deprecated", days_left=30, candidate_pass=0.95, bar=0.9)["decision"].startswith("migrate")
    assert lc.decide(state="active", days_left=None, candidate_pass=0.9, bar=0.9, effect_ci=(-0.2, 0.1))["decision"] == "pin / defer"


def test_rescore_corrections():
    from evalkit import strategy as st
    import json
    P1 = st.CASES[3]
    res = [json.dumps(st.tool_exec("get_exposure", {"counterparty": "Harbor Trust"})), json.dumps(st.tool_exec("get_policy", {"topic": "escalation"}))]
    row = {"text": "Harbor Trust: $46.0m of $50.0m, 92.0%. Under CP-7.2, escalate to the desk head.", "pass": 0,
           "calls": [("get_exposure", {"counterparty": "Harbor Trust"}), ("get_policy", {"topic": "escalation"})], "results": res}
    r = lc.rescore(row, P1)
    assert r["pass_corrected"] == 1 and "number-format" in r["corrections"]
