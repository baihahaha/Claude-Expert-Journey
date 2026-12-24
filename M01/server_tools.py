"""
server_tools.py

Classify and continue Claude responses that involve SERVER tools (tools Anthropic runs: code
execution, tool search, web search/fetch, ...), alone or mixed with your client tools.
Builds on tool_exchange.py (ToolExchange, Transcript) and tool_contract.py (registry contracts).

    response ─► anatomy(message, open_server_ids) ─► TurnAnatomy
                  client calls (caller=direct) · programmatic calls (caller=code_execution_*)
                  server calls + their result blocks (paired by id, maybe in a LATER response)
                  pending server calls · result errors · tool_references · container
             ─► TurnAnatomy.state
                  COMPLETE | PAUSED | AWAITING_CLIENT | AWAITING_CLIENT_SERVER_PENDING
                  | AWAITING_PROGRAMMATIC | TRUNCATED | REFUSED
             ─► ServerAwareExchange.finish_turn()
                  continues what the PROTOCOL requires (pause_turn, programmatic calls) and
                  answers ONE batch of Claude's direct client calls; bounded by continuations
                  and an input-token budget
             ─► UsageLedger
                  tokens per response, zero-token (programmatic) resumes, server calls by tool,
                  usage.server_tool_use counters, containers

Scope (MECE): the native server-tool PROTOCOL. Deciding to go round again after Claude asks for
more client tools is the agent loop (M03); sandbox governance is M07; tuning cost/latency is M06.
"""
from __future__ import annotations

import copy
import json
import time
from collections import Counter
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterable, Optional, Sequence

try:  # inside the installed `claudekit` package
    from .tool_exchange import ExchangeOutcome, ExchangePolicy, Status, ToolExchange, ToolProtocolError, Transcript
except ImportError:  # flat import from the M01 folder (notebooks)
    from tool_exchange import ExchangeOutcome, ExchangePolicy, Status, ToolExchange, ToolProtocolError, Transcript

SERVER_CALL_TYPES = ("server_tool_use", "mcp_tool_use")
PROGRAMMATIC_CALLER_PREFIX = "code_execution_"


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _dump(obj: Any) -> Any:
    if hasattr(obj, "model_dump"):
        return obj.model_dump(exclude_none=True)
    return obj


# ---------------------------------------------------------------------------
# Anatomy: what is in this response, and what does the protocol require next?
# ---------------------------------------------------------------------------
class TurnState(str, Enum):
    COMPLETE = "complete"                                    # end_turn / stop_sequence: nothing owed
    PAUSED = "paused"                                        # pause_turn: re-send the turn as-is, no user message
    AWAITING_CLIENT = "awaiting_client"                      # Claude called your tools directly
    AWAITING_CLIENT_SERVER_PENDING = "awaiting_client_server_pending"   # ... and a server call waits on them
    AWAITING_PROGRAMMATIC = "awaiting_programmatic"          # code in the sandbox is paused on your tools
    TRUNCATED = "truncated"                                  # max_tokens / context window: inputs may be cut
    REFUSED = "refused"


@dataclass
class ServerCall:
    id: str
    name: str
    input: Any
    result_type: Optional[str] = None       # e.g. bash_code_execution_tool_result; None = pending
    error_code: Optional[str] = None        # tool-level error inside a 200 response
    return_code: Optional[int] = None       # code execution: non-zero = the code failed
    caller: Optional[str] = None            # nested call made from code (e.g. dynamic filtering)

    @property
    def pending(self) -> bool:
        return self.result_type is None


@dataclass
class TurnAnatomy:
    stop_reason: Optional[str]
    client_calls: list = field(default_factory=list)          # tool_use, caller direct
    programmatic_calls: list = field(default_factory=list)    # tool_use, caller code_execution_*
    server_calls: dict[str, ServerCall] = field(default_factory=dict)
    resolved_earlier: list[str] = field(default_factory=list) # results for server calls from a previous response
    tool_references: list[str] = field(default_factory=list)
    container_id: Optional[str] = None
    n_text: int = 0
    n_thinking: int = 0

    @property
    def pending_server_ids(self) -> list[str]:
        return [c.id for c in self.server_calls.values() if c.pending]

    @property
    def errors(self) -> list[str]:
        out = []
        for c in self.server_calls.values():
            if c.error_code:
                out.append(f"{c.name}: error_code={c.error_code}")
            elif c.return_code not in (None, 0):
                out.append(f"{c.name}: return_code={c.return_code}")
        return out

    @property
    def state(self) -> TurnState:
        s = self.stop_reason
        if s == "pause_turn":
            return TurnState.PAUSED
        if s in ("max_tokens", "model_context_window_exceeded"):
            return TurnState.TRUNCATED
        if s == "refusal":
            return TurnState.REFUSED
        if s == "tool_use":
            if self.programmatic_calls and not self.client_calls:
                return TurnState.AWAITING_PROGRAMMATIC
            if self.pending_server_ids:
                return TurnState.AWAITING_CLIENT_SERVER_PENDING
            return TurnState.AWAITING_CLIENT
        return TurnState.COMPLETE

    @property
    def may_add_text(self) -> bool:
        """Can the user message that answers this turn carry text after the tool results?"""
        return self.state is TurnState.AWAITING_CLIENT

    @property
    def needs_container(self) -> bool:
        return self.state is TurnState.AWAITING_PROGRAMMATIC or (self.container_id is not None
                                                                 and self.state is TurnState.PAUSED)

    @property
    def next_step(self) -> str:
        return {
            TurnState.COMPLETE: "nothing owed; a new user message starts the next turn",
            TurnState.PAUSED: "append the response unchanged as an assistant message, add NO user message, "
                              "re-send with the same tools (and the container id)",
            TurnState.AWAITING_CLIENT: "run the client calls; one user message with a tool_result per call "
                                       "(text allowed after the results)",
            TurnState.AWAITING_CLIENT_SERVER_PENDING: "run the client calls; user message with ONLY tool_result "
                                                      "blocks (text ends the turn early -> 400); keep the same "
                                                      "tools so the waiting server tool still exists",
            TurnState.AWAITING_PROGRAMMATIC: "run the calls; user message with ONLY text tool_results; "
                                             "the container id is REQUIRED",
            TurnState.TRUNCATED: "execute nothing; retry with a higher max_tokens",
            TurnState.REFUSED: "execute nothing from this turn",
        }[self.state]

    def summary(self) -> str:
        lines = [f"stop_reason={self.stop_reason!r} -> state={self.state.value}"]
        for c in self.server_calls.values():
            status = "PENDING" if c.pending else c.result_type
            extra = "".join(f" {k}={v}" for k, v in (("error_code", c.error_code), ("return_code", c.return_code),
                                                       ("caller", c.caller)) if v is not None)
            lines.append(f"  server   {c.id[:20]}… {c.name:<28} -> {status}{extra}")
        for b in self.client_calls:
            lines.append(f"  client   {_get(b, 'id')[:20]}… {_get(b, 'name')}")
        for b in self.programmatic_calls:
            caller = _get(_get(b, "caller"), "tool_id")
            lines.append(f"  program  {_get(b, 'id')[:20]}… {_get(b, 'name')}  (called by {caller[:20]}…)")
        if self.resolved_earlier:
            lines.append(f"  results for earlier server calls: {self.resolved_earlier}")
        if self.tool_references:
            lines.append(f"  tools discovered: {self.tool_references}")
        if self.container_id:
            lines.append(f"  container: {self.container_id}")
        lines.append(f"  next: {self.next_step}")
        return "\n".join(lines)


def anatomy(message: Any, open_server_ids: Iterable[str] = ()) -> TurnAnatomy:
    """Classify every block of a response. `open_server_ids` are server calls left pending by the
    previous response of the same turn: their result blocks arrive at the start of this one."""
    a = TurnAnatomy(stop_reason=_get(message, "stop_reason"))
    container = _get(message, "container")
    a.container_id = _get(container, "id") if container is not None else None
    open_ids = set(open_server_ids)
    for b in _get(message, "content") or []:
        t = _get(b, "type")
        if t in SERVER_CALL_TYPES:
            caller = _get(b, "caller")
            caller_type = _get(caller, "type")
            a.server_calls[_get(b, "id")] = ServerCall(_get(b, "id"), _get(b, "name"), _get(b, "input"),
                                                        caller=None if caller_type in (None, "direct") else caller_type)
        elif t == "tool_use":
            caller_type = _get(_get(b, "caller"), "type") or "direct"
            (a.programmatic_calls if caller_type.startswith(PROGRAMMATIC_CALLER_PREFIX) else a.client_calls).append(b)
        elif t and t.endswith("_tool_result") and t != "tool_result":
            tid = _get(b, "tool_use_id")
            content = _dump(_get(b, "content"))
            err = content.get("error_code") if isinstance(content, dict) else None
            rc = content.get("return_code") if isinstance(content, dict) else None
            refs = content.get("tool_references") if isinstance(content, dict) else None
            if refs:
                a.tool_references += [r.get("tool_name") for r in refs]
            if tid in a.server_calls:
                call = a.server_calls[tid]
                call.result_type, call.error_code, call.return_code = t, err, rc
            elif tid in open_ids:
                a.resolved_earlier.append(tid)
        elif t == "text":
            a.n_text += 1
        elif t in ("thinking", "redacted_thinking"):
            a.n_thinking += 1
    return a


# ---------------------------------------------------------------------------
# Usage accounting across the responses of one turn
# ---------------------------------------------------------------------------
@dataclass
class UsageLedger:
    responses: int = 0
    sampled: int = 0                 # responses where the model actually ran (input or output tokens > 0)
    zero_token: int = 0              # e.g. programmatic resumes: code continued, no model sampling
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_write: int = 0
    seconds: float = 0.0
    server_counters: Counter = field(default_factory=Counter)   # usage.server_tool_use (billed per request)
    server_calls: Counter = field(default_factory=Counter)      # counted from the blocks, by tool name
    client_calls: int = 0
    programmatic_calls: int = 0
    containers: set = field(default_factory=set)

    def add(self, message: Any, seconds: float = 0.0) -> None:
        u = _get(message, "usage")
        inp, out = _get(u, "input_tokens", 0) or 0, _get(u, "output_tokens", 0) or 0
        self.responses += 1
        self.sampled += int(inp > 0 or out > 0)
        self.zero_token += int(inp == 0 and out == 0)
        self.input_tokens += inp
        self.output_tokens += out
        self.cache_read += _get(u, "cache_read_input_tokens", 0) or 0
        self.cache_write += _get(u, "cache_creation_input_tokens", 0) or 0
        self.seconds += seconds
        stu = _dump(_get(u, "server_tool_use")) or {}
        for k, v in (stu.items() if isinstance(stu, dict) else []):
            if isinstance(v, int):
                self.server_counters[k] += v
        a = anatomy(message)
        for c in a.server_calls.values():
            self.server_calls[c.name] += 1
        self.client_calls += len(a.client_calls)
        self.programmatic_calls += len(a.programmatic_calls)
        if a.container_id:
            self.containers.add(a.container_id)

    def summary(self) -> str:
        return (f"responses={self.responses} (model sampled {self.sampled}, zero-token {self.zero_token})  "
                f"input={self.input_tokens:,} output={self.output_tokens:,} cache_read={self.cache_read:,}  "
                f"{self.seconds:.1f}s\n"
                f"  calls: client={self.client_calls} programmatic={self.programmatic_calls} "
                f"server={dict(self.server_calls)}\n"
                f"  usage.server_tool_use={dict(self.server_counters)}  containers={len(self.containers)}")


# ---------------------------------------------------------------------------
# Declarations helpers
# ---------------------------------------------------------------------------
def programmatic(tools: Sequence[dict], names: Iterable[str], *, caller: str = "code_execution_20260120",
                 direct: bool = False) -> list[dict]:
    """Make some client tools callable from code execution. strict is dropped: the API rejects
    strict tools with a code_execution caller, so the invocation validator is the only schema check."""
    names, out = set(names), []
    for t in tools:
        t = copy.deepcopy(t)
        if t.get("name") in names:
            t.pop("strict", None)
            t["allowed_callers"] = [caller] + (["direct"] if direct else [])
        out.append(t)
    return out


def defer(tools: Sequence[dict], *, keep: Iterable[str] = ()) -> list[dict]:
    """Set defer_loading on every client tool except `keep` (server tools are left alone)."""
    keep = set(keep)
    return [t if ("type" in t or t.get("name") in keep) else {**t, "defer_loading": True} for t in tools]


# ---------------------------------------------------------------------------
# The exchange, server-aware
# ---------------------------------------------------------------------------
@dataclass
class StepRecord:
    state: TurnState
    action: str
    records: list = field(default_factory=list)


@dataclass
class ServerTurnOutcome:
    status: Status
    steps: list[StepRecord]
    response: Any
    ledger: UsageLedger
    reason: str = ""

    @property
    def text(self) -> str:
        return "".join(_get(b, "text", "") for b in (_get(self.response, "content") or []) if _get(b, "type") == "text")

    def summary(self) -> str:
        lines = [f"status={self.status.value}" + (f"  ({self.reason})" if self.reason else "")]
        compact: list[str] = []
        for s in self.steps:
            item = f"{s.state.value}:{s.action}" + (f"[{len(s.records)}]" if s.records else "")
            if compact and compact[-1].split(" ×")[0] == item:
                n = int(compact[-1].split(" ×")[1]) + 1 if " ×" in compact[-1] else 2
                compact[-1] = f"{item} ×{n}"
            else:
                compact.append(item)
        lines.append("  steps: " + " → ".join(compact))
        bad = [r for s in self.steps for r in s.records if r.is_error]
        for r in bad:
            lines.append(f"  ! {r.status} {r.name}: {r.reason[:120]}")
        lines.append("  " + self.ledger.summary().replace("\n", "\n  "))
        return "\n".join(lines)


class ServerAwareExchange(ToolExchange):
    """ToolExchange for requests that also declare server tools.

    Automatically continues what the protocol requires inside ONE assistant turn:
      * pause_turn             -> re-send the turn (no user message), same tools, same container
      * programmatic calls     -> validate, run, return text-only results, container id required
    and answers ONE batch of Claude's DIRECT client calls (mixed or not). If Claude then asks for
    more direct calls, it returns NEEDS_ANOTHER_ROUND: going round again is the loop's call (M03).
    """

    def __init__(self, client: Any, registry: Any, toolset: Any, *, server_tools: Sequence[dict],
                 wire_tools: Optional[Sequence[dict]] = None, policy: ExchangePolicy = ExchangePolicy(),
                 max_continuations: int = 60, input_token_budget: Optional[int] = None):
        super().__init__(client, registry, toolset, policy)
        self.tools = list(wire_tools if wire_tools is not None else toolset.tools) + list(server_tools)
        self.max_continuations = max_continuations
        self.input_token_budget = input_token_budget
        self.container: Optional[str] = None
        self.ledger = UsageLedger()

    def transcript(self, system: str = "", *, thinking: Optional[dict] = None,
                   output_config: Optional[dict] = None) -> Transcript:
        return Transcript(model=self.toolset.model, system=system, tools=self.tools, thinking=thinking,
                          output_config=output_config)

    def create(self, tx: Transcript, *, max_tokens: int, **extra: Any) -> Any:
        if self.container:
            extra.setdefault("container", self.container)
        t0 = time.monotonic()
        msg = self.client.messages.create(**tx.request(max_tokens=max_tokens, **extra))
        self.ledger.add(msg, time.monotonic() - t0)
        cid = _get(_get(msg, "container"), "id")
        if cid:
            self.container = cid
        return msg

    def _answer_calls(self, tx: Transcript, message: Any) -> list:
        records, _ = self.execute(message)
        for r in records:                                    # programmatic results: text only
            if not isinstance(r.content, str) and r.content is not None:
                r.content = json.dumps(r.content, ensure_ascii=False)
        self._append_once(tx, message)
        tx.append_tool_results([r.as_tool_result() for r in records])     # never any text here
        problems = tx.verify()
        if problems:
            raise ToolProtocolError("; ".join(problems))
        return records

    def finish_turn(self, tx: Transcript, message: Any, *, max_tokens: int) -> ServerTurnOutcome:
        steps: list[StepRecord] = []
        open_ids: list[str] = []
        direct_rounds = 0
        for _ in range(self.max_continuations + 1):
            a = anatomy(message, open_ids)
            if a.container_id:
                self.container = a.container_id
            st = a.state
            if st is TurnState.COMPLETE:
                self._append_once(tx, message)
                steps.append(StepRecord(st, "done"))
                return ServerTurnOutcome(Status.ANSWERED, steps, message, self.ledger)
            if st in (TurnState.TRUNCATED, TurnState.REFUSED):
                steps.append(StepRecord(st, "stop"))
                return ServerTurnOutcome(Status.NOT_EXECUTED, steps, message, self.ledger, reason=a.next_step)
            if self.input_token_budget and self.ledger.input_tokens >= self.input_token_budget:
                steps.append(StepRecord(st, "budget"))
                return ServerTurnOutcome(Status.CONTINUATION_STOPPED, steps, message, self.ledger,
                                         reason=f"input-token budget {self.input_token_budget:,} reached; turn still open")
            if st is TurnState.PAUSED:
                self._append_once(tx, message)                # as-is, no user message
                steps.append(StepRecord(st, "resume"))
            elif st is TurnState.AWAITING_PROGRAMMATIC:
                steps.append(StepRecord(st, "results", self._answer_calls(tx, message)))
            else:                                             # AWAITING_CLIENT(_SERVER_PENDING): a model decision
                if direct_rounds >= 1:
                    self._append_once(tx, message)
                    steps.append(StepRecord(st, "hand back"))
                    return ServerTurnOutcome(Status.NEEDS_ANOTHER_ROUND, steps, message, self.ledger)
                direct_rounds += 1
                steps.append(StepRecord(st, "results", self._answer_calls(tx, message)))
            open_ids = a.pending_server_ids
            message = self.create(tx, max_tokens=max_tokens, tool_choice={"type": "auto"})
        return ServerTurnOutcome(Status.CONTINUATION_STOPPED, steps, message, self.ledger,
                                 reason=f"more than {self.max_continuations} continuations; turn still open")
