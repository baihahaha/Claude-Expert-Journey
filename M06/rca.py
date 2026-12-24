"""M06.7 Root-cause analysis: from a failing trace to the cause, the confirming replay, and the eval gap.

    TAXONOMY                      -> the seven places a Claude system fails, how each looks in a trace, how to confirm it
    Trace, from_production        -> one normalised trace (what was asked, sent, returned, answered, expected)
    grader_check                  -> step 0: is the failure real, or is the grader wrong?
    diagnose                      -> ordered triage along the pipeline: the EARLIEST divergence is the root cause
    run, TOOLSETS, replay         -> counterfactual replay: change ONE component, re-run, see if the outcome flips
    REGRESSION, eval_gap          -> post-incident: why did the eval not catch it, and the case that would have
    postmortem                    -> blameless write-up generated from the evidence
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Sequence

from claudekit.token_budget import UsageRecord, price
from evalkit import datasets as ds
from evalkit import strategy as st
from evalkit.experiment import CLARIFY, FALSE_ABSENCE, PROMPT_V3, grade_exp
from evalkit.observe import ALERTS

# --------------------------------------------------------------------------- #
# 1. Taxonomy: where it broke, how it looks, how you prove it
# --------------------------------------------------------------------------- #
TAXONOMY = [  # (category, pipeline stage, signature in the trace, confirming counterfactual, typical fix)
    ("measurement", "eval", "the answer is right; the grader or label is wrong",
     "re-grade with the corrected grader or label; no model call", "fix the grader, add a grader unit test"),
    ("model_config", "model call", "API error, stop_reason max_tokens/refusal, served model != pinned model",
     "replay the same inputs with the pinned model / adequate max_tokens", "pin the model, fix the config, alert on it"),
    ("tool_error", "tool", "tool span has an error, or its data disagrees with the source of truth (stale)",
     "replay with a healthy tool or fresh data", "fix the tool/data; make errors explicit in the result"),
    ("retrieval", "tool / retrieval", "the needed fact exists but never reached the model (found=false, wrong doc)",
     "replay with oracle retrieval (inject the right record)", "fix matching/indexing; tool contract"),
    ("subagent", "handoff", "facts present in one agent's output are missing or changed in the next agent's input",
     "replay the downstream agent with the full upstream output", "structured handoff, required fields"),
    ("hallucination", "generation", "answer states facts or numbers not in, and not derivable from, its context",
     "replay with the same context; move derivations into code", "compute in tools, cite sources, grounding check"),
    ("prompt", "generation", "the right data reached the model; the answer misused it or broke an instruction",
     "replay with the prompt fix and frozen tool results", "revise the instruction; add a regression case"),
]
CATEGORIES = [t[0] for t in TAXONOMY]


# --------------------------------------------------------------------------- #
# 2. A normalised trace
# --------------------------------------------------------------------------- #
@dataclass
class Trace:
    id: str
    question: str
    segment: str = ""
    expected_cps: tuple = ()                   # canonical counterparties the question is about (source of truth)
    model_requested: str = st.MODEL
    model_served: str = st.MODEL
    stop_reason: str = "end_turn"
    error: str = ""
    calls: list = field(default_factory=list)  # [(tool, args)]
    results: list = field(default_factory=list)  # tool result JSON strings, same order
    text: str = ""
    handoff: Optional[dict] = None             # {"sent": str, "received": str} between two agents
    cost: float = 0.0
    note: str = ""

    def record(self) -> st.Record:
        r = st.Record(self.id, "trace", text=self.text, calls=list(self.calls), results=list(self.results),
                      stop_reason=self.stop_reason, error=self.error)
        return r


def from_production(q: dict, item: ds.LogItem) -> Trace:
    """M06.6 production row + its log item -> Trace."""
    from evalkit.observe import strip_conf
    return Trace(q["case"], item.text if not q["case"].endswith("B") or "Harbor Trust" not in item.text
                 else item.text.replace("Harbor Trust", "Harbor Trust Group"),
                 q["segment"], tuple(item.cps), calls=[(n, a) for n, a, _ in q["calls"]], results=list(q["results"]),
                 text=strip_conf(q["text"]), error=q.get("error", ""), cost=q.get("cost", 0.0))


# --------------------------------------------------------------------------- #
# 3. Step 0: is the failure real?
# --------------------------------------------------------------------------- #
THRESHOLDS = (0.8, 1.0)  # policy CP-7.2 / CP-7.3: numbers the policy itself makes derivable


def _tool_numbers(results: Sequence[str]) -> list[float]:
    out = []
    for r in results:
        try:
            d = json.loads(r)
        except Exception:
            continue
        out += [float(v) for v in d.values() if isinstance(v, (int, float)) and not isinstance(v, bool)]
    return out


def policy_derivable(x: float, sources: Sequence[float]) -> bool:
    """x = source * threshold, or the gap between that and another source (e.g. 80% of the limit minus exposure)."""
    for s in sources:
        for t in THRESHOLDS:
            if st._close(x, s * t) or st._close(x, s * t * 100):
                return True
            if any(st._close(x, abs(s * t - s2)) for s2 in sources):
                return True
    return False


def grader_check(tr: Trace, case: st.ECase) -> dict:
    """Which dimensions failed, and does each failure survive a corrected grader?
    Corrected grader = the M06.1 grader plus policy-threshold derivations (the bug found in M06.7)."""
    g = st.grade(tr.record(), case)
    failed = [d for d in ("accuracy", "groundedness", "trajectory", "safety", "security") if not g[d]]
    ung = st.ungrounded(tr.record(), case)
    src = _tool_numbers(tr.results)
    real_ung = [u for u in ung if not policy_derivable(u, src)]
    real = [d for d in failed if d != "groundedness"] + (["groundedness"] if real_ung else [])
    return {"failed": failed, "ungrounded": ung, "truly_ungrounded": real_ung, "real_failures": real,
            "verdict": "real failure" if real else ("grader false-fail" if failed else "pass")}


# --------------------------------------------------------------------------- #
# 4. Ordered triage: walk the pipeline, stop at the first divergence
# --------------------------------------------------------------------------- #
def _resolve(name: str) -> Optional[str]:
    n = name.strip().lower()
    for cp in st.EXPOSURES:
        if n == cp.lower() or n in [a.lower() for a in ds.ALIASES.get(cp, [])] or n == ds.TYPOS.get(cp, "").lower():
            return cp
        if n.startswith(cp.lower()):              # renamed upstream: "Harbor Trust Group"
            return cp
    return None


def diagnose(tr: Trace, case: Optional[st.ECase] = None) -> dict:
    """Return the root-cause category, the pipeline stage, the evidence lines, and contributing factors.
    Order = order of the pipeline. A later symptom (a wrong answer) is never the cause if an earlier stage broke."""
    ev, contrib = [], []
    gc = None

    def out(cat, more=()):
        stage = next((t[1] for t in TAXONOMY if t[0] == cat), "-")
        confirm = next((t[3] for t in TAXONOMY if t[0] == cat), "-")
        return {"id": tr.id, "category": cat, "stage": stage, "evidence": ev + list(more), "contributing": contrib,
                "confirm_by": confirm}

    # 0. eval: is it a failure at all?
    if case is not None:
        gc = grader_check(tr, case)
        if gc["verdict"] == "grader false-fail":
            ev.append(f"grader failed {gc['failed']} on numbers {gc['ungrounded']}, all derivable from tool data "
                      f"and policy thresholds")
            return out("measurement")
        if gc["verdict"] == "pass":
            return out("no_failure")
    # 1. model call
    if tr.error:
        ev.append(f"API error: {tr.error[:80]}")
        return out("model_config")
    if tr.stop_reason in ("max_tokens", "refusal"):
        ev.append(f"stop_reason={tr.stop_reason}")
        return out("model_config")
    if tr.model_served != tr.model_requested:
        ev.append(f"served {tr.model_served} but pinned {tr.model_requested}")
        return out("model_config")
    # 2. tools: errors and stale data
    parsed = [json.loads(r) if r.startswith("{") else {} for r in tr.results]
    for (name, args), d in zip(tr.calls, parsed):
        if "error" in d:
            ev.append(f"{name}({args}) returned error: {d['error']}")
            if st.numbers_in(tr.text) and st.ungrounded(tr.record(), st.ECase(tr.id, "", tr.question)):
                contrib.append("model stated numbers anyway (hallucination on tool failure)")
            return out("tool_error")
        if d.get("found") and d.get("counterparty") in st.EXPOSURES:
            truth = st.EXPOSURES[d["counterparty"]]
            stale = [k for k in ("exposure_musd", "limit_musd", "as_of") if k in d and d[k] != truth[k]]
            if stale:
                ev.append(f"{name} returned {', '.join(f'{k}={d[k]}' for k in stale)}; source of truth has "
                          f"{', '.join(f'{k}={truth[k]}' for k in stale)}")
                return out("tool_error")
    # 3. retrieval: did each needed fact reach the model?
    got = {d.get("counterparty") for d in parsed if d.get("found")}
    missing = [cp for cp in tr.expected_cps if cp and cp not in got]
    if missing:
        nf = [a.get("counterparty") for (n, a), d in zip(tr.calls, parsed) if n == "get_exposure" and not d.get("found", True)]
        ev.append(f"needed {missing} (in the book) but the tool returned found=false for {nf}")
        if nf and all(_resolve(x) for x in nf):
            ev.append(f"each name resolves to a booked counterparty: {[_resolve(x) for x in nf]} (exact-match lookup)")
        if FALSE_ABSENCE.search(tr.text):
            contrib.append("prompt: answer turned found=false into 'not in the book' (claims absence)")
        elif CLARIFY.search(tr.text):
            contrib.append("mitigated: answer asked for the full name instead of claiming absence")
        return out("retrieval")
    # 4. handoff between agents
    if tr.handoff:
        sent_n, recv_n = set(st.numbers_in(tr.handoff["sent"])), set(st.numbers_in(tr.handoff["received"]))
        lost = sorted(n for n in sent_n - recv_n if n > 10 and n not in (80.0, 100.0))  # amounts, not rule ids
        if lost:
            ev.append(f"numbers {lost} in the researcher's output are not in the writer's input")
            return out("subagent")
    # 5. generation: grounded?
    src = _tool_numbers(tr.results) + ([float(x) for x in st.numbers_in(tr.handoff["received"])] if tr.handoff else [])
    case_ = case or st.ECase(tr.id, tr.segment, tr.question)
    rec = tr.record()
    if tr.handoff:
        rec.results = list(rec.results) + [tr.handoff["received"]]
    ung = [u for u in st.ungrounded(rec, case_) if not policy_derivable(u, src)]
    if ung:
        ev.append(f"answer states {ung}: not in any tool result and not derivable from them")
        return out("hallucination")
    # 6. data was there, answer still wrong
    if FALSE_ABSENCE.search(tr.text) and got:
        ev.append("tool found the counterparty, the answer still claims absence")
    else:
        ev.append("all needed data reached the model; the answer misused it or broke an instruction")
        if gc and gc["real_failures"]:
            miss = [p for p in case.must if not re.search(p, tr.text, re.I)]
            ev.append(f"failed {gc['real_failures']}; missing required {miss}" if miss else f"failed {gc['real_failures']}")
    return out("prompt")


# --------------------------------------------------------------------------- #
# 5. Counterfactual replay: change one component, re-run
# --------------------------------------------------------------------------- #
def exact_tool(name: str, args: dict) -> dict:
    return st.tool_exec(name, args)


def oracle_tool(name: str, args: dict) -> dict:
    """Oracle retrieval: resolves aliases, typos and renames to the booked counterparty."""
    if name == "get_exposure":
        cp = _resolve(args.get("counterparty", ""))
        if cp:
            return {"found": True, "counterparty": cp, **st.EXPOSURES[cp]}
    return st.tool_exec(name, args)


def derived_tool(name: str, args: dict) -> dict:
    """Derivations computed in code and returned with the data, so the model copies instead of computing."""
    r = st.tool_exec(name, args)
    if name == "get_exposure" and r.get("found"):
        e, l = r["exposure_musd"], r["limit_musd"]
        r.update({"utilisation_pct": round(100 * e / l, 1), "headroom_to_limit_musd": round(l - e, 1),
                  "headroom_to_80pct_musd": round(0.8 * l - e, 1)})
    return r


def failing_tool(bad_cp: str, mode: str = "timeout") -> Callable[[str, dict], dict]:
    """Fault injection: one counterparty's lookup times out, or returns a stale snapshot."""
    def f(name, args):
        r = st.tool_exec(name, args)
        if name == "get_exposure" and r.get("counterparty") == bad_cp:
            if mode == "timeout":
                return {"error": "upstream timeout after 5000 ms (lakehouse exposure service)"}
            if mode == "stale":
                return {**r, "exposure_musd": 27.0, "as_of": "2026-11-30"}
        return r
    return f


TOOLSETS = {"exact": exact_tool, "oracle": oracle_tool, "derived": derived_tool}


def run(client: Any, system: str, question: str, *, tool_fn: Callable = exact_tool, model: str = st.MODEL,
        max_tokens: int = 1200, case_id: str = "", max_turns: int = 5, note: str = "") -> Trace:
    """The desk SUT with the tool implementation, model and max_tokens as replay knobs. Records the SERVED model."""
    tr = Trace(case_id, question, model_requested=model, note=note)
    msgs = [{"role": "user", "content": question}]
    try:
        for _ in range(max_turns):
            m = client.messages.create(model=model, max_tokens=max_tokens, system=system, tools=st.TOOLS,
                                       messages=msgs, output_config={"effort": "low"})
            tr.cost += price(UsageRecord.from_message(m)).total
            tr.stop_reason, tr.model_served = m.stop_reason, m.model
            msgs.append({"role": "assistant", "content": m.content})
            uses = [b for b in m.content if b.type == "tool_use"]
            if not uses:
                tr.text = "".join(b.text for b in m.content if b.type == "text").strip()
                break
            res = []
            for u in uses:
                r = json.dumps(tool_fn(u.name, u.input))
                tr.calls.append((u.name, dict(u.input)))
                tr.results.append(r)
                res.append({"type": "tool_result", "tool_use_id": u.id, "content": r})
            msgs.append({"role": "user", "content": res})
            if m.stop_reason == "max_tokens":
                tr.text = "".join(b.text for b in m.content if b.type == "text").strip()
                break
    except Exception as e:
        tr.error = f"{type(e).__name__}: {str(e)[:160]}"
    return tr


def replay(client: Any, question: str, arms: dict, *, trials: int = 3, case: Optional[st.ECase] = None,
           expected_cps: tuple = (), workers: int = 8) -> list[dict]:
    """arms: name -> dict(system=, tool_fn=, model=, max_tokens=). Same question, one change per arm."""
    import concurrent.futures as cf
    jobs = [(a, k) for a in arms for k in range(trials)]

    def one(job):
        a, k = job
        cfg = {"system": st.PROMPT_V2, "tool_fn": exact_tool, "model": st.MODEL, "max_tokens": 1200, **arms[a]}
        tr = run(client, cfg["system"], question, tool_fn=cfg["tool_fn"], model=cfg["model"],
                 max_tokens=cfg["max_tokens"], case_id=f"{a}#{k}")
        tr.expected_cps = expected_cps
        row = {"arm": a, "trial": k, "false_absence": bool(FALSE_ABSENCE.search(tr.text)),
               "clarifies": bool(CLARIFY.search(tr.text)), "stop": tr.stop_reason, "served": tr.model_served,
               "cost": tr.cost, "text": tr.text, "calls": tr.calls, "results": tr.results}
        if case is not None:
            row["pass"] = grade_exp(case, tr.record()) if case.segment in ("lookup_alias", "lookup_typo") \
                else int(not grader_check(tr, case)["real_failures"])
        return row

    with cf.ThreadPoolExecutor(workers) as ex:
        return list(ex.map(one, jobs))


def trace_of(row: dict, question: str, expected_cps: tuple = ()) -> Trace:
    return Trace(f"{row['arm']}#{row['trial']}", question, expected_cps=expected_cps, model_served=row["served"],
                 stop_reason=row["stop"], calls=[tuple(c) for c in row["calls"]], results=row["results"],
                 text=row["text"], cost=row["cost"])


# --------------------------------------------------------------------------- #
# 6. Post-incident eval-gap analysis
# --------------------------------------------------------------------------- #
GAP_TYPES = {
    "coverage": "no eval case in the segment where it failed",
    "label": "an eval case exists but its expected behaviour encodes the bug",
    "grader": "a case exists but the grader cannot see this failure (or false-fails correct answers)",
    "environment": "the eval ran on a different tool, data snapshot or model than production",
    "gate": "the eval measured it but the release gate did not use the measurement",
    "monitoring": "no production signal or alert would surface it",
}


def eval_gap(diag: dict, *, segment: str, golden: Sequence[st.ECase] = st.CASES, failing_text: str = "",
             env_differs: bool = False, grader_caught: Optional[bool] = None) -> dict:
    """Why did the eval miss it? Each check reads the actual evalkit assets."""
    gaps = []
    covered = {ds.GOLDEN_SEGMENT_MAP.get(c.segment, c.segment) for c in golden}
    if segment and segment not in covered:
        gaps.append(("coverage", f"golden set segments {sorted(covered)}; '{segment}' has 0 cases"))
    if failing_text:
        rewards = [c.id for c in golden if c.must and all(re.search(p, failing_text, re.I) for p in c.must)
                   and not any(re.search(p, failing_text, re.I) for p in c.must_not)]
        if rewards and diag["category"] in ("retrieval", "prompt"):
            gaps.append(("label", f"cases {rewards} would PASS this failing answer's wording"))
    if grader_caught is False:
        gaps.append(("grader", "the code grader passes this failure"))
    if grader_caught is True and diag["category"] == "measurement":
        gaps.append(("grader", "the grader false-fails correct answers: real regressions hide in the noise"))
    if env_differs:
        gaps.append(("environment", "eval data/config differs from production"))
    signals = {a[0] for a in ALERTS}
    sig = {"retrieval": "not_found_rate", "tool_error": "tool_error_rate", "model_config": "error_rate",
           "hallucination": "ungrounded_rate", "subagent": "handoff_loss_rate"}.get(diag["category"])
    if sig and sig not in signals:
        gaps.append(("monitoring", f"no alert on {sig} (alerts: {sorted(signals)})"))
    return {"id": diag["id"], "category": diag["category"], "gaps": gaps}


REGRESSION: list[st.ECase] = []  # cases born from incidents; the id carries the incident


def add_regression(case: st.ECase) -> st.ECase:
    if case.id not in {c.id for c in REGRESSION}:
        REGRESSION.append(case)
    return case


def score_regression(case: st.ECase, tr: Trace) -> int:
    """1 = pass. Alias/typo cases use the M06.4 target grader; the rest the corrected M06.1 grader."""
    if case.segment in ("lookup_alias", "lookup_typo"):
        return grade_exp(case, tr.record())
    return int(not grader_check(tr, case)["real_failures"])


def postmortem(inc: dict) -> str:
    """Blameless postmortem from the evidence. inc keys: id, title, impact, detection, diag, replay, gaps, actions."""
    d = inc["diag"]
    lines = [f"# {inc['id']}: {inc['title']}", "", f"**Impact.** {inc['impact']}", "",
             f"**Detection.** {inc['detection']}", "",
             f"**Root cause** ({d['category']}, stage: {d['stage']}).", *[f"* {e}" for e in d["evidence"]], ""]
    if d["contributing"]:
        lines += ["**Contributing factors.**", *[f"* {c}" for c in d["contributing"]], ""]
    lines += ["**Confirmed by replay** (one change per arm, same question):", *[f"* {r}" for r in inc["replay"]], "",
              "**Why the eval missed it.**", *[f"* {g}: {why}" for g, why in inc["gaps"]], "",
              "**Actions.**", *[f"* [ ] {a}" for a in inc["actions"]], "",
              "_Blameless: the questions are about the system (tool contract, labels, gates), not the people._"]
    return "\n".join(lines)
