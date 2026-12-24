"""
reasoning_controller.py

Capability-aware control of Claude's native thinking.

The business asks for a reasoning *depth* (off / light / standard / deep). The controller
turns that into the request fields the chosen model actually accepts:

  * adaptive thinking + output_config.effort   (Claude 4.6 and later)
  * extended thinking with budget_tokens        (Haiku 4.5 and other older models)
  * disabled / between_tools / nothing           (when the caller wants thinking off)

It also sizes max_tokens so thinking cannot starve the visible answer, reads thinking
usage back out of a response, and decides how to adjust after a truncation.

Capabilities come from the Models API (`client.models.retrieve(id).capabilities`), so a new
model works without code changes. Fixture dicts can be used instead for offline tests.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Mapping, Optional


class Depth(str, Enum):
    """Business-level reasoning intent. Ordered from cheapest to most thorough."""
    OFF = "off"
    LIGHT = "light"
    STANDARD = "standard"
    DEEP = "deep"


_ORDER = [Depth.OFF, Depth.LIGHT, Depth.STANDARD, Depth.DEEP]

# Adaptive models: depth -> effort level, and the max_tokens room we reserve for thinking.
EFFORT_FOR = {Depth.OFF: "low", Depth.LIGHT: "low", Depth.STANDARD: "medium", Depth.DEEP: "high"}
ADAPTIVE_HEADROOM = {"low": 2048, "medium": 4096, "high": 8192}
# Manual (extended thinking) models: depth -> budget_tokens. The API minimum is 1024.
BUDGET_FOR = {Depth.LIGHT: 1024, Depth.STANDARD: 4096, Depth.DEEP: 8192}
MIN_BUDGET = 1024
# The Python SDK refuses non-streaming calls above ~21,333 max_tokens. We stay below it.
NON_STREAMING_CEILING = 16000
INTERLEAVED_BETA = "interleaved-thinking-2025-05-14"


# --------------------------------------------------------------------------------------
# 1. What the model can do
# --------------------------------------------------------------------------------------
@dataclass(frozen=True)
class ModelProfile:
    model_id: str
    max_output: int
    thinking_modes: frozenset   # subset of {"adaptive", "enabled", "disabled", "between_tools"}
    effort_levels: frozenset    # subset of {"low", "medium", "high", "xhigh", "max"}

    @property
    def keeps_prior_thinking(self) -> bool:
        """Do earlier turns' thinking blocks stay in context (and get billed as input)?
        Heuristic: every model that offers adaptive thinking keeps them; the manual-only
        models we can reach (Haiku 4.5) strip them. Opus 4.5 is the documented exception."""
        return "adaptive" in self.thinking_modes

    @classmethod
    def from_capabilities(cls, model_id: str, max_output: int, caps: Mapping[str, Any]) -> "ModelProfile":
        thinking = caps.get("thinking") or {}
        types = thinking.get("types") or {}
        modes = frozenset(k for k, v in types.items() if (v or {}).get("supported")) if thinking.get("supported") else frozenset()
        effort = caps.get("effort") or {}
        levels = frozenset(k for k, v in effort.items() if isinstance(v, dict) and v.get("supported")) if effort.get("supported") else frozenset()
        return cls(model_id, max_output, modes, levels)


class CapabilityRegistry:
    """Looks up and caches ModelProfiles. Pass `fixtures` to work offline."""

    def __init__(self, client=None, fixtures: Optional[Mapping[str, ModelProfile]] = None):
        self._client = client
        self._cache: dict[str, ModelProfile] = dict(fixtures or {})

    def get(self, model_id: str) -> ModelProfile:
        if model_id not in self._cache:
            if self._client is None:
                raise KeyError(f"no profile for {model_id!r} and no client to look it up")
            info = self._client.models.retrieve(model_id)
            caps = info.to_dict().get("capabilities") or {}
            self._cache[model_id] = ModelProfile.from_capabilities(model_id, info.max_tokens, caps)
        return self._cache[model_id]


# --------------------------------------------------------------------------------------
# 2. The plan: exactly what to send
# --------------------------------------------------------------------------------------
@dataclass(frozen=True)
class ReasoningPlan:
    model: str
    depth: Depth
    mode: str                         # adaptive | enabled | disabled | between_tools | none
    thinking: Optional[dict]          # the `thinking` request field, or None to omit it
    effort: Optional[str]             # output_config.effort, or None to omit it
    max_tokens: int
    answer_tokens: int                # room reserved for the visible answer
    betas: tuple = ()
    notes: tuple = ()
    max_tokens_override: bool = False

    @property
    def budget_tokens(self) -> Optional[int]:
        return (self.thinking or {}).get("budget_tokens")

    def request_kwargs(self) -> dict:
        """Fields to splat into client.messages.create(**kwargs, messages=..., system=...)."""
        kw: dict[str, Any] = {"model": self.model, "max_tokens": self.max_tokens}
        if self.thinking is not None:
            kw["thinking"] = dict(self.thinking)
        if self.effort is not None:
            kw["output_config"] = {"effort": self.effort}
        if self.betas:
            kw["extra_headers"] = {"anthropic-beta": ",".join(self.betas)}
        return kw

    def describe(self) -> str:
        bits = [f"{self.model}", f"depth={self.depth.value}", f"mode={self.mode}"]
        if self.effort:
            bits.append(f"effort={self.effort}")
        if self.budget_tokens:
            bits.append(f"budget={self.budget_tokens}")
        bits.append(f"max_tokens={self.max_tokens}")
        return " | ".join(bits)


# --------------------------------------------------------------------------------------
# 3. What happened: thinking usage read back from a response
# --------------------------------------------------------------------------------------
@dataclass(frozen=True)
class ThinkingReport:
    thinking_blocks: int
    redacted_blocks: int
    summary_chars: int                # length of the visible (summarized) thinking text
    thinking_tokens: Optional[int]    # billed reasoning tokens (usage.output_tokens_details)
    output_tokens: int                # all billed output tokens, thinking included
    has_text: bool
    starved: bool                     # hit max_tokens before writing any answer text
    stop_reason: Optional[str]

    @property
    def thought(self) -> bool:
        return self.thinking_blocks + self.redacted_blocks > 0 or bool(self.thinking_tokens)

    @property
    def visible_tokens(self) -> Optional[int]:
        return None if self.thinking_tokens is None else self.output_tokens - self.thinking_tokens


# --------------------------------------------------------------------------------------
# 4. The controller
# --------------------------------------------------------------------------------------
class ReasoningController:
    def __init__(self, registry: CapabilityRegistry, display: str = "summarized",
                 ceiling: int = NON_STREAMING_CEILING):
        self.registry = registry
        self.display = display        # "summarized" to see thinking, "omitted" for lower latency
        self.ceiling = ceiling

    # ---- before the call ------------------------------------------------------------
    def plan(self, model: str, depth: Depth = Depth.STANDARD, *, answer_tokens: int = 1024,
             uses_tools: bool = False, forced_tool_choice: bool = False,
             max_tokens: Optional[int] = None) -> ReasoningPlan:
        p = self.registry.get(model)
        modes, notes, betas = p.thinking_modes, [], []
        ceiling = min(p.max_output, self.ceiling)

        effort = EFFORT_FOR[depth] if EFFORT_FOR[depth] in p.effort_levels else None
        if p.effort_levels and effort is None:
            notes.append(f"effort {EFFORT_FOR[depth]!r} not offered; using model default")

        if depth is Depth.OFF:
            if "disabled" in modes:
                mode, thinking, headroom = "disabled", {"type": "disabled"}, 0
            elif "between_tools" in modes:
                mode, thinking, headroom = "between_tools", {"type": "between_tools"}, 0
            elif "adaptive" in modes:
                mode, thinking, headroom = "adaptive", self._adaptive(), ADAPTIVE_HEADROOM["low"]
                notes.append("thinking cannot be turned off on this model: adaptive at low effort")
            else:
                mode, thinking, headroom = "none", None, 0
        elif "adaptive" in modes:
            mode, thinking = "adaptive", self._adaptive()
            headroom = ADAPTIVE_HEADROOM.get(effort or "high", ADAPTIVE_HEADROOM["high"])
        elif "enabled" in modes:
            if forced_tool_choice:
                raise ValueError("manual extended thinking only allows tool_choice auto/none; "
                                 "drop the forced tool_choice or use Depth.OFF")
            budget = BUDGET_FOR[depth]
            mode, headroom = "enabled", budget
            thinking = {"type": "enabled", "budget_tokens": budget}
            if uses_tools:
                betas.append(INTERLEAVED_BETA)  # let the model think again after each tool result
        else:
            mode, thinking, headroom = "none", None, 0
            notes.append("model has no thinking support: answering without thinking")

        size = min(ceiling, answer_tokens + headroom)
        if max_tokens is not None:
            size = min(max_tokens, p.max_output)
        if mode == "enabled":
            # API rule: 1024 <= budget_tokens < max_tokens.
            budget = min(thinking["budget_tokens"], size - 1)
            if budget < MIN_BUDGET:
                raise ValueError(f"max_tokens={size} leaves no room for the 1024-token minimum budget")
            thinking = {**thinking, "budget_tokens": budget}

        return ReasoningPlan(model, depth, mode, thinking, effort, size, answer_tokens,
                             tuple(betas), tuple(notes), max_tokens is not None)

    def _adaptive(self) -> dict:
        return {"type": "adaptive", "display": self.display} if self.display else {"type": "adaptive"}

    # ---- after the call -------------------------------------------------------------
    @staticmethod
    def inspect(message) -> ThinkingReport:
        blocks = list(getattr(message, "content", None) or [])
        thinking = [b for b in blocks if getattr(b, "type", None) == "thinking"]
        redacted = [b for b in blocks if getattr(b, "type", None) == "redacted_thinking"]
        has_text = any(getattr(b, "type", None) == "text" and getattr(b, "text", "").strip() for b in blocks)
        usage = getattr(message, "usage", None)
        details = getattr(usage, "output_tokens_details", None)
        stop = getattr(message, "stop_reason", None)
        return ThinkingReport(
            thinking_blocks=len(thinking),
            redacted_blocks=len(redacted),
            summary_chars=sum(len(getattr(b, "thinking", "") or "") for b in thinking),
            thinking_tokens=getattr(details, "thinking_tokens", None),
            output_tokens=getattr(usage, "output_tokens", 0) or 0,
            has_text=has_text,
            starved=(stop == "max_tokens" and not has_text),
            stop_reason=stop,
        )

    def adjust_after_truncation(self, plan: ReasoningPlan, report: ThinkingReport) -> Optional[ReasoningPlan]:
        """Return a better plan after stop_reason == "max_tokens", or None if nothing is left to try.

        1. A caller-forced max_tokens was too small  -> go back to normal sizing.
        2. Room left under the ceiling               -> double the answer room.
        3. At the ceiling and thinking starved it    -> step depth down one level (cheaper thinking).
        """
        ceiling = min(self.registry.get(plan.model).max_output, self.ceiling)
        if plan.max_tokens_override:
            new = self.plan(plan.model, plan.depth, answer_tokens=plan.answer_tokens, uses_tools=bool(plan.betas))
            if new.max_tokens > plan.max_tokens:
                return replace(new, notes=new.notes + ("retry: removed the too-small max_tokens override",))
        if plan.max_tokens < ceiling:
            new = self.plan(plan.model, plan.depth, answer_tokens=plan.answer_tokens * 2, uses_tools=bool(plan.betas))
            return replace(new, notes=new.notes + ("retry: doubled answer room",))
        if report.starved and plan.depth is not Depth.OFF:
            lower = _ORDER[_ORDER.index(plan.depth) - 1]
            new = self.plan(plan.model, lower, answer_tokens=plan.answer_tokens, uses_tools=bool(plan.betas))
            return replace(new, notes=new.notes + (f"retry: thinking starved the answer, depth {plan.depth.value}->{lower.value}",))
        return None

    # ---- history --------------------------------------------------------------------
    @staticmethod
    def assistant_turn(message) -> dict:
        """The ONLY safe way to put a response back into history: every block, unchanged and in
        order (thinking, redacted_thinking, text, tool_use). Never rebuild it from .text."""
        return {"role": "assistant", "content": list(message.content)}

    @staticmethod
    def strip_thinking(messages: list) -> list:
        """One-time recovery after a 'bound to a different conversation' 400: remove every
        thinking / redacted_thinking block, keep text and tool_use. Not a steady-state pattern."""
        out = []
        for m in messages:
            content = m.get("content")
            if m.get("role") == "assistant" and isinstance(content, list):
                content = [b for b in content
                           if _block_type(b) not in ("thinking", "redacted_thinking")]
            out.append({**m, "content": content})
        return out


def _block_type(b) -> Optional[str]:
    return b.get("type") if isinstance(b, dict) else getattr(b, "type", None)
