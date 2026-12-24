"""tier_selector.py - M02.1 model tier selection under binding constraints.

Exam objective (CCAR-P D2): "select the Claude model tier that satisfies all binding
latency, cost, and quality constraints for a stated workload profile, and identify
why each rejected alternative fails."

Pieces
* ``CATALOG``          ModelCards for the Claude 5 family (docs, 2026-12-21) + ``refresh()``
                       from the live Models API.
* ``run_trials``        run a task on a grid of (model, effort) configs, in parallel,
                       time-boxed; returns ``Trial`` rows.
* ``profile``           aggregate trials -> ``ConfigProfile`` (success rate, p50 latency,
                       cost per call, cost per *completed* task).
* ``Constraints``       the binding requirements of a workload.
* ``select``            -> ``Selection``: the cheapest config that passes everything,
                       and for every rejected config the reason(s) it fails.

This is a small-sample *screening* tool. Statistical comparison (confidence
intervals, trials per case, run-to-run variance) is M06.4.
"""
from __future__ import annotations

import concurrent.futures as cf
import statistics
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

from claudekit.token_budget import PRICE_BOOK, ModelPrice, Rates, UsageRecord, price

# --------------------------------------------------------------------------- #
# Model cards (docs as of 2026-12-21; limits refreshed live by refresh())
# --------------------------------------------------------------------------- #

@dataclass
class ModelCard:
    id: str
    family: str
    input_per_mtok: float
    output_per_mtok: float
    default_effort: str
    thinking_off: str                 # how (or whether) thinking can be turned off
    fast_mode: Optional[str]          # None or a short note (price)
    zdr_eligible: bool                # usable under zero data retention
    notes: str = ""
    max_input_tokens: Optional[int] = None
    max_output_tokens: Optional[int] = None
    fallback_targets: Optional[list] = None


CATALOG: dict[str, ModelCard] = {c.id: c for c in [
    ModelCard("claude-haiku-5-5", "Haiku", 0.10, 0.50, "medium",
              "disabled allowed at effort high or below", None, True,
              "prompts > 100k tokens bill at $0.50 / $2.50; no server-side fallback targets"),
    ModelCard("claude-sonnet-5-5", "Sonnet", 2.00, 10.00, "high",
              "only via thinking {type: between_tools} at effort high or below", None, True,
              "effort levels recalibrated vs Sonnet 5; refusal classifiers in 5 categories"),
    ModelCard("claude-opus-5-5", "Opus", 4.00, 20.00, "medium",
              "cannot be disabled: lower effort instead", "speed=fast, $8 / $40", True,
              "default model for most work; effort default is medium, set it explicitly"),
    ModelCard("claude-fable-5-2", "Fable", 8.00, 40.00, "high (recommended start)",
              "always on: omit the thinking parameter", "speed=fast, $16 / $80", False,
              "requires 30-day retention (not under ZDR unless authorized); long turns; "
              "over-prescriptive prompts reduce quality; effort barely changes reply length"),
]}

# price book for claudekit.token_budget.price: Haiku/Sonnet/Opus already there; add Fable
BOOK: dict[str, ModelPrice] = {
    **PRICE_BOOK,
    "claude-fable-5-2": ModelPrice(standard=Rates(input=8.0, cache_write_5m=10.0, cache_write_1h=16.0,
                                                  cache_read=0.20, output=40.0)),
}


def refresh(client: Any, cards: dict[str, ModelCard] = CATALOG) -> dict[str, ModelCard]:
    """Fill limits and fallback targets from the live Models API (never hard-code them)."""
    for mid, card in cards.items():
        raw = client.models.with_raw_response.retrieve(
            mid, extra_headers={"anthropic-beta": "server-side-fallback-2026-07-01"})
        d = raw.http_response.json()
        card.max_input_tokens = d.get("max_input_tokens")
        card.max_output_tokens = d.get("max_tokens")
        card.fallback_targets = d.get("allowed_fallback_models")
    return cards


# --------------------------------------------------------------------------- #
# Trials
# --------------------------------------------------------------------------- #

@dataclass
class Trial:
    model: str
    effort: str
    correct: bool
    latency_s: float
    input_tokens: int
    output_tokens: int
    answer: Any = None
    error: Optional[str] = None

    @property
    def cost(self) -> float:
        u = UsageRecord(model=self.model, input_uncached=self.input_tokens, cache_write_5m=0,
                        cache_write_1h=0, cache_read=0, output=self.output_tokens, thinking=None)
        _, speed = parse_config(self.effort)
        return price(u, BOOK).total * (FAST_MULTIPLIER if speed == "fast" else 1.0)


FAST_MULTIPLIER = 2.0   # fast mode on Opus 5.5 ($8/$40) and Fable 5.2 ($16/$80) = 2x standard


def parse_config(label: str) -> tuple[str, Optional[str]]:
    """'high' -> ('high', None); 'high/fast' -> ('high', 'fast')."""
    effort, _, speed = label.partition("/")
    return effort, (speed or None)


# task(client, model, effort) -> (correct: bool, answer, message)
Task = Callable[[Any, str, str], tuple]


def run_trials(client: Any, task: Task, configs: Iterable[tuple[str, str]], n: int = 3,
               max_workers: int = 16, timeout_s: float = 240) -> list[Trial]:
    """Run ``task`` n times per (model, effort), in parallel; time-boxed as a whole."""
    jobs = [(m, e) for m, e in configs for _ in range(n)]

    def one(job):
        m, e = job
        t0 = time.perf_counter()
        try:
            ok, answer, msg = task(client, m, e)
            return Trial(m, e, bool(ok), round(time.perf_counter() - t0, 2),
                         msg.usage.input_tokens, msg.usage.output_tokens, answer)
        except Exception as ex:  # a failed call is a failed trial, not a crash
            return Trial(m, e, False, round(time.perf_counter() - t0, 2), 0, 0, None,
                         f"{type(ex).__name__}: {str(ex)[:120]}")

    out: list[Trial] = []
    with cf.ThreadPoolExecutor(max_workers) as ex:
        futs = [ex.submit(one, j) for j in jobs]
        for f in cf.as_completed(futs, timeout=timeout_s):
            out.append(f.result())
    return out


@dataclass
class ConfigProfile:
    model: str
    effort: str
    n: int
    success_rate: float
    p50_latency_s: float
    max_latency_s: float
    mean_output_tokens: float
    cost_per_call: float

    @property
    def key(self) -> str:
        return f"{self.model}@{self.effort}"

    @property
    def cost_per_success(self) -> float:
        """Cost per *completed* task: failed attempts are paid for too."""
        return float("inf") if self.success_rate == 0 else self.cost_per_call / self.success_rate


def profile(trials: Iterable[Trial]) -> list[ConfigProfile]:
    groups: dict[tuple, list[Trial]] = {}
    for t in trials:
        groups.setdefault((t.model, t.effort), []).append(t)
    out = []
    for (m, e), ts in groups.items():
        lat = [t.latency_s for t in ts]
        out.append(ConfigProfile(
            m, e, len(ts), sum(t.correct for t in ts) / len(ts),
            round(statistics.median(lat), 2), round(max(lat), 2),
            round(statistics.mean(t.output_tokens for t in ts), 1),
            statistics.mean(t.cost for t in ts)))
    order = list(CATALOG)
    return sorted(out, key=lambda p: (order.index(p.model) if p.model in order else 99, p.effort))


# --------------------------------------------------------------------------- #
# Constraints and selection
# --------------------------------------------------------------------------- #

@dataclass
class Constraints:
    name: str
    min_success: float = 0.0                 # quality bar on the screening task
    max_p50_latency_s: Optional[float] = None
    max_cost_per_task: Optional[float] = None  # $, per completed task
    tasks_per_day: int = 0
    max_daily_cost: Optional[float] = None
    needs: set = field(default_factory=set)  # {"zdr", "fast_mode"}
    batch: bool = False                      # non-interactive: Message Batches at 50%


@dataclass
class Assessment:
    profile: ConfigProfile
    failures: list[str]
    cost_per_task: float
    daily_cost: float

    @property
    def passes(self) -> bool:
        return not self.failures


@dataclass
class Selection:
    constraints: Constraints
    chosen: Optional[Assessment]
    assessments: list[Assessment]

    def explain(self) -> str:
        c = self.constraints
        lines = [f"Workload: {c.name}"]
        for a in self.assessments:
            p = a.profile
            mark = "CHOSEN " if a is self.chosen else ("pass   " if a.passes else "reject ")
            why = "; ".join(a.failures) if a.failures else "meets every constraint"
            lines.append(f"  {mark}{p.key:<26} success={p.success_rate:.0%} p50={p.p50_latency_s:>5}s "
                         f"$/task={a.cost_per_task:.5f}  -> {why}")
        if self.chosen is None:
            lines.append("  No configuration satisfies all constraints: relax one, or change the "
                         "prompt/task (M02.2-M02.3) before changing tier.")
        return "\n".join(lines)


def assess(p: ConfigProfile, c: Constraints, cards: dict[str, ModelCard] = CATALOG) -> Assessment:
    card = cards.get(p.model)
    mult = 0.5 if c.batch else 1.0
    cpt = p.cost_per_success * mult
    daily = cpt * c.tasks_per_day
    f: list[str] = []
    if "zdr" in c.needs and card and not card.zdr_eligible:
        f.append("not available under zero data retention")
    if "fast_mode" in c.needs and card and not card.fast_mode:
        f.append("no fast mode on this model")
    if p.success_rate < c.min_success:
        f.append(f"quality {p.success_rate:.0%} < bar {c.min_success:.0%}")
    if c.max_p50_latency_s is not None and not c.batch and p.p50_latency_s > c.max_p50_latency_s:
        f.append(f"p50 latency {p.p50_latency_s}s > {c.max_p50_latency_s}s")
    if c.max_cost_per_task is not None and cpt > c.max_cost_per_task:
        f.append(f"cost/task ${cpt:.5f} > ${c.max_cost_per_task}")
    if c.max_daily_cost is not None and daily > c.max_daily_cost:
        f.append(f"daily cost ${daily:,.2f} > ${c.max_daily_cost:,.2f}")
    return Assessment(p, f, cpt, daily)


def select(profiles: Iterable[ConfigProfile], c: Constraints,
           cards: dict[str, ModelCard] = CATALOG) -> Selection:
    """Cheapest configuration (per completed task) that passes every constraint;
    ties broken by latency."""
    a = [assess(p, c, cards) for p in profiles]
    passing = sorted((x for x in a if x.passes),
                     key=lambda x: (x.cost_per_task, x.profile.p50_latency_s))
    return Selection(c, passing[0] if passing else None, a)


# --------------------------------------------------------------------------- #
# self-test (offline)
# --------------------------------------------------------------------------- #

def self_test() -> str:
    T = Trial
    trials = ([T("claude-haiku-5-5", "low", True, 3.0, 800, 400)] * 3 +
              [T("claude-haiku-5-5", "low", False, 3.0, 800, 400)] +
              [T("claude-opus-5-5", "high", True, 4.0, 800, 250)] * 4 +
              [T("claude-fable-5-2", "low", True, 2.0, 800, 20)] * 4)
    profs = profile(trials)
    h = next(p for p in profs if p.model == "claude-haiku-5-5")
    assert h.success_rate == 0.75 and abs(h.cost_per_success - h.cost_per_call / 0.75) < 1e-12

    s = select(profs, Constraints("q", min_success=0.9))
    assert s.chosen.profile.model == "claude-fable-5-2", s.explain()   # cheaper than Opus here
    s = select(profs, Constraints("q-zdr", min_success=0.9, needs={"zdr"}))
    assert s.chosen.profile.model == "claude-opus-5-5"
    rej = {a.profile.model: a.failures for a in s.assessments}
    assert any("zero data retention" in x for x in rej["claude-fable-5-2"])
    assert any("quality" in x for x in rej["claude-haiku-5-5"])
    s = select(profs, Constraints("none", min_success=1.0, max_p50_latency_s=1.0))
    assert s.chosen is None
    return "tier_selector self_test: OK"


if __name__ == "__main__":
    print(self_test())
