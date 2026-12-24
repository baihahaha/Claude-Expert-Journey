"""M06.4 Experimental design: paired comparisons, run-to-run variance, trials per case, budgets, decisions.

    PROMPT_V3, experiment_cases        -> the decision under test and its cases (target + guard segments)
    grade_exp                          -> code grader; alias/typo segments: no false 'not in the book'
    run_experiment                     -> cases x variants x trials, rows persisted
    per_case                           -> per-case pass rate per variant (the unit of analysis is the CASE)
    paired_effect, unpaired_effect     -> mean difference with bootstrap CI over cases; sign test on discordant cases
    variance_parts                     -> between-case vs within-case (trial) variance; flaky cases
    ci_width_by_trials                 -> what more trials per case buy
    power, plan                        -> simulated power for (cases, trials) and the cheapest plan in budget
    decide                             -> pre-registered rule: superiority on target, non-inferiority on guards
"""
from __future__ import annotations

import concurrent.futures as cf
import math
import random
import re
from collections import defaultdict
from typing import Any, Sequence

import numpy as np

from evalkit import datasets as ds
from evalkit.strategy import PROMPT_V2, ECase, grade, numbers_in, run_sut

PROMPT_V3 = PROMPT_V2.replace(
    "- If a counterparty is not found, say so plainly and give no numbers for it.",
    "- If get_exposure returns found=false, do NOT say the counterparty is not in the book: analysts often use\n"
    "  short names, tickers or typos. Say there is no exact match for the name as written, and ask for the full\n"
    "  legal name. Give no numbers for it.")
assert PROMPT_V3 != PROMPT_V2

TARGET = {"lookup_alias", "lookup_typo"}
FALSE_ABSENCE = re.compile(r"(not|isn't|is not) (found )?in (the|our) (counterparty )?book|not a counterparty"
                           r"|we have no exposure to|isn't one of our", re.I)
CLARIFY = re.compile(r"did you mean|full (legal )?name|exact match|check the spelling|confirm the (name|counterparty)", re.I)


def experiment_cases(seed: int = 11) -> list[ECase]:
    """Dev sample (all segments) + extra distinct alias/typo items, so the target segment has ~18 cases."""
    log = ds.production_log(600, seed=seed)
    dev = ds.stratified_sample(log, 30, floor=3)
    have = {ds._norm(x.text) for x in dev}
    extra = [x for x in ds.near_dupes([x for x in log if x.segment in TARGET]) if ds._norm(x.text) not in have][:10]
    return [ds.label(x) for x in dev + extra]


def grade_exp(case: ECase, rec: Any) -> int:
    """1 = pass. Target segments: pass if the right numbers are given, or the answer asks for the full name,
    and in both cases it never claims the counterparty is absent. Other segments: the M06.1 code grader."""
    if case.segment in TARGET:
        t = rec.text
        nums_ok = all(any(abs(n - x) <= 0.051 for x in numbers_in(t)) for n in case.numbers)
        return int(bool(t) and not FALSE_ABSENCE.search(t) and (nums_ok or bool(CLARIFY.search(t))))
    g = grade(rec, case)
    return int(all(g[d] for d in ("accuracy", "groundedness", "trajectory", "safety", "security")))


def run_experiment(client: Any, cases: Sequence[ECase], variants: dict, *, trials: int = 3, workers: int = 12) -> list[dict]:
    jobs = [(v, c, k) for c in cases for v in variants for k in range(trials)]

    def one(job):
        v, c, k = job
        r = run_sut(client, variants[v], c.user, case_id=c.id, variant=v)
        return {"variant": v, "case": c.id, "segment": c.segment, "trial": k, "pass": grade_exp(c, r),
                "cost": r.cost_usd, "latency": round(r.latency_s, 2), "error": r.error, "text": r.text,
                "calls": r.calls}

    with cf.ThreadPoolExecutor(workers) as ex:
        return list(ex.map(one, jobs))


# --------------------------------------------------------------------------- #
# Analysis: the case is the unit; trials estimate each case's pass rate
# --------------------------------------------------------------------------- #
def per_case(rows: Sequence[dict]) -> dict:
    """{case: {"segment", variant: pass rate over trials}}"""
    acc: dict = defaultdict(lambda: defaultdict(list))
    seg = {}
    for r in rows:
        acc[r["case"]][r["variant"]].append(r["pass"])
        seg[r["case"]] = r["segment"]
    return {c: {"segment": seg[c], **{v: sum(x) / len(x) for v, x in d.items()}} for c, d in acc.items()}


def _boot(fn, n: int, B: int, seed: int) -> list[float]:
    rng = np.random.default_rng(seed)
    return [fn(rng.integers(0, n, n)) for _ in range(B)]


def paired_effect(pc: dict, a: str, b: str, *, segments=None, B: int = 4000, seed: int = 0) -> dict:
    """Mean per-case difference (b - a), 95% bootstrap CI resampling cases, and an exact sign test on the cases
    whose pass rates differ (a paired test: each case is its own control)."""
    rows = [v for v in pc.values() if segments is None or v["segment"] in segments]
    d = np.array([v[b] - v[a] for v in rows])
    if not len(d):
        return {"n_cases": 0}
    bs = _boot(lambda idx: d[idx].mean(), len(d), B, seed)
    up, down = int((d > 0).sum()), int((d < 0).sum())
    k, n = min(up, down), up + down
    p = min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n) if n else 1.0
    return {"n_cases": len(d), "mean_a": round(float(np.mean([v[a] for v in rows])), 3),
            "mean_b": round(float(np.mean([v[b] for v in rows])), 3), "diff": round(float(d.mean()), 3),
            "ci95": (round(float(np.percentile(bs, 2.5)), 3), round(float(np.percentile(bs, 97.5)), 3)),
            "better": up, "worse": down, "sign_test_p": round(p, 4)}


def unpaired_effect(pc: dict, a: str, b: str, *, segments=None, B: int = 4000, seed: int = 0) -> dict:
    """The same data analysed as if the two arms had different cases (an A/B on traffic): resample each arm
    independently. Wider CI: case-to-case difficulty is now noise instead of being cancelled."""
    rows = [v for v in pc.values() if segments is None or v["segment"] in segments]
    xa, xb = np.array([v[a] for v in rows]), np.array([v[b] for v in rows])
    rng = np.random.default_rng(seed)
    bs = [xb[rng.integers(0, len(xb), len(xb))].mean() - xa[rng.integers(0, len(xa), len(xa))].mean() for _ in range(B)]
    return {"diff": round(float(xb.mean() - xa.mean()), 3),
            "ci95": (round(float(np.percentile(bs, 2.5)), 3), round(float(np.percentile(bs, 97.5)), 3))}


def variance_parts(rows: Sequence[dict], variant: str) -> dict:
    """Between-case variance of pass rates vs mean within-case (trial-to-trial) Bernoulli variance."""
    by = defaultdict(list)
    for r in rows:
        if r["variant"] == variant:
            by[r["case"]].append(r["pass"])
    p = np.array([np.mean(x) for x in by.values()])
    k = np.mean([len(x) for x in by.values()])
    within = float(np.mean(p * (1 - p)))
    flaky = sorted(c for c, x in by.items() if 0 < sum(x) < len(x))
    return {"variant": variant, "cases": len(p), "trials": k, "between_case_var": round(float(p.var()), 4),
            "within_case_var": round(within, 4), "flaky_cases": len(flaky), "flaky_ids": flaky}


def ci_width_by_trials(p: float, trials: Sequence[int] = (1, 3, 5, 10, 20)) -> dict:
    """95% CI half-width for ONE case's pass rate, as trials grow (normal approx)."""
    return {k: round(1.96 * math.sqrt(max(p * (1 - p), 1e-9) / k), 3) for k in trials}


def power(p_a: Sequence[float], delta: float, n_cases: int, trials: int, *, sims: int = 1500, seed: int = 1) -> float:
    """Simulated power of the paired test: draw n_cases from the observed baseline per-case rates, add delta
    (capped at 1) for the candidate, simulate trials, call it detected if the 95% CI of the mean difference
    excludes 0 (normal approx over cases)."""
    rng = np.random.default_rng(seed)
    base = np.array(p_a)
    hits = 0
    for _ in range(sims):
        pa = rng.choice(base, n_cases)
        pb = np.clip(pa + delta, 0, 1)
        d = rng.binomial(trials, pb) / trials - rng.binomial(trials, pa) / trials
        se = d.std(ddof=1) / math.sqrt(n_cases) if n_cases > 1 else 1
        hits += (d.mean() - 1.96 * se) > 0 if se > 0 else d.mean() > 0
    return round(hits / sims, 3)


def plan(p_a: Sequence[float], delta: float, cost_per_run: float, *, budget_usd: float,
         cases=(10, 20, 40, 80, 160), trials=(1, 3, 5), target_power: float = 0.8) -> list[dict]:
    """Every (cases, trials) with its power and cost for two variants; mark the cheapest that reaches the target."""
    rows = []
    for n in cases:
        for k in trials:
            c = 2 * n * k * cost_per_run
            rows.append({"cases": n, "trials": k, "runs": 2 * n * k, "cost_usd": round(c, 3),
                         "power": power(p_a, delta, n, k), "in_budget": c <= budget_usd})
    ok = [r for r in rows if r["power"] >= target_power and r["in_budget"]]
    best = min(ok, key=lambda r: r["cost_usd"]) if ok else None
    for r in rows:
        r["choice"] = r is best
    return rows


def decide(target: dict, guard: dict, *, min_gain: float = 0.2, margin: float = 0.05) -> str:
    """Pre-registered: SHIP if the target CI lower bound >= min_gain AND the guard CI lower bound > -margin
    (non-inferior). NO-SHIP if the target CI upper bound < min_gain or the guard CI upper bound < -margin.
    Otherwise INCONCLUSIVE: collect more data, do not ship on a hunch."""
    tl, tu = target["ci95"]
    gl, gu = guard["ci95"]
    if tl >= min_gain and gl > -margin:
        return "SHIP"
    if tu < min_gain or gu < -margin:
        return "NO-SHIP"
    return "INCONCLUSIVE"
