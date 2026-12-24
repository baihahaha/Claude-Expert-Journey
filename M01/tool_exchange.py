"""
tool_exchange.py

One bounded client-side tool-use round trip for the Claude Messages API.
Builds on tool_contract.py (ToolSpec, ToolCompiler, InvocationValidator).

    assistant Message with tool_use blocks
        │  1. termination gate      max_tokens / refusal / pause_turn  ->  execute nothing
        │  2. invocation validator  every call checked (L1-L4) + per-call batch policy
        │  3. bounded execution     call cap, per-call timeout, result-size cap, no tracebacks
        │  4. one user message      one tool_result per tool_use, same order, results first
        │  5. one continuation      same system / tools / thinking; tool_choice back to auto
        ▼
    ExchangeOutcome  (ANSWERED | NEEDS_ANOTHER_ROUND | CONTINUATION_STOPPED | NO_TOOL_CALLS | NOT_EXECUTED)

Scope (MECE): exactly ONE round trip. If Claude asks for more tools in the continuation, the
outcome says NEEDS_ANOTHER_ROUND and the caller decides. Loops, retries and scheduling are M03.
Real tool backends are M04. Who may call what (authorization) is M07.

Usage:
    registry = ToolRegistry()
    registry.register(DESCRIBE_SPEC, describe_handler, timeout_s=5)
    toolset  = registry.compile(model="claude-haiku-5-5")
    tx       = Transcript(model=toolset.model, system=SYSTEM, tools=toolset.tools, thinking={"type": "adaptive"})
    tx.user("What columns does sales.orders have?")
    first    = client.messages.create(**tx.request(), tool_choice=toolset.tool_choice, max_tokens=2000)
    outcome  = ToolExchange(client, registry, toolset).run(tx, first, max_tokens=2000)
    print(outcome.summary())
"""
from __future__ import annotations

import copy
import hashlib
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Optional, Sequence

from pydantic import BaseModel

try:  # inside the installed `claudekit` package
    from .tool_contract import (CompiledToolset, InvocationReport, InvocationValidator, LintIssue, Selection,
                                ToolCompiler, ToolSpec)
except ImportError:  # flat import from the M01 folder (notebooks)
    from tool_contract import (CompiledToolset, InvocationReport, InvocationValidator, LintIssue, Selection,
                               ToolCompiler, ToolSpec)

THINKING_TYPES = ("thinking", "redacted_thinking")


class ToolProtocolError(RuntimeError):
    """The conversation would break the tool-use protocol. Raised before any API call."""


class ToolFailure(Exception):
    """Raise this from a handler for an EXPECTED failure.

    `message` goes to Claude as an is_error tool_result, so write it for Claude: what went wrong
    and what to do next. Put anything internal (hosts, stack traces, SQL plans) in `internal`:
    it is logged on the CallRecord and never sent to the model.
    """

    def __init__(self, message: str, *, kind: str = "failed", retryable: bool = False, internal: str = ""):
        super().__init__(message)
        self.message, self.kind, self.retryable, self.internal = message, kind, retryable, internal


# ---------------------------------------------------------------------------
# Registry: a ToolSpec (contract) bound to a handler (implementation) and its limits
# ---------------------------------------------------------------------------
Handler = Callable[[BaseModel], Any]


@dataclass(frozen=True)
class ToolBinding:
    spec: ToolSpec
    handler: Handler
    timeout_s: Optional[float] = None          # None -> ExchangePolicy.timeout_s
    max_result_chars: Optional[int] = None     # None -> ExchangePolicy.max_result_chars


class ToolRegistry:
    """Declarations (for the model) and handlers (for your code) in one place, so they can't drift."""

    def __init__(self) -> None:
        self._bindings: dict[str, ToolBinding] = {}

    def register(self, spec: ToolSpec, handler: Handler, *, timeout_s: Optional[float] = None,
                 max_result_chars: Optional[int] = None) -> None:
        if spec.name in self._bindings:
            raise ValueError(f"tool {spec.name!r} is already registered")
        self._bindings[spec.name] = ToolBinding(spec, handler, timeout_s, max_result_chars)

    def tool(self, spec: ToolSpec, **limits: Any) -> Callable[[Handler], Handler]:
        """Decorator form of register()."""
        def wrap(fn: Handler) -> Handler:
            self.register(spec, fn, **limits)
            return fn
        return wrap

    def binding(self, name: str) -> Optional[ToolBinding]:
        return self._bindings.get(name)

    @property
    def specs(self) -> list[ToolSpec]:
        return [b.spec for b in self._bindings.values()]

    def lint(self) -> list[LintIssue]:
        issues = ToolCompiler(self.specs).lint()
        for b in self._bindings.values():
            if not callable(b.handler):
                issues.append(LintIssue("error", b.spec.name, "handler is not callable"))
            if b.spec.side_effect == "write" and (b.timeout_s is None or b.timeout_s > 30):
                issues.append(LintIssue("warning", b.spec.name, "write tool without a short explicit timeout"))
        return issues

    def compile(self, **kwargs: Any) -> CompiledToolset:
        return ToolCompiler(self.specs).compile(**kwargs)


# ---------------------------------------------------------------------------
# Transcript: append-only conversation state (the API is stateless; this is the state)
# ---------------------------------------------------------------------------
def _block_dict(block: Any) -> dict:
    if isinstance(block, dict):
        return copy.deepcopy(block)
    if hasattr(block, "model_dump"):
        return block.model_dump(exclude_none=True)        # SDK pydantic block -> exact wire dict
    return copy.deepcopy(vars(block))                     # look-alike objects in offline tests


def _content_dicts(content: Any) -> Any:
    if isinstance(content, str):
        return content
    return [_block_dict(b) for b in content]


def _digest(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def check_protocol(messages: Sequence[dict]) -> list[str]:
    """Offline lint of a message list against the client-tool protocol. Mirrors the API's 400s."""
    problems: list[str] = []
    for i, msg in enumerate(messages):
        content = msg.get("content")
        blocks = content if isinstance(content, list) else []
        uses = [b["id"] for b in blocks if b.get("type") == "tool_use"]
        if msg.get("role") == "assistant" and uses:
            if i + 1 >= len(messages):
                problems.append(f"messages.{i}: tool_use {uses} has no tool_result yet (pending)")
                continue
            nxt = messages[i + 1]
            nblocks = nxt.get("content") if isinstance(nxt.get("content"), list) else []
            if nxt.get("role") != "user":
                problems.append(f"messages.{i + 1}: must be the user message with the tool results")
                continue
            lead = []
            for b in nblocks:                                  # tool_result blocks must come FIRST
                if b.get("type") != "tool_result":
                    break
                lead.append(b["tool_use_id"])
            later = [b["tool_use_id"] for b in nblocks[len(lead):] if b.get("type") == "tool_result"]
            if later:
                problems.append(f"messages.{i + 1}: tool_result after other content {later} (results must come first)")
            got = lead + later
            missing = [u for u in uses if u not in got]
            unknown = [g for g in got if g not in uses]
            dupes = sorted({g for g in got if got.count(g) > 1})
            if missing:
                problems.append(f"messages.{i + 1}: no tool_result for {missing}")
            if unknown:
                problems.append(f"messages.{i + 1}: tool_result for unknown id {unknown}")
            if dupes:
                problems.append(f"messages.{i + 1}: more than one tool_result for {dupes}")
        if msg.get("role") == "user" and blocks and not (i > 0 and messages[i - 1].get("role") == "assistant"
                                                         and any(b.get("type") == "tool_use"
                                                                 for b in (messages[i - 1].get("content") or [])
                                                                 if isinstance(b, dict))):
            stray = [b["tool_use_id"] for b in blocks if b.get("type") == "tool_result"]
            if stray:
                problems.append(f"messages.{i}: tool_result {stray} does not follow an assistant tool_use")
    return problems


def compare_echo(original: Any, sent: dict) -> list[str]:
    """Compare an assistant message as RECEIVED with the copy you are about to SEND back.

    The API rejects a tampered signature (400) but accepts a missing thinking block silently:
    the reasoning is lost with no error. This check catches both, before the request.
    """
    got = _content_dicts(original.content if hasattr(original, "content") else original["content"])
    out = sent["content"] if isinstance(sent["content"], list) else []
    problems: list[str] = []
    th_got = [b for b in got if b["type"] in THINKING_TYPES]
    th_out = [b for b in out if b.get("type") in THINKING_TYPES]
    if len(th_out) < len(th_got):
        problems.append(f"{len(th_got) - len(th_out)} thinking block(s) dropped "
                        "(no API error: the reasoning is silently lost)")
    for a, b in zip(th_got, th_out):
        if a.get("signature") != b.get("signature") or a.get("data") != b.get("data"):
            problems.append("thinking signature/data changed (the API returns 400)")
        elif a.get("thinking") != b.get("thinking"):
            problems.append("thinking text changed (send blocks back exactly as received)")
    if [b["type"] for b in got] != [b.get("type") for b in out]:
        problems.append(f"block order/types changed: {[b['type'] for b in got]} -> {[b.get('type') for b in out]}")
    uses_got = {b["id"]: b for b in got if b["type"] == "tool_use"}
    for b in out:
        if b.get("type") == "tool_use" and b.get("id") in uses_got and b.get("input") != uses_got[b["id"]]["input"]:
            problems.append(f"tool_use {b['id']} input was edited")
    return problems


@dataclass
class Transcript:
    """Append-only conversation state for one conversation.

    The three habits the docs ask for (needed for prompt caching AND for thinking blocks on
    models with preserved thinking, such as Haiku 5.5):
      1. send each assistant turn back exactly as received (append_assistant stores it verbatim)
      2. build system and tools once and send the same copy every time (frozen here)
      3. put every update in a new message at the end (there is no edit method)
    `verify()` detects code that broke these rules by mutating `messages` directly.
    """
    model: str
    system: str
    tools: list[dict]
    thinking: Optional[dict] = None
    output_config: Optional[dict] = None
    messages: list[dict] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.tools = copy.deepcopy(self.tools)
        self._head = _digest([self.system, self.tools])
        self._hashes: list[str] = []

    # -- appending -------------------------------------------------------
    def _append(self, msg: dict) -> None:
        self.messages.append(msg)
        self._hashes.append(_digest(msg))

    def user(self, text: str) -> None:
        if self.pending_tool_use_ids:
            raise ToolProtocolError(f"tool results are pending for {self.pending_tool_use_ids}; "
                                    "send them before (or together with, after them) any new user text")
        self._append({"role": "user", "content": text})

    def append_assistant(self, message: Any) -> dict:
        msg = {"role": "assistant", "content": _content_dicts(message.content)}
        self._append(msg)
        return msg

    def append_tool_results(self, results: Sequence[dict], text: Optional[str] = None) -> dict:
        pending = self.pending_tool_use_ids
        ids = [r["tool_use_id"] for r in results]
        if sorted(ids) != sorted(pending):
            raise ToolProtocolError(f"results {ids} do not answer exactly the pending tool_use ids {pending}")
        content = list(results) + ([{"type": "text", "text": text}] if text else [])   # results FIRST
        msg = {"role": "user", "content": content}
        self._append(msg)
        return msg

    # -- state -----------------------------------------------------------
    @property
    def pending_tool_use_ids(self) -> list[str]:
        if not self.messages or self.messages[-1]["role"] != "assistant":
            return []
        content = self.messages[-1]["content"]
        return [b["id"] for b in content if isinstance(b, dict) and b.get("type") == "tool_use"]

    @property
    def mid_turn(self) -> bool:
        """True while an assistant turn is still open (a tool call is pending or its results were just sent)."""
        if self.pending_tool_use_ids:
            return True
        last = self.messages[-1] if self.messages else None
        return bool(last and last["role"] == "user" and isinstance(last["content"], list)
                    and any(b.get("type") == "tool_result" for b in last["content"]))

    def set_thinking(self, thinking: Optional[dict]) -> None:
        """A tool-use loop is ONE assistant turn: change thinking only between turns.
        (Mid-turn, the API does not error; it silently turns thinking off for that request.)"""
        if self.mid_turn and thinking != self.thinking:
            raise ToolProtocolError("thinking config changed in the middle of a tool-use turn; "
                                    "finish the turn first (the API would silently disable thinking)")
        self.thinking = thinking

    def verify(self) -> list[str]:
        problems = []
        if _digest([self.system, self.tools]) != self._head:
            problems.append("system or tools changed after the conversation started "
                            "(cache miss; thinking blocks after it fail the prefix check)")
        for i, (msg, h) in enumerate(zip(self.messages, self._hashes)):
            if _digest(msg) != h:
                problems.append(f"messages.{i} was modified after it was sent "
                                "(every later thinking block is now bound to a different conversation)")
        if len(self.messages) != len(self._hashes):
            problems.append("messages were added or removed without the Transcript methods")
        return problems + check_protocol(self.messages)

    def request(self, **overrides: Any) -> dict:
        kw: dict[str, Any] = {"model": self.model, "messages": self.messages, "tools": self.tools}
        if self.system:
            kw["system"] = self.system
        if self.thinking is not None:
            kw["thinking"] = self.thinking
        if self.output_config is not None:
            kw["output_config"] = self.output_config
        kw.update(overrides)
        return kw


# ---------------------------------------------------------------------------
# Exchange: validate -> execute (bounded) -> tool_result message -> one continuation
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ExchangePolicy:
    timeout_s: float = 10.0               # per call, unless the binding overrides it
    max_result_chars: int = 20_000        # per result, unless the binding overrides it
    max_calls: int = 8                    # per assistant turn; extra calls get an is_error result
    max_workers: int = 4                  # read tools run concurrently


class Status(str, Enum):
    ANSWERED = "answered"                         # continuation ended the turn (end_turn)
    NEEDS_ANOTHER_ROUND = "needs_another_round"   # continuation asked for more tools: the caller decides (M03)
    CONTINUATION_STOPPED = "continuation_stopped" # continuation ended for another reason (max_tokens, refusal, ...)
    NO_TOOL_CALLS = "no_tool_calls"               # Claude answered in text: the turn is complete, nothing to run
    NOT_EXECUTED = "not_executed"                 # unsafe to run (truncated, refused, paused): nothing run or sent


@dataclass
class CallRecord:
    id: str
    name: str
    input: Any
    status: str                     # ok | rejected | failed | timeout | skipped
    content: Any = None             # exactly what was sent to Claude
    is_error: bool = False
    truncated: bool = False
    elapsed_ms: int = 0
    reason: str = ""                # why it was rejected / failed (also in content)
    internal: str = ""              # for your logs only; never sent

    def as_tool_result(self) -> dict:
        block: dict[str, Any] = {"type": "tool_result", "tool_use_id": self.id}
        if self.content is not None:
            block["content"] = self.content
        if self.is_error:
            block["is_error"] = True
        return block


@dataclass
class ExchangeOutcome:
    status: Status
    records: list[CallRecord]
    report: Optional[InvocationReport]
    response: Any = None
    reason: str = ""
    applied_edits: list = field(default_factory=list)

    @property
    def text(self) -> str:
        if self.response is None:
            return ""
        return "".join(getattr(b, "text", "") for b in self.response.content if getattr(b, "type", "") == "text")

    def summary(self) -> str:
        lines = [f"status={self.status.value}" + (f"  ({self.reason})" if self.reason else "")]
        for r in self.records:
            mark = {"ok": "✅", "rejected": "⛔", "failed": "❌", "timeout": "⏱️ ", "skipped": "⏭️ "}[r.status]
            flags = (" is_error" if r.is_error else "") + (" truncated" if r.truncated else "")
            lines.append(f"  {mark} {r.status:<8} {r.name}({json.dumps(r.input, ensure_ascii=False)[:70]})"
                         f"  {r.elapsed_ms}ms{flags}")
            if r.reason:
                lines.append(f"       -> {r.reason[:150]}")
        if self.response is not None:
            lines.append(f"  continuation: stop_reason={self.response.stop_reason!r} "
                         f"blocks={[b.type for b in self.response.content]}")
        return "\n".join(lines)


def _normalize(value: Any) -> Any:
    """Handler output -> tool_result content (a string, or a list of content blocks)."""
    if value is None or value == "":
        return "The tool ran successfully and returned no data."
    if isinstance(value, str):
        return value
    if isinstance(value, list) and value and all(isinstance(b, dict) and "type" in b for b in value):
        return value                                       # already content blocks (text/image/document/...)
    return json.dumps(value, ensure_ascii=False, default=str)


def _timed(handler: Handler, args: Any) -> tuple[Any, float]:
    """Run a handler and measure it inside the worker thread (not when the result is collected)."""
    t0 = time.monotonic()
    return handler(args), time.monotonic() - t0


def _cap(content: Any, limit: int) -> tuple[Any, bool]:
    def cut(s: str) -> str:
        return (s[:limit] + f"\n…[truncated: showing {limit:,} of {len(s):,} characters. Narrow the request "
                            "(fewer columns, a WHERE clause, an aggregate or a smaller max_rows) to see the rest.]")
    if isinstance(content, str):
        return (cut(content), True) if len(content) > limit else (content, False)
    truncated, out = False, []
    for b in content:
        if b.get("type") == "text" and len(b.get("text", "")) > limit:
            b, truncated = {**b, "text": cut(b["text"])}, True
        out.append(b)
    return out, truncated


class ToolExchange:
    """Runs ONE client-side round trip. Never loops; never raises for a tool failure (Claude gets an is_error)."""

    def __init__(self, client: Any, registry: ToolRegistry, toolset: CompiledToolset,
                 policy: ExchangePolicy = ExchangePolicy()):
        self.client, self.registry, self.toolset, self.policy = client, registry, toolset, policy
        self.validator = InvocationValidator(toolset)

    # -- 1. gate ---------------------------------------------------------
    @staticmethod
    def gate(message: Any) -> Optional[str]:
        """Reason not to execute anything from this message, or None."""
        stop = getattr(message, "stop_reason", None)
        has_calls = any(getattr(b, "type", None) == "tool_use" for b in message.content)
        if stop == "max_tokens":
            return "stop_reason=max_tokens: a tool_use input may be cut off; re-send the request with a higher max_tokens"
        if stop == "refusal":
            return "stop_reason=refusal: execute nothing from this turn"
        if stop == "pause_turn":
            return "stop_reason=pause_turn: a server tool paused; re-send the turn unchanged (M01.5.3)"
        if not has_calls:
            return f"no tool_use blocks (stop_reason={stop!r}); nothing to execute"
        if stop != "tool_use":
            return f"tool_use blocks present but stop_reason={stop!r}"
        return None

    # -- 2. per-call plan --------------------------------------------------
    def plan(self, report: InvocationReport) -> dict[str, str]:
        """Map call id -> rejection reason (written for Claude). Calls not in the map may run."""
        ts, reasons = self.toolset, {}
        for c in report.calls:
            if not c.ok:
                reasons[c.id] = (f"Invalid call ({c.layer}): " + "; ".join(c.problems) +
                                 ". Fix the arguments and call again, or explain the problem to the user.")
        for c in report.calls:
            if c.id in reasons:
                continue
            if ts.requested is Selection.DISABLED:
                reasons[c.id] = "Not executed: tools are disabled for this turn. Answer in plain text."
            elif ts.forced_tool and c.name != ts.forced_tool:
                reasons[c.id] = f"Not executed: only {ts.forced_tool} may be called in this turn."
        if len(report.calls) > 1:
            for c in report.calls:
                spec = ts.specs.get(c.name)
                if c.id not in reasons and spec and spec.side_effect == "write":
                    reasons[c.id] = (f"Not executed: {c.name} changes state, so it must be the only call in its turn. "
                                     "Use the other results first, then call it again on its own if it is still needed.")
        seen: dict[str, str] = {}
        for c in report.calls:
            key = c.name + json.dumps(c.input, sort_keys=True)
            if key in seen and c.id not in reasons:
                reasons[c.id] = f"Not executed: duplicate of call {seen[key]}; use that result."
            seen.setdefault(key, c.id)
        cap = min(self.policy.max_calls, ts.max_calls or self.policy.max_calls)
        for c in [c for c in report.calls if c.id not in reasons][cap:]:
            reasons[c.id] = (f"Skipped: at most {cap} tool calls run per turn. "
                             "Ask for fewer, broader calls, or continue with the results you have.")
        return reasons

    # -- 3. bounded execution ------------------------------------------------
    def execute(self, message: Any) -> tuple[list[CallRecord], InvocationReport]:
        report = self.validator.validate(message)
        reasons = self.plan(report)
        records: dict[str, CallRecord] = {}
        runnable = []
        for c in report.calls:
            if c.id in reasons:
                status = "skipped" if reasons[c.id].startswith("Skipped") else "rejected"
                records[c.id] = CallRecord(c.id, c.name, c.input, status, content=reasons[c.id],
                                           is_error=True, reason=reasons[c.id])
            else:
                runnable.append(c)

        pool = ThreadPoolExecutor(max_workers=max(1, self.policy.max_workers))
        started = {}
        futures = {}
        for c in runnable:
            b = self.registry.binding(c.name)
            if b is None:                                   # declared but no handler: a deployment bug
                records[c.id] = CallRecord(c.id, c.name, c.input, "failed", is_error=True,
                                           content=f"{c.name} is not available right now. Tell the user.",
                                           reason="no handler registered")
                continue
            started[c.id] = time.monotonic()
            futures[c.id] = (pool.submit(_timed, b.handler, c.args), b)
        for c in runnable:
            if c.id not in futures:
                continue
            fut, b = futures[c.id]
            timeout = b.timeout_s or self.policy.timeout_s
            limit = b.max_result_chars or self.policy.max_result_chars
            remaining = max(0.0, started[c.id] + timeout - time.monotonic())
            try:
                value, seconds = fut.result(timeout=remaining)
                content, truncated = _cap(_normalize(value), limit)
                rec = CallRecord(c.id, c.name, c.input, "ok", content=content, truncated=truncated,
                                 elapsed_ms=int(seconds * 1000))
            except FutureTimeout:
                msg = (f"{c.name} timed out after {timeout:g}s and was abandoned. The request is probably too "
                       "expensive: narrow it (filter, aggregate, fewer rows), or tell the user it is unavailable.")
                rec = CallRecord(c.id, c.name, c.input, "timeout", content=msg, is_error=True, reason=msg)
            except ToolFailure as e:
                rec = CallRecord(c.id, c.name, c.input, "failed", content=e.message, is_error=True,
                                 reason=f"{e.kind}: {e.message}", internal=e.internal)
            except Exception as e:                          # a bug: never send the traceback to the model
                ref = uuid.uuid4().hex[:8]
                msg = (f"{c.name} failed with an internal error (ref {ref}). This is not caused by your input; "
                       "do not retry the same call. Tell the user the tool is temporarily unavailable.")
                rec = CallRecord(c.id, c.name, c.input, "failed", content=msg, is_error=True,
                                 reason=msg, internal=f"{type(e).__name__}: {e}")
            if rec.status != "ok":
                rec.elapsed_ms = int((time.monotonic() - started[c.id]) * 1000)
            records[c.id] = rec
        pool.shutdown(wait=False, cancel_futures=True)     # a timed-out thread may still finish in the background
        return [records[c.id] for c in report.calls], report   # same order as the tool_use blocks

    # -- 4 + 5. results message and ONE continuation -------------------------
    @staticmethod
    def _append_once(transcript: Transcript, message: Any) -> None:
        """Append the assistant message unless it is already the last message (a previous run() added it)."""
        last = transcript.messages[-1] if transcript.messages else None
        if not (last and last["role"] == "assistant" and last["content"] == _content_dicts(message.content)):
            transcript.append_assistant(message)

    def run(self, transcript: Transcript, message: Any, *, max_tokens: int, note: Optional[str] = None,
            betas: Optional[list[str]] = None, **extra: Any) -> ExchangeOutcome:
        why = self.gate(message)
        if why:
            report = self.validator.validate(message)
            if not report.calls and getattr(message, "stop_reason", None) in ("end_turn", "stop_sequence"):
                self._append_once(transcript, message)       # a complete text answer belongs in the history
                return ExchangeOutcome(Status.NO_TOOL_CALLS, [], report, response=message, reason=why)
            return ExchangeOutcome(Status.NOT_EXECUTED, [], report, reason=why)

        records, report = self.execute(message)
        self._append_once(transcript, message)               # verbatim: thinking, text and tool_use blocks
        transcript.append_tool_results([r.as_tool_result() for r in records], text=note)
        problems = transcript.verify()
        if problems:
            raise ToolProtocolError("; ".join(problems))

        choice = {"type": "auto"}                            # never re-force a tool in the continuation
        if self.toolset.tool_choice.get("disable_parallel_tool_use"):
            choice["disable_parallel_tool_use"] = True
        kwargs = transcript.request(tool_choice=choice, max_tokens=max_tokens, **extra)
        if betas:
            response = self.client.beta.messages.create(betas=betas, **kwargs)
        else:
            response = self.client.messages.create(**kwargs)
        transcript.append_assistant(response)

        cm = getattr(response, "context_management", None)
        edits = list(getattr(cm, "applied_edits", None) or [])
        status = {"end_turn": Status.ANSWERED, "tool_use": Status.NEEDS_ANOTHER_ROUND}.get(
            response.stop_reason, Status.CONTINUATION_STOPPED)
        return ExchangeOutcome(status, records, report, response=response, applied_edits=edits)
