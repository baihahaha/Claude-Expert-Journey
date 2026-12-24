"""
completion_gateway.py

One front door for Claude calls in the M01 labs. It combines:

  * reasoning_controller.ReasoningController   -> what thinking config to send (pre-request)
  * a tool loop that keeps the turn intact      -> thinking blocks passed back unchanged,
                                                   same thinking config for the whole turn
  * completion_classifier.classify              -> is the result usable? (post-response)
  * a retry policy                              -> truncation goes back to the controller

Business code calls gateway.complete(...) and gets a GatewayResult. It never sees a
half-finished or misconfigured response as a success.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, Optional

import anthropic

try:  # inside the installed `claudekit` package
    from .completion_classifier import (Action, CompletionResult, Status, classify, interrupted)
    from .reasoning_controller import Depth, ReasoningController, ReasoningPlan, ThinkingReport
except ImportError:  # flat import from the M01 folder (notebooks)
    from completion_classifier import (Action, CompletionResult, Status, classify, interrupted)
    from reasoning_controller import Depth, ReasoningController, ReasoningPlan, ThinkingReport


@dataclass(frozen=True)
class Attempt:
    number: int
    plan: str
    status: str
    stop_reason: Optional[str]
    thinking_tokens: Optional[int]
    output_tokens: Optional[int]
    tool_rounds: int
    note: str = ""


@dataclass
class GatewayResult:
    result: CompletionResult
    plan: ReasoningPlan
    report: Optional[ThinkingReport]
    message: Any = None                       # final anthropic Message (None if the call failed)
    transcript: list = field(default_factory=list)   # full history incl. the final assistant turn
    attempts: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.result.ok

    def summary(self) -> str:
        lines = [f"{'#':<2} {'status':<17} {'stop':<11} {'think':>6} {'out':>6} {'tools':>5}  plan / note"]
        for a in self.attempts:
            lines.append(f"{a.number:<2} {a.status:<17} {str(a.stop_reason):<11} "
                         f"{str(a.thinking_tokens):>6} {str(a.output_tokens):>6} {a.tool_rounds:>5}  {a.plan}"
                         + (f"  [{a.note}]" if a.note else ""))
        return "\n".join(lines)


class CompletionGateway:
    def __init__(self, client: anthropic.Anthropic, controller: ReasoningController,
                 *, max_attempts: int = 3, max_tool_rounds: int = 5):
        self.client = client
        self.controller = controller
        self.max_attempts = max_attempts
        self.max_tool_rounds = max_tool_rounds

    # ---------------------------------------------------------------------------------
    def complete(self, *, model: str, messages: list, system: Optional[str] = None,
                 depth: Depth = Depth.STANDARD, answer_tokens: int = 1024,
                 max_tokens: Optional[int] = None,
                 tools: Optional[list] = None,
                 tool_handlers: Optional[Mapping[str, Callable[..., Any]]] = None,
                 validate: Optional[Callable[[str], Any]] = None,
                 output_schema: Optional[dict] = None,
                 expected_stop_sequences: Iterable[str] = ()) -> GatewayResult:
        plan = self.controller.plan(model, depth, answer_tokens=answer_tokens,
                                    uses_tools=bool(tools), max_tokens=max_tokens)
        attempts: list[Attempt] = []
        history = list(messages)
        stripped_once = False
        message, report, transcript = None, None, history
        result = interrupted(RuntimeError("no attempt completed"))

        for n in range(1, self.max_attempts + 1):
            try:
                message, transcript, rounds = self._run_turn(plan, history, system, tools, tool_handlers, output_schema)
            except anthropic.BadRequestError as e:
                if _is_binding_error(e) and not stripped_once:
                    # Preserved-thinking prefix check failed: the history was edited after a
                    # thinking block was produced. Recover once by stripping thinking.
                    history, stripped_once = self.controller.strip_thinking(history), True
                    attempts.append(Attempt(n, plan.describe(), "binding_error", None, None, None, 0,
                                            "stripped thinking blocks, retrying once"))
                    continue
                result = interrupted(e)
                attempts.append(Attempt(n, plan.describe(), result.status.value, None, None, None, 0, result.detail[:120]))
                return GatewayResult(result, plan, None, None, history, attempts)
            except (anthropic.APIConnectionError, anthropic.APIStatusError) as e:
                result = interrupted(e)
                attempts.append(Attempt(n, plan.describe(), result.status.value, None, None, None, 0, type(e).__name__))
                if result.action is Action.RETRY and n < self.max_attempts:
                    continue
                return GatewayResult(result, plan, None, None, history, attempts)

            report = self.controller.inspect(message)
            result = classify(message, validate=validate, expected_stop_sequences=expected_stop_sequences)
            note = "; ".join(plan.notes)
            attempts.append(Attempt(n, plan.describe(), result.status.value, message.stop_reason,
                                    report.thinking_tokens, report.output_tokens, rounds, note))

            if result.status is Status.TRUNCATED and n < self.max_attempts:
                better = self.controller.adjust_after_truncation(plan, report)
                if better is not None:
                    plan = better         # regenerate from the ORIGINAL history with the new plan
                    continue
            elif result.action is Action.RETRY and n < self.max_attempts:
                continue
            break

        return GatewayResult(result, plan, report, message, transcript, attempts)

    # ---------------------------------------------------------------------------------
    def _run_turn(self, plan: ReasoningPlan, history: list, system, tools, tool_handlers, output_schema=None):
        """One assistant turn, including any tool round trips. The SAME plan is used for every
        request in the turn: thinking must not be toggled in the middle of a tool loop."""
        transcript = list(history)
        kwargs = plan.request_kwargs()
        if system is not None:
            kwargs["system"] = system
        if tools:
            kwargs["tools"] = tools
        if output_schema:   # structured outputs sit next to effort inside output_config
            kwargs["output_config"] = {**kwargs.get("output_config", {}),
                                       "format": {"type": "json_schema", "schema": output_schema}}

        rounds = 0
        while True:
            message = self.client.messages.create(messages=transcript, **kwargs)
            transcript.append(self.controller.assistant_turn(message))   # blocks unchanged
            if message.stop_reason != "tool_use" or not tool_handlers or rounds >= self.max_tool_rounds:
                return message, transcript, rounds
            rounds += 1
            transcript.append({"role": "user", "content": [
                _run_tool(block, tool_handlers) for block in message.content if block.type == "tool_use"
            ]})


def _run_tool(block, handlers) -> dict:
    fn = handlers.get(block.name)
    try:
        if fn is None:
            raise KeyError(f"no handler for tool {block.name!r}")
        out = fn(**block.input)
        return {"type": "tool_result", "tool_use_id": block.id,
                "content": out if isinstance(out, str) else json.dumps(out)}
    except Exception as exc:   # report tool failures to the model instead of crashing the turn
        return {"type": "tool_result", "tool_use_id": block.id, "content": f"error: {exc}", "is_error": True}


def _is_binding_error(e: Exception) -> bool:
    return "bound to a different conversation" in str(e)
