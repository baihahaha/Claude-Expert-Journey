"""context_assembler.py - M02.5 context composition under a token budget.

* ``Block``              one piece of context: role, stability, priority, optional trimmer
* ``EstimateCounter`` / ``ApiCounter``   per-block token counts (offline estimate, or count_tokens)
* ``ContextAssembler``   order blocks (stable -> dynamic, documents before the question), put a cache
                         breakpoint after the stable prefix, and enforce a token budget by trimming,
                         then dropping, the lowest-priority blocks. Returns a request + a report.
* ``CaseFacts``          a persistent block of exact facts (ids, numbers, decisions) that is updated,
                         never summarized
* trimmers               ``project_records`` (fields/rows), ``head_tail`` (text)
* ``volume_cost``        $/month per component at a call volume, with or without caching
                         (prices from claudekit.token_budget)
* ``Spend``              running $ total of live calls in a notebook (cost cap)
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional, Sequence

from claudekit.token_budget import PRICE_BOOK, UsageRecord, price

ROLE_ORDER = {"system": 0, "context": 1, "facts": 2, "tool": 3, "history": 4, "question": 5}


# --------------------------------------------------------------------------- #
# Blocks and counters
# --------------------------------------------------------------------------- #

@dataclass
class Block:
    name: str
    text: str
    role: str = "context"          # system | context | facts | tool | question   (history: see assemble)
    stable: bool = False           # identical across calls -> belongs in the cached prefix
    priority: int = 50             # lower is trimmed/dropped first
    required: bool = False         # never dropped (may still be trimmed)
    trim: Optional[Callable[[str, int], str]] = None   # (text, target_tokens) -> shorter text

    def render(self) -> str:
        return self.text if self.role in ("system", "question") else f"<{self.name}>\n{self.text}\n</{self.name}>"


class EstimateCounter:
    """Offline estimate. Good for unit tests and first sizing; calibrate against ApiCounter."""

    def __init__(self, chars_per_token: float = 3.5):
        self.cpt = chars_per_token

    def __call__(self, text: str) -> int:
        return max(1, round(len(text) / self.cpt))


class ApiCounter:
    """Exact per-block counts via messages.count_tokens (free, but a network call). Cached by content hash.
    The per-request overhead (role markers etc.) is measured once and subtracted."""

    def __init__(self, client: Any, model: str = "claude-haiku-5-5"):
        self.client, self.model, self._cache = client, model, {}
        self._overhead = self._raw("x") - 1

    def _raw(self, text: str) -> int:
        return self.client.messages.count_tokens(
            model=self.model, messages=[{"role": "user", "content": text}]).input_tokens

    def __call__(self, text: str) -> int:
        key = hashlib.sha256(text.encode()).hexdigest()
        if key not in self._cache:
            self._cache[key] = max(1, self._raw(text) - self._overhead)
        return self._cache[key]


# --------------------------------------------------------------------------- #
# Trimmers
# --------------------------------------------------------------------------- #

def project_records(rows: Sequence[dict], fields: Sequence[str], where: Optional[Callable[[dict], bool]] = None,
                    limit: Optional[int] = None) -> str:
    """Keep only the fields (and rows) a task needs; render compactly (one header + CSV-like lines)."""
    kept = [r for r in rows if where is None or where(r)]
    total = len(kept)
    kept = kept[:limit] if limit else kept
    lines = ["|".join(fields)] + ["|".join("" if r.get(f) is None else str(r.get(f)) for f in fields) for r in kept]
    if limit and total > limit:
        lines.append(f"... {total - limit} more rows not shown")
    return "\n".join(lines)


def head_tail(text: str, target_tokens: int, chars_per_token: float = 3.5) -> str:
    """Keep the start and the end of a text (logs: the setup and the failure), mark the cut."""
    budget = int(target_tokens * chars_per_token)
    if len(text) <= budget:
        return text
    half = budget // 2
    return text[:half] + f"\n[... {len(text) - 2 * half} characters trimmed ...]\n" + text[-half:]


# --------------------------------------------------------------------------- #
# Case facts
# --------------------------------------------------------------------------- #

@dataclass
class Fact:
    value: Any
    source: str = ""


class CaseFacts:
    """Exact facts that must survive any amount of summarization. Updated by key (a correction
    overwrites), rendered verbatim, never paraphrased."""

    def __init__(self):
        self.facts: dict[str, Fact] = {}
        self.log: list[tuple[str, Any, Any, str]] = []

    def set(self, name: str, value: Any, source: str = "") -> None:
        if value in (None, ""):
            return
        old = self.facts.get(name)
        if old is None or old.value != value:
            self.log.append((name, old.value if old else None, value, source))
            self.facts[name] = Fact(value, source)

    def update(self, values: dict, source: str = "") -> None:
        for k, v in values.items():
            self.set(k, v, source)

    def render(self) -> str:
        return "\n".join(f"- {k}: {f.value}" + (f"  (source: {f.source})" if f.source else "")
                         for k, f in self.facts.items())

    def block(self, priority: int = 90) -> Block:
        return Block("case_facts", self.render(), role="facts", priority=priority, required=True)


# --------------------------------------------------------------------------- #
# Assembler
# --------------------------------------------------------------------------- #

@dataclass
class Assembly:
    request: dict
    tokens: dict                    # block name -> tokens as sent
    total: int
    budget: int
    trimmed: dict = field(default_factory=dict)    # name -> (before, after)
    dropped: list = field(default_factory=list)
    history_turns_dropped: int = 0

    @property
    def ok(self) -> bool:
        return self.total <= self.budget

    def report(self) -> str:
        rows = [f"{'block':<18} {'tokens':>7} {'share':>6}  note"]
        for n, t in self.tokens.items():
            note = (f"trimmed {self.trimmed[n][0]} -> {self.trimmed[n][1]}" if n in self.trimmed else "")
            rows.append(f"{n:<18} {t:>7} {t / max(self.total, 1):>6.0%}  {note}")
        for n in self.dropped:
            rows.append(f"{n:<18} {'-':>7} {'':>6}  dropped")
        if self.history_turns_dropped:
            rows.append(f"{'history':<18} {'':>7} {'':>6}  {self.history_turns_dropped} oldest turns dropped")
        rows.append(f"{'TOTAL':<18} {self.total:>7}  budget {self.budget} -> {'OK' if self.ok else 'OVER'}")
        return "\n".join(rows)


class ContextAssembler:
    """Compose a request from blocks under a token budget.

    Layout (stable -> dynamic, long material before the question):
        system:   system blocks (stable first)                      [cache breakpoint if any stable]
        messages: history (oldest first) ...
                  user: stable context | dynamic context | facts | tool outputs | question (last)
    Over budget: trim trimmable blocks (lowest priority first) to half, then drop the oldest
    history turns (keeping ``min_history_turns``), then drop non-required blocks by priority.
    """

    def __init__(self, counter: Callable[[str], int], budget: int, *, min_history_turns: int = 1,
                 cache: bool = True):
        self.count, self.budget, self.min_history, self.cache = counter, budget, min_history_turns, cache

    def assemble(self, blocks: Iterable[Block], history: Sequence[tuple[str, str]] = (),
                 **request_fields: Any) -> Assembly:
        blocks = [Block(**{**b.__dict__}) for b in blocks]          # do not mutate the caller's blocks
        history = list(history)
        trimmed, dropped, hist_dropped = {}, [], 0

        def hist_tokens() -> int:
            return sum(self.count(u) + self.count(a) for u, a in history)

        def total() -> int:
            return sum(self.count(b.render()) for b in blocks) + hist_tokens()

        # 1. trim
        for b in sorted((b for b in blocks if b.trim), key=lambda b: b.priority):
            if total() <= self.budget:
                break
            before = self.count(b.text)
            b.text = b.trim(b.text, max(1, before // 2))
            trimmed[b.name] = (before, self.count(b.text))
        # 2. oldest history turns
        while total() > self.budget and len(history) > self.min_history:
            history.pop(0)
            hist_dropped += 1
        # 3. drop by priority
        for b in sorted((b for b in blocks if not b.required), key=lambda b: b.priority):
            if total() <= self.budget:
                break
            blocks.remove(b)
            dropped.append(b.name)

        blocks.sort(key=lambda b: (ROLE_ORDER.get(b.role, 1), not b.stable))
        system = [b for b in blocks if b.role == "system"]
        user = [b for b in blocks if b.role != "system"]
        sys_param = [{"type": "text", "text": b.render()} for b in system]
        content = [{"type": "text", "text": b.render()} for b in user]
        if self.cache:                                    # breakpoint after the last stable block
            stable_sys = [i for i, b in enumerate(system) if b.stable]
            stable_user = [i for i, b in enumerate(user) if b.stable]
            if stable_user and not history:
                content[stable_user[-1]]["cache_control"] = {"type": "ephemeral"}
            elif stable_sys:
                sys_param[stable_sys[-1]]["cache_control"] = {"type": "ephemeral"}
        messages = [m for u, a in history for m in ({"role": "user", "content": u},
                                                    {"role": "assistant", "content": a})]
        messages.append({"role": "user", "content": content})
        request = {**request_fields, "messages": messages}
        if sys_param:
            request["system"] = sys_param
        tokens = {b.name: self.count(b.render()) for b in blocks}
        if history:
            tokens["history"] = hist_tokens()
        return Assembly(request, tokens, sum(tokens.values()), self.budget, trimmed, dropped, hist_dropped)


# --------------------------------------------------------------------------- #
# Cost at call volume
# --------------------------------------------------------------------------- #

@dataclass
class VolumeReport:
    model: str
    calls_per_day: int
    per_call: float
    per_month: float
    by_component: dict              # name -> $ / month (input side)
    output_per_month: float

    def table(self) -> str:
        rows = [f"{'component':<18} {'$/month':>10} {'share':>6}"]
        for n, v in sorted(self.by_component.items(), key=lambda kv: -kv[1]):
            rows.append(f"{n:<18} {v:>10,.0f} {v / self.per_month:>6.0%}")
        rows.append(f"{'output':<18} {self.output_per_month:>10,.0f} {self.output_per_month / self.per_month:>6.0%}")
        rows.append(f"{'TOTAL':<18} {self.per_month:>10,.0f}   (${self.per_call:.5f}/call x "
                    f"{self.calls_per_day:,}/day x 30)")
        return "\n".join(rows)


def volume_cost(components: dict, *, model: str, calls_per_day: int, output_tokens: int,
                cached: Iterable[str] = (), hit_rate: float = 0.95, days: int = 30,
                book: dict = PRICE_BOOK) -> VolumeReport:
    """Monthly cost by component. ``cached`` components are the stable prefix: a fraction
    ``hit_rate`` of calls read them from cache, the rest write them (5-minute TTL)."""
    cached = set(cached)
    # rates are chosen by the FULL prompt size, so a long-context tier applies to every component
    r = book[model].rates_for(sum(components.values()))
    month = calls_per_day * days
    by = {}
    for name, t in components.items():
        rate = hit_rate * r.cache_read + (1 - hit_rate) * r.cache_write_5m if name in cached else r.input
        by[name] = t * rate / 1e6 * month
    out = output_tokens * r.output / 1e6 * month
    total = sum(by.values()) + out
    return VolumeReport(model, calls_per_day, total / month, total, by, out)


# --------------------------------------------------------------------------- #
# Spend tracker (notebook cost cap)
# --------------------------------------------------------------------------- #

class Spend:
    def __init__(self, cap_usd: float = 3.0):
        self.cap, self.total, self.calls = cap_usd, 0.0, 0

    def add(self, msg: Any) -> Any:
        self.total += price(UsageRecord.from_message(msg)).total
        self.calls += 1
        if self.total > self.cap:
            raise RuntimeError(f"notebook spend ${self.total:.2f} exceeds the ${self.cap:.2f} cap")
        return msg

    def __str__(self) -> str:
        return f"spend so far: ${self.total:.4f} over {self.calls} calls (cap ${self.cap:.2f})"


# --------------------------------------------------------------------------- #
# self-test (offline)
# --------------------------------------------------------------------------- #

def self_test() -> str:
    cnt = EstimateCounter(1.0)                     # 1 char = 1 token: easy arithmetic
    blocks = [
        Block("question", "Q?", role="question", required=True),
        Block("sys", "S" * 50, role="system", stable=True, required=True),
        Block("runbook", "R" * 300, stable=True, priority=60),
        Block("tool", "T" * 400, role="tool", priority=40, trim=lambda t, n: t[:n]),
        Block("faq", "F" * 200, priority=10),
    ]
    a = ContextAssembler(cnt, budget=10_000).assemble(blocks, model="m", max_tokens=10)
    assert a.ok and not a.trimmed and not a.dropped
    roles = [c["text"][:5] for c in a.request["messages"][-1]["content"]]
    assert roles[0].startswith("<runb") and a.request["messages"][-1]["content"][-1]["text"] == "Q?"
    assert a.request["messages"][-1]["content"][0].get("cache_control")      # after the stable runbook
    assert a.request["system"][0]["text"] == "S" * 50

    a = ContextAssembler(cnt, budget=800).assemble(blocks, history=[("u" * 50, "a" * 50)] * 3)
    assert a.ok and "tool" in a.trimmed and a.trimmed["tool"][1] < 400, a.report()
    assert a.history_turns_dropped >= 1 or a.dropped
    a = ContextAssembler(cnt, budget=500).assemble(blocks)
    assert a.ok and "faq" in a.dropped and "question" in a.tokens and "sys" in a.tokens

    cf = CaseFacts()
    cf.update({"rows": 40000, "snapshot": 1196}, "turn 2")
    cf.update({"rows": 41382}, "turn 5")
    assert cf.facts["rows"].value == 41382 and len(cf.log) == 3 and "41382" in cf.render()

    rows = [{"job": f"j{i}", "status": "FAILED" if i % 3 == 0 else "SUCCESS", "x": "noise" * 5} for i in range(9)]
    s = project_records(rows, ["job", "status"], where=lambda r: r["status"] == "FAILED", limit=2)
    assert s.splitlines()[0] == "job|status" and "1 more rows" in s and "noise" not in s
    assert "trimmed" in head_tail("A" * 1000, 50, 1.0)

    comps = {"system": 2000, "docs": 10000, "question": 100}
    nc = volume_cost(comps, model="claude-sonnet-5-5", calls_per_day=1000, output_tokens=300)
    assert abs(nc.by_component["docs"] - 10000 * 2.00 / 1e6 * 30_000) < 1e-6
    c = volume_cost(comps, model="claude-sonnet-5-5", calls_per_day=1000, output_tokens=300,
                    cached=["system", "docs"], hit_rate=1.0)
    assert abs(c.by_component["docs"] - 10000 * 0.10 / 1e6 * 30_000) < 1e-6 and c.per_month < nc.per_month
    big = volume_cost({"docs": 150_000}, model="claude-haiku-5-5", calls_per_day=1, output_tokens=0)
    assert abs(big.per_call - 150_000 * 0.50 / 1e6) < 1e-9          # long-context tier applies
    return "context_assembler self_test: OK"


if __name__ == "__main__":
    print(self_test())
