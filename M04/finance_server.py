"""finance_server: Project A's finance MCP server, protocol revision 2026-07-28 (M04.2; extended in M04.3).

Built on the SDK's *lowlevel* `Server`, so every protocol decision is visible in this file:

    tools/list      the five finance_tools specs as MCP Tools (annotations from ToolMeta), deterministic order
    tools/call      inputs validated against the spec; failures are TOOL EXECUTION errors (isError: true)
                    with the M04.1 error contract; an unknown tool is a PROTOCOL error (JSON-RPC -32602)
                    the write tool asks the user first, via Multi Round-Trip Requests (MRTR):
                      1st call  -> InputRequiredResult {inputRequests: {confirm: elicitation/create}, requestState}
                      retry     -> verifies requestState (HMAC, principal, tool+args digest, expiry) and the answer
                    a client that did not declare `elicitation` gets -32021 MissingRequiredClientCapability
    resources/*     a content CATALOG (M04.3): finance://companies, finance://filings/{company_id}/{section},
                    finance://updates/{company_id}; paginated resources/list (opaque cursor), resources/templates/list,
                    annotations (audience, priority, lastModified) and size; unknown URI or bad cursor -> -32602
    prompts/*       credit_review(company_id): a user-invoked template

Run it:  python finance_server.py            (stdio)
         python finance_server.py http 8765  (Streamable HTTP on 127.0.0.1:8765/mcp)
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import sys
import time
from typing import Any, Callable, Optional

import mcp_types as mt
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.lowlevel import Server
from mcp.shared.exceptions import MCPError
from mcp_types import CLIENT_CAPABILITIES_META_KEY, CLIENT_INFO_META_KEY
from mcp_types.jsonrpc import INVALID_PARAMS, MISSING_REQUIRED_CLIENT_CAPABILITY
from pydantic import ValidationError

try:
    from . import finance_tools as ft, lakehouse
    from .tool_design import ErrorCategory, ToolError, as_mcp_result, decode_cursor, encode_cursor, mcp_tool
except ImportError:
    import finance_tools as ft
    import lakehouse
    from tool_design import ErrorCategory, ToolError, as_mcp_result, decode_cursor, encode_cursor, mcp_tool

NAME, VERSION = "project-a-finance", "0.1.0"
INSTRUCTIONS = ("Project A finance server: FY2025 filings, post-filing trading updates, the bank's credit exposures, "
                "and credit-limit change requests (which a human must confirm). Company ids are 4-letter codes; "
                "list them with filings_list_companies or read finance://companies.")
COMPANIES_URI = "finance://companies"
FILING_TEMPLATE = "finance://filings/{company_id}/{section}"
UPDATE_TEMPLATE = "finance://updates/{company_id}"
PAGE_SIZE = 10


# ---------------------------------------------------------------------------
# The resource catalog (M04.3): application-controlled content the HOST chooses to put in context
# ---------------------------------------------------------------------------
def _ann(priority: float, when: str) -> mt.Annotations:
    return mt.Annotations(audience=["user", "assistant"], priority=priority, last_modified=f"{when}T00:00:00Z")


def catalog() -> list[mt.Resource]:
    """Every concrete resource, in a stable order. Priority tells the host what matters most when context is short:
    a post-filing update (0.9) supersedes the filing section it revises (0.5)."""
    fl = lakehouse.filings
    out = [mt.Resource(uri=COMPANIES_URI, name="companies", title="Companies in the FY2025 filings mart",
                       description="JSON array of {id, name, sector}.", mime_type="application/json",
                       size=len(json.dumps(fl.COMPANIES)), annotations=_ann(0.3, fl.FILING_DATE))]
    for c in fl.COMPANIES:
        for sec in fl.SECTION_NAMES:
            text = fl.SECTIONS.get((c["id"], sec))
            if text is None:
                continue
            out.append(mt.Resource(uri=f"finance://filings/{c['id']}/{sec}", name=f"{c['id']}-{sec}",
                                   title=f"{c['name']}: FY2025 {sec.replace('_', ' ')}", mime_type="text/plain",
                                   size=len(text.encode()), annotations=_ann(0.5, fl.FILING_DATE)))
    for cid, (date, text) in sorted(fl.UPDATES.items()):
        out.append(mt.Resource(uri=f"finance://updates/{cid}", name=f"{cid}-update",
                               title=f"{fl.company(cid)['name']}: trading update {date}",
                               description="Published after the FY2025 filing; newer than the filing figures.",
                               mime_type="text/plain", size=len(text.encode()), annotations=_ann(0.9, date)))
    return out


TEMPLATES = [
    mt.ResourceTemplate(uri_template=FILING_TEMPLATE, name="filing-section", title="FY2025 filing section",
                        description="section is one of revenue, liquidity, risk_factors, outlook.",
                        mime_type="text/plain"),
    mt.ResourceTemplate(uri_template=UPDATE_TEMPLATE, name="trading-update", title="Latest post-filing trading update",
                        description="Only some companies have one.", mime_type="text/plain"),
]


def read_uri(uri: str) -> tuple[str, str]:
    """(mime_type, text) for a catalog URI; MCPError -32602 when it names nothing."""
    fl = lakehouse.filings
    if uri == COMPANIES_URI:
        return "application/json", json.dumps(fl.COMPANIES)
    m = re.fullmatch(r"finance://filings/([A-Za-z]{4})/([a-z_]+)", uri)
    if m and (m[1].upper(), m[2]) in fl.SECTIONS:
        return "text/plain", fl.SECTIONS[(m[1].upper(), m[2])]
    m = re.fullmatch(r"finance://updates/([A-Za-z]{4})", uri)
    if m and m[1].upper() in fl.UPDATES:
        date, text = fl.UPDATES[m[1].upper()]
        return "text/plain", f"[{date}] {text}"
    raise MCPError(INVALID_PARAMS, f"Resource not found: {uri}", data={"uri": uri})


# ---------------------------------------------------------------------------
# requestState: opaque to the client, integrity-protected by the server (spec: MUST treat as attacker-controlled)
# ---------------------------------------------------------------------------
class StateSigner:
    def __init__(self, secret: bytes, ttl_s: float = 300):
        self.secret, self.ttl_s = secret, ttl_s

    def sign(self, payload: dict) -> str:
        body = base64.urlsafe_b64encode(json.dumps({**payload, "exp": time.time() + self.ttl_s},
                                                   sort_keys=True).encode()).decode()
        mac = hmac.new(self.secret, body.encode(), hashlib.sha256).hexdigest()[:32]
        return f"{body}.{mac}"

    def verify(self, token: str, expect: dict) -> Optional[str]:
        """Returns None when valid, else the reason it was rejected."""
        try:
            body, mac = token.rsplit(".", 1)
        except ValueError:
            return "malformed"
        if not hmac.compare_digest(mac, hmac.new(self.secret, body.encode(), hashlib.sha256).hexdigest()[:32]):
            return "signature mismatch (tampered)"
        data = json.loads(base64.urlsafe_b64decode(body))
        if data.get("exp", 0) < time.time():
            return "expired"
        for k, v in expect.items():
            if data.get(k) != v:
                return f"{k} does not match the original request"
        return None


def _digest(args: dict) -> str:
    return hashlib.sha256(json.dumps(args, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _caps(ctx: Any) -> dict:
    meta = ctx.meta or {}
    caps = meta.get(CLIENT_CAPABILITIES_META_KEY) or {}
    return caps if isinstance(caps, dict) else caps.model_dump(by_alias=True, exclude_none=True)


# Per-tool scopes (M04.4). The HTTP layer (mcp_auth.ScopeGate) answers 403 insufficient_scope before the call
# runs; call_tool checks again so the rule holds even if the server is mounted without the gate.
TOOL_SCOPES = {"filings_list_companies": "filings:read", "filings_get_section": "filings:read",
               "filings_get_trading_update": "filings:read", "exposures_query": "exposures:read",
               "credit_request_limit_change": "credit:write"}
RESOURCE_SCOPE = "filings:read"
ALL_DESKS = frozenset({"corporate_lending", "trade_finance", "markets", "treasury_services"})


def _principal(ctx: Any) -> str:
    """Who is asking. Over authenticated HTTP: the token's issuer + subject (M04.4). Otherwise (stdio, or no
    auth configured) the client's self-reported name, which the spec says must NOT be trusted for security."""
    tok = get_access_token()
    if tok is not None:
        return f"{(tok.claims or {}).get('iss', '')}|{tok.subject or tok.client_id}"
    info = (ctx.meta or {}).get(CLIENT_INFO_META_KEY) or {}
    return "unauthenticated:" + ((info.get("name") if isinstance(info, dict) else getattr(info, "name", "")) or "anonymous")


def _desks() -> Optional[frozenset]:
    """Row-level entitlement from the token's `desks` claim. None = unrestricted (no token, or every desk)."""
    tok = get_access_token()
    if tok is None:
        return None
    desks = frozenset((tok.claims or {}).get("desks") or [])
    return None if desks >= ALL_DESKS else desks


def _result(outcome: Any) -> mt.CallToolResult:
    return mt.CallToolResult.model_validate(as_mcp_result(outcome))


CONFIRM_SCHEMA = {"type": "object", "properties": {
    "approve": {"type": "boolean", "title": "Submit this request to the credit committee queue?"}},
    "required": ["approve"]}


# ---------------------------------------------------------------------------
# The server
# ---------------------------------------------------------------------------
def build_server(system: Optional[lakehouse.CreditSystem] = None, *, secret: Optional[bytes] = None,
                 confirm_writes: bool = True, audit: Optional[Callable[[dict], None]] = None) -> Server:
    system = system or lakehouse.CreditSystem()
    registry = ft.build_registry(system)
    specs = {s.name: s for s in ft.SPECS}
    signer = StateSigner(secret or os.urandom(32))
    tools = [mt.Tool.model_validate(mcp_tool(specs[n], ft.META[n])) for n in sorted(specs)]   # deterministic order
    log = audit or (lambda e: None)

    async def list_tools(ctx, params) -> mt.ListToolsResult:
        return mt.ListToolsResult(tools=tools)

    async def call_tool(ctx, params: mt.CallToolRequestParams):
        name, raw = params.name, dict(params.arguments or {})
        spec = specs.get(name)
        if spec is None:                                   # protocol error: the model cannot fix this by retrying
            raise MCPError(INVALID_PARAMS, f"Unknown tool: {name}")
        try:
            args = spec.input_model.model_validate(raw)
        except ValidationError as e:                       # tool execution error: the model CAN fix its arguments
            first = e.errors()[0]
            return _result(ToolError(ErrorCategory.VALIDATION, f"Invalid arguments: {'.'.join(map(str, first['loc']))}: "
                                     f"{first['msg']}.", hint="Fix the argument and call again."))
        if spec.side_effect == "write" and confirm_writes:
            gate = _confirm(ctx, params, name, raw)
            if gate is not None:
                return gate
        tok = get_access_token()
        if tok is not None and TOOL_SCOPES.get(name) not in tok.scopes:   # defence in depth behind ScopeGate
            return _result(ToolError(ErrorCategory.PERMISSION, f"{name} needs scope {TOOL_SCOPES.get(name)}.",
                                     hint="Ask the user to re-authorize with that scope; do not retry as is."))
        token = ft.DESK_SCOPE.set(_desks())
        try:
            out = registry.binding(name).handler(args)
        except ToolError as e:
            log({"principal": _principal(ctx), "tool": name, "args": raw, "outcome": e.category.value})
            return _result(e)
        except Exception as e:                             # a bug: never leak the traceback
            log({"principal": _principal(ctx), "tool": name, "args": raw, "outcome": "internal", "internal": repr(e)})
            return _result(ToolError(ErrorCategory.INTERNAL, "The tool failed with an internal error.",
                                     hint="Do not retry; tell the user the tool is unavailable."))
        finally:
            ft.DESK_SCOPE.reset(token)
        log({"principal": _principal(ctx), "tool": name, "args": raw, "outcome": "ok"})
        return _result(out)

    def _confirm(ctx, params, name: str, raw: dict):
        """MRTR: ask the user before a write. Returns an InputRequiredResult, a refusal result, or None to proceed."""
        if "elicitation" not in _caps(ctx):
            raise MCPError(MISSING_REQUIRED_CLIENT_CAPABILITY,
                           f"{name} needs user confirmation, but the client did not declare elicitation.",
                           data={"requiredCapabilities": {"elicitation": {}}})
        expect = {"principal": _principal(ctx), "tool": name, "args": _digest(raw)}
        if params.request_state is None:                   # first round: ask
            msg = (f"Submit a credit-limit change for {raw.get('company_id')} to ${raw.get('new_limit_musd')}m "
                   f"under case {raw.get('case_id')}? Explanation: {raw.get('explanation')}")
            ask = mt.ElicitRequest(params=mt.ElicitRequestFormParams(message=msg, requested_schema=CONFIRM_SCHEMA))
            return mt.InputRequiredResult(input_requests={"confirm": ask}, request_state=signer.sign(expect))
        problem = signer.verify(params.request_state, expect)
        if problem:
            log({"principal": _principal(ctx), "tool": name, "args": raw, "outcome": "rejected_state", "why": problem})
            return _result(ToolError(ErrorCategory.PERMISSION, f"The confirmation could not be verified ({problem}).",
                                     hint="Call the tool again to get a fresh confirmation."))
        answer = (params.input_responses or {}).get("confirm")
        content = getattr(answer, "content", None) or {}
        if getattr(answer, "action", None) != "accept" or content.get("approve") is not True:
            log({"principal": _principal(ctx), "tool": name, "args": raw, "outcome": "declined"})
            return _result(ToolError(ErrorCategory.PERMISSION, "The user did not approve this request; nothing was "
                                     "submitted.", hint="Do not retry. Tell the user it was not submitted."))
        return None

    async def list_resources(ctx, params) -> mt.ListResourcesResult:
        items, cursor = catalog(), getattr(params, "cursor", None) if params else None
        try:
            start = decode_cursor(cursor, {"list": "resources"}) if cursor else 0
        except ToolError as e:                             # spec: an invalid cursor is -32602 Invalid params
            raise MCPError(INVALID_PARAMS, "Invalid cursor", data={"cursor": cursor}) from e
        end = start + PAGE_SIZE
        nxt = encode_cursor(end, {"list": "resources"}) if end < len(items) else None
        return mt.ListResourcesResult(resources=items[start:end], next_cursor=nxt)

    async def list_templates(ctx, params) -> mt.ListResourceTemplatesResult:
        return mt.ListResourceTemplatesResult(resource_templates=TEMPLATES)

    async def read_resource(ctx, params: mt.ReadResourceRequestParams) -> mt.ReadResourceResult:
        uri = str(params.uri)
        mime, text = read_uri(uri)
        log({"resource": uri, "outcome": "ok"})
        return mt.ReadResourceResult(contents=[mt.TextResourceContents(uri=uri, mime_type=mime, text=text)])

    async def list_prompts(ctx, params) -> mt.ListPromptsResult:
        return mt.ListPromptsResult(prompts=[mt.Prompt(
            name="credit_review", title="Credit review of one company",
            description="Review a company's liquidity and any post-filing update, and the bank's exposure.",
            arguments=[mt.PromptArgument(name="company_id", description="4-letter company id", required=True)])])

    async def get_prompt(ctx, params: mt.GetPromptRequestParams) -> mt.GetPromptResult:
        if params.name != "credit_review":
            raise MCPError(INVALID_PARAMS, f"Unknown prompt: {params.name}")
        cid = (params.arguments or {}).get("company_id", "")
        text = (f"Review {cid}: read its FY2025 liquidity section and any trading update since the filing, then "
                f"summarise the bank's open exposure by desk. Cite the source and date of every figure.")
        return mt.GetPromptResult(description="Credit review", messages=[
            mt.PromptMessage(role="user", content=mt.TextContent(type="text", text=text))])

    return Server(NAME, version=VERSION, instructions=INSTRUCTIONS,
                  on_list_tools=list_tools, on_call_tool=call_tool,
                  on_list_resources=list_resources, on_list_resource_templates=list_templates,
                  on_read_resource=read_resource,
                  on_list_prompts=list_prompts, on_get_prompt=get_prompt)


def main(argv: list[str]) -> None:   # pragma: no cover - process entry point
    import anyio
    server = build_server()
    if len(argv) > 1 and argv[1] == "http":
        import uvicorn
        port = int(argv[2]) if len(argv) > 2 else 8765
        uvicorn.run(server.streamable_http_app(), host="127.0.0.1", port=port, log_level="warning")
        return
    from mcp.server.stdio import stdio_server

    async def run() -> None:
        async with stdio_server() as (r, w):
            await server.run(r, w, server.create_initialization_options())
    anyio.run(run)


if __name__ == "__main__":
    main(sys.argv)
