"""M05.6 Headless and CI/CD: JSON + JSON Schema runs, CI gates, PR review with prior findings,
generated tests graded by mutation testing, an independent review instance, workflow YAML lint.

Everything runs locally as a CI job would: `claude --bare -p ... --output-format json --json-schema ...`.
`--bare` skips CLAUDE.md, hooks, skills, MCP and auto memory, so the job sees only what it is given.
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Sequence

from codekit.cc_headless import BUG, MODEL, VENV_PY, Sandbox, cli_path

# --------------------------------------------------------------------------- #
# 1. One JSON run
# --------------------------------------------------------------------------- #
@dataclass
class JsonRun:
    data: dict
    returncode: int
    stderr: str
    seconds: float

    @property
    def structured(self) -> Optional[dict]:
        return self.data.get("structured_output")

    @property
    def cost(self) -> float:
        return float(self.data.get("total_cost_usd") or 0.0)

    def brief(self) -> dict:
        d = self.data
        return {"rc": self.returncode, "subtype": d.get("subtype"), "is_error": d.get("is_error"),
                "turns": d.get("num_turns"), "structured": self.structured is not None,
                "denials": len(d.get("permission_denials") or []), "cost": round(self.cost, 4),
                "s": round(self.seconds, 1)}


def run_json(prompt: str, repo: Path, sandbox: Sandbox, *, schema: Optional[dict] = None, bare: bool = True,
             model: str = MODEL, permission_mode: str = "default", allowed_tools: Sequence[str] = (),
             max_turns: Optional[int] = None, max_budget_usd: float = 0.15, extra: Sequence[str] = (),
             timeout_s: float = 300) -> JsonRun:
    cmd = [str(cli_path())] + (["--bare"] if bare else []) + [
        "-p", prompt, "--output-format", "json", "--model", model, "--permission-mode", permission_mode,
        "--max-budget-usd", str(max_budget_usd)]
    if schema:
        cmd += ["--json-schema", json.dumps(schema)]
    if allowed_tools:
        cmd += ["--allowedTools", *allowed_tools]
    if max_turns:
        cmd += ["--max-turns", str(max_turns)]
    cmd += list(extra)
    t0 = time.perf_counter()
    p = subprocess.run(cmd, cwd=repo, env=sandbox.env(), capture_output=True, text=True, timeout=timeout_s,
                       stdin=subprocess.DEVNULL)
    try:
        data = json.loads(p.stdout.strip().splitlines()[-1]) if p.stdout.strip() else {}
    except json.JSONDecodeError:
        data = {"raw": p.stdout[-500:]}
    return JsonRun(data, p.returncode, p.stderr[-1500:], time.perf_counter() - t0)


def gate(r: JsonRun, *, need_structured: bool = True, fail_on_severity: Sequence[str] = ("blocker",)) -> list[str]:
    """CI gate: the reasons this job must fail (empty list = pass)."""
    why = []
    if r.returncode != 0:
        why.append(f"exit code {r.returncode}")
    if r.data.get("is_error"):
        why.append("is_error=true (the run did not complete normally: `result` is not an answer)")
    if r.data.get("subtype") not in (None, "success"):
        why.append(f"subtype={r.data.get('subtype')}")
    if need_structured and r.structured is None:
        why.append("no structured_output")
    if r.data.get("permission_denials"):
        why.append(f"{len(r.data['permission_denials'])} permission denials")
    s = r.structured or {}
    sev = [f for f in s.get("findings", []) + s.get("new_findings", []) if f.get("severity") in fail_on_severity]
    if sev:
        why.append(f"{len(sev)} finding(s) at {'/'.join(fail_on_severity)}")
    return why


# --------------------------------------------------------------------------- #
# 2. A pull request with two real bugs, then a push that fixes one of them
# --------------------------------------------------------------------------- #
BUG_MULT = ("        return sum(self.lines.values()) * self.multiplier\n",
            "        return sum(self.lines.values())\n")                          # drops batch / geo multiplier
COSMETIC = ('    """The most output this request can actually produce."""',
            '    """The most output tokens this request can actually produce."""')

FINDING = {"type": "object", "additionalProperties": False,
           "required": ["id", "file", "line", "severity", "summary"],
           "properties": {"id": {"type": "string"}, "file": {"type": "string"}, "line": {"type": "integer"},
                          "severity": {"enum": ["blocker", "major", "minor"]}, "summary": {"type": "string"}}}
REVIEW_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["findings", "verdict"],
                 "properties": {"findings": {"type": "array", "items": FINDING},
                                "verdict": {"enum": ["approve", "request_changes"]}}}
FOLLOWUP_SCHEMA = {"type": "object", "additionalProperties": False,
                   "required": ["prior", "new_findings", "verdict"],
                   "properties": {
                       "prior": {"type": "array", "items": {
                           "type": "object", "additionalProperties": False, "required": ["id", "status", "evidence"],
                           "properties": {"id": {"type": "string"},
                                          "status": {"enum": ["fixed", "still_open", "not_a_bug"]},
                                          "evidence": {"type": "string"}}}},
                       "new_findings": {"type": "array", "items": FINDING},
                       "verdict": {"enum": ["approve", "request_changes"]}}}

REVIEW_PROMPT = """You are the CI code reviewer for this pull request. Review ONLY the diff below; read other files
only to confirm a suspicion. Report correctness bugs (wrong numbers, broken invariants), not style.
Give each finding a short stable id like F1, F2.

```diff
{diff}
```"""

FOLLOWUP_PROMPT = """You are the CI code reviewer. New commits were pushed to a pull request you reviewed before.
Your previous findings (JSON):
{prior}

Current full diff of the pull request against its base:
```diff
{diff}
```
For EACH previous finding decide: fixed, still_open, or not_a_bug, with one line of evidence.
Then list only NEW problems in `new_findings`: never repeat a previous finding there."""


def _git(repo: Path, *a) -> str:
    return subprocess.run(["git", "-c", "user.name=dev", "-c", "user.email=dev@example.invalid",
                           "-c", "core.hooksPath=/dev/null", *a], cwd=repo, capture_output=True, text=True).stdout


def make_pr(repo: Path) -> dict:
    """Base = current HEAD. Commit 1 adds the two bugs and a cosmetic change; commit 2 fixes only the
    multiplier bug. Returns the three commit ids."""
    base = _git(repo, "rev-parse", "HEAD").strip()
    _git(repo, "checkout", "-qb", "feature/budget-tweaks")
    tb = repo / "claudekit" / "token_budget.py"
    s = tb.read_text()
    for old, new in (BUG, BUG_MULT, COSMETIC):
        old_l, new_l = (old, new)
        assert s.count(old_l) == 1, old_l
        s = s.replace(old_l, new_l)
    tb.write_text(s)
    _git(repo, "commit", "-qam", "budget tweaks")
    c1 = _git(repo, "rev-parse", "HEAD").strip()
    tb.write_text(tb.read_text().replace(BUG_MULT[1], BUG_MULT[0]))
    _git(repo, "commit", "-qam", "fix: keep the multiplier in Cost.total")
    c2 = _git(repo, "rev-parse", "HEAD").strip()
    _git(repo, "checkout", "-q", c1)                     # the reviewer first sees commit 1
    return {"base": base, "c1": c1, "c2": c2}


def diff(repo: Path, a: str, b: str) -> str:
    return _git(repo, "diff", "-U3", a, b)


def classify_finding(f: dict) -> str:
    t = (f.get("summary", "") + " " + f.get("file", "")).lower()
    if "multiplier" in t:
        return "multiplier"
    if "1000" in t or "threshold" in t or "long_context" in t or "long-context" in t or "tier" in t:
        return "threshold"
    return "other"


# --------------------------------------------------------------------------- #
# 3. Generated tests, graded by mutation testing
# --------------------------------------------------------------------------- #
TARGET = "    return max(0, min(requested_max_tokens, limits.max_output, limits.context_window - prompt_tokens))\n"
MUTANTS = {
    "no floor at 0":          "    return min(requested_max_tokens, limits.max_output, limits.context_window - prompt_tokens)\n",
    "ignores max_output":     "    return max(0, min(requested_max_tokens, limits.context_window - prompt_tokens))\n",
    "ignores request":        "    return max(0, min(limits.max_output, limits.context_window - prompt_tokens))\n",
    "ignores prompt size":    "    return max(0, min(requested_max_tokens, limits.max_output, limits.context_window))\n",
    "off by one":             "    return max(0, min(requested_max_tokens, limits.max_output, limits.context_window - prompt_tokens + 1))\n",
}
GEN_PROMPT = ("Write pytest tests for output_room() in claudekit/token_budget.py in a new file "
              "tests/test_output_room.py. Import with `from claudekit.token_budget import ModelLimits, output_room`. "
              "Cover its behavior thoroughly, run `./run_tests.sh tests/test_output_room.py` until it passes, and do not "
              "change claudekit/.")
AUDIT_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["untested", "weak_assertions"],
                "properties": {"untested": {"type": "array", "items": {"type": "string"}},
                               "weak_assertions": {"type": "array", "items": {"type": "string"}}}}
AUDIT_PROMPT = ("You are an independent test reviewer. Do not run anything. Read claudekit/token_budget.py "
                "(function output_room) and tests/test_output_room.py. List behaviors of output_room that no test "
                "pins down (each as one short phrase), and assertions that would still pass on wrong code.")


def mutation_score(repo: Path, test_file: str = "tests/test_output_room.py") -> dict[str, str]:
    tb = repo / "claudekit" / "token_budget.py"
    orig = tb.read_text()
    assert orig.count(TARGET) == 1
    res = {}

    def run_tests() -> bool:
        p = subprocess.run([str(VENV_PY), "-m", "pytest", "-q", "-p", "no:cacheprovider", "-x", test_file], cwd=repo,
                           capture_output=True, text=True, env={"PYTHONPATH": str(repo), "PATH": "/usr/bin:/bin"})
        return p.returncode == 0
    try:
        res["(original)"] = "pass" if run_tests() else "FAIL"
        for name, m in MUTANTS.items():
            tb.write_text(orig.replace(TARGET, m))
            res[name] = "survived" if run_tests() else "killed"
    finally:
        tb.write_text(orig)
    return res


# --------------------------------------------------------------------------- #
# 4. GitHub Actions workflow: write and lint
# --------------------------------------------------------------------------- #
REVIEW_WORKFLOW = """name: Claude PR review
on:
  pull_request:
    types: [opened, synchronize, ready_for_review, reopened]
concurrency:
  group: claude-review-${{ github.event.pull_request.number }}
  cancel-in-progress: true
jobs:
  review:
    if: github.event.pull_request.draft == false
    runs-on: ubuntu-latest
    timeout-minutes: 15
    permissions:
      contents: read
      pull-requests: write
      id-token: write
    steps:
      - uses: actions/checkout@v6
        with:
          fetch-depth: 0
      - uses: anthropics/claude-code-action@v1
        with:
          anthropic_api_key: ${{ secrets.ANTHROPIC_API_KEY }}
          prompt: |
            Review this PR for correctness bugs only. Read your earlier review comments on this PR first:
            mark each as fixed or still open, and never repeat one as a new finding.
          claude_args: >-
            --model claude-haiku-5-5 --max-turns 8
            --allowedTools "mcp__github_inline_comment__create_inline_comment,Bash(gh pr view *),Bash(gh pr diff *)"
"""


def lint_workflow(text: str) -> list[str]:
    issues = []
    if re.search(r"sk-ant-[A-Za-z0-9_-]{8,}", text):
        issues.append("literal API key in the workflow: use ${{ secrets.ANTHROPIC_API_KEY }} (or OIDC)")
    if "anthropics/claude-code-action@" in text and not re.search(r"claude-code-action@v\d", text):
        issues.append("pin the action to a major version (@v1), not @beta / @main")
    if "timeout-minutes" not in text:
        issues.append("no timeout-minutes: a stuck run burns runner minutes")
    if "concurrency:" not in text:
        issues.append("no concurrency group: every push starts another paid run")
    if "--max-turns" not in text:
        issues.append("no --max-turns in claude_args: unbounded agent loop")
    if re.search(r"permissions:\s*write-all", text) or "contents: write" in text and "pull_request:" in text:
        issues.append("broad write permissions for a review job: contents: read is enough")
    if "--dangerously-skip-permissions" in text or "bypassPermissions" in text:
        issues.append("bypassPermissions on a runner with repository secrets")
    if "pull_request_target" in text:
        issues.append("pull_request_target runs fork code with secrets: avoid for agent jobs")
    return issues
