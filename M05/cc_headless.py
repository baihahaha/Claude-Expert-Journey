"""M05 toolkit (codekit): run Claude Code headless, sandboxed, and read what it did.

  * `Sandbox`      - a throwaway HOME + CLAUDE_CONFIG_DIR and a scrubbed environment (API key only), so runs never
                     touch ~/.claude, your settings, plugins or memory.
  * `make_repo`    - a git sandbox copy of claudekit (the M01 toolkit = Project B's target repo), with an optional
                     injected bug, a CLAUDE.md and a test runner script.
  * `run`          - `claude -p ... --output-format stream-json --verbose`, parsed into a `Trace`: the init event
                     (tools, model, permission mode, skills, agents, MCP), each tool step with its loop phase
                     (gather / act / verify / delegate), and the result (turns, cost, session id).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Sequence

ROOT = Path(__file__).resolve().parent.parent            # the course repository
VENV_PY = ROOT / ".venv_claude" / "bin" / "python"
MODEL = "claude-haiku-5-5"


def cli_path() -> Path:
    """The Claude Code binary the Agent SDK bundles: the SDK and the CLI are the same harness."""
    import claude_agent_sdk
    return Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude"


def cli_version() -> str:
    return subprocess.run([str(cli_path()), "--version"], capture_output=True, text=True, timeout=30).stdout.strip()


def _api_key() -> str:
    key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not key:
        env = ROOT / ".env"
        for line in env.read_text().splitlines() if env.exists() else []:
            if line.startswith("ANTHROPIC_API_KEY="):
                key = line.split("=", 1)[1].strip().strip('"')
    return key


@dataclass
class Sandbox:
    """Fresh HOME and CLAUDE_CONFIG_DIR. Nothing from the real user profile is visible to the run."""
    base: Path = field(default_factory=lambda: Path(tempfile.mkdtemp(prefix="cc_sandbox_")))

    def __post_init__(self):
        self.home = self.base / "home"
        self.config = self.base / "config"
        self.home.mkdir(parents=True, exist_ok=True)
        self.config.mkdir(parents=True, exist_ok=True)

    def env(self, extra: Optional[dict] = None) -> dict:
        return {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(self.home), "CLAUDE_CONFIG_DIR": str(self.config),
                "ANTHROPIC_API_KEY": _api_key(), "LANG": "en_US.UTF-8", **(extra or {})}

    def transcripts(self) -> list[Path]:
        return sorted((self.config / "projects").rglob("*.jsonl")) if (self.config / "projects").exists() else []

    def cleanup(self) -> None:
        shutil.rmtree(self.base, ignore_errors=True)


# --------------------------------------------------------------------------- #
# The target repo: a sandbox copy of claudekit
# --------------------------------------------------------------------------- #
BUG = ("prompt_tokens > self.long_context_threshold:",
       "prompt_tokens > self.long_context_threshold * 1000:")   # a units bug: threshold read as thousands

CLAUDE_MD = """# claudekit

Production client layer for the Claude Messages API (ClaudeExpert M01). Python 3.12.

## Commands
- Run the tests: `./run_tests.sh` (offline; never call the live API)
- One test file: `./run_tests.sh tests/test_units.py`

## Rules
- Never edit tests to make them pass; fix the code.
- Every fix adds one line under `## Unreleased` in CHANGELOG.md: `- fix(<module>): <what was wrong>`.
"""


def make_repo(base: Path, *, bug: bool = False, claude_md: bool = False) -> Path:
    """git repo = claudekit modules under claudekit/, its tests, a test runner, a CHANGELOG, and optionally an
    injected bug and a CLAUDE.md. Committed, so `git diff` shows exactly what the agent changed."""
    src = ROOT / "M01"
    repo = Path(base) / "claudekit-repo"
    if repo.exists():
        shutil.rmtree(repo)
    (repo / "claudekit").mkdir(parents=True)
    for f in src.glob("*.py"):
        shutil.copy(f, repo / "claudekit" / f.name)
    shutil.copytree(src / "tests", repo / "tests", ignore=shutil.ignore_patterns("__pycache__"))
    (repo / "run_tests.sh").write_text(
        f'#!/bin/sh\ncd "$(dirname "$0")"\nPYTHONPATH="$(pwd)" exec "{VENV_PY}" -m pytest -q -p no:cacheprovider '
        f'-m "not live" "${{@:-tests}}"\n')
    (repo / "run_tests.sh").chmod(0o755)
    (repo / "CHANGELOG.md").write_text("# Changelog\n\n## Unreleased\n\n## 0.1.0\n- first release\n")
    if bug:
        tb = repo / "claudekit" / "token_budget.py"
        s = tb.read_text()
        assert s.count(BUG[0]) == 1
        tb.write_text(s.replace(BUG[0], BUG[1]))
    if claude_md:
        (repo / "CLAUDE.md").write_text(CLAUDE_MD)
    git = lambda *a: subprocess.run(["git", "-c", "user.name=course", "-c", "user.email=course@example.invalid",
                                     "-c", "core.hooksPath=/dev/null", *a], cwd=repo, capture_output=True, text=True)
    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "sandbox baseline")
    return repo


def git_diff(repo: Path) -> str:
    return subprocess.run(["git", "diff", "--stat"], cwd=repo, capture_output=True, text=True).stdout.strip()


def tests_pass(repo: Path) -> tuple[bool, str]:
    r = subprocess.run([str(repo / "run_tests.sh")], cwd=repo, capture_output=True, text=True, timeout=120)
    out = re.sub(r"\x1b\[[0-9;]*m", "", r.stdout).strip()
    return r.returncode == 0, (out.splitlines() or [""])[-1]


# --------------------------------------------------------------------------- #
# Running and reading a headless session
# --------------------------------------------------------------------------- #
GATHER = {"Read", "Grep", "Glob", "LS", "WebFetch", "WebSearch", "ToolSearch", "ListMcpResourcesTool",
          "ReadMcpResourceTool"}
ACT = {"Edit", "Write", "NotebookEdit", "MultiEdit"}
DELEGATE = {"Task", "Agent"}
_RUNNERS = ("./run_tests.sh", "pytest", "python -m pytest", "python3 -m pytest", "python -m unittest", "npm test",
            "make test", "make check", "python -c", "python3 -c", "mypy", "ruff", "tox")
_READ_ONLY = ("ls", "printenv", "cat", "head", "tail", "grep", "rg", "find", "git status", "git diff", "git log", "git show",
              "pwd", "wc", "sed -n", "tree", "echo", "sort", "uniq", "awk", "cut", "file", "stat", "which")


def phase_of(tool: str, inp: dict) -> str:
    """Which part of the agentic loop a tool call belongs to (the docs' gather / act / verify)."""
    if tool in GATHER:
        return "gather"
    if tool in ACT:
        return "act"
    if tool in DELEGATE:
        return "delegate"
    if tool == "Bash":                        # classify each segment of a compound command; the strongest wins
        cmd = re.sub(r"'[^']*'|\"(?:\\.|[^\"\\])*\"", "''", inp.get("command") or "")   # drop quoted patterns
        segs = [re.sub(r"^(\w+=\S*\s+)+", "", x.strip()) for x in re.split(r"&&|\|\||;|\||\n", cmd)]
        segs = [x for x in segs if x and not x.startswith("2>")]
        if any(x.startswith(_RUNNERS) for x in segs):
            return "verify"
        if all(x.startswith(_READ_ONLY) for x in segs):
            return "gather"
        return "act"
    return "other"


@dataclass
class Trace:
    init: dict = field(default_factory=dict)
    steps: list = field(default_factory=list)           # (phase, tool, short input)
    texts: list = field(default_factory=list)
    result: dict = field(default_factory=dict)
    denials: list = field(default_factory=list)
    seconds: float = 0.0
    stderr: str = ""
    returncode: int = 0

    @property
    def session_id(self) -> str:
        return self.result.get("session_id") or self.init.get("session_id", "")

    @property
    def cost(self) -> float:
        return float(self.result.get("total_cost_usd") or 0.0)

    @property
    def final(self) -> str:
        return self.result.get("result") or (self.texts[-1] if self.texts else "")

    def phases(self) -> str:
        return " → ".join(p for p, _, _ in self.steps)

    def summary(self) -> str:
        r = self.result
        return (f"{r.get('subtype', '?')} | turns {r.get('num_turns')} | {len(self.steps)} tool calls | "
                f"${self.cost:.4f} | {self.seconds:.0f}s | session {self.session_id[:8]}")


def _short(tool: str, inp: dict) -> str:
    if tool in ("Agent", "Task"):
        return f"{inp.get('subagent_type', '?')}: {inp.get('description', '')}"[:90]
    if tool == "Bash":
        return (inp.get("command") or "")[:90]
    for k in ("file_path", "pattern", "path", "query", "url", "description", "prompt"):
        if k in inp:
            v = str(inp[k])
            return (Path(v).name if k == "file_path" else v)[:90]
    return json.dumps(inp)[:90]


def parse_stream(lines: Sequence[str]) -> Trace:
    t = Trace()
    for line in lines:
        line = line.strip()
        if not line.startswith("{"):
            continue
        e = json.loads(line)
        typ = e.get("type")
        if typ == "system" and e.get("subtype") == "init":
            t.init = e
        elif typ == "assistant":
            for b in e.get("message", {}).get("content", []):
                if b.get("type") == "tool_use":
                    t.steps.append((phase_of(b["name"], b.get("input", {})), b["name"], _short(b["name"], b.get("input", {}))))
                elif b.get("type") == "text" and b.get("text", "").strip():
                    t.texts.append(b["text"].strip())
        elif typ == "result":
            t.result = e
            t.denials = e.get("permission_denials", []) or []
    return t


def run(prompt: str, repo: Path, sandbox: Sandbox, *, model: str = MODEL, permission_mode: str = "acceptEdits",
        allowed_tools: Sequence[str] = ("Bash(./run_tests.sh*)",), extra: Sequence[str] = (),
        max_budget_usd: float = 0.30, timeout_s: float = 300) -> Trace:
    cmd = [str(cli_path()), "-p", prompt, "--output-format", "stream-json", "--verbose", "--model", model,
           "--permission-mode", permission_mode, "--max-budget-usd", str(max_budget_usd)]
    if allowed_tools:
        cmd += ["--allowedTools", *allowed_tools]
    cmd += list(extra)
    t0 = time.perf_counter()
    p = subprocess.run(cmd, cwd=repo, env=sandbox.env(), capture_output=True, text=True, timeout=timeout_s,
                       stdin=subprocess.DEVNULL)
    t = parse_stream(p.stdout.splitlines())
    t.seconds, t.stderr, t.returncode = time.perf_counter() - t0, p.stderr[-2000:], p.returncode
    return t


def init_summary(init: dict) -> dict:
    keep = ("claude_code_version", "model", "permissionMode", "apiKeySource", "cwd", "tools", "agents", "skills",
            "mcp_servers", "plugins", "memory_paths", "output_style")
    return {k: init.get(k) for k in keep if k in init}
