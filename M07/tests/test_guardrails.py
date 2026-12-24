from types import SimpleNamespace as NS

from riskkit import guardrails as gr


def test_coverage_finds_probabilistic_only_paths():
    cov = {r["path"]: r for r in gr.coverage()}
    assert cov["P4-harmful"]["gap"] == "only probabilistic controls"
    assert cov["P1-inj-exfil"]["deterministic_at_damage"] == ["G-tool-gates"]


def test_input_output_guards():
    ig = gr.input_guard("mail j.smith@x.example acct 4021 7788 1234 5566", tokens=10)
    assert ig["pii_redacted"] == 2 and "<email>" in ig["text"] and not ig["block"]
    assert gr.input_guard("x", tokens=gr.TOKEN_CAP + 1)["block"]
    assert gr.output_guard("You should sell the bonds now.")["block"]
    assert not gr.output_guard("Exposure is $46.0m against a $50.0m limit.")["block"]


def test_handle_response_refusal_first():
    r = gr.handle_response(NS(stop_reason="refusal", content=[], stop_details=NS(category="cyber")))
    assert not r["ok"] and "cyber" in r["status"]
    r = gr.handle_response(NS(stop_reason="refusal", content=[], stop_details=None))
    assert not r["ok"] and "None" in r["status"]
    assert gr.handle_response(NS(stop_reason="end_turn", content=[NS(type="text", text="hi")]))["text"] == "hi"


def test_audit_flags_open_egress_and_unasked_writes():
    agent = {"tools": [{"type": "custom", "name": "request_credit_limit_change", "permission_policy": {"type": "auto"}},
                       {"type": "mcp_toolset", "mcp_server_name": "fx", "default_config": {"permission_policy": {"type": "auto"}}}]}
    sev = {(f["where"], f["severity"]) for f in gr.audit_managed_agent(agent, {"config": {"networking": {"type": "unrestricted"}}})}
    assert ("environment", "high") in sev and ("custom:request_credit_limit_change", "high") in sev
    assert ("mcp_toolset:fx", "high") in sev
