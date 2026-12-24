"""technique_bench.py - M02.3 compare prompting techniques on a labelled set.

* ``Item``, ``Technique``     a labelled input; a technique = a function item -> request params
* ``bench``                   run techniques x items (x n), in parallel, time-boxed
* ``TechniqueResult``         accuracy overall and per tag, precision/recall for a positive
                              label, tokens and cost per item -> "without unnecessary token cost"
* ``examples_block``          render few-shot examples as tagged, varied, illustrative blocks
* ``Step`` / ``run_chain``    prompt chaining with a code gate between steps

Seed of the M02 regression runner (statistics come in M06).
"""
from __future__ import annotations

import concurrent.futures as cf
import statistics
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

from claudekit.token_budget import UsageRecord, price
from tier_selector import BOOK


def _cost(model: str, usage: Any) -> float:
    u = UsageRecord(model=model, input_uncached=usage.input_tokens,
                    cache_write_5m=getattr(usage, "cache_creation_input_tokens", 0) or 0, cache_write_1h=0,
                    cache_read=getattr(usage, "cache_read_input_tokens", 0) or 0,
                    output=usage.output_tokens, thinking=None)
    return price(u, BOOK).total


def text_of(msg: Any) -> str:
    return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")


# --------------------------------------------------------------------------- #
# Bench
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class Item:
    id: str
    input: Any
    gold: Any
    tags: tuple = ()


@dataclass
class Technique:
    name: str
    build: Callable[[Item], dict]          # -> kwargs for messages.create (minus model)
    parse: Callable[[Any], Any]            # message -> predicted label


@dataclass
class Outcome:
    item: Item
    pred: Any
    correct: bool
    input_tokens: int
    output_tokens: int
    cost: float
    latency_s: float
    error: Optional[str] = None


@dataclass
class TechniqueResult:
    name: str
    outcomes: list[Outcome] = field(default_factory=list)

    @property
    def accuracy(self) -> float:
        return sum(o.correct for o in self.outcomes) / max(1, len(self.outcomes))

    def accuracy_on(self, tag: str) -> Optional[float]:
        xs = [o for o in self.outcomes if tag in o.item.tags]
        return sum(o.correct for o in xs) / len(xs) if xs else None

    def precision_recall(self, positive: Any) -> tuple[float, float]:
        tp = sum(o.pred == positive and o.item.gold == positive for o in self.outcomes)
        fp = sum(o.pred == positive and o.item.gold != positive for o in self.outcomes)
        fn = sum(o.pred != positive and o.item.gold == positive for o in self.outcomes)
        return (tp / (tp + fp) if tp + fp else 1.0, tp / (tp + fn) if tp + fn else 1.0)

    def false_positives(self, positive: Any) -> int:
        return sum(o.pred == positive and o.item.gold != positive for o in self.outcomes)

    @property
    def mean_input_tokens(self) -> float:
        return statistics.mean(o.input_tokens for o in self.outcomes) if self.outcomes else 0

    @property
    def mean_output_tokens(self) -> float:
        return statistics.mean(o.output_tokens for o in self.outcomes) if self.outcomes else 0

    @property
    def cost_per_item(self) -> float:
        return statistics.mean(o.cost for o in self.outcomes) if self.outcomes else 0

    def errors(self) -> list[tuple[str, Any, Any]]:
        return [(o.item.id, o.item.gold, o.pred) for o in self.outcomes if not o.correct]


def bench(client: Any, techniques: Iterable[Technique], items: Iterable[Item], *,
          model: str = "claude-haiku-5-5", n: int = 1, max_workers: int = 20,
          timeout_s: float = 300, equal: Callable[[Any, Any], bool] = lambda p, g: p == g
          ) -> dict[str, TechniqueResult]:
    techniques, items = list(techniques), list(items)
    out = {t.name: TechniqueResult(t.name) for t in techniques}

    def one(t: Technique, it: Item) -> Outcome:
        t0 = time.perf_counter()
        try:
            msg = client.messages.create(model=model, **t.build(it))
            pred = t.parse(msg)
            return Outcome(it, pred, bool(equal(pred, it.gold)), msg.usage.input_tokens,
                           msg.usage.output_tokens, _cost(model, msg.usage), time.perf_counter() - t0)
        except Exception as e:
            return Outcome(it, None, False, 0, 0, 0.0, time.perf_counter() - t0,
                           f"{type(e).__name__}: {str(e)[:120]}")

    with cf.ThreadPoolExecutor(max_workers) as ex:
        futs = {ex.submit(one, t, it): t.name for t in techniques for it in items for _ in range(n)}
        for f in cf.as_completed(futs, timeout=timeout_s):
            out[futs[f]].outcomes.append(f.result())
    return out


def report(results: dict[str, TechniqueResult], tags: Iterable[str] = (),
           positive: Any = None) -> str:
    tags = list(tags)
    head = f"{'technique':<22}{'acc':>6}" + "".join(f"{t:>10}" for t in tags)
    if positive is not None:
        head += f"{'prec':>7}{'recall':>8}{'FP':>4}"
    head += f"{'in tok':>8}{'out tok':>8}{'$/item':>10}"
    rows = [head]
    for r in results.values():
        row = f"{r.name:<22}{r.accuracy:>6.0%}"
        for t in tags:
            a = r.accuracy_on(t)
            row += f"{'-' if a is None else f'{a:.0%}':>10}"
        if positive is not None:
            p, rc = r.precision_recall(positive)
            row += f"{p:>7.0%}{rc:>8.0%}{r.false_positives(positive):>4}"
        row += f"{r.mean_input_tokens:>8.0f}{r.mean_output_tokens:>8.0f}{r.cost_per_item:>10.6f}"
        rows.append(row)
    return "\n".join(rows)


# --------------------------------------------------------------------------- #
# Few-shot examples
# --------------------------------------------------------------------------- #

def examples_block(examples: Iterable[tuple[str, str]], note: str = "") -> str:
    """Render (input, output) pairs as tagged blocks, labelled illustrative."""
    parts = ["<examples>"]
    if note:
        parts.append(note)
    for i, (x, y) in enumerate(examples, 1):
        parts.append(f'<example index="{i}">\n<input>{x}</input>\n<output>{y}</output>\n</example>')
    parts.append("</examples>")
    return "\n".join(parts)


# --------------------------------------------------------------------------- #
# Prompt chaining with code gates
# --------------------------------------------------------------------------- #

@dataclass
class Step:
    name: str
    build: Callable[[dict], Optional[dict]]   # ctx -> request kwargs; None = pure-code step
    parse: Callable[[Any, dict], Any]         # (message or None, ctx) -> value stored at ctx[name]
    validate: Callable[[Any, dict], list] = lambda v, ctx: []


@dataclass
class ChainResult:
    ctx: dict
    ok: bool
    failed_step: Optional[str]
    problems: list
    calls: int
    input_tokens: int
    output_tokens: int
    cost: float


def run_chain(client: Any, steps: Iterable[Step], ctx: Optional[dict] = None, *,
              model: str = "claude-haiku-5-5") -> ChainResult:
    """Run steps in order; stop at the first step whose validation fails."""
    ctx = dict(ctx or {})
    calls = it = ot = 0
    cost = 0.0
    for s in steps:
        params = s.build(ctx)
        msg = None
        if params is not None:
            msg = client.messages.create(model=model, **params)
            calls += 1
            it += msg.usage.input_tokens
            ot += msg.usage.output_tokens
            cost += _cost(model, msg.usage)
        value = s.parse(msg, ctx)
        problems = s.validate(value, ctx)
        ctx[s.name] = value
        if problems:
            return ChainResult(ctx, False, s.name, problems, calls, it, ot, cost)
    return ChainResult(ctx, True, None, [], calls, it, ot, cost)


# --------------------------------------------------------------------------- #
# self-test (offline)
# --------------------------------------------------------------------------- #

def self_test() -> str:
    from claudekit.testing import fake_client, message_response

    items = [Item("a", "x", "yes", ("easy",)), Item("b", "y", "no", ("hard",)), Item("c", "z", "no", ("hard",))]
    answers = {"x": "yes", "y": "yes", "z": "no"}

    def handler(req):
        import json
        body = json.loads(req.content)
        return message_response(answers[body["messages"][0]["content"]])

    tech = Technique("t", lambda it: {"max_tokens": 5, "messages": [{"role": "user", "content": it.input}]},
                     lambda m: text_of(m))
    r = bench(fake_client(handler), [tech], items, n=1)["t"]
    assert abs(r.accuracy - 2 / 3) < 1e-9 and r.accuracy_on("hard") == 0.5
    assert r.precision_recall("yes") == (0.5, 1.0) and r.false_positives("yes") == 1
    assert "acc" in report({"t": r}, tags=["hard"], positive="yes")

    steps = [
        Step("extract", lambda c: {"max_tokens": 5, "messages": [{"role": "user", "content": "x"}]},
             lambda m, c: text_of(m)),
        Step("compute", lambda c: None, lambda m, c: len(c["extract"]),
             lambda v, c: [] if v > 0 else ["empty"]),
    ]
    cr = run_chain(fake_client(lambda req: message_response("hello")), steps)
    assert cr.ok and cr.ctx["compute"] == 5 and cr.calls == 1
    cr = run_chain(fake_client(lambda req: message_response("")), steps)
    assert not cr.ok and cr.failed_step == "compute"
    assert "<example index=\"1\">" in examples_block([("in", "out")])
    return "technique_bench self_test: OK"


if __name__ == "__main__":
    print(self_test())
