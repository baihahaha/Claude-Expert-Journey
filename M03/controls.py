"""controls: deterministic enforcement, human checkpoints and handoffs for AgentLoop (M03.3).

A prompt is a request; a hook is a control. `ControlledLoop` runs every tool call through code
before and after execution:

    tool_use batch
      │ pre-tool hooks  ─► ALLOW | MODIFY (normalized input) | DENY (is_error result, model adapts)
      │                   | ASK (human approval)  ─► approver callback now, or PAUSE: AgentRun(AWAITING_APPROVAL)
      │ execute allowed calls (claudekit ToolExchange: validation, timeouts, caps)
      │ post-tool hooks ─► normalize / redact / stamp provenance on results
      │ escalation rules ─► ESCALATED + structured Handoff (facts from the trace, not from the model)
      ▼ continue the loop                              resume(run, {call_id: decision}) ─► continue

Precedence when several pre-hooks speak: DENY > ASK > MODIFY > ALLOW. Every decision is logged
(`state.extra["decisions"]`): the audit trail of what was allowed, changed, blocked and approved.

Where gates *should* go (which actions, which risk thresholds) is policy, M07.5. This module is the
mechanism.
"""
from __future__ import annotations

import copy
import json
import re
import time
from dataclasses import asdict, dataclass, field
from enum import Enum
from types import SimpleNamespace
from typing import Any, Callable, Iterable, Optional

from claudekit.tool_exchange import CallRecord, Transcript

try:
    from .agent_loop import AgentLoop, AgentRun, LoopState, StopReason, Turn, _text
except ImportError:
    from agent_loop import AgentLoop, AgentRun, LoopState, StopReason, Turn, _text


# --------------------------------------------------------------------------- #
# Decisions
# --------------------------------------------------------------------------- #

class Verdict(str, Enum):
    ALLOW = "allow"
    MODIFY = "modify"
    ASK = "ask"
    DENY = "deny"


_RANK = {Verdict.ALLOW: 0, Verdict.MODIFY: 1, Verdict.ASK: 2, Verdict.DENY: 3}


@dataclass(frozen=True)
class Decision:
    verdict: Verdict
    reason: str = ""
    new_input: Optional[dict] = None
    hook: str = ""
    by: str = "policy"                    # policy | human:<name>


def allow(reason: str = "", **kw: Any) -> Decision:
    return Decision(Verdict.ALLOW, reason, **kw)


def deny(reason: str, **kw: Any) -> Decision:
    return Decision(Verdict.DENY, reason, **kw)


def ask(reason: str, **kw: Any) -> Decision:
    return Decision(Verdict.ASK, reason, **kw)


def modify(new_input: dict, reason: str, **kw: Any) -> Decision:
    return Decision(Verdict.MODIFY, reason, new_input, **kw)


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    input: dict


class RunView:
    """Read-only view of the run for hooks and rules."""

    def __init__(self, st: LoopState):
        self._st = st

    @property
    def user_text(self) -> str:
        return self._st.user_text

    @property
    def executed(self) -> list:
        return list(self._st.executed)

    def succeeded(self, tool: str, **match: Any) -> bool:
        """True if `tool` ran successfully earlier with inputs matching all `match` values (case-insensitive strings)."""
        def eq(a, b):
            return a.lower() == b.lower() if isinstance(a, str) and isinstance(b, str) else a == b
        return any(n == tool and all(eq(i.get(k), v) for k, v in match.items()) for n, i, _, _ in self._st.executed)

    @property
    def denials(self) -> int:
        return sum(1 for d in self._st.extra.get("decisions", []) if d["verdict"] == "deny")


PreHook = Callable[[ToolCall, RunView], Optional[Decision]]
PostHook = Callable[[ToolCall, CallRecord, RunView], Optional[Any]]     # returns new content, or None to keep


def _named(fn, name):
    fn.hook_name = name
    return fn


# --------------------------------------------------------------------------- #
# Built-in pre-tool hooks
# --------------------------------------------------------------------------- #

def require_prior(tool: str, prereq: str, *, same: tuple = ("company_id",), **prereq_input: Any) -> PreHook:
    """Prerequisite gate: `tool` may run only after `prereq` succeeded for the same values of `same` keys
    (and with `prereq_input`, e.g. section="liquidity")."""
    def hook(call: ToolCall, view: RunView) -> Optional[Decision]:
        if call.name != tool:
            return None
        keys = {k: call.input.get(k) for k in same}
        if view.succeeded(prereq, **keys, **prereq_input):
            return None
        args = ", ".join(f"{k}={v!r}" for k, v in {**keys, **prereq_input}.items())
        return deny(f"{tool} requires a successful {prereq}({args}) earlier in this task. Call it first, "
                    f"then base the action on what it returns.", hook=f"require_prior:{prereq}")
    return _named(hook, f"require_prior({tool}<-{prereq})")


def threshold(tool: str, field_name: str, *, ask_above: float, deny_above: Optional[float] = None) -> PreHook:
    """Numeric limit: above `deny_above` blocked outright; above `ask_above` needs human approval."""
    def hook(call: ToolCall, view: RunView) -> Optional[Decision]:
        if call.name != tool:
            return None
        v = call.input.get(field_name)
        if not isinstance(v, (int, float)):
            return None
        if deny_above is not None and v > deny_above:
            return deny(f"{field_name}={v:g} exceeds the hard limit of {deny_above:g}; the agent cannot submit it. "
                        f"Tell the user it needs the credit committee.", hook=f"threshold:{field_name}")
        if v > ask_above:
            return ask(f"{field_name}={v:g} is above the {ask_above:g} approval threshold", hook=f"threshold:{field_name}")
        return None
    return _named(hook, f"threshold({tool}.{field_name})")


def require_approval(*tools: str, reason: str = "irreversible action") -> PreHook:
    def hook(call: ToolCall, view: RunView) -> Optional[Decision]:
        return ask(reason, hook="require_approval") if call.name in tools else None
    return _named(hook, f"require_approval({', '.join(tools)})")


def block_tools(*tools: str, reason: str) -> PreHook:
    def hook(call: ToolCall, view: RunView) -> Optional[Decision]:
        return deny(reason, hook="block_tools") if call.name in tools else None
    return _named(hook, f"block_tools({', '.join(tools)})")


def normalize_input(tool: str, fn: Callable[[dict], dict], reason: str) -> PreHook:
    def hook(call: ToolCall, view: RunView) -> Optional[Decision]:
        if call.name != tool:
            return None
        new = fn(copy.deepcopy(call.input))
        return modify(new, reason, hook="normalize_input") if new != call.input else None
    return _named(hook, f"normalize_input({tool})")


# --------------------------------------------------------------------------- #
# Built-in post-tool hooks
# --------------------------------------------------------------------------- #

def stamp_provenance(source: Callable[[ToolCall], str], tools: Iterable[str] = ()) -> PostHook:
    tools = set(tools)

    def hook(call: ToolCall, rec: CallRecord, view: RunView) -> Optional[Any]:
        if tools and call.name not in tools or not isinstance(rec.content, str):
            return None
        return f"[source: {source(call)}]\n{rec.content}"
    return _named(hook, "stamp_provenance")


def redact(pattern: str, replacement: str = "[REDACTED]", tools: Iterable[str] = ()) -> PostHook:
    rx, tools = re.compile(pattern), set(tools)

    def hook(call: ToolCall, rec: CallRecord, view: RunView) -> Optional[Any]:
        if tools and call.name not in tools or not isinstance(rec.content, str):
            return None
        new = rx.sub(replacement, rec.content)
        return new if new != rec.content else None
    return _named(hook, f"redact(/{pattern}/)")


def transform(tool: str, fn: Callable[[str], Any]) -> PostHook:
    """Result normalization for one tool (e.g. a legacy format -> clean JSON)."""
    def hook(call: ToolCall, rec: CallRecord, view: RunView) -> Optional[Any]:
        if call.name != tool or not isinstance(rec.content, str):
            return None
        return fn(rec.content)
    return _named(hook, f"transform({tool})")


# --------------------------------------------------------------------------- #
# Escalation
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class EscalationRule:
    name: str
    check: Callable[[RunView, list], Optional[str]]       # (view, records of this round) -> reason or None


def escalate_on_result(tool: str, pattern: str, reason: str) -> EscalationRule:
    rx = re.compile(pattern, re.I)

    def check(view: RunView, records: list) -> Optional[str]:
        for r in records:
            if r.name == tool and r.status == "ok" and isinstance(r.content, str) and rx.search(r.content):
                return f"{reason} ({tool} {json.dumps(r.input)} matched /{pattern}/)"
        return None
    return EscalationRule(f"result:{tool}~{pattern}", check)


def escalate_on_denials(n: int) -> EscalationRule:
    def check(view: RunView, records: list) -> Optional[str]:
        return f"{view.denials} policy denials in this task (limit {n}): the agent keeps attempting blocked actions" \
            if view.denials >= n else None
    return EscalationRule(f"denials>={n}", check)


def escalate_on_request(pattern: str = r"\b(human|person|someone|agent|representative)\b.*\b(talk|speak)|\b(talk|speak)\b.*\b(human|person|someone)") -> EscalationRule:
    rx = re.compile(pattern, re.I)

    def check(view: RunView, records: list) -> Optional[str]:
        return "the user asked for a human" if rx.search(view.user_text) else None
    return EscalationRule("user_request", check)


# --------------------------------------------------------------------------- #
# Approvals and handoffs
# --------------------------------------------------------------------------- #

@dataclass
class ApprovalRequest:
    call_id: str
    tool: str
    input: dict
    reason: str
    hook: str
    requested_at: float = field(default_factory=time.time)

    def __str__(self) -> str:
        return f"[{self.call_id}] {self.tool}({json.dumps(self.input, ensure_ascii=False)[:160]}) needs approval: {self.reason}"


@dataclass
class Handoff:
    case_id: str
    reason: str
    request: str
    established: list           # facts from executed read calls (from the trace)
    actions_taken: list         # side effects that happened (from the trace)
    blocked: list               # what policy denied
    pending: list               # approvals not yet decided
    summary: str = ""           # model-written: clearly labelled
    open_questions: list = field(default_factory=list)
    next_step: str = ""

    def to_markdown(self) -> str:
        def bullets(xs):
            return "\n".join(f"- {x}" for x in xs) or "- none"
        out = [f"### Handoff {self.case_id}", f"**Why a human:** {self.reason}", f"**Request:** {self.request}",
               "**Established (from tool results):**", bullets(self.established),
               "**Actions already taken:**", bullets(self.actions_taken),
               "**Blocked by policy:**", bullets(self.blocked), "**Awaiting decision:**", bullets(self.pending)]
        if self.summary:
            out += ["**Agent's summary (model-written, verify against the facts above):**", self.summary,
                    "**Open questions:**", bullets(self.open_questions), f"**Suggested next step:** {self.next_step}"]
        return "\n".join(out)


HANDOFF_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["summary", "open_questions", "next_step"],
                  "properties": {"summary": {"type": "string"},
                                 "open_questions": {"type": "array", "items": {"type": "string"}},
                                 "next_step": {"type": "string"}}}


def build_handoff(st: LoopState, reason: str, *, write_tools: Iterable[str] = (), pending: Iterable[ApprovalRequest] = (),
                  case_id: Optional[str] = None) -> Handoff:
    """The factual part of a handoff, computed from the trace. The model never writes these fields."""
    writes = set(write_tools)
    established, taken = [], []
    for name, inp, _, content in st.executed:
        text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, default=str)
        line = f"{name}({json.dumps(inp, ensure_ascii=False)}) → {text[:400]}"
        (taken if name in writes else established).append(line)
    blocked = [f"{d['tool']}({json.dumps(d['input'], ensure_ascii=False)[:100]}): {d['reason']}"
               for d in st.extra.get("decisions", []) if d["verdict"] == "deny"]
    return Handoff(case_id or f"CASE-{int(time.time())}", reason, st.user_text, established, taken, blocked,
                   [str(p) for p in pending])


def write_handoff_summary(client: Any, handoff: Handoff, *, model: str = "claude-haiku-5-5", ledger: Any = None) -> Handoff:
    """Optional: a model-written summary from the *facts* (not from the conversation), labelled as such."""
    facts = json.dumps({k: v for k, v in asdict(handoff).items() if k not in ("summary", "open_questions", "next_step")},
                       ensure_ascii=False)
    msg = client.messages.create(
        model=model, max_tokens=1500, output_config={"effort": "low", "format": {"type": "json_schema", "schema": HANDOFF_SCHEMA}},
        messages=[{"role": "user", "content": "A credit analyst takes over this case. From these facts only, write a "
                   "3-sentence summary, the open questions, and the next step.\n\n" + facts}])
    if ledger is not None:
        ledger.record(msg, pattern="handoff", label="summary")
    data = json.loads(_text(msg))
    handoff.summary, handoff.open_questions, handoff.next_step = data["summary"], data["open_questions"], data["next_step"]
    return handoff


# --------------------------------------------------------------------------- #
# The controlled loop
# --------------------------------------------------------------------------- #

Approver = Callable[[ApprovalRequest], Decision]


def _proxy(blocks: Iterable[Any]) -> Any:
    """A message-like object holding tool_use blocks (from SDK objects or dicts), for ToolExchange.execute."""
    content = []
    for b in blocks:
        g = (lambda k: b.get(k)) if isinstance(b, dict) else (lambda k: getattr(b, k, None))
        if g("type") == "tool_use":
            content.append(SimpleNamespace(type="tool_use", id=g("id"), name=g("name"), input=g("input")))
    return SimpleNamespace(stop_reason="tool_use", content=content)


class ControlledLoop(AgentLoop):
    def __init__(self, client: Any, registry: Any, *, pre_hooks: Iterable[PreHook] = (),
                 post_hooks: Iterable[PostHook] = (), escalation: Iterable[EscalationRule] = (),
                 approver: Optional[Approver] = None, write_tools: Iterable[str] = (), **kw: Any):
        super().__init__(client, registry, **kw)
        self.pre_hooks, self.post_hooks = list(pre_hooks), list(post_hooks)
        self.escalation, self.approver = list(escalation), approver
        self.write_tools = set(write_tools) or {n for n, s in self.toolset.specs.items() if s.side_effect == "write"}

    # ---- decisions ---------------------------------------------------------------------------
    def _decide(self, call: ToolCall, view: RunView) -> Decision:
        best = allow(hook="default")
        for h in self.pre_hooks:
            d = h(call, view)
            if d is not None and _RANK[d.verdict] > _RANK[best.verdict]:
                best = d if d.hook else Decision(d.verdict, d.reason, d.new_input, getattr(h, "hook_name", "hook"), d.by)
        return best

    def _log(self, st: LoopState, call: ToolCall, d: Decision) -> None:
        st.extra.setdefault("decisions", []).append(
            {"t": time.time(), "call_id": call.id, "tool": call.name, "input": call.input, "verdict": d.verdict.value,
             "reason": d.reason, "hook": d.hook, "by": d.by, "new_input": d.new_input})

    # ---- execution of a decided batch ------------------------------------------------------------
    def _execute(self, st: LoopState, calls: list, decisions: dict) -> list:
        view = RunView(st)
        run_blocks = []
        for c in calls:
            d = decisions[c.id]
            if d.verdict in (Verdict.ALLOW, Verdict.MODIFY):
                run_blocks.append({"type": "tool_use", "id": c.id, "name": c.name,
                                   "input": d.new_input if d.verdict is Verdict.MODIFY else c.input})
        ran = {}
        if run_blocks:
            records, _ = self.exchange.execute(_proxy(run_blocks))
            ran = {r.id: r for r in records}
        out = []
        for c in calls:
            d = decisions[c.id]
            if c.id not in ran:
                who = "the approver" if d.by.startswith("human") else "policy"
                out.append(CallRecord(c.id, c.name, c.input, "denied", is_error=True, reason=d.reason,
                                      content=f"Blocked by {who} ({d.hook}): {d.reason}"))
                continue
            r = ran[c.id]
            if r.status == "ok":
                for h in self.post_hooks:
                    new = h(c, r, view)
                    if new is not None:
                        r.content = new
                if d.verdict is Verdict.MODIFY and isinstance(r.content, str):
                    r.content = f"[input adjusted by policy: {d.reason}; ran with {json.dumps(d.new_input)}]\n{r.content}"
            out.append(r)
        return out

    # ---- the overridden round ---------------------------------------------------------------------
    def _tool_round(self, st: LoopState, msg: Any) -> Any:
        calls = [ToolCall(u.id, u.name, u.input) for u in msg.content if getattr(u, "type", "") == "tool_use"]
        view = RunView(st)
        decisions = {}
        for c in calls:
            decisions[c.id] = self._decide(c, view)
            self._log(st, c, decisions[c.id])
        asks = [c for c in calls if decisions[c.id].verdict is Verdict.ASK]
        notes = []
        if asks:
            requests = [ApprovalRequest(c.id, c.name, c.input, decisions[c.id].reason, decisions[c.id].hook) for c in asks]
            if self.approver is None:                                 # PAUSE: persistable, resumable later
                st.tx.append_assistant(msg)
                st.extra["pending_batch"] = {"calls": [asdict(c) for c in calls],
                                             "decisions": {k: _dec_dict(v) for k, v in decisions.items()}}
                return self._run(st, StopReason.AWAITING_APPROVAL, _text(msg),
                                 f"{len(asks)} call(s) need approval", pending=requests)
            for req in requests:                                      # synchronous approver (UI, CLI, policy service)
                d = self.approver(req)
                decisions[req.call_id] = d
                self._log(st, ToolCall(req.call_id, req.tool, req.input), d)
                if d.reason and d.by.startswith("human"):
                    notes.append(f"Approver note on {req.tool}: {d.reason}")
        records = self._execute(st, calls, decisions)
        esc = self._escalate(st, msg, records, appended=False)
        if esc is not None:
            return esc
        return records, ("\n".join(notes) or None)

    def _escalate(self, st: LoopState, msg: Any, records: list, *, appended: bool) -> Optional[AgentRun]:
        view = RunView(st)
        for rule in self.escalation:
            why = rule.check(view, records)
            if why:
                self._book(st, records)                       # keep provenance of what ran
                if not appended:
                    st.tx.append_assistant(msg)
                st.tx.append_tool_results([r.as_tool_result() for r in records])   # protocol stays valid
                ho = build_handoff(st, f"{rule.name}: {why}", write_tools=self.write_tools)
                return self._run(st, StopReason.ESCALATED, "", why, handoff=ho)
        return None

    # ---- resume after a human decision -------------------------------------------------------------
    def resume(self, run: AgentRun, decisions: dict, note: str = "") -> AgentRun:
        """Continue a paused run. `decisions` maps call_id -> Decision (approve with allow()/modify(), or deny())."""
        if run.stop is not StopReason.AWAITING_APPROVAL:
            raise ValueError(f"run is {run.stop.value}, not awaiting approval")
        st = run.state
        batch = st.extra.pop("pending_batch")
        calls = [ToolCall(**c) for c in batch["calls"]]
        stored = {k: _dec_from(v) for k, v in batch["decisions"].items()}
        missing = [c.id for c in calls if stored[c.id].verdict is Verdict.ASK and c.id not in decisions]
        if missing:
            st.extra["pending_batch"] = batch
            raise ValueError(f"no decision for pending call(s) {missing}")
        final = {}
        for c in calls:
            if stored[c.id].verdict is Verdict.ASK:
                d = decisions[c.id]
                if not d.by.startswith("human"):
                    d = Decision(d.verdict, d.reason, d.new_input, d.hook or "approval", "human")
                final[c.id] = d
                self._log(st, c, d)
            else:
                final[c.id] = stored[c.id]
        st.segment_start = time.monotonic()                       # the wait for the human is not agent time
        msg = _proxy(st.tx.messages[-1]["content"])
        records = self._execute(st, calls, final)
        esc = self._escalate(st, msg, records, appended=True)
        if esc is not None:
            return esc
        human_notes = [f"Approver decision on {c.name}: {final[c.id].verdict.value}" +
                       (f" ({final[c.id].reason})" if final[c.id].reason else "")
                       for c in calls if stored[c.id].verdict is Verdict.ASK]
        nxt = self._complete_round(st, msg, records, "\n".join(human_notes + ([note] if note else [])), appended=True)
        return nxt if isinstance(nxt, AgentRun) else self._drive(st, nxt)


def _dec_dict(d: Decision) -> dict:
    return {"verdict": d.verdict.value, "reason": d.reason, "new_input": d.new_input, "hook": d.hook, "by": d.by}


def _dec_from(d: dict) -> Decision:
    return Decision(Verdict(d["verdict"]), d["reason"], d["new_input"], d["hook"], d["by"])


# --------------------------------------------------------------------------- #
# Persisting a paused run (approval may come hours later, in another process)
# --------------------------------------------------------------------------- #

def snapshot(run: AgentRun) -> str:
    """JSON for a paused run: transcript, counters, provenance, decisions and the pending batch."""
    st = run.state
    return json.dumps({
        "stop": run.stop.value, "reason": run.reason, "text": run.text,
        "pending": [asdict(p) for p in run.pending],
        "state": {"model": st.tx.model, "system": st.tx.system, "tools": st.tx.tools, "thinking": st.tx.thinking,
                  "output_config": st.tx.output_config, "messages": st.tx.messages, "user_text": st.user_text,
                  "max_tokens": st.max_tokens, "turns": [asdict(t) for t in st.turns], "active_s": st.active_s,
                  "token_retries": st.token_retries, "pauses": st.pauses, "seen": st.seen,
                  "consecutive_errors": st.consecutive_errors, "executed": st.executed, "extra": st.extra},
    }, ensure_ascii=False, default=str)


def restore(data: str) -> AgentRun:
    d = json.loads(data)
    s = d["state"]
    tx = Transcript(model=s["model"], system=s["system"], tools=s["tools"], thinking=s["thinking"],
                    output_config=s["output_config"])
    for m in s["messages"]:
        tx._append(m)                                   # replay verbatim: the history is not edited
    st = LoopState(tx, s["user_text"], s["max_tokens"], [Turn(**t) for t in s["turns"]], s["active_s"],
                   time.monotonic(), s["token_retries"], s["pauses"], s["seen"], s["consecutive_errors"],
                   [tuple(e) for e in s["executed"]], s["extra"])
    return AgentRun(StopReason(d["stop"]), d["text"], st.turns, tx, d["reason"], state=st,
                    pending=[ApprovalRequest(**p) for p in d["pending"]])
