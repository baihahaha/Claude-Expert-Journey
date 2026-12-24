from evalkit import resilience as rs


class Clock:
    def __init__(self): self.t = 0.0
    def __call__(self): return self.t


def test_breaker_cycle():
    c = Clock(); b = rs.CircuitBreaker("p", window=4, min_calls=4, threshold=0.5, cooldown_s=10, clock=c)
    for ok in (True, False, False, True):
        assert b.allow(); b.record(ok)
    assert b.state == "open" and not b.allow()
    c.t = 11; assert b.allow() and b.state == "half_open" and not b.allow()   # one probe only
    b.record(True); assert b.state == "closed"


def test_retry_budget_caps_retries():
    c = Clock(); bud = rs.RetryBudget(ratio=0.1, floor=1, clock=c)
    for _ in range(20): bud.on_request()
    assert sum(bud.try_retry() for _ in range(10)) == 3      # floor 1 + 10% of 20


def test_degraded_levels():
    a = rs.template_answer("How much room do we have on NWB?")
    assert "Northwind Bank" in a and "42.5" in a
    assert rs.template_answer("Compare Harbor Trust and Coastal Energy") is None
    pc = rs.PolicyCache(); pc.put("What does policy CP-7.3 say?", "Breach: freeze."); pc.put("Harbor Trust exposure?", "46")
    assert pc.get("What does policy CP-7.3 say?") and pc.get("Harbor Trust exposure?") is None


def test_router_fails_over_and_slo(monkeypatch):
    calls = []
    def fake_llm(client, model, q, **kw):
        calls.append(model)
        if client == "down":
            from claudekit.testing import error_response, fake_client
            fake_client(lambda r: error_response(529, "overloaded_error")).messages.create(
                model="m", max_tokens=1, messages=[{"role": "user", "content": "x"}])
        return "ok", 0.001
    monkeypatch.setattr(rs, "llm_answer", fake_llm)
    r = rs.Router([rs.Route("p", "down", "haiku", 0), rs.Route("f", "up", "sonnet", 1),
                   rs.Route("old", "up", "old", 1, eval_pass=0.5)])
    o = r.ask("Exposure on Harbor?")
    assert o.level == 1 and r.excluded == ["old"] and ("p", "overloaded") in o.attempts
    rep = rs.slo_report([{"level": 0, "latency_s": 1}] * 99 + [{"level": 4, "latency_s": 1}])
    assert rep[0]["actual"] == 0.99 and not rep[0]["met"] and rep[0]["error_budget_used"] == 2.0


def test_simulation_orders():
    s = {k: rs.simulate(k) for k in ("naive", "budget", "breaker", "degrade")}
    assert s["naive"]["primary_load_x"] > 2 * s["budget"]["primary_load_x"]
    assert s["degrade"]["availability"] > s["breaker"]["availability"] > s["budget"]["availability"]
