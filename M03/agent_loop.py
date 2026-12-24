"""agent_loop: a production agent loop on claudekit's Transcript + ToolExchange (M03.2).

claudekit.ToolExchange validates and executes one batch of client tool calls (bounded); Transcript
keeps the append-only history. This module owns the loop and every decision to go round again:

    request ──► response ──► stop_reason?
                   end_turn / stop_sequence ─► COMPLETED (the model decided it is done)
                   tool_use   ─► progress ─► budget ─► ToolExchange.execute ─► size check ─► continue ──┐
                   pause_turn ─► re-send the turn unchanged (server tool paused), bounded              │
                   max_tokens ─► never execute; re-send with a larger max_tokens, bounded               │
                   refusal    ─► REFUSAL: stop, execute nothing                                         │
                   ◄────────────────────────────────────────────────────────────────────────────────────┘

Termination is driven by stop_reason, never by parsing the model's text. Every way out of the
loop has a named StopReason. Budgets (turns, tokens, dollars, wall time, tool calls) are checked
*before* each model call, and the token budget again *after* tools ran, from the real result sizes
(one round of large results can otherwise overshoot it in a single request). When a limit is hit,
an optional wrap-up call asks the model, with tools disabled, for a labelled partial answer.

All loop state lives in a `LoopState`, so a run can stop and continue later (M03.3 pauses for
human approval and resumes; M03.5 persists and recovers). Subclasses change what happens to a
batch of tool calls by overriding `_tool_round` (M03.3: interception, approvals, escalation).
`on_response(turn, message)` runs after every model response (logging/metrics).
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Optional

from claudekit.token_budget import UsageRecord, price
from claudekit.tool_exchange import ExchangePolicy, ToolExchange, ToolRegistry, Transcript

WRAP_UP_TEXT = ("Stop here: the budget for this task is used up, so no more tools can run. Give your best final "
                "answer from the information you already have. Start with 'PARTIAL:' and list what you could not check.")
NO_PROGRESS_TEXT = ("Stop here: the same tool calls keep failing or repeating, so no more tools will run. Give your "
                    "best final answer from what you have. Start with 'PARTIAL:' and say what could not be checked and why.")


class StopReason(str, Enum):
    COMPLETED = "completed"              # end_turn: the model finished
    TURN_LIMIT = "turn_limit"            # max model calls reached
    TOKEN_BUDGET = "token_budget"        # max total tokens reached
    COST_BUDGET = "cost_budget"          # max dollars reached
    TIME_LIMIT = "time_limit"            # max wall-clock seconds reached
    TOOL_CALL_LIMIT = "tool_call_limit"  # max executed tool calls reached
    NO_PROGRESS = "no_progress"          # repeated identical calls or consecutive tool errors
    TRUNCATED = "truncated"              # max_tokens even after the allowed retries
    PAUSE_LIMIT = "pause_limit"          # too many pause_turn continuations
    REFUSAL = "refusal"                  # stop_reason=refusal
    AWAITING_APPROVAL = "awaiting_approval"  # paused: a tool call needs a human decision (M03.3); resumable
    ESCALATED = "escalated"              # an escalation rule handed the case to a human (M03.3)
    OTHER = "other"                      # any other stop_reason (recorded, not guessed at)


BUDGET_REASONS = {StopReason.TURN_LIMIT, StopReason.TOKEN_BUDGET, StopReason.COST_BUDGET,
                  StopReason.TIME_LIMIT, StopReason.TOOL_CALL_LIMIT}


@dataclass(frozen=True)
class Budget:
    max_turns: int = 12                  # model calls, wrap-up excluded
    max_tokens: int = 200_000            # input + output tokens summed over all calls
    max_usd: float = 0.10
    max_wall_s: float = 180.0
    max_tool_calls: int = 40
    max_repeats: int = 2                 # the same (tool, input) may be executed this many times
    max_consecutive_errors: int = 3      # tool-error results in a row (any tools)
    max_token_retries: int = 1           # re-sends after stop_reason=max_tokens (doubling max_tokens)
    max_pauses: int = 5                  # pause_turn continuations


@dataclass
class Turn:
    n: int
    stop_reason: str
    calls: list = field(default_factory=list)       # [(name, input, status)]
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0.0
    seconds: float = 0.0
    note: str = ""


@dataclass
class AgentRun:
    stop: StopReason
    text: str
    turns: list
    transcript: Transcript
    reason: str = ""
    wrapped_up: bool = False
    state: Any = None                    # LoopState: needed to resume a paused run
    pending: list = field(default_factory=list)   # approval requests (AWAITING_APPROVAL)
    handoff: Any = None                  # structured handoff (ESCALATED and other human-bound stops)

    @property
    def cost(self) -> float:
        return sum(t.cost for t in self.turns)

    @property
    def tokens(self) -> int:
        return sum(t.input_tokens + t.output_tokens for t in self.turns)

    @property
    def tool_calls(self) -> int:
        return sum(len(t.calls) for t in self.turns)

    @property
    def partial(self) -> bool:
        return self.stop is not StopReason.COMPLETED

    @property
    def executed(self) -> list:
        """Every executed tool call as (name, input, status, content): the provenance record."""
        return list(self.state.executed) if self.state is not None else []

    def summary(self) -> str:
        head = (f"stop={self.stop.value}" + (f" ({self.reason})" if self.reason else "") +
                f" | turns={len(self.turns)} tool_calls={self.tool_calls} tokens={self.tokens:,} "
                f"cost=${self.cost:.4f}" + (" | wrapped up" if self.wrapped_up else ""))
        lines = [head]
        for t in self.turns:
            calls = ", ".join(f"{n}({json.dumps(i, ensure_ascii=False)[:40]})→{s}" for n, i, s in t.calls)
            lines.append(f"  #{t.n:<2} {t.stop_reason:<11} in={t.input_tokens:>6,} out={t.output_tokens:>5,} "
                         f"{t.seconds:>4.1f}s {t.note}{' | ' + calls if calls else ''}")
        return "\n".join(lines)


def _text(msg: Any) -> str:
    return "".join(getattr(b, "text", "") for b in msg.content if getattr(b, "type", "") == "text")


def _usage(msg: Any) -> tuple[int, int, float]:
    u = UsageRecord.from_message(msg)
    try:
        c = price(u).total
    except Exception:
        c = 0.0
    return u.input_uncached + u.cache_read + u.cache_write_5m + u.cache_write_1h, u.output, c


@dataclass
class LoopState:
    """Everything the loop needs to continue. Kept outside the loop object so a run can be paused and resumed."""
    tx: Transcript
    user_text: str
    max_tokens: int
    turns: list = field(default_factory=list)
    active_s: float = 0.0                 # running time; time spent paused (waiting for a human) is not counted
    segment_start: float = 0.0
    token_retries: int = 0
    pauses: int = 0
    seen: dict = field(default_factory=dict)
    consecutive_errors: int = 0
    executed: list = field(default_factory=list)   # [(name, input, status, content)]
    extra: dict = field(default_factory=dict)      # for subclasses (e.g. stored hook decisions)

    def elapsed(self) -> float:
        return self.active_s + (time.monotonic() - self.segment_start)


class AgentLoop:
    def __init__(self, client: Any, registry: ToolRegistry, *, model: str = "claude-haiku-5-5", system: str = "",
                 effort: str = "low", thinking: Optional[dict] = None, max_tokens: int = 2000, parallel: bool = True,
                 budget: Budget = Budget(), policy: ExchangePolicy = ExchangePolicy(), wrap_up: bool = True,
                 ledger: Any = None, pattern: str = "agent_loop",
                 on_response: Optional[Callable[[Turn, Any], None]] = None):
        self.client, self.registry, self.model = client, registry, model
        self.toolset = registry.compile(model=model, parallel=parallel)
        self.exchange = ToolExchange(client, registry, self.toolset, policy)
        self.system = self.toolset.system_with(system)
        self.effort, self.thinking, self.max_tokens = effort, thinking, max_tokens
        self.budget, self.wrap_up, self.ledger, self.pattern = budget, wrap_up, ledger, pattern
        self.on_response = on_response
        self.auto = {"type": "auto"}
        if self.toolset.tool_choice.get("disable_parallel_tool_use"):
            self.auto["disable_parallel_tool_use"] = True

    # ---- accounting ---------------------------------------------------------------------
    def _account(self, run_turns: list, msg: Any, seconds: float, note: str = "", calls: Optional[list] = None) -> Turn:
        i, o, c = _usage(msg)
        t = Turn(len(run_turns) + 1, msg.stop_reason or "?", calls or [], i, o, c, seconds, note)
        run_turns.append(t)
        if self.ledger is not None:
            self.ledger.record(msg, pattern=self.pattern, label=note or "turn", latency_s=seconds)
        if self.on_response:
            self.on_response(t, msg)
        return t

    def _call(self, st: LoopState, note: str, calls: Optional[list] = None, **overrides: Any) -> Any:
        s = time.monotonic()
        m = self.client.messages.create(**st.tx.request(max_tokens=st.max_tokens, **overrides))
        self._account(st.turns, m, time.monotonic() - s, note, calls)
        return m

    def _over_budget(self, st: LoopState, pending_calls: int) -> Optional[tuple[StopReason, str]]:
        b, turns = self.budget, st.turns
        tokens = sum(t.input_tokens + t.output_tokens for t in turns)
        cost = sum(t.cost for t in turns)
        calls = sum(len(t.calls) for t in turns)
        if len(turns) >= b.max_turns:
            return StopReason.TURN_LIMIT, f"{len(turns)} model calls (limit {b.max_turns})"
        if tokens >= b.max_tokens:
            return StopReason.TOKEN_BUDGET, f"{tokens:,} tokens (limit {b.max_tokens:,})"
        if cost >= b.max_usd:
            return StopReason.COST_BUDGET, f"${cost:.4f} (limit ${b.max_usd:.4f})"
        if st.elapsed() >= b.max_wall_s:
            return StopReason.TIME_LIMIT, f"{st.elapsed():.0f}s (limit {b.max_wall_s:.0f}s)"
        if calls + pending_calls > b.max_tool_calls:
            return StopReason.TOOL_CALL_LIMIT, f"{calls} executed + {pending_calls} requested (limit {b.max_tool_calls})"
        return None

    def _run(self, st: LoopState, stop: StopReason, text: str, reason: str = "", **kw: Any) -> AgentRun:
        st.active_s, st.segment_start = st.elapsed(), time.monotonic()
        return AgentRun(stop, text, st.turns, st.tx, reason=reason, state=st, **kw)

    # ---- the loop -----------------------------------------------------------------------------
    def run(self, user_text: str) -> AgentRun:
        tx = Transcript(model=self.model, system=self.system, tools=self.toolset.tools, thinking=self.thinking,
                        output_config={"effort": self.effort})
        tx.user(user_text)
        st = LoopState(tx, user_text, self.max_tokens, segment_start=time.monotonic())
        # Invariant: the latest response is NOT in the transcript until the loop appends it.
        msg = self._call(st, "start", tool_choice=self.toolset.tool_choice)
        return self._drive(st, msg)

    def _drive(self, st: LoopState, msg: Any) -> AgentRun:
        b = self.budget
        while True:
            stop = msg.stop_reason

            if stop in ("end_turn", "stop_sequence"):
                st.tx.append_assistant(msg)
                return self._run(st, StopReason.COMPLETED, _text(msg))

            if stop == "refusal":
                return self._run(st, StopReason.REFUSAL, _text(msg), "model refused; nothing executed")

            if stop == "max_tokens":                       # a tool_use input may be cut off: never execute it,
                if st.token_retries >= b.max_token_retries:  # and never send it back (that would be a prefill)
                    return self._run(st, StopReason.TRUNCATED, _text(msg), f"still truncated at max_tokens={st.max_tokens}")
                st.token_retries += 1
                st.max_tokens *= 2
                msg = self._call(st, f"retry max_tokens={st.max_tokens}", tool_choice=self.auto)
                continue

            if stop == "pause_turn":                       # server tool paused: send the turn back unchanged
                if st.pauses >= b.max_pauses:
                    return self._run(st, StopReason.PAUSE_LIMIT, _text(msg), f"{st.pauses} pauses")
                st.pauses += 1
                st.tx.append_assistant(msg)
                msg = self._call(st, "resume pause_turn", tool_choice=self.auto)
                continue

            if stop != "tool_use":
                return self._run(st, StopReason.OTHER, _text(msg), f"stop_reason={stop!r}")

            # ---- tool_use: progress check -> budget check -> tool round -> size check -> continue ----
            uses = [blk for blk in msg.content if getattr(blk, "type", "") == "tool_use"]
            repeated = [u.name for u in uses
                        if st.seen.get(u.name + json.dumps(u.input, sort_keys=True), 0) >= b.max_repeats]
            if repeated or st.consecutive_errors >= b.max_consecutive_errors:
                why = (f"repeated calls to {sorted(set(repeated))}" if repeated
                       else f"{st.consecutive_errors} tool errors in a row")
                return self._finish(st, msg, StopReason.NO_PROGRESS, why, NO_PROGRESS_TEXT)

            over = self._over_budget(st, len(uses))
            if over:
                return self._finish(st, msg, over[0], over[1], WRAP_UP_TEXT)

            out = self._tool_round(st, msg)
            if isinstance(out, AgentRun):                  # a subclass paused or escalated
                return out
            records, note = out
            nxt = self._complete_round(st, msg, records, note, appended=False)
            if isinstance(nxt, AgentRun):
                return nxt
            msg = nxt

    # ---- one batch of tool calls ----------------------------------------------------------------
    def _tool_round(self, st: LoopState, msg: Any) -> Any:
        """Execute the batch. Returns (records, note) to continue, or an AgentRun to stop the loop."""
        records, _ = self.exchange.execute(msg)       # validation, timeouts, result caps, call cap (claudekit)
        return records, None

    def _book(self, st: LoopState, records: list) -> list:
        calls = [(r.name, r.input, r.status) for r in records]
        for r in records:
            key = r.name + json.dumps(r.input, sort_keys=True)
            if r.status != "denied":
                st.seen[key] = st.seen.get(key, 0) + 1
            if r.status in ("failed", "timeout", "rejected"):
                st.consecutive_errors += 1
            elif r.status == "ok":
                st.consecutive_errors = 0                 # "skipped"/"denied" are policy, not tool failure
            if r.status == "ok":
                st.executed.append((r.name, r.input, r.status, r.content))
        return calls

    def _complete_round(self, st: LoopState, msg: Any, records: list, note: Optional[str], *, appended: bool) -> Any:
        """Bookkeeping, projected-size check, append results, continuation call. Returns the next message or an AgentRun."""
        calls = self._book(st, records)
        # the next request re-sends everything: project its size from the real results before sending
        results_tokens = sum(len(json.dumps(r.content, ensure_ascii=False, default=str)) for r in records) // 4
        used = sum(t.input_tokens + t.output_tokens for t in st.turns)
        projected = st.turns[-1].input_tokens + st.turns[-1].output_tokens + results_tokens
        if used + projected > self.budget.max_tokens:
            why = (f"next request would carry ~{projected:,} tokens ({results_tokens:,} of new tool results); "
                   f"{used:,} used of {self.budget.max_tokens:,}")
            return self._finish(st, msg, StopReason.TOKEN_BUDGET, why, WRAP_UP_TEXT, executed=calls, appended=appended)
        if not appended:
            st.tx.append_assistant(msg)
        st.tx.append_tool_results([r.as_tool_result() for r in records], text=note)
        return self._call(st, "continue", calls, tool_choice=self.auto)

    # ---- graceful termination --------------------------------------------------------------
    def _finish(self, st: LoopState, msg: Any, reason: StopReason, why: str, instruction: str,
                executed: Optional[list] = None, appended: bool = False) -> AgentRun:
        """Answer every pending tool call with an error result ('not executed' / 'not sent'), then (optionally)
        one tool-free wrap-up call that asks for a labelled partial answer."""
        if not appended:
            st.tx.append_assistant(msg)
        verb = "Ran, but the result was not sent" if executed else "Not executed"
        results = [{"type": "tool_result", "tool_use_id": u.id, "is_error": True, "content": f"{verb}: {why}."}
                   for u in msg.content if getattr(u, "type", "") == "tool_use"]
        if not self.wrap_up:
            st.tx.append_tool_results(results)
            return self._run(st, reason, _text(msg), why)
        st.tx.append_tool_results(results, text=instruction)
        final = self._call(st, "wrap-up", executed, tool_choice={"type": "none"})
        st.tx.append_assistant(final)
        return self._run(st, reason, _text(final), why, wrapped_up=True)
