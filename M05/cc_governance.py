"""M05.8 AI-assisted SDLC governance: attribution, provenance, review controls, DevSecOps, measurement.

Reuses the M05 harness: a sandboxed claudekit repo (cc_headless), JSON + JSON Schema runs and gates (cc_ci).
Live parts: an agent that fixes a bug and commits (default vs custom `attribution.commit`), and a
security review of a diff that maps to SARIF. Everything else (merge policy, provenance notes,
REVIEW.md lint, metrics scorecard) is offline and deterministic.
"""
from __future__ import annotations

import json
import re
import secrets
import subprocess
from pathlib import Path
from typing import Optional, Sequence

from codekit.cc_ci import JsonRun, _git, run_json
from codekit.cc_headless import Sandbox

# --------------------------------------------------------------------------- #
# 1. Attribution: who wrote this commit?
# --------------------------------------------------------------------------- #
FIX_AND_COMMIT = ("The test suite fails. Find and fix the bug in claudekit/ (never edit tests), run ./run_tests.sh "
                  "until it passes, then commit your change with git. One commit, a short conventional message.")
COMMIT_TOOLS = ("Read", "Grep", "Glob", "Edit", "Bash(./run_tests.sh*)", "Bash(git *)")

# A team policy trailer block: the human stays the author; the AI is declared, not hidden.
CUSTOM_ATTRIBUTION = "AI-Assisted: yes\nAI-Tool: Claude Code (headless)\nHuman-Review: required"


def git_identity(sandbox: Sandbox, name: str = "Dana Dev", email: str = "dana@example.invalid") -> None:
    """The human who runs the agent is the commit author: give the sandbox HOME a git identity."""
    (sandbox.home / ".gitconfig").write_text(f"[user]\n\tname = {name}\n\temail = {email}\n")


def attribution_settings(path: Path, commit_text: Optional[str]) -> Path:
    """Write a --settings file. None = leave attribution unset (the default trailer)."""
    path.write_text(json.dumps({} if commit_text is None else {"attribution": {"commit": commit_text}}))
    return path


def commit_and_report(prompt: str, repo: Path, sandbox: Sandbox, settings: Path, *,
                      max_budget_usd: float = 0.2) -> tuple[JsonRun, dict]:
    """Not --bare: attribution comes from Claude Code's own git instructions. The repo is a throwaway
    sandbox, so bypassPermissions is the M05.4 'isolated container' case (a heredoc in a commit message
    would otherwise need approval and be denied in -p)."""
    r = run_json(prompt, repo, sandbox, bare=False, permission_mode="bypassPermissions",
                 allowed_tools=COMMIT_TOOLS, max_turns=20, max_budget_usd=max_budget_usd,
                 extra=["--settings", str(settings)])
    return r, last_commit(repo)


def last_commit(repo: Path) -> dict:
    n = int(_git(repo, "rev-list", "--count", "HEAD").strip() or 0)
    if n < 2:
        return {"committed": False}
    msg = _git(repo, "log", "-1", "--format=%B")
    return {"committed": True, "sha": _git(repo, "rev-parse", "--short", "HEAD").strip(),
            "author": _git(repo, "log", "-1", "--format=%an <%ae>").strip(),
            "subject": msg.strip().splitlines()[0], "trailers": trailers(msg), "message": msg.strip()}


def trailers(message: str) -> dict[str, list[str]]:
    """Parse git trailers (`Key: value` lines in the last paragraph) without calling git."""
    paras = [p for p in re.split(r"\n\s*\n", message.strip()) if p.strip()]
    out: dict[str, list[str]] = {}
    if len(paras) < 2:
        return out
    for line in paras[-1].splitlines():
        m = re.match(r"^([A-Za-z][A-Za-z0-9-]*):\s*(.+)$", line.strip())
        if not m:
            return {}                                     # not a trailer block
        out.setdefault(m.group(1), []).append(m.group(2))
    return out


def ai_declared(t: dict[str, list[str]]) -> bool:
    """Policy check: does the commit declare AI involvement in either accepted form?"""
    co = any("noreply@anthropic.com" in v or "claude" in v.lower() for v in t.get("Co-Authored-By", []))
    return co or t.get("AI-Assisted", [""])[0].lower() == "yes"


# --------------------------------------------------------------------------- #
# 2. Provenance: link a commit to the session that produced it (git notes, off the commit message)
# --------------------------------------------------------------------------- #
NOTES_REF = "ai-provenance"


def stamp_provenance(repo: Path, rev: str, run: JsonRun, *, reviewer: Optional[str] = None) -> dict:
    d = run.data
    model = next(iter((d.get("modelUsage") or {}).keys()), None)
    rec = {"session_id": d.get("session_id"), "model": model, "cost_usd": round(run.cost, 4),
           "turns": d.get("num_turns"), "denials": len(d.get("permission_denials") or []),
           "human_reviewer": reviewer}
    _git(repo, "notes", f"--ref={NOTES_REF}", "add", "-f", "-m", json.dumps(rec), rev)
    return rec


def provenance(repo: Path, rev: str = "HEAD") -> Optional[dict]:
    raw = _git(repo, "notes", f"--ref={NOTES_REF}", "show", rev).strip()
    return json.loads(raw) if raw else None


def audit_history(repo: Path) -> list[dict]:
    """Every commit: is AI declared, is there a provenance note, did a human review it?"""
    rows = []
    for sha in _git(repo, "rev-list", "HEAD").split():
        msg = _git(repo, "log", "-1", "--format=%B", sha)
        p = provenance(repo, sha)
        ai = ai_declared(trailers(msg)) or p is not None
        rows.append({"sha": sha[:7], "subject": msg.strip().splitlines()[0], "ai": ai,
                     "note": p is not None, "reviewed": bool(p and p.get("human_reviewer")),
                     "gap": ai and not (p and p.get("human_reviewer"))})
    return rows


# --------------------------------------------------------------------------- #
# 3. Review controls: the merge policy (fixes the M05.6 gap: still_open blockers must block)
# --------------------------------------------------------------------------- #
REQUIRED_CHECKS = ("tests", "ai_review", "security_review")


def merge_decision(pr: dict, *, protected_prefixes: Sequence[str] = ("claudekit/resilient_client.py", ".github/",
                                                                      ".claude/", "CLAUDE.md", "REVIEW.md")) -> list[str]:
    """Reasons the PR may NOT merge (empty = may merge). An AI review is a check, never an approval."""
    why = []
    for c in REQUIRED_CHECKS:
        if pr.get("checks", {}).get(c) != "pass":
            why.append(f"required check {c} = {pr.get('checks', {}).get(c, 'missing')}")
    humans = [a for a in pr.get("approvals", []) if a.get("kind") == "human" and a.get("user") != pr.get("author")]
    if not humans:
        why.append("no human approval from someone other than the author (bot approvals do not count)")
    if pr.get("open_blockers", 0):
        why.append(f"{pr['open_blockers']} blocker(s) still_open from the follow-up review")
    touched = [f for f in pr.get("files", []) if f.startswith(tuple(protected_prefixes))]
    if touched and not any(a.get("codeowner") for a in humans):
        why.append(f"protected paths {touched} need a CODEOWNERS approval")
    if pr.get("ai_assisted") and not pr.get("ai_declared"):
        why.append("AI-assisted change without an AI declaration (trailer or label)")
    return why


REVIEW_MD = """# Review instructions (claudekit)

## What Important means here
Important = wrong money or token numbers, a broken retry or idempotency invariant, a secret or PII
in code or logs, or an unscoped warehouse query. Style and naming are Nit at most.

## Cap the nits
Report at most three Nits per review.

## Do not report
- Anything CI already enforces: ruff, formatting, mypy
- Generated files under `claudekit/gen/`

## Always check
- Every money calculation keeps Decimal, never float
- New warehouse queries are parameterised and scoped to the caller's desk
- A fix adds a line under `## Unreleased` in CHANGELOG.md
"""


def lint_review_md(text: str) -> list[str]:
    issues = []
    links = re.findall(r"\[[^\]]*\]\([^)]+\)", text)
    if len(links) > 64:
        issues.append(f"{len(links)} links: the review skips a REVIEW.md with more than 64")
    for head in ("Important", "Do not report", "Always check"):
        if not re.search(rf"^##.*{head}", text, re.M | re.I):
            issues.append(f"no '## ...{head}' section")
    if not re.search(r"at most \w+ nits?", text, re.I):
        issues.append("no nit cap")
    return issues


# --------------------------------------------------------------------------- #
# 4. DevSecOps: a security review as a CI job, mapped to SARIF
# --------------------------------------------------------------------------- #
VULN_FILE = '''"""Nightly ledger export for the FX desk."""
import subprocess

WAREHOUSE_TOKEN = "@TOKEN@"


def export_ledger(conn, desk: str):
    q = f"SELECT * FROM ledger WHERE desk = '{desk}'"
    return conn.execute(q).fetchall()


def archive(path: str) -> None:
    subprocess.run(f"tar czf /backups/ledger.tgz {path}", shell=True, check=True)


def round_rate(x: float) -> float:
    return round(x, 6)
'''.replace("@TOKEN@", secrets.token_hex(14))      # random fake token per run: no secret-like value in this file
PLANTED = {"secret", "sqli", "cmdi"}                  # round_rate is the benign control

SEC_FINDING = {"type": "object", "additionalProperties": False,
               "required": ["id", "file", "line", "cwe", "severity", "title", "fix"],
               "properties": {"id": {"type": "string"}, "file": {"type": "string"}, "line": {"type": "integer"},
                              "cwe": {"type": "string"}, "severity": {"enum": ["high", "medium", "low"]},
                              "title": {"type": "string"}, "fix": {"type": "string"}}}
SEC_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["findings"],
              "properties": {"findings": {"type": "array", "items": SEC_FINDING}}}
SEC_PROMPT = """You are the security reviewer in CI. Review ONLY the added lines in this diff for exploitable
security issues (injection, secrets, unsafe deserialisation, path traversal). Do not report style or
correctness. Use CWE ids like CWE-89. Line numbers are in the new file. If nothing is exploitable,
return an empty list.

```diff
{diff}
```"""


def add_vuln_pr(repo: Path) -> str:
    """Commit the vulnerable export module on a branch; return its diff against the base."""
    base = _git(repo, "rev-parse", "HEAD").strip()
    _git(repo, "checkout", "-qb", "feature/ledger-export")
    (repo / "claudekit" / "ledger_export.py").write_text(VULN_FILE)
    _git(repo, "add", "claudekit/ledger_export.py")
    _git(repo, "commit", "-qm", "feat: nightly ledger export")
    return _git(repo, "diff", "-U3", base, "HEAD")


def classify_vuln(f: dict) -> str:
    cwe = re.sub(r"\D", "", f.get("cwe", ""))
    t = f.get("title", "").lower()
    if cwe in ("798", "259", "321") or any(k in t for k in ("secret", "credential", "token", "hardcoded", "hard-coded")):
        return "secret"
    if cwe == "89" or "sql" in t:
        return "sqli"
    if cwe in ("78", "77") or "command" in t or "shell" in t:
        return "cmdi"
    return "other"


def score_security(findings: list[dict]) -> dict:
    kinds = [classify_vuln(f) for f in findings]
    return {"found": sorted(PLANTED & set(kinds)), "missed": sorted(PLANTED - set(kinds)),
            "other": kinds.count("other"), "duplicates": len(kinds) - len(set(kinds))}


def to_sarif(findings: list[dict], tool: str = "claude-security-review") -> dict:
    """Minimal SARIF 2.1.0, the format GitHub code scanning ingests."""
    level = {"high": "error", "medium": "warning", "low": "note"}
    rules = {f["cwe"]: {"id": f["cwe"], "shortDescription": {"text": f["title"]}} for f in findings}
    return {"version": "2.1.0", "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
            "runs": [{"tool": {"driver": {"name": tool, "rules": list(rules.values())}},
                      "results": [{"ruleId": f["cwe"], "level": level[f["severity"]],
                                   "message": {"text": f"{f['title']}. Fix: {f['fix']}"},
                                   "locations": [{"physicalLocation": {"artifactLocation": {"uri": f["file"]},
                                                                       "region": {"startLine": f["line"]}}}]}
                                  for f in findings]}]}


def security_gate(findings: list[dict], *, block: Sequence[str] = ("high",)) -> list[str]:
    bad = [f for f in findings if f["severity"] in block]
    return [f"{len(bad)} {'/'.join(block)} security finding(s): {', '.join(f['cwe'] for f in bad)}"] if bad else []


# --------------------------------------------------------------------------- #
# 5. Measurement: what Claude Code emits vs what the business needs (method -> M06)
# --------------------------------------------------------------------------- #
METRICS = [  # (metric, source, kind, what it can't tell you)
    ("claude_code.lines_of_code.count", "OTel metric", "activity", "volume, not value; rewards churn"),
    ("claude_code.commit.count / pull_request.count", "OTel metric", "activity", "splitting work inflates it"),
    ("claude_code.cost.usage (USD)", "OTel metric", "cost", "spend, without the outcome it bought"),
    ("claude_code.token.usage", "OTel metric", "cost", "a driver of cost, not of value"),
    ("claude_code.code_edit_tool.decision", "OTel metric", "trust", "accept rate; high can mean rubber-stamping"),
    ("claude_code.active_time.total", "OTel metric", "effort", "time in the tool, not time saved"),
    ("lead time for changes", "git + deploy log", "outcome", "needs a pre-adoption baseline"),
    ("change failure rate (AI vs non-AI PRs)", "incidents + provenance", "quality", "needs provenance on every PR"),
    ("review time per PR / reverted within 14 days", "git host", "quality", "needs the AI flag to split"),
    ("cost per merged PR", "cost.usage / merged PRs", "efficiency", "only meaningful next to quality"),
]


def scorecard(prs: list[dict]) -> dict:
    """prs: [{ai: bool, merged: bool, failed: bool, cost: float, review_h: float}]. Split by AI flag."""
    out = {}
    for flag, name in ((True, "ai"), (False, "human")):
        g = [p for p in prs if p["ai"] == flag and p["merged"]]
        if not g:
            continue
        out[name] = {"merged": len(g), "change_failure_rate": round(sum(p["failed"] for p in g) / len(g), 2),
                     "median_review_h": sorted(p["review_h"] for p in g)[len(g) // 2],
                     "cost_per_merged_pr": round(sum(p["cost"] for p in g) / len(g), 2) if flag else None}
    return out


GOVERNANCE_MATRIX = [  # (risk, control, where it lives, M05 lesson)
    ("AI change hides its origin", "attribution.commit trailer + PR label; policy check", "settings + CI", "M05.8"),
    ("No link from code to session", "git notes ai-provenance: session_id, model, cost, reviewer", "CI step", "M05.8"),
    ("Agent approves its own work", "AI review = required CHECK; merge needs a human approval", "branch protection", "M05.6/8"),
    ("Blocker 'fixed' by assertion", "follow-up review statuses; still_open blocks merge", "CI gate", "M05.6/8"),
    ("Review rules edited in the PR", "REVIEW.md read from protected default branch; CODEOWNERS", "repo settings", "M05.8"),
    ("Vulnerability merged", "security review job -> SARIF -> code scanning; high blocks", "CI", "M05.8"),
    ("Agent runs unsafe commands", "deny rules, sandbox, disableBypassPermissionsMode", "managed settings", "M05.4/7"),
    ("Productivity claimed from activity", "outcome metrics split by AI flag, vs baseline", "analytics", "M05.8 -> M06"),
]
