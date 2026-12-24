"""mcp_host: the HOST role (M04.2). The host owns the model, the conversation, consent, and one client per server.

    Host(anthropic_client)
      await host.connect("finance", target)   one mcp.Client per server (1:1); target = an SDK Server, a URL,
                                              or StdioServerParameters. The client probes server/discover and
                                              stamps protocol version + capabilities on every request.
      host.tools()                            every server's tools as Anthropic tool definitions, namespaced
                                              "<server>__<tool>" so two servers can never collide
      await host.run(prompt)                  a small Claude tool loop. MCP results map onto tool_result:
                                                isError: true          -> is_error: true (the model can self-correct)
                                                JSON-RPC error (MCPError) -> is_error: true "protocol error ..."
      approver(message, schema) -> bool       the human. Elicitation requests from ANY server are routed here,
                                              recorded in host.consents, and answered accept/decline.

Servers never see the conversation or each other: each one only receives the calls the host routes to it.
"""
from __future__ import annotations

import json
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import mcp_types as mt
from mcp import Client
from mcp.client.oauth import OAuthError
from mcp.shared.exceptions import MCPError

SEP = "__"
Approver = Callable[[str, dict], bool]


def always(answer: bool) -> Approver:
    return lambda message, schema: answer


@dataclass
class HostCall:
    server: str
    tool: str
    args: dict
    outcome: str            # ok | tool_error | protocol_error
    text: str
    ms: float


@dataclass
class HostRun:
    answer: str
    calls: list[HostCall]
    consents: list[dict]
    turns: int
    cost: float


class Host:
    def __init__(self, anthropic_client: Any, *, model: str = "claude-haiku-5-5", ledger: Any = None,
                 approver: Approver = always(False), system: str = "", effort: str = "low",
                 client_name: str = "project-a-host"):
        self.llm, self.model, self.ledger, self.approver = anthropic_client, model, ledger, approver
        self.system, self.effort, self.client_name = system, effort, client_name
        self.clients: dict[str, Client] = {}
        self._tools: dict[str, tuple[str, mt.Tool]] = {}
        self.consents: list[dict] = []
        self._stack = AsyncExitStack()

    # ---- connections -------------------------------------------------------------------
    def _elicit(self, server: str):
        async def cb(ctx, params):
            schema = getattr(params, "requested_schema", {}) or {}
            ok = bool(self.approver(params.message, schema))
            self.consents.append({"server": server, "message": params.message, "approved": ok})
            if not ok:
                return mt.ElicitResult(action="decline")
            return mt.ElicitResult(action="accept", content={"approve": True})
        return cb

    async def connect(self, name: str, target: Any, *, elicitation: bool = True) -> mt.DiscoverResult | Any:
        if SEP in name:
            raise ValueError(f"server name must not contain {SEP!r}")
        client = Client(target, client_info=mt.Implementation(name=self.client_name, version="0.1.0"),
                        elicitation_callback=self._elicit(name) if elicitation else None,
                        elicitation_capabilities=mt.ElicitationCapability() if elicitation else None)
        await self._stack.enter_async_context(client)
        self.clients[name] = client
        for t in (await client.list_tools()).tools:
            self._tools[f"{name}{SEP}{t.name}"] = (name, t)
        return client

    async def aclose(self) -> None:
        await self._stack.aclose()

    async def __aenter__(self) -> "Host":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.aclose()

    # ---- tools for the model ------------------------------------------------------------
    def tools(self, include: Optional[Callable[[str, mt.Tool], bool]] = None) -> list[dict]:
        out = []
        for qname in sorted(self._tools):                       # deterministic: stable prompt-cache prefix
            server, t = self._tools[qname]
            if include and not include(server, t):
                continue
            out.append({"name": qname, "description": f"[{server}] {t.description or ''}",
                        "input_schema": t.input_schema})
        return out

    async def call(self, qname: str, args: dict) -> HostCall:
        server, t = self._tools[qname]
        t0 = time.perf_counter()
        try:
            res = await self.clients[server].call_tool(t.name, args)
            text = "".join(getattr(b, "text", "") for b in res.content) or json.dumps(res.structured_content)
            outcome = "tool_error" if res.is_error else "ok"
        except MCPError as e:
            text, outcome = f"protocol error {e.code}: {e.message}", "protocol_error"
        except OAuthError as e:                                    # M04.4: step-up refused, grant failed, ...
            text = json.dumps({"error": {"category": "permission", "retryable": False,
                                         "message": f"Authorization failed for {t.name}: {e}",
                                         "hint": "The signed-in user is not authorized for this action. Do not "
                                                 "retry; tell the user who can do it."}})
            outcome = "auth_error"
        return HostCall(server, t.name, args, outcome, text, (time.perf_counter() - t0) * 1000)

    # ---- the loop --------------------------------------------------------------------------
    async def run(self, prompt: str, *, max_turns: int = 6,
                  include: Optional[Callable[[str, mt.Tool], bool]] = None) -> HostRun:
        tools = self.tools(include)
        messages: list[dict] = [{"role": "user", "content": prompt}]
        calls: list[HostCall] = []
        start = len(self.consents)
        cost, turns, msg = 0.0, 0, None
        while turns < max_turns:
            req = dict(model=self.model, max_tokens=1500, system=self.system, tools=tools, messages=messages,
                       output_config={"effort": self.effort})
            msg = (self.ledger.call(self.llm, pattern="mcp_host", label=prompt[:30], **req) if self.ledger
                   else self.llm.messages.create(**req))
            turns += 1
            if self.ledger:
                cost += self.ledger.calls[-1].cost
            if msg.stop_reason != "tool_use":
                break
            messages.append({"role": "assistant", "content": [b.model_dump(exclude_none=True) for b in msg.content]})
            results = []
            for b in msg.content:
                if b.type != "tool_use":
                    continue
                if b.name not in self._tools:
                    hc = HostCall("?", b.name, b.input, "protocol_error", f"Unknown tool {b.name}", 0.0)
                else:
                    hc = await self.call(b.name, b.input)
                calls.append(hc)
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": hc.text,
                                **({"is_error": True} if hc.outcome != "ok" else {})})
            messages.append({"role": "user", "content": results})
        answer = "".join(getattr(b, "text", "") for b in (msg.content if msg else []) if b.type == "text")
        return HostRun(answer, calls, self.consents[start:], turns, round(cost, 5))
