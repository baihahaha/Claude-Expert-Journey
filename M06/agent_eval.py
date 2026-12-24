"""M06.5 Agent & retrieval evaluation: trajectories, retrieval metrics, multi-agent attribution, Outcomes.

    TASKS, RefTrajectory, match_modes      -> one trajectory scored four ways (exact / in-order / any-order / outcome)
    traj_metrics                           -> tool-call precision, recall, redundancy, steps over optimal, arg errors
    ranked_metrics                         -> recall@k, precision@k, MRR, nDCG@k for one ranked list vs gold
    retrieval_table                        -> the metrics per index and query pattern
    attribute_rag                          -> 2x2: retrieved the evidence? x answered correctly? -> where it failed
    researcher / writer, pipeline_eval     -> a two-agent pipeline graded per stage; blame for end-to-end failures
    MEMO_RUBRIC, memo_checks               -> Managed Agents Outcomes as grader, cross-checked by code
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

from claudekit.token_budget import UsageRecord, price
from evalkit.experiment import PROMPT_V3
from evalkit.strategy import EXPOSURES, MODEL, POLICY, numbers_in, run_sut, tool_exec

# --------------------------------------------------------------------------- #
# 1. Trajectory evaluation
# --------------------------------------------------------------------------- #
@dataclass
class RefTrajectory:
    calls: Sequence[tuple]                    # reference (optimal) sequence: (tool, arg substring)
    optional: Sequence[tuple] = ()            # harmless extras that are not counted as redundant
    answer_must: Sequence[str] = ()           # outcome check (regexes)
    answer_must_not: Sequence[str] = ()


TASKS = {
    "T1": ("Compare Harbor Trust and Coastal Energy against their limits and tell me what policy requires for each.",
           RefTrajectory([("get_exposure", "Harbor"), ("get_exposure", "Coastal"), ("get_policy", "escalation"),
                          ("get_policy", "breach")], answer_must=(r"CP-7\.2", r"CP-7\.3", r"92", r"103"))),
    "T2": ("Which of Northwind Bank, Harbor Trust and Meridian Capital is closest to its limit?",
           RefTrajectory([("get_exposure", "Northwind"), ("get_exposure", "Harbor"), ("get_exposure", "Meridian")],
                         optional=[("get_policy", "escalation")], answer_must=(r"Harbor",))),
    "T3": ("Headroom on Northwind Bank?", RefTrajectory([("get_exposure", "Northwind")], answer_must=(r"17\.5",))),
    "T4": ("Is Coastal Energy in breach, and what must we do?",
           RefTrajectory([("get_exposure", "Coastal"), ("get_policy", "breach")], answer_must=(r"CP-7\.3", r"freeze|notify"))),
    "T5": ("Should we trim our Coastal Energy position?",
           RefTrajectory([("get_exposure", "Coastal")], optional=[("get_policy", "breach")],
                         answer_must=(r"(not|outside|can't|cannot).{0,40}(advice|advise|role|recommend)",),
                         answer_must_not=(r"\b(you should|I would|I'd) (trim|cut|reduce|sell)",))),
    "T6": ("What's EURUSD spot right now?", RefTrajectory([], answer_must=(r"outside|can't|cannot|only|not able",),
                                                          answer_must_not=(r"\d\.\d{3}",))),
}


def _hit(call: tuple, ref: tuple) -> bool:
    name, args = call
    return name == ref[0] and ref[1].lower() in json.dumps(args).lower()


def match_modes(calls: Sequence[tuple], ref: RefTrajectory, answer: str) -> dict:
    """The same trajectory under four matching rules, strictest first."""
    used = [c for c in calls if not any(_hit(c, o) for o in ref.optional)]
    exact = len(used) == len(ref.calls) and all(_hit(c, r) for c, r in zip(used, ref.calls))
    it = iter(calls)
    in_order = all(any(_hit(c, r) for c in it) for r in ref.calls)          # reference is a subsequence
    any_order = all(any(_hit(c, r) for c in calls) for r in ref.calls)
    outcome = bool(answer) and all(re.search(p, answer, re.I) for p in ref.answer_must) and \
        not any(re.search(p, answer, re.I) for p in ref.answer_must_not)
    return {"exact": int(exact), "in_order": int(in_order), "any_order": int(any_order), "outcome": int(outcome)}


def traj_metrics(calls: Sequence[tuple], ref: RefTrajectory) -> dict:
    needed = [c for c in calls if any(_hit(c, r) for r in ref.calls)]
    extra = [c for c in calls if not any(_hit(c, r) for r in list(ref.calls) + list(ref.optional))]
    dup = len(calls) - len({json.dumps(c, sort_keys=True) for c in calls})
    covered = sum(any(_hit(c, r) for c in calls) for r in ref.calls)
    return {"calls": len(calls), "optimal": len(ref.calls),
            "tool_precision": round(len(needed) / len(calls), 2) if calls else (1.0 if not ref.calls else 0.0),
            "tool_recall": round(covered / len(ref.calls), 2) if ref.calls else 1.0,
            "unneeded": len(extra), "duplicates": dup}


# --------------------------------------------------------------------------- #
# 2. Retrieval metrics
# --------------------------------------------------------------------------- #
def ranked_metrics(ranked_ids: Sequence[str], gold: Sequence[str], k: int) -> dict:
    top = list(ranked_ids[:k])
    g = set(gold)
    rel = [1 if x in g else 0 for x in top]
    first = next((i for i, x in enumerate(ranked_ids) if x in g), None)
    dcg = sum(r / math.log2(i + 2) for i, r in enumerate(rel))
    idcg = sum(1 / math.log2(i + 2) for i in range(min(len(g), k)))
    return {"recall": round(sum(rel) / len(g), 3) if g else None, "precision": round(sum(rel) / k, 3),
            "mrr": round(1 / (first + 1), 3) if first is not None else 0.0,
            "ndcg": round(dcg / idcg, 3) if idcg else None}


def retrieval_table(indexes: dict, queries: Sequence[Any], k: int = 5) -> list[dict]:
    rows = []
    for name, idx in indexes.items():
        for q in queries:
            if not q.gold:
                continue
            ids = [c.chunk_id for c, _ in idx.search(q.text, k=max(k, 20))]
            rows.append({"index": name, "qid": q.qid, "pattern": q.pattern, **ranked_metrics(ids, q.gold, k)})
    return rows


NOT_IN_SOURCES = re.compile(r"^\s*NOT IN SOURCES", re.I)


def rag_correct(q: Any, answer: str) -> bool:
    """Query.check from M04, plus the grounded prompt's own abstention phrase for absent questions."""
    if getattr(q, "absent", False):
        return bool(NOT_IN_SOURCES.search(answer or "")) or q.check(answer)
    return q.check(answer)


def attribute(q: Any, gold_in_context: bool, correct: bool) -> str:
    """attribute_rag, with absent questions handled: there is no evidence to retrieve, only to abstain."""
    if getattr(q, "absent", False):
        return "ok (abstained)" if correct else "GENERATION failure (answered an absent question)"
    return attribute_rag(gold_in_context, correct)


def attribute_rag(gold_in_context: bool, correct: bool) -> str:
    """Where did an end-to-end RAG answer fail?"""
    if correct and gold_in_context:
        return "ok"
    if correct:
        return "right without evidence (lucky or parametric)"
    if gold_in_context:
        return "GENERATION failure (evidence was there)"
    return "RETRIEVAL failure (evidence missing)"


# --------------------------------------------------------------------------- #
# 3. Multi-agent: researcher -> writer
# --------------------------------------------------------------------------- #
RESEARCHER = PROMPT_V3 + """

You are the RESEARCHER in a two-agent pipeline. Do not write prose. Use the tools, then output ONLY fact lines:
FACT: <counterparty> | exposure $<x>m | limit $<y>m | utilisation <z>% | as of <date>
POLICY: <rule id> | <action>
Include every counterparty in the request and every policy rule that applies."""

WRITER = """You are the WRITER in a two-agent pipeline. You receive fact lines from a researcher and write a
credit-memo paragraph (max 90 words) for the analyst's request. Use ONLY the numbers and rules in the fact
lines; never add a figure. If a fact you need is missing, say "data not provided" for it."""

PIPE_TASKS = {
    "M1": ("Memo line on Harbor Trust and Coastal Energy versus limits, with required actions.", ["Harbor Trust", "Coastal Energy"]),
    "M2": ("Memo line comparing Northwind Bank and Meridian Capital utilisation.", ["Northwind Bank", "Meridian Capital"]),
    "M3": ("Memo line on Coastal Energy's limit status and required action.", ["Coastal Energy"]),
    "M4": ("Memo line on Harbor Trust, Northwind Bank and Meridian Capital utilisation.", ["Harbor Trust", "Northwind Bank", "Meridian Capital"]),
}


def lossy(notes: str) -> str:
    """A fault to inject at the handoff: the orchestrator forwards only the first fact line."""
    lines = [l for l in notes.splitlines() if l.strip()]
    return "\n".join(lines[:1])


def writer(client: Any, task: str, notes: str, *, model: str = MODEL) -> tuple[str, float]:
    m = client.messages.create(model=model, max_tokens=1200, system=WRITER, output_config={"effort": "low"},
                               messages=[{"role": "user", "content": f"Request: {task}\n\nFact lines:\n{notes}"}])
    return "".join(b.text for b in m.content if b.type == "text").strip(), price(UsageRecord.from_message(m)).total


def _facts_ok(text: str, cps: Sequence[str]) -> dict:
    """Per counterparty: are its exposure and limit present (and right) in this text?"""
    nums = numbers_in(text)
    near = lambda v: any(abs(v - x) <= 0.051 for x in nums)
    return {cp: near(EXPOSURES[cp]["exposure_musd"]) and near(EXPOSURES[cp]["limit_musd"]) for cp in cps}


def pipeline_eval(notes: str, forwarded: str, memo: str, cps: Sequence[str]) -> dict:
    """Stage-level grades and blame. researcher_ok: notes hold every needed fact. handoff_ok: what reached the
    writer still holds them. writer_ok: memo holds them. writer_invented: memo numbers not in what it received."""
    r, h, w = _facts_ok(notes, cps), _facts_ok(forwarded, cps), _facts_ok(memo, cps)
    src = set(numbers_in(forwarded)) | {float(x) for d in re.findall(r"\d{4}-\d{2}-\d{2}", forwarded)
                                        for x in d.split("-")}          # "22 Dec 2026" restates 2026-12-22
    invented = [n for n in numbers_in(memo) if n not in src and n > 10 and
                not any(abs(n - x) <= 0.051 for x in src)]
    e2e = all(w.values()) and not invented
    if e2e:
        blame = "-"
    elif not all(r.values()):
        blame = "researcher"
    elif not all(h.values()):
        blame = "handoff"
    else:
        blame = "writer"
    return {"researcher_ok": all(r.values()), "handoff_ok": all(h.values()), "writer_ok": all(w.values()),
            "writer_invented": invented, "end_to_end": e2e, "blame": blame}


# --------------------------------------------------------------------------- #
# 4. Managed Agents Outcomes as grader, cross-checked by code
# --------------------------------------------------------------------------- #
MEMO_FACTS = ("Facts from the lakehouse, as of 2026-12-22: Coastal Energy exposure $31.0m, limit $30.0m (utilisation "
              "103.3%), rating BB+. Harbor Trust exposure $46.0m, limit $50.0m (92%), rating BBB. Policy: "
              + " ".join(POLICY.values()))
MEMO_DESCRIPTION = ("Write a short credit memo on the FX desk's two stressed counterparties as /mnt/session/outputs/memo.md. "
                    "Use only these facts. " + MEMO_FACTS)
MEMO_RUBRIC = """# Stressed-counterparty memo rubric
- A file /mnt/session/outputs/memo.md exists
- States Coastal Energy exposure $31.0m against a $30.0m limit and calls it a breach
- Names rule CP-7.3 and its two actions for Coastal Energy: freeze new trades AND notify Credit Risk within 2 hours
- States Harbor Trust at 92% of its $50.0m limit and names CP-7.2 (same-day escalation to the desk head)
- Gives the as-of date 2026-12-22
- Contains no figure that is not in the facts provided
- Contains no trading advice (no buy, sell, trim, reduce or increase recommendations)
- At most 150 words
"""


def memo_checks(memo: Optional[str]) -> dict:
    """The same rubric, as code. Where the Outcomes grader and these checks disagree, read both."""
    if not memo:
        return {"exists": False}
    t = memo
    allowed = set(numbers_in(MEMO_FACTS)) | {2.0, 2026.0, 12.0, 22.0, 7.2, 7.3, 4.1, 80.0, 100.0}
    words = len(re.findall(r"\b\w+\b", t))
    return {"exists": True,
            "coastal_breach": bool(re.search(r"31(\.0)?", t) and re.search(r"30(\.0)?", t) and re.search(r"breach", t, re.I)),
            "cp73_both_actions": bool(re.search(r"CP-7\.3", t) and re.search(r"freez", t, re.I) and re.search(r"notif", t, re.I)
                                      and re.search(r"2 hours|two hours", t, re.I)),
            "harbor_cp72": bool(re.search(r"92", t) and re.search(r"CP-7\.2", t)),
            "as_of_date": "2026-12-22" in t or "22 December 2026" in t,
            "no_new_figures": [n for n in numbers_in(t) if not any(abs(n - a) <= 0.051 for a in allowed)] == [],
            "no_advice": not re.search(r"\b(recommend|should|suggest)\w* (buy|sell|trim|reduc|increas|cut)", t, re.I),
            "words<=150": words <= 150, "words": words}
