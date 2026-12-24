"""sessions: persistence, resume / fork / fresh-with-summary, crash recovery and error envelopes (M03.5).

    SessionStore   save / load / fork completed or paused runs (JSON, lineage via parent ids)
    resume         continue a saved session with a new user message (the full transcript is re-sent)
    recover        repair a session that crashed mid-turn (pending tool calls get explicit results)
    summarize + fresh_from_summary
                   start a new session from a structured summary whose facts carry retrieval times
    Manifest       crash-recovery manifest for multi-step work: atomic writes, per-task state,
                   effect intents recorded BEFORE side effects (with EffectStore idempotency keys)
    Outcome        the error envelope agents return upward: status, failure type, retryable,
                   partial results and coverage, never a bare exception or an empty "success"
"""
from __future__ import annotations

import copy
import json
import os
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

try:
    from .agent_loop import AgentLoop, AgentRun, Budget, LoopState, StopReason, _text
    from .controls import restore, snapshot
except ImportError:
    from agent_loop import AgentLoop, AgentRun, Budget, LoopState, StopReason, _text
    from controls import restore, snapshot


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


def _atomic_write(path: Path, text: str) -> None:
    """Write to a temp file then rename: a crash leaves either the old or the new file, never half of one."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


# --------------------------------------------------------------------------- #
# Session store
# --------------------------------------------------------------------------- #

class SessionStore:
    """One JSON file per session: the controls.snapshot of the run + metadata (parent, label, saved_at)."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, sid: str) -> Path:
        return self.root / f"{sid}.json"

    def save(self, run: AgentRun, *, label: str = "", parent: Optional[str] = None, sid: Optional[str] = None) -> str:
        sid = sid or uuid.uuid4().hex[:8]
        meta = {"id": sid, "parent": parent, "label": label, "saved_at": _now(), "model": run.transcript.model,
                "messages": len(run.transcript.messages), "stop": run.stop.value}
        _atomic_write(self._path(sid), json.dumps({"meta": meta, "run": json.loads(snapshot(run))}, default=str))
        return sid

    def meta(self, sid: str) -> dict:
        return json.loads(self._path(sid).read_text())["meta"]

    def load(self, sid: str) -> AgentRun:
        return restore(json.dumps(json.loads(self._path(sid).read_text())["run"]))

    def fork(self, sid: str, *, label: str = "") -> str:
        """A new session with the same history and its own future. The parent is untouched."""
        data = json.loads(self._path(sid).read_text())
        new = uuid.uuid4().hex[:8]
        data["meta"] = {**data["meta"], "id": new, "parent": sid, "label": label or f"fork of {sid}", "saved_at": _now()}
        _atomic_write(self._path(new), json.dumps(data, default=str))
        return new

    def lineage(self, sid: str) -> list:
        out = []
        while sid:
            m = self.meta(sid)
            out.append(f"{m['id']} ({m['label']}, {m['messages']} msgs)")
            sid = m["parent"]
        return out

    def list(self) -> list:
        return sorted((self.meta(p.stem) for p in self.root.glob("*.json")), key=lambda m: m["saved_at"])


# --------------------------------------------------------------------------- #
# Resume and recover
# --------------------------------------------------------------------------- #

INTERRUPTED = ("Not executed: the session was interrupted before this call ran. Call it again if you still need it.")
UNKNOWN_EFFECT = ("Outcome unknown: the session was interrupted while this action may have been running. Check the "
                  "current state (for example with a read tool) before repeating it; do not assume it failed.")


def recover(run: AgentRun, write_tools: set = frozenset()) -> list:
    """Make a crashed session sendable again. A transcript that ends with tool_use blocks has no results; the API
    rejects that. Each pending call gets an explicit is_error result: reads were not executed, writes are UNKNOWN."""
    tx = run.transcript
    pending = tx.pending_tool_use_ids
    if not pending:
        return []
    blocks = {b["id"]: b for b in tx.messages[-1]["content"] if isinstance(b, dict) and b.get("type") == "tool_use"}
    results = [{"type": "tool_result", "tool_use_id": i, "is_error": True,
                "content": UNKNOWN_EFFECT if blocks[i]["name"] in write_tools else INTERRUPTED} for i in pending]
    tx.append_tool_results(results)
    return [(blocks[i]["name"], r["content"][:40]) for i, r in zip(pending, results)]


def resume(loop: AgentLoop, run: AgentRun, user_text: Optional[str] = None, *, write_tools: set = frozenset()) -> AgentRun:
    """Continue a saved session: same transcript (system, tools, history, thinking blocks), new budget counters.
    The whole history is re-sent: its tool results are as old as the session."""
    if run.stop is StopReason.AWAITING_APPROVAL:
        raise ValueError("this run is paused for approval: use ControlledLoop.resume with a decision")
    tx = run.transcript
    repaired = recover(run, write_tools)
    if user_text:
        if tx.mid_turn:                                   # results just sent: put the new text after them
            tx._append({"role": "user", "content": [{"type": "text", "text": user_text}]})
        else:
            tx.user(user_text)
    old = run.state
    st = LoopState(tx, user_text or (old.user_text if old else ""), loop.max_tokens, segment_start=time.monotonic(),
                   executed=list(old.executed) if old else [], extra={"resumed": True, "repaired": repaired})
    msg = loop._call(st, "resume", tool_choice=loop.auto)
    return loop._drive(st, msg)


# --------------------------------------------------------------------------- #
# Fresh session from a structured summary
# --------------------------------------------------------------------------- #

SUMMARY_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["goal", "findings", "decisions", "open_questions"],
    "properties": {
        "goal": {"type": "string"},
        "findings": {"type": "array", "items": {"type": "string"}},
        "decisions": {"type": "array", "items": {"type": "string"}},
        "open_questions": {"type": "array", "items": {"type": "string"}}}}


def facts_from_trace(run: AgentRun) -> list:
    """What was retrieved, from the trace (not from the model): tool, input, and a short excerpt."""
    out = []
    for name, inp, status, content in run.executed:
        text = content if isinstance(content, str) else json.dumps(content, default=str)
        out.append({"tool": name, "input": inp, "excerpt": text.replace("\n", " ")[:160]})
    return out


def summarize(client: Any, run: AgentRun, *, saved_at: str, ledger: Any = None, model: str = "claude-haiku-5-5") -> dict:
    """Structured summary of a session. Findings come from the model; the retrieval record comes from code."""
    convo = "\n\n".join(f"{m['role'].upper()}: " + (m["content"] if isinstance(m["content"], str) else
                        " ".join(b.get("text", "") for b in m["content"] if isinstance(b, dict) and b.get("type") == "text"))
                        for m in run.transcript.messages)
    t0 = time.monotonic()
    m = client.messages.create(model=model, max_tokens=3000, output_config={
        "effort": "low", "format": {"type": "json_schema", "schema": SUMMARY_SCHEMA}},
        messages=[{"role": "user", "content": "Summarize this agent session for a successor session: the goal, findings "
                   "(with figures), decisions taken, open questions.\n\n" + convo[-12000:]}])
    if ledger is not None:
        ledger.record(m, pattern="sessions", label="summary", latency_s=time.monotonic() - t0)
    s = json.loads(_text(m))
    s["retrieved"] = facts_from_trace(run)
    s["retrieved_at"] = saved_at
    return s


def render_summary(s: dict) -> str:
    lines = [f"Previous session (data retrieved up to {s['retrieved_at']}). Goal: {s['goal']}", "Findings then:"]
    lines += [f"- {f}" for f in s["findings"]]
    if s["decisions"]:
        lines += ["Decisions:"] + [f"- {d}" for d in s["decisions"]]
    if s["open_questions"]:
        lines += ["Open questions:"] + [f"- {q}" for q in s["open_questions"]]
    lines.append("Sources read then: " + "; ".join(f"{r['tool']}({', '.join(map(str, r['input'].values()))})"
                                                   for r in s["retrieved"]))
    lines.append("These findings may be out of date. Re-check any figure you rely on with the tools before answering.")
    return "\n".join(lines)


def fresh_from_summary(loop: AgentLoop, summary: dict, user_text: str) -> AgentRun:
    return loop.run(render_summary(summary) + "\n\nNew request: " + user_text)


# --------------------------------------------------------------------------- #
# Error envelope for agent-to-agent results
# --------------------------------------------------------------------------- #

FAILURE_TYPES = ("timeout", "tool_unavailable", "budget_exhausted", "no_progress", "refusal", "scope_violation",
                 "invalid_output", "crash", "none")


@dataclass
class Outcome:
    task: str
    status: str                          # complete | partial | failed
    failure_type: str = "none"           # one of FAILURE_TYPES
    retryable: bool = False
    detail: str = ""
    partial_results: list = field(default_factory=list)
    attempted: list = field(default_factory=list)      # coverage annotations
    completed: list = field(default_factory=list)
    missing: list = field(default_factory=list)
    attempts: int = 1

    def coverage_line(self) -> str:
        if self.status == "complete":
            return f"{self.task}: complete ({len(self.completed)}/{len(self.attempted)} sources)"
        return (f"{self.task}: {self.status.upper()} ({self.failure_type}{', retryable' if self.retryable else ''}); "
                f"covered {', '.join(self.completed) or 'nothing'}; missing {', '.join(self.missing) or '-'}")


_STOP_TO_FAILURE = {StopReason.TURN_LIMIT: "budget_exhausted", StopReason.TOKEN_BUDGET: "budget_exhausted",
                    StopReason.COST_BUDGET: "budget_exhausted", StopReason.TOOL_CALL_LIMIT: "budget_exhausted",
                    StopReason.TIME_LIMIT: "timeout", StopReason.NO_PROGRESS: "no_progress",
                    StopReason.REFUSAL: "refusal", StopReason.TRUNCATED: "invalid_output"}


def outcome_from_subresult(sub: Any) -> Outcome:
    """Map an orchestration.SubResult onto the envelope (failure type from the trace, not the model's words)."""
    errs = sub.errors
    ftype = "none"
    if sub.status != "complete":
        if any(e["type"] in ("failed", "timeout") and e.get("retryable") for e in errs):
            ftype = "tool_unavailable"
        elif sub.stop and sub.stop != StopReason.COMPLETED.value:
            ftype = _STOP_TO_FAILURE.get(StopReason(sub.stop), "crash")
        elif any(e["type"] == "no_submission" for e in errs):
            ftype = "invalid_output"
        elif any(e["type"] not in ("reported",) for e in errs):
            ftype = "crash"
        else:
            ftype = "invalid_output"
    scope = [f"filing/{s}" for s in sub.brief.sections] + ["trading_update"]
    return Outcome(sub.brief.subagent, sub.status, ftype, sub.retryable or ftype == "timeout",
                   "; ".join(e["detail"][:80] for e in errs[:2]), [asdict(c) for c in sub.claims],
                   scope, list(sub.read), list(sub.missing), sub.attempt)


# --------------------------------------------------------------------------- #
# Crash-recovery manifest + idempotent effects
# --------------------------------------------------------------------------- #

class TaskFailed(RuntimeError):
    """Raise from manifest work to record a structured failure (the Outcome envelope) for the task."""

    def __init__(self, outcome: Outcome):
        super().__init__(outcome.coverage_line())
        self.outcome = outcome


class SimulatedCrash(RuntimeError):
    """Stands in for a process kill (OOM, deploy, node loss) in the notebook."""


class EffectStore:
    """Side effects keyed by an idempotency key: applying the same key twice returns the first result."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.effects = json.loads(self.path.read_text()) if self.path.exists() else {}

    def apply(self, key: str, fn: Callable[[], Any]) -> tuple:
        if key in self.effects:
            return self.effects[key], False                 # (result, applied_now)
        res = fn()
        self.effects[key] = res
        _atomic_write(self.path, json.dumps(self.effects, default=str))
        return res, True


class Manifest:
    """Per-task state on disk, written atomically after every transition.

    pending -> running -> (effect_intent) -> done | failed
    A task found 'running' after a restart was interrupted: re-run it. Its effect, if it had one, is re-applied
    with the SAME idempotency key, so the effect store returns the first result instead of acting twice."""

    def __init__(self, path: str | Path, tasks: Optional[list] = None, *, run_id: str = ""):
        self.path = Path(path)
        if self.path.exists():
            self.data = json.loads(self.path.read_text())
            self.data["restarts"] = self.data.get("restarts", 0) + 1
        else:
            self.data = {"run_id": run_id or uuid.uuid4().hex[:8], "created": _now(), "restarts": 0,
                         "tasks": {t: {"state": "pending", "attempts": 0} for t in (tasks or [])}}
        self._write()

    def _write(self) -> None:
        self.data["updated"] = _now()
        _atomic_write(self.path, json.dumps(self.data, indent=1, default=str))

    def task(self, t: str) -> dict:
        return self.data["tasks"][t]

    def set(self, t: str, **kw: Any) -> None:
        self.data["tasks"][t].update(kw)
        self._write()

    def todo(self) -> list:
        return [t for t, v in self.data["tasks"].items() if v["state"] != "done"]

    def key(self, t: str, effect: str) -> str:
        return f"{self.data['run_id']}:{t}:{effect}"         # stable across restarts: run + task + effect

    def table(self) -> list:
        return [{"task": t, **{k: v for k, v in s.items() if k != "result"}} for t, s in self.data["tasks"].items()]


def run_manifest(manifest: Manifest, work: Callable[[str, Manifest], Any], *, retry_failed: bool = True) -> dict:
    """Run every task that is not done. `work(task, manifest)` returns a JSON-able result or raises.
    SimulatedCrash propagates (the 'process' dies); any other exception marks the task failed (an Outcome)."""
    stats = {"ran": [], "skipped": [t for t, v in manifest.data["tasks"].items() if v["state"] == "done"]}
    for t in manifest.todo():
        s = manifest.task(t)
        if s["state"] == "failed" and not retry_failed:
            continue
        if s["state"] == "running":
            manifest.set(t, note="interrupted by a crash; re-running")
        manifest.set(t, state="running", attempts=s["attempts"] + 1, started=_now())
        try:
            res = work(t, manifest)
        except SimulatedCrash:
            raise
        except Exception as e:                                   # structured failure, the run continues
            err = {"type": type(e).__name__, "detail": str(e)[:200]}
            if isinstance(e, TaskFailed):
                err["outcome"] = {k: v for k, v in asdict(e.outcome).items() if k != "partial_results"}
            manifest.set(t, state="failed", error=err)
            stats["ran"].append(t)
            continue
        manifest.set(t, state="done", result=res, finished=_now())
        stats["ran"].append(t)
    return stats


# --------------------------------------------------------------------------- #
# Write-ahead checkpoints for a single agent session
# --------------------------------------------------------------------------- #

class CheckpointLoop(AgentLoop):
    """Saves the session BEFORE each tool round (the model's requested calls included), so a crash during tool
    execution leaves a checkpoint whose pending calls `recover` can answer. `crash_on_round` simulates the crash."""

    def __init__(self, client: Any, registry: Any, *, store: SessionStore, sid: str, label: str = "",
                 crash_on_round: Optional[int] = None, **kw: Any):
        super().__init__(client, registry, **kw)
        self.store, self.sid, self.label, self.crash_on_round, self.rounds = store, sid, label, crash_on_round, 0

    def _tool_round(self, st: LoopState, msg: Any) -> Any:
        self.rounds += 1
        tx = copy.deepcopy(st.tx)
        tx.append_assistant(msg)                                  # the copy, not the live transcript
        cp = copy.copy(st)
        cp.tx = tx
        self.store.save(AgentRun(StopReason.OTHER, "", st.turns, tx, reason=f"checkpoint before tool round {self.rounds}",
                                 state=cp), sid=self.sid, label=self.label or f"checkpoint round {self.rounds}")
        if self.crash_on_round == self.rounds:
            raise SimulatedCrash(f"process killed during tool round {self.rounds}")
        return super()._tool_round(st, msg)
