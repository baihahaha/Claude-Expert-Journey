import json

from codekit.cc_extend import (EnvSandbox, audit_log, default_env, frontmatter, lint_extensions, run_hook,
                               write_extensions)
from codekit.cc_headless import make_repo, phase_of, _short


def test_layout_and_lint_clean(tmp_path):
    repo = make_repo(tmp_path)
    files = write_extensions(repo)
    assert frontmatter(files["skill"].read_text())["disable-model-invocation"] == "true"
    assert frontmatter(files["agent"].read_text())["model"] == "haiku"
    assert lint_extensions(repo, default_env()) == []
    # unset variables without a default are flagged
    assert any("CK_FX_SERVER" in m for _, _, m in lint_extensions(repo, {}))
    assert not any("FX_DESK" in m for _, _, m in lint_extensions(repo, {}))


def test_lint_catches_mistakes(tmp_path):
    repo = make_repo(tmp_path)
    files = write_extensions(repo)
    files["agent"].write_text(files["agent"].read_text().replace("tools: Read", "allowed_tools: Read"))
    files["skill"].write_text(files["skill"].read_text().replace("argument-hint", "agent: Explore\nargument-hint"))
    (repo / ".claude" / "hooks" / "guard.py").unlink()
    msgs = [m for _, _, m in lint_extensions(repo, default_env())]
    assert any("allowed_tools" in m for m in msgs)
    assert any("context: fork" in m for m in msgs)
    assert any("guard.py missing" in m for m in msgs)


def test_guard_hook_blocks_tests_and_logs(tmp_path):
    repo = make_repo(tmp_path)
    write_extensions(repo)
    env = default_env()
    ev = lambda p: {"hook_event_name": "PreToolUse", "tool_name": "Edit", "tool_input": {"file_path": str(repo / p)}}
    blocked = run_hook(repo, "pre", ev("tests/test_units.py"), env)
    assert blocked.returncode == 2 and "read-only" in blocked.stderr
    assert run_hook(repo, "pre", ev("claudekit/token_budget.py"), env).returncode == 0
    assert [e["file"] for e in audit_log(repo)] == ["tests/test_units.py", "claudekit/token_budget.py"]


def test_envsandbox_and_agent_short(tmp_path):
    sb = EnvSandbox(tmp_path, extra_env={"FX_DESK": "x"})
    assert sb.env()["FX_DESK"] == "x" and "CLAUDE_CONFIG_DIR" in sb.env()
    assert _short("Agent", {"subagent_type": "test-auditor", "description": "find tests"}) == "test-auditor: find tests"
    assert phase_of("Agent", {}) == "delegate"


def test_guard_fails_closed_without_claude_dir(tmp_path):
    import shutil
    repo = make_repo(tmp_path)
    write_extensions(repo)
    env = default_env()
    guard = (repo / ".claude" / "hooks" / "guard.py").read_text()
    shutil.rmtree(repo / ".claude")                      # a plain repo, as when the hook ships in a plugin
    (tmp_path / "guard.py").write_text(guard)
    import subprocess, json as _j
    ev = {"tool_name": "Edit", "tool_input": {"file_path": str(repo / "tests" / "test_units.py")}}
    r = subprocess.run([env["CK_PY"], str(tmp_path / "guard.py"), "pre"], input=_j.dumps(ev), capture_output=True,
                       text=True, env={**env, "CLAUDE_PROJECT_DIR": str(repo)})
    assert r.returncode == 2 and audit_log(repo)[0]["file"] == "tests/test_units.py"
    r = subprocess.run([env["CK_PY"], str(tmp_path / "guard.py"), "pre"], input="not json", capture_output=True,
                       text=True, env={**env, "CLAUDE_PROJECT_DIR": str(repo)})
    assert r.returncode == 2
