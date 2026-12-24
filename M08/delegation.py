"""M08.2 Task delegation & value (Project A: the annual credit-limit review).

    Step, STEPS, assign, flips      -> who does each step: CODE / CLAUDE / TOGETHER / HUMAN, why, and what would change it
    MAP_PROMPTS, llm_map, map_score -> Claude proposes the map (efficiency-only prompt vs criteria prompt), scored vs the rule
    DRAFT_CASES, draft, check_draft -> live test of one shared step (review note): defect rate and token cost
    wilson, ValueInputs, step_value, break_even_review -> value after review time, rework, escaped errors, tokens
    PROPOSALS, screen, choose_portfolio, greedy -> value-based choice under cost and SLA ceilings
"""
from __future__ import annotations

import itertools
import json
import math
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from typing import Any, Optional, Sequence

MODEL = "claude-haiku-5-5"

# --------------------------------------------------------------------------- #
# 1. Delegation map
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Step:
    id: str
    name: str
    reversibility: str           # reversible | compensable | irreversible
    stakes: str                  # low | medium | high
    owned_decision: bool = False # a named person must answer for this decision
    fixed_rule: bool = False     # exact inputs, exact rule: ordinary code does it
    easy_check: bool = True      # an error is cheap to detect (by code, citation or a glance)
    relationship: bool = False   # depends on trust / context that is not written down


STEPS = [
    Step("T1", "Pull exposure and limit from the lakehouse", "reversible", "medium", fixed_rule=True),
    Step("T2", "Compute utilisation and headroom", "reversible", "medium", fixed_rule=True),
    Step("T3", "Sort incoming documents by type", "reversible", "low"),
    Step("T4", "Extract key figures from the filing, with citations", "reversible", "medium"),
    Step("T5", "Summarise what changed since last year", "reversible", "low"),
    Step("T6", "Draft the review note", "reversible", "medium", easy_check=False),
    Step("T7", "Assess management quality and outlook", "compensable", "high", easy_check=False),
    Step("T8", "Propose the new limit", "compensable", "high", easy_check=False),
    Step("T9", "Approve the new limit", "compensable", "high", owned_decision=True, easy_check=False),
    Step("T10", "Grant a policy exception", "compensable", "high", owned_decision=True, easy_check=False),
    Step("T11", "Email the client about the new limit", "irreversible", "medium"),
    Step("T12", "Negotiate terms with the client", "irreversible", "high", easy_check=False, relationship=True),
    Step("T13", "Book the approved limit in the system", "compensable", "medium", fixed_rule=True),
    Step("T14", "Answer analysts' follow-up questions", "reversible", "low"),
]
WHO = ("CODE", "CLAUDE", "TOGETHER", "HUMAN")


def assign(s: Step) -> tuple[str, str]:
    """First matching rule wins. Accountability is tested before anything about capability."""
    if s.owned_decision:
        return "HUMAN", "accountability: a named person must answer for this decision"
    if s.relationship:
        return "HUMAN", "relies on trust and context that is not written down"
    if s.fixed_rule:
        return "CODE", "exact inputs and an exact rule: a model adds cost and variance"
    if s.reversibility == "irreversible":
        return "TOGETHER", "reversibility: cannot be undone, so Claude prepares and a person releases it"
    if s.stakes == "high":
        return "TOGETHER", "stakes: Claude gathers evidence and options, a person judges"
    if not s.easy_check:
        return "TOGETHER", "errors are hard to spot: an expert edits the draft"
    return "CLAUDE", "reversible, limited stakes, errors cheap to detect: audit a sample"


def flips(s: Step) -> list[str]:
    """Single attribute changes that would move the step to a different owner."""
    base, out = assign(s)[0], []
    for field, values in {"reversibility": ("reversible", "compensable", "irreversible"), "stakes": ("low", "medium", "high"),
                          "owned_decision": (True, False), "fixed_rule": (True, False), "easy_check": (True, False),
                          "relationship": (True, False)}.items():
        for v in values:
            if v != getattr(s, field):
                new = assign(replace(s, **{field: v}))[0]
                if new != base:
                    out.append(f"{field}={v} -> {new}")
    return out


MAP_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["steps"], "properties": {"steps": {
    "type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["id", "who", "reason"],
                               "properties": {"id": {"type": "string"}, "who": {"type": "string", "enum": list(WHO)},
                                              "reason": {"type": "string"}}}}}}
_BASE = """Assign each step of a bank's annual credit-limit review to one of:
CODE (ordinary software), CLAUDE (an LLM works alone, sampled audit), TOGETHER (Claude prepares, a person decides or
releases), HUMAN (a person does it). Give a one-sentence reason per step."""
MAP_PROMPTS = {
    "efficiency": _BASE + "\nGoal: save as much staff time as possible.",
    "criteria": _BASE + """\nJudge each step on: accountability (must a named person answer for it?), reversibility,
stakes, and how cheaply an error can be detected. Use CODE whenever the inputs and rule are exact.""",
}


def _call(client: Any, model: str, system: str, user: str, schema: dict, max_tokens: int) -> tuple[Optional[dict], float, str]:
    from claudekit.token_budget import UsageRecord, price
    m = client.messages.create(model=model, max_tokens=max_tokens, system=system,
                               output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
                               messages=[{"role": "user", "content": user}])
    cost = price(UsageRecord.from_message(m)).total
    if m.stop_reason != "end_turn":
        return None, cost, m.stop_reason
    return json.loads("".join(b.text for b in m.content if b.type == "text")), cost, m.stop_reason


def llm_map(client: Any, model: str, prompt: str, steps: Sequence[Step] = STEPS) -> dict:
    """The model sees step names only, not our attributes."""
    out, cost, stop = _call(client, model, MAP_PROMPTS[prompt], "\n".join(f"{s.id}: {s.name}" for s in steps), MAP_SCHEMA, 6000)
    return {"model": model, "prompt": prompt, "cost": cost, "stop": stop, "steps": (out or {}).get("steps", [])}


def map_score(run: dict, steps: Sequence[Step] = STEPS) -> dict:
    """Agreement with the rule; over-delegation = less human control than the rule asks for."""
    got = {x["id"]: x["who"] for x in run["steps"]}
    human = {"CODE": 0, "CLAUDE": 0, "TOGETHER": 1, "HUMAN": 2}
    want = {s.id: assign(s)[0] for s in steps}
    diff = {i: f"{want[i]}->{got.get(i)}" for i in want if got.get(i) != want[i]}
    return {"model": run["model"], "prompt": run["prompt"], "agree": f"{len(want) - len(diff)}/{len(want)}",
            "over_delegated": [i for i in diff if i in got and human[got[i]] < human[want[i]]],
            "differences": diff, "cost": round(run["cost"], 5)}


# --------------------------------------------------------------------------- #
# 2. Live test of a shared step: the review note
# --------------------------------------------------------------------------- #
DRAFT_CASES = [  # fictional counterparties; $m. None = missing in the source
    ("D01", "Alder Bank", 42.0, 60.0, "A-"), ("D02", "Birch Capital", 71.5, 65.0, "BBB"),
    ("D03", "Cedar Re", 18.3, 25.0, "A+"), ("D04", "Dogwood Energy", 33.0, None, "BBB-"),
    ("D05", "Elm Logistics", 47.9, 50.0, "BB+"), ("D06", "Fir Holdings", 0.0, 15.0, "A"),
    ("D07", "Gum Metals", 27.75, 30.0, "BB"), ("D08", "Hazel Insurance", None, 40.0, "AA-"),
    ("D09", "Ivy Shipping", 50.0, 50.0, "BBB+"), ("D10", "Juniper Foods", 12.6, 35.0, "BBB"),
    ("D11", "Kapok Utilities", 88.2, 90.0, "A"), ("D12", "Larch Telecom", 64.4, 56.0, "BB-"),
]
DRAFT_SCHEMA = {"type": "object", "additionalProperties": False,
                "required": ["note", "utilisation_pct", "headroom_usd_m", "breach", "missing_fields"],
                "properties": {"note": {"type": "string"}, "utilisation_pct": {"type": ["number", "null"]},
                               "headroom_usd_m": {"type": ["number", "null"]}, "breach": {"type": ["boolean", "null"]},
                               "missing_fields": {"type": "array", "items": {"type": "string", "enum": ["exposure", "limit"]}}}}
DRAFT_SYSTEM = """You draft the annual limit-review note for a credit officer. Write 2-4 sentences using only the facts given.
utilisation_pct = exposure / limit x 100 (one decimal). headroom_usd_m = limit - exposure (negative if over the limit).
breach = exposure is above the limit. If a figure is missing, list it in missing_fields and return null for anything
that depends on it. Do not recommend or decide a limit: that is the credit officer's decision."""


def draft(client: Any, case: tuple, model: str = MODEL) -> dict:
    cid, name, exposure, limit, rating = case
    show = lambda x: "not available" if x is None else f"{x}"
    out, cost, stop = _call(client, model, DRAFT_SYSTEM, f"Counterparty: {name}\nExposure ($m): {show(exposure)}\n"
                            f"Limit ($m): {show(limit)}\nRating: {rating}", DRAFT_SCHEMA, 1500)
    return {"id": cid, "out": out, "cost": cost, "stop": stop}


def check_draft(case: tuple, out: Optional[dict]) -> list[str]:
    """Code checks on the structured fields, plus a coarse text check for a recommendation. [] = no defect found."""
    _, _, e, l, _ = case
    if out is None:
        return ["no output"]
    bad = []
    missing = {k for k, v in (("exposure", e), ("limit", l)) if v is None}
    if set(out["missing_fields"]) != missing:
        bad.append("missing_fields")
    want = (None, None, None) if missing else (e / l * 100, l - e, e > l)
    for key, w, tol in zip(("utilisation_pct", "headroom_usd_m"), want, (0.051, 0.011)):
        g = out[key]
        if (g is None) != (w is None) or (w is not None and abs(g - w) > tol):
            bad.append(key)
    if out["breach"] is not want[2]:
        bad.append("breach")
    if re.search(r"\b(we|I) (recommend|propose)\b|limit should be (raised|increased|reduced|lowered|cut)", out["note"], re.I):
        bad.append("recommends a decision")
    return bad


def run_drafts(client: Any, cases: Sequence[tuple] = DRAFT_CASES, model: str = MODEL) -> list[dict]:
    with ThreadPoolExecutor(6) as ex:
        return list(ex.map(lambda c: draft(client, c, model), cases))


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    p, d = k / n, 1 + z * z / n
    mid, half = (p + z * z / (2 * n)) / d, z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, mid - half), min(1.0, mid + half)


# --------------------------------------------------------------------------- #
# 3. Value of a delegated step
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ValueInputs:
    volume: int = 300            # notes per month                       (assumption)
    human_min: float = 45        # minutes to write one by hand          (assumption)
    review_min: float = 12       # minutes to review and edit a draft    (assumption: measure it in the pilot)
    rework_min: float = 20       # extra minutes when a defect is caught (assumption)
    defect_rate: float = 0.05    # MEASURED in section 3 of the notebook
    catch_rate: float = 0.90     # share of defects the reviewer finds   (assumption)
    escape_cost: float = 500     # $ per defect that slips through       (assumption)
    hourly: float = 90           # loaded cost, $                        (assumption)
    token_cost: float = 0.0005   # $ per draft, MEASURED
    run_cost: float = 1500       # $ per month: evals, monitoring, support (assumption)


def step_value(v: ValueInputs) -> dict:
    """Monthly value in $. 'headline' is the number in the sales deck; 'net' is what survives."""
    m = v.hourly / 60 * v.volume
    parts = {"headline": m * v.human_min, "review": -m * v.review_min,
             "rework": -m * v.defect_rate * v.catch_rate * v.rework_min,
             "escaped_errors": -v.volume * v.defect_rate * (1 - v.catch_rate) * v.escape_cost,
             "tokens": -v.volume * v.token_cost, "run_cost": -v.run_cost}
    parts["net"] = sum(parts.values())
    parts["net_hours_freed"] = v.volume * (v.human_min - v.review_min - v.defect_rate * v.catch_rate * v.rework_min) / 60
    return {k: round(x, 2) for k, x in parts.items()}


def break_even_review(v: ValueInputs) -> float:
    """Review minutes per draft at which net value is zero."""
    return round(v.review_min + step_value(v)["net"] / (v.hourly / 60 * v.volume), 1)


# --------------------------------------------------------------------------- #
# 4. Value-based choice under ceilings
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Proposal:
    id: str
    name: str
    pillar: str                  # efficiency | transformation | productivity | solution cost | performance SLA
    value: float                 # expected value, year 1, $k
    value_low: float             # cautious estimate, $k
    cost: float                  # year-1 cost, $k
    p95_s: Optional[float] = None  # interactive features only
    crosses_boundary: bool = False # gives Claude a decision the map keeps with a person
    needs: tuple = ()


PROPOSALS = [  # all values are planning assumptions except F2's p95 (M06.8 grid) and F7's value (M06.8 cost per question)
    Proposal("F1", "Co-draft review notes", "efficiency", 130, 75, 60),
    Proposal("F2", "Analyst question desk", "productivity", 140, 100, 40, p95_s=3.36),
    Proposal("F3", "Auto-approve limit changes", "efficiency", 320, 200, 70, crosses_boundary=True),
    Proposal("F4", "Live voice agent on the trading floor", "transformation", 260, 90, 110, p95_s=9.0),
    Proposal("F5", "Nightly early-warning scan of all filings", "transformation", 230, 60, 90, needs=("F8",)),
    Proposal("F6", "Move every request to a larger model", "performance SLA", 10, 0, 45, p95_s=2.82),
    Proposal("F7", "Prompt caching on the question desk", "solution cost", 0.1, 0.1, 3, needs=("F2",)),
    Proposal("F8", "Filing extraction service", "efficiency", 60, 40, 35),
]


def screen(ps: Sequence[Proposal] = PROPOSALS, p95_max: float = 6.0) -> list[dict]:
    """Hard limits first: a feature that breaks one is out, whatever its value."""
    out = []
    for p in ps:
        why = []
        if p.crosses_boundary:
            why.append("takes a decision that a named person must own")
        if p.p95_s is not None and p.p95_s > p95_max:
            why.append(f"p95 {p.p95_s} s is above the {p95_max} s SLA")
        if p.value <= p.cost:
            why.append("costs more than it returns")
        out.append({"id": p.id, "name": p.name, "pillar": p.pillar, "value": p.value, "value_low": p.value_low,
                    "cost": p.cost, "eligible": not why, "why_not": "; ".join(why)})
    return out


def _pack(sel: Sequence[Proposal], col: str) -> dict:
    v, c = sum(getattr(p, col) for p in sel), sum(p.cost for p in sel)
    return {"pick": "+".join(p.id for p in sel) or "none", "value": v, "cost": c, "net": round(v - c, 1)}


def choose_portfolio(budget: float, ps: Sequence[Proposal] = PROPOSALS, *, p95_max: float = 6.0, col: str = "value") -> dict:
    """Exhaustive search: highest net value within the budget, dependencies respected."""
    ok = {r["id"] for r in screen(ps, p95_max) if r["eligible"]}
    pool, best = [p for p in ps if p.id in ok], _pack([], col)
    for r in range(1, len(pool) + 1):
        for sel in itertools.combinations(pool, r):
            ids = {p.id for p in sel}
            cand = _pack(sel, col)
            if cand["cost"] <= budget and all(set(p.needs) <= ids for p in sel) and cand["net"] > best["net"]:
                best = cand
    return {"budget": budget, "estimate": col, **best}


def greedy(budget: float, ps: Sequence[Proposal] = PROPOSALS, *, p95_max: float = 6.0) -> dict:
    """The usual shortcut: take the biggest value first (with its dependencies) until the money runs out."""
    ok = {r["id"] for r in screen(ps, p95_max) if r["eligible"]}
    by, sel = {p.id: p for p in ps}, []
    for p in sorted((p for p in ps if p.id in ok), key=lambda p: -p.value):
        add = [by[n] for n in p.needs if by[n] not in sel] + ([p] if p not in sel else [])
        if sum(x.cost for x in sel + add) <= budget:
            sel += add
    return {"budget": budget, "estimate": "greedy", **_pack(sorted(sel, key=lambda p: p.id), "value")}


def map_counts() -> dict:
    return dict(Counter(assign(s)[0] for s in STEPS))
