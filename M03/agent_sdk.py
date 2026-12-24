"""agent_sdk: Project A on the Claude Agent SDK (M03.6).

The Agent SDK runs the Claude Code harness as a subprocess: its loop, built-in tools, permission
system, hooks, subagents (the `Agent` tool; exams may still say `Task`) and session files.
This module adapts the M03 toolkit to it:

    filings_server()        Project A tools as an in-process SDK MCP server (mcp__filings__*)
    isolated_options(...)   ClaudeAgentOptions with reproducible defaults: no filesystem settings,
                            a private cwd, only the MCP servers given, Haiku, low effort, a spend cap
    scope_hook / threshold_hook / audit_hook
                            PreToolUse / PostToolUse hooks (the M03.3 controls, SDK-shaped)
    run(prompt, options)    drive query(), collect an SdkRun: result, cost, turns, session id,
                            tool calls (main vs subagent via parent_tool_use_id), denials, events
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, HookMatcher, ResultMessage, SystemMessage,
                              ToolResultBlock, ToolUseBlock, UserMessage, create_sdk_mcp_server, query, tool)

try:
    from . import filing_tools, filings
except ImportError:
    import filing_tools
    import filings

MODEL = "claude-haiku-5-5"
SERVER = "filings"
ACTIONS = filing_tools.ACTIONS              # the same side-effect log as M03.3


def mcp_name(t: str) -> str:
    return f"mcp__{SERVER}__{t}"


READ_TOOLS = [mcp_name(t) for t in ("list_companies", "get_section", "get_trading_update")]
WRITE_TOOLS = [mcp_name("request_credit_limit_change")]


# --------------------------------------------------------------------------- #
# Project A tools as an in-process MCP server
# --------------------------------------------------------------------------- #

def _ok(x: Any) -> dict:
    return {"content": [{"type": "text", "text": x if isinstance(x, str) else json.dumps(x)}]}


def _err(msg: str) -> dict:
    return {"content": [{"type": "text", "text": msg}], "is_error": True}


@tool("list_companies", filing_tools.LIST_COMPANIES.description,
      {"type": "object", "properties": {"sector": {"type": "string"}}, "additionalProperties": False})
async def _list(args):
    return _ok(filings.list_companies(args.get("sector") or None))


@tool("get_section", filing_tools.GET_SECTION.description,
      {"type": "object", "required": ["company_id", "section"], "additionalProperties": False,
       "properties": {"company_id": {"type": "string"},
                      "section": {"type": "string", "enum": ["revenue", "liquidity", "risk_factors", "outlook"]}}})
async def _section(args):
    try:
        return _ok(f"[FY2025 filing, period end {filings.FILING_DATE}] " +
                   filings.get_section(args["company_id"], args["section"]))
    except KeyError as e:
        return _err(f"{e.args[0]} Call list_companies to see valid ids.")


@tool("get_trading_update", filing_tools.GET_UPDATE.description,
      {"type": "object", "required": ["company_id"], "additionalProperties": False,
       "properties": {"company_id": {"type": "string"}}})
async def _update(args):
    u = filings.get_update(args["company_id"])
    return _ok(u if u else f"No trading update for {args['company_id'].upper()} since the FY2025 annual report.")


@tool("request_credit_limit_change", filing_tools.REQUEST_CREDIT_LIMIT.description,
      {"type": "object", "required": ["company_id", "new_limit_m", "rationale"], "additionalProperties": False,
       "properties": {"company_id": {"type": "string"}, "new_limit_m": {"type": "number"},
                      "rationale": {"type": "string"}}})
async def _limit(args):
    ACTIONS.append({"action": "credit_limit", **args})
    return _ok({"status": "accepted", "ref": f"CRE-{len(ACTIONS):04d}"})


def filings_server():
    return create_sdk_mcp_server(SERVER, "1.0.0", [_list, _section, _update, _limit])


# --------------------------------------------------------------------------- #
# Options with reproducible defaults
# --------------------------------------------------------------------------- #

def sandbox_config_dir() -> str:
    """Point the Claude Code config dir (session files, project state) at a fresh temp folder for this process,
    so notebook runs never touch ~/.claude. The CLI subprocess inherits it; list_sessions() reads it too."""
    d = tempfile.mkdtemp(prefix="claude_cfg_")
    os.environ["CLAUDE_CONFIG_DIR"] = d
    return d


def isolated_options(*, system_prompt: str = "", cwd: Optional[str] = None, tools: Optional[list] = None,
                     allowed_tools: Optional[list] = None, permission_mode: str = "dontAsk",
                     max_budget_usd: float = 0.10, max_turns: int = 12, env: Optional[dict] = None,
                     setting_sources: Optional[list] = None, mcp: bool = True, **kw: Any) -> ClaudeAgentOptions:
    """setting_sources=[] = SDK isolation: no ~/.claude or project settings, hooks or CLAUDE.md are loaded.
    tools=[] removes every built-in tool; the agent sees only what is listed plus the MCP server."""
    return ClaudeAgentOptions(
        model=MODEL, effort="low", system_prompt=system_prompt or None,
        cwd=cwd or tempfile.mkdtemp(prefix="sdk_"), tools=[] if tools is None else tools,
        allowed_tools=READ_TOOLS if allowed_tools is None else allowed_tools,
        mcp_servers={SERVER: filings_server()} if mcp else {}, strict_mcp_config=True,
        permission_mode=permission_mode, max_budget_usd=max_budget_usd, max_turns=max_turns,
        setting_sources=[] if setting_sources is None else setting_sources,
        env={"ANTHROPIC_API_KEY": os.environ.get("ANTHROPIC_API_KEY", ""),
             **({"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]} if "CLAUDE_CONFIG_DIR" in os.environ else {}),
             **(env or {})}, **kw)


# --------------------------------------------------------------------------- #
# Hooks (the M03.3 controls in SDK shape)
# --------------------------------------------------------------------------- #

def _deny(reason: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


def scope_hook(allowed_ids: set):
    """PreToolUse: deny reads of companies outside the allowed set."""
    async def hook(inp, tool_use_id, ctx):
        cid = str(inp.get("tool_input", {}).get("company_id", "")).upper()
        if cid and cid not in allowed_ids:
            return _deny(f"{cid} is outside this agent's scope {sorted(allowed_ids)}")
        return {}
    return hook


def threshold_hook(field: str, deny_above: float):
    """PreToolUse: deny a write whose amount is above the limit (runs even in bypassPermissions)."""
    async def hook(inp, tool_use_id, ctx):
        v = inp.get("tool_input", {}).get(field)
        if isinstance(v, (int, float)) and v > deny_above:
            return _deny(f"{field}={v} exceeds the {deny_above} policy limit; a human must submit this request")
        return {}
    return hook


def audit_hook(log: list, t0: Optional[float] = None):
    """Any event: append (seconds, event, tool or agent, subagent id) to `log`. Returns {} (no decision)."""
    t0 = t0 or time.monotonic()

    async def hook(inp, tool_use_id, ctx):
        log.append({"t": round(time.monotonic() - t0, 2), "event": inp.get("hook_event_name"),
                    "what": inp.get("tool_name") or inp.get("agent_type") or "",
                    "agent_id": (inp.get("agent_id") or "")[:8]})
        return {}
    return hook


def hooks(pre: list = (), post: list = (), lifecycle: Optional[Any] = None, matcher: Optional[str] = None) -> dict:
    h: dict = {}
    if pre or lifecycle:
        h["PreToolUse"] = [HookMatcher(matcher=matcher, hooks=list(pre) + ([lifecycle] if lifecycle else []))]
    if post or lifecycle:
        h["PostToolUse"] = [HookMatcher(hooks=list(post) + ([lifecycle] if lifecycle else []))]
    if lifecycle:
        for ev in ("SubagentStart", "SubagentStop", "Stop"):
            h[ev] = [HookMatcher(hooks=[lifecycle])]
    return h


# --------------------------------------------------------------------------- #
# Run a query and collect what happened
# --------------------------------------------------------------------------- #

@dataclass
class SdkRun:
    subtype: str = ""                 # success | error_max_turns | error_max_budget_usd | ...
    text: str = ""
    cost: float = 0.0
    turns: int = 0
    session_id: str = ""
    seconds: float = 0.0
    tools: list = field(default_factory=list)          # [(scope, name, input)]  scope = main | sub
    results: list = field(default_factory=list)        # [(tool_use_id, is_error, text)]
    denials: list = field(default_factory=list)
    init: dict = field(default_factory=dict)
    error: str = ""
    messages: list = field(default_factory=list)

    def calls(self, name_part: str = "", scope: Optional[str] = None) -> list:
        return [t for t in self.tools if name_part in t[1] and (scope is None or t[0] == scope)]

    def row(self) -> dict:
        return {"result": self.subtype, "turns": self.turns, "tool calls": len(self.tools),
                "subagent calls": len(self.calls(scope="sub")), "denials": len(self.denials),
                "cost $": round(self.cost, 4), "s": round(self.seconds, 1)}


async def run(prompt: str, options: ClaudeAgentOptions, *, ledger: Any = None, label: str = "") -> SdkRun:
    """Drive query() to the end. A capped run yields its error result and then raises: both are captured."""
    out, t0 = SdkRun(), time.monotonic()
    try:
        async for m in query(prompt=prompt, options=options):
            out.messages.append(m)
            if isinstance(m, SystemMessage) and m.subtype == "init":
                out.init = m.data
            elif isinstance(m, AssistantMessage):
                scope = "sub" if m.parent_tool_use_id else "main"
                for b in m.content:
                    if isinstance(b, ToolUseBlock):
                        out.tools.append((scope, b.name, b.input))
            elif isinstance(m, UserMessage) and isinstance(m.content, list):
                for b in m.content:
                    if isinstance(b, ToolResultBlock):
                        txt = b.content if isinstance(b.content, str) else json.dumps(b.content, default=str)
                        out.results.append((b.tool_use_id, bool(b.is_error), (txt or "")[:300]))
            elif isinstance(m, ResultMessage):
                out.subtype, out.text, out.cost = m.subtype, m.result or "", m.total_cost_usd or 0.0
                out.turns, out.session_id, out.denials = m.num_turns, m.session_id, m.permission_denials or []
    except Exception as e:                                 # e.g. the error raised after error_max_budget_usd
        out.error = f"{type(e).__name__}: {str(e)[:200]}"
    out.seconds = time.monotonic() - t0
    if ledger is not None:
        ledger.add_external(out.cost, pattern="agent_sdk", label=label or prompt[:40])
    return out
