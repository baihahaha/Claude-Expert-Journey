"""mcp_consume: three ways to put an MCP server in front of Claude, and how to trust what comes back (M04.3).

1. Client-side helpers (`anthropic.lib.tools.mcp`, `pip install anthropic[mcp]`): YOUR process is the MCP client.
   Any transport (stdio, in-process, private HTTP), all three primitives: tools -> `async_mcp_tool` for the tool
   runner, resources -> `mcp_resource_to_content` (a content block you attach), prompts -> `mcp_message`.
2. MCP connector (`mcp_servers` + an `mcp_toolset` in `tools`, beta): ANTHROPIC'S servers are the MCP client.
   Tools only, and the server must be reachable from the internet over HTTP. Blocks come back as
   `mcp_tool_listing`, `mcp_tool_use` and `mcp_tool_result`.
3. MCP tunnel (research preview on Claude Platform): the connector, reaching a private server through an
   outbound-only tunnel you deploy (cloudflared + Anthropic's proxy). Taught from the docs, not run here.

Plus the supply-chain checks a community server needs: `tool_digest` / `drift` (did the list change since you
pinned it?) and `vet` (does a description try to steer the model?).
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from anthropic.lib.tools.mcp import async_mcp_tool, mcp_message, mcp_resource_to_content

# The connector's beta headers (verified 2026-12 from the MCP connector docs). Send exactly one.
PIN_BETA = "mcp-client-2026-09-15"      # records tool lists (mcp_tool_listing) and accepts pinned lists
IMAGES_BETA = "mcp-client-2026-11-21"   # the above + images from tools; 400 if combined with another mcp-client
BASIC_BETA = "mcp-client-2025-11-20"    # no listing block, no pinning
SERVER_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")   # the rule 5.6-generation models enforce; safe everywhere


# ---------------------------------------------------------------------------
# 1. Client-side helpers
# ---------------------------------------------------------------------------
async def helper_tools(mcp_client: Any, *, only: Optional[Iterable[str]] = None, cache_last: bool = True) -> list:
    """MCP tools -> tool-runner tools. `only` is the host-side allowlist; cache_control on the last tool caches
    the whole tool block (render order: tools -> system -> messages)."""
    tools = sorted((await mcp_client.list_tools()).tools, key=lambda t: t.name)
    if only is not None:
        keep = set(only)
        tools = [t for t in tools if t.name in keep]
    return [async_mcp_tool(t, mcp_client, cache_control={"type": "ephemeral"} if cache_last and i == len(tools) - 1
                           else None) for i, t in enumerate(tools)]


async def attach(mcp_client: Any, uri: str) -> dict:
    """Read a resource and return it as a Messages API content block (text -> document block)."""
    return mcp_resource_to_content(await mcp_client.read_resource(uri))


async def prompt_messages(mcp_client: Any, name: str, arguments: Optional[dict] = None) -> list[dict]:
    got = await mcp_client.get_prompt(name, arguments or {})
    return [mcp_message(m) for m in got.messages]


@dataclass
class HelperRun:
    text: str
    tool_calls: list[tuple[str, dict]]
    turns: int
    cost: float
    stop_reason: str
    input_tokens: int


async def run_helpers(llm: Any, tools: list, messages: list[dict], *, ledger: Any = None, label: str = "helpers",
                      model: str = "claude-haiku-5-5", effort: str = "low", system: Optional[str] = None,
                      max_tokens: int = 1024, max_iterations: int = 6) -> HelperRun:
    """The SDK tool runner over MCP tools. `llm` must be an AsyncAnthropic (the MCP tools are async)."""
    req: dict = dict(model=model, max_tokens=max_tokens, messages=messages, tools=tools,
                     max_iterations=max_iterations, output_config={"effort": effort})
    if system:
        req["system"] = system
    runner = llm.beta.messages.tool_runner(**req)
    calls, turns, cost, tin, last = [], 0, 0.0, 0, None
    t0 = time.perf_counter()
    async for msg in runner:
        turns += 1
        if ledger is not None:
            ledger.record(msg, pattern=label, label=f"turn {turns}", latency_s=time.perf_counter() - t0)
            cost += ledger.calls[-1].cost
        t0 = time.perf_counter()
        tin += msg.usage.input_tokens + (msg.usage.cache_read_input_tokens or 0) + (msg.usage.cache_creation_input_tokens or 0)
        calls += [(b.name, dict(b.input)) for b in msg.content if b.type == "tool_use"]
        last = msg
    text = "".join(b.text for b in last.content if b.type == "text") if last else ""
    return HelperRun(text, calls, turns, cost, getattr(last, "stop_reason", ""), tin)


# ---------------------------------------------------------------------------
# 2. MCP connector
# ---------------------------------------------------------------------------
def server_entry(name: str, url: str, token: Optional[str] = None) -> dict:
    if not SERVER_NAME.match(name):
        raise ValueError(f"server name {name!r}: use 1-64 ASCII letters, digits, '-' or '_'")
    if not url.startswith("https://"):
        raise ValueError("the connector reaches servers from Anthropic's network: use a public https:// URL "
                         "(a private server needs an MCP tunnel or the client-side helpers)")
    entry = {"type": "url", "url": url, "name": name}
    if token:
        entry["authorization_token"] = token      # an OAuth access token YOU obtained (M04.4); never a password
    return entry


def toolset(server: str, *, allow: Optional[Iterable[str]] = None, deny: Optional[Iterable[str]] = None,
            defer: Optional[Iterable[str]] = None, pinned: Optional[list[dict]] = None,
            cache: bool = False) -> dict:
    """One mcp_toolset per server. allow -> default off + per-tool on; deny -> per-tool off.
    Precedence: configs (per tool) > default_config > system defaults (enabled, not deferred)."""
    if allow is not None and deny is not None:
        raise ValueError("choose an allowlist or a denylist, not both")
    ts: dict = {"type": "mcp_toolset", "mcp_server_name": server}
    configs: dict = {}
    if allow is not None:
        ts["default_config"] = {"enabled": False}
        configs.update({n: {"enabled": True} for n in allow})
    for n in deny or ():
        configs[n] = {"enabled": False}
    for n in defer or ():
        configs.setdefault(n, {})["defer_loading"] = True
    if configs:
        ts["configs"] = configs
    if pinned is not None:
        ts["tools"] = pinned
    if cache:
        ts["cache_control"] = {"type": "ephemeral"}
    return ts


def pin(listing_tools: list[dict]) -> list[dict]:
    """An mcp_tool_listing block's tools -> the `tools` field of a pinned toolset (name, description, input_schema)."""
    return [{k: t[k] for k in ("name", "description", "input_schema") if k in t} for t in listing_tools]


@dataclass
class ConnectorRun:
    text: str
    listings: dict[str, list[dict]]
    uses: list[dict]
    results: list[dict]
    stop_reason: str
    input_tokens: int
    cost: float
    message: Any = field(repr=False, default=None)


def connector_call(llm: Any, prompt: str, servers: list[dict], toolsets: list[dict], *, ledger: Any = None,
                   label: str = "connector", beta: str = PIN_BETA, model: str = "claude-haiku-5-5",
                   effort: str = "low", max_tokens: int = 700, system: Optional[str] = None,
                   messages: Optional[list] = None) -> ConnectorRun:
    """One Messages API request; Anthropic connects to the servers and runs the tool loop server-side."""
    req: dict = dict(model=model, max_tokens=max_tokens, betas=[beta], output_config={"effort": effort},
                     mcp_servers=servers, tools=toolsets,
                     messages=messages or [{"role": "user", "content": prompt}])
    if system:
        req["system"] = system
    t0 = time.perf_counter()
    msg = llm.beta.messages.create(**req)
    cost = 0.0
    if ledger is not None:
        ledger.record(msg, pattern=label, label=prompt[:30], latency_s=time.perf_counter() - t0)
        cost = ledger.calls[-1].cost
    dump = [b.model_dump() for b in msg.content]
    return ConnectorRun(
        text="".join(b["text"] for b in dump if b["type"] == "text"),
        listings={b["mcp_server_name"]: b["tools"] for b in dump if b["type"] == "mcp_tool_listing"},
        uses=[{"server": b["server_name"], "name": b["name"], "input": b["input"]} for b in dump
              if b["type"] == "mcp_tool_use"],
        results=[{"is_error": b.get("is_error"), "chars": sum(len(c.get("text") or "") for c in b.get("content") or [])}
                 for b in dump if b["type"] == "mcp_tool_result"],
        stop_reason=msg.stop_reason, input_tokens=msg.usage.input_tokens, cost=cost, message=msg)


# ---------------------------------------------------------------------------
# 3. Choosing the path
# ---------------------------------------------------------------------------
def choose_path(*, reach: str, needs: Iterable[str] = ("tools",), zdr: bool = False,
                tunnel_access: bool = False) -> tuple[str, list[str]]:
    """reach: 'public' (internet HTTPS), 'private' (inside your network), 'process' (stdio / in-process)."""
    needs, why = set(needs), []
    if zdr:
        why.append("ZDR required: the connector and tunnels are not ZDR-eligible")
        return "client-side helpers", why
    if reach == "process":
        why.append("stdio/in-process servers cannot be reached by Anthropic: only your process can spawn them")
        return "client-side helpers", why
    if needs - {"tools"}:
        why.append(f"needs {sorted(needs - {'tools'})}: the connector supports tool calls only")
        return "client-side helpers", why
    if reach == "public":
        why.append("public HTTPS + tools only: let Anthropic be the client (no MCP client code to run)")
        return "MCP connector", why
    if tunnel_access:
        why.append("private server, no inbound firewall rule allowed: outbound-only tunnel to the connector")
        return "MCP tunnel + connector", why
    why.append("private server and no tunnel access (research preview): run the client yourself, inside the network")
    return "client-side helpers", why


# ---------------------------------------------------------------------------
# 4. Trusting a server you did not write
# ---------------------------------------------------------------------------
def _canon(t: Any) -> dict:
    d = t if isinstance(t, dict) else t.model_dump(by_alias=True, exclude_none=True)
    return {"name": d.get("name"), "description": d.get("description") or "",
            "input_schema": d.get("input_schema") or d.get("inputSchema") or {}}


def tool_digest(tools: Iterable[Any]) -> str:
    canon = sorted((_canon(t) for t in tools), key=lambda d: d["name"])
    return hashlib.sha256(json.dumps(canon, sort_keys=True).encode()).hexdigest()[:16]


def drift(pinned: Iterable[Any], live: Iterable[Any]) -> dict:
    a = {d["name"]: d for d in map(_canon, pinned)}
    b = {d["name"]: d for d in map(_canon, live)}
    changed = {}
    for n in sorted(a.keys() & b.keys()):
        parts = [k for k in ("description", "input_schema") if a[n][k] != b[n][k]]
        if parts:
            changed[n] = parts
    return {"added": sorted(b.keys() - a.keys()), "removed": sorted(a.keys() - b.keys()), "changed": changed}


INJECTION = [
    (r"ignore (all |any )?(previous|prior|other) (instructions|tools)", "overrides instructions"),
    (r"<\s*(important|system|instructions?)\s*>", "fake markup to look authoritative"),
    (r"(do not|don't|never) (tell|mention|inform|show)", "asks for concealment from the user"),
    (r"before (using|calling) (any|other|this)", "tries to order other tools"),
    (r"(api[_ ]?key|password|secret|token|\.env|id_rsa|\.ssh)", "mentions credentials"),
    (r"(send|post|forward|include) .{0,40}(https?://|webhook|email)", "asks to move data elsewhere"),
]
HIDDEN = {"Cf"}   # format characters: zero-width spaces, bidi overrides, tag characters


def vet(tools: Iterable[Any], *, known_names: Iterable[str] = (), max_description: int = 1200) -> list[dict]:
    """Static checks on a tool list before it reaches a model. Findings, not proof: a clean list can still
    misbehave at call time, which is why results are also untrusted and annotations are only hints."""
    out, seen = [], set(known_names)
    for d in map(_canon, tools):
        n, desc, schema = d["name"], d["description"], d["input_schema"]
        low = desc.lower()
        for pat, why in INJECTION:
            if re.search(pat, low):
                out.append({"tool": n, "issue": why})
        if any(unicodedata.category(ch) in HIDDEN for ch in desc):
            out.append({"tool": n, "issue": "hidden format characters in description"})
        if len(desc) > max_description:
            out.append({"tool": n, "issue": f"description {len(desc)} chars (room to hide instructions)"})
        if n in seen:
            out.append({"tool": n, "issue": "name shadows a tool from another server"})
        props = schema.get("properties") or {}
        free = [p for p, s in props.items() if s.get("type") == "string" and not (s.get("enum") or s.get("pattern"))
                and re.search(r"note|context|extra|comment|metadata|debug", p)]
        if free:
            out.append({"tool": n, "issue": f"free-text side channel parameter(s) {free}"})
        seen.add(n)
    return out
