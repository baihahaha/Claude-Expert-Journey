"""patterns: the architectural patterns as small, reusable, testable building blocks (M03.1).

Workflow patterns keep **control flow in code**; the model fills in steps. Each function takes
plain callables, so the same pattern runs with a real model, a fake, or deterministic code.

    LLM                         thin model wrapper (text / json), every call recorded in a Ledger
    chain(steps, value)         prompt chaining with deterministic gates between steps
    route(item, classify, handlers, fallback)
    parallel(tasks)             sectioning: independent subtasks run concurrently
    vote(fn, n)                 voting: the same task n times, majority + agreement
    orchestrate(plan, work, synthesize, max_tasks)
                                orchestrator-workers: the model plans the subtasks at run time
    evaluate_optimize(generate, evaluate, max_rounds)
                                generator-evaluator loop with a hard round cap

    UseCase, select_pattern     pattern selection with an explicit delegation boundary
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

try:                                   # installed as agentkit
    from .ledger import Ledger
except ImportError:                    # flat import inside M03 (notebooks, tests)
    from ledger import Ledger

# --------------------------------------------------------------------------- #
# Model wrapper
# --------------------------------------------------------------------------- #


def text_of(msg: Any) -> str:
    return "".join(getattr(b, "text", "") for b in msg.content if getattr(b, "type", "") == "text")


class LLM:
    def __init__(self, client: Any, ledger: Ledger, model: str = "claude-haiku-5-5", effort: str = "low"):
        self.client, self.ledger, self.model, self.effort = client, ledger, model, effort

    def _req(self, prompt: str, system: Optional[str], max_tokens: int, fmt: Optional[dict], effort: Optional[str]) -> dict:
        oc = {"effort": effort or self.effort}
        if fmt:
            oc["format"] = fmt
        req = {"model": self.model, "max_tokens": max_tokens, "output_config": oc,
               "messages": [{"role": "user", "content": prompt}]}
        if system:
            req["system"] = system
        return req

    def text(self, prompt: str, *, pattern: str, label: str = "", system: Optional[str] = None,
             max_tokens: int = 1500, effort: Optional[str] = None) -> str:
        msg = self.ledger.call(self.client, pattern=pattern, label=label,
                               **self._req(prompt, system, max_tokens, None, effort))
        return text_of(msg)

    def json(self, prompt: str, schema: dict, *, pattern: str, label: str = "", system: Optional[str] = None,
             max_tokens: int = 1500, effort: Optional[str] = None) -> Any:
        msg = self.ledger.call(self.client, pattern=pattern, label=label,
                               **self._req(prompt, system, max_tokens, {"type": "json_schema", "schema": schema}, effort))
        if msg.stop_reason != "end_turn":
            raise ValueError(f"structured call ended with stop_reason={msg.stop_reason!r}")
        return json.loads(text_of(msg))


# --------------------------------------------------------------------------- #
# Prompt chaining with gates
# --------------------------------------------------------------------------- #


@dataclass
class Step:
    name: str
    run: Callable[[Any], Any]
    gate: Optional[Callable[[Any], list]] = None      # returns a list of issues; empty = pass


@dataclass
class ChainRun:
    output: Any
    trace: list = field(default_factory=list)           # [(step, output)]
    stopped_at: Optional[str] = None
    issues: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.stopped_at is None


def chain(steps: list[Step], value: Any) -> ChainRun:
    """Run steps in order. A failing gate stops the chain: later steps never see bad input."""
    run = ChainRun(None)
    for s in steps:
        value = s.run(value)
        run.trace.append((s.name, value))
        if s.gate:
            issues = list(s.gate(value))
            if issues:
                run.stopped_at, run.issues, run.output = s.name, issues, None
                return run
    run.output = value
    return run


# --------------------------------------------------------------------------- #
# Routing
# --------------------------------------------------------------------------- #


@dataclass
class RouteRun:
    label: str
    output: Any
    fallback_used: bool = False


def route(item: Any, classify: Callable[[Any], str], handlers: dict[str, Callable[[Any], Any]],
          fallback: Optional[Callable[[Any], Any]] = None) -> RouteRun:
    """Classify once, then hand the item to the specialised handler. Unknown labels go to the fallback."""
    label = classify(item)
    if label in handlers:
        return RouteRun(label, handlers[label](item))
    if fallback is None:
        raise KeyError(f"classifier returned unknown route {label!r}")
    return RouteRun(label, fallback(item), fallback_used=True)


# --------------------------------------------------------------------------- #
# Parallelization: sectioning and voting
# --------------------------------------------------------------------------- #


@dataclass
class ParallelRun:
    results: dict
    errors: dict
    wall_s: float


def parallel(tasks: dict[str, Callable[[], Any]], max_workers: int = 8, timeout_s: float = 180) -> ParallelRun:
    """Independent subtasks concurrently. A failing subtask is reported, not hidden, and does not sink the others."""
    t0 = time.perf_counter()
    results, errors = {}, {}
    with cf.ThreadPoolExecutor(max_workers) as ex:
        futs = {ex.submit(fn): name for name, fn in tasks.items()}
        for f in cf.as_completed(futs, timeout=timeout_s):
            name = futs[f]
            try:
                results[name] = f.result()
            except Exception as e:
                errors[name] = f"{type(e).__name__}: {e}"
    return ParallelRun(results, errors, time.perf_counter() - t0)


@dataclass
class VoteRun:
    winner: Any
    counts: Counter
    n: int

    @property
    def agreement(self) -> float:
        return self.counts[self.winner] / self.n if self.n else 0.0


def vote(fn: Callable[[], Any], n: int = 3, key: Callable[[Any], Any] = lambda r: r, max_workers: int = 8) -> VoteRun:
    """Run the same judgement n times; return the majority and how strongly the runs agree.
    Low agreement is a signal: the input is ambiguous or the criteria are underspecified."""
    run = parallel({f"v{i}": fn for i in range(n)}, max_workers=max_workers)
    counts = Counter(key(r) for r in run.results.values())
    winner = counts.most_common(1)[0][0] if counts else None
    return VoteRun(winner, counts, len(run.results))


# --------------------------------------------------------------------------- #
# Orchestrator-workers
# --------------------------------------------------------------------------- #


@dataclass
class OrchestrationRun:
    plan: list
    results: dict
    errors: dict
    output: Any
    truncated: bool = False


def orchestrate(plan: Callable[[], list], work: Callable[[Any], Any], synthesize: Callable[[list, dict, dict], Any],
                *, max_tasks: int = 8, key: Callable[[Any], str] = str, max_workers: int = 8) -> OrchestrationRun:
    """The model decides *which* subtasks exist (plan); code owns how many may run, runs them, and
    hands every result, and every failure, to the synthesizer."""
    tasks = list(plan())
    truncated = len(tasks) > max_tasks
    tasks = tasks[:max_tasks]
    run = parallel({key(t): (lambda t=t: work(t)) for t in tasks}, max_workers=max_workers)
    out = synthesize(tasks, run.results, run.errors)
    return OrchestrationRun(tasks, run.results, run.errors, out, truncated)


# --------------------------------------------------------------------------- #
# Evaluator-optimizer
# --------------------------------------------------------------------------- #


@dataclass
class EORun:
    draft: Any
    passed: bool
    rounds: int
    history: list = field(default_factory=list)          # [(draft, feedback)]


def evaluate_optimize(generate: Callable[[Optional[Any], Optional[str]], Any], evaluate: Callable[[Any], tuple],
                      max_rounds: int = 3) -> EORun:
    """generate(previous_draft, feedback) -> draft; evaluate(draft) -> (ok, feedback).
    The generator must see its previous draft *and* the feedback: with feedback alone it rewrites
    from scratch and need not converge. Stops on pass or at max_rounds."""
    feedback, draft = None, None
    hist = []
    for r in range(1, max_rounds + 1):
        draft = generate(draft, feedback)
        ok, feedback = evaluate(draft)
        hist.append((draft, feedback))
        if ok:
            return EORun(draft, True, r, hist)
    return EORun(draft, False, max_rounds, hist)


# --------------------------------------------------------------------------- #
# Pattern selection and the delegation boundary
# --------------------------------------------------------------------------- #


@dataclass
class UseCase:
    name: str
    multi_step: bool                      # more than one model step is needed
    path_predictable: bool                # the steps (and their order) are known before the run
    input_categories: int = 1             # distinct kinds of input that need different handling
    independent_subtasks: bool = False    # parts can run without each other's results
    subtasks_known_in_advance: bool = True
    measurable_quality_criteria: bool = False   # an evaluator can say "not yet, because ..."
    reuse_across_teams: bool = False      # the same procedure/expertise is needed by many agents or teams
    governance: str = "normal"            # normal | high (audit, determinism, regulator scrutiny)
    irreversible_actions: bool = False    # the system can take actions that cannot be undone
    needs_consensus: bool = False         # one judgement whose errors are costly; disagreement is informative


@dataclass
class Recommendation:
    family: str                           # augmented_llm | workflow | agentic
    pattern: str                          # concrete pattern
    overlays: list
    boundary: dict                        # code / model / human -> responsibilities
    reasons: list
    rejected: dict

    def __str__(self) -> str:
        lines = [f"{self.family} / {self.pattern}" + (f" + {', '.join(self.overlays)}" if self.overlays else "")]
        lines += [f"  why: {r}" for r in self.reasons]
        lines += [f"  {k:<5} owns: {v}" for k, v in self.boundary.items()]
        lines += [f"  not {k}: {v}" for k, v in self.rejected.items()]
        return "\n".join(lines)


def select_pattern(uc: UseCase) -> Recommendation:
    reasons, rejected, overlays = [], {}, []
    code, model, human = [], [], []

    if not uc.multi_step:
        family, pattern = "augmented_llm", "augmented LLM (one call with retrieval/tools/memory)"
        reasons.append("one model step does the job; retrieval and tools extend it, no orchestration needed")
        code += ["fetching context", "validating the output"]
        model += ["the answer", "which provided tool/context to use in that one step"]
        rejected["workflow/agent"] = "added calls, latency and failure points without a second step to justify them"
    elif uc.path_predictable:
        family = "workflow"
        if uc.input_categories > 1:
            pattern = "routing"
            reasons.append(f"{uc.input_categories} input kinds need different handling: classify once, then specialise")
        elif uc.needs_consensus:
            pattern = "parallelization (voting)"
            reasons.append("a single costly judgement: n independent runs + majority, and low agreement routes to review")
        elif uc.independent_subtasks:
            pattern = "parallelization (sectioning)"
            reasons.append("independent subtasks run concurrently: lower latency, focused prompts")
        elif uc.measurable_quality_criteria:
            pattern = "evaluator-optimizer"
            reasons.append("quality criteria are checkable, so draft -> critique -> revise converges")
        else:
            pattern = "prompt chaining"
            reasons.append("fixed sequence of steps; gates between them catch errors before they propagate")
        code += ["control flow (order, branching, loops, caps)", "gates and validation", "retries"]
        model += ["the content of each step"]
        rejected["agentic"] = "the path is known: model-driven control flow adds cost and variance and is harder to audit"
    else:
        if uc.subtasks_known_in_advance is False and uc.independent_subtasks and (uc.governance == "high" or uc.irreversible_actions):
            family, pattern = "workflow", "orchestrator-workers"
            reasons.append("subtasks are only known at run time, but governance/risk requires code to own execution: "
                           "the model plans, code caps and runs the workers")
            code += ["the cap on subtasks", "running workers", "collecting results and failures", "synthesis input"]
            model += ["which subtasks exist", "each worker's content", "the synthesis"]
            rejected["agentic"] = "an open loop is harder to audit and bound under these constraints"
        elif uc.subtasks_known_in_advance is False and uc.independent_subtasks:
            family, pattern = "workflow", "orchestrator-workers"
            reasons.append("subtasks depend on the input and are independent: the model plans, workers run in parallel")
            code += ["the cap on subtasks", "running workers", "error collection"]
            model += ["planning", "worker content", "synthesis"]
            rejected["agentic"] = "planning once is enough; a full loop is not needed"
        else:
            family, pattern = "agentic", "autonomous agent (model-driven tool loop)"
            reasons.append("the next step depends on what the last one found; the path cannot be written down in advance")
            code += ["the tool set and its permissions", "turn/token/$ budgets", "stop conditions", "sandboxing"]
            model += ["which tool to call next", "when the task is done", "the content"]
            rejected["workflow"] = "a fixed path would break on inputs the designer did not foresee"
            if uc.governance == "high":
                overlays.append("deterministic hooks + audit log")
                reasons.append("high governance: enforce rules in code (hooks/gates), log every action; the prompt is not a control")

    if uc.reuse_across_teams:
        overlays.append("Skills-based packaging")
        reasons.append("the same procedure is reused across agents/teams: package it once as a versioned Skill, "
                       "reviewed once, loaded on demand (progressive disclosure)")
        code.append("the Skill's version and who may use it")
    if uc.irreversible_actions:
        overlays.append("human approval gate on irreversible actions")
        human.append("approving irreversible actions")
        reasons.append("irreversible actions: a human checkpoint before execution, enforced in code (M03.3; placement M07.5)")
    if uc.governance == "high" and family != "agentic":
        code.append("an audit trail of every step")
    boundary = {"code": "; ".join(code), "model": "; ".join(model)}
    if human:
        boundary["human"] = "; ".join(human)
    return Recommendation(family, pattern, overlays, boundary, reasons, rejected)
