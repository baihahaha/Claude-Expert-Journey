"""regression_runner: a minimal prompt regression runner and failure-diagnosis helpers (M02.8).

This is the seed of the M06 `evalkit`. It answers two questions about a prompt change:

1. **Does it still do the job?** Run a suite of cases against a prompt variant, n times each.
   Each case has deterministic checks. You get pass rates, flaky cases and output-shape variety.
2. **What broke, and why?** Compare against a stored baseline (regressed / fixed / flaky).
   Then isolate the cause with *interventions*: remove, move or replace one named segment
   of the prompt at a time, and see which change moves the failing case.

Pieces:
    Check, contains, absent, matches, not_matches, max_words, field_in, sql_block,
    prose_outside_code, check                          -> deterministic checks
    Case, Variant, Segmented                           -> what is tested, what is under test
    run_suite -> SuiteResult (CaseResult per case)     -> the runner
    compare -> [Diff], compare_table, gate             -> regression gate against a baseline
    isolate, isolate_table                             -> intervention matrix for diagnosis
    TAXONOMY, conflict_scan, triage                    -> failure taxonomy and heuristics

Deterministic checks only. Model-graded checks (LLM-as-judge) come in M06.
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional, Sequence, Union

from claudekit.token_budget import UsageRecord, price

# --------------------------------------------------------------------------- #
# Checks
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Check:
    name: str
    fn: Callable[[str], bool]

    def __call__(self, text: str) -> bool:
        try:
            return bool(self.fn(text))
        except Exception:
            return False


def check(name: str, fn: Callable[[str], bool]) -> Check:
    return Check(name, fn)


def contains(s: str, case: bool = False) -> Check:
    return Check(f"contains {s!r}", (lambda t: s in t) if case else (lambda t: s.lower() in t.lower()))


def absent(s: str, case: bool = False) -> Check:
    return Check(f"absent {s!r}", (lambda t: s not in t) if case else (lambda t: s.lower() not in t.lower()))


def matches(pattern: str, flags: int = re.I | re.M, name: str = "") -> Check:
    rx = re.compile(pattern, flags)
    return Check(name or f"matches /{pattern}/", lambda t: bool(rx.search(t)))


def not_matches(pattern: str, flags: int = re.I | re.M, name: str = "") -> Check:
    rx = re.compile(pattern, flags)
    return Check(name or f"not /{pattern}/", lambda t: not rx.search(t))


def max_words(n: int) -> Check:
    return Check(f"<= {n} words", lambda t: len(t.split()) <= n)


def _field(text: str, label: str) -> Optional[str]:
    m = re.search(rf"(?im)^[\W_]*{re.escape(label)}[\W_]*:[\s*_`]*([^\n]+)", text)
    return m.group(1).strip(" *_`.").lower() if m else None


def field_in(label: str, allowed: Iterable[str]) -> Check:
    """A line `Label: value` exists and the value starts with one of `allowed` (case-insensitive)."""
    allowed = tuple(a.lower() for a in allowed)
    return Check(f"{label} in {set(allowed)}",
                 lambda t: (v := _field(t, label)) is not None and v.startswith(allowed))


def sql_block() -> Check:
    return matches(r"```sql\s+\S", name="has ```sql block")


_FENCE = re.compile(r"```.*?```", re.S)


def prose_outside_code(max_n: int) -> Check:
    return Check(f"<= {max_n} words outside code",
                 lambda t: len(_FENCE.sub(" ", t).split()) <= max_n)


# --------------------------------------------------------------------------- #
# What is tested, what is under test
# --------------------------------------------------------------------------- #


@dataclass
class Case:
    id: str
    user: Union[str, list]                 # one user message, or a full messages list (history)
    checks: list
    tags: tuple = ()
    note: str = ""

    def messages(self) -> list:
        return [{"role": "user", "content": self.user}] if isinstance(self.user, str) else list(self.user)


@dataclass
class Variant:
    name: str
    system: str
    model: str = "claude-haiku-5-5"
    effort: str = "low"
    max_tokens: int = 1500
    params: dict = field(default_factory=dict)


class Segmented:
    """A system prompt as ordered, named segments, so interventions are one-liners."""

    def __init__(self, segments: Sequence[tuple[str, str]], sep: str = "\n\n"):
        self.segments = list(segments)
        self.sep = sep
        names = [n for n, _ in self.segments]
        if len(set(names)) != len(names):
            raise ValueError("segment names must be unique")

    def render(self) -> str:
        return self.sep.join(t for _, t in self.segments)

    def _copy(self, segs) -> "Segmented":
        return Segmented(segs, self.sep)

    def without(self, name: str) -> "Segmented":
        self._need(name)
        return self._copy([(n, t) for n, t in self.segments if n != name])

    def replace(self, name: str, text: str) -> "Segmented":
        self._need(name)
        return self._copy([(n, text if n == name else t) for n, t in self.segments])

    def move_to_end(self, name: str) -> "Segmented":
        self._need(name)
        return self._copy([s for s in self.segments if s[0] != name] + [s for s in self.segments if s[0] == name])

    def move_to_start(self, name: str) -> "Segmented":
        self._need(name)
        return self._copy([s for s in self.segments if s[0] == name] + [s for s in self.segments if s[0] != name])

    def add(self, name: str, text: str, after: Optional[str] = None) -> "Segmented":
        segs = list(self.segments)
        i = len(segs) if after is None else [n for n, _ in segs].index(after) + 1
        segs.insert(i, (name, text))
        return self._copy(segs)

    def _need(self, name: str) -> None:
        if name not in [n for n, _ in self.segments]:
            raise KeyError(name)


# --------------------------------------------------------------------------- #
# Runner
# --------------------------------------------------------------------------- #


def text_of(msg: Any) -> str:
    return "".join(getattr(b, "text", "") for b in msg.content if getattr(b, "type", "") == "text")


def shape(text: str) -> str:
    """Coarse output-shape signature. Many different shapes for one case = an underspecified format."""
    words = len(text.split())
    wb = "xs" if words < 40 else "s" if words < 120 else "m" if words < 250 else "l"
    head = "H" if re.search(r"(?m)^#{1,6} ", text) else ""
    bullets = len(re.findall(r"(?m)^\s*([-*•]|\d+[.)])\s", text))
    bb = "" if bullets == 0 else "b" if bullets <= 4 else "B"
    code = "C" if "```" in text else ""
    labels = "L" if len(re.findall(r"(?m)^[\W_]*[A-Z][\w ]{1,20}[\W_]*:", text)) >= 2 else ""
    return f"{wb}{head}{bb}{code}{labels}" or wb


@dataclass
class CaseResult:
    case: str
    n: int = 0
    passed: int = 0
    check_fails: Counter = field(default_factory=Counter)
    shapes: list = field(default_factory=list)
    samples: list = field(default_factory=list)
    errors: list = field(default_factory=list)

    @property
    def rate(self) -> float:
        return self.passed / self.n if self.n else 0.0

    @property
    def status(self) -> str:
        if self.n == 0:
            return "error"
        return "pass" if self.passed == self.n else "fail" if self.passed == 0 else "flaky"

    def to_dict(self) -> dict:
        return {"case": self.case, "n": self.n, "passed": self.passed, "check_fails": dict(self.check_fails),
                "shapes": self.shapes, "samples": self.samples, "errors": self.errors}

    @classmethod
    def from_dict(cls, d: dict) -> "CaseResult":
        return cls(d["case"], d["n"], d["passed"], Counter(d["check_fails"]), d["shapes"], d["samples"], d["errors"])


@dataclass
class SuiteResult:
    variant: str
    cases: dict
    cost: float = 0.0
    calls: int = 0

    @property
    def pass_rate(self) -> float:
        n = sum(c.n for c in self.cases.values())
        return sum(c.passed for c in self.cases.values()) / n if n else 0.0

    def table(self, show_shapes: bool = True) -> str:
        lines = [f"variant {self.variant!r}: {self.pass_rate:.0%} of runs pass | {self.calls} calls | ${self.cost:.4f}",
                 f"  {'case':<22} {'pass':>5} {'status':<6} {'shapes':<7} failing checks"]
        for c in self.cases.values():
            fails = ", ".join(f"{k} ({v})" for k, v in c.check_fails.most_common(3)) or "-"
            if c.errors:
                fails = f"ERROR {c.errors[0][:60]}"
            sh = str(len(set(c.shapes))) if show_shapes else ""
            lines.append(f"  {c.case:<22} {c.passed}/{c.n:<3} {c.status:<6} {sh:<7} {fails}")
        return "\n".join(lines)

    def to_json(self) -> str:
        return json.dumps({"variant": self.variant, "cost": self.cost, "calls": self.calls,
                           "cases": [c.to_dict() for c in self.cases.values()]}, indent=1)

    @classmethod
    def from_json(cls, s: str) -> "SuiteResult":
        d = json.loads(s)
        return cls(d["variant"], {c["case"]: CaseResult.from_dict(c) for c in d["cases"]}, d["cost"], d["calls"])


def run_suite(client: Any, variant: Variant, cases: Iterable[Case], *, n: int = 3, spend: Any = None,
              max_workers: int = 12, timeout_s: float = 300, keep_samples: int = 3) -> SuiteResult:
    """Run every case n times against one variant. Deterministic checks, all must pass for a run to pass."""
    cases = list(cases)
    res = {c.id: CaseResult(c.id) for c in cases}
    out = SuiteResult(variant.name, res)

    def one(c: Case):
        return c, client.messages.create(model=variant.model, max_tokens=variant.max_tokens, system=variant.system,
                                         output_config={"effort": variant.effort}, messages=c.messages(),
                                         **variant.params)

    with cf.ThreadPoolExecutor(max_workers) as ex:
        futs = {ex.submit(one, c): c for c in cases for _ in range(n)}
        for fut in cf.as_completed(futs, timeout=timeout_s):
            c = futs[fut]
            r = res[c.id]
            try:
                _, msg = fut.result()
            except Exception as e:                       # counted, not hidden
                r.errors.append(f"{type(e).__name__}: {str(e)[:160]}")
                continue
            out.calls += 1
            try:
                out.cost += price(UsageRecord.from_message(msg)).total
            except Exception:
                pass
            if spend is not None:
                spend.add(msg)
            t = text_of(msg)
            r.n += 1
            failed = [k.name for k in c.checks if not k(t)]
            if msg.stop_reason == "max_tokens":
                failed.append("stop_reason=max_tokens")
            r.passed += not failed
            r.check_fails.update(failed)
            r.shapes.append(shape(t))
            if len(r.samples) < keep_samples:
                r.samples.append(t)
    return out


# --------------------------------------------------------------------------- #
# Regression gate
# --------------------------------------------------------------------------- #


@dataclass
class Diff:
    case: str
    before: str
    after: str
    rate_before: float
    rate_after: float

    @property
    def verdict(self) -> str:
        if self.before == "missing":
            return "new"
        if self.after == "missing":
            return "removed"
        if self.rate_after < self.rate_before:
            return "REGRESSED"
        if self.rate_after > self.rate_before:
            return "improved" if self.after != "pass" else "fixed"
        return "same"


def compare(baseline: SuiteResult, candidate: SuiteResult) -> list:
    ids = list(dict.fromkeys(list(baseline.cases) + list(candidate.cases)))
    out = []
    for i in ids:
        b, c = baseline.cases.get(i), candidate.cases.get(i)
        out.append(Diff(i, b.status if b else "missing", c.status if c else "missing",
                        b.rate if b else 0.0, c.rate if c else 0.0))
    return out


def compare_table(diffs: list, baseline: str = "baseline", candidate: str = "candidate") -> str:
    lines = [f"  {'case':<22} {baseline[:12]:>12} -> {candidate[:12]:<12} verdict"]
    for d in diffs:
        lines.append(f"  {d.case:<22} {d.before + f' {d.rate_before:.0%}':>12} -> {d.after + f' {d.rate_after:.0%}':<12} {d.verdict}")
    return "\n".join(lines)


def gate(diffs: list, *, allow_regressions: int = 0, required: Iterable[str] = ()) -> tuple:
    """Ship only if regressions <= allow_regressions and every `required` case passes every run."""
    reg = [d.case for d in diffs if d.verdict == "REGRESSED"]
    req = set(required)
    missing = [d.case for d in diffs if d.case in req and d.after != "pass"]
    ok = len(reg) <= allow_regressions and not missing
    why = []
    if reg:
        why.append(f"regressed: {reg}")
    if missing:
        why.append(f"required cases not passing: {missing}")
    return ok, "; ".join(why) or "no regressions"


# --------------------------------------------------------------------------- #
# Isolation: the intervention matrix
# --------------------------------------------------------------------------- #


def isolate(client: Any, variants: Iterable[Variant], cases: Iterable[Case], *, n: int = 3,
            spend: Any = None, max_workers: int = 12) -> dict:
    """Run the same (failing) cases against several interventions. One change per variant."""
    cases = list(cases)
    return {v.name: run_suite(client, v, cases, n=n, spend=spend, max_workers=max_workers) for v in variants}


def isolate_table(results: dict) -> str:
    names = list(results)
    case_ids = list(next(iter(results.values())).cases)
    w = max(12, *(len(x) for x in names))
    lines = [f"  {'intervention':<{w}} " + " ".join(f"{c[:14]:>14}" for c in case_ids)]
    for v in names:
        cells = []
        for c in case_ids:
            r = results[v].cases[c]
            cells.append(f"{r.passed}/{r.n} {r.status[:5]}".rjust(14))
        lines.append(f"  {v:<{w}} " + " ".join(cells))
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Taxonomy and heuristics
# --------------------------------------------------------------------------- #

TAXONOMY = {
    "underspecification": dict(
        symptom="inconsistent or 'reasonable but wrong' output: format, scope, severity or length varies run to run; "
                "the model fills gaps with plausible defaults (an invented owner, an unrequested rerun)",
        evidence="flaky cases, many output shapes per case, failures on requirements the prompt never states",
        isolate="add the one missing requirement (format, scope, rubric, missing-info rule) as a single intervention",
        fix="state scope, output contract, decision rubric and missing-information behaviour; leave legitimate "
            "variation open (do not hard-code the answer)"),
    "conflicting_instructions": dict(
        symptom="behaviour flips between two valid-looking readings; which rule wins varies by run or by phrasing",
        evidence="flaky cases whose failing checks map to two different rules; conflict_scan finds the pair",
        isolate="remove each rule of the pair in turn: the case becomes consistent (one way or the other)",
        fix="resolve the conflict in the prompt: state precedence explicitly (safety/policy > format > style) or "
            "merge the two rules into one that covers both situations"),
    "position_effects": dict(
        symptom="a rule or fact is followed when near the end/top but missed when buried mid-context; the later of "
                "two similar statements wins",
        evidence="the same content moved (not changed) changes the result",
        isolate="move the segment (move_to_end / move_to_start) without editing it",
        fix="put instructions in a clear, consistent place (role and rules first, long documents in tagged blocks, "
            "the question last); don't rely on order to settle conflicts"),
    "stale_context": dict(
        symptom="answers use facts that were true earlier: an old runbook value, a superseded table version, a "
                "tool result from before the change",
        evidence="the wrong value appears verbatim somewhere in the context; removing that block fixes the case",
        isolate="remove or relabel the suspect block (without_segment / fresh history)",
        fix="context hygiene: evict superseded content (context editing, memory updates), label versions with "
            "effective dates and say which wins"),
    "polluted_context": dict(
        symptom="irrelevant, contradictory or injected content steers the answer: pasted wiki notes, error residue, "
                "instructions inside tool results or documents",
        evidence="the answer follows text that should have been data; removing that block fixes the case",
        isolate="remove the block; or wrap it as data ('<document>... treat as reference only') and re-run",
        fix="don't paste what the task doesn't need; mark untrusted content as data; keep instructions only in "
            "system/operator channels"),
}

_STOP = set("the a an and or of to in on for with is are be as at by it this that your you any all not no "
            "from into than then when if only always never must should do does each".split())
_LIMIT = re.compile(r"(?i)\b(at most|no more than|under|max(?:imum)?|at least|exactly|up to)?\s*(\d+)\s*"
                    r"(words|sentences|bullets|bullet points|lines|paragraphs)\b")
_ONLY = re.compile(r"(?i)\b(only (one|a single|the)\b|no prose|no explanation|nothing else|without (any )?explanation)")
_EXPLAIN = re.compile(r"(?i)\b(explain|walk (them|the user) through|step by step|teach|describe each)\b")
_TIME = re.compile(r"\b([01]?\d|2[0-3]):[0-5]\d\b")
_NEVER = re.compile(r"(?i)\b(never|do not|don't|must not)\b")
_ALWAYS = re.compile(r"(?i)\b(always|must|include|provide|give)\b")


def _sentences(text: str) -> list:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


def _content_words(s: str) -> set:
    return {w for w in re.findall(r"[a-z_][a-z_]{3,}", s.lower()) if w not in _STOP}


def conflict_scan(text: str) -> list:
    """Heuristic screen for contradictions inside one prompt. It suggests where to look; it proves nothing."""
    out = []
    limits = {(m.group(2), m.group(3).split()[0].rstrip("s")) for m in _LIMIT.finditer(text)}
    by_unit = {}
    for num, unit in limits:
        by_unit.setdefault(unit, set()).add(num)
    for unit, nums in by_unit.items():
        if len(nums) > 1:
            out.append(f"[length] different limits for {unit}s: {sorted(nums, key=int)}")
    only = [s for s in _sentences(text) if _ONLY.search(s)]
    expl = [s for s in _sentences(text) if _EXPLAIN.search(s)]
    if only and expl:
        out.append(f"[format] 'only/no prose' vs 'explain': {only[0][:70]!r} <> {expl[0][:70]!r}")
    sents = _sentences(text)
    nev = [s for s in sents if _NEVER.search(s)]
    alw = [s for s in sents if _ALWAYS.search(s) and not _NEVER.search(s)]
    for a in nev:
        for b in alw:
            shared = _content_words(a) & _content_words(b)
            if shared:
                out.append(f"[never/always] share {sorted(shared)[:4]}: {a[:60]!r} <> {b[:60]!r}")
    timed = [(s, set(_TIME.findall(s) and [m.group(0) for m in _TIME.finditer(s)])) for s in sents if _TIME.search(s)]
    for i in range(len(timed)):
        for j in range(i + 1, len(timed)):
            (s1, t1), (s2, t2) = timed[i], timed[j]
            shared = _content_words(s1) & _content_words(s2)
            if t1 != t2 and len(shared) >= 2:
                out.append(f"[value] {sorted(shared)[:4]} at {sorted(t1)} vs {sorted(t2)}: {s1[:50]!r} <> {s2[:50]!r}")
    return list(dict.fromkeys(out))


def triage(result: SuiteResult) -> list:
    """First-pass hints per non-passing case, from run statistics alone (step 2 of the workflow)."""
    hints = []
    for c in result.cases.values():
        if c.status == "pass":
            continue
        if c.status == "error":
            hints.append(f"{c.case}: errors, not a prompt failure yet: {c.errors[:1]}")
            continue
        shapes = len(set(c.shapes))
        top = ", ".join(k for k, _ in c.check_fails.most_common(2))
        if c.status == "flaky":
            h = "flaky -> underspecification or conflicting instructions (two readings compete)"
        else:
            h = "consistent fail -> a missing requirement, a rule that overrides it, or stale/polluted context"
        if shapes >= max(2, c.n - 1) and c.n >= 3:
            h += f"; {shapes} output shapes in {c.n} runs -> format underspecified"
        if "stop_reason=max_tokens" in c.check_fails:
            h += "; hit max_tokens: raise it before diagnosing the prompt"
        hints.append(f"{c.case}: {h} | failing: {top}")
    return hints


# --------------------------------------------------------------------------- #
# Self-test (offline, fake client)
# --------------------------------------------------------------------------- #


class _Blk:
    def __init__(self, t):
        self.type, self.text = "text", t


class _Msg:
    def __init__(self, t, stop="end_turn"):
        self.content = [_Blk(t)]
        self.model = "claude-haiku-5-5"
        self.stop_reason = stop
        self.usage = {"input_tokens": 100, "output_tokens": 20}


class _FakeClient:
    def __init__(self, fn):
        self.messages = self
        self._fn, self._i = fn, 0

    def create(self, **kw):
        self._i += 1
        return _Msg(self._fn(kw, self._i))


def self_test() -> str:
    # checks
    t = "Severity: P2\nOwner: unknown\nAction: quarantine the partition"
    assert field_in("Severity", ["p1", "p2"])(t) and not field_in("Severity", ["p3"])(t)
    assert field_in("Action", ["quarantine"])(t) and not field_in("Missing", ["x"])(t)
    assert field_in("Severity", ["p2"])("**Severity:** P2 (high)")
    assert prose_outside_code(3)("```sql\nselect 1 from a b c d e\n```\nok fine") is True
    assert sql_block()("```sql\nselect 1\n```") and not sql_block()("select 1")
    assert Check("boom", lambda s: 1 / 0)("x") is False                 # a crashing check fails, never raises

    # segmented
    s = Segmented([("role", "R"), ("rules", "U"), ("appendix", "A")])
    assert s.render() == "R\n\nU\n\nA" and s.without("appendix").render() == "R\n\nU"
    assert s.move_to_end("role").render().endswith("R") and s.move_to_start("appendix").render().startswith("A")
    assert s.replace("rules", "V").render() == "R\n\nV\n\nA" and s.add("x", "X", after="role").render() == "R\n\nX\n\nU\n\nA"
    try:
        s.without("nope")
        raise AssertionError("missing segment accepted")
    except KeyError:
        pass

    # runner: case a always passes, b flaky (odd calls), c always fails, d raises
    def fake(kw, i):
        u = kw["messages"][-1]["content"]
        if u == "d":
            raise RuntimeError("api down")
        return {"a": "Severity: P1", "b": "Severity: P1" if i % 2 else "sev one", "c": "nothing"}[u]

    cases = [Case(x, x, [field_in("Severity", ["p1"])]) for x in "abcd"]
    r = run_suite(_FakeClient(fake), Variant("v1", "S"), cases, n=4, max_workers=1)
    assert r.cases["a"].status == "pass" and r.cases["c"].status == "fail"
    assert r.cases["b"].status == "flaky" and r.cases["d"].status == "error" and len(r.cases["d"].errors) == 4
    assert r.calls == 12 and r.cost > 0
    back = SuiteResult.from_json(r.to_json())
    assert back.cases["b"].passed == r.cases["b"].passed and back.cases["c"].check_fails == r.cases["c"].check_fails

    # compare + gate
    r2 = run_suite(_FakeClient(lambda kw, i: "Severity: P1" if kw["messages"][-1]["content"] != "a" else "x"),
                   Variant("v2", "S"), cases[:3], n=2, max_workers=1)
    d = {x.case: x.verdict for x in compare(r, r2)}
    assert d == {"a": "REGRESSED", "b": "fixed", "c": "fixed", "d": "removed"}, d
    ok, why = gate(compare(r, r2))
    assert not ok and "a" in why
    ok, why = gate(compare(r, r2), allow_regressions=1, required=["b"])
    assert ok, why

    # heuristics
    p = ("Reply with only one SQL query, no prose. Explain each clause step by step. Keep answers under 50 words. "
         "Use at most 120 words. Never return customer email addresses. For the retention team, include customer email.")
    found = conflict_scan(p)
    kinds = {f.split("]")[0] + "]" for f in found}
    assert {"[length]", "[format]", "[never/always]"} <= kinds, found
    assert any("[value]" in f for f in conflict_scan("The restore window opens at 22:30 CET. Update: the restore window opens at 18:00 CET."))
    assert conflict_scan("Answer in at most 100 words. Use plain English.") == []
    hints = triage(r)
    assert any(h.startswith("b: flaky") for h in hints) and any(h.startswith("c: consistent") for h in hints)
    assert any(h.startswith("d: errors") for h in hints) and not any(h.startswith("a:") for h in hints)
    assert set(TAXONOMY) == {"underspecification", "conflicting_instructions", "position_effects",
                             "stale_context", "polluted_context"}
    return "OK"


if __name__ == "__main__":
    print("regression_runner self_test:", self_test())
