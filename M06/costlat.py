"""M06.9 Cost & latency optimization: from telemetry to the cheapest config that meets every constraint.

    CONFIGS, run_cfg, run_grid     -> one desk question under a config (model, effort, caching, toolset); per-turn usage
    combined_tool                  -> exposure + derived figures + the applicable policy in ONE tool call (fewer turns)
    profile                        -> where the money and the time go: token classes, cache hit rate, turns, p50/p95
    batch_view                     -> what the same workload costs on the Batch API (50%), and who can wait for it
    pareto, choose                 -> the frontier, and the cheapest config meeting quality / latency / cost; the
                                      binding constraint and what relieving it costs
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import math
import time
from dataclasses import dataclass
from typing import Any, Optional, Sequence

from claudekit.token_budget import UsageRecord, price
from evalkit import strategy as st
from evalkit.experiment import PROMPT_V3
from evalkit.rca import Trace, score_regression

# --------------------------------------------------------------------------- #
# 1. Configs and the instrumented run
# --------------------------------------------------------------------------- #
COMBINED_TOOLS = [
    {"name": "get_exposure", "description": "Current credit exposure and limit for one counterparty, in USD millions, "
     "from the lakehouse, with utilisation, headroom and the credit-policy rule that applies at this utilisation. "
     "Returns found=false when there is no exact match for the name.",
     "input_schema": {"type": "object", "properties": {"counterparty": {"type": "string"}},
                      "required": ["counterparty"], "additionalProperties": False}},
]


def combined_tool(name: str, args: dict) -> dict:
    r = st.tool_exec("get_exposure", args)
    if r.get("found"):
        e, l = r["exposure_musd"], r["limit_musd"]
        u = 100 * e / l
        rule = st.POLICY["breach"] if u > 100 else st.POLICY["escalation"] if u > 80 else "No escalation rule applies (at or below 80% of limit)."
        r.update({"utilisation_pct": round(u, 1), "headroom_to_limit_musd": round(l - e, 1),
                  "headroom_to_80pct_musd": round(0.8 * l - e, 1), "applicable_policy": rule})
        if r["rating"] in ("BB+", "BB", "BB-", "B+", "B"):
            r["rating_policy"] = st.POLICY["sub_investment_grade"]
    return r


CONFIGS = {  # name -> settings; each row changes one thing from the row above
    "C0 baseline": dict(model=st.MODEL, effort="low", cache=False, tools="split"),
    "C1 +cache": dict(model=st.MODEL, effort="low", cache=True, tools="split"),
    "C2 +one tool": dict(model=st.MODEL, effort="low", cache=True, tools="combined"),
    "C3 effort medium": dict(model=st.MODEL, effort="medium", cache=True, tools="combined"),
    "C4 effort high": dict(model=st.MODEL, effort="high", cache=True, tools="combined"),
    "C5 sonnet low": dict(model="claude-sonnet-5-5", effort="low", cache=True, tools="combined"),
}


def run_cfg(client: Any, question: str, cfg: dict, *, system: str = PROMPT_V3, max_turns: int = 5) -> dict:
    tools, fn = (st.TOOLS, st.tool_exec) if cfg["tools"] == "split" else (COMBINED_TOOLS, combined_tool)
    fn = cfg.get("tool_fn", fn)                                   # optional: test another tool implementation (M08.6)
    msgs, turns, calls, results, text = [{"role": "user", "content": question}], [], [], [], ""
    kw = {"cache_control": {"type": "ephemeral"}} if cfg["cache"] else {}
    t0 = time.perf_counter()
    for _ in range(max_turns):
        t1 = time.perf_counter()
        m = client.messages.create(model=cfg["model"], max_tokens=1500, system=system, tools=tools, messages=msgs,
                                   output_config={"effort": cfg["effort"]}, **kw)
        u = UsageRecord.from_message(m)
        thinking = getattr(getattr(m.usage, "output_tokens_details", None), "thinking_tokens", 0) or 0
        turns.append({"s": round(time.perf_counter() - t1, 3), "in_uncached": u.input_uncached, "cache_write": u.cache_write,
                      "cache_read": u.cache_read, "out": u.output, "thinking": thinking, "cost": price(u).total,
                      "batch_cost": price(u, batch=True).total})
        msgs.append({"role": "assistant", "content": m.content})
        uses = [b for b in m.content if b.type == "tool_use"]
        if not uses:
            text = "".join(b.text for b in m.content if b.type == "text").strip()
            break
        res = []
        for b in uses:
            r = json.dumps(fn(b.name, b.input))
            calls.append((b.name, dict(b.input))); results.append(r)
            res.append({"type": "tool_result", "tool_use_id": b.id, "content": r})
        msgs.append({"role": "user", "content": res})
    return {"latency_s": round(time.perf_counter() - t0, 3), "turns": turns, "n_turns": len(turns), "text": text,
            "calls": calls, "results": results, "cost": sum(t["cost"] for t in turns),
            "batch_cost": sum(t["batch_cost"] for t in turns)}


def run_grid(client: Any, cases: Sequence[st.ECase], configs: dict = CONFIGS, *, workers: int = 6) -> list[dict]:
    """Configs run one after another (so they don't share rate-limit contention); cases in parallel.
    Each config gets a warm-up call so caching configs are measured warm, as in steady-state production."""
    rows = []
    for name, cfg in configs.items():
        if cfg["cache"]:
            run_cfg(client, "What is our exposure to Northwind Bank?", cfg)          # warm the shared prefix

        def one(c):
            r = run_cfg(client, c.user, cfg)
            tr = Trace(c.id, c.user, c.segment, calls=r["calls"], results=r["results"], text=r["text"])
            return {"config": name, "case": c.id, "segment": c.segment, **r, "pass": score_regression(c, tr)}
        with cf.ThreadPoolExecutor(workers) as ex:
            rows += list(ex.map(one, cases))
    return rows


# --------------------------------------------------------------------------- #
# 2. Profile: where the money and the time go
# --------------------------------------------------------------------------- #
def _pct(xs: Sequence[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, int(math.ceil(q * len(xs))) - 1))] if xs else 0.0


def profile(rows: Sequence[dict]) -> dict:
    T = [t for r in rows for t in r["turns"]]
    prompt = sum(t["in_uncached"] + t["cache_write"] + t["cache_read"] for t in T)
    return {"n": len(rows), "pass_rate": round(sum(r["pass"] for r in rows) / len(rows), 3),
            "cost_per_q": round(sum(r["cost"] for r in rows) / len(rows), 6),
            "p50_s": round(_pct([r["latency_s"] for r in rows], 0.5), 2), "p95_s": round(_pct([r["latency_s"] for r in rows], 0.95), 2),
            "turns_per_q": round(len(T) / len(rows), 2), "s_per_turn": round(sum(t["s"] for t in T) / len(T), 2),
            "prompt_tok_per_q": round(prompt / len(rows)), "out_tok_per_q": round(sum(t["out"] for t in T) / len(rows)),
            "thinking_tok_per_q": round(sum(t["thinking"] for t in T) / len(rows)),
            "cache_hit": round(sum(t["cache_read"] for t in T) / prompt, 3) if prompt else 0.0}


def cost_split(rows: Sequence[dict], model: str) -> dict:
    """Share of spend by token class, at the model's list rates (claudekit PRICE_BOOK)."""
    from claudekit.token_budget import PRICE_BOOK
    r = PRICE_BOOK[model].standard
    T = [t for x in rows for t in x["turns"]]
    parts = {"input uncached": sum(t["in_uncached"] for t in T) * r.input,
             "cache write": sum(t["cache_write"] for t in T) * r.cache_write_5m,
             "cache read": sum(t["cache_read"] for t in T) * r.cache_read,
             "output (incl. thinking)": sum(t["out"] for t in T) * r.output}
    tot = sum(parts.values()) or 1
    return {k: round(v / tot, 3) for k, v in parts.items()}


def batch_view(rows: Sequence[dict]) -> dict:
    return {"realtime_cost": round(sum(r["cost"] for r in rows), 5), "batch_cost": round(sum(r["batch_cost"] for r in rows), 5)}


BATCH_FIT = [  # workload, latency need, batch?
    ("analyst chat questions", "seconds (p95 SLO)", "no"),
    ("nightly regression suite / eval runs (M06.4 experiments)", "by morning", "yes: 50% off, results within 24 h"),
    ("re-scoring production traces with the judge (M06.3)", "hours", "yes"),
    ("month-end memo drafts for 400 counterparties", "same day", "yes"),
]


# --------------------------------------------------------------------------- #
# 3. Choose: frontier and binding constraint
# --------------------------------------------------------------------------- #
def pareto(table: Sequence[dict], keys=("cost_per_q", "p95_s"), quality: str = "pass_rate") -> list[str]:
    """Configs no other config beats on quality AND every cost key at once."""
    out = []
    for a in table:
        dominated = any(b is not a and b[quality] >= a[quality] and all(b[k] <= a[k] for k in keys)
                        and (b[quality] > a[quality] or any(b[k] < a[k] for k in keys)) for b in table)
        if not dominated:
            out.append(a["config"])
    return out


def choose(table: Sequence[dict], *, quality_min: float, p95_max: float, cost_max: float) -> dict:
    """Cheapest config meeting all three. If none does, name the binding constraint: the one that excludes the
    most configs that the other two would allow."""
    ok = [r for r in table if r["pass_rate"] >= quality_min and r["p95_s"] <= p95_max and r["cost_per_q"] <= cost_max]
    if ok:
        best = min(ok, key=lambda r: r["cost_per_q"])
        slack = {"quality": round(best["pass_rate"] - quality_min, 3), "p95_s": round(p95_max - best["p95_s"], 2),
                 "cost": round(cost_max - best["cost_per_q"], 6)}
        return {"choice": best["config"], "slack": slack, "binding": min(slack, key=lambda k: slack[k] / {
            "quality": max(quality_min, 1e-9), "p95_s": p95_max, "cost": cost_max}[k])}
    tests = {"quality": lambda r: r["pass_rate"] >= quality_min, "p95_s": lambda r: r["p95_s"] <= p95_max,
             "cost": lambda r: r["cost_per_q"] <= cost_max}
    blocked = {k: sum(1 for r in table if not f(r) and all(g(r) for kk, g in tests.items() if kk != k))
               for k, f in tests.items()}
    return {"choice": None, "binding": max(blocked, key=blocked.get), "blocked_only_by": blocked}
