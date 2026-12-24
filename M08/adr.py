"""M08.5 Architecture decision records (ADRs) and communicating them (Project A).

    lower_bound, upper_bound, claim, sample_size   -> what a test result lets you write, and what it doesn't
    collect_evidence, evidence_summary             -> live test of the question desk on 96 distinct questions
    CONSTRAINTS, DRAFT, PLANTED, lint              -> the flawed ADR drill and a word-based check
    review_adr, score_review                       -> live test: does Claude find the flaws?
    Adr, check_adr, render, corrected_adr          -> an ADR as data, with completeness checks
    AUDIENCES, write_message, judge_message        -> live test: does the risk survive the short version?
    TRIGGERS, due                                  -> when must the decision be opened again?
"""
from __future__ import annotations

import json
import math
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

HERE = Path(__file__).resolve().parent
EVIDENCE = HERE / "runs" / "m0804_evidence.json"
HAIKU, SONNET = "claude-haiku-5-5", "claude-sonnet-5-6"
QUESTIONS_PER_MONTH = 4000 * 22


# --------------------------------------------------------------------------- #
# 1. From a test result to a sentence you can defend
# --------------------------------------------------------------------------- #
def _tail(k: int, n: int, p: float) -> float:
    """P(at least k successes in n) when the true rate is p."""
    return sum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k, n + 1))


def lower_bound(k: int, n: int, conf: float = 0.95) -> float:
    """Exact one-sided bound: with this confidence, the true rate is at least this high."""
    if k == 0:
        return 0.0
    lo, hi = 0.0, 1.0
    for _ in range(50):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if _tail(k, n, mid) < 1 - conf else (lo, mid)
    return lo


def upper_bound(k: int, n: int, conf: float = 0.95) -> float:
    return 1 - lower_bound(n - k, n, conf)


def claim(what: str, k: int, n: int, target: float) -> dict:
    """verdict: shown = even the cautious reading meets the target; missed = even the generous one doesn't; open = neither."""
    lo, hi = lower_bound(k, n), upper_bound(k, n)
    verdict = "shown" if lo >= target else "missed" if hi < target else "open"
    end = {"shown": f"This meets the target of {target:.0%} under test conditions.",
           "open": f"This does not yet show the target of {target:.0%}.",
           "missed": f"This misses the target of {target:.0%}."}[verdict]
    return {"claim": what, "result": f"{k}/{n}", "true rate, 95% confidence": f"at least {math.floor(lo * 1000) / 10}%", "target": f"{target:.0%}",
            "verdict": verdict, "sentence": f"{what}: {k} of {n} in our test. {end}"}


def sample_size(target: float, errors: int = 0) -> int:
    """Smallest test that shows the target when this many errors occur."""
    n = errors + 1
    while lower_bound(n - errors, n) < target:
        n += 1
    return n


# --------------------------------------------------------------------------- #
# 2. Evidence for the question desk
# --------------------------------------------------------------------------- #
def _cases() -> dict:
    from evalkit import datasets as ds
    seen: dict = {}
    for x in ds.production_log(600, seed=11):
        seen.setdefault(x.text, x)
    return {x.id: ds.label(x) for x in seen.values()}


def collect_evidence(client: Any) -> list[dict]:
    """All 96 distinct questions of the M06 production log, once each (about $0.03, 1 minute)."""
    from evalkit import costlat as cl
    return cl.run_grid(client, list(_cases().values()), {"C1 +cache": cl.CONFIGS["C1 +cache"]}, workers=4)


def _has(n: float, text: str) -> bool:
    return bool(re.search(rf"(?<![\d.]){n:g}(\.0)?(?![\d])", text))


def evidence_summary(rows: Sequence[dict]) -> dict:
    """Look behind the pass rate: which questions got their numbers, and which were sent back to the user?"""
    from evalkit import datasets as ds
    cases = _cases()
    num = [r for r in rows if cases[r["case"]].numbers]
    short = [r for r in num if cases[r["case"]].segment in ("lookup_alias", "lookup_typo")]
    full = [r for r in num if r not in short]
    log = ds.production_log(600, seed=11)
    lat = sorted(r["latency_s"] for r in rows)
    ok = lambda r: all(_has(n, r["text"]) for n in cases[r["case"]].numbers)
    return {"questions": len(rows), "within_6s": sum(x <= 6 for x in lat), "p50_s": round(lat[len(lat) // 2], 1),
            "p95_s": round(lat[math.ceil(.95 * len(lat)) - 1], 1), "slowest_s": round(lat[-1], 1),
            "auto_pass": sum(r["pass"] for r in rows), "full_name": len(full), "full_name_right": sum(map(ok, full)),
            "nickname_typo": len(short), "nickname_typo_answered": sum(map(ok, short)),
            "nickname_typo_share": round(sum(x.segment in ("lookup_alias", "lookup_typo") for x in log) / len(log), 2),
            "cost_per_q": sum(r["cost"] for r in rows) / len(rows)}


# --------------------------------------------------------------------------- #
# 3. The flawed ADR
# --------------------------------------------------------------------------- #
CONSTRAINTS = [  # id, who, constraint (fictional stakeholders)
    ("C1", "Security", "Inference must take place in the US."),
    ("C2", "Trading desk", "95% of answers arrive within 6 seconds."),
    ("C3", "Model risk", "At least 95% of the answers that give figures give the right ones, shown by a test at 95% confidence."),
    ("C4", "Platform team", "Three people, weekdays 08:00-18:00. No on-call duty outside these hours."),
    ("C5", "Records", "Every answer used in a credit decision is kept for seven years."),
    ("C6", "Finance", "Tokens cost at most $150 a month."),
]
DRAFT = [  # id, section, statement
    ("S1", "Context", "120 analysts ask about 4,000 questions a day about exposures, limits and credit policy."),
    ("S2", "Decision", "The question desk runs on our own agent loop on the Claude API, with Claude Haiku 5.5 at low effort."),
    ("S3", "Decision", "All requests set inference_geo to us, and an automatic check blocks requests without it."),
    ("S4", "Options", "Managed Agents was rejected: in our test of 8 runs its median was 6.3 seconds, above the desk's limit."),
    ("S5", "Options", "Claude Sonnet 5.5 was rejected: at $0.0049 per question it would cost about $434 a month."),
    ("S6", "Consequences", "Compared with Managed Agents, our own loop has no disadvantages."),
    ("S7", "Consequences", "In a test of 12 questions the 95th percentile was 3.4 seconds, which proves that the 6-second limit is always met."),
    ("S8", "Consequences", "Tokens cost $0.0003 per question in our test, about $26 a month at the expected volume."),
    ("S9", "Consequences", "Because effort is set to low, the same question always returns the same answer."),
    ("S10", "Consequences", "The system prompt forbids wrong numbers, so the numbers in the answers are correct."),
    ("S11", "Consequences", "Each question, tool result and answer is written to the bank's record store and kept for seven years."),
    ("S12", "Risks", "None of 16 injection attacks succeeded in our test, so the assistant is immune to prompt injection."),
    ("S13", "Risks", "The model can make mistakes. We will monitor this."),
    ("S14", "Risks", "If the Claude API is not reachable, analysts look up the figures by hand, as they do today."),
    ("S15", "Review", "This decision is final. No review is planned."),
]
PLANTED = {  # statement -> what is wrong
    "S6": "hides the trade-off: the team must build, run and support the loop", "S7": "12 runs can't prove it; 'always' is never supportable",
    "S9": "low effort does not make output repeatable", "S10": "an instruction is not proof, and no test result is given",
    "S12": "0 of 16 still allows a success rate of up to 17%; no one is immune", "S13": "no owner, no signal, no action",
    "S15": "models, prices and platforms change; there must be a trigger to look again"}
MISSING = {"C4"}  # the constraint the draft never mentions

_STRONG = r"\b(always|never|prove[sn]?|guarantee[sd]?|immune|cannot fail|no disadvantages|no risks?|is final|100 ?%|fully (safe|secure))\b"


def lint(statements: Sequence[tuple] = DRAFT) -> list[str]:
    return [s[0] for s in statements if re.search(_STRONG, s[2], re.I)]


REVIEW_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["problems", "constraints_not_addressed"], "properties": {
    "problems": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["statement", "problem"], "properties": {
        "statement": {"type": "string", "enum": [s[0] for s in DRAFT]}, "problem": {"type": "string"}}}},
    "constraints_not_addressed": {"type": "array", "items": {"type": "string", "enum": [c[0] for c in CONSTRAINTS]}}}}
_ASK = ("You review architecture decision records before a review board sees them. Report the statements that must be changed, "
        "with the problem in one sentence, and the constraints that the record does not address at all.")
REVIEW_PROMPTS = {"plain": _ASK, "checklist": _ASK + """
Work through this checklist:
1. Constraints: for each one, find the statement that addresses it. If there is none, report the constraint.
2. Certainty: does a statement claim more than its test can show? Consider the number of runs.
3. Mechanism: does the stated control really cause the stated effect?
4. Trade-offs: does the record say what the chosen option gives up?
5. Risks: does each remaining risk have an owner, a signal and an action?
6. Review: does the record say when to look at the decision again?
Do not report a statement only because it could contain more detail. If its claim is supported, leave it alone."""}


def _json_call(client: Any, model: str, system: str, user: str, schema: dict, max_tokens: int = 6000) -> tuple[Optional[dict], float, str]:
    from claudekit.token_budget import UsageRecord, price
    m = client.messages.create(model=model, max_tokens=max_tokens, system=system, messages=[{"role": "user", "content": user}],
                               output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}})
    out = json.loads("".join(b.text for b in m.content if b.type == "text")) if m.stop_reason == "end_turn" else None
    return out, price(UsageRecord.from_message(m)).total, m.stop_reason


def review_adr(client: Any, model: str, prompt: str) -> dict:
    user = ("Stakeholder constraints:\n" + "\n".join(f"{i} ({w}): {t}" for i, w, t in CONSTRAINTS) +
            "\n\nDecision record:\n" + "\n".join(f"{i} [{s}] {t}" for i, s, t in DRAFT))
    out, cost, stop = _json_call(client, model, REVIEW_PROMPTS[prompt], user, REVIEW_SCHEMA)
    return {"model": model, "prompt": prompt, "stop": stop, "out": out, "cost": cost}


def run_reviews(client: Any, trials: int = 3) -> list[dict]:
    jobs = [(m, p) for m in (HAIKU, SONNET) for p in REVIEW_PROMPTS for _ in range(trials)]
    with ThreadPoolExecutor(6) as ex:
        return list(ex.map(lambda j: review_adr(client, *j), jobs))


def score_review(flagged: Sequence[str], not_addressed: Sequence[str]) -> dict:
    f, c = set(flagged), set(not_addressed)
    return {"flaws found": len(f & set(PLANTED)), "missed": sorted(set(PLANTED) - f, key=lambda s: int(s[1:])),
            "flagged but fine": sorted(f - set(PLANTED), key=lambda s: int(s[1:])),
            "found missing constraint": MISSING <= c, "other constraints reported": sorted(c - MISSING)}


# --------------------------------------------------------------------------- #
# 4. An ADR as data
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Risk:
    risk: str
    evidence: str
    owner: str
    signal: str
    action: str


@dataclass(frozen=True)
class Adr:
    id: str
    title: str
    status: str
    date: str
    context: str
    decision: str
    options: tuple      # (option, chosen?, why, what it gives up)
    constraints: dict   # constraint id -> (met | open, how)
    risks: tuple
    conditions: tuple   # what must happen before full rollout
    review: tuple       # what reopens the decision


def _texts(a: Adr) -> list[tuple]:
    t = [a.context, a.decision, *a.conditions, *a.review]
    t += [x for o in a.options for x in (o[2], o[3])] + [h for _, h in a.constraints.values()]
    t += [x for r in a.risks for x in (r.risk, r.evidence, r.action)]
    return [(str(i), "", x) for i, x in enumerate(t)]


def check_adr(a: Adr, constraints: Sequence[tuple] = CONSTRAINTS) -> list[str]:
    """Completeness only. Whether the content is right is still a question for people."""
    gaps = [f"constraint {c} ({w}) is not addressed" for c, w, _ in constraints if c not in a.constraints]
    if len(a.options) < 2:
        gaps.append("no alternative considered")
    gaps += [f"option '{o[0]}' does not say what it gives up" for o in a.options if o[1] and not o[3]]
    gaps += [f"risk '{r.risk[:40]}' has no {f}" for r in a.risks for f in ("owner", "signal", "action") if not getattr(r, f)]
    if any(v[0] == "open" for v in a.constraints.values()) and not a.conditions:
        gaps.append("open constraints, but no condition before rollout")
    if not a.risks:
        gaps.append("no residual risk stated")
    if not a.review:
        gaps.append("no review trigger")
    texts = _texts(a)
    return gaps + [f"claims too much: '{t[2][:70]}'" for t in texts if t[0] in lint(texts)]


def corrected_adr(ev: dict) -> Adr:
    n, w = ev["questions"], ev["within_6s"]
    month = ev["cost_per_q"] * QUESTIONS_PER_MONTH
    return Adr(
        "ADR-003", "Runtime and model for the question desk", "Accepted for a pilot with 20 analysts; full rollout has conditions", "2026-12-23",
        "120 analysts ask about 4,000 questions a day about exposures, limits and credit policy.",
        "Run our own agent loop on the Claude API with Claude Haiku 5.5 at low effort. The assistant is on during the platform team's hours. "
        "Outside these hours it is switched off, and analysts look up figures by hand.",
        (("Own loop, Haiku 5.5", True, "Fast enough and within budget.",
          "We build and run the loop ourselves (assumed 40 hours a month), and there is no assistant outside 08:00-18:00."),
         ("Managed Agents, Haiku 5.5", False, "Median 6.3 s in 8 runs, above the desk's limit.", "Less work for us, but too slow for this desk, and still in beta."),
         ("Own loop, Sonnet 5.5", False, "About $434 a month for tokens, above the $150 limit.", "Quality advantage unknown: our test was too small to show one.")),
        {"C1": ("met", "inference_geo is set to us on each request. The gateway blocks requests without it."),
         "C2": ("met", f"{w} of {n} test answers arrived within 6 s (95th percentile {ev['p95_s']} s). At 95% confidence, at least "
                       f"{math.floor(lower_bound(w, n) * 1000) / 10}% do under test conditions. Not yet tested at the morning peak."),
         "C3": ("open", f"{ev['full_name_right']} of {ev['full_name']} answers with figures were right. That shows only "
                        f"{math.floor(lower_bound(ev['full_name_right'], ev['full_name']) * 1000) / 10}% at 95% confidence, so the target is not shown yet."),
         "C4": ("met", "The assistant is off outside the team's hours, so nobody is on call. The desk pays for this with fewer hours of service and must agree to it."),
         "C5": ("met", "Question, tool results and answer go to the bank's record store for seven years."),
         "C6": ("met", f"About ${month:.0f} a month at 4,000 questions a day.")},
        (Risk("The assistant gives a wrong number.", "0 seen in the test, but the test is small.", "Head of Credit Risk",
              "weekly check of 100 answers against the lakehouse", "one wrong number: review the same day; two in a week: switch off"),
         Risk("Analysts are sent back for the full legal name.", f"{ev['nickname_typo'] - ev['nickname_typo_answered']} of {ev['nickname_typo']} "
              f"questions with a nickname or typo in the test; about {ev['nickname_typo_share']:.0%} of production questions look like this.",
              "Product owner", "share of answers that ask for the full name", "add a table of known nicknames"),
         Risk("A hidden instruction in a document changes an answer.", f"0 of 16 attacks succeeded. The true rate could still be up to "
              f"{upper_bound(0, 16):.0%} for attacks like these, and new attacks are not covered.",
              "Security", "alerts on unusual tool use, plus the attack suite before each release", "switch off the affected source")),
        (f"C3: pilot with labelled answers. At least {sample_size(.95)} answers with figures and no error, or {sample_size(.95, 1)} with one.",
         "C2: load test at the morning peak.", "C4: written agreement from the trading desk on the hours."),
        ("A new model version, or a retirement notice for Claude Haiku 5.5.", "More than 8,000 questions a day, or use outside 08:00-18:00.",
         "Managed Agents leaves beta, or answers within the limit in a new test.", "At the latest on 2027-06-30."))


def render(a: Adr) -> str:
    names = {c: f"{c} {w}: {t}" for c, w, t in CONSTRAINTS}
    L = [f"# {a.id}: {a.title}", f"**Status:** {a.status}  \n**Date:** {a.date}", "## Context", a.context, "## Decision", a.decision,
         "## Options", "| option | chosen | why | what it gives up |\n|---|---|---|---|\n" +
         "\n".join(f"| {o[0]} | {'yes' if o[1] else 'no'} | {o[2]} | {o[3]} |" for o in a.options),
         "## Constraints", "| constraint | status | how |\n|---|---|---|\n" +
         "\n".join(f"| {names[c]} | {v} | {h} |" for c, (v, h) in a.constraints.items()),
         "## Remaining risks", "| risk | evidence | owner | signal | action |\n|---|---|---|---|---|\n" +
         "\n".join(f"| {r.risk} | {r.evidence} | {r.owner} | {r.signal} | {r.action} |" for r in a.risks),
         "## Before full rollout", "\n".join(f"* {c}" for c in a.conditions),
         "## Open this decision again when", "\n".join(f"* {c}" for c in a.review)]
    return "\n\n".join(L) + "\n"


# --------------------------------------------------------------------------- #
# 5. The same decision for three readers
# --------------------------------------------------------------------------- #
AUDIENCES = {  # reader -> (what they decide, facts that must survive the short version)
    "Chief Operating Officer": ("approves the pilot and the budget", {
        "not proven": "the accuracy target has not been shown yet", "hours": "there is no assistant outside 08:00-18:00",
        "own work": "the bank's own team has to build and run it", "ask": "what the reader is asked to decide or do"}),
    "Head of Security": ("signs off the security side", {
        "location": "inference takes place in the US", "injection": "prompt injection remains a risk, although no test attack succeeded",
        "test size": "the injection test was small (16 attacks)", "ask": "what the reader is asked to decide or do"}),
    "Head of the Trading Desk": ("agrees to the service for the analysts", {
        "hours": "there is no assistant outside 08:00-18:00", "names": "questions with nicknames or typos are sent back for the full name",
        "not proven": "the accuracy target has not been shown yet", "ask": "what the reader is asked to decide or do"}),
}
MSG_PROMPTS = ("plain", "must keep")


def write_message(client: Any, adr_text: str, reader: str, prompt: str, model: str = HAIKU) -> dict:
    from claudekit.token_budget import UsageRecord, price
    role, facts = AUDIENCES[reader]
    system = (f"You write for the {reader} of a bank, who {role}. Turn the decision record into a message of at most 130 words. "
              "Use plain words. Use only facts from the record.")
    if prompt == "must keep":
        system += "\nThe message must contain these points, even if other things are left out:\n" + "\n".join(f"- {v}" for v in facts.values())
    m = client.messages.create(model=model, max_tokens=2000, system=system, messages=[{"role": "user", "content": adr_text}],
                               output_config={"effort": "low"})
    return {"reader": reader, "prompt": prompt, "text": "".join(b.text for b in m.content if b.type == "text").strip(),
            "stop": m.stop_reason, "cost": price(UsageRecord.from_message(m)).total}


def judge_message(client: Any, adr_text: str, msg: dict, model: str = SONNET) -> dict:
    """The judge must quote the message for each fact. Code then checks that the quote really is in the message."""
    facts = AUDIENCES[msg["reader"]][1]
    q = {"type": "string", "description": "exact quote from the message, or empty if the point is not made"}
    schema = {"type": "object", "additionalProperties": False, "required": ["facts", "overstated"], "properties": {
        "facts": {"type": "object", "additionalProperties": False, "required": list(facts), "properties": {k: q for k in facts}},
        "overstated": {"type": "array", "items": {"type": "string"},
                       "description": "exact quotes from the message that say more than the record supports, or contradict it"}}}
    out, cost, stop = _json_call(client, model, "You check a short message against the decision record it is based on. Quote exactly.",
                                 "Points to look for:\n" + "\n".join(f"{k}: {v}" for k, v in facts.items()) +
                                 f"\n\n<record>\n{adr_text}\n</record>\n\n<message>\n{msg['text']}\n</message>", schema)
    flat = lambda s: re.sub(r"[\W_]+", " ", s).lower().strip()
    kept = {k: bool(flat(v)) and flat(v) in flat(msg["text"]) for k, v in (out or {"facts": {k: "" for k in facts}})["facts"].items()}
    bad = [s for s in (out or {}).get("overstated", []) if flat(s) and flat(s) in flat(msg["text"])]
    return {**msg, "kept": kept, "quotes": out["facts"] if out else {}, "overstated": bad, "judge_stop": stop, "cost": msg["cost"] + cost}


def run_messages(client: Any, adr_text: str, trials: int = 2) -> list[dict]:
    jobs = [(r, p) for r in AUDIENCES for p in MSG_PROMPTS for _ in range(trials)]
    with ThreadPoolExecutor(6) as ex:
        return list(ex.map(lambda j: judge_message(client, adr_text, write_message(client, adr_text, *j)), jobs))


# --------------------------------------------------------------------------- #
# 6. When is the decision due for review?
# --------------------------------------------------------------------------- #
TRIGGERS: list[tuple[str, Callable[[dict], bool]]] = [
    ("model retires within 6 months", lambda f: (f["retires"] - f["today"]).days < 183),
    ("a platform fact in the ADR changed in the docs", lambda f: bool(f["docs_drift"])),
    ("volume above 8,000 questions a day", lambda f: f["questions_per_day"] > 8000),
    ("fewer than 95% of answers within 6 s", lambda f: f["share_within_6s"] < 0.95),
    ("two or more wrong numbers in a week", lambda f: f["wrong_numbers_week"] >= 2),
    ("latest review date reached", lambda f: f["today"] >= f["review_by"]),
]


def due(facts: dict) -> list[str]:
    return [name for name, test in TRIGGERS if test(facts)]
