"""tool_design: tool interface engineering, the toolset-level layer on top of claudekit (M04.1).

claudekit (M01) owns one tool's contract (ToolSpec, ToolCompiler.lint) and one round trip
(ToolExchange). This module owns what makes a *toolset* work for a model that chooses its own calls:

    ErrorCategory / ToolError     a structured error contract: category, retryable, retry_after_s, hint.
                                  Rendered as an Anthropic tool_result (is_error) or an MCP CallToolResult
                                  (isError + structuredContent). ToolError IS a claudekit ToolFailure, so
                                  ToolExchange / AgentLoop send it unchanged.
    empty_result                  "no rows" is a successful answer, not an error.
    shape / aggregate             context-efficient results: projection, limit, opaque cursor, totals.
    IdempotencyStore              replay-or-conflict for side-effecting tools, keyed on a semantic key.
    semantic_key / fingerprint    the key is derived from the business identity of the request, not from
                                  free text or the transport-level tool_use_id.
    ToolMeta / design_review      toolset lint: size, namespaces, write safety, documentation.
    mcp_tool                      a ToolSpec + ToolMeta as an MCP Tool with behaviour annotations.
    Case / Design / selection_eval  measure which tool the model picks, and what the toolset costs.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Iterable, Optional, Sequence

from claudekit.tool_contract import LintIssue, ToolCompiler, ToolSpec
from claudekit.tool_exchange import ToolFailure


# ---------------------------------------------------------------------------
# 1. Structured error contract
# ---------------------------------------------------------------------------
class ErrorCategory(str, Enum):
    VALIDATION = "validation"        # the arguments are wrong: fix them, do not repeat them
    NOT_FOUND = "not_found"          # the thing does not exist: look it up, do not guess again
    PERMISSION = "permission"        # not allowed for this caller: do not retry, tell the user
    CONFLICT = "conflict"            # clashes with existing state (e.g. idempotency key reuse)
    RATE_LIMITED = "rate_limited"    # transient: retry after retry_after_s
    UNAVAILABLE = "unavailable"      # dependency down: retry later, or degrade and say so
    TIMEOUT = "timeout"              # no answer in time; for writes the outcome may be UNKNOWN
    INTERNAL = "internal"            # a bug on our side: do not retry, tell the user

RETRYABLE = {ErrorCategory.RATE_LIMITED, ErrorCategory.UNAVAILABLE, ErrorCategory.TIMEOUT}


class ToolError(ToolFailure):
    """An expected tool failure with a machine-readable contract.

    The text sent to the model is a JSON object (see `payload`), so the model can act on the category
    and the retry advice instead of guessing from prose. `internal` stays in your logs only.
    """

    def __init__(self, category: ErrorCategory | str, message: str, *, hint: str = "",
                 retry_after_s: Optional[float] = None, details: Optional[dict] = None,
                 retryable: Optional[bool] = None, internal: str = ""):
        self.category = ErrorCategory(category)
        self.human = message
        self.hint, self.retry_after_s, self.details = hint, retry_after_s, details or {}
        retry = (self.category in RETRYABLE) if retryable is None else retryable
        super().__init__(json.dumps(self._payload(retry), ensure_ascii=False), kind=self.category.value,
                         retryable=retry, internal=internal)

    def _payload(self, retryable: bool) -> dict:
        err: dict[str, Any] = {"category": self.category.value, "retryable": retryable, "message": self.human}
        if self.retry_after_s is not None:
            err["retry_after_s"] = self.retry_after_s
        if self.hint:
            err["hint"] = self.hint
        if self.details:
            err["details"] = self.details
        return {"error": err}

    def payload(self) -> dict:
        return self._payload(self.retryable)


def as_tool_result(tool_use_id: str, outcome: Any) -> dict:
    """Anthropic Messages API form. A ToolError becomes is_error=true with the JSON payload as content."""
    if isinstance(outcome, ToolError):
        return {"type": "tool_result", "tool_use_id": tool_use_id, "is_error": True, "content": outcome.message}
    text = outcome if isinstance(outcome, str) else json.dumps(outcome, ensure_ascii=False, default=str)
    return {"type": "tool_result", "tool_use_id": tool_use_id, "content": text}


def as_mcp_result(outcome: Any) -> dict:
    """MCP form (wire JSON of mcp.types.CallToolResult): tool-execution errors are results with isError=true,
    NOT JSON-RPC errors. JSON-RPC errors are for protocol problems (unknown tool, malformed request)."""
    from mcp import types as mt
    if isinstance(outcome, ToolError):
        data, err = outcome.payload(), True
    else:
        data, err = (outcome if isinstance(outcome, dict) else {"result": outcome}), False
    res = mt.CallToolResult(content=[mt.TextContent(type="text", text=json.dumps(data, ensure_ascii=False, default=str))],
                            structured_content=data, is_error=err)
    return res.model_dump(by_alias=True, exclude_none=True, mode="json")


# ---------------------------------------------------------------------------
# 2. Empty is an answer
# ---------------------------------------------------------------------------
def empty_result(query: dict, *, note: str = "", suggestions: Sequence[str] = ()) -> dict:
    """A successful, explicitly empty result. The model must be able to tell 'there are none' from 'it broke'."""
    out: dict[str, Any] = {"results": [], "total": 0, "query": query,
                           "note": note or "No matching records. The query ran successfully; this is not an error."}
    if suggestions:
        out["suggestions"] = list(suggestions)
    return out


# ---------------------------------------------------------------------------
# 3. Context-efficient results
# ---------------------------------------------------------------------------
def _canon(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _h(obj: Any, n: int = 12) -> str:
    return hashlib.sha256(_canon(obj).encode()).hexdigest()[:n]


def encode_cursor(offset: int, query: dict) -> str:
    return base64.urlsafe_b64encode(f"{offset}:{_h(query, 8)}".encode()).decode().rstrip("=")


def decode_cursor(cursor: str, query: dict) -> int:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        offset, qh = raw.split(":")
        offset_i = int(offset)
    except Exception:
        raise ToolError(ErrorCategory.VALIDATION, "The cursor is not valid.",
                        hint="Pass next_cursor exactly as returned, or omit it to start from the first page.")
    if qh != _h(query, 8):
        raise ToolError(ErrorCategory.VALIDATION, "The cursor belongs to a different query.",
                        hint="Keep the same filters when paging, or omit cursor to start a new query.")
    return offset_i


def aggregate(rows: Iterable[dict], group_by: Sequence[str], measures: Sequence[str]) -> list[dict]:
    """Sum `measures` and count rows per group, sorted by the first measure (descending)."""
    acc: dict[tuple, dict] = {}
    for r in rows:
        k = tuple(r[g] for g in group_by)
        a = acc.setdefault(k, {**{g: r[g] for g in group_by}, **{m: 0.0 for m in measures}, "rows": 0})
        for m in measures:
            a[m] = round(a[m] + float(r[m]), 1)
        a["rows"] += 1
    out = list(acc.values())
    if measures:
        out.sort(key=lambda a: -a[measures[0]])
    return out


def shape(rows: Sequence[dict], *, query: dict, fields: Optional[Sequence[str]] = None, limit: int = 20,
          cursor: Optional[str] = None, totals: Sequence[str] = (), empty_note: str = "",
          suggestions: Sequence[str] = ()) -> dict:
    """Project, page and summarise rows for a model. `query` is echoed and binds the cursor to these filters.
    `totals` are summed over ALL matching rows, so the model never has to page just to add things up."""
    if not rows:
        return empty_result(query, note=empty_note, suggestions=suggestions)
    offset = decode_cursor(cursor, query) if cursor else 0
    page = rows[offset: offset + limit]
    if fields:
        page = [{f: r[f] for f in fields if f in r} for r in page]
    out: dict[str, Any] = {"query": query, "total": len(rows), "returned": len(page), "results": page}
    if totals:
        out["totals"] = {t: round(sum(float(r[t]) for r in rows), 1) for t in totals}
    if offset + limit < len(rows):
        out["next_cursor"] = encode_cursor(offset + limit, query)
        out["note"] = (f"Showing rows {offset + 1}-{offset + len(page)} of {len(rows)}. Totals cover all rows. "
                       "Pass next_cursor for more, or narrow the filters or use group_by instead of paging.")
    return out


def result_tokens(content: Any) -> int:
    """Rough size of a tool result in tokens (4 chars per token); for comparisons, not billing."""
    text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, default=str)
    return max(1, len(text) // 4)


# ---------------------------------------------------------------------------
# 4. Idempotency for side-effecting tools
# ---------------------------------------------------------------------------
def fingerprint(args: dict, *, ignore: Sequence[str] = ()) -> str:
    """Hash of the material arguments. Free text (explanations, notes) is ignored: rewording is not a new request."""
    return _h({k: v for k, v in args.items() if k not in ignore}, 16)


def semantic_key(tool: str, args: dict, key_fields: Sequence[str]) -> str:
    """Idempotency key from the BUSINESS identity of the request (e.g. company + case), stable across retries.

    Not the tool_use_id: a model retry is a new tool_use block with a new id. Not a model-generated key:
    the model may invent a fresh one on retry. Not the whole argument set: a reworded explanation would
    look like a new request."""
    missing = [f for f in key_fields if args.get(f) in (None, "")]
    if missing:
        raise ToolError(ErrorCategory.VALIDATION, f"Missing {missing}, which identify this request.",
                        hint=f"Provide {', '.join(missing)}; they are required so a retry cannot apply twice.")
    return f"{tool}:" + _h({f: args[f] for f in key_fields}, 16)


@dataclass
class IdempotencyStore:
    """Replay-or-conflict table. Lives WITH the system that performs the effect (or the tool server in front
    of it), so a response lost after the effect still de-duplicates the retry."""
    ttl_s: float = 24 * 3600
    rows: dict[str, tuple[str, Any, float]] = field(default_factory=dict)

    def run(self, key: str, fp: str, fn: Callable[[], Any]) -> tuple[Any, bool]:
        """Returns (result, replayed). Same key + same fingerprint -> the stored result, fn not called.
        Same key + different fingerprint -> ToolError(conflict)."""
        now = time.time()
        hit = self.rows.get(key)
        if hit and now - hit[2] < self.ttl_s:
            if hit[0] != fp:
                raise ToolError(ErrorCategory.CONFLICT,
                                "A different request with the same identity was already submitted.",
                                hint="Do not resubmit. Report the existing request to the user; changing it "
                                     "needs a new case or an explicit amendment.",
                                details={"existing": hit[1]})
            return hit[1], True
        result = fn()
        self.rows[key] = (fp, result, now)
        return result, False


# ---------------------------------------------------------------------------
# 5. Toolset review
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ToolMeta:
    """What the toolset review (and MCP annotations) need beyond the ToolSpec."""
    read_only: bool = True
    destructive: bool = False
    idempotent: bool = True                 # repeat calls with the same arguments have no extra effect
    open_world: bool = False                # touches systems outside our own data (web, email, third parties)
    key_fields: tuple[str, ...] = ()        # semantic idempotency key for writes
    errors: tuple[str, ...] = ()            # ErrorCategory values the tool can return


VERB_PREFIXES = {"get", "list", "search", "fetch", "find", "lookup", "query", "create", "update", "delete",
                 "run", "do", "make", "set", "read", "write", "send", "check"}
CATCH_ALL = {"query", "sql", "command", "cmd", "payload", "data", "args", "body", "request", "action_text"}
def design_review(specs: Sequence[ToolSpec], meta: Optional[dict[str, ToolMeta]] = None, *, max_tools: int = 20,
                  contract_lint: bool = False) -> list[LintIssue]:
    """Toolset-level review: the structural questions a per-tool lint cannot answer.
    Overlap between tools is NOT linted (word overlap flags the wrong pairs): measure it with selection_eval.
    contract_lint=True adds claudekit's per-tool lint (descriptions, schemas, strict limits)."""
    meta = meta or {}
    issues: list[LintIssue] = []
    add = lambda level, tool, msg: issues.append(LintIssue(level, tool, msg))  # noqa: E731
    names = [s.name for s in specs]

    if len(specs) > max_tools:
        add("warning", "*", f"{len(specs)} tools (> {max_tools}): every definition is sent on every request and "
                            "similar tools compete for selection. Scope the toolset to this agent's task, or "
                            "defer rarely used tools behind tool search.")
    for n in names:
        head = n.split("_")[0]
        if "_" not in n or head in VERB_PREFIXES:
            add("warning", n, "no service namespace; prefer <service>_<action>, e.g. filings_get_section")

    for s in specs:
        m = meta.get(s.name) or (ToolMeta() if s.side_effect == "read" else ToolMeta(read_only=False, idempotent=False))
        if not re.search(r"\breturns?\b", s.description, re.I):
            add("info", s.name, "description does not say what the tool returns")
        if m.read_only != (s.side_effect == "read"):
            add("error", s.name, "ToolMeta.read_only disagrees with ToolSpec.side_effect")
        if s.side_effect == "write":
            if not m.key_fields and not m.idempotent:
                add("error", s.name, "side-effecting tool without an idempotency key: a retry after a lost "
                                     "response applies the effect twice")
            for f, info in s.input_model.model_fields.items():
                if f.lower() in CATCH_ALL and info.annotation is str:
                    add("warning", s.name, f"free-text catch-all parameter '{f}' on a write tool: the model can "
                                           "express anything; use typed, enumerated fields")
            if not m.errors:
                add("info", s.name, "error categories not declared")
    if contract_lint:
        issues.extend(ToolCompiler(specs).lint())
    return issues


def review_table(issues: Sequence[LintIssue]) -> str:
    return "\n".join(str(i) for i in issues) or "✅ no findings"


def mcp_tool(spec: ToolSpec, meta: Optional[ToolMeta] = None, *, title: str = "") -> dict:
    """The same contract as an MCP Tool (wire JSON). Annotations are HINTS for clients (e.g. to decide when to
    ask a human); they are not enforcement, and a client should not trust them from an untrusted server."""
    from mcp import types as mt
    m = meta or ToolMeta(read_only=spec.side_effect == "read")
    ann = mt.ToolAnnotations(title=title or None, read_only_hint=m.read_only,
                             destructive_hint=None if m.read_only else m.destructive,
                             idempotent_hint=None if m.read_only else (m.idempotent or bool(m.key_fields)),
                             open_world_hint=m.open_world)
    tool = mt.Tool(name=spec.name, title=title or None, description=spec.description,
                   input_schema=spec.input_model.model_json_schema(), annotations=ann)
    return tool.model_dump(by_alias=True, exclude_none=True, mode="json")


# ---------------------------------------------------------------------------
# 6. Selection evaluation
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Case:
    id: str
    prompt: str
    intent: Optional[str]          # None: the right move is to answer without a tool


@dataclass(frozen=True)
class Design:
    name: str
    specs: tuple[ToolSpec, ...]
    routes: dict                   # intent -> the tool name that serves it in this design

    def tools(self, model: str) -> tuple[list, dict, str]:
        ts = ToolCompiler(self.specs).compile(model=model)
        return ts.tools, ts.tool_choice, ts.instruction


def selection_eval(client: Any, design: Design, cases: Sequence[Case], *, model: str = "claude-haiku-5-5",
                   ledger: Any = None, system: str = "", trials: int = 1, effort: str = "low") -> list[dict]:
    """One request per case and trial; records the FIRST tool chosen (or None) and the input tokens.
    Nothing is executed: this measures selection only."""
    tools, choice, instruction = design.tools(model)
    sys_text = "\n\n".join(s for s in (system, instruction) if s)
    rows = []
    for t in range(trials):
        for c in cases:
            req = dict(model=model, max_tokens=800, system=sys_text, tools=tools, tool_choice=choice,
                       output_config={"effort": effort}, messages=[{"role": "user", "content": c.prompt}])
            msg = (ledger.call(client, pattern=f"select:{design.name}", label=c.id, **req) if ledger
                   else client.messages.create(**req))
            uses = [b for b in msg.content if getattr(b, "type", "") == "tool_use"]
            picked = uses[0].name if uses else None
            want = design.routes.get(c.intent) if c.intent else None
            rows.append({"design": design.name, "case": c.id, "trial": t + 1, "intent": c.intent,
                         "expected": want, "picked": picked, "ok": picked == want,
                         "input_tokens": msg.usage.input_tokens, "stop": msg.stop_reason})
    return rows


def selection_summary(rows: Sequence[dict]) -> list[dict]:
    out = {}
    for r in rows:
        d = out.setdefault(r["design"], {"design": r["design"], "n": 0, "correct": 0, "tokens": 0, "misses": []})
        d["n"] += 1
        d["correct"] += r["ok"]
        d["tokens"] += r["input_tokens"]
        if not r["ok"]:
            d["misses"].append(f"{r['case']}->{r['picked']}")
    return [{"design": d["design"], "accuracy": f"{d['correct']}/{d['n']}",
             "mean_input_tokens": round(d["tokens"] / d["n"]), "misses": ", ".join(d["misses"]) or "-"}
            for d in out.values()]


# ---------------------------------------------------------------------------
# 7. Behavioural trials: run the agent loop against a toolset variant
# ---------------------------------------------------------------------------
def agent_trial(client: Any, registry: Any, prompt: str, *, ledger: Any = None, pattern: str = "trial",
                system: str = "", model: str = "claude-haiku-5-5", budget: Any = None) -> dict:
    """One agentkit.AgentLoop run. Returns the facts the M04.1 experiments grade: the answer, every call with
    its status, identical repeats, error results, tokens of tool results the model had to read, and cost."""
    from agentkit.agent_loop import AgentLoop, Budget
    loop = AgentLoop(client, registry, model=model, system=system, effort="low", ledger=ledger, pattern=pattern,
                     budget=budget or Budget(max_turns=8, max_usd=0.10, max_tool_calls=12))
    run = loop.run(prompt)
    calls = [(n, i, s) for t in run.turns for n, i, s in t.calls]
    seen, repeats = set(), 0
    for n, i, _ in calls:
        k = n + json.dumps(i, sort_keys=True)
        repeats += k in seen
        seen.add(k)
    results = [b for m in run.transcript.messages if m["role"] == "user" and isinstance(m["content"], list)
               for b in m["content"] if b.get("type") == "tool_result"]
    return {"stop": run.stop.value, "answer": run.text, "calls": calls, "n_calls": len(calls),
            "errors": sum(1 for b in results if b.get("is_error")), "repeats": repeats,
            "result_tokens": sum(result_tokens(b.get("content", "")) for b in results),
            "input_tokens": sum(t.input_tokens for t in run.turns), "turns": len(run.turns),
            "cost": round(run.cost, 5)}
