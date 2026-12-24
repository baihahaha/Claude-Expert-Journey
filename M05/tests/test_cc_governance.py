import json
import subprocess

from codekit import cc_governance as g
from codekit.cc_ci import JsonRun
from codekit.cc_headless import make_repo


def test_trailers_and_declaration():
    m = "fix(token_budget): drop x1000\n\nBody line.\n\nCo-Authored-By: Claude Haiku 5.5 <noreply@anthropic.com>"
    t = g.trailers(m)
    assert t["Co-Authored-By"] == ["Claude Haiku 5.5 <noreply@anthropic.com>"] and g.ai_declared(t)
    t2 = g.trailers("fix: x\n\n" + g.CUSTOM_ATTRIBUTION)
    assert t2["AI-Assisted"] == ["yes"] and g.ai_declared(t2)
    assert g.trailers("fix: x\n\njust prose here") == {} and not g.ai_declared({})


def test_provenance_notes_and_audit(tmp_path):
    repo = make_repo(tmp_path)
    (repo / "CHANGELOG.md").write_text("x\n")
    g._git(repo, "commit", "-qam", "chore: ai edit\n\nAI-Assisted: yes")
    run = JsonRun({"session_id": "s-1", "modelUsage": {"claude-haiku-5-5": {}}, "total_cost_usd": 0.01,
                   "num_turns": 4}, 0, "", 1.0)
    rows = g.audit_history(repo)
    assert rows[0]["ai"] and rows[0]["gap"] and not rows[1]["ai"]
    g.stamp_provenance(repo, "HEAD", run, reviewer="lee")
    assert g.provenance(repo)["model"] == "claude-haiku-5-5"
    assert not g.audit_history(repo)[0]["gap"]


def test_merge_policy():
    ok = {"author": "dana", "ai_assisted": True, "ai_declared": True, "files": ["claudekit/token_budget.py"],
          "checks": {c: "pass" for c in g.REQUIRED_CHECKS}, "approvals": [{"user": "lee", "kind": "human"}]}
    assert g.merge_decision(ok) == []
    bot = {**ok, "approvals": [{"user": "claude[bot]", "kind": "bot"}, {"user": "dana", "kind": "human"}]}
    assert any("human approval" in w for w in g.merge_decision(bot))
    assert any("still_open" in w for w in g.merge_decision({**ok, "open_blockers": 1}))
    assert any("CODEOWNERS" in w for w in g.merge_decision({**ok, "files": [".github/workflows/ci.yml"]}))
    assert any("declaration" in w for w in g.merge_decision({**ok, "ai_declared": False}))


def test_security_scoring_sarif_and_review_md():
    fs = [{"id": "S1", "file": "claudekit/ledger_export.py", "line": 4, "cwe": "CWE-798", "severity": "high",
           "title": "Hardcoded warehouse token", "fix": "read from a secret store"},
          {"id": "S2", "file": "claudekit/ledger_export.py", "line": 8, "cwe": "CWE-89", "severity": "high",
           "title": "SQL injection", "fix": "parameterise"}]
    assert g.score_security(fs) == {"found": ["secret", "sqli"], "missed": ["cmdi"], "other": 0, "duplicates": 0}
    s = g.to_sarif(fs)
    assert s["version"] == "2.1.0" and s["runs"][0]["results"][1]["level"] == "error"
    assert g.security_gate(fs) and not g.security_gate([])
    assert g.lint_review_md(g.REVIEW_MD) == []
    assert "no nit cap" in g.lint_review_md("## Important\n## Do not report\n## Always check\n")


def test_scorecard():
    prs = [{"ai": True, "merged": True, "failed": False, "cost": 0.4, "review_h": 2},
           {"ai": True, "merged": True, "failed": True, "cost": 0.6, "review_h": 5},
           {"ai": False, "merged": True, "failed": False, "cost": 0, "review_h": 3}]
    s = g.scorecard(prs)
    assert s["ai"]["change_failure_rate"] == 0.5 and s["ai"]["cost_per_merged_pr"] == 0.5
    assert s["human"]["cost_per_merged_pr"] is None
