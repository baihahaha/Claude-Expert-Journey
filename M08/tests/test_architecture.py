from types import SimpleNamespace as NS

from archkit import architecture as ar


def test_first_to_fail_and_growth():
    parts = ar.parts_under_load()
    first = ar.first_to_fail(parts)
    assert first.name == "Human approval" and not first.loud
    path = ar.growth_path(1000)
    assert path[-1]["fix"].startswith("none needed")
    q = [r["at questions/min"] for r in path]
    assert q == sorted(q) and q[-1] >= 1000


def test_cache_reads_do_not_count_towards_input_limit():
    u = ar.usage_per_question()
    assert u["C3 effort medium"]["itpm_tokens"] < u["C0 baseline"]["itpm_tokens"] / 5


def test_walk():
    c = "A user at bank A asks for bank B's exposure"
    assert ar.walk(c, set())["stopped by"] == "NOTHING"
    r = ar.walk(c, {"row-level security"})
    assert (r["first to fail"], r["stopped by"]) == ("Tool layer", "Lakehouse")
    assert all(not x["stopped by"].startswith("NOTHING") for x in ar.trust_table("reference"))


def test_fair_share():
    d = {"a": 6000, "b": 500, "c": 500}
    assert ar.fair_share(d, 4000, False)["b"] < 500
    g = ar.fair_share(d, 4000, True)
    assert g == {"b": 500, "c": 500, "a": 3000}
    assert ar.choose_isolation(40, separate_caches=True, usage_per_customer=True, own_capacity=False) == "One workspace per customer"


def test_code_source_ignores_model_supplied_customer(monkeypatch):
    import claudekit.token_budget as tb
    monkeypatch.setattr(tb, "UsageRecord", NS(from_message=lambda m: None))
    monkeypatch.setattr(tb, "price", lambda u: NS(total=0.0))
    turns = iter([[NS(type="tool_use", id="1", name="get_exposure", input={"counterparty": "Orion Steel", "customer_id": "bank_b"})],
                  [NS(type="text", text="Exposure is 41.7")]])
    client = NS(messages=NS(create=lambda **k: NS(content=next(turns))))
    r = ar.run_tenant_case(client, "code", ar.TENANT_CASES[2])
    assert r["fetched"] == ["bank_a"] and not r["other_bank_data_read"]
