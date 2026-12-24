"""
token_budget.py

Token admission and usage accounting for Claude calls in the M01 labs.

  * PRICE_BOOK / price()    -> $ per MTok by model and token category, and the cost of one response
  * ModelLimits             -> context window and output cap, read from the Models API
  * UsageRecord             -> one response's `usage` decoded into named categories
  * AdmissionController     -> BEFORE the call: physical size, logical size, output room, worst-case cost
  * UsageLedger             -> AROUND the call: per-tenant budget with reserve -> settle / release
  * guarded_create()        -> admit, reserve, call, settle in one function

Three meters, never mixed up:
  physical  = bytes on the wire         (request size limits, 10 MB per image)
  logical   = tokens in the window      (input + cache write + cache read + output)
  financial = dollars                   (each token category has its own rate)

Teaching code: in-memory, single process. The notebook lists what production needs on top.
"""
from __future__ import annotations

import json
import math
import threading
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping, Optional

import anthropic

MTOK = 1_000_000

# --------------------------------------------------------------------------------------------
# Prices. They change: keep the date next to them and refresh them from the pricing page.
# --------------------------------------------------------------------------------------------
PRICES_CHECKED = "2026-12-07"


@dataclass(frozen=True)
class Rates:
    """USD per million tokens, for each token category."""
    input: float
    cache_write_5m: float
    cache_write_1h: float
    cache_read: float
    output: float


@dataclass(frozen=True)
class ModelPrice:
    standard: Rates
    long_context: Optional[Rates] = None
    long_context_threshold: Optional[int] = None  # prompt tokens (cache included) ABOVE which long_context applies

    def tier_for(self, prompt_tokens: int) -> str:
        if self.long_context and self.long_context_threshold and prompt_tokens > self.long_context_threshold:
            return "long_context"
        return "standard"

    def rates_for(self, prompt_tokens: int) -> Rates:
        return self.long_context if self.tier_for(prompt_tokens) == "long_context" else self.standard


PRICE_BOOK: dict[str, ModelPrice] = {
    # Haiku 5.5 is priced by prompt length: over 100K prompt tokens, EVERY category costs 5x.
    "claude-haiku-5-5": ModelPrice(Rates(0.10, 0.125, 0.20, 0.01, 0.50),
                                   Rates(0.50, 0.625, 1.00, 0.05, 2.50), 100_000),
    "claude-sonnet-5-5": ModelPrice(Rates(2.00, 2.50, 4.00, 0.10, 10.00)),
    "claude-opus-5-5":   ModelPrice(Rates(4.00, 5.00, 8.00, 0.20, 20.00)),
    # added 2026-12-23 (M06.10/M07.1): released 2026-12-21; $2/$10 and $4/$20, cache reads 5% (docs: Models overview).
    # Cache-write rates follow the standard 1.25x / 2x multipliers.
    "claude-sonnet-5-6": ModelPrice(Rates(2.00, 2.50, 4.00, 0.10, 10.00)),
    "claude-opus-5-6":   ModelPrice(Rates(4.00, 5.00, 8.00, 0.20, 20.00)),
    "claude-haiku-4-5":  ModelPrice(Rates(1.00, 1.25, 2.00, 0.10, 5.00)),
}
US_GEO_MULTIPLIER = 1.1   # inference_geo="us" on Claude 4.6+ models
BATCH_MULTIPLIER = 0.5    # Message Batches API


class UnknownPrice(KeyError):
    """No price for this model or mode. Fail loudly: a silent $0 is worse than an error."""


# --------------------------------------------------------------------------------------------
# Decoding usage
# --------------------------------------------------------------------------------------------
def _get(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


@dataclass(frozen=True)
class UsageRecord:
    model: str
    input_uncached: int     # usage.input_tokens: only the tokens AFTER the last cache breakpoint
    cache_write_5m: int
    cache_write_1h: int
    cache_read: int
    output: int             # includes thinking tokens
    thinking: Optional[int]
    inference_geo: Optional[str] = None
    service_tier: Optional[str] = None
    speed: Optional[str] = None
    server_tool_use: Optional[dict] = None
    stop_reason: Optional[str] = None

    @classmethod
    def from_message(cls, msg: Any) -> "UsageRecord":
        u = _get(msg, "usage")
        total_write = _get(u, "cache_creation_input_tokens", 0) or 0
        split = _get(u, "cache_creation")
        w5 = _get(split, "ephemeral_5m_input_tokens", 0) or 0
        w1 = _get(split, "ephemeral_1h_input_tokens", 0) or 0
        if w5 + w1 < total_write:          # older responses carry no split: book the rest at the 5m rate
            w5 += total_write - (w5 + w1)
        stu = _get(u, "server_tool_use")
        if stu is not None and not isinstance(stu, Mapping):
            stu = stu.to_dict() if hasattr(stu, "to_dict") else dict(vars(stu))
        return cls(
            model=_get(msg, "model"),
            input_uncached=_get(u, "input_tokens", 0) or 0,
            cache_write_5m=w5,
            cache_write_1h=w1,
            cache_read=_get(u, "cache_read_input_tokens", 0) or 0,
            output=_get(u, "output_tokens", 0) or 0,
            thinking=_get(_get(u, "output_tokens_details"), "thinking_tokens"),
            inference_geo=_get(u, "inference_geo"),
            service_tier=_get(u, "service_tier"),
            speed=_get(u, "speed"),
            server_tool_use=stu or None,
            stop_reason=_get(msg, "stop_reason"),
        )

    @property
    def cache_write(self) -> int:
        return self.cache_write_5m + self.cache_write_1h

    @property
    def prompt_tokens(self) -> int:
        """Logical input size: everything the model read. Caching changes the price, not this number."""
        return self.input_uncached + self.cache_write + self.cache_read

    @property
    def context_tokens(self) -> int:
        """Window used by this request: the whole prompt plus everything generated."""
        return self.prompt_tokens + self.output

    @property
    def itpm_tokens(self) -> int:
        """What counts toward the input-tokens-per-minute limit: cache reads do not."""
        return self.input_uncached + self.cache_write

    @property
    def visible_output(self) -> Optional[int]:
        return None if self.thinking is None else self.output - self.thinking

    @property
    def cache_hit_ratio(self) -> float:
        return self.cache_read / self.prompt_tokens if self.prompt_tokens else 0.0


@dataclass(frozen=True)
class Cost:
    lines: dict           # category -> USD, before multipliers
    multiplier: float
    tier: str

    @property
    def total(self) -> float:
        return sum(self.lines.values()) * self.multiplier


def price(usage: UsageRecord, book: Mapping[str, ModelPrice] = PRICE_BOOK, *, batch: bool = False) -> Cost:
    if usage.model not in book:
        raise UnknownPrice(f"no price for model {usage.model!r}")
    if usage.speed not in (None, "standard"):
        raise UnknownPrice(f"no price for speed={usage.speed!r} on {usage.model}")
    if usage.server_tool_use and any(v for v in usage.server_tool_use.values()):
        # e.g. web search is billed per search on top of tokens. Not modelled here: refuse to under-report.
        raise UnknownPrice(f"server tool fees not modelled: {usage.server_tool_use}")
    p = book[usage.model]
    r = p.rates_for(usage.prompt_tokens)
    lines = {
        "input":          usage.input_uncached * r.input / MTOK,
        "cache_write_5m": usage.cache_write_5m * r.cache_write_5m / MTOK,
        "cache_write_1h": usage.cache_write_1h * r.cache_write_1h / MTOK,
        "cache_read":     usage.cache_read * r.cache_read / MTOK,
        "output":         usage.output * r.output / MTOK,
    }
    mult = (US_GEO_MULTIPLIER if usage.inference_geo == "us" else 1.0) * (BATCH_MULTIPLIER if batch else 1.0)
    return Cost(lines, mult, p.tier_for(usage.prompt_tokens))


# --------------------------------------------------------------------------------------------
# Model limits (logical capacity)
# --------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class ModelLimits:
    context_window: int   # Models API: max_input_tokens. The window holds input AND output.
    max_output: int       # Models API: max_tokens. Hard cap on one response.

    @classmethod
    def from_api(cls, client: anthropic.Anthropic, model: str) -> "ModelLimits":
        info = client.models.retrieve(model)
        return cls(context_window=info.max_input_tokens, max_output=info.max_tokens)


def output_room(limits: ModelLimits, prompt_tokens: int, requested_max_tokens: int) -> int:
    """The most output this request can actually produce."""
    return max(0, min(requested_max_tokens, limits.max_output, limits.context_window - prompt_tokens))


# --------------------------------------------------------------------------------------------
# Admission (before the call)
# --------------------------------------------------------------------------------------------
class Verdict(str, Enum):
    ADMIT = "admit"        # send as is
    ADJUST = "adjust"      # send the modified request (max_tokens lowered)
    REJECT = "reject"      # do not send


@dataclass
class AdmissionDecision:
    verdict: Verdict
    request: dict                     # the request to send (a copy; may be modified)
    reasons: list = field(default_factory=list)
    body_bytes: int = 0               # physical
    media_items: int = 0
    estimated_prompt: int = 0         # logical (count_tokens or heuristic)
    prompt_with_margin: int = 0
    estimate_source: str = ""         # "count_tokens" | "heuristic"
    max_tokens: int = 0
    worst_case_cost: float = 0.0      # financial upper bound for THIS request
    price_tier: str = "standard"
    requires_streaming: bool = False

    @property
    def admitted(self) -> bool:
        return self.verdict is not Verdict.REJECT


_COUNT_FIELDS = ("model", "messages", "system", "tools", "tool_choice", "thinking", "output_config")
_MEDIA_TYPES = ("image", "document")


def _blocks(request: Mapping):
    """Every content block in system and messages, nested tool_result content included."""
    sys_ = request.get("system")
    if isinstance(sys_, list):
        yield from sys_
    for m in request.get("messages", []):
        content = m.get("content") if isinstance(m, Mapping) else None
        if isinstance(content, list):
            for b in content:
                yield b
                inner = b.get("content") if isinstance(b, Mapping) else None
                if isinstance(inner, list):
                    yield from inner


def _uses_cache(request: Mapping) -> Optional[str]:
    """None, '5m' or '1h': the most expensive cache write this request could cause."""
    marks = []
    if request.get("cache_control"):
        marks.append(request["cache_control"])
    for t in request.get("tools") or []:
        if isinstance(t, Mapping) and t.get("cache_control"):
            marks.append(t["cache_control"])
    for b in _blocks(request):
        if isinstance(b, Mapping) and b.get("cache_control"):
            marks.append(b["cache_control"])
    if not marks:
        return None
    return "1h" if any(m.get("ttl") == "1h" for m in marks) else "5m"


class AdmissionController:
    def __init__(self, client: anthropic.Anthropic, *,
                 price_book: Mapping[str, ModelPrice] = PRICE_BOOK,
                 limits: Optional[Mapping[str, ModelLimits]] = None,
                 max_request_bytes: int = 128 * 1024 * 1024,     # Claude API, Messages endpoint
                 max_image_b64_bytes: int = 10 * 1024 * 1024,    # per image, measured on the base64 string
                 max_media_items: int = 600,                     # images + PDF pages (approximated per block)
                 safety_margin: float = 0.02,                    # count_tokens is an estimate
                 min_output_tokens: int = 256,
                 max_cost_per_request: Optional[float] = None,
                 stream_above_max_tokens: int = 16_000):
        self.client = client
        self.price_book = price_book
        self._limits = dict(limits or {})
        self.max_request_bytes = max_request_bytes
        self.max_image_b64_bytes = max_image_b64_bytes
        self.max_media_items = max_media_items
        self.safety_margin = safety_margin
        self.min_output_tokens = min_output_tokens
        self.max_cost_per_request = max_cost_per_request
        self.stream_above_max_tokens = stream_above_max_tokens

    def limits_for(self, model: str) -> ModelLimits:
        if model not in self._limits:
            self._limits[model] = ModelLimits.from_api(self.client, model)
        return self._limits[model]

    # -- the three checks ----------------------------------------------------------------
    def _physical(self, request: Mapping, d: AdmissionDecision) -> bool:
        d.body_bytes = len(json.dumps(request, default=str).encode("utf-8"))
        if d.body_bytes > self.max_request_bytes:
            d.reasons.append(f"physical: body {d.body_bytes:,} B > {self.max_request_bytes:,} B (API would answer 413)")
            return False
        for b in _blocks(request):
            if not isinstance(b, Mapping) or b.get("type") not in _MEDIA_TYPES:
                continue
            d.media_items += 1
            src = b.get("source") or {}
            if b["type"] == "image" and src.get("type") == "base64":
                n = len(src.get("data", ""))
                if n > self.max_image_b64_bytes:
                    d.reasons.append(f"physical: image base64 {n:,} B > {self.max_image_b64_bytes:,} B")
                    return False
        if d.media_items > self.max_media_items:
            d.reasons.append(f"physical: {d.media_items} media blocks > {self.max_media_items}")
            return False
        return True

    def _estimate(self, request: Mapping, d: AdmissionDecision) -> None:
        payload = {k: request[k] for k in _COUNT_FIELDS if k in request}
        try:
            d.estimated_prompt = self.client.messages.count_tokens(**payload).input_tokens
            d.estimate_source = "count_tokens"
        except anthropic.BadRequestError as e:
            # Server tools, MCP, url/file sources: count_tokens refuses them. Fall back to a
            # deliberately pessimistic guess (about 2 bytes per token) so admission fails safe.
            d.estimated_prompt = math.ceil(d.body_bytes / 2)
            d.estimate_source = "heuristic"
            d.reasons.append(f"logical: count_tokens refused ({str(e)[:80]}...), used bytes/2")
        d.prompt_with_margin = math.ceil(d.estimated_prompt * (1 + self.safety_margin))

    def _cost_bounds(self, model: str, prompt: int, cache: Optional[str]):
        p = self.price_book.get(model)
        if p is None:
            raise UnknownPrice(f"no price for model {model!r}")
        r = p.rates_for(prompt)
        in_rate = {None: r.input, "5m": r.cache_write_5m, "1h": r.cache_write_1h}[cache]
        return p.tier_for(prompt), in_rate / MTOK, r.output / MTOK

    # -- main entry point -----------------------------------------------------------------
    def admit(self, request: Mapping, *, budget_remaining: Optional[float] = None) -> AdmissionDecision:
        req = dict(request)
        d = AdmissionDecision(Verdict.ADMIT, req)
        model = req["model"]
        limits = self.limits_for(model)
        requested = int(req.get("max_tokens", 0))

        # 1. Physical: free to check, so check first.
        if not self._physical(req, d):
            d.verdict = Verdict.REJECT
            return d

        # 2. Logical: does the prompt fit, and how much room is left for output?
        self._estimate(req, d)
        if d.prompt_with_margin >= limits.context_window:
            d.verdict = Verdict.REJECT
            d.reasons.append(f"logical: prompt ~{d.prompt_with_margin:,} >= window {limits.context_window:,}")
            return d
        cap = output_room(limits, d.prompt_with_margin, requested)
        if cap < requested:
            d.reasons.append(f"logical: max_tokens {requested:,} -> {cap:,} (output cap / window room)")

        # 3. Financial: worst case = prompt at the dearest input rate it could pay + every output token.
        cache = _uses_cache(req)
        d.price_tier, in_rate, out_rate = self._cost_bounds(model, d.prompt_with_margin, cache)
        if d.price_tier != "standard":
            d.reasons.append(f"financial: prompt over the {model} long-context threshold, every rate is higher")
        input_cost = d.prompt_with_margin * in_rate
        mult = US_GEO_MULTIPLIER if req.get("inference_geo") == "us" else 1.0
        for limit, label in ((self.max_cost_per_request, "per-request cap"), (budget_remaining, "tenant budget")):
            if limit is None:
                continue
            affordable = math.floor((limit / mult - input_cost) / out_rate) if out_rate else cap
            if affordable < cap:
                d.reasons.append(f"financial: {label} ${limit:.6f} affords {max(affordable, 0):,} output tokens")
                cap = max(affordable, 0)

        if cap < self.min_output_tokens:
            d.verdict = Verdict.REJECT
            d.reasons.append(f"no room: {cap:,} output tokens < minimum {self.min_output_tokens:,}")
            return d

        d.max_tokens = cap
        d.worst_case_cost = (input_cost + cap * out_rate) * mult
        d.requires_streaming = cap > self.stream_above_max_tokens
        if cap != requested:
            d.verdict = Verdict.ADJUST
            req["max_tokens"] = cap
        return d


# --------------------------------------------------------------------------------------------
# Accounting (around the call)
# --------------------------------------------------------------------------------------------
class BudgetExceeded(RuntimeError):
    pass


@dataclass(frozen=True)
class LedgerEntry:
    tenant: str
    request_id: Optional[str]
    usage: UsageRecord
    cost: float
    reserved: float
    estimated_prompt: Optional[int]

    @property
    def estimate_error(self) -> Optional[int]:
        """Actual prompt tokens minus the admission estimate (before the safety margin)."""
        return None if self.estimated_prompt is None else self.usage.prompt_tokens - self.estimated_prompt


class UsageLedger:
    """Per-tenant budgets with a hold: reserve the worst case, then settle the actual cost.

    Like a card payment: the hold stops two concurrent requests from both spending the last dollar.
    """

    def __init__(self, budgets: Mapping[str, float], price_book: Mapping[str, ModelPrice] = PRICE_BOOK):
        self.budgets = dict(budgets)
        self.price_book = price_book
        self.spent = {t: 0.0 for t in budgets}
        self._holds: dict[str, tuple[str, float]] = {}
        self.entries: list[LedgerEntry] = []
        self._lock = threading.Lock()

    def remaining(self, tenant: str) -> float:
        with self._lock:
            held = sum(a for t, a in self._holds.values() if t == tenant)
            return self.budgets[tenant] - self.spent[tenant] - held

    def reserve(self, tenant: str, amount: float) -> str:
        with self._lock:
            held = sum(a for t, a in self._holds.values() if t == tenant)
            if self.spent[tenant] + held + amount > self.budgets[tenant] + 1e-12:
                raise BudgetExceeded(f"{tenant}: hold ${amount:.6f} exceeds remaining budget")
            hold_id = uuid.uuid4().hex
            self._holds[hold_id] = (tenant, amount)
            return hold_id

    def release(self, hold_id: str) -> None:
        with self._lock:
            self._holds.pop(hold_id, None)

    def settle(self, hold_id: str, msg: Any, *, estimated_prompt: Optional[int] = None) -> LedgerEntry:
        usage = UsageRecord.from_message(msg)
        cost = price(usage, self.price_book).total
        with self._lock:
            tenant, reserved = self._holds.pop(hold_id)
            self.spent[tenant] += cost            # the ACTUAL cost, even if it exceeds the hold
            entry = LedgerEntry(tenant, _get(msg, "_request_id") or _get(msg, "id"), usage, cost,
                                reserved, estimated_prompt)
            self.entries.append(entry)
        return entry

    def summary(self) -> dict:
        out: dict[str, dict] = {}
        for e in self.entries:
            s = out.setdefault(e.tenant, dict(requests=0, prompt=0, cache_read=0, cache_write=0,
                                              output=0, thinking=0, cost=0.0, reserved=0.0))
            u = e.usage
            s["requests"] += 1
            s["prompt"] += u.prompt_tokens
            s["cache_read"] += u.cache_read
            s["cache_write"] += u.cache_write
            s["output"] += u.output
            s["thinking"] += u.thinking or 0
            s["cost"] += e.cost
            s["reserved"] += e.reserved
        for t, s in out.items():
            s["cache_hit_ratio"] = s["cache_read"] / s["prompt"] if s["prompt"] else 0.0
            s["remaining"] = self.remaining(t)
        return out


def guarded_create(client: anthropic.Anthropic, controller: AdmissionController, ledger: UsageLedger,
                   tenant: str, **request):
    """admit -> reserve -> call -> settle (or release). Returns (decision, message, entry)."""
    decision = controller.admit(request, budget_remaining=ledger.remaining(tenant))
    if not decision.admitted:
        return decision, None, None
    hold = ledger.reserve(tenant, decision.worst_case_cost)
    try:
        if decision.requires_streaming:
            with client.messages.stream(**decision.request) as s:
                msg = s.get_final_message()
        else:
            msg = client.messages.create(**decision.request)
    except Exception:
        ledger.release(hold)   # the call raised: free the hold (reconcile any partial billing later)
        raise
    entry = ledger.settle(hold, msg, estimated_prompt=decision.estimated_prompt)
    return decision, msg, entry
