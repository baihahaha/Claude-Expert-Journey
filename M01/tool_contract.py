"""
tool_contract.py

A tool declaration compiler and invocation validator for the Claude Messages API.

    compile :  ToolSpec (Pydantic input model + metadata)  ->  tools[] + tool_choice  (+ lint report)
    validate:  Message with tool_use blocks                ->  InvocationReport (a verdict per call)

Scope (MECE): declarations, tool selection and argument constraints. Nothing here
EXECUTES a tool or builds a tool_result. That belongs to the next lesson (M01.5.2).

Usage:
    compiler = ToolCompiler([SEARCH, DESCRIBE, QUERY, ACCESS])
    toolset  = compiler.compile(model="claude-haiku-5-5", selection=Selection.AUTO)
    msg      = client.messages.create(model=..., messages=..., **toolset.request_kwargs())
    report   = InvocationValidator(toolset).validate(msg)
    if report.executable: ...hand report.calls to the executor...

Works with real `anthropic.types.Message` objects and with look-alike objects (offline tests).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Literal, Optional, Sequence

from anthropic import transform_schema
from pydantic import BaseModel, ConfigDict, ValidationError

# ---------------------------------------------------------------------------
# Facts from the API docs (December 2026). Keep them in one place.
# ---------------------------------------------------------------------------
NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,128}$")

# Models that return 400 for tool_choice "any" / "tool".
NO_FORCED_TOOL_CHOICE = frozenset({
    "claude-opus-5-5", "claude-sonnet-5-5",
    "claude-fable-5-1", "claude-fable-5-2", "claude-mythos-5-1", "claude-mythos-5-2",
})

# Strict-mode grammar limits, summed over every strict schema in one request.
STRICT_LIMITS = {"strict_tools": 20, "optional_params": 24, "union_params": 16}

# Pydantic error types that mean "right shape, value out of bounds" (L3) rather than "wrong shape" (L2).
_CONSTRAINT_ERRORS = {
    "greater_than", "greater_than_equal", "less_than", "less_than_equal", "multiple_of",
    "string_too_short", "string_too_long", "string_pattern_mismatch", "too_short", "too_long",
}

_REASONING_WORDS = ("reasoning", "chain_of_thought", "step_by_step", "thought_process")


class ToolInput(BaseModel):
    """Base class for tool input models: unknown keys are an error, not silently dropped."""
    model_config = ConfigDict(extra="forbid")


class Selection(str, Enum):
    """How the model may select tools. Values are the API's tool_choice types."""
    AUTO = "auto"          # model decides: a tool call, several, or plain text
    REQUIRED = "any"       # must call at least one tool (any of them)
    FORCED = "tool"        # must call this specific tool
    DISABLED = "none"      # must not call tools; tools stay declared (cache-friendly)


Check = Callable[[Any], Optional[str]]   # semantic check: returns a problem, or None if fine


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_model: type[BaseModel]
    strict: bool = True
    side_effect: Literal["read", "write"] = "read"
    examples: tuple[dict, ...] = ()
    checks: tuple[Check, ...] = ()


@dataclass(frozen=True)
class LintIssue:
    level: Literal["error", "warning", "info"]
    tool: str
    message: str

    def __str__(self) -> str:
        icon = {"error": "❌", "warning": "⚠️ ", "info": "ℹ️ "}[self.level]
        return f"{icon} [{self.tool}] {self.message}"


class ToolContractError(ValueError):
    """The declaration or the selection request is invalid. Raised before any API call."""


# ---------------------------------------------------------------------------
# Compiler
# ---------------------------------------------------------------------------
def _walk(node: Any, fn: Callable[[dict, str], None], path: str = "$") -> None:
    if isinstance(node, dict):
        fn(node, path)
        for k, v in node.items():
            _walk(v, fn, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _walk(v, fn, f"{path}[{i}]")


def schema_stats(schema: dict) -> dict:
    """Count what the strict-mode limits count: optional params and union-typed params."""
    stats = {"optional_params": 0, "union_params": 0}

    def visit(node: dict, _path: str) -> None:
        props = node.get("properties")
        if isinstance(props, dict):
            required = set(node.get("required", []))
            stats["optional_params"] += sum(1 for k in props if k not in required)
            stats["union_params"] += sum(
                1 for p in props.values()
                if isinstance(p, dict) and ("anyOf" in p or isinstance(p.get("type"), list)))
    _walk(schema, visit)
    return stats


@dataclass
class CompiledToolset:
    tools: list[dict]
    tool_choice: dict
    specs: dict[str, ToolSpec]
    model: str
    requested: Selection
    effective: Selection
    forced_tool: Optional[str] = None
    require_call: bool = False          # a call is mandatory (by API, or by instruction after a downgrade)
    max_calls: Optional[int] = None     # 1 when parallel calls are disabled
    instruction: Optional[str] = None   # add this to the system prompt / turn when set
    issues: list[LintIssue] = field(default_factory=list)

    def request_kwargs(self) -> dict:
        return {"tools": self.tools, "tool_choice": self.tool_choice}

    def system_with(self, system: str = "") -> str:
        """Your system prompt plus the selection instruction (if the compile step produced one)."""
        return "\n\n".join(s for s in (system, self.instruction) if s)


class ToolCompiler:
    """Turns ToolSpecs into the API's `tools` + `tool_choice`, and refuses bad contracts early."""

    def __init__(self, specs: Sequence[ToolSpec]):
        self.specs = {s.name: s for s in specs}
        self._order = sorted(self.specs)         # deterministic order -> stable prompt-cache prefix
        self._dupes = len(specs) != len(self.specs)
        self._wire = {name: self._wire_tool(self.specs[name]) for name in self._order}

    # -- declaration -------------------------------------------------------
    @staticmethod
    def _wire_tool(spec: ToolSpec) -> dict:
        if spec.strict:
            schema = transform_schema(spec.input_model)      # strips unsupported keywords into descriptions
        else:
            schema = spec.input_model.model_json_schema()    # full JSON Schema; NOT enforced by the API
        tool = {"name": spec.name, "description": spec.description, "input_schema": schema}
        if spec.strict:
            tool["strict"] = True
        if spec.examples:
            tool["input_examples"] = list(spec.examples)
        return tool

    def lint(self) -> list[LintIssue]:
        issues: list[LintIssue] = []
        if self._dupes:
            issues.append(LintIssue("error", "*", "duplicate tool names (the API returns 400)"))
        totals = {"strict_tools": 0, "optional_params": 0, "union_params": 0}

        for name in self._order:
            spec, wire = self.specs[name], self._wire[name]
            add = lambda level, msg: issues.append(LintIssue(level, name, msg))  # noqa: E731

            # Hard API rules
            if not NAME_RE.match(name):
                add("error", f"name must match {NAME_RE.pattern}")
            if wire["input_schema"].get("type") != "object":
                add("error", "input_schema must be a JSON Schema of type 'object'")
            for ex in spec.examples:
                try:
                    spec.input_model.model_validate(ex, strict=True)
                except ValidationError as e:
                    add("error", f"input_example {ex} does not match the schema: {e.errors()[0]['msg']}")

            # Strict-mode compatibility
            if spec.strict:
                totals["strict_tools"] += 1
                for k, v in schema_stats(wire["input_schema"]).items():
                    totals[k] += v
                moved = []
                def find_moved(node: dict, path: str) -> None:
                    desc = node.get("description", "")
                    if isinstance(desc, str) and re.search(r"\{(minimum|maximum|minLength|maxLength|pattern|"
                                                           r"exclusiveMinimum|exclusiveMaximum)", desc):
                        moved.append(path.split(".")[-1])
                _walk(wire["input_schema"], find_moved)
                if moved:
                    add("info", f"constraints on {moved} are not enforced by the grammar; "
                                "only the invocation validator checks them")
            elif spec.side_effect == "write":
                add("warning", "write tool without strict: true; argument types are not guaranteed")

            # Description quality (the main lever for correct tool SELECTION)
            words = len(spec.description.split())
            if words < 25:
                add("warning", f"description has {words} words; aim for 3-4 sentences")
            if not re.search(r"\b(use (this|it)? ?(when|for|to)|call (this|it)? ?when|when the user)\b",
                             spec.description, re.I):
                add("warning", "description does not say WHEN to use the tool")
            if not re.search(r"\b(do not|don't|not for|never|instead)\b", spec.description, re.I):
                add("warning", "description does not say when NOT to use the tool")

            def undocumented(node: dict, path: str) -> None:
                for pname, p in (node.get("properties") or {}).items():
                    if isinstance(p, dict) and not p.get("description", "").split("\n\n{")[0].strip():
                        add("warning", f"parameter '{pname}' has no description")
            _walk(spec.input_model.model_json_schema(), undocumented)
            for pname in spec.input_model.model_fields:
                if any(w in pname.lower() for w in _REASONING_WORDS):
                    add("warning", f"parameter '{pname}' asks for reasoning; may cause a "
                                   "reasoning_extraction refusal. Ask for a short explanation instead")
            if not issubclass(spec.input_model, ToolInput) and \
                    spec.input_model.model_config.get("extra") != "forbid":
                add("warning", "input model does not forbid extra keys; unknown arguments would be dropped silently")

        for k, limit in STRICT_LIMITS.items():
            if totals[k] > limit:
                issues.append(LintIssue("error", "*", f"{k}={totals[k]} exceeds the strict-mode limit of {limit}"))
        return issues

    # -- selection ---------------------------------------------------------
    def compile(self, *, model: str, selection: Selection = Selection.AUTO, tool: Optional[str] = None,
                parallel: bool = True, thinking: Optional[dict] = None,
                on_unsupported: Literal["downgrade", "raise"] = "downgrade") -> CompiledToolset:
        issues = self.lint()
        errors = [i for i in issues if i.level == "error"]
        if errors:
            raise ToolContractError("invalid tool contract:\n" + "\n".join(map(str, errors)))

        selection = Selection(selection)
        if selection is Selection.FORCED:
            if tool not in self.specs:
                raise ToolContractError(f"FORCED selection needs a declared tool name, got {tool!r}")
        elif tool is not None:
            raise ToolContractError("`tool` is only valid with Selection.FORCED")

        forced = selection in (Selection.REQUIRED, Selection.FORCED)
        if forced and (thinking or {}).get("type") == "enabled":
            raise ToolContractError("forced tool_choice is incompatible with manual extended thinking "
                                    "(thinking.type='enabled'); use auto or none")

        effective, instruction = selection, None
        if forced and model in NO_FORCED_TOOL_CHOICE:
            if on_unsupported == "raise":
                raise ToolContractError(f"{model} rejects tool_choice {selection.value!r} (400)")
            effective = Selection.AUTO
            target = f"the `{tool}` tool" if tool else "one of your tools"
            instruction = (f"For this turn you must call {target}. Start your response with that tool call; "
                           "do not answer in plain text.")
            issues.append(LintIssue("warning", "*", f"{model} rejects forced tool_choice; downgraded to auto + "
                                                    "instruction. The validator will require a call."))
        elif forced:
            issues.append(LintIssue("info", "*", "forced tool_choice: no thinking and no text before the call"))
        if selection is Selection.DISABLED:
            instruction = ("Tools are unavailable for this turn. Answer in plain text. If you would need a tool, "
                           "say what you would look up instead of calling it.")

        choice: dict = {"type": effective.value}
        if effective is Selection.FORCED:
            choice["name"] = tool
        if not parallel and effective is not Selection.DISABLED:
            choice["disable_parallel_tool_use"] = True

        return CompiledToolset(
            tools=[self._wire[n] for n in self._order], tool_choice=choice, specs=dict(self.specs),
            model=model, requested=selection, effective=effective, forced_tool=tool,
            require_call=forced, max_calls=None if parallel else 1, instruction=instruction, issues=issues,
        )


# ---------------------------------------------------------------------------
# Invocation validator
# ---------------------------------------------------------------------------
@dataclass
class CallVerdict:
    id: str
    name: str
    input: Any
    args: Optional[BaseModel] = None
    layer: Optional[str] = None            # first layer that failed: L1 tool / L2 schema / L3 constraint / L4 semantic
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


@dataclass
class InvocationReport:
    stop_reason: Optional[str]
    calls: list[CallVerdict]
    issues: list[str]                       # response-level problems (selection, batching, termination)

    @property
    def executable(self) -> bool:
        """True only if the turn has at least one call and every check passed (fail closed)."""
        return bool(self.calls) and not self.issues and all(c.ok for c in self.calls)

    def summary(self) -> str:
        lines = [f"stop_reason={self.stop_reason!r} calls={len(self.calls)} executable={self.executable}"]
        lines += [f"  ! {i}" for i in self.issues]
        for c in self.calls:
            mark = "✅" if c.ok else f"❌ {c.layer}"
            lines.append(f"  {mark:<16} {c.name}({json.dumps(c.input, ensure_ascii=False)[:90]})")
            lines += [f"      - {p}" for p in c.problems]
        return "\n".join(lines)


def _field_layer(err: dict) -> str:
    return "L3 constraint" if err["type"] in _CONSTRAINT_ERRORS else "L2 schema"


class InvocationValidator:
    """Checks a response's tool calls against the compiled contract. Never executes anything."""

    def __init__(self, toolset: CompiledToolset):
        self.toolset = toolset

    def validate_call(self, block: Any) -> CallVerdict:
        name, raw = getattr(block, "name", None), getattr(block, "input", None)
        v = CallVerdict(id=getattr(block, "id", "?"), name=name, input=raw)
        spec = self.toolset.specs.get(name)
        if spec is None:                                                   # L1
            v.layer, v.problems = "L1 tool", [f"unknown tool {name!r}"]
            return v
        if not isinstance(raw, dict):                                      # L2
            v.layer, v.problems = "L2 schema", [f"input must be a JSON object, got {type(raw).__name__}"]
            return v
        try:
            v.args = spec.input_model.model_validate(raw, strict=True)      # strict: "2" is not 2
        except ValidationError as e:
            errs = e.errors()
            v.layer = "L2 schema" if any(_field_layer(x) == "L2 schema" for x in errs) else "L3 constraint"
            v.problems = [f"{'.'.join(map(str, x['loc'])) or '$'}: {x['msg']}" for x in errs]
            return v
        for check in spec.checks:                                          # L4
            problem = check(v.args)
            if problem:
                v.problems.append(problem)
        if v.problems:
            v.layer = "L4 semantic"
        return v

    def validate(self, message: Any) -> InvocationReport:
        ts = self.toolset
        stop = getattr(message, "stop_reason", None)
        blocks = list(getattr(message, "content", None) or [])
        calls = [self.validate_call(b) for b in blocks if getattr(b, "type", None) == "tool_use"]
        issues: list[str] = []

        # Termination: a cut-off or refused turn is never executed
        if stop == "max_tokens":
            issues.append("truncated (max_tokens): tool input may be incomplete; retry with more tokens")
        elif stop == "refusal":
            issues.append("refused: do not execute anything from this turn")
        elif calls and stop != "tool_use":
            issues.append(f"tool_use blocks present but stop_reason={stop!r}")

        # Selection contract
        if ts.requested is Selection.DISABLED and calls:
            issues.append("tool call made while tools were disabled")
        if ts.require_call and not calls and stop not in ("max_tokens", "refusal"):
            issues.append("a tool call was required but the model answered in text")
        if ts.forced_tool and any(c.name != ts.forced_tool for c in calls):
            issues.append(f"expected only `{ts.forced_tool}`, got {[c.name for c in calls]}")
        if ts.max_calls is not None and len(calls) > ts.max_calls:
            issues.append(f"{len(calls)} calls but parallel calls are disabled (max {ts.max_calls})")

        # Batch policy: a write must be the only call in its turn (parallel can't be disabled per tool)
        writes = [c for c in calls if (s := ts.specs.get(c.name)) and s.side_effect == "write"]
        if writes and len(calls) > 1:
            issues.append(f"write tool {[c.name for c in writes]} batched with other calls; "
                          "writes must be alone in a turn")
        seen = set()
        for c in calls:
            key = (c.name, json.dumps(c.input, sort_keys=True))
            if key in seen:
                issues.append(f"duplicate call {c.name}({c.input})")
            seen.add(key)

        return InvocationReport(stop_reason=stop, calls=calls, issues=issues)


# ---------------------------------------------------------------------------
# Contract versioning: is a new tool contract compatible with the old one?
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ContractChange:
    tool: str
    change: str
    breaking: bool

    def __str__(self) -> str:
        return f"{'BREAKING' if self.breaking else 'compatible':<10} [{self.tool}] {self.change}"


def _props(schema: dict) -> tuple[dict, set]:
    return schema.get("properties", {}), set(schema.get("required", []))


def _enum(p: dict) -> Optional[set]:
    if "enum" in p:
        return set(p["enum"])
    for alt in p.get("anyOf", []):
        if "enum" in alt:
            return set(alt["enum"])
    return None


def _type(p: dict) -> Any:
    return p.get("type") or sorted(json.dumps(a.get("type")) for a in p.get("anyOf", []))


def diff_contracts(old: Sequence[dict], new: Sequence[dict]) -> list[ContractChange]:
    """Compare two `tools` lists (wire format). 'Breaking' = calls valid under the old contract
    (stored examples, replayed history, downstream executors) can fail under the new one.
    Every change of any kind also invalidates the prompt cache from `tools` onward."""
    o, n = {t["name"]: t for t in old}, {t["name"]: t for t in new}
    out: list[ContractChange] = []
    for name in sorted(o.keys() - n.keys()):
        out.append(ContractChange(name, "tool removed", True))
    for name in sorted(n.keys() - o.keys()):
        out.append(ContractChange(name, "tool added", False))
    for name in sorted(o.keys() & n.keys()):
        a, b = o[name], n[name]
        if a.get("description") != b.get("description"):
            out.append(ContractChange(name, "description changed (selection behaviour may shift)", False))
        if a.get("strict") != b.get("strict"):
            out.append(ContractChange(name, f"strict {a.get('strict')} -> {b.get('strict')}", False))
        (pa, ra), (pb, rb) = _props(a["input_schema"]), _props(b["input_schema"])
        for p in sorted(pa.keys() - pb.keys()):
            out.append(ContractChange(name, f"parameter '{p}' removed", True))
        for p in sorted(pb.keys() - pa.keys()):
            req = p in rb
            out.append(ContractChange(name, f"parameter '{p}' added ({'required' if req else 'optional'})", req))
        for p in sorted(pa.keys() & pb.keys()):
            if p in rb and p not in ra:
                out.append(ContractChange(name, f"parameter '{p}' became required", True))
            if _type(pa[p]) != _type(pb[p]):
                out.append(ContractChange(name, f"parameter '{p}' type {_type(pa[p])} -> {_type(pb[p])}", True))
            ea, eb = _enum(pa[p]), _enum(pb[p])
            if ea is not None and eb is not None:
                if ea - eb:
                    out.append(ContractChange(name, f"'{p}' enum values removed {sorted(ea - eb)}", True))
                if eb - ea:
                    out.append(ContractChange(name, f"'{p}' enum values added {sorted(eb - ea)}", False))
    return out
