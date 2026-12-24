"""
structured_adapter.py

Typed structured inference for the M01 labs: a Pydantic model goes in; a validated instance,
or a failure with its reason, comes out.

    adapter = StructuredAdapter(client, model="claude-haiku-5-5")
    result  = adapter.run(ClaimAudit, messages=[...], system=..., checks=[...])
    audit   = result.unwrap()          # a ClaimAudit, or StructuredOutputError

Four checks, cheapest first. Anything that fails one of them is not a success:

  1. termination  completion_classifier.classify(): only a finished turn counts. A truncated,
                  refused or paused response is a failure, never "JSON with a few bits missing".
  2. wire schema  The API's grammar guarantees the JSON shape (types, enums, required keys).
  3. client rules Pydantic re-reads the JSON and enforces what the grammar cannot:
                  ge/le, max_length, custom validators.
  4. semantics    Your checks: is the typed value true, grounded in the source, and
                  consistent with the business rules?

Retry policy
  truncated              -> retry with a bigger max_tokens (up to token_ceiling)
  client rules/semantics -> one repair turn: tell the model exactly what failed
  refused / other        -> no retry; return the failure for human review
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Generic, Optional, Sequence, TypeVar

import anthropic
from anthropic import transform_schema
from pydantic import BaseModel

try:  # inside the installed `claudekit` package
    from .completion_classifier import Status, classify, interrupted
except ImportError:  # flat import from the M01 folder (notebooks)
    from completion_classifier import Status, classify, interrupted

T = TypeVar("T", bound=BaseModel)
Check = Callable[[Any], Optional[str]]  # returns a problem description, or None when the value is fine

# Published limits, added up across all strict schemas in one request (structured outputs docs).
LIMITS = {"strict_tools": 20, "optional_params": 24, "union_params": 16}


class Outcome(str, Enum):
    OK = "ok"
    TRUNCATED = "truncated"              # ran out of max_tokens, even after retries
    REFUSED = "refused"                  # stop_reason == "refusal": the output may not match the schema
    SCHEMA_INVALID = "schema_invalid"    # JSON broke a client-side rule (ge, max_length, validator...)
    SEMANTIC_INVALID = "semantic_invalid"  # schema-valid, but your checks say it is wrong
    FAILED = "failed"                    # API error, empty output, unknown stop_reason...


@dataclass(frozen=True)
class Attempt:
    number: int
    outcome: Outcome
    stop_reason: Optional[str]
    max_tokens: int
    input_tokens: Optional[int]
    output_tokens: Optional[int]
    detail: str = ""


@dataclass
class StructuredResult(Generic[T]):
    outcome: Outcome
    value: Optional[T]                   # set only when outcome is OK
    candidate: Optional[T] = None        # last schema-valid value that failed semantics (for a reviewer)
    issues: list = field(default_factory=list)
    attempts: list = field(default_factory=list)
    message: Any = None                  # last raw API message

    @property
    def ok(self) -> bool:
        return self.outcome is Outcome.OK

    def unwrap(self) -> T:
        if not self.ok:
            raise StructuredOutputError(self)
        return self.value

    def summary(self) -> str:
        rows = [f"{'#':<2} {'outcome':<17} {'stop':<11} {'max_tok':>7} {'in':>6} {'out':>6}  detail"]
        for a in self.attempts:
            rows.append(f"{a.number:<2} {a.outcome.value:<17} {str(a.stop_reason):<11} {a.max_tokens:>7} "
                        f"{str(a.input_tokens):>6} {str(a.output_tokens):>6}  {a.detail[:90]}")
        return "\n".join(rows)


class StructuredOutputError(RuntimeError):
    def __init__(self, result: StructuredResult):
        super().__init__(f"{result.outcome.value}: {'; '.join(result.issues) or 'see result.attempts'}")
        self.result = result


# ---------------------------------------------------------------------------------------------
def lint_schema(schema: dict) -> dict:
    """Count what drives grammar size and flag known pitfalls. Runs locally; costs nothing."""
    report = {"optional_params": 0, "union_params": 0, "warnings": []}

    def walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            if "anyOf" in node or isinstance(node.get("type"), list):
                report["union_params"] += 1
            if node.get("type") == "object":
                props = node.get("properties") or {}
                if not props:
                    report["warnings"].append(
                        f"{path or '<root>'}: object with no properties; Claude can only return {{}} "
                        "(dict/Mapping field?) - use a nested model or a list of {key, value} items")
                required = set(node.get("required") or [])
                report["optional_params"] += sum(1 for k in props if k not in required)
            for key, child in node.items():
                walk(child, f"{path}.{key}" if path else key)
        elif isinstance(node, list):
            for i, child in enumerate(node):
                walk(child, f"{path}[{i}]")

    walk(schema, "")
    for name in ("optional_params", "union_params"):
        if report[name] > LIMITS[name]:
            report["warnings"].append(f"{name}={report[name]} exceeds the API limit of {LIMITS[name]} (400)")
    return report


# ---------------------------------------------------------------------------------------------
class StructuredAdapter:
    """One front door for structured extraction. Business code gets a typed value or an explicit failure."""

    def __init__(self, client: anthropic.Anthropic, *, model: str, effort: str = "low",
                 max_tokens: int = 2048, token_ceiling: int = 16000, max_attempts: int = 3,
                 repair: bool = True):
        self.client = client
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.token_ceiling = token_ceiling
        self.max_attempts = max_attempts
        self.repair = repair
        self._schemas: dict = {}

    def schema_for(self, output_type: type[BaseModel]) -> dict:
        """Pydantic model -> API-compatible schema. Built once per class: a stable schema keeps the grammar cache warm."""
        if output_type not in self._schemas:
            schema = transform_schema(output_type)
            lint = lint_schema(schema)
            hard = [w for w in lint["warnings"] if "exceeds the API limit" in w]
            if hard:
                raise ValueError(f"{output_type.__name__}: " + "; ".join(hard))
            self._schemas[output_type] = schema
        return self._schemas[output_type]

    # -----------------------------------------------------------------------------------------
    def run(self, output_type: type[T], *, messages: list, system: Optional[str] = None,
            checks: Sequence[Check] = (), max_tokens: Optional[int] = None) -> StructuredResult[T]:
        schema = self.schema_for(output_type)
        convo = list(messages)
        tokens = max_tokens or self.max_tokens
        attempts: list[Attempt] = []
        candidate: Optional[T] = None
        issues: list[str] = []
        msg = None

        def log(outcome: Outcome, detail: str = "", m: Any = None) -> None:
            usage = getattr(m, "usage", None)
            attempts.append(Attempt(len(attempts) + 1, outcome, getattr(m, "stop_reason", None), tokens,
                                    getattr(usage, "input_tokens", None), getattr(usage, "output_tokens", None),
                                    detail))

        def done(outcome: Outcome, value: Optional[T] = None) -> StructuredResult[T]:
            return StructuredResult(outcome, value, candidate, issues, attempts, msg)

        for _ in range(self.max_attempts):
            # ---- call ------------------------------------------------------------------------
            try:
                msg = self.client.messages.create(
                    model=self.model, max_tokens=tokens, messages=convo,
                    **({"system": system} if system else {}),
                    output_config={"effort": self.effort,
                                   "format": {"type": "json_schema", "schema": schema}},
                )
            except anthropic.APIError as exc:   # the SDK has already retried 429/5xx; a 400 is a bug in the request
                issues = [interrupted(exc).detail]
                log(Outcome.FAILED, issues[0])
                return done(Outcome.FAILED)

            # ---- layers 1-3: termination, then JSON + Pydantic ---------------------------------
            r = classify(msg, validate=output_type.model_validate_json)

            if r.status is Status.TRUNCATED:
                issues = [r.detail]
                log(Outcome.TRUNCATED, r.detail, msg)
                if tokens >= self.token_ceiling:
                    return done(Outcome.TRUNCATED)
                tokens = min(tokens * 2, self.token_ceiling)
                continue                                  # same conversation, more room

            if r.status is Status.REFUSED:
                issues = [r.detail]
                log(Outcome.REFUSED, r.detail, msg)
                return done(Outcome.REFUSED)              # never retry a refusal blindly

            if r.status is Status.INVALID_OUTPUT:
                issues = [r.detail[:500]]
                log(Outcome.SCHEMA_INVALID, issues[0], msg)
                if not self.repair:
                    return done(Outcome.SCHEMA_INVALID)
                convo = self._repair_turn(convo, msg, issues)
                continue

            if not r.ok:                                  # empty, unknown stop_reason, tool_use...
                issues = [f"{r.status.value}: {r.detail}"]
                log(Outcome.FAILED, issues[0], msg)
                return done(Outcome.FAILED)

            # ---- layer 4: semantics -------------------------------------------------------------
            value: T = r.value
            problems = [p for check in checks if (p := check(value))]
            if not problems:
                issues = []
                log(Outcome.OK, "", msg)
                return done(Outcome.OK, value)

            candidate, issues = value, problems
            log(Outcome.SEMANTIC_INVALID, "; ".join(problems), msg)
            if not self.repair:
                return done(Outcome.SEMANTIC_INVALID)
            convo = self._repair_turn(convo, msg, problems)

        return done(attempts[-1].outcome)

    @staticmethod
    def _repair_turn(convo: list, msg: Any, problems: Sequence[str]) -> list:
        """Keep the model's answer (thinking blocks included, unchanged) and add a user turn listing what failed."""
        feedback = ("Your previous JSON was rejected by validation:\n- " + "\n- ".join(problems) +
                    "\nRe-read the source and return a corrected JSON object. "
                    "If a value is not stated in the source, use null or needs_review instead of guessing.")
        return convo + [{"role": "assistant", "content": msg.content},
                        {"role": "user", "content": feedback}]
