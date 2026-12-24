"""orchestration: coordinator / subagent (hub-and-spoke) research with provenance (M03.4).

    coordinator (code)
      │ plan: scope partition from data (disjoint + exhaustive check)          check_partition
      │ explicit context: one Brief per subagent (nothing is inherited)         Brief.render
      ├─► subagent × N in parallel  (ControlledLoop, least-privilege tools, scope-guard hook)
      │     └─ submit_findings: claims {metric, item, value, quote, source}     -> SubResult
      │ verify every claim against its source; dates set by code               verify_claim
      │ coverage from the trace, not from the self-report                       SubResult.read / missing
      │ dynamic second wave: retry subagents that failed for retryable reasons
      │ conflicts per (company, metric, item) across dated sources             find_conflicts
      │ synthesis from verified claims only (claim ids cited)                   synthesize
      │ independent reviewer + deterministic unsupported-number check          review / unsupported_numbers
      ▼ iterative refinement (≤ max_rounds)                                    OrchestrationResult

Failures do not raise: every subagent returns a SubResult with status complete | partial | failed,
structured errors (type, detail, retryable) and coverage annotations, so the coordinator can decide.
"""
from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from claudekit.tool_contract import ToolSpec
from claudekit.tool_exchange import ExchangePolicy, ToolFailure, ToolRegistry

try:
    from . import filing_tools, filings
    from .agent_loop import AgentLoop, AgentRun, Budget, StopReason
    from .controls import ControlledLoop, ToolCall, deny, stamp_provenance
except ImportError:
    import filing_tools
    import filings
    from agent_loop import AgentLoop, AgentRun, Budget, StopReason
    from controls import ControlledLoop, ToolCall, deny, stamp_provenance

MODEL = "claude-haiku-5-5"
SOURCE_TOOLS = ("get_section", "get_trading_update")


# --------------------------------------------------------------------------- #
# Explicit context: the brief is ALL a subagent knows
# --------------------------------------------------------------------------- #

@dataclass
class Brief:
    subagent: str
    company_id: str
    sections: list
    objective: str
    as_of: str = ""
    context: list = field(default_factory=list)        # facts the coordinator knows and the subagent needs
    constraints: list = field(default_factory=list)
    output: str = ("Call submit_findings exactly once. One claim per figure or disclosure, each with the exact "
                   "quote it comes from and its source. Then reply 'done'.")

    def render(self) -> str:
        parts = [f"Objective: {self.objective}",
                 f"Scope: company {self.company_id}; filing sections {', '.join(self.sections)}. Nothing else."]
        if self.as_of:
            parts.append(f"As of: {self.as_of}. Report the position as of this date.")
        if self.context:
            parts.append("Context:\n" + "\n".join(f"- {c}" for c in self.context))
        if self.constraints:
            parts.append("Constraints:\n" + "\n".join(f"- {c}" for c in self.constraints))
        parts.append(f"Output: {self.output}")
        return "\n\n".join(parts)


FULL_CONTEXT = ["The FY2025 annual reports cover the period ending 2025-12-31.",
                "Trading updates published after the annual report can supersede filing figures; "
                "get_trading_update returns the latest one with its date."]
FULL_CONSTRAINTS = ["Read every section in scope and check for a trading update.",
                    "Quote the source text exactly; do not round, convert or compute figures.",
                    "If a source cannot be read, say so in errors and set status partial or failed: never guess."]


def make_brief(company_id: str, sections: list, *, style: str = "full", as_of: str = "",
               objective: str = "Extract the liquidity, revenue and going-concern facts a credit committee needs.") -> Brief:
    """style='full': explicit context and constraints; style='thin': the one-liner many coordinators send."""
    if style == "thin":
        return Brief(f"sub-{company_id}", company_id, sections, f"Look into {company_id}.")
    return Brief(f"sub-{company_id}", company_id, sections, objective, as_of, list(FULL_CONTEXT), list(FULL_CONSTRAINTS))


def check_partition(briefs: list, universe: list) -> dict:
    """Scope partitions must be disjoint (no two subagents own the same company) and exhaustive."""
    owners: dict = {}
    for b in briefs:
        owners.setdefault(b.company_id, []).append(b.subagent)
    return {"overlap": {c: s for c, s in owners.items() if len(s) > 1},
            "missing": [c for c in universe if c not in owners],
            "outside": [c for c in owners if c not in universe]}


# --------------------------------------------------------------------------- #
# The subagent's output contract
# --------------------------------------------------------------------------- #

Metric = Literal["revenue", "segment_revenue", "cash", "borrowings", "facility_drawn", "facility_undrawn",
                 "covenant_headroom", "maturity", "going_concern", "other"]


class ClaimIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    metric: Metric = Field(description="What the claim is about. Use the same metric for the same fact in every source: "
                           "revenue = total revenue only; segment_revenue = one segment; covenant_headroom = any "
                           "covenant headroom figure; going_concern = an explicit going-concern statement.")
    item: str = Field("", description='For segment_revenue only: the segment name alone, e.g. "Generation". Otherwise "". '
                      'Never put source, date or status words here.')
    value: str = Field(description='Only the value, worded as in the quote, e.g. "$250m", "August 2029" or '
                       '"material uncertainty exists". No dates of the source, no commentary: the coordinator '
                       'records source dates itself.')
    quote: str = Field(description="The exact sentence from the source that states the value, copied verbatim.")
    source_kind: Literal["filing", "trading_update"] = Field(description="Which tool the quote came from.")
    section: Literal["revenue", "liquidity", "risk_factors", "outlook", ""] = Field(
        "", description='Filing section for source_kind "filing"; "" for trading updates.')


class SubmitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["complete", "partial", "failed"] = Field(description="complete only if every source in scope was read.")
    claims: list[ClaimIn] = Field(description="Every figure or disclosure found, one per claim.")
    coverage_notes: str = Field(description="Which sources were read and which could not be read, and why.")
    errors: list[str] = Field(default_factory=list, description="Each failure, e.g. 'get_section liquidity: unavailable'.")


SUBMIT = ToolSpec(
    "submit_findings",
    "Submit your findings to the coordinator: status, one claim per figure or disclosure with its verbatim quote "
    "and source, coverage notes and errors. Use this exactly once, after reading every source in your scope. Do not "
    "use it for intermediate notes: the coordinator reads only this submission.",
    SubmitIn)

SUB_SYSTEM = ("You are a research subagent for a credit team. You only know what your brief says and what your "
              "tools return. Stay inside your scope. Quote sources verbatim. Finish by calling submit_findings once.")


def _submit(args: SubmitIn):
    return "Submission recorded. Reply 'done'."


def research_registry() -> ToolRegistry:
    reg = filing_tools.build_research_registry(list_tool=False)
    reg.register(SUBMIT, _submit, timeout_s=5)
    return reg


def scope_guard(brief: Brief):
    """Pre-hook: a subagent may read only its own company and sections (least privilege, enforced in code)."""
    def hook(call: ToolCall, view: Any):
        if call.name not in SOURCE_TOOLS:
            return None
        cid = str(call.input.get("company_id", "")).upper()
        if cid != brief.company_id:
            return deny(f"{cid} is outside this subagent's scope ({brief.company_id})", hook="scope_guard")
        if call.name == "get_section" and call.input.get("section") not in brief.sections:
            return deny(f"section {call.input.get('section')} is outside scope {brief.sections}", hook="scope_guard")
        return None
    hook.hook_name = "scope_guard"
    return hook


def _source_label(call: ToolCall) -> str:
    cid = str(call.input.get("company_id", "")).upper()
    if call.name == "get_section":
        return f"FY2025 filing {cid}/{call.input.get('section')}, period end {filings.FILING_DATE}"
    u = filings.get_update(cid)
    return f"trading update {cid}, published {u['date']}" if u else f"trading update {cid}: none"


class Subagent(ControlledLoop):
    """ControlledLoop that also keeps failed tool calls (type, detail, retryable) for error propagation."""

    def _tool_round(self, st, msg):
        out = super()._tool_round(st, msg)
        if isinstance(out, tuple):
            for r in out[0]:
                if r.status in ("failed", "timeout", "rejected"):
                    text = str(r.content or r.reason)
                    st.extra.setdefault("failures", []).append(
                        {"tool": r.name, "input": r.input, "type": r.status, "detail": text[:200],
                         "retryable": r.status == "timeout" or bool(re.search(r"try again|temporar", text, re.I))})
        return out


# --------------------------------------------------------------------------- #
# Provenance: verified claims, coverage from the trace
# --------------------------------------------------------------------------- #

@dataclass
class Claim:
    id: str
    company_id: str
    metric: str
    item: str
    value: str
    quote: str
    source_kind: str
    section: str
    source_date: str              # set by code from the source, never by the model
    subagent: str


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("’", "'")).strip().lower()


def _numbers(s: str) -> list:
    return [n.replace(",", "") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", s)]


def verify_claim(company_id: str, c: dict, read: set) -> tuple:
    """(source_date, None) if the claim is supported, else (None, why). `read` = sources this subagent actually read."""
    key = (c["source_kind"], c.get("section", "") if c["source_kind"] == "filing" else "")
    if key not in read:
        return None, f"cites {key[0]}{'/' + key[1] if key[1] else ''}, which this subagent never read"
    src = filings.source_text(c["source_kind"], company_id, c.get("section", ""))
    if src is None:
        return None, "source does not exist"
    text, date = src
    if _norm(c["quote"]) not in _norm(text):
        return None, "quote not found in the source"
    missing = [n for n in _numbers(c["value"]) if n not in _numbers(c["quote"])]
    if missing:
        return None, f"value {c['value']!r} is not in the quote"
    return date, None


@dataclass
class SubResult:
    brief: Brief
    status: str                       # complete | partial | failed (decided by code)
    reported_status: str              # what the subagent said
    claims: list = field(default_factory=list)
    rejected: list = field(default_factory=list)       # [(claim dict, why)]
    read: list = field(default_factory=list)           # sources read, from the trace
    missing: list = field(default_factory=list)        # sources in scope never read
    errors: list = field(default_factory=list)         # [{type, detail, retryable, ...}]
    coverage_notes: str = ""
    attempt: int = 1
    cost: float = 0.0
    seconds: float = 0.0
    stop: str = ""
    run: Any = None

    @property
    def retryable(self) -> bool:
        return self.status != "complete" and any(e.get("retryable") for e in self.errors)

    def row(self) -> dict:
        return {"subagent": self.brief.subagent, "attempt": self.attempt, "status": self.status,
                "reported": self.reported_status, "claims": len(self.claims), "rejected": len(self.rejected),
                "read": ", ".join(self.read), "missing": ", ".join(self.missing) or "-",
                "errors": len(self.errors), "cost": round(self.cost, 4), "s": round(self.seconds, 1)}


def _read_from_trace(run: AgentRun, brief: Brief) -> set:
    read = set()
    for name, inp, status, _ in run.executed:
        if str(inp.get("company_id", "")).upper() != brief.company_id:
            continue
        if name == "get_section":
            read.add(("filing", inp["section"]))
        elif name == "get_trading_update":
            read.add(("trading_update", ""))
    return read


def collect(run: AgentRun, brief: Brief, *, attempt: int = 1, seconds: float = 0.0) -> SubResult:
    """Turn a finished subagent run into a SubResult. Status is decided from the trace, not the self-report."""
    read = _read_from_trace(run, brief)
    sub = [inp for name, inp, status, _ in run.executed if name == "submit_findings"]
    errors = list(run.state.extra.get("failures", [])) if run.state else []
    if run.stop is not StopReason.COMPLETED:
        errors.append({"type": run.stop.value, "detail": run.reason, "retryable": False})
    scope = [("filing", s) for s in brief.sections] + [("trading_update", "")]
    missing = [f"{k}/{s}" if s else k for k, s in scope if (k, s) not in read]
    res = SubResult(brief, "failed", "none", read=sorted(f"{k}/{s}" if s else k for k, s in read), missing=missing,
                    errors=errors, attempt=attempt, cost=run.cost, seconds=seconds, stop=run.stop.value, run=run)
    if not sub:
        res.errors.append({"type": "no_submission", "detail": "submit_findings was never called", "retryable": False})
        return res
    s = sub[-1]
    res.reported_status, res.coverage_notes = s.get("status", "?"), s.get("coverage_notes", "")
    for e in s.get("errors", []):
        res.errors.append({"type": "reported", "detail": e, "retryable": False})
    for i, c in enumerate(s.get("claims", []), 1):
        date, why = verify_claim(brief.company_id, c, read)
        if why:
            res.rejected.append((c, why))
        else:
            res.claims.append(Claim(f"{brief.company_id}-{attempt}.{i}", brief.company_id, c["metric"], c.get("item", ""),
                                    c["value"], c["quote"], c["source_kind"], c.get("section", ""), date, brief.subagent))
    # status = coverage of the scope (from the trace); rejected claims are audited separately, not hidden
    res.status = "complete" if not missing and run.stop is StopReason.COMPLETED else (
        "partial" if res.claims else "failed")
    return res


def run_subagent(client: Any, brief: Brief, *, ledger: Any = None, attempt: int = 1,
                 registry_factory: Optional[Callable[[Brief, int], ToolRegistry]] = None,
                 budget: Budget = Budget(max_turns=8, max_usd=0.05, max_wall_s=120, max_consecutive_errors=2),
                 model: str = MODEL) -> SubResult:
    """One subagent: fresh context (the brief only), least-privilege tools, never raises."""
    t0 = time.monotonic()
    reg = registry_factory(brief, attempt) if registry_factory else research_registry()
    loop = Subagent(client, reg, model=model, system=SUB_SYSTEM, budget=budget, ledger=ledger,
                    pattern=f"subagent:{brief.company_id}", pre_hooks=[scope_guard(brief)],
                    post_hooks=[stamp_provenance(_source_label, SOURCE_TOOLS)])
    try:
        run = loop.run(brief.render())
    except Exception as e:                                   # crash -> structured failure, not an exception upstream
        return SubResult(brief, "failed", "none", errors=[{"type": type(e).__name__, "detail": str(e)[:200],
                                                           "retryable": "timeout" in str(e).lower()}],
                         missing=["all"], attempt=attempt, seconds=time.monotonic() - t0)
    return collect(run, brief, attempt=attempt, seconds=time.monotonic() - t0)


# --------------------------------------------------------------------------- #
# Conflicts across dated sources
# --------------------------------------------------------------------------- #

@dataclass
class Conflict:
    company_id: str
    metric: str
    item: str
    versions: list                     # [(source_date, value, claim_id)] oldest first

    @property
    def current(self) -> tuple:
        return self.versions[-1]


def _key(c: Claim) -> tuple:
    """Conflict key. The item matters only for segments: elsewhere free-text labels drift between subagents."""
    item = re.sub(r"\(.*?\)|\b(segment|revenue|restated|the)\b|[^a-z]", "", c.item.lower())
    return (c.company_id, c.metric, item if c.metric == "segment_revenue" else "")


def _value_key(v: str) -> str:
    nums = _numbers(v)
    return " ".join(nums) if nums else _norm(v)


def find_conflicts(claims: list) -> list:
    """Same (company, metric, item) with different values from sources of different dates."""
    groups: dict = {}
    for c in claims:
        groups.setdefault(_key(c), []).append(c)
    out = []
    for (cid, metric, item), cs in groups.items():
        dates = {c.source_date for c in cs}
        values = {_value_key(c.value) for c in cs}
        if len(dates) > 1 and len(values) > 1:
            vs = sorted({(c.source_date, c.value, c.id) for c in cs})
            out.append(Conflict(cid, metric, item, vs))
    return out


# --------------------------------------------------------------------------- #
# Synthesis, independent review, refinement
# --------------------------------------------------------------------------- #

def evidence_pack(results: list, conflicts: list, as_of: str) -> str:
    claims = [c for r in results for c in r.claims]
    names = {r.brief.company_id: filings.company(r.brief.company_id)["name"] for r in results}
    lines = [f"As of {as_of}. Companies: " + "; ".join(f"{k} = {v}" for k, v in names.items()),
             "Verified claims (id | company | metric | item | value | source | date):"]
    lines += [f"{c.id} | {c.company_id} | {c.metric} | {c.item or '-'} | {c.value} | "
              f"{c.source_kind}{'/' + c.section if c.section else ''} | {c.source_date}" for c in claims]
    lines.append("\nConflicts (the newest source is current; older values are superseded):")
    lines += [f"{k.company_id} {k.metric} {k.item or ''}: " + " -> ".join(f"{v} ({d}, {i})" for d, v, i in k.versions)
              for k in conflicts] or ["none"]
    lines.append("\nCoverage gaps (state these; do not fill them):")
    gaps = [f"{r.brief.company_id}: status {r.status}; not read: {', '.join(r.missing) or '-'}; "
            f"errors: {'; '.join(e['type'] + ' ' + e['detail'][:80] for e in r.errors) or '-'}"
            for r in results if r.status != "complete"]
    lines += gaps or ["none"]
    return "\n".join(lines)


SYNTH_SYSTEM = ("You write credit committee notes from an evidence pack. Use only the verified claims; cite claim "
                "ids in square brackets after each figure. Where a conflict exists, give the current value with its "
                "date and mention the superseded one. State every coverage gap. One short paragraph per company, at most 90 "
                "words each; no tables.")

REVIEW_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["verdict", "issues"],
    "properties": {
        "verdict": {"type": "string", "enum": ["pass", "revise"]},
        "issues": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["type", "company_id", "detail"],
            "properties": {"type": {"type": "string", "enum": ["unsupported", "stale", "conflict_hidden",
                                                               "gap_hidden", "missing_company", "other"]},
                           "company_id": {"type": "string"}, "detail": {"type": "string"}}}}}}

REVIEW_SYSTEM = ("You are an independent reviewer. You did not write this note. Check it ONLY against the evidence "
                 "pack: every figure must match a verified claim; superseded values must not be presented as current; "
                 "every conflict and coverage gap must be stated; every company in the pack must appear. Report only "
                 "real problems; verdict pass if there are none.")


def _call(client, ledger, pattern, label, **req):
    t0 = time.monotonic()
    m = client.messages.create(**req)
    if ledger is not None:
        ledger.record(m, pattern=pattern, label=label, latency_s=time.monotonic() - t0)
    return m


def _text(m) -> str:
    return "".join(getattr(b, "text", "") for b in m.content if getattr(b, "type", "") == "text")


def synthesize(client, pack: str, question: str, *, ledger=None, feedback: str = "", previous: str = "",
               model: str = MODEL, max_tokens: int = 8000) -> str:
    prompt = f"Question: {question}\n\nEvidence pack:\n{pack}"
    if feedback:
        prompt += f"\n\nYour previous draft:\n{previous}\n\nReviewer findings to fix:\n{feedback}\n\nWrite the corrected note."
    m = _call(client, ledger, "orchestrator", "synthesis" + (" (revise)" if feedback else ""), model=model,
              max_tokens=max_tokens, system=SYNTH_SYSTEM, output_config={"effort": "low"},
              messages=[{"role": "user", "content": prompt}])
    if m.stop_reason == "max_tokens":
        return _text(m) + "\n\n[TRUNCATED: synthesis hit max_tokens]"
    return _text(m)


_FIG = re.compile(r"\$\s?\d[\d,]*(?:\.\d+)?\s?(?:m|bn|million|billion)?\b|\b\d+(?:\.\d+)?x\b", re.I)


def unsupported_numbers(report: str, claims: list) -> list:
    """Deterministic check: money / multiple figures in the report that appear in no verified claim."""
    known = {n for c in claims for n in _numbers(c.value) + _numbers(c.quote)}
    return sorted({f.strip() for f in _FIG.findall(report) if any(n not in known for n in _numbers(f))})


def review(client, report: str, pack: str, claims: list, *, ledger=None, model: str = MODEL) -> dict:
    """Independent reviewer instance (fresh context: the note + the evidence pack) + deterministic checks."""
    m = _call(client, ledger, "orchestrator", "review", model=model, max_tokens=1200, system=REVIEW_SYSTEM,
              output_config={"effort": "low", "format": {"type": "json_schema", "schema": REVIEW_SCHEMA}},
              messages=[{"role": "user", "content": f"Evidence pack:\n{pack}\n\nNote to review:\n{report}"}])
    try:
        out = json.loads(_text(m))
    except json.JSONDecodeError:
        out = {"verdict": "revise", "issues": [{"type": "other", "company_id": "", "detail": "unparseable review"}]}
    if "[TRUNCATED" in report:
        out["issues"].append({"type": "other", "company_id": "", "detail": "the note is truncated", "by": "code"})
        out["verdict"] = "revise"
    bad = unsupported_numbers(report, claims)
    if bad:
        out["issues"].append({"type": "unsupported", "company_id": "", "detail": f"figures not in any verified claim: {bad}",
                              "by": "code"})
        out["verdict"] = "revise"
    return out


# --------------------------------------------------------------------------- #
# The coordinator
# --------------------------------------------------------------------------- #

@dataclass
class OrchestrationResult:
    question: str
    briefs: list
    partition: dict
    results: list                     # final SubResult per subagent (after retries)
    attempts: list                    # every SubResult, every wave
    conflicts: list
    drafts: list
    reviews: list
    trace: list                       # observability: one event per coordinator decision
    seconds: float = 0.0

    @property
    def report(self) -> str:
        return self.drafts[-1] if self.drafts else ""

    @property
    def claims(self) -> list:
        return [c for r in self.results for c in r.claims]

    @property
    def coverage(self) -> dict:
        return {r.brief.company_id: r.status for r in self.results}


def orchestrate_research(client: Any, question: str, *, ledger: Any = None, sector: str = "",
                         sections: tuple = ("revenue", "liquidity", "risk_factors"), as_of: str = "",
                         brief_style: str = "full", registry_factory: Optional[Callable] = None,
                         max_workers: int = 6, retry: bool = True, max_rounds: int = 2,
                         model: str = MODEL) -> OrchestrationResult:
    t0 = time.monotonic()
    trace: list = []

    def ev(event: str, **kw):
        trace.append({"t": round(time.monotonic() - t0, 2), "event": event, **kw})

    universe = [c["id"] for c in filings.list_companies(sector or None)]          # plan from data, at run time
    briefs = [make_brief(cid, list(sections), style=brief_style, as_of=as_of) for cid in universe]
    part = check_partition(briefs, universe)
    ev("plan", subagents=len(briefs), partition=part)

    def wave(bs: list, attempt: int) -> list:
        for b in bs:
            ev("spawn", subagent=b.subagent, attempt=attempt)
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            out = list(pool.map(lambda b: run_subagent(client, b, ledger=ledger, attempt=attempt,
                                                       registry_factory=registry_factory, model=model), bs))
        for r in out:
            ev("result", **{k: v for k, v in r.row().items() if k in ("subagent", "attempt", "status", "reported",
                                                                       "claims", "rejected", "missing", "errors")})
        return out

    attempts = wave(briefs, 1)
    final = {r.brief.company_id: r for r in attempts}
    if retry:
        again = [r.brief for r in final.values() if r.retryable]                # dynamic: decided by the results
        if again:
            ev("retry_wave", subagents=[b.subagent for b in again])
            for r in wave(again, 2):
                attempts.append(r)
                if r.status != "failed" or final[r.brief.company_id].status == "failed":
                    final[r.brief.company_id] = r
    results = [final[c] for c in universe]
    claims = [c for r in results for c in r.claims]
    conflicts = find_conflicts(claims)
    ev("conflicts", n=len(conflicts), keys=[f"{k.company_id}/{k.metric}/{k.item}" for k in conflicts])

    pack = evidence_pack(results, conflicts, as_of or "the latest sources")
    drafts, reviews = [synthesize(client, pack, question, ledger=ledger, model=model)], []
    ev("synthesis", round=1)
    for rnd in range(1, max_rounds + 1):
        rv = review(client, drafts[-1], pack, claims, ledger=ledger, model=model)
        reviews.append(rv)
        ev("review", round=rnd, verdict=rv["verdict"], issues=len(rv["issues"]))
        if rv["verdict"] == "pass" or rnd == max_rounds:
            break
        fb = "\n".join(f"- [{i['type']}] {i.get('company_id', '')}: {i['detail']}" for i in rv["issues"])
        drafts.append(synthesize(client, pack, question, ledger=ledger, feedback=fb, previous=drafts[-1], model=model))
        ev("synthesis", round=rnd + 1)
    return OrchestrationResult(question, briefs, part, results, attempts, conflicts, drafts, reviews, trace,
                               time.monotonic() - t0)


# --------------------------------------------------------------------------- #
# Single-agent baseline and fault injection
# --------------------------------------------------------------------------- #

def single_agent(client: Any, question: str, *, ledger: Any = None, model: str = MODEL,
                 budget: Budget = Budget(max_turns=14, max_usd=0.15, max_wall_s=240, max_tool_calls=60)) -> AgentRun:
    """Baseline: one loop, all tools, one context. Same model and tools as the subagents, 24 calls per turn."""
    return AgentLoop(client, filing_tools.build_research_registry(), model=model, budget=budget, ledger=ledger,
                     pattern="single_agent", max_tokens=4000, policy=ExchangePolicy(max_calls=24),
                     system="You are a credit research assistant. Use the tools; cite the source and date of each figure.").run(question)


def flaky_registry(fail: dict) -> Callable[[Brief, int], ToolRegistry]:
    """Fault injection: fail = {company_id: n} -> get_section is 'unavailable' for that company on attempts <= n."""
    def factory(brief: Brief, attempt: int) -> ToolRegistry:
        reg = ToolRegistry()

        def section(args):
            if attempt <= fail.get(args.company_id.upper(), 0):
                raise ToolFailure("The filings store is temporarily unavailable. Try again later.",
                                  kind="unavailable", retryable=True)
            return filing_tools._section(args)
        reg.register(filing_tools.GET_SECTION, section, timeout_s=5)
        reg.register(filing_tools.GET_UPDATE, filing_tools._update, timeout_s=5)
        reg.register(SUBMIT, _submit, timeout_s=5)
        return reg
    return factory


def trace_table(trace: list) -> str:
    return "\n".join(f"{e['t']:>6.2f}s  {e['event']:<11} " +
                     json.dumps({k: v for k, v in e.items() if k not in ("t", "event")}, default=str)[:150] for e in trace)
