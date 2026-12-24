"""mcp_wire: speak MCP 2026-07-28 by hand, and see every message (M04.2).

The SDK hides the protocol; this module does not. It builds raw JSON-RPC messages, sends them over one of the
two standard bindings, and keeps a log of every exchange:

    meta(), request(), notification()   message builders with the required per-request `_meta`
    StdioWire(cmd)                      spawn a server process; newline-delimited JSON-RPC on stdin/stdout
    HttpWire(app=... | url=...)         Streamable HTTP: one POST per message, headers mirrored from the body
                                        (MCP-Protocol-Version, Mcp-Method, Mcp-Name); JSON or SSE replies
    kind(reply)                         complete | tool_error | input_required | protocol_error | none
    drive_mrtr(wire, method, params, answer)
                                        the Multi Round-Trip Request loop, by hand: each retry is a NEW request
                                        id carrying inputResponses + the echoed requestState
    CHECKS / run_checks(wire)           a small conformance probe: what the server must answer, and what it did
"""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

MODERN = "2026-07-28"
PV, CI, CC = ("io.modelcontextprotocol/protocolVersion", "io.modelcontextprotocol/clientInfo",
              "io.modelcontextprotocol/clientCapabilities")


# ---------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------
def meta(caps: Optional[dict] = None, *, version: str = MODERN, client: str = "project-a-host") -> dict:
    """The per-request envelope. protocolVersion and clientCapabilities are REQUIRED on every request."""
    return {PV: version, CI: {"name": client, "version": "0.1.0"}, CC: caps or {}}


def request(rid: Any, method: str, params: Optional[dict] = None, *, envelope: Optional[dict] = None,
            omit_meta: bool = False) -> dict:
    p = dict(params or {})
    if not omit_meta:
        p["_meta"] = envelope if envelope is not None else meta()
    return {"jsonrpc": "2.0", "id": rid, "method": method, "params": p}


def notification(method: str, params: Optional[dict] = None) -> dict:
    return {"jsonrpc": "2.0", "method": method, "params": params or {}}     # no id: the receiver MUST NOT reply


def kind(reply: Optional[dict]) -> str:
    if not reply:
        return "none"
    if "error" in reply:
        return "protocol_error"
    res = reply.get("result", {})
    if res.get("resultType") == "input_required":
        return "input_required"
    return "tool_error" if res.get("isError") else "complete"


@dataclass
class Exchange:
    sent: dict
    reply: Optional[dict]
    status: Optional[int] = None              # HTTP status (None on stdio)
    content_type: str = ""
    headers: dict = field(default_factory=dict)
    ms: float = 0.0

    @property
    def kind(self) -> str:
        return kind(self.reply)

    def line(self, width: int = 110) -> str:
        m = self.sent.get("method", "?")
        code = (self.reply or {}).get("error", {}).get("code", "")
        st = f"{self.status} " if self.status is not None else ""
        return f"{m:<22} → {st}{self.kind}{f' {code}' if code != '' else ''}"[:width]


class _Wire:
    def __init__(self) -> None:
        self.log: list[Exchange] = []
        self._id = 0

    def next_id(self) -> int:
        self._id += 1
        return self._id

    def call(self, method: str, params: Optional[dict] = None, **kw: Any) -> Exchange:
        return self.send(request(self.next_id(), method, params, **kw))

    def send(self, msg: dict, **kw: Any) -> Exchange:   # pragma: no cover - abstract
        raise NotImplementedError


# ---------------------------------------------------------------------------
# stdio binding
# ---------------------------------------------------------------------------
class StdioWire(_Wire):
    """The client launches the server as a subprocess. Messages are UTF-8 JSON, one per line, no embedded newlines.
    stderr is the server's log channel (not protocol)."""

    def __init__(self, cmd: list[str], cwd: Optional[str] = None):
        super().__init__()
        self.cmd, self.cwd = cmd, cwd
        self.proc: Optional[subprocess.Popen] = None

    def __enter__(self) -> "StdioWire":
        self.proc = subprocess.Popen(self.cmd, cwd=self.cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, bufsize=1)
        return self

    def __exit__(self, *exc: Any) -> None:
        if self.proc:
            self.proc.stdin.close()                    # spec: close stdin, then wait, then terminate
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.terminate()

    def send(self, msg: dict, **_: Any) -> Exchange:
        t0 = time.perf_counter()
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        reply = None
        if "id" in msg:                                # notifications get no reply
            line = self.proc.stdout.readline()
            reply = json.loads(line) if line else None
        ex = Exchange(msg, reply, ms=(time.perf_counter() - t0) * 1000)
        self.log.append(ex)
        return ex


def server_cmd(module_file: str = "finance_server.py") -> list[str]:
    return [sys.executable, module_file]


# ---------------------------------------------------------------------------
# Streamable HTTP binding
# ---------------------------------------------------------------------------
def _name_header(msg: dict) -> Optional[str]:
    p, m = msg.get("params", {}), msg.get("method", "")
    if m in ("tools/call", "prompts/get"):
        return p.get("name")
    if m == "resources/read":
        return p.get("uri")
    return None


def _parse_sse(text: str) -> Optional[dict]:
    """Return the JSON-RPC response from a request-scoped SSE stream (notifications before it are skipped)."""
    last = None
    for line in text.splitlines():
        if line.startswith("data:"):
            try:
                obj = json.loads(line[5:].strip())
            except json.JSONDecodeError:
                continue
            if "id" in obj:
                last = obj
    return last


class HttpWire(_Wire):
    """POST every message to the single MCP endpoint. `app=` runs an ASGI app on 127.0.0.1 in a background thread."""

    def __init__(self, *, app: Any = None, url: str = "", path: str = "/mcp"):
        super().__init__()
        self.app, self.url, self.path = app, url, path
        self._server = self._thread = None

    def __enter__(self) -> "HttpWire":
        if self.app is not None:
            import uvicorn
            s = socket.socket()
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
            s.close()
            self._server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=port, log_level="error"))
            self._thread = threading.Thread(target=self._server.run, daemon=True)
            self._thread.start()
            deadline = time.time() + 10
            while not self._server.started and time.time() < deadline:
                time.sleep(0.02)
            self.url = f"http://127.0.0.1:{port}{self.path}"
        return self

    def __exit__(self, *exc: Any) -> None:
        if self._server is not None:
            self._server.should_exit = True
            self._thread.join(5)

    def headers_for(self, msg: dict) -> dict:
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        # the header mirrors the body; with no body version (a notification, or a malformed request) a modern
        # client still sends its version, otherwise a dual-era server treats the POST as a legacy (pre-2025-06-18) one
        h["MCP-Protocol-Version"] = msg.get("params", {}).get("_meta", {}).get(PV) or MODERN
        if msg.get("method"):
            h["Mcp-Method"] = msg["method"]
        name = _name_header(msg)
        if name is not None:
            h["Mcp-Name"] = name
        return h

    def send(self, msg: dict, *, headers: Optional[dict] = None, replace_headers: bool = False,
             method: str = "POST") -> Exchange:
        import httpx
        h = dict(headers or {}) if replace_headers else {**self.headers_for(msg), **(headers or {})}
        t0 = time.perf_counter()
        r = httpx.request(method, self.url, content=json.dumps(msg) if method == "POST" else None, headers=h,
                          timeout=30)
        ctype = r.headers.get("content-type", "")
        reply = None
        if r.content:
            if "text/event-stream" in ctype:
                reply = _parse_sse(r.text)
            else:
                try:
                    reply = r.json()
                except ValueError:
                    reply = {"error": {"code": None, "message": r.text[:200]}}
        ex = Exchange(msg, reply, r.status_code, ctype.split(";")[0], dict(r.headers), (time.perf_counter() - t0) * 1000)
        self.log.append(ex)
        return ex


# ---------------------------------------------------------------------------
# MRTR by hand
# ---------------------------------------------------------------------------
Answer = Callable[[str, dict], dict]      # (input key, embedded request) -> the client's response for that key


def drive_mrtr(wire: _Wire, method: str, params: dict, answer: Answer, *, envelope: Optional[dict] = None,
               max_rounds: int = 3) -> list[Exchange]:
    """Send, and while the server answers input_required: fulfil every inputRequest, then retry the ORIGINAL
    request with a NEW id, the answers in inputResponses, and requestState echoed byte-for-byte."""
    rounds = [wire.send(request(wire.next_id(), method, params, envelope=envelope))]
    while rounds[-1].kind == "input_required" and len(rounds) <= max_rounds:
        res = rounds[-1].reply["result"]
        retry = dict(params)
        if res.get("inputRequests"):
            retry["inputResponses"] = {k: answer(k, req) for k, req in res["inputRequests"].items()}
        if "requestState" in res:
            retry["requestState"] = res["requestState"]
        rounds.append(wire.send(request(wire.next_id(), method, retry, envelope=envelope)))
    return rounds


def approve(key: str, req: dict) -> dict:
    return {"action": "accept", "content": {"approve": True}}


def decline(key: str, req: dict) -> dict:
    return {"action": "decline"}


# ---------------------------------------------------------------------------
# Conformance probe
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Check:
    name: str
    build: Callable[[int], dict]
    expect: str                  # complete | tool_error | protocol_error:<code> | none
    rule: str


ARGS_OK = {"company_id": "BRWF", "section": "revenue"}
CHECKS = (
    Check("discover", lambda i: request(i, "server/discover"), "complete",
          "Servers MUST implement server/discover"),
    Check("no _meta", lambda i: request(i, "tools/list", omit_meta=True), "protocol_error:-32602",
          "A request missing required _meta fields is malformed: -32602 (HTTP 400)"),
    Check("unsupported version", lambda i: request(i, "tools/list", envelope=meta(version="1900-01-01")),
          "protocol_error:-32022", "Unknown version: UnsupportedProtocolVersionError listing supported versions"),
    Check("unknown method (ping)", lambda i: request(i, "ping"), "protocol_error:-32601",
          "ping was removed in 2026-07-28"),
    Check("unknown tool", lambda i: request(i, "tools/call", {"name": "nope", "arguments": {}}),
          "protocol_error:-32602", "Unknown tool is a protocol error"),
    Check("bad arguments", lambda i: request(i, "tools/call", {"name": "filings_get_section",
                                                               "arguments": {**ARGS_OK, "section": "cash"}}),
          "tool_error", "Input validation errors are tool execution errors (isError: true)"),
    Check("business error", lambda i: request(i, "tools/call", {"name": "filings_get_section",
                                                                "arguments": {**ARGS_OK, "company_id": "BWF"}}),
          "tool_error", "Business-logic errors are tool execution errors"),
    Check("write without elicitation", lambda i: request(i, "tools/call", {
        "name": "credit_request_limit_change",
        "arguments": {"company_id": "ALDR", "case_id": "CR-1", "new_limit_musd": 900, "explanation": "x"}}),
          "protocol_error:-32021", "Needs a capability the client did not declare: MissingRequiredClientCapability"),
    Check("unknown resource", lambda i: request(i, "resources/read", {"uri": "finance://nope"}),
          "protocol_error:-32602", "Resource not found is -32602 since 2026-07-28 (was -32002)"),
    Check("notification", lambda i: notification("notifications/cancelled", {"requestId": 999}), "none",
          "Notifications get no response (HTTP 202)"),
)


def run_checks(wire: _Wire, checks: tuple[Check, ...] = CHECKS) -> list[dict]:
    rows = []
    for c in checks:
        ex = wire.send(c.build(wire.next_id()))
        got = ex.kind
        if got == "protocol_error":
            got += f":{ex.reply['error'].get('code')}"
        rows.append({"check": c.name, "expected": c.expect, "got": got, "http": ex.status if ex.status else "-",
                     "pass": got == c.expect, "rule": c.rule})
    return rows
