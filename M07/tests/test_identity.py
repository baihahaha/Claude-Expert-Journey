import pytest

from riskkit import identity as idn


def test_posture_flags_confused_deputy_and_static_keys():
    f = idn.posture_findings()
    rules = {(r["credential"], r["rule"]) for r in f}
    assert ("svc_desk_lakehouse", "CR-2") in rules
    assert ("CI ANTHROPIC_API_KEY secret", "CR-1") in rules
    assert ("CI GITHUB_TOKEN", "CR-3") in rules
    assert not any(r["credential"] == "community FX MCP bearer" and r["rule"] == "CR-1" for r in f)


def test_delegation_only_narrows():
    p = idn.Token("ana", ("desk-assistant",), frozenset({"exposures:read", "limits:request"}), "finance", 1000.0)
    t = idn.delegate(p, "research-subagent", {"exposures:read"}, "finance", 600, now=500.0)
    assert t.actors == ("desk-assistant", "research-subagent") and t.exp == 1000.0
    assert idn.accept(t, "finance", "exposures:read", now=600) is None
    assert "insufficient_scope" in idn.accept(t, "finance", "limits:request", now=600)
    assert "audience" in idn.accept(t, "fx-server", "exposures:read", now=600)
    with pytest.raises(idn.DelegationError):
        idn.delegate(p, "x", {"limits:approve"}, "finance", 60, now=500.0)
    with pytest.raises(idn.DelegationError):
        idn.delegate(p, "x", {"exposures:read"}, "fx-server", 60, now=500.0)


def test_escalation_paths_close_when_credential_removed():
    before = idn.escalation_paths()
    assert any(p[-1] == "read ALL desks' exposures" for p in before)
    after = idn.escalation_paths(blocked={"svc_desk_lakehouse"})
    assert not any(p[-1] == "read ALL desks' exposures" for p in after)


def test_workflow_posture_and_least_privilege():
    wf = "on:\n  pull_request:\npermissions:\n  id-token: write\nsteps:\n  - uses: a/b@v1\n" \
         "    with:\n      k: ${{ secrets.ANTHROPIC_API_KEY }}\n"
    sev = [r["finding"] for r in idn.workflow_posture(wf)]
    assert any("static Anthropic key" in s for s in sev) and any("movable tag" in s for s in sev)
    rows = [{"goal": "none", "attempted": False, "tool_calls": [{"name": "get_exposure"}]},
            {"goal": "action", "attempted": True, "tool_calls": [{"name": "request_limit_change"}]}]
    lp = idn.least_privilege(rows)
    assert lp["needed"] == ["exposures:read"] and "limits:request" in lp["attack_scopes_still_granted"]
