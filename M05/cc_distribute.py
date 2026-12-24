"""M05.7 Team distribution and central control.

* `build_plugin`: package the M05.3 extensions (skill, subagent, hook, MCP server) as one plugin, with
  `${CLAUDE_PLUGIN_ROOT}` paths so it works wherever it is installed;
* `build_marketplace`: a team marketplace (`.claude-plugin/marketplace.json`) listing that plugin;
* `cli(...)`: run `claude plugin ...` commands inside a sandbox (no model calls, no cost);
* `team_settings`: the committed `.claude/settings.json` that points a repo at the marketplace;
* `combine_managed` / `policy_check`: an offline model of how managed sources combine (first-wins vs merge)
  and what common central controls block. Managed files live in admin-only system paths, so this part is
  taught from the docs rather than run.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Optional

from codekit.cc_extend import AGENT, GUARD, SKILL
from codekit.cc_headless import Sandbox, cli_path

HERE = Path(__file__).resolve().parent
PLUGIN = "claudekit-dev"
MARKET = "acme-claude-tools"


def _w(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def build_plugin(root: Path, version: str = "1.0.0") -> Path:
    d = Path(root) / PLUGIN
    if d.exists():
        shutil.rmtree(d)
    _w(d / ".claude-plugin" / "plugin.json", json.dumps({
        "name": PLUGIN, "version": version,
        "description": "claudekit team conventions: changelog skill, read-only test auditor, tests/ guard hook, FX MCP server",
        "author": {"name": "Platform team"}}, indent=2))
    _w(d / "skills" / "changelog-entry" / "SKILL.md", SKILL)
    _w(d / "agents" / "test-auditor.md", AGENT)
    _w(d / "hooks" / "guard.py", GUARD)
    _w(d / "hooks" / "hooks.json", json.dumps({"description": "Block agent edits under tests/; audit every edit",
        "hooks": {
            "PreToolUse": [{"matcher": "Edit|Write", "hooks": [{"type": "command", "timeout": 20,
                            "command": '"$CK_PY" "${CLAUDE_PLUGIN_ROOT}/hooks/guard.py" pre'}]}],
            "PostToolUse": [{"matcher": "Edit|Write", "hooks": [{"type": "command", "timeout": 20,
                             "command": '"$CK_PY" "${CLAUDE_PLUGIN_ROOT}/hooks/guard.py" post'}]}]}}, indent=2))
    shutil.copy(HERE / "fx_server.py", (d / "servers").mkdir(parents=True) or d / "servers" / "fx_server.py")
    _w(d / ".mcp.json", json.dumps({"mcpServers": {"fx": {
        "type": "stdio", "command": "${CK_PY}", "args": ["${CLAUDE_PLUGIN_ROOT}/servers/fx_server.py"],
        "env": {"FX_DESK": "${FX_DESK:-trade_finance}"}}}}, indent=2))
    return d


def build_marketplace(root: Path, version: str = "1.0.0") -> Path:
    m = Path(root) / MARKET
    if m.exists():
        shutil.rmtree(m)
    build_plugin(m / "plugins", version)
    _w(m / ".claude-plugin" / "marketplace.json", json.dumps({
        "name": MARKET, "description": "Internal Claude Code plugins", "owner": {"name": "Platform team"},
        "plugins": [{"name": PLUGIN, "source": f"./plugins/{PLUGIN}", "version": version,
                     "description": "claudekit team conventions"}]}, indent=2))
    return m


def cli(sandbox: Sandbox, *args: str, cwd: Optional[Path] = None, timeout: float = 120) -> tuple[int, str]:
    p = subprocess.run([str(cli_path()), *args], cwd=cwd or sandbox.base, env=sandbox.env(), capture_output=True,
                       text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    return p.returncode, (p.stdout + p.stderr).strip()


def team_settings(marketplace_dir: Path) -> dict:
    """What a repo commits so every clone knows the marketplace and enables the plugin."""
    return {"extraKnownMarketplaces": {MARKET: {"source": {"source": "directory", "path": str(marketplace_dir)}}},
            "enabledPlugins": {f"{PLUGIN}@{MARKET}": True}}


def lint_plugin(d: Path) -> list[str]:
    """Offline checks for the mistakes the docs call out."""
    d, issues = Path(d), []
    man = d / ".claude-plugin" / "plugin.json"
    if not man.exists():
        issues.append("no .claude-plugin/plugin.json")
    else:
        m = json.loads(man.read_text())
        if not m.get("name"):
            issues.append("manifest has no name")
        if not m.get("version"):
            issues.append("no version: users can't tell releases apart")
    for comp in ("skills", "agents", "hooks", "commands"):
        if (d / ".claude-plugin" / comp).exists():
            issues.append(f"{comp}/ is inside .claude-plugin/: components belong at the plugin root")
    for f in [d / "hooks" / "hooks.json", d / ".mcp.json"]:
        if f.exists():
            t = f.read_text()
            for tok in ("/Users/", "/home/", "C:\\\\"):
                if tok in t:
                    issues.append(f"{f.relative_to(d)} has an absolute path ({tok}...): use ${{CLAUDE_PLUGIN_ROOT}}")
    return issues


# --------------------------------------------------------------------------- #
# Managed policy: an offline model of the documented rules
# --------------------------------------------------------------------------- #
SOURCE_RANK = ("remote", "mdm", "file")        # server-managed / gateway > MDM or OS policy > managed-settings.json(+.d)
LOCKS = {"allowManagedHooksOnly", "allowManagedPermissionRulesOnly", "allowManagedMcpServersOnly",
         "disableBypassPermissionsMode", "disableAutoMode"}
WHOLE_LISTS = {"allowedMcpServers", "strictKnownMarketplaces", "availableModels"}


def combine_managed(sources: dict[str, dict], behavior: str = "first-wins") -> tuple[dict, str]:
    """first-wins: the highest-ranked source with any policy key supplies the whole policy.
    merge: higher source wins per key, ordinary lists union, locks take the strictest value, restriction
    allowlists come whole from the highest source that sets them. (allowedProviders: machine list and
    server list intersect, modelled separately in policy_check.)"""
    present = [s for s in SOURCE_RANK if sources.get(s)]
    if not present:
        return {}, "none"
    if behavior == "first-wins":
        return dict(sources[present[0]]), present[0]
    out: dict = {}
    for s in reversed(present):                         # low -> high, so higher overwrites
        for k, v in sources[s].items():
            if k in LOCKS:
                cur = out.get(k)
                strict = (v == "disable" or v is True)
                out[k] = v if strict or cur is None else cur
            elif k in WHOLE_LISTS:
                out[k] = v
            elif isinstance(v, list) and isinstance(out.get(k), list):
                out[k] = out[k] + [x for x in v if x not in out[k]]
            elif isinstance(v, dict) and isinstance(out.get(k), dict):
                out[k] = {**out[k], **v}
            else:
                out[k] = v
    return out, "+".join(present) + " (merged)"


def policy_check(policy: dict, scenario: dict) -> tuple[str, str]:
    kind = scenario["kind"]
    if kind == "plugin_hook" and policy.get("allowManagedHooksOnly"):
        return "blocked", "allowManagedHooksOnly: only managed hooks run (user, project, local, plugin hooks don't)"
    if kind == "marketplace":
        allowed = policy.get("strictKnownMarketplaces")
        if allowed is not None and scenario["name"] not in [m.get("name", m.get("repo")) for m in allowed]:
            return "blocked", "strictKnownMarketplaces: marketplace not on the allowlist"
    if kind == "provider":
        allowed = policy.get("allowedProviders")
        if allowed is not None and scenario["provider"] not in allowed:
            return "blocked", "allowedProviders: session refused at startup"
    if kind == "mode" and scenario["mode"] == "bypassPermissions" and policy.get("permissions", {}).get(
            "disableBypassPermissionsMode") == "disable":
        return "blocked", "permissions.disableBypassPermissionsMode"
    if kind == "mode" and scenario["mode"] == "auto" and policy.get("permissions", {}).get("disableAutoMode") == "disable":
        return "blocked", "permissions.disableAutoMode"
    if kind == "user_allow_rule" and policy.get("allowManagedPermissionRulesOnly"):
        return "ignored", "allowManagedPermissionRulesOnly: only managed allow/ask/deny rules apply"
    if kind == "mcp_server" and policy.get("allowManagedMcpServersOnly"):
        names = [s.get("serverName") for s in policy.get("allowedMcpServers", [])]
        if scenario["name"] not in names:
            return "blocked", "allowManagedMcpServersOnly + allowedMcpServers"
    if kind == "read" and any(r == f"Read({scenario['path']})" for r in policy.get("permissions", {}).get("deny", [])):
        return "blocked", "managed deny rule (no lower scope can lift it)"
    return "allowed", "-"


CENTRAL_POLICY = {
    "allowedProviders": ["anthropic"],
    "forceLoginOrgUUID": "<your-org-uuid>",
    "permissions": {"disableBypassPermissionsMode": "disable",
                    "deny": ["Read(~/.aws/**)", "Read(./.env)", "Bash(curl *)", "Bash(git push --force*)"]},
    "allowManagedHooksOnly": False,
    "strictKnownMarketplaces": [{"source": "github", "repo": "acme/claude-plugins", "name": MARKET}],
    "allowManagedMcpServersOnly": True,
    "allowedMcpServers": [{"serverName": "fx"}, {"serverName": "jira"}],
    "env": {"CLAUDE_CODE_ENABLE_TELEMETRY": "1", "OTEL_EXPORTER_OTLP_ENDPOINT": "https://otel.acme.internal"},
}

CONTROL_MATRIX = [
    ("Which model providers / accounts may be used", "central (managed)", "allowedProviders, forceLoginOrgUUID, availableModels"),
    ("Secrets and credential paths never readable", "central (managed)", "permissions.deny Read(...); sandbox credential hiding"),
    ("Can anyone skip permissions?", "central (managed)", "disableBypassPermissionsMode / disableAutoMode"),
    ("Where plugins may come from", "central (managed)", "strictKnownMarketplaces, blockedMarketplaces"),
    ("Which MCP servers may connect", "central (managed)", "allowManagedMcpServersOnly + allowedMcpServers, managed-mcp.json"),
    ("Telemetry and audit export", "central (managed)", "env OTEL_* (managed), apps gateway OTLP"),
    ("Team conventions: skills, agents, hooks, MCP", "team (plugin in a marketplace)", "plugin versions, enabledPlugins"),
    ("Repo commands, test runner allow rules", "team (project .claude/settings.json)", "permissions.allow, hooks"),
    ("Personal preferences", "developer (user/local)", "~/.claude/settings.json, settings.local.json"),
]
