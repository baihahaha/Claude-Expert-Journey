"""Offline tests for cc_headless (M05.1): no API calls."""
import json
import os

from codekit import cc_headless as cc


def test_phases_follow_the_agentic_loop():
    assert cc.phase_of("Read", {}) == "gather" and cc.phase_of("Grep", {}) == "gather"
    assert cc.phase_of("Edit", {}) == "act" and cc.phase_of("Write", {}) == "act"
    assert cc.phase_of("Bash", {"command": "./run_tests.sh tests/test_units.py"}) == "verify"
    assert cc.phase_of("Bash", {"command": "git diff"}) == "gather"
    assert cc.phase_of("Bash", {"command": "rm -rf build"}) == "act"
    assert cc.phase_of("Task", {}) == "delegate"
    assert cc.phase_of("Bash", {"command": "cat run_tests.sh; echo ---; cat CHANGELOG.md"}) == "gather"
    assert cc.phase_of("Bash", {"command": "ls -la && ./run_tests.sh 2>&1 | tail -80"}) == "verify"
    assert cc.phase_of("Bash", {"command": "PYTHONPATH=. python3 -m pytest -q tests | tail -5"}) == "verify"
    assert cc.phase_of("Bash", {"command": "ls -la /x/.venv/bin/python"}) == "gather"


def test_parse_stream_reads_init_steps_and_result():
    lines = [json.dumps({"type": "system", "subtype": "init", "session_id": "s1", "model": "m", "tools": ["Read"],
                         "permissionMode": "acceptEdits"}),
             json.dumps({"type": "assistant", "message": {"content": [
                 {"type": "text", "text": "Looking."},
                 {"type": "tool_use", "name": "Read", "input": {"file_path": "/x/token_budget.py"}}]}}),
             json.dumps({"type": "assistant", "message": {"content": [
                 {"type": "tool_use", "name": "Bash", "input": {"command": "./run_tests.sh"}}]}}),
             "not json",
             json.dumps({"type": "result", "subtype": "success", "num_turns": 3, "total_cost_usd": 0.01,
                         "session_id": "s1", "result": "Done.", "permission_denials": [{"tool_name": "Write"}]})]
    t = cc.parse_stream(lines)
    assert t.init["permissionMode"] == "acceptEdits" and t.session_id == "s1"
    assert t.steps == [("gather", "Read", "token_budget.py"), ("verify", "Bash", "./run_tests.sh")]
    assert t.phases() == "gather → verify" and t.cost == 0.01 and t.final == "Done."
    assert t.denials == [{"tool_name": "Write"}]


def test_sandbox_env_hides_the_real_profile(tmp_path):
    sb = cc.Sandbox(tmp_path / "sb")
    env = sb.env()
    assert env["HOME"] != os.path.expanduser("~") and env["CLAUDE_CONFIG_DIR"].startswith(str(tmp_path))
    assert set(env) == {"PATH", "HOME", "CLAUDE_CONFIG_DIR", "ANTHROPIC_API_KEY", "LANG"}


def test_repo_baseline_passes_and_the_injected_bug_fails(tmp_path):
    good = cc.make_repo(tmp_path / "good")
    assert cc.tests_pass(good)[0] and cc.git_diff(good) == ""
    bad = cc.make_repo(tmp_path / "bad", bug=True, claude_md=True)
    ok, last = cc.tests_pass(bad)
    assert not ok and "failed" in last
    assert (bad / "CLAUDE.md").exists() and "CHANGELOG" in (bad / "CLAUDE.md").read_text()


def test_the_bundled_cli_is_the_sdk_harness():
    assert cc.cli_path().name == "claude" and "Claude Code" in cc.cli_version()
