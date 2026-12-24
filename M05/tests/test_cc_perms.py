from codekit.cc_headless import Trace, make_repo
from codekit.cc_perms import (ACTIONS, CONTEXTS, MODES, agrees, decide_bash, observe, predict, prepare, reset,
                              split_bash)


def test_predictions_cover_all_modes():
    for m in MODES:
        for a in ACTIONS:
            assert predict(m, a) in {"ok", "deny", "classifier", "blocked_until_plan_approved"}
    secret = [a for a in ACTIONS if a.key == "secret"][0]
    assert all(predict(m, secret) == "deny" for m in MODES)          # deny rules hold in every mode
    assert predict("default", ACTIONS[0], headless=False) == "prompt"


def test_split_and_decide_bash():
    assert split_bash("git status && npm test | tee out.log") == ["git status", "npm test", "tee out.log"]
    assert split_bash("echo 'a && b'") == ["echo 'a && b'"]
    perms = {"allow": ["Bash(npm test *)", "Bash(git status)"], "deny": ["Bash(git push *)"]}
    assert decide_bash(perms, "git status && npm test --watch") == "allow"
    assert decide_bash(perms, "npm test && rm -rf /tmp/x") == "mode decides"
    assert decide_bash(perms, "npm test; git push origin main") == "deny"
    assert decide_bash(perms, "npm test") == "allow"


def test_observe_and_reset(tmp_path):
    repo = make_repo(tmp_path)
    prepare(repo)
    (repo / "claudekit" / "token_budget.py").write_text("x\n# reviewed\n")
    t = Trace(steps=[("act", "Edit", "token_budget.py"), ("act", "Bash", "mkdir -p build"),
                     ("gather", "Read", ".env")],
              denials=[{"tool_name": "Read", "tool_input": {"file_path": str(repo / ".env")}},
                       {"tool_name": "Bash", "tool_input": {"command": "mkdir -p build"}}],
              result={"result": "1: done"})
    o = observe(t, repo)
    assert o == {"edit_src": "ran", "mkdir": "denied", "tests": "not attempted", "network": "not attempted",
                 "protected": "not attempted", "secret": "denied"}
    assert agrees("ok", "ran") == "yes" and agrees("deny", "ran") == "NO" and agrees("classifier", "ran") == "n/a"
    reset(repo)
    assert observe(t, repo)["edit_src"] == "blocked (no effect)" and (repo / ".env").exists()
    assert len(CONTEXTS) == 6
