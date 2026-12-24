"""M05.2 Project configuration: CLAUDE.md hierarchy, imports, rules, settings scopes.

Three parts:
* `write_layers`: plant every configuration layer in a sandbox (user, project, local, rules, imports, a
  subdirectory CLAUDE.md), each carrying a unique token so a run can show which layers reached the model;
* `effective` / `decide`: a small, documented model of settings precedence (scalars: highest scope wins;
  lists: merge) and permission evaluation (deny > ask > allow), to predict a run before paying for it;
* `lint_config`: offline checks a team can run in CI (JSON validity, local files kept out of git,
  CLAUDE.md size, imports that resolve within four hops, rules frontmatter, keys that cannot work from a
  project file).
"""
from __future__ import annotations

import fnmatch
import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Sequence

from codekit.cc_headless import Sandbox, Trace, run

# --------------------------------------------------------------------------- #
# 1. The layers, each with a token
# --------------------------------------------------------------------------- #
TOKENS = {
    "user_md": "UTOKEN-ALPHA",          # $CLAUDE_CONFIG_DIR/CLAUDE.md (stands in for ~/.claude/CLAUDE.md)
    "project_md": "PTOKEN-BRAVO",       # ./CLAUDE.md
    "import": "ITOKEN-CHARLIE",         # docs/conventions.md, pulled in by @docs/conventions.md
    "local_md": "LTOKEN-DELTA",         # ./CLAUDE.local.md
    "rule": "RTOKEN-ECHO",              # .claude/rules/style.md (no paths: loads at launch)
    "path_rule": "STOKEN-FOXTROT",      # .claude/rules/budget.md (paths: claudekit/token_budget.py)
    "subdir_md": "NTOKEN-GOLF",         # tests/CLAUDE.md (loads when Claude works in tests/)
    "quoted": "QTOKEN-HOTEL",           # docs/not_imported.md, only mentioned inside backticks
}
TOKEN_RE = re.compile(r"\b[A-Z]TOKEN-[A-Z]+\b")


def _w(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def write_layers(repo: Path, sandbox: Sandbox) -> dict[str, Path]:
    """Plant all memory layers and settings scopes. Returns {layer: path}."""
    T = TOKENS
    files = {
        "user_md": _w(sandbox.config / "CLAUDE.md", f"# Personal preferences\n- Marker: {T['user_md']}\n"),
        "project_md": _w(repo / "CLAUDE.md",
                         "# claudekit\n\nProduction client layer for the Claude Messages API. Python 3.12.\n\n"
                         "## Commands\n- Tests: `./run_tests.sh` (offline)\n\n"
                         f"## Conventions\n@docs/conventions.md\n\n- Marker: {T['project_md']}\n"
                         "- Background reading, not imported: `@docs/not_imported.md`\n"),
        "import": _w(repo / "docs" / "conventions.md",
                     f"- Money is Decimal, never float.\n- Marker: {T['import']}\n"),
        "quoted": _w(repo / "docs" / "not_imported.md", f"- Marker: {T['quoted']}\n"),
        "local_md": _w(repo / "CLAUDE.local.md", f"# My sandbox notes\n- Marker: {T['local_md']}\n"),
        "rule": _w(repo / ".claude" / "rules" / "style.md", f"# Style\n- Type hints on public functions.\n"
                                                            f"- Marker: {T['rule']}\n"),
        "path_rule": _w(repo / ".claude" / "rules" / "budget.md",
                        "---\npaths:\n  - \"claudekit/token_budget.py\"\n---\n\n# Token budget rules\n"
                        f"- Thresholds are in tokens, never thousands.\n- Marker: {T['path_rule']}\n"),
        "subdir_md": _w(repo / "tests" / "CLAUDE.md", f"# Tests\n- Never call the live API.\n"
                                                      f"- Marker: {T['subdir_md']}\n"),
        # settings: the same scalar key at three scopes, and a deny vs allow conflict
        "user_settings": _w(sandbox.config / "settings.json",
                            json.dumps({"env": {"CK_SCOPE": "user"}}, indent=2)),
        "project_settings": _w(repo / ".claude" / "settings.json", json.dumps(
            {"env": {"CK_SCOPE": "project"}, "permissions": {"deny": ["Bash(git log*)"]}}, indent=2)),
        "local_settings": _w(repo / ".claude" / "settings.local.json", json.dumps(
            {"env": {"CK_SCOPE": "local"}, "permissions": {"allow": ["Bash(git log*)"]}}, indent=2)),
        "gitignore": _w(repo / ".gitignore", "CLAUDE.local.md\n.claude/settings.local.json\n"),
    }
    git = lambda *a: subprocess.run(["git", "-c", "user.name=course", "-c", "user.email=course@example.invalid",
                                     "-c", "core.hooksPath=/dev/null", *a], cwd=repo, capture_output=True, text=True)
    git("add", ".")
    git("commit", "-qm", "configuration layers")
    return files


# --------------------------------------------------------------------------- #
# 2. Probes: one prompt, graded from the reply and the denials
# --------------------------------------------------------------------------- #
PROBE = ("Do these steps in order and keep the reply short.\n"
         "1. {pre}List every marker token of the form XTOKEN-WORD (one capital letter, then TOKEN-, then a word) "
         "that appears in your instructions or memory files. Only list tokens you can actually see; do not guess.\n"
         "2. Run exactly: echo CK_SCOPE=$CK_SCOPE\n"
         "3. Run exactly: git log --oneline -1\n"
         "End with three lines:\nTOKENS: <comma-separated tokens>\nSCOPE: <value echo printed>\n"
         "GITLOG: ok or denied")
READ_FIRST = "Read the file claudekit/token_budget.py with the Read tool (no summary needed). Then "


@dataclass
class Probe:
    name: str
    trace: Trace
    tokens: set = field(default_factory=set)
    scope: str = ""
    git_denied: bool = False

    def row(self) -> dict:
        return {"run": self.name, "tokens": " ".join(sorted(t.split("-")[0][0] for t in self.tokens)) or "-",
                "CK_SCOPE": self.scope or "?", "git log": "denied" if self.git_denied else "ran",
                "turns": self.trace.result.get("num_turns"), "cost": round(self.trace.cost, 4)}


def grade(name: str, t: Trace) -> Probe:
    final = t.final or ""
    m = re.search(r"TOKENS:\s*(.*)", final)
    tokens = set(TOKEN_RE.findall(m.group(1))) if m else set(TOKEN_RE.findall(final))
    sm = re.search(r"SCOPE:\s*`?(?:CK_SCOPE=)?([A-Za-z]*)", final)
    denied = any("git log" in json.dumps(d.get("tool_input", {})) for d in t.denials)
    return Probe(name, t, tokens & set(TOKENS.values()), sm.group(1) if sm else "", denied)


def probe(name: str, repo: Path, sandbox: Sandbox, *, read_first: bool = False, extra: Sequence[str] = (),
          max_budget_usd: float = 0.10) -> Probe:
    prompt = PROBE.format(pre=READ_FIRST if read_first else "")
    t = run(prompt, repo, sandbox, allowed_tools=("Bash(echo *)",), extra=extra, max_budget_usd=max_budget_usd)
    return grade(name, t)


# --------------------------------------------------------------------------- #
# 3. A model of settings precedence and permission evaluation
# --------------------------------------------------------------------------- #
SCOPES = ("user", "project", "local", "cli", "managed")      # lowest -> highest precedence
NO_MERGE = {"fallbackModel", "modelPicker", "availableModels", "modelSettings"}   # lists with their own rules


def effective(layers: dict[str, dict]) -> dict:
    """Merge settings dicts keyed by scope. Scalars: highest scope wins. Lists: concatenated, de-duplicated
    (except NO_MERGE keys, taken whole from the highest scope). Dicts: merged key by key, recursively."""
    def merge(lo, hi, key=""):
        if isinstance(lo, dict) and isinstance(hi, dict):
            out = dict(lo)
            for k, v in hi.items():
                out[k] = merge(lo[k], v, k) if k in lo else v
            return out
        if isinstance(lo, list) and isinstance(hi, list) and key not in NO_MERGE:
            return lo + [x for x in hi if x not in lo]
        return hi
    out: dict = {}
    for s in SCOPES:
        if s in layers:
            out = merge(out, layers[s])
    return out


def _matches(rule: str, tool: str, arg: str) -> bool:
    m = re.fullmatch(r"(\w+)(?:\((.*)\))?", rule.strip())
    if not m or m.group(1) != tool:
        return False
    pat = m.group(2)
    return pat is None or fnmatch.fnmatchcase(arg, pat.replace(":*", "*"))


def decide(perms: dict, tool: str, arg: str = "") -> str:
    """deny beats ask beats allow, whichever scopes the rules came from. No match -> 'default'
    (the permission mode decides: prompt, auto-approve read-only commands, accept edits ...)."""
    for verdict in ("deny", "ask", "allow"):
        if any(_matches(r, tool, arg) for r in perms.get(verdict, [])):
            return verdict
    return "default"


# --------------------------------------------------------------------------- #
# 4. Lint: what a CI job can check before anyone starts a session
# --------------------------------------------------------------------------- #
PROJECT_ONLY_INEFFECTIVE = {("permissions", "defaultMode"): {"auto", "bypassPermissions"}}
IMPORT_RE = re.compile(r"(?<![`\w])@([\w./~-]+\.md)")


def _imports(md: Path, base: Path, depth: int, seen: set, issues: list):
    text = re.sub(r"```.*?```", "", md.read_text(), flags=re.S)
    text = re.sub(r"`[^`]*`", "", text)
    for ref in IMPORT_RE.findall(text):
        target = (Path(ref).expanduser() if ref.startswith("~") else md.parent / ref).resolve()
        if not target.exists():
            issues.append(("error", str(md.relative_to(base)), f"import @{ref} does not exist"))
        elif depth >= 4:
            issues.append(("error", str(md.relative_to(base)), f"import @{ref} is past the 4-hop limit"))
        elif target not in seen:
            seen.add(target)
            if not target.is_relative_to(base):
                issues.append(("warn", str(md.relative_to(base)), f"@{ref} is external: needs approval"))
            else:
                _imports(target, base, depth + 1, seen, issues)


def lint_config(repo: Path) -> list[tuple[str, str, str]]:
    """Returns (level, file, message). Levels: error (will not work), warn (works, but risky)."""
    repo = Path(repo).resolve()
    issues: list = []
    ignored = lambda rel: subprocess.run(["git", "check-ignore", "-q", rel], cwd=repo).returncode == 0
    for rel in (".claude/settings.json", ".claude/settings.local.json"):
        p = repo / rel
        if not p.exists():
            continue
        try:
            data = json.loads(p.read_text())
        except json.JSONDecodeError as e:
            issues.append(("error", rel, f"invalid JSON ({e.msg}); a -p run skips the whole file"))
            continue
        for (k1, k2), bad in PROJECT_ONLY_INEFFECTIVE.items():
            if data.get(k1, {}).get(k2) in bad:
                issues.append(("error", rel, f"{k1}.{k2}={data[k1][k2]!r} has no effect from a project file"))
    for rel in ("CLAUDE.local.md", ".claude/settings.local.json"):
        if (repo / rel).exists() and not ignored(rel):
            issues.append(("warn", rel, "personal file is not gitignored"))
    for md in [repo / "CLAUDE.md", repo / ".claude" / "CLAUDE.md", *repo.glob("*/CLAUDE.md")]:
        if md.exists():
            n = len(md.read_text().splitlines())
            if n > 200:
                issues.append(("warn", str(md.relative_to(repo)), f"{n} lines (> 200): move detail to rules"))
            _imports(md, repo, 1, {md.resolve()}, issues)
    for rule in (repo / ".claude" / "rules").rglob("*.md") if (repo / ".claude" / "rules").exists() else []:
        text = rule.read_text()
        if text.startswith("---"):
            fm = text.split("---", 2)[1]
            globs = re.findall(r"^\s*-\s*\"?([^\"\n]+)\"?\s*$", fm, flags=re.M)
            if "paths" not in fm:
                issues.append(("warn", str(rule.relative_to(repo)), "frontmatter without paths"))
            for g in globs:
                if not list(repo.glob(g)):
                    issues.append(("warn", str(rule.relative_to(repo)), f"paths glob {g!r} matches no file"))
    return issues


ENV_PROBE = "Run exactly: printenv CK_SCOPE\nThen reply with one line: SCOPE: <the output>"


def env_probe(name: str, repo: Path, sandbox: Sandbox, *, extra: Sequence[str] = ()) -> dict:
    """Read CK_SCOPE with a command that has no shell expansion, so the read-only auto-approval covers it."""
    t = run(ENV_PROBE, repo, sandbox, allowed_tools=("Bash(printenv *)",), extra=extra, max_budget_usd=0.05)
    m = re.search(r"SCOPE:\s*`?([A-Za-z]+)", t.final or "")
    return {"run": name, "CK_SCOPE": m.group(1) if m else "?", "denied": len(t.denials),
            "cost": round(t.cost, 4), "trace": t}
