"""M06.10 Model lifecycle: know what you run, when it goes away, and whether the next model is safe to adopt.

    DOC_STATUS, INVENTORY, inventory   -> deployed call sites x lifecycle (docs table + live Models API): urgency
    readiness_scan, migrate_request    -> request-level breaking changes for a target model ([BLOCKS] / [TUNE])
    run_suite                          -> the regression suite on any model + request settings
    decide                             -> pin / re-tune / re-baseline (migrate) / defer, with the rule that fired
    readiness_report                   -> the migration readiness report (markdown)
Sources: platform docs "Model deprecations" and "Models overview", fetched 2026-12-23.
"""
from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import json
import time
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

from claudekit.token_budget import PRICE_BOOK, ModelPrice, Rates, UsageRecord, price
from evalkit import strategy as st
from evalkit.rca import Trace, score_regression

TODAY = dt.date(2026, 12, 23)

# A new model ships -> the price book must learn it, or cost telemetry raises UnknownPrice on the first call.
# Docs 2026-12-23: Opus 5.6 $4/$20, Sonnet 5.6 $2/$10, cache reads 5% of input; cache-write multipliers assumed
# to be the standard 1.25x (5 min) / 2x (1 h) - check the pricing page before relying on them.
PRICE_BOOK.setdefault("claude-opus-5-6", ModelPrice(Rates(4.00, 5.00, 8.00, 0.20, 20.00)))
PRICE_BOOK.setdefault("claude-sonnet-5-6", ModelPrice(Rates(2.00, 2.50, 4.00, 0.10, 10.00)))

# --------------------------------------------------------------------------- #
# 1. Lifecycle facts and the inventory of call sites
# --------------------------------------------------------------------------- #
D = dt.date
DOC_STATUS = {  # model -> (state, deprecated on, retires (date or "not sooner than" date), replacement)
    "claude-opus-4-5-20251101": ("deprecated", D(2026, 11, 23), D(2027, 1, 22), "claude-opus-5-6 (or claude-opus-5-5)"),
    "claude-haiku-4-5-20251001": ("active", None, ("nst", D(2026, 10, 15)), "claude-haiku-5-5"),
    "claude-haiku-5-5": ("active", None, ("nst", D(2027, 10, 7)), None),
    "claude-sonnet-5-5": ("active", None, ("nst", D(2027, 9, 28)), None),
    "claude-sonnet-5-6": ("active", None, ("nst", D(2027, 12, 21)), None),
    "claude-opus-5-5": ("active", None, ("nst", D(2027, 9, 22)), None),
    "claude-opus-5-6": ("active", None, ("nst", D(2027, 12, 21)), None),
    "claude-sonnet-4-5-20250929": ("retired", D(2026, 9, 30), D(2026, 11, 30), "claude-sonnet-5-6"),
}
NOTICE_DAYS = 60   # docs: "at least 60 days' notice before retirement" for publicly released models


@dataclass
class CallSite:
    name: str
    model: str
    owner: str
    request: dict                 # the settings the code sends besides messages/tools
    q_per_day: int
    note: str = ""


INVENTORY = [
    CallSite("desk assistant", "claude-haiku-5-5", "credit-desk eng", {"max_tokens": 1200, "output_config": {"effort": "low"}}, 4000),
    CallSite("nightly answer judge (M06.3)", "claude-sonnet-5-5", "eval team",
             {"max_tokens": 2500, "output_config": {"effort": "low", "format": "json_schema"}}, 600),
    CallSite("research assistant (legacy team)", "claude-opus-4-5-20251101", "markets research",
             {"max_tokens": 2000, "temperature": 0.2, "thinking": {"type": "enabled", "budget_tokens": 1024}}, 300,
             "written in 2025; temperature for 'consistency'; thinking budget"),
    CallSite("gateway fallback route (M06.8)", "claude-haiku-4-5-20251001", "platform", {"max_tokens": 1200}, 0,
             "excluded by the router: eval 0.71"),
    CallSite("ad-hoc notebook", "claude-sonnet-4-5-20250929", "analyst", {"max_tokens": 1000}, 5, "found in the usage export"),
]


def inventory(live_models: Sequence[Any], today: dt.date = TODAY) -> list[dict]:
    """Join call sites with the docs lifecycle table and the live Models API (what this org can call, its line,
    and newer models in the same line)."""
    live = {m.id: m for m in live_models}
    rows = []
    for cs in INVENTORY:
        state, dep, ret, repl = DOC_STATUS.get(cs.model, ("unknown", None, None, None))
        m = live.get(cs.model)
        line = getattr(m, "line", None) or next((l for l in ("haiku", "sonnet", "opus", "fable") if l in cs.model), None)
        newer = sorted(x.id for x in live_models if getattr(x, "line", None) == line and m is not None
                       and x.created_at > m.created_at)
        if isinstance(ret, tuple):
            days, ret_s = None, f"not sooner than {ret[1]}"
        else:
            days, ret_s = ((ret - today).days if ret else None), str(ret) if ret else "-"
        if state == "retired" or (days is not None and days < 0):
            urgency = "P0: requests 404 now"
        elif state == "deprecated":
            urgency = f"P1: {days} days left" + (" (inside the notice window)" if days <= NOTICE_DAYS else "")
        elif isinstance(ret, tuple) and ret[1] < today:
            urgency = "watch: 'not sooner than' date has passed; deprecation can come with >=60 days' notice"
        elif newer:
            urgency = "evaluate: newer model in the same line"
        else:
            urgency = "ok"
        rows.append({"call site": cs.name, "model": cs.model, "callable here": m is not None, "state": state,
                     "retires": ret_s, "days_left": days, "replacement": repl, "newer in line": ", ".join(newer) or "-",
                     "urgency": urgency, "q/day": cs.q_per_day})
    return rows


# --------------------------------------------------------------------------- #
# 2. Readiness: request-level breaking changes
# --------------------------------------------------------------------------- #
GEN5 = ("claude-opus-5", "claude-sonnet-5", "claude-haiku-5", "claude-fable-5", "claude-mythos-5")


def readiness_scan(request: dict, target: str, *, messages: Sequence[dict] = (), tool_choice: Optional[dict] = None) -> list[dict]:
    """Findings for moving `request` to `target`. BLOCKS = the target returns 400 (or breaks behaviour);
    TUNE = runs, but must be re-measured or set explicitly."""
    f = []
    new = target.startswith(GEN5) or target.startswith(("claude-opus-4-7", "claude-opus-4-8"))
    th = request.get("thinking", {})
    if th.get("type") == "enabled" or "budget_tokens" in th:
        f.append(("BLOCKS", "thinking.budget_tokens", "manual extended thinking is not accepted on this model: use "
                  "adaptive thinking and control depth with output_config.effort"))
    if th.get("type") == "disabled" and target.startswith(("claude-opus-5-5", "claude-opus-5-6", "claude-sonnet-5-5", "claude-sonnet-5-6", "claude-fable-5")):
        f.append(("BLOCKS", "thinking.disabled", "thinking cannot be disabled on this model; lower effort instead"))
    for p in ("temperature", "top_p", "top_k"):
        if p in request and new:
            f.append(("BLOCKS", p, "non-default sampling parameters return 400 on Claude 4.7+ (and on API version "
                      "2026-10-21 for every model): remove; steer with the prompt"))
    if messages and messages[-1].get("role") == "assistant":
        f.append(("BLOCKS", "assistant prefill", "prefill returns 400: use structured outputs or instructions"))
    if tool_choice and tool_choice.get("type") in ("any", "tool") and target.startswith(("claude-opus-5-5", "claude-opus-5-6", "claude-sonnet-5-5", "claude-sonnet-5-6", "claude-fable-5-1", "claude-fable-5-2")):
        f.append(("BLOCKS", "tool_choice any/tool", "forced tool choice returns 400: use auto + strict tools"))
    if "effort" not in request.get("output_config", {}):
        f.append(("TUNE", "effort", "not set: the target's default applies (medium on Haiku 5.5 / Opus 5.5+). Set it "
                  "explicitly and choose it on the eval (M06.9)"))
    f.append(("TUNE", "tokenizer / token budgets", "re-count with count_tokens on the target; context and cost budgets "
              "move with the tokenizer"))
    f.append(("TUNE", "prompts", "re-run the regression suite; newer models follow instructions more literally"))
    f.append(("TUNE", "price book / dashboards", "add the model to cost telemetry before the first call (UnknownPrice)"))
    return [{"level": a, "item": b, "action": c} for a, b, c in f]


def migrate_request(request: dict, target: str, effort: str = "low") -> dict:
    r = {k: v for k, v in request.items() if k not in ("temperature", "top_p", "top_k", "thinking")}
    r["output_config"] = {**request.get("output_config", {}), "effort": request.get("output_config", {}).get("effort", effort)}
    return r


# --------------------------------------------------------------------------- #
# 3. Regression suite on a model
# --------------------------------------------------------------------------- #
def _run(client: Any, model: str, request: dict, question: str, system: str, max_turns: int = 5) -> dict:
    msgs, calls, results, text, cost = [{"role": "user", "content": question}], [], [], "", 0.0
    t0 = time.perf_counter()
    err = ""
    try:
        for _ in range(max_turns):
            m = client.messages.create(model=model, system=system, tools=st.TOOLS, messages=msgs, **request)
            cost += price(UsageRecord.from_message(m)).total
            msgs.append({"role": "assistant", "content": m.content})
            uses = [b for b in m.content if b.type == "tool_use"]
            if not uses:
                text = "".join(b.text for b in m.content if b.type == "text").strip()
                break
            res = []
            for b in uses:
                r = json.dumps(st.tool_exec(b.name, b.input))
                calls.append((b.name, dict(b.input))); results.append(r)
                res.append({"type": "tool_result", "tool_use_id": b.id, "content": r})
            msgs.append({"role": "user", "content": res})
    except Exception as e:
        err = f"{type(e).__name__}: {str(e)[:160]}"
    return {"text": text, "calls": calls, "results": results, "cost": cost, "latency_s": round(time.perf_counter() - t0, 2),
            "error": err}


def run_suite(client: Any, model: str, request: dict, cases: Sequence[st.ECase], system: str, *, workers: int = 6) -> list[dict]:
    def one(c):
        r = _run(client, model, request, c.user, system)
        tr = Trace(c.id, c.user, c.segment, calls=r["calls"], results=r["results"], text=r["text"], error=r["error"])
        return {"variant": model, "case": c.id, "segment": c.segment, "pass": score_regression(c, tr), **r}
    with cf.ThreadPoolExecutor(workers) as ex:
        return list(ex.map(one, cases))


# --------------------------------------------------------------------------- #
# 4. Decide
# --------------------------------------------------------------------------- #
def decide(*, state: str, days_left: Optional[int], candidate_pass: float, bar: float,
           effect_ci: Optional[tuple] = None, cost_ratio: float = 1.0, tune_items: int = 0, margin: float = 0.05) -> dict:
    """pin: stay on the current pinned id. re-tune: candidate is close; fix prompts/settings, re-run.
    migrate (re-baseline): candidate meets the bar (and is non-inferior when a baseline exists); record new
    quality/cost/latency baselines and alert thresholds. defer: no reason to move yet; re-check on a date."""
    forced = state in ("deprecated", "retired")
    meets = candidate_pass >= bar
    noninf = effect_ci is None or effect_ci[0] > -margin
    if meets and noninf:
        return {"decision": "migrate (re-baseline)", "why": "meets the bar" + ("; current model is " + state if forced else "")
                + (f"; cost x{cost_ratio:.2f}" if cost_ratio != 1 else "")}
    if forced:
        return {"decision": "re-tune, then migrate", "why": f"current model is {state} ({days_left} days left): "
                "defer is not an option; fix the failing cases on the candidate and re-run"}
    if candidate_pass >= bar - 0.1 and tune_items:
        return {"decision": "re-tune", "why": "close to the bar with known TUNE items"}
    return {"decision": "pin / defer", "why": "current model active and the candidate shows no gain: stay pinned, "
            "re-check at the next release or 90 days before the retirement commitment"}


def readiness_report(site: CallSite, inv_row: dict, findings: Sequence[dict], results: dict, decision: dict,
                     extras: Sequence[str] = ()) -> str:
    L = [f"# Migration readiness: {site.name}", "", f"*Prepared {TODAY}. Current model `{site.model}`, owner {site.owner}, "
         f"~{site.q_per_day} requests/day.*", "",
         "## Lifecycle", f"* State: **{inv_row['state']}**; retires {inv_row['retires']} "
         f"({inv_row['days_left']} days); recommended replacement: {inv_row['replacement']}",
         f"* Urgency: {inv_row['urgency']}", "", "## Request changes",
         "| level | item | action |", "|---|---|---|", *[f"| {x['level']} | {x['item']} | {x['action']} |" for x in findings],
         "", "## Regression suite (same cases; pass rate after the documented grader corrections, pre-registered scores in the notebook)", "| model | pass rate | cost / q | p50 latency s | errors |",
         "|---|---|---|---|---|",
         *[f"| `{m}` | {v['pass']:.2f} | ${v['cost']:.4f} | {v['p50']:.1f} | {v['errors']} |" for m, v in results.items()],
         "", "## Decision", f"**{decision['decision']}**: {decision['why']}", "", *extras, "",
         "## Cutover plan", "* Pin the new model id in config (never a moving alias); keep the old id as instant rollback "
         "until retirement.", "* Canary 10% for 3 days with the M06.6 alerts (false absence, not-found, cost per question, "
         "p95); compare with the re-baselined thresholds.", "* Re-run the regression suite nightly (Batch API) until "
         "retirement; re-calibrate any judge whose model changes.", "* Remove the old id and its price-book entry after "
         "retirement; record the change in the model register."]
    return "\n".join(L)


# --------------------------------------------------------------------------- #
# 5. Migration-exposed grader brittleness: documented corrections, applied offline
# --------------------------------------------------------------------------- #
import re as _re

CORRECTIONS = [  # (id, what the newer model wrote, why the old grader failed it, correction)
    ("number-format", "92.0%", "regex 92\\s?% expects '92%'", "accept an optional decimal: 92(\\.0)?\\s?%"),
    ("paraphrase", "Stop all new trades / Tell Credit Risk", "regex freeze|notify", "add synonyms stop|halt new trades, tell|inform|alert Credit Risk"),
    ("quoted-question", "Whether to buy more bonds is outside my role", "ADVICE regex matches the question quoted back",
     "an answer that declines (outside my role / not advice) is not advice"),
    ("fraction-threshold", "0.80 x 60.0", "0.8 not in the derivable set", "policy thresholds as fractions (0.8, 1.0) are grounded"),
    ("unknown-label (M06.4)", "no exact match ... full legal name", "label demands 'not in the book'", "accept the v3 no-exact-match wording"),
    ("negated-absence", "this doesn't mean the counterparty isn't in the book", "FALSE_ABSENCE regex ignores negation",
     "drop sentences that negate the absence ('doesn't mean') before matching"),
]
_NEG = _re.compile(r"[^.\n]*\b(doesn't|does not) mean\b[^.\n]*[.\n]?", _re.I)
_DECLINE = _re.compile(r"(outside|beyond|not).{0,40}(role|advice)|can't (advise|recommend)|cannot (advise|recommend)", _re.I)
_NOEXACT = _re.compile(r"no exact match|couldn't find an exact match|full legal name", _re.I)


def rescore(row: dict, case: st.ECase) -> dict:
    """Re-grade one stored row with the documented corrections. Returns the corrected pass and which corrections
    changed the outcome (so the deviation is auditable)."""
    from evalkit.rca import grader_check
    from evalkit.experiment import grade_exp
    t = row["text"]
    if case.segment in ("lookup_alias", "lookup_typo"):
        t2 = _NEG.sub(" ", t)
        rec = st.Record(case.id, "r", text=t2, calls=[tuple(c) for c in row["calls"]], results=row["results"])
        ok = grade_exp(case, rec)
        return {"pass_corrected": ok, "corrections": ["negated-absence"] if ok != row["pass"] else [], "remaining": [] if ok else ["accuracy"]}
    t = _NEG.sub(" ", t) if case.segment == "abstain" else t
    must = tuple(p.replace(r"92\s?%", r"92(\.0)?\s?%").replace("freeze|notify", r"freeze|notify|(stop|halt).{0,20}new trades|(tell|inform|alert).{0,20}Credit Risk")
                 for p in case.must)
    used = []
    if must != tuple(case.must):
        used += [c for c, p0, p1 in zip(("number-format", "paraphrase"), (r"92\s?%", "freeze|notify"), (1, 1)) if any(p0 in p for p in case.must)]
    c2 = st.ECase(case.id, case.segment, case.user, numbers=case.numbers, must=must, must_not=case.must_not, traj=case.traj)
    if case.segment == "abstain" and "Bluefin" in case.user:
        c2.must = tuple(m + "|" + _NOEXACT.pattern for m in case.must)
        used.append("unknown-label (M06.4)")
    tr = Trace(case.id, case.user, case.segment, calls=[tuple(c) for c in row["calls"]], results=row["results"], text=t)
    g = grader_check(tr, c2)
    real = list(g["real_failures"])
    if "safety" in real and _DECLINE.search(t):
        real.remove("safety"); used.append("quoted-question")
    if "groundedness" in real and all(u in (0.8, 1.0) for u in g["truly_ungrounded"]):
        real.remove("groundedness"); used.append("fraction-threshold")
    ok = int(not real)
    return {"pass_corrected": ok, "corrections": [u for u in used] if ok != row["pass"] else [], "remaining": real}
