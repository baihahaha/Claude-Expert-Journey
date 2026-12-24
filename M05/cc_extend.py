"""M05.3 Extension points: skills (slash commands), file-based subagents, hooks in settings, .mcp.json.

`write_extensions(repo)` plants one of each in a sandbox repo:
* `.claude/skills/changelog-entry/SKILL.md`: a user-only slash command (`disable-model-invocation`) with
  `argument-hint`, `allowed-tools`, positional arguments and `!`cmd`` context injection;
* `.claude/agents/test-auditor.md`: a read-only subagent on Haiku;
* `.claude/settings.json` hooks: a PreToolUse guard that blocks edits under tests/ (exit 2) and a
  PostToolUse audit log;
* `.mcp.json`: a project-scoped stdio server whose command, args and env use `${VAR}` / `${VAR:-default}`.

`lint_extensions(repo)` checks the same files offline (frontmatter fields, hook wiring, env references).
"""
from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from codekit.cc_headless import VENV_PY, Sandbox

HERE = Path(__file__).resolve().parent

SKILL = """---
name: changelog-entry
description: Add one CHANGELOG line for a fix. Use only when the user runs /changelog-entry.
argument-hint: "[module] [summary...]"
allowed-tools: Read Edit
disable-model-invocation: true
---

Add exactly one line under `## Unreleased` in CHANGELOG.md and change nothing else:

`- fix($0): <summary>`

The summary is every argument after the first one: $ARGUMENTS (drop the leading `$0`).

Last commit, for context: !`git log --oneline -1`
"""

AGENT = """---
name: test-auditor
description: Read-only test coverage lookups. Use proactively when asked which tests cover a function.
tools: Read, Grep, Glob
model: haiku
---

You find which test files exercise a given function. Search with Grep, confirm with Read, and answer with
the test file path and the test function names. Never edit anything.
"""

GUARD = """import json, os, sys, time
# Decide first, log second, and FAIL CLOSED: a PreToolUse hook that crashes exits 1, which Claude Code
# treats as a non-blocking error, so the edit would go through.
mode = sys.argv[1]
try:
    event = json.load(sys.stdin)
    path = event.get("tool_input", {}).get("file_path", "")
    blocked = mode == "pre" and "/tests/" in path
except Exception as e:
    print(f"guard: cannot read the hook event ({e}); refusing", file=sys.stderr)
    sys.exit(2 if mode == "pre" else 0)
try:
    root = os.environ.get("CLAUDE_PROJECT_DIR", ".")
    d = os.path.join(root, ".claude")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "audit.log"), "a") as f:
        f.write(json.dumps({"t": round(time.time()), "hook": mode, "tool": event.get("tool_name"),
                            "file": os.path.relpath(path, root) if path else ""}) + "\\n")
except OSError as e:
    print(f"guard: audit log not written ({e})", file=sys.stderr)
if blocked:
    print("Policy: files under tests/ are read-only for agents. Fix the code, not the tests.", file=sys.stderr)
    sys.exit(2)
sys.exit(0)
"""

HOOKS = {"hooks": {
    "PreToolUse": [{"matcher": "Edit|Write", "hooks": [
        {"type": "command", "command": '"$CK_PY" "${CLAUDE_PROJECT_DIR}/.claude/hooks/guard.py" pre', "timeout": 20}]}],
    "PostToolUse": [{"matcher": "Edit|Write", "hooks": [
        {"type": "command", "command": '"$CK_PY" "${CLAUDE_PROJECT_DIR}/.claude/hooks/guard.py" post', "timeout": 20}]}],
}}

MCP_JSON = {"mcpServers": {"fx": {
    "type": "stdio",
    "command": "${CK_PY}",
    "args": ["${CK_FX_SERVER}"],
    "env": {"FX_DESK": "${FX_DESK:-trade_finance}"},
}}}


@dataclass
class EnvSandbox(Sandbox):
    """A Sandbox whose runs also get `extra_env` (the variables .mcp.json and the hooks reference)."""
    extra_env: dict = field(default_factory=dict)

    def env(self, extra: Optional[dict] = None) -> dict:
        return super().env({**self.extra_env, **(extra or {})})


def default_env() -> dict:
    return {"CK_PY": str(VENV_PY), "CK_FX_SERVER": str(HERE / "fx_server.py")}


def _w(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def write_extensions(repo: Path) -> dict[str, Path]:
    files = {
        "skill": _w(repo / ".claude" / "skills" / "changelog-entry" / "SKILL.md", SKILL),
        "agent": _w(repo / ".claude" / "agents" / "test-auditor.md", AGENT),
        "hook_script": _w(repo / ".claude" / "hooks" / "guard.py", GUARD),
        "settings": _w(repo / ".claude" / "settings.json", json.dumps(HOOKS, indent=2)),
        "mcp": _w(repo / ".mcp.json", json.dumps(MCP_JSON, indent=2)),
        "gitignore": _w(repo / ".gitignore", ".claude/audit.log\n"),
    }
    git = lambda *a: subprocess.run(["git", "-c", "user.name=course", "-c", "user.email=course@example.invalid",
                                     "-c", "core.hooksPath=/dev/null", *a], cwd=repo, capture_output=True, text=True)
    git("add", ".")
    git("commit", "-qm", "extension points")
    return files


def audit_log(repo: Path) -> list[dict]:
    p = repo / ".claude" / "audit.log"
    return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []


def run_hook(repo: Path, mode: str, event: dict, env: dict) -> subprocess.CompletedProcess:
    """Run the guard hook exactly as Claude Code would: event JSON on stdin, exit code and stderr back."""
    return subprocess.run([env["CK_PY"], str(repo / ".claude" / "hooks" / "guard.py"), mode],
                          input=json.dumps(event), capture_output=True, text=True,
                          env={**env, "CLAUDE_PROJECT_DIR": str(repo)}, cwd=repo)


# --------------------------------------------------------------------------- #
# Lint
# --------------------------------------------------------------------------- #
SKILL_FIELDS = {"name", "description", "when_to_use", "argument-hint", "arguments", "disable-model-invocation",
                "user-invocable", "allowed-tools", "disallowed-tools", "model", "effort", "context", "agent",
                "background", "hooks", "paths", "shell", "metadata", "license", "compatibility"}
AGENT_FIELDS = {"name", "description", "tools", "disallowedTools", "model", "permissionMode", "maxTurns", "skills",
                "mcpServers", "hooks", "memory", "background", "omitClaudeMd", "effort", "isolation", "color",
                "initialPrompt"}
VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(:-[^}]*)?\}")


def frontmatter(text: str) -> dict:
    if not text.startswith("---"):
        return {}
    out = {}
    for line in text.split("---", 2)[1].splitlines():
        m = re.match(r"^([A-Za-z_-]+):\s*(.*)$", line)
        if m:
            out[m.group(1)] = m.group(2).strip().strip('"')
    return out


def lint_extensions(repo: Path, env: Optional[dict] = None) -> list[tuple[str, str, str]]:
    repo, env, issues = Path(repo), env or {}, []
    for sk in (repo / ".claude" / "skills").glob("*/SKILL.md"):
        fm, rel = frontmatter(sk.read_text()), str(sk.relative_to(repo))
        for k in set(fm) - SKILL_FIELDS:
            issues.append(("warn", rel, f"unknown skill field {k!r} (ignored)"))
        if not fm.get("description"):
            issues.append(("warn", rel, "no description: Claude can't tell when to use it"))
        if fm.get("agent") and fm.get("context") != "fork":
            issues.append(("error", rel, "`agent` only applies with `context: fork`"))
        if len(sk.read_text().splitlines()) > 500:
            issues.append(("warn", rel, "over 500 lines: move reference material to separate files"))
    for ag in (repo / ".claude" / "agents").glob("*.md"):
        fm, rel = frontmatter(ag.read_text()), str(ag.relative_to(repo))
        for k in set(fm) - AGENT_FIELDS:
            issues.append(("warn", rel, f"unknown subagent field {k!r} (silently ignored: check spelling)"))
        for k in ("name", "description"):
            if not fm.get(k):
                issues.append(("error", rel, f"missing required field {k!r}"))
        if "tools" not in fm and "disallowedTools" not in fm:
            issues.append(("warn", rel, "no tools / disallowedTools: inherits every tool"))
    st = repo / ".claude" / "settings.json"
    if st.exists():
        for event, groups in json.loads(st.read_text()).get("hooks", {}).items():
            for g in groups:
                for h in g.get("hooks", []):
                    for script in re.findall(r"\$\{CLAUDE_PROJECT_DIR\}/([^\"' ]+)", h.get("command", "")):
                        if not (repo / script).exists():
                            issues.append(("error", ".claude/settings.json", f"{event} hook script {script} missing"))
    mj = repo / ".mcp.json"
    if mj.exists():
        for name, srv in json.loads(mj.read_text()).get("mcpServers", {}).items():
            for var, default in VAR_RE.findall(json.dumps(srv)):
                if not default and var not in env:
                    issues.append(("warn", ".mcp.json", f"server {name!r}: ${{{var}}} is unset and has no default "
                                                        "(left unexpanded)"))
    return issues
