import json

from codekit.cc_config import TOKENS, decide, effective, grade, lint_config, write_layers
from codekit.cc_headless import Sandbox, Trace, make_repo


def test_effective_scalars_and_lists():
    eff = effective({
        "user": {"env": {"CK_SCOPE": "user", "A": "1"}, "permissions": {"allow": ["Read"]}},
        "project": {"env": {"CK_SCOPE": "project"}, "permissions": {"deny": ["Bash(git log*)"]}},
        "local": {"env": {"CK_SCOPE": "local"}, "permissions": {"allow": ["Bash(git log*)"]}},
    })
    assert eff["env"] == {"CK_SCOPE": "local", "A": "1"}
    assert eff["permissions"]["allow"] == ["Read", "Bash(git log*)"]
    assert effective({"local": {"model": "a"}, "managed": {"model": "b"}, "cli": {"model": "c"}})["model"] == "b"
    assert effective({"user": {"fallbackModel": ["x", "y"]}, "local": {"fallbackModel": ["z"]}})["fallbackModel"] == ["z"]


def test_decide_deny_beats_allow():
    perms = {"allow": ["Bash(git log*)", "Bash(npm test)"], "deny": ["Bash(git log*)"], "ask": ["Bash(git push*)"]}
    assert decide(perms, "Bash", "git log --oneline -1") == "deny"
    assert decide(perms, "Bash", "git push origin main") == "ask"
    assert decide(perms, "Bash", "npm test") == "allow"
    assert decide(perms, "Bash", "npm testx") == "default"
    assert decide({"deny": ["WebFetch"]}, "WebFetch", "https://x") == "deny"


def test_layers_and_lint(tmp_path):
    sb = Sandbox(tmp_path / "sb")
    repo = make_repo(tmp_path)
    files = write_layers(repo, sb)
    assert TOKENS["path_rule"] in files["path_rule"].read_text()
    assert lint_config(repo) == []
    (repo / ".claude" / "settings.json").write_text(json.dumps({"permissions": {"defaultMode": "bypassPermissions"}}))
    (repo / "CLAUDE.md").write_text("@docs/missing.md\n`@docs/ignored.md`\n" + "x\n" * 210)
    (repo / ".gitignore").write_text("")
    msgs = [m for _, _, m in lint_config(repo)]
    assert any("no effect from a project file" in m for m in msgs)
    assert any("missing.md does not exist" in m for m in msgs)
    assert not any("ignored.md" in m for m in msgs)
    assert any("> 200" in m for m in msgs)
    assert any(f == "CLAUDE.local.md" and "not gitignored" in m for _, f, m in lint_config(repo))


def test_grade_parses_reply():
    t = Trace(texts=["...\nTOKENS: UTOKEN-ALPHA, PTOKEN-BRAVO, ZTOKEN-FAKE\nSCOPE: local\nGITLOG: denied"],
              result={"result": "x\nTOKENS: UTOKEN-ALPHA, PTOKEN-BRAVO, ZTOKEN-FAKE\nSCOPE: local\nGITLOG: denied"},
              denials=[{"tool_name": "Bash", "tool_input": {"command": "git log --oneline -1"}}])
    p = grade("t", t)
    assert p.tokens == {"UTOKEN-ALPHA", "PTOKEN-BRAVO"} and p.scope == "local" and p.git_denied
