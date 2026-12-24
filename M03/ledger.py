"""ledger: per-call cost, tokens and latency accounting for agent work, with a hard spend cap.

Every model call made through `Ledger.call` is timed, priced (claudekit.token_budget) and tagged
with a *pattern* and a *label*, so different architectures can be compared on the same task.
`Ledger.span(pattern)` measures wall-clock time for a whole pattern run, which matters when
calls run in parallel (the sum of call latencies is then larger than what the user waits).
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator

try:                                     # installed package
    from claudekit.token_budget import UsageRecord, price
except ImportError:                      # pragma: no cover
    raise


class SpendCapExceeded(RuntimeError):
    pass


@dataclass
class CallLog:
    pattern: str
    label: str
    model: str
    input_tokens: int
    output_tokens: int
    cost: float
    latency_s: float
    stop_reason: str


class Ledger:
    def __init__(self, cap_usd: float = 3.0):
        self.cap = cap_usd
        self.calls: list[CallLog] = []
        self.wall: dict[str, float] = defaultdict(float)
        self._lock = threading.Lock()

    # ---- recording ---------------------------------------------------------------------
    def record(self, msg: Any, *, pattern: str, label: str = "", latency_s: float = 0.0) -> Any:
        u = UsageRecord.from_message(msg)
        try:
            cost = price(u).total
        except Exception:
            cost = 0.0
        log = CallLog(pattern, label, u.model or "?", u.input_uncached + u.cache_read + u.cache_write_5m + u.cache_write_1h,
                      u.output, cost, latency_s, getattr(msg, "stop_reason", "") or "")
        with self._lock:
            self.calls.append(log)
            if self.total > self.cap:
                raise SpendCapExceeded(f"spend ${self.total:.4f} exceeds the ${self.cap:.2f} cap")
        return msg

    def add_external(self, cost: float, *, pattern: str, label: str = "", latency_s: float = 0.0,
                     model: str = "?") -> None:
        """Record spend reported by another runtime (e.g. the Agent SDK's total_cost_usd), so the cap covers it."""
        with self._lock:
            self.calls.append(CallLog(pattern, label, model, 0, 0, cost, latency_s, "external"))
            if self.total > self.cap:
                raise SpendCapExceeded(f"spend ${self.total:.4f} exceeds the ${self.cap:.2f} cap")

    def call(self, client: Any, *, pattern: str, label: str = "", **request: Any) -> Any:
        """client.messages.create(**request), timed and recorded."""
        if self.total > self.cap:
            raise SpendCapExceeded(f"spend ${self.total:.4f} already exceeds the ${self.cap:.2f} cap")
        t0 = time.perf_counter()
        msg = client.messages.create(**request)
        return self.record(msg, pattern=pattern, label=label, latency_s=time.perf_counter() - t0)

    @contextmanager
    def span(self, pattern: str) -> Iterator[None]:
        t0 = time.perf_counter()
        try:
            yield
        finally:
            with self._lock:
                self.wall[pattern] += time.perf_counter() - t0

    # ---- reporting ---------------------------------------------------------------------
    @property
    def total(self) -> float:
        return sum(c.cost for c in self.calls)

    def by_pattern(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for c in self.calls:
            d = out.setdefault(c.pattern, {"calls": 0, "input": 0, "output": 0, "cost": 0.0, "call_latency": 0.0})
            d["calls"] += 1
            d["input"] += c.input_tokens
            d["output"] += c.output_tokens
            d["cost"] += c.cost
            d["call_latency"] += c.latency_s
        for p, d in out.items():
            d["wall"] = self.wall.get(p, 0.0)
        return out

    def table(self, patterns: list[str] | None = None) -> str:
        bp = self.by_pattern()
        rows = [f"{'pattern':<22} {'calls':>5} {'in tok':>8} {'out tok':>8} {'cost $':>8} {'wall s':>7} {'Σcall s':>8}"]
        for p in patterns or list(bp):
            if p not in bp:
                continue
            d = bp[p]
            rows.append(f"{p:<22} {d['calls']:>5} {d['input']:>8,} {d['output']:>8,} {d['cost']:>8.4f} "
                        f"{d['wall']:>7.1f} {d['call_latency']:>8.1f}")
        return "\n".join(rows)

    def __str__(self) -> str:
        return f"spend so far: ${self.total:.4f} over {len(self.calls)} calls (cap ${self.cap:.2f})"
