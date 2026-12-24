from codekit.cc_ci import (REVIEW_WORKFLOW, JsonRun, classify_finding, diff, gate, lint_workflow, make_pr,
                           mutation_score)
from codekit.cc_headless import make_repo


def test_gate():
    ok = JsonRun({"subtype": "success", "is_error": False, "structured_output": {"findings": [], "verdict": "approve"}},
                 0, "", 1.0)
    assert gate(ok) == []
    bad = JsonRun({"subtype": "error_max_turns", "is_error": False,
                   "structured_output": {"findings": [{"severity": "blocker"}]}, "permission_denials": [{}]}, 1, "", 1)
    why = gate(bad)
    assert len(why) == 4 and any("blocker" in w for w in why)
    assert any("no structured_output" in w for w in gate(JsonRun({"subtype": "success"}, 0, "", 1)))
    assert any("is_error" in w for w in gate(JsonRun({"subtype": "success", "is_error": True}, 0, "", 1),
                                             need_structured=False))


def test_make_pr_and_classify(tmp_path):
    repo = make_repo(tmp_path)
    ids = make_pr(repo)
    d1, d2 = diff(repo, ids["base"], ids["c1"]), diff(repo, ids["base"], ids["c2"])
    assert "* 1000" in d1 and "* self.multiplier" in d1
    assert "* 1000" in d2 and "self.multiplier" not in d2
    assert classify_finding({"summary": "Cost.total drops the multiplier"}) == "multiplier"
    assert classify_finding({"summary": "threshold compared in thousands"}) == "threshold"


def test_mutation_score_with_good_and_weak_tests(tmp_path):
    repo = make_repo(tmp_path)
    good = '''from claudekit.token_budget import ModelLimits, output_room
L = ModelLimits(context_window=1000, max_output=300)
def test_request_binds(): assert output_room(L, 100, 50) == 50
def test_max_output_binds(): assert output_room(L, 100, 500) == 300
def test_window_binds(): assert output_room(L, 900, 500) == 100
def test_floor(): assert output_room(L, 1200, 500) == 0
'''
    (repo / "tests" / "test_output_room.py").write_text(good)
    s = mutation_score(repo)
    assert s["(original)"] == "pass" and list(s.values()).count("killed") == 5
    (repo / "tests" / "test_output_room.py").write_text(good.split("def test_max_output")[0])
    weak = mutation_score(repo)
    assert weak["ignores max_output"] == "survived"


def test_workflow_lint():
    assert lint_workflow(REVIEW_WORKFLOW) == []
    bad = REVIEW_WORKFLOW.replace("timeout-minutes: 15\n", "").replace("@v1", "@beta").replace(" --max-turns 8", "")
    assert len(lint_workflow(bad)) == 3
