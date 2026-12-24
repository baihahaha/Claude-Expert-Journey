"""
context_diagnostics.py

Cache and context diagnostics on top of token_budget.py (M01 labs).

  * lint_cache_layout()             -> BEFORE the call: breakpoint layouts the API rejects, or that will never pay
  * turn_usage() / price_turn()     -> decode usage.iterations: compaction is billed THERE, not in top-level usage
  * CacheDiagnosis                  -> AFTER the call: hit / write / miss, the API's miss reason, money saved
  * ContextReport                   -> AFTER the call: window pressure, what context editing / compaction removed
  * CacheAwareAdmissionController   -> AdmissionController + layout lint + post-edit token estimate + compaction reserve
  * ContextLedger                   -> UsageLedger that prices every iteration and keeps cache/context totals
  * ConversationMonitor             -> threads diagnostics.previous_message_id through a conversation, keeps turn records
  * monitored_create()              -> monitor, admit, reserve, call, settle, diagnose in one function

Three questions it answers about every call:
  cache:   did the prefix hit? If not, WHY: expired, too short, or which part of the prefix changed?
  context: how full is the window, and what did context editing or compaction remove?
  money:   what did caching save, and what did compaction cost on top of the reply?

Teaching code: in-memory, single process, like token_budget.py.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Mapping, Optional

import anthropic

try:  # inside the installed `claudekit` package
    from .token_budget import (PRICE_BOOK, MTOK, AdmissionController, AdmissionDecision, LedgerEntry,
                               ModelPrice, UsageLedger, UsageRecord, Verdict, _get, price)
except ImportError:  # flat import from the M01 folder (notebooks)
    from token_budget import (PRICE_BOOK, MTOK, AdmissionController, AdmissionDecision, LedgerEntry,
                              ModelPrice, UsageLedger, UsageRecord, Verdict, _get, price)

# --------------------------------------------------------------------------------------------
# Cache rules (prompt caching docs, checked 2026-12-08)
# --------------------------------------------------------------------------------------------
MIN_CACHEABLE = {               # shortest prefix that can be cached; shorter ones are silently not cached
    "claude-haiku-5-5": 512, "claude-sonnet-5-5": 512, "claude-opus-5-5": 512,
    "claude-opus-4-8": 1024, "claude-sonnet-4-6": 1024,
    "claude-haiku-4-5": 4096, "claude-opus-4-6": 4096,
}
MAX_BREAKPOINTS = 4             # explicit markers + the automatic one
LOOKBACK_POSITIONS = 20         # how far back a breakpoint looks for an earlier entry

_VOLATILE = [
    (re.compile(r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2})?"), "a date/time"),
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I), "a UUID"),
]


@dataclass(frozen=True)
class LayoutFinding:
    severity: str      # "error": the API answers 400.  "warn": accepted, but the cache will not pay off.
    message: str


def breakpoints(request: Mapping) -> list[tuple[str, dict]]:
    """Explicit cache_control markers in render order (tools -> system -> messages), then the automatic one."""
    out = []
    for i, t in enumerate(request.get("tools") or []):
        if isinstance(t, Mapping) and t.get("cache_control"):
            out.append((f"tools[{i}]", t["cache_control"]))
    sys_ = request.get("system")
    if isinstance(sys_, list):
        for i, b in enumerate(sys_):
            if isinstance(b, Mapping) and b.get("cache_control"):
                out.append((f"system[{i}]", b["cache_control"]))
    for mi, m in enumerate(request.get("messages", [])):
        content = m.get("content") if isinstance(m, Mapping) else None
        if isinstance(content, list):
            for bi, b in enumerate(content):
                if isinstance(b, Mapping) and b.get("cache_control"):
                    out.append((f"messages[{mi}].content[{bi}]", b["cache_control"]))
    if request.get("cache_control"):
        out.append(("automatic (last cacheable block)", request["cache_control"]))
    return out


def _prefix_text(request: Mapping) -> str:
    sys_ = request.get("system")
    if isinstance(sys_, str):
        text = sys_
    else:
        text = "\n".join(b.get("text", "") for b in sys_ or [] if isinstance(b, Mapping))
    return text + json.dumps(request.get("tools") or [], sort_keys=True)


def lint_cache_layout(request: Mapping, *, prompt_tokens: Optional[int] = None) -> list[LayoutFinding]:
    """Free, local checks on where the breakpoints are. Errors would be 400s; warnings cost money silently."""
    found: list[LayoutFinding] = []
    marks = breakpoints(request)
    if len(marks) > MAX_BREAKPOINTS:
        found.append(LayoutFinding("error", f"{len(marks)} breakpoints; the API allows {MAX_BREAKPOINTS}"))
    ttls = [cc.get("ttl", "5m") for _, cc in marks]
    if "5m" in ttls and "1h" in ttls[ttls.index("5m"):]:
        found.append(LayoutFinding("error", "a 1h breakpoint comes after a 5m one; longer TTLs must come first"))
    if not marks:
        return found
    for rx, label in _VOLATILE:
        if rx.search(_prefix_text(request)):
            found.append(LayoutFinding("warn", f"system/tools contain {label}: if it changes per request, "
                                               f"every request misses. Move it after the last breakpoint"))
    explicit = [loc for loc, _ in marks if not loc.startswith("automatic")]
    if request.get("cache_control") and not explicit and len(request.get("messages", [])) == 1:
        found.append(LayoutFinding("warn", "single-turn request with automatic caching only: the breakpoint "
                                           "lands on the last block. If that block differs per request, "
                                           "nothing is ever read. Mark the end of the shared part explicitly"))
    minimum = MIN_CACHEABLE.get(request.get("model", ""))
    if prompt_tokens is not None and minimum and prompt_tokens < minimum:
        found.append(LayoutFinding("warn", f"whole prompt ~{prompt_tokens} tokens < {minimum}-token minimum "
                                           f"for {request['model']}: nothing will be cached"))
    return found


# --------------------------------------------------------------------------------------------
# Usage with iterations: compaction is a separate, billed sampling step
# --------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class TurnUsage:
    """One response, split into its sampling iterations.

    With compaction, top-level usage covers only the "message" iterations. The compaction iteration (which
    read the whole old conversation) is reported in usage.iterations only. Bill the sum.
    """
    parts: tuple            # ((iteration_type, UsageRecord), ...)

    @property
    def total(self) -> UsageRecord:
        recs = [r for _, r in self.parts]
        first = recs[0]
        thinking = [r.thinking for r in recs if r.thinking is not None]
        return replace(first,
                       input_uncached=sum(r.input_uncached for r in recs),
                       cache_write_5m=sum(r.cache_write_5m for r in recs),
                       cache_write_1h=sum(r.cache_write_1h for r in recs),
                       cache_read=sum(r.cache_read for r in recs),
                       output=sum(r.output for r in recs),
                       thinking=sum(thinking) if thinking else None)

    @property
    def final(self) -> UsageRecord:
        """The iteration that produced the reply: what the model actually had in context for it."""
        return self.parts[-1][1]

    @property
    def compaction(self) -> Optional[UsageRecord]:
        return next((r for t, r in self.parts if t == "compaction"), None)


def turn_usage(msg: Any) -> TurnUsage:
    top = UsageRecord.from_message(msg)
    its = _get(_get(msg, "usage"), "iterations") or []
    if not its:
        return TurnUsage((("message", top),))
    parts = []
    for it in its:
        r = UsageRecord.from_message({"model": top.model, "usage": it, "stop_reason": top.stop_reason})
        # iterations carry token counts only; the request-level settings that change the price are on top
        parts.append((_get(it, "type"), replace(r, inference_geo=top.inference_geo, speed=top.speed,
                                                 service_tier=top.service_tier)))
    return TurnUsage(tuple(parts))


def price_turn(msg: Any, book: Mapping[str, ModelPrice] = PRICE_BOOK) -> float:
    """Cost of one response with every iteration included (each priced on its own prompt size)."""
    tu = turn_usage(msg)
    total = sum(price(r, book).total for _, r in tu.parts)
    top = UsageRecord.from_message(msg)
    if top.server_tool_use and any(v for v in top.server_tool_use.values()):
        price(top, book)   # raises UnknownPrice: per-use fees are not modelled
    return total


def no_cache_cost(r: UsageRecord, book: Mapping[str, ModelPrice] = PRICE_BOOK) -> float:
    """What this prompt would have cost with caching off: every prompt token at the base input rate."""
    rates = book[r.model].rates_for(r.prompt_tokens)
    return r.prompt_tokens * rates.input / MTOK


def input_cost(r: UsageRecord, book: Mapping[str, ModelPrice] = PRICE_BOOK) -> float:
    c = price(r, book).lines
    return c["input"] + c["cache_write_5m"] + c["cache_write_1h"] + c["cache_read"]


# --------------------------------------------------------------------------------------------
# After the call: cache diagnosis
# --------------------------------------------------------------------------------------------
class CacheStatus(str, Enum):
    NOT_CACHED = "not_cached"   # nothing read or written: no breakpoint, or prefix under the minimum
    WRITE = "write"             # wrote, read nothing: first turn, expired, or the prefix changed
    HIT = "hit"                 # read the prefix, wrote at most the new tail
    REWRITE = "rewrite"         # read something, but rewrote more than it read: a late break in the prefix


@dataclass(frozen=True)
class CacheDiagnosis:
    status: CacheStatus
    read: int
    written: int
    uncached: int
    compared: bool                      # did this request name a previous_message_id?
    miss_reason: Optional[str]          # the API's cache_miss_reason.type, if any
    missed_tokens: Optional[int]        # its estimate of prefix tokens lost
    verdict: str                        # one line: what happened and what to do
    savings: float                      # USD vs the same prompt with caching off (negative while writing)

    @property
    def hit_ratio(self) -> float:
        total = self.read + self.written + self.uncached
        return self.read / total if total else 0.0

    @classmethod
    def from_message(cls, msg: Any, *, compared: bool, book: Mapping[str, ModelPrice] = PRICE_BOOK):
        r = turn_usage(msg).final
        read, written, uncached = r.cache_read, r.cache_write, r.input_uncached
        if read == 0 and written == 0:
            status = CacheStatus.NOT_CACHED
        elif read == 0:
            status = CacheStatus.WRITE
        elif written > read:
            status = CacheStatus.REWRITE
        else:
            status = CacheStatus.HIT

        diag = _get(msg, "diagnostics")
        has_diag_field = diag is not None
        reason = _get(diag, "cache_miss_reason")
        rtype = _get(reason, "type")
        missed = _get(reason, "cache_missed_input_tokens")

        # The matrix from the cache diagnostics docs: diagnostics says whether the REQUEST changed,
        # usage says whether the CACHE hit. Together they tell you where to look.
        if not compared:
            verdict = {CacheStatus.NOT_CACHED: "no cache activity (no breakpoint, or prefix under the minimum)",
                       CacheStatus.WRITE: "cache written (nothing earlier to compare with)",
                       }.get(status, "cache read (not compared)")
        elif has_diag_field and reason is None:
            verdict = "comparison still pending: check the next turn"
        elif rtype in ("previous_message_not_found", "unavailable"):
            verdict = f"no comparison ({rtype}): keep prompt-affecting params constant, send diagnostics every turn"
        elif rtype:  # *_changed
            if read == 0:
                verdict = f"MISS: {rtype}, ~{missed} prefix tokens lost. Fix that part of the prefix"
            else:
                verdict = f"prefix differs from the previous request ({rtype}), but an earlier cache entry still hit"
        else:       # diagnostics null: nothing diverged before the last breakpoint
            if read > 0:
                verdict = "hit"
            elif status is CacheStatus.NOT_CACHED:
                verdict = "requests match but nothing cached: prefix under the minimum, or no breakpoint"
            else:
                verdict = "requests match but no entry to read: TTL expired (or a concurrent first write)"

        saved = no_cache_cost(r, book) - input_cost(r, book) if r.model in book else 0.0
        return cls(status, read, written, uncached, compared, rtype, missed, verdict, saved)


# --------------------------------------------------------------------------------------------
# After the call: context report
# --------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class ContextReport:
    prompt_tokens: int          # what the model read for the reply (after any editing / compaction)
    budget: int                 # the context budget you manage to (<= the model's window)
    cleared_tokens: int         # removed by context editing on this request
    cleared_tool_uses: int
    cleared_thinking_turns: int
    compacted: bool             # a compaction iteration ran (threshold, or an on-demand summary request)
    compaction_input: int       # tokens the compaction step read (the history the summary replaces)

    @property
    def utilization(self) -> float:
        return self.prompt_tokens / self.budget if self.budget else 0.0

    def advice(self, *, edit_at: float = 0.5, compact_at: float = 0.8) -> str:
        if self.compacted:
            return "compacted: keep the compaction block exactly as returned (append response.content)"
        if self.utilization >= compact_at:
            return f"{self.utilization:.0%} of budget: compact before the next turn"
        if self.utilization >= edit_at:
            return f"{self.utilization:.0%} of budget: clear old tool results (context editing) or plan compaction"
        return f"{self.utilization:.0%} of budget: ok"

    @classmethod
    def from_message(cls, msg: Any, *, budget: int) -> "ContextReport":
        tu = turn_usage(msg)
        edits = _get(_get(msg, "context_management"), "applied_edits") or []
        comp = tu.compaction
        return cls(
            prompt_tokens=tu.final.prompt_tokens,
            budget=budget,
            cleared_tokens=sum(_get(e, "cleared_input_tokens", 0) or 0 for e in edits),
            cleared_tool_uses=sum(_get(e, "cleared_tool_uses", 0) or 0 for e in edits),
            cleared_thinking_turns=sum(_get(e, "cleared_thinking_turns", 0) or 0 for e in edits),
            compacted=comp is not None,
            compaction_input=comp.prompt_tokens if comp else 0,
        )


# --------------------------------------------------------------------------------------------
# Before the call: admission with cache and context checks
# --------------------------------------------------------------------------------------------
def _uses_threshold_compaction(request: Mapping) -> Optional[int]:
    for e in (request.get("context_management") or {}).get("edits", []):
        if e.get("type", "").startswith("compact_"):
            return (e.get("trigger") or {}).get("value", 150_000)
    return None


class CacheAwareAdmissionController(AdmissionController):
    """AdmissionController plus:
       * layout lint: reject layouts the API would 400 on, for free; warn about ones that will not pay
       * post-edit estimate: with context editing, count_tokens (beta) reports the size AFTER clearing
       * compaction reserve: a threshold compaction reads the whole prompt once more, so hold for it
       * context pressure: warn when the prompt is near the context budget you manage to
    """

    def __init__(self, client: anthropic.Anthropic, *, context_budget: Optional[int] = None, **kw):
        super().__init__(client, **kw)
        self.context_budget = context_budget

    def _estimate(self, request: Mapping, d: AdmissionDecision) -> None:
        if "context_management" not in request and "betas" not in request:
            return super()._estimate(request, d)
        fields = ("model", "messages", "system", "tools", "tool_choice", "thinking", "output_config",
                  "context_management", "betas")
        payload = {k: request[k] for k in fields if k in request}
        try:
            res = self.client.beta.messages.count_tokens(**payload)
            d.estimated_prompt = res.input_tokens
            d.estimate_source = "count_tokens(beta)"
            original = _get(_get(res, "context_management"), "original_input_tokens")
            if original and original > res.input_tokens:
                d.reasons.append(f"context: editing clears ~{original - res.input_tokens:,} tokens "
                                 f"({original:,} -> {res.input_tokens:,})")
        except anthropic.BadRequestError as e:
            d.estimated_prompt = math.ceil(d.body_bytes / 2)
            d.estimate_source = "heuristic"
            d.reasons.append(f"logical: count_tokens refused ({str(e)[:80]}...), used bytes/2")
        d.prompt_with_margin = math.ceil(d.estimated_prompt * (1 + self.safety_margin))

    def admit(self, request: Mapping, *, budget_remaining: Optional[float] = None) -> AdmissionDecision:
        errors = [f for f in lint_cache_layout(request) if f.severity == "error"]
        if errors:   # the API would answer 400: don't spend a round trip finding out
            return AdmissionDecision(Verdict.REJECT, dict(request), [f"cache: {f.message}" for f in errors])

        d = super().admit(request, budget_remaining=budget_remaining)
        if not d.admitted:
            return d
        for f in lint_cache_layout(d.request, prompt_tokens=d.estimated_prompt):
            d.reasons.append(f"cache: {f.message}")

        trigger = _uses_threshold_compaction(d.request)
        if trigger is not None and d.prompt_with_margin >= trigger:
            _, in_rate, out_rate = self._cost_bounds(d.request["model"], d.prompt_with_margin, None)
            extra = d.prompt_with_margin * in_rate + d.max_tokens * out_rate
            d.worst_case_cost += extra
            d.reasons.append(f"context: prompt over the {trigger:,} compaction trigger; "
                             f"+${extra:.6f} held for the summary step")
            for limit, label in ((self.max_cost_per_request, "per-request cap"), (budget_remaining, "tenant budget")):
                if limit is not None and d.worst_case_cost > limit:
                    d.verdict = Verdict.REJECT
                    d.reasons.append(f"financial: with the compaction step, worst case ${d.worst_case_cost:.6f} "
                                     f"> {label} ${limit:.6f}")
                    return d

        if self.context_budget:
            share = d.prompt_with_margin / self.context_budget
            if share >= 0.8:
                d.reasons.append(f"context: prompt is {share:.0%} of the {self.context_budget:,}-token budget; "
                                 f"compact before the next turn")
        return d


# --------------------------------------------------------------------------------------------
# Around the call: an iteration-aware ledger
# --------------------------------------------------------------------------------------------
class ContextLedger(UsageLedger):
    """UsageLedger that bills every iteration (the parent prices top-level usage only, which misses
    compaction) and keeps cache savings and compaction spend per tenant."""

    def __init__(self, budgets: Mapping[str, float], price_book: Mapping[str, ModelPrice] = PRICE_BOOK):
        super().__init__(budgets, price_book)
        self.extras: list[dict] = []          # aligned with self.entries

    def settle(self, hold_id: str, msg: Any, *, estimated_prompt: Optional[int] = None) -> LedgerEntry:
        tu = turn_usage(msg)
        cost = price_turn(msg, self.price_book)
        comp = tu.compaction
        comp_cost = price(comp, self.price_book).total if comp else 0.0
        saved = sum(no_cache_cost(r, self.price_book) - input_cost(r, self.price_book) for _, r in tu.parts)
        with self._lock:
            tenant, reserved = self._holds.pop(hold_id)
            self.spent[tenant] += cost
            entry = LedgerEntry(tenant, _get(msg, "_request_id") or _get(msg, "id"), tu.total, cost,
                                reserved, estimated_prompt)
            self.entries.append(entry)
            self.extras.append(dict(compaction_cost=comp_cost, cache_savings=saved,
                                    top_level_cost=price(UsageRecord.from_message(msg), self.price_book).total))
        return entry

    def summary(self) -> dict:
        out = super().summary()
        for e, x in zip(self.entries, self.extras):
            s = out[e.tenant]
            s["cache_savings"] = s.get("cache_savings", 0.0) + x["cache_savings"]
            s["compaction_cost"] = s.get("compaction_cost", 0.0) + x["compaction_cost"]
            s["missed_if_top_level_only"] = s.get("missed_if_top_level_only", 0.0) + e.cost - x["top_level_cost"]
        return out


# --------------------------------------------------------------------------------------------
# A conversation's diagnostics trail
# --------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class TurnRecord:
    turn: int
    message_id: str
    cache: CacheDiagnosis
    context: ContextReport


class ConversationMonitor:
    """One cached conversation (or one route whose requests share a prefix).

    prepare() opts every request in to cache diagnostics, chaining previous_message_id.
    observe() turns each response into a TurnRecord. alerts() lists the turns worth a look.
    """

    def __init__(self, name: str, *, context_budget: int, price_book: Mapping[str, ModelPrice] = PRICE_BOOK):
        self.name = name
        self.context_budget = context_budget
        self.price_book = price_book
        self.prev_id: Optional[str] = None
        self.turns: list[TurnRecord] = []

    def prepare(self, request: Mapping) -> dict:
        req = dict(request)
        req["diagnostics"] = {"previous_message_id": self.prev_id}
        return req

    def observe(self, msg: Any) -> TurnRecord:
        rec = TurnRecord(
            turn=len(self.turns) + 1,
            message_id=_get(msg, "id"),
            cache=CacheDiagnosis.from_message(msg, compared=self.prev_id is not None, book=self.price_book),
            context=ContextReport.from_message(msg, budget=self.context_budget),
        )
        self.turns.append(rec)
        self.prev_id = rec.message_id
        return rec

    def reset_chain(self) -> None:
        """Call after a deliberate prefix change (e.g. a swap to a compaction block): don't report it as a miss."""
        self.prev_id = None

    def alerts(self) -> list[str]:
        out = []
        for t in self.turns:
            c = t.cache
            if c.miss_reason and c.miss_reason.endswith("_changed"):
                out.append(f"turn {t.turn}: {c.verdict}")
            elif c.compared and c.status in (CacheStatus.WRITE, CacheStatus.REWRITE):
                out.append(f"turn {t.turn}: {c.verdict}")
            if t.context.cleared_tokens:
                out.append(f"turn {t.turn}: context editing cleared {t.context.cleared_tokens:,} tokens "
                           f"(the cached prefix after the cleared point is rewritten)")
            if t.context.compacted:
                out.append(f"turn {t.turn}: compaction replaced ~{t.context.compaction_input:,} tokens")
        return out

    def summary(self) -> dict:
        reads = sum(t.cache.read for t in self.turns)
        prompt = sum(t.cache.read + t.cache.written + t.cache.uncached for t in self.turns)
        return dict(turns=len(self.turns),
                    cache_hit_ratio=reads / prompt if prompt else 0.0,
                    cache_savings=sum(t.cache.savings for t in self.turns),
                    statuses=dict(Counter(t.cache.status.value for t in self.turns)),
                    miss_reasons=dict(Counter(t.cache.miss_reason for t in self.turns if t.cache.miss_reason)),
                    peak_utilization=max((t.context.utilization for t in self.turns), default=0.0),
                    cleared_tokens=sum(t.context.cleared_tokens for t in self.turns),
                    compactions=sum(t.context.compacted for t in self.turns))


def monitored_create(client: anthropic.Anthropic, controller: AdmissionController, ledger: UsageLedger,
                     monitor: ConversationMonitor, tenant: str, **request):
    """prepare -> admit -> reserve -> call -> settle -> observe. Returns (decision, message, entry, turn)."""
    req = monitor.prepare(request)
    decision = controller.admit(req, budget_remaining=ledger.remaining(tenant))
    if not decision.admitted:
        return decision, None, None, None
    api = client.beta.messages if "betas" in decision.request else client.messages
    hold = ledger.reserve(tenant, decision.worst_case_cost)
    try:
        if decision.requires_streaming:
            with api.stream(**decision.request) as s:
                msg = s.get_final_message()
        else:
            msg = api.create(**decision.request)
    except Exception:
        ledger.release(hold)
        raise
    entry = ledger.settle(hold, msg, estimated_prompt=decision.estimated_prompt)
    return decision, msg, entry, monitor.observe(msg)
