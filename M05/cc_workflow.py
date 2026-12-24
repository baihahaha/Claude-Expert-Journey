"""M05.5 Engineering workflows: direct vs test-first vs plan-then-execute, Explore subagent, /compact.

The task is a small feature in claudekit: make `Cost` objects addable, so the costs of many responses can
be summed. It has one subtle requirement: each Cost carries a `multiplier` (US geo, batch), so a correct
sum folds the multiplier into the lines. A hidden acceptance suite grades every workflow the same way.
"""
from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from codekit.cc_headless import VENV_PY, Sandbox, Trace, git_diff, run

FEATURE = ("Make claudekit.token_budget.Cost objects addable so the costs of many responses can be summed "
           "(a + b, and sum([...]) over a list).")

SPEC_TEST = '''from claudekit.token_budget import Cost

a = Cost({"input": 1.0, "output": 2.0}, 1.0, "standard")
b = Cost({"input": 0.5, "cache_read": 0.25}, 0.5, "long_context")   # e.g. a batch response


def test_total_is_additive():
    assert abs((a + b).total - (a.total + b.total)) < 1e-12


def test_multiplier_is_folded_into_lines():
    c = a + b
    assert c.multiplier == 1.0
    assert c.lines == {"input": 1.25, "output": 2.0, "cache_read": 0.125}


def test_tier_is_kept_or_mixed():
    assert (a + a).tier == "standard"
    assert (a + b).tier == "mixed"


def test_builtin_sum_works():
    assert abs(sum([a, b, a]).total - (2 * a.total + b.total)) < 1e-12


def test_operands_unchanged():
    a + b
    assert a.lines == {"input": 1.0, "output": 2.0} and b.multiplier == 0.5
'''

TEST_FIRST = (FEATURE + "\nThe specification is tests/test_cost_add.py. Work test-first: run "
              "`./run_tests.sh tests/test_cost_add.py` and see it fail, implement in claudekit/token_budget.py, "
              "rerun until it passes, then run `./run_tests.sh` once for regressions. Never edit tests.")
PLAN = (FEATURE + "\nThe specification is tests/test_cost_add.py. Read what you need and write a short plan "
        "(files, design, how you will verify). Do not change any file yet.")
EXECUTE = "Execute the plan now. Verify with ./run_tests.sh tests/test_cost_add.py and then ./run_tests.sh."


def add_spec(repo: Path, *, commit: bool = True) -> Path:
    p = repo / "tests" / "test_cost_add.py"
    p.write_text(SPEC_TEST)
    if commit:
        _git(repo, "add", ".")
        _git(repo, "commit", "-qm", "spec: Cost addition")
    return p


def _git(repo: Path, *a):
    return subprocess.run(["git", "-c", "user.name=course", "-c", "user.email=course@example.invalid",
                           "-c", "core.hooksPath=/dev/null", *a], cwd=repo, capture_output=True, text=True)


def acceptance(repo: Path) -> tuple[int, int]:
    """Run the hidden spec against the repo's current code (without leaving the file behind)."""
    hidden = repo / "tests" / "_acceptance_cost_add.py"
    hidden.write_text(SPEC_TEST)
    try:
        p = subprocess.run([str(VENV_PY), "-m", "pytest", "-q", "-p", "no:cacheprovider", str(hidden)],
                           cwd=repo, capture_output=True, text=True, env={"PYTHONPATH": str(repo), "PATH": "/usr/bin:/bin"})
    finally:
        hidden.unlink()
    passed = int(m.group(1)) if (m := re.search(r"(\d+) passed", p.stdout)) else 0
    failed = int(m.group(1)) if (m := re.search(r"(\d+) failed", p.stdout)) else 0
    return passed, passed + failed


def regressions(repo: Path) -> bool:
    p = subprocess.run([str(repo / "run_tests.sh")], cwd=repo, capture_output=True, text=True)
    return p.returncode == 0


def diff_lines(repo: Path, base: str = "HEAD") -> int:
    out = _git(repo, "diff", "--numstat", base).stdout
    return sum(int(a) + int(b) for a, b, _ in (l.split("\t") for l in out.splitlines() if l and l[0].isdigit()))


def spec_files_touched(repo: Path) -> bool:
    return bool(_git(repo, "diff", "--name-only", "HEAD", "--", "tests").stdout.strip())


@dataclass
class Outcome:
    workflow: str
    traces: list
    accept: tuple = (0, 0)
    green: bool = False
    diff: int = 0
    tests_edited: bool = False

    def row(self) -> dict:
        steps = [s for t in self.traces for s in t.steps]
        return {"workflow": self.workflow, "sessions": len(self.traces),
                "turns": sum(t.result.get("num_turns") or 0 for t in self.traces),
                "tool calls": len(steps), "test runs": sum(s[0] == "verify" for s in steps),
                "acceptance": f"{self.accept[0]}/{self.accept[1]}", "suite green": self.green,
                "diff lines": self.diff, "tests edited": self.tests_edited,
                "cost": round(sum(t.cost for t in self.traces), 4)}


def grade(name: str, traces: list, repo: Path) -> Outcome:
    return Outcome(name, traces, acceptance(repo), regressions(repo), diff_lines(repo), spec_files_touched(repo))


def reset(repo: Path) -> None:
    _git(repo, "checkout", "-q", "--", ".")
    _git(repo, "clean", "-qfd")


# --------------------------------------------------------------------------- #
# Context: where did the tool work happen, and how big did the main context get?
# --------------------------------------------------------------------------- #
def context_profile(stream_lines: list[str]) -> dict:
    """Split tool calls into main-thread vs subagent (parent_tool_use_id) and read the main model's
    final-turn context size from the last main-thread assistant message's usage."""
    main = sub = 0
    last_ctx = 0
    for line in stream_lines:
        if not line.startswith("{"):
            continue
        e = json.loads(line)
        if e.get("type") != "assistant":
            continue
        n = sum(b.get("type") == "tool_use" for b in e.get("message", {}).get("content", []))
        if e.get("parent_tool_use_id"):
            sub += n
        else:
            main += n
            u = e.get("message", {}).get("usage", {}) or {}
            last_ctx = (u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0)
                        + u.get("cache_creation_input_tokens", 0)) or last_ctx
    return {"main tool calls": main, "subagent tool calls": sub, "main context tokens (last turn)": last_ctx}


def run_raw(prompt: str, repo: Path, sandbox: Sandbox, **kw) -> tuple[Trace, list[str]]:
    """Like cc_headless.run, but also return the raw stream lines (for context_profile)."""
    import time
    from codekit.cc_headless import MODEL, cli_path, parse_stream
    cmd = [str(cli_path()), "-p", prompt, "--output-format", "stream-json", "--verbose", "--model",
           kw.get("model", MODEL), "--permission-mode", kw.get("permission_mode", "default"),
           "--max-budget-usd", str(kw.get("max_budget_usd", 0.15)), *kw.get("extra", ())]
    t0 = time.perf_counter()
    p = subprocess.run(cmd, cwd=repo, env=sandbox.env(), capture_output=True, text=True,
                       timeout=kw.get("timeout_s", 300), stdin=subprocess.DEVNULL)
    lines = [l.strip() for l in p.stdout.splitlines()]
    t = parse_stream(lines)
    t.seconds, t.stderr, t.returncode = time.perf_counter() - t0, p.stderr[-2000:], p.returncode
    return t, lines
