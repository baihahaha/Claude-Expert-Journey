"""
completion_classifier.py

Decide whether a Claude Messages API response is a finished, usable business result.

Rule: fail closed. A response counts as a success ONLY if
  1. generation ended on purpose (end_turn, or a stop sequence you listed as a terminator),
  2. it contains answer text, and
  3. that text passes your validator (when you give one).
Every other outcome gets a Status and a recommended next Action.

Works with real `anthropic.types.Message` objects and with any object that has the
same attributes (handy for offline tests).
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Iterable, Mapping, Optional


class Status(str, Enum):
    COMPLETE = "complete"
    TRUNCATED = "truncated"
    CONTEXT_EXCEEDED = "context_exceeded"
    NEEDS_TOOL = "needs_tool"
    PAUSED = "paused"
    REFUSED = "refused"
    UNEXPECTED_STOP = "unexpected_stop"
    UNKNOWN = "unknown"
    EMPTY = "empty"
    INVALID_OUTPUT = "invalid_output"
    INTERRUPTED = "interrupted"


class Action(str, Enum):
    ACCEPT = "accept"
    RETRY_WITH_MORE_TOKENS = "retry_with_more_tokens"
    REDUCE_CONTEXT = "reduce_context"
    RUN_TOOLS = "run_tools"
    RESUME = "resume"
    RETRY = "retry"
    HUMAN_REVIEW = "human_review"


@dataclass(frozen=True)
class CompletionResult:
    status: Status
    action: Action
    stop_reason: Optional[str]
    text: str = ""
    value: Any = None            # validator output (or the text) when COMPLETE
    detail: str = ""
    output_tokens: Optional[int] = None

    @property
    def ok(self) -> bool:
        return self.status is Status.COMPLETE

    def unwrap(self) -> Any:
        """Return the usable value, or raise IncompleteResponseError. Use this in business code."""
        if not self.ok:
            raise IncompleteResponseError(self)
        return self.value


class IncompleteResponseError(RuntimeError):
    def __init__(self, result: CompletionResult):
        super().__init__(f"{result.status.value} -> {result.action.value}: {result.detail}")
        self.result = result


# Endings that are never a final answer: stop_reason -> (status, action, detail)
_NOT_FINAL = {
    "max_tokens": (Status.TRUNCATED, Action.RETRY_WITH_MORE_TOKENS,
                   "hit max_tokens; the output is cut off"),
    "model_context_window_exceeded": (Status.CONTEXT_EXCEEDED, Action.REDUCE_CONTEXT,
                   "context window is full; the output is cut off"),
    "tool_use": (Status.NEEDS_TOOL, Action.RUN_TOOLS,
                 "model is waiting for tool results"),
    "pause_turn": (Status.PAUSED, Action.RESUME,
                   "server-side tool loop paused; send the response back unchanged to resume"),
    "refusal": (Status.REFUSED, Action.HUMAN_REVIEW,
                "model declined the request"),
}

# 4xx errors other than 408/409/429 mean the request itself is wrong; retrying will not help.
_RETRYABLE_STATUS = {408, 409, 429}


def _blocks(message) -> list:
    return list(getattr(message, "content", None) or [])


def _text_of(message) -> str:
    return "".join(getattr(b, "text", "") for b in _blocks(message) if getattr(b, "type", None) == "text")


def classify(
    message,
    *,
    expected_stop_sequences: Iterable[str] = (),
    validate: Optional[Callable[[str], Any]] = None,
) -> CompletionResult:
    """Classify a finished API call. `validate(text)` returns a parsed value or raises."""
    stop_reason = getattr(message, "stop_reason", None)
    text = _text_of(message)
    out_tokens = getattr(getattr(message, "usage", None), "output_tokens", None)

    def result(status, action, detail="", value=None):
        return CompletionResult(status, action, stop_reason, text, value, detail, out_tokens)

    # Layer 1: termination
    if stop_reason in _NOT_FINAL:
        status, action, detail = _NOT_FINAL[stop_reason]
        if stop_reason == "max_tokens" and any(getattr(b, "type", None) == "tool_use" for b in _blocks(message)):
            detail += "; a tool call's input may be incomplete - never execute it"
        if stop_reason == "refusal":
            sd = getattr(message, "stop_details", None)
            detail += f" (category={getattr(sd, 'category', None)!r}, explanation={getattr(sd, 'explanation', None)!r})"
        return result(status, action, detail)

    if stop_reason == "stop_sequence":
        seq = getattr(message, "stop_sequence", None)
        if seq not in set(expected_stop_sequences):
            return result(Status.UNEXPECTED_STOP, Action.HUMAN_REVIEW,
                          f"stopped on {seq!r}, which is not an expected terminator; output may be cut")
    elif stop_reason != "end_turn":
        return result(Status.UNKNOWN, Action.HUMAN_REVIEW,
                      f"unrecognised stop_reason {stop_reason!r}; failing closed")

    # Layer 2: integrity
    if not text.strip():
        return result(Status.EMPTY, Action.RETRY, "ended normally but returned no answer text")

    # Layer 3: validity
    if validate is None:
        return result(Status.COMPLETE, Action.ACCEPT, value=text)
    try:
        value = validate(text)
    except Exception as exc:  # the validator decides what "invalid" means
        return result(Status.INVALID_OUTPUT, Action.RETRY, f"validation failed: {exc}")
    return result(Status.COMPLETE, Action.ACCEPT, value=value)


def interrupted(error: BaseException, partial_text: str = "") -> CompletionResult:
    """Classify a call that raised instead of returning a Message (network drop, mid-stream error...)."""
    code = getattr(error, "status_code", None)
    if code is not None and 400 <= code < 500 and code not in _RETRYABLE_STATUS:
        action = Action.HUMAN_REVIEW
    else:
        action = Action.RETRY
    return CompletionResult(Status.INTERRUPTED, action, None, partial_text, None,
                            f"no final message: {type(error).__name__}: {error}")


def json_validator(
    required_keys: Iterable[str] = (),
    allowed_values: Optional[Mapping[str, Iterable[Any]]] = None,
) -> Callable[[str], dict]:
    """Build a validator: strict JSON object, required keys present, enum-like fields in range."""
    required = tuple(required_keys)
    allowed = {k: set(v) for k, v in (allowed_values or {}).items()}

    def _validate(text: str) -> dict:
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("expected a JSON object")
        missing = [k for k in required if k not in data]
        if missing:
            raise ValueError(f"missing keys: {missing}")
        for key, ok_values in allowed.items():
            if key in data and data[key] not in ok_values:
                raise ValueError(f"{key}={data[key]!r} not in {sorted(ok_values)}")
        return data

    return _validate
