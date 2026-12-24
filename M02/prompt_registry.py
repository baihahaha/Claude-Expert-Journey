"""prompt_registry.py - M02.2 system prompts as versioned, linted, behaviour-tested artifacts.

* ``PromptTemplate`` / ``PromptRegistry``  immutable, semver'd templates with strict
                                           variable rendering, fingerprints and diffs.
* ``lint_system_prompt(text)``             heuristic findings: underspecification,
                                           over-constraint, hedges, cache hazards.
* ``Probe`` / ``run_probes``               behaviour tests: run representative user
                                           inputs N times, check each answer, report
                                           pass rate and consistency per probe.

Lint is a *screen* (cheap, static); probes are the evidence (live behaviour).
Diagnosis workflow and the failure taxonomy are expanded in M02.8.
"""
from __future__ import annotations

import concurrent.futures as cf
import difflib
import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

# --------------------------------------------------------------------------- #
# Templates and registry
# --------------------------------------------------------------------------- #

_VAR = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}")
_SEMVER = re.compile(r"^\d+\.\d+\.\d+$")
# variable names that usually carry per-request values: they don't belong in `system`
VOLATILE_HINTS = ("date", "time", "now", "today", "user", "request_id", "session", "uuid", "mode")


class TemplateError(ValueError):
    pass


@dataclass(frozen=True)
class PromptTemplate:
    name: str
    version: str
    text: str
    changelog: str = ""

    @property
    def variables(self) -> set[str]:
        return set(_VAR.findall(self.text))

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()[:12]

    def render(self, **values: Any) -> str:
        """Strict: every variable must be given, and nothing extra."""
        missing = self.variables - values.keys()
        extra = values.keys() - self.variables
        if missing or extra:
            raise TemplateError(f"{self.name}@{self.version}: missing={sorted(missing)} extra={sorted(extra)}")
        return _VAR.sub(lambda m: str(values[m.group(1)]), self.text)

    def volatile_variables(self) -> list[str]:
        return sorted(v for v in self.variables if any(h in v.lower() for h in VOLATILE_HINTS))


class PromptRegistry:
    """Versions are immutable: re-registering a version with different text is an error."""

    def __init__(self) -> None:
        self._t: dict[str, dict[str, PromptTemplate]] = {}

    def register(self, name: str, version: str, text: str, changelog: str = "") -> PromptTemplate:
        if not _SEMVER.match(version):
            raise TemplateError(f"version must be MAJOR.MINOR.PATCH, got {version!r}")
        versions = self._t.setdefault(name, {})
        if version in versions:
            if versions[version].text != text:
                raise TemplateError(f"{name}@{version} already registered with different text: bump the version")
            return versions[version]
        t = PromptTemplate(name, version, text, changelog)
        versions[version] = t
        return t

    def get(self, name: str, version: str = "latest") -> PromptTemplate:
        versions = self._t[name]
        if version == "latest":
            version = max(versions, key=lambda v: tuple(map(int, v.split("."))))
        return versions[version]

    def history(self, name: str) -> list[tuple[str, str, str]]:
        vs = sorted(self._t[name].values(), key=lambda t: tuple(map(int, t.version.split("."))))
        return [(t.version, t.fingerprint, t.changelog) for t in vs]

    def diff(self, name: str, a: str, b: str) -> str:
        ta, tb = self.get(name, a), self.get(name, b)
        return "".join(difflib.unified_diff(ta.text.splitlines(True), tb.text.splitlines(True),
                                            f"{name}@{a}", f"{name}@{b}"))

    def save(self, path: str | Path) -> None:
        data = {n: [vars(t) | {} for t in vs.values()] for n, vs in self._t.items()}
        Path(path).write_text(json.dumps(data, indent=1))

    @classmethod
    def load(cls, path: str | Path) -> "PromptRegistry":
        r = cls()
        for n, vs in json.loads(Path(path).read_text()).items():
            for t in vs:
                r.register(n, t["version"], t["text"], t.get("changelog", ""))
        return r


# --------------------------------------------------------------------------- #
# Lint (heuristic screen)
# --------------------------------------------------------------------------- #

@dataclass
class Finding:
    category: str        # underspecified | over_constrained | hedge | cache
    rule: str
    detail: str

    def __str__(self) -> str:
        return f"[{self.category}] {self.rule}: {self.detail}"


_PRESSURE = re.compile(r"\b(MUST|NEVER|ALWAYS|CRITICAL|IMPORTANT|ONLY)\b")
_PROHIBIT = re.compile(r"(?im)^\s*[-*\d.)]*\s*(never|do not|don't|avoid)\b")
_STEPS = re.compile(r"(?i)\bstep\s*\d+\s*[:.)]")
_HEDGE = re.compile(r"(?i)\b(try to|if possible|ideally|where possible)\b")
_VIRTUES = re.compile(r"(?i)\bbe (accurate|thorough|clear|helpful|concise|professional)\b")
_ANTIFORMAT = re.compile(r"(?i)\b(never|no|don't|do not) use (bullets?|bullet points|headers?|markdown|bold)\b")
_TOOL_DISCOURAGE = re.compile(r"(?i)(only use tools when (strictly )?necessary|minimi[sz]e tool (calls|use))")
_DATELIKE = re.compile(r"\b(20\d\d-\d\d-\d\d|\d{1,2}:\d\d(:\d\d)?)\b")
_VAGUE_LEN = re.compile(r"(?i)\b(short|brief|concise|detailed|long)\b")

_SCOPE = re.compile(r"(?i)\b(in scope|out of scope|outside (this|your|the) scope|only (help|answer|assist) with|not (help|assist) with|unrelated)\b")
_OOS_HANDLING = re.compile(r"(?i)(out of scope|outside|unrelated|not related).{0,160}\b(say|tell|explain|redirect|decline|point)")
_FORMAT = re.compile(r"(?i)\b(format|respond with|reply with|code block|```|json|bullet|table|words|sentences)\b")
_AMBIG = re.compile(r"(?i)\b(ambiguous|unclear|clarif|missing information|not enough information|assum)")
_BECAUSE = re.compile(r"(?i)\b(because|so that|since|otherwise)\b")


def lint_system_prompt(text: str) -> list[Finding]:
    f: list[Finding] = []
    words = len(text.split())

    # --- underspecification (missing dimensions)
    if words < 40:
        f.append(Finding("underspecified", "identity_stub",
                         f"only {words} words: a role line with no audience, scope, format or behaviour"))
    if not _SCOPE.search(text):
        f.append(Finding("underspecified", "no_scope", "no statement of what is in / out of scope"))
    elif not _OOS_HANDLING.search(text):
        f.append(Finding("underspecified", "no_out_of_scope_handling", "scope stated, but not what to do outside it"))
    if not _FORMAT.search(text):
        f.append(Finding("underspecified", "no_format", "no output format guidance"))
    if not _AMBIG.search(text):
        f.append(Finding("underspecified", "no_ambiguity_policy", "no rule for ambiguous or incomplete requests"))
    vague = _VAGUE_LEN.findall(text)
    if vague and not re.search(r"\b\d+\s*(words|sentences|lines|bullets)\b", text):
        f.append(Finding("underspecified", "vague_length", f"length words {sorted(set(w.lower() for w in vague))} without a measure"))

    # --- over-constraint
    caps = _PRESSURE.findall(text)
    if len(caps) >= 3:
        f.append(Finding("over_constrained", "pressure_language",
                         f"{len(caps)} capitalised absolutes ({', '.join(sorted(set(caps)))}): current models over-apply them"))
    prohib = _PROHIBIT.findall(text)
    if len(prohib) >= 4:
        f.append(Finding("over_constrained", "prohibition_cluster",
                         f"{len(prohib)} prohibition lines: describe the intended behaviour instead"))
    if len(_STEPS.findall(text)) >= 3:
        f.append(Finding("over_constrained", "step_choreography", "numbered procedure for a judgment task"))
    if _ANTIFORMAT.search(text):
        f.append(Finding("over_constrained", "anti_formatting_rule", "blanket formatting ban: say when formatting is wanted"))
    if _TOOL_DISCOURAGE.search(text):
        f.append(Finding("over_constrained", "tool_discouragement", "followed literally: model answers from memory instead of tools"))
    if (caps or prohib) and not _BECAUSE.search(text):
        f.append(Finding("over_constrained", "rules_without_reasons", "constraints carry no 'because': the model can't judge edge cases"))

    # --- hedges / padding
    for h in sorted(set(m.lower() for m in _HEDGE.findall(text))):
        f.append(Finding("hedge", "soft_requirement", f"'{h}' reads as optional: state requirements plainly"))
    v = _VIRTUES.findall(text)
    if v:
        f.append(Finding("hedge", "generic_virtues", f"'be {', be '.join(sorted(set(x.lower() for x in v)))}' adds no information"))

    # --- cache hazards
    if _DATELIKE.search(text):
        f.append(Finding("cache", "dynamic_content",
                         "date/time literal in system prompt: changes the cache prefix; send it as a mid-conversation system message"))
    return f


# --------------------------------------------------------------------------- #
# Behaviour probes
# --------------------------------------------------------------------------- #

Check = Callable[[str, Any], bool]       # (answer_text, message) -> passed?


@dataclass
class Probe:
    name: str
    user: str
    check: Check
    expectation: str                     # human-readable: what "pass" means


@dataclass
class ProbeResult:
    probe: str
    passed: int
    n: int
    samples: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def rate(self) -> float:
        return self.passed / self.n if self.n else 0.0

    @property
    def consistent(self) -> bool:
        """All runs agree (all pass or all fail)."""
        return self.passed in (0, self.n)


def _text(msg: Any) -> str:
    return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")


def run_probes(client: Any, system: str, probes: Iterable[Probe], *, model: str = "claude-haiku-5-5",
               effort: str = "low", n: int = 3, max_tokens: int = 2000, max_workers: int = 16,
               timeout_s: float = 240, **params: Any) -> dict[str, ProbeResult]:
    probes = list(probes)
    res = {p.name: ProbeResult(p.name, 0, 0) for p in probes}

    def one(p: Probe):
        msg = client.messages.create(model=model, max_tokens=max_tokens, system=system,
                                     output_config={"effort": effort},
                                     messages=[{"role": "user", "content": p.user}], **params)
        t = _text(msg)
        return p.name, p.check(t, msg), t

    with cf.ThreadPoolExecutor(max_workers) as ex:
        futs = {ex.submit(one, p): p for p in probes for _ in range(n)}
        for fut in cf.as_completed(futs, timeout=timeout_s):
            p = futs[fut]
            r = res[p.name]
            r.n += 1
            try:
                _, ok, t = fut.result()
                r.passed += bool(ok)
                r.samples.append(t)
            except Exception as e:
                r.errors.append(f"{type(e).__name__}: {str(e)[:120]}")
    return res


def probe_table(results_by_version: dict[str, dict[str, ProbeResult]]) -> str:
    versions = list(results_by_version)
    names = list(next(iter(results_by_version.values())))
    head = f"{'probe':<16}" + "".join(f"{v:>14}" for v in versions)
    rows = [head]
    for nme in names:
        cells = []
        for v in versions:
            r = results_by_version[v][nme]
            cells.append(f"{r.passed}/{r.n}{'' if r.consistent else ' ~'}")
        rows.append(f"{nme:<16}" + "".join(f"{c:>14}" for c in cells))
    totals = [sum(r.passed for r in results_by_version[v].values()) /
              max(1, sum(r.n for r in results_by_version[v].values())) for v in versions]
    rows.append(f"{'overall':<16}" + "".join(f"{t:>14.0%}" for t in totals))
    return "\n".join(rows) + "\n(~ = inconsistent across runs)"


# --------------------------------------------------------------------------- #
# self-test (offline)
# --------------------------------------------------------------------------- #

def self_test() -> str:
    import tempfile
    reg = PromptRegistry()
    reg.register("a", "1.0.0", "Hello {{name}}.", "first")
    reg.register("a", "1.1.0", "Hello {{name}}, from {{team}}.", "add team")
    assert reg.get("a").version == "1.1.0"
    assert reg.get("a", "1.0.0").render(name="x") == "Hello x."
    try:
        reg.get("a").render(name="x"); raise AssertionError
    except TemplateError as e:
        assert "team" in str(e)
    try:
        reg.register("a", "1.0.0", "changed"); raise AssertionError
    except TemplateError:
        pass
    assert "+Hello {{name}}, from {{team}}." in reg.diff("a", "1.0.0", "1.1.0")
    assert PromptTemplate("t", "1.0.0", "Today is {{current_date}}").volatile_variables() == ["current_date"]
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "r.json"; reg.save(p)
        assert PromptRegistry.load(p).history("a") == reg.history("a")

    rules = {x.rule for x in lint_system_prompt("You are a helpful assistant. Be accurate.")}
    assert {"identity_stub", "no_scope", "no_format", "no_ambiguity_policy", "generic_virtues"} <= rules
    rules = {x.rule for x in lint_system_prompt(
        "You MUST ALWAYS answer. NEVER explain.\n- Never ask\n- Never refuse\n- Do not use bullets\n- Avoid prose\n"
        "Only use tools when strictly necessary. Today is 2026-12-21.")}
    assert {"pressure_language", "prohibition_cluster", "anti_formatting_rule", "tool_discouragement",
            "rules_without_reasons", "dynamic_content"} <= rules, rules

    r = ProbeResult("p", 2, 3)
    assert not r.consistent and abs(r.rate - 2 / 3) < 1e-9
    return "prompt_registry self_test: OK"


if __name__ == "__main__":
    print(self_test())
