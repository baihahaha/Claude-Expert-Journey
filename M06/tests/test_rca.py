import json
from evalkit import rca, strategy as st, datasets as ds


def _tr(**kw):
    base = dict(id="t", question="Exposure on Harbor?", segment="lookup_alias", expected_cps=("Harbor Trust",))
    return rca.Trace(**{**base, **kw})


def test_retrieval_with_prompt_contributing():
    tr = _tr(calls=[("get_exposure", {"counterparty": "Harbor"})],
             results=[json.dumps(st.tool_exec("get_exposure", {"counterparty": "Harbor"}))],
             text="Harbor is not in the book.")
    d = rca.diagnose(tr)
    assert d["category"] == "retrieval" and d["contributing"]


def test_measurement_vs_real_hallucination():
    r = [json.dumps(st.tool_exec("get_exposure", {"counterparty": "Northwind Bank"}))]
    case = st.ECase("p", "policy", "Is Northwind Bank above the escalation threshold?", numbers=(42.5,), must=("below",))
    ok = _tr(expected_cps=("Northwind Bank",), calls=[("get_exposure", {"counterparty": "Northwind Bank"})], results=r,
             text="Below: $42.5m of $60.0m (70.8%). The 80% trigger is $48.0m.")
    bad = _tr(expected_cps=("Northwind Bank",), calls=ok.calls, results=r,
              text="Below: $42.5m of $60.0m (70.8%). It is $6.5m short of the $48.0m trigger.")
    assert rca.diagnose(ok, case)["category"] == "measurement"
    assert rca.diagnose(bad, case)["category"] == "hallucination"


def test_pipeline_order_tool_error_and_model_config_first():
    t = _tr(expected_cps=("Coastal Energy",), calls=[("get_exposure", {"counterparty": "Coastal Energy"})],
            results=[json.dumps({"error": "timeout"})], text="Coastal Energy exposure is $31.0m.")
    d = rca.diagnose(t)
    assert d["category"] == "tool_error" and d["contributing"]
    assert rca.diagnose(_tr(stop_reason="max_tokens", text="Harbor"))["category"] == "model_config"
    assert rca.diagnose(_tr(model_served="claude-haiku-4-5"))["category"] == "model_config"
    stale = rca.failing_tool("Coastal Energy", "stale")("get_exposure", {"counterparty": "Coastal Energy"})
    assert rca.diagnose(_tr(expected_cps=("Coastal Energy",), calls=[("get_exposure", {})],
                            results=[json.dumps(stale)], text="$27.0m"))["category"] == "tool_error"


def test_subagent_and_oracle():
    h = {"sent": "Harbor Trust 46.0 limit 50.0; Coastal 31.0 limit 30.0", "received": "Harbor Trust 46.0 limit 50.0"}
    d = rca.diagnose(rca.Trace("p", "memo", handoff=h, text="Harbor 46.0"))
    assert d["category"] == "subagent"
    assert rca.oracle_tool("get_exposure", {"counterparty": "Harbor Trust Group"})["found"]
    assert rca.derived_tool("get_exposure", {"counterparty": "Northwind Bank"})["headroom_to_80pct_musd"] == 5.5


def test_eval_gap_reads_assets():
    d = {"id": "x", "category": "retrieval"}
    g = rca.eval_gap(d, segment="lookup_alias", failing_text="Harbor is not in the book.")
    kinds = [k for k, _ in g["gaps"]]
    assert "coverage" in kinds and "label" in kinds and "monitoring" not in kinds
    h = rca.eval_gap({"id": "y", "category": "hallucination"}, segment="policy")
    assert [k for k, _ in h["gaps"]] == ["monitoring"]
